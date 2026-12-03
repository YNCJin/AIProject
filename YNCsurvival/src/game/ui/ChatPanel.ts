import { ChatClient, ChatMessage, DonationMessage, EventNotice, MIDDLEWARE_WS_URL } from '../net/ChatClient';
import { getStreamDirector } from '../net/StreamDirectorClient';

//  화면 오른쪽 방송 채팅창 (index.html 의 #chat-panel 을 채운다)
//  - AI 서버(StreamDirector)의 채팅 WebSocket 으로 치지직 채팅 / 후원 / AI 이벤트 알림을 받아 표시
//  - 입력칸에 쓴 채팅은 AI 서버로 보내져 시청자 채팅과 똑같이 검열 -> AI 이벤트 경로를 거친다 (테스트용)
//  - 게임 씬에서 시스템 알림을 띄울 때: chatPanel.system('...')

const MAX_LINES = 200;              //  이보다 많아지면 오래된 줄부터 지움
const STICK_TO_BOTTOM_PX = 40;      //  맨 아래에서 이만큼 안쪽이면 새 채팅이 올 때 자동으로 따라 내려감
const STREAMER_NICKNAME = '방송자';

const PLATFORM_BADGE: Record<string, { label: string; className: string }> = {
    chzzk: { label: '치지직', className: 'badge' },
    test: { label: '테스트', className: 'badge test' },
};

//  닉네임마다 고정된 색 (같은 사람은 항상 같은 색)
const NICK_COLORS = ['#8fd3ff', '#ffb3d1', '#b4f0a8', '#ffd59e', '#c9b6ff', '#9ef0e4', '#ffa8a8', '#e6e68a'];

class ChatPanel
{
    private list: HTMLOListElement | null = null;
    private status: HTMLElement | null = null;
    private jump: HTMLButtonElement | null = null;
    private client: ChatClient | null = null;
    private wasConnected = false;

    //  게임을 만든 직후 한 번 호출
    mount (game: Phaser.Game)
    {
        this.list = document.getElementById('chat-list') as HTMLOListElement | null;
        this.status = document.getElementById('chat-status');
        this.jump = document.getElementById('chat-jump') as HTMLButtonElement | null;
        if (!this.list)
        {
            return;     //  채팅창이 없는 페이지
        }

        this.list.addEventListener('scroll', () => {
            if (this.isNearBottom())
            {
                this.jump?.setAttribute('hidden', '');
            }
        });
        this.jump?.addEventListener('click', () => this.scrollToBottom());

        this.setupInput(game);
        this.connect();
        this.line('system', '채팅방에 오신 것을 환영합니다!');
    }

    // ---------------------------------------------------------------- 표시

    chat (message: ChatMessage)
    {
        const li = this.line(message.filtered ? 'filtered' : 'chat');
        const badge = PLATFORM_BADGE[message.platform];
        if (badge)
        {
            li.append(span(badge.className, badge.label));
        }
        const nick = span('nick', message.user);
        nick.style.color = nickColor(message.user);
        li.append(nick, span('text', message.text));
    }

    donation (message: DonationMessage)
    {
        const li = this.line('donation');
        li.append(span('nick', `💸 ${message.user}`), span('amount', `${message.amount.toLocaleString()}원`));
        if (message.text)
        {
            li.append(document.createElement('br'), span('text', message.text));
        }
    }

    event (message: EventNotice)
    {
        this.line('event', `⚡ ${message.overlay_text}`);
    }

    //  시스템 알림 (연결 상태 등). ok = false 면 빨간색
    system (text: string, ok = true)
    {
        this.line(ok ? 'system' : 'system bad', text);
    }

    private line (className: string, text?: string): HTMLLIElement
    {
        const li = document.createElement('li');
        li.className = className;
        if (text)
        {
            li.textContent = text;
        }
        if (!this.list)
        {
            return li;
        }

        const stick = this.isNearBottom();
        this.list.append(li);
        while (this.list.children.length > MAX_LINES)
        {
            this.list.firstElementChild!.remove();
        }

        //  위로 스크롤해서 지난 채팅을 보고 있으면 끌어내리지 않고 "새 채팅 보기" 버튼만 띄움
        if (stick)
        {
            this.scrollToBottom();
        }
        else
        {
            this.jump?.removeAttribute('hidden');
        }
        return li;
    }

    private isNearBottom (): boolean
    {
        const l = this.list!;
        return l.scrollHeight - l.scrollTop - l.clientHeight < STICK_TO_BOTTOM_PX;
    }

    private scrollToBottom ()
    {
        this.list!.scrollTop = this.list!.scrollHeight;
        this.jump?.setAttribute('hidden', '');
    }

    // ---------------------------------------------------------------- 연결

    private connect ()
    {
        this.client = new ChatClient(MIDDLEWARE_WS_URL, {
            onChat: (message) => this.chat(message),
            //  후원은 표시만 한다. 나방 여왕 소환은 AI 서버가 spawn_boss 이벤트로 보내면 systems/AudienceEvents.ts 가 처리
            onDonation: (message) => this.donation(message),
            onEvent: (message) => this.event(message),
            onStatus: (connected) => {
                this.setStatus(connected);
                if (connected)
                {
                    this.system('채팅 서버 연결됨');
                }
                else if (this.wasConnected)
                {
                    this.system('채팅 서버 연결 끊김 - 재연결 시도 중', false);
                }
                this.wasConnected = connected;
            }
        });
        this.client.connect();
        //  처음 몇 초 안에 연결되지 않으면 "연결 안 됨" 으로 표시 (서버가 꺼져 있는 경우)
        window.setTimeout(() => this.setStatus(this.wasConnected), 4000);
    }

    private setStatus (connected: boolean)
    {
        if (!this.status)
        {
            return;
        }
        this.status.classList.toggle('on', connected);
        this.status.classList.toggle('off', !connected);
        this.status.querySelector('.label')!.textContent = connected ? '연결됨' : '연결 안 됨';
    }

    // ---------------------------------------------------------------- 입력

    private setupInput (game: Phaser.Game)
    {
        const form = document.getElementById('chat-form') as HTMLFormElement | null;
        const input = document.getElementById('chat-input') as HTMLInputElement | null;
        if (!form || !input)
        {
            return;
        }

        //  입력하는 동안은 게임 키(WASD, 방향키, M ...)가 먹히지 않도록 게임 키보드를 끈다
        input.addEventListener('focus', () => {
            game.input.keyboard!.enabled = false;
            game.scene.getScenes(true).forEach((scene) => scene.input.keyboard?.resetKeys());
        });
        input.addEventListener('blur', () => {
            game.input.keyboard!.enabled = true;
        });
        input.addEventListener('keydown', (e) => {
            if (e.key === 'Escape')
            {
                input.blur();
            }
        });

        //  게임 중 Enter 를 누르면 채팅 입력으로
        window.addEventListener('keydown', (e) => {
            if (e.key === 'Enter' && document.activeElement !== input)
            {
                e.preventDefault();
                input.focus();
            }
        });

        form.addEventListener('submit', (e) => {
            e.preventDefault();
            const text = input.value.trim();
            if (!text)
            {
                input.blur();
                return;
            }
            input.value = '';
            void this.send(text);
        });
    }

    //  AI 서버로 보내면 서버가 검열 후 채팅 WebSocket 으로 다시 보내 주므로, 여기서 직접 목록에 넣지 않는다
    private async send (text: string)
    {
        const ai = getStreamDirector();
        const result = await ai.call('ingest_chat', {
            session_id: ai.sessionId ?? 'active',
            messages: [{ user_id: 'streamer', nickname: STREAMER_NICKNAME, text, platform: 'test' }]
        });
        if (!result)
        {
            this.system('AI 서버에 연결되지 않아 채팅을 보낼 수 없음', false);
        }
    }
}

function span (className: string, text: string): HTMLSpanElement
{
    const el = document.createElement('span');
    el.className = className;
    el.textContent = text;
    return el;
}

function nickColor (nick: string): string
{
    let h = 0;
    for (let i = 0; i < nick.length; i++)
    {
        h = (Math.imul(h, 31) + nick.charCodeAt(i)) | 0;
    }
    return NICK_COLORS[Math.abs(h) % NICK_COLORS.length];
}

export const chatPanel = new ChatPanel();

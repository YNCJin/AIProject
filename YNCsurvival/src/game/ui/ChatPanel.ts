import { ChatClient, ChatMessage, CycleNotice, DonationMessage, EventNotice } from '../net/ChatClient';
import { CHAT_WS_URL } from '../net/serverAddress';

//  화면 오른쪽 방송 채팅창 (index.html 의 #chat-panel 을 채운다)
//  - AI 서버(StreamDirector)의 채팅 WebSocket 으로 치지직 채팅 / 후원 / AI 이벤트 알림을 받아 표시
//  - 새 줄이 들어오면 항상 맨 아래(최신 채팅)로 스크롤
//  - 게임 씬에서 시스템 알림을 띄울 때: chatPanel.system('...')

const MAX_LINES = 200;              //  이보다 많아지면 오래된 줄부터 지움

const PLATFORM_BADGE: Record<string, { label: string; className: string }> = {
    chzzk: { label: '치지직', className: 'badge' },
    test: { label: '테스트', className: 'badge test' },
};

//  채팅 의도(이벤트 종류) 이름
const INTENT_NAMES: Record<string, string> = {
    spawn_enemies: '몹 소환', spawn_boss: '보스 소환', heal_player: '회복', buff_player: '버프',
    debuff_player: '디버프', drop_item: '아이템', change_weather: '날씨', speed_up_enemies: '적 가속',
    slow_down_enemies: '적 감속',
};

//  닉네임마다 고정된 색 (같은 사람은 항상 같은 색)
const NICK_COLORS = ['#8fd3ff', '#ffb3d1', '#b4f0a8', '#ffd59e', '#c9b6ff', '#9ef0e4', '#ffa8a8', '#e6e68a'];

class ChatPanel
{
    private list: HTMLOListElement | null = null;
    private status: HTMLElement | null = null;
    private client: ChatClient | null = null;
    private wasConnected = false;

    //  게임을 만든 직후 한 번 호출
    mount ()
    {
        this.list = document.getElementById('chat-list') as HTMLOListElement | null;
        this.status = document.getElementById('chat-status');
        if (!this.list)
        {
            return;     //  채팅창이 없는 페이지
        }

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

    //  채팅 반영 주기 구분선: "▼ 게임 반영 시작" ~ "▲ 게임 반영됨" 사이의 채팅이 한 번에 집계되어 반영된다
    cycle (message: CycleNotice)
    {
        if (message.phase === 'start')
        {
            const sec = Math.round(message.decision_sec ?? 30);
            this.line('cycle start', `▼ 게임 반영 시작 · 지금부터 ${sec}초 동안의 채팅을 모읍니다`);
            return;
        }

        const tally = (message.tally ?? [])
            .map((t) => `${INTENT_NAMES[t.intent] ?? t.intent} ${formatVotes(t.votes)}`)
            .join(' · ');
        const li = this.line(`cycle end ${message.status ?? ''}`);
        const title = {
            event: `▲ 게임 반영됨${message.overlay_text ? ` · ${message.overlay_text}` : ''}`,
            throttled: '▲ 반영 보류 · 이벤트가 너무 잦아 이번 주기는 건너뜀',
            none: '▲ 게임 반영 없음 · 요청 채팅이 없었음',
            error: '▲ 반영 실패 · 서버 오류',
        }[message.status ?? 'none'];
        li.append(span('title', title));
        if (tally)
        {
            li.append(document.createElement('br'), span('tally', `집계: ${tally}`));
        }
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

        this.list.append(li);
        while (this.list.children.length > MAX_LINES)
        {
            this.list.firstElementChild!.remove();
        }
        this.scrollToBottom();
        return li;
    }

    //  호출하는 쪽에서 줄 내용을 다 채운 뒤에 스크롤하도록 다음 프레임에 맞춤 (긴 줄 / 상자형 줄도 끝까지 보이게)
    private scrollToBottom ()
    {
        const list = this.list!;
        list.scrollTop = list.scrollHeight;
        requestAnimationFrame(() => { list.scrollTop = list.scrollHeight; });
    }

    // ---------------------------------------------------------------- 연결

    private connect ()
    {
        this.client = new ChatClient(CHAT_WS_URL, {
            onChat: (message) => this.chat(message),
            //  후원은 표시만 한다. 나방 여왕 소환은 AI 서버가 spawn_boss 이벤트로 보내면 systems/AudienceEvents.ts 가 처리
            onDonation: (message) => this.donation(message),
            onEvent: (message) => this.event(message),
            onCycle: (message) => this.cycle(message),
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
}

function span (className: string, text: string): HTMLSpanElement
{
    const el = document.createElement('span');
    el.className = className;
    el.textContent = text;
    return el;
}

function formatVotes (votes: number): string
{
    return `${Number.isInteger(votes) ? votes : votes.toFixed(1)}표`;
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

//  AI 서버(StreamDirector) 주소 정하기
//  - 기본: 같은 PC 의 localhost:8765 (.env.local 의 VITE_STREAMDIRECTOR_MCP / VITE_MIDDLEWARE_WS 로 변경 가능)
//  - 다른 컴퓨터에서 접속할 때: 링크에 ?server=xxxx.trycloudflare.com&key=비밀키 를 붙인다
//    (서버 PC 에서 StreamDirector/scripts/share_link.py 를 실행하면 이 링크를 만들어 준다)
//  - 키는 읽은 뒤 주소창에서 지워서 화면 공유·방송에 노출되지 않게 하고, 새로고침에 대비해 이 탭에만 보관한다

const KEY_STORE = 'streamdirector.accessKey';
const SERVER_STORE = 'streamdirector.server';

function readParams (): { server: string | null; key: string }
{
    if (typeof window === 'undefined')
    {
        return { server: null, key: '' };
    }
    const url = new URL(window.location.href);
    let server = url.searchParams.get('server');
    const keyParam = url.searchParams.get('key');
    let key = keyParam ?? '';

    try
    {
        const storedServer = sessionStorage.getItem(SERVER_STORE);
        const storedKey = sessionStorage.getItem(KEY_STORE) ?? '';
        if (server && keyParam !== null)
        {
            //  처음 링크로 들어옴: 새로고침에 대비해 이 탭에 보관
            sessionStorage.setItem(SERVER_STORE, server);
            sessionStorage.setItem(KEY_STORE, keyParam);
        }
        else if (server)
        {
            //  새로고침: 주소창에서 지워진 키를 보관해 둔 것에서 다시 꺼냄 (같은 서버일 때만)
            key = storedServer === server ? storedKey : '';
        }
        else
        {
            server = storedServer;
            key = storedKey;
        }
    }
    catch
    {
        //  저장소를 못 쓰는 환경: 이번 페이지에서만 사용
    }

    if (url.searchParams.has('key'))
    {
        url.searchParams.delete('key');
        window.history.replaceState(null, '', url.toString());
    }
    return { server, key };
}

const params = readParams();

//  "xxxx.trycloudflare.com" -> "https://xxxx.trycloudflare.com" (주소에 http:// 를 직접 쓰면 그대로)
function httpBase (server: string): string
{
    const withScheme = /^https?:\/\//i.test(server) ? server : `https://${server}`;
    return withScheme.replace(/\/+$/, '');
}

export const ACCESS_KEY: string = params.key;

export const STREAMDIRECTOR_MCP_URL: string = params.server
    ? `${httpBase(params.server)}/mcp`
    : import.meta.env.VITE_STREAMDIRECTOR_MCP ?? 'http://localhost:8765/mcp';

//  채팅창 WebSocket. 브라우저 WebSocket 은 헤더를 못 붙이므로 키는 주소 뒤에 붙인다
export const CHAT_WS_URL: string = params.server
    ? `${httpBase(params.server).replace(/^http/i, 'ws')}/ws${ACCESS_KEY ? `?key=${encodeURIComponent(ACCESS_KEY)}` : ''}`
    : import.meta.env.VITE_MIDDLEWARE_WS ?? 'ws://localhost:8765/ws';

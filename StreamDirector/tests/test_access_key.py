"""다른 컴퓨터(터널) 접속용 비밀 키: 같은 PC 는 키 없이, 노트북 밖은 키가 있어야 통과."""

import dataclasses

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from streamdirector import server
from streamdirector.server import build_app

TUNNEL = "http://abc-def.trycloudflare.com"
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def use_key(monkeypatch, key: str) -> None:
    # settings 는 고칠 수 없는(frozen) 객체라 서버 모듈이 보는 settings 를 키만 바꾼 복사본으로 교체
    monkeypatch.setattr(server, "settings", dataclasses.replace(server.settings, access_key=key))


@pytest.fixture
def with_key(monkeypatch):
    use_key(monkeypatch, "secret-key")
    app, _ = build_app(collectors=False)
    return app


def test_local_requests_need_no_key(with_key):
    with TestClient(with_key, base_url="http://localhost:8765") as c:
        assert c.get("/health").status_code == 200
        assert c.post("/mcp", json=INIT, headers=MCP_HEADERS).status_code == 200


def test_tunnel_requests_need_key(with_key):
    with TestClient(with_key, base_url=TUNNEL) as c:
        assert c.get("/health").status_code == 401
        assert c.get("/health", headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert c.get("/health", headers={"Authorization": "Bearer secret-key"}).status_code == 200
        # MCP 도 키가 있으면 터널 주소(Host)로 접속 가능
        ok = c.post("/mcp", json=INIT, headers={**MCP_HEADERS, "Authorization": "Bearer secret-key",
                                                 "Origin": "https://yncjin.github.io"})
        assert ok.status_code == 200
        assert c.post("/mcp", json=INIT, headers=MCP_HEADERS).status_code == 401
        # CORS 사전 요청은 키 없이 통과해야 브라우저가 본 요청을 보낼 수 있다
        pre = c.options("/mcp", headers={"Origin": "https://yncjin.github.io", "Access-Control-Request-Method": "POST",
                                         "Access-Control-Request-Headers": "authorization,content-type"})
        assert pre.status_code == 200


def test_tunnel_cannot_touch_chzzk_login_even_with_key(with_key):
    with TestClient(with_key, base_url=TUNNEL) as c:
        r = c.get("/chzzk/login", headers={"Authorization": "Bearer secret-key"}, follow_redirects=False)
        assert r.status_code == 403


def test_tunnel_websocket_needs_key_in_query(with_key):
    with TestClient(with_key, base_url=TUNNEL) as c:
        with c.websocket_connect("/ws?key=secret-key"):
            pass
        with pytest.raises(WebSocketDisconnect):
            with c.websocket_connect("/ws"):
                pass


def test_without_access_key_remote_is_refused(monkeypatch):
    use_key(monkeypatch, "")
    app, _ = build_app(collectors=False)
    with TestClient(app, base_url=TUNNEL) as c:
        assert c.get("/health", headers={"Authorization": "Bearer anything"}).status_code == 401
    app2, _ = build_app(collectors=False)      # 같은 앱은 두 번 켤 수 없어 새로 만듦
    with TestClient(app2, base_url="http://127.0.0.1:8765") as c:
        assert c.get("/health").status_code == 200

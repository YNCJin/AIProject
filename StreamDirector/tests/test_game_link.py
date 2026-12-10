"""게임 연동용 기능: /ws 채팅 오버레이, 'active' 세션 별칭."""

import asyncio

from starlette.testclient import TestClient

from streamdirector.schemas import ChatMessage, Donation, GameEvent
from streamdirector.server import build_app


def test_overlay_ws_relays_chat_filters_abuse_and_sends_events():
    app, state = build_app(collectors=False)
    # 웹소켓은 base_url 을 무시하고 testserver 로 붙으므로 같은 PC(localhost) 주소를 직접 지정
    with TestClient(app) as client, client.websocket_connect("ws://localhost/ws") as ws:
        orch = state.orch
        client.portal.call(lambda: orch.ingest_chat("active", [ChatMessage(user_id="a", nickname="시청자", text="보스 소환해줘")]))
        start = ws.receive_json()       # 첫 채팅 앞에 '게임 반영 시작' 구분선
        assert (start["type"], start["phase"]) == ("cycle", "start")
        chat = ws.receive_json()
        assert (chat["type"], chat["user"], chat["text"], chat["filtered"]) == ("chat", "시청자", "보스 소환해줘", False)
        client.portal.call(lambda: orch.ingest_chat("active", [ChatMessage(user_id="b", nickname="t", text="시발 노잼")]))
        bad = ws.receive_json()
        assert bad["filtered"] and "시발" not in bad["text"]

        client.portal.call(lambda: orch.ingest_donation("active", Donation(user_id="c", nickname="큰손", amount=10000,
                                                                           text="보스 소환해줘")))
        assert ws.receive_json()["type"] == "donation"
        ev = ws.receive_json()
        assert ev["type"] == "event" and ev["donor"] == "큰손" and ev["donation_amount"] == 10000


def test_active_alias_follows_latest_session():
    app, state = build_app(collectors=False)
    orch = state.orch
    orch.active_session_id = "s1"
    orch.ingest_chat("active", [ChatMessage(user_id="u", text="힐 줘")])
    assert len(orch.sessions["s1"].buffer) == 1
    assert orch.resolve("active") == "s1" and orch.resolve("other") == "other"


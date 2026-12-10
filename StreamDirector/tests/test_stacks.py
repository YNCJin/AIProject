"""채팅 의도 스택: 채팅은 바로 발동하지 않고 쌓였다가, 결정 주기마다 가장 높은 스택 하나만 발동. 후원은 즉시."""

from streamdirector.pipeline.orchestrator import Orchestrator
from streamdirector.schemas import ChatMessage, Donation, Intent


def chat(user: str, text: str) -> ChatMessage:
    return ChatMessage(user_id=user, nickname=user, text=text)


async def test_chats_stack_and_highest_stack_fires_once():
    orch = Orchestrator()
    # 여러 번에 나눠 들어온 채팅: 힐 3명, 보스 2명 (같은 사람이 다른 윈도우에서 또 외쳐도 인원은 1명)
    r = await orch.stack_chats("s", [chat("a", "힐 줘"), chat("b", "보스 소환해줘")])
    assert r.status == "stacked" and r.event is None
    await orch.stack_chats("s", [chat("c", "체력 회복 좀"), chat("d", "보스 불러줘")])
    await orch.stack_chats("s", [chat("e", "힐 주세요"), chat("a", "힐 줘 제발")])

    s = orch.session("s")
    assert not s.events                                     # 아직 아무 이벤트도 발동하지 않음
    assert s.stacks[Intent.HEAL_PLAYER].votes > s.stacks[Intent.SPAWN_BOSS].votes
    assert len(s.stacks[Intent.HEAL_PLAYER].voters) == 3     # a 는 두 번 외쳤지만 1명

    result = await orch.decide("s")
    assert result.status == "event" and result.event.event_type == "heal_player"
    assert len(s.events) == 1 and not s.stacks              # 1위 하나만 발동, 스택은 비워짐
    assert result.event.supporters == 5                     # 이번 주기 참여 인원 전체

    assert await orch.decide("s") is None                   # 새 채팅이 없으면 다음 주기엔 아무 일 없음


async def test_abuse_and_chatter_do_not_stack():
    orch = Orchestrator()
    r = await orch.stack_chats("s", [chat("a", "시발 노잼"), chat("b", "ㅋㅋㅋ 재밌다")])
    assert r.status == "no_event" and not orch.session("s").stacks


async def test_donation_fires_immediately_without_stacking():
    orch = Orchestrator()
    await orch.stack_chats("s", [chat("a", "힐 줘")])
    r = await orch.ingest_donation("s", Donation(user_id="d", nickname="후원자", amount=1000, text="보스 소환해줘"))
    assert r["mode"] == "instant" and r["result"]["event"]["event_type"] == "spawn_boss"
    s = orch.session("s")
    assert Intent.HEAL_PLAYER in s.stacks and Intent.SPAWN_BOSS not in s.stacks   # 채팅 스택은 그대로 유지


async def test_cycle_markers_and_reflected_chat_log():
    import json

    from streamdirector.config import settings

    orch = Orchestrator()
    notices = []
    orch.chat_listeners.append(lambda kind, payload: notices.append((kind, payload)))

    orch.ingest_chat("s", [chat("a", "몹 더 보내줘"), chat("b", "ㅋㅋㅋ")])
    orch.ingest_chat("s", [chat("c", "몬스터 소환해줘"), chat("d", "힐 줘")])
    kinds = [k if k != "cycle" else f"cycle:{p['phase']}" for k, p in notices]
    assert kinds == ["cycle:start", "chat", "chat", "chat", "chat"]     # 시작 구분선은 첫 채팅 앞에 한 번만

    result = await orch.decide("s")                                      # 대기 중인 채팅도 마감 전에 반영
    assert result.status == "event" and result.event.event_type == "spawn_enemies"
    kind, end = notices[-1]
    assert kind == "cycle" and end["phase"] == "end" and end["status"] == "event"
    assert end["reflected_chats"] == 2 and end["tally"][0]["intent"] == "spawn_enemies"

    rec = json.loads((settings.log_dir / "reflected_chats.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert rec["status"] == "event" and rec["reflected_intent"] == "spawn_enemies"
    assert [c["text"] for c in rec["reflected_chats"]] == ["몹 더 보내줘", "몬스터 소환해줘"]
    assert "a" not in [c["user"] for c in rec["reflected_chats"]]        # 사용자 ID 는 해시로만

    # 요청 없는 잡담만 있었던 주기도 '반영할 요청 없음' 으로 닫힘
    orch.ingest_chat("s", [chat("e", "안녕하세요")])
    assert await orch.decide("s") is None
    assert notices[-1][1]["phase"] == "end" and notices[-1][1]["status"] == "none"


async def test_donation_without_request_summons_donation_boss():
    orch = Orchestrator()
    # 메시지 없음 / 요청이 아닌 메시지 -> 후원 전용 보스 (금액은 게임이 강도 계산에 사용)
    for text in ["", "항상 응원해요"]:
        r = await orch.ingest_donation("s", Donation(user_id=f"d{text}", nickname="후원자", amount=1000, text=text))
        ev = r["result"]["event"]
        assert r["mode"] == "instant" and ev["event_type"] == "spawn_boss"
        assert ev["source"] == "donation" and ev["donation_amount"] == 1000 and ev["donor"] == "후원자"
    # 요청이 담긴 메시지는 그 요청대로
    heal = await orch.ingest_donation("s", Donation(user_id="h", nickname="h", amount=1000, text="힐 줘"))
    assert heal["result"]["event"]["event_type"] == "heal_player"
    # 욕설 후원은 보스도 이벤트도 없음
    bad = await orch.ingest_donation("s", Donation(user_id="b", nickname="b", amount=1000, text="시발 노잼"))
    assert bad["result"]["status"] == "no_event"

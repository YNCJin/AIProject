"""파이프라인 오케스트레이터.

채팅: 수집 -> (CHAT_WINDOW_SEC 마다) [검열 에이전트] -> [데이터 확인] -> 의도별 스택 누적
      -> 반영 주기(첫 채팅부터 EVENT_DECISION_SEC=30초) 끝에 스택이 가장 높은 의도 하나
      -> 쿨다운/예산 -> [Gemini 이벤트 엔진] -> 이벤트 큐 -> 게임(MCP)
      반영 주기의 시작/끝은 채팅 오버레이(/ws)에 "cycle" 메시지로 알려 화면에 구분선을 띄운다
후원: 스택을 거치지 않고 즉시 발동 (쿨다운 무시)
      - 요청이 담긴 메시지("힐 줘" 등) -> [검열] -> [데이터 확인] -> 그 요청 이벤트
      - 메시지가 없거나 요청이 아닌 메시지("응원해요") -> 후원 전용 보스(재의 나방 여왕), 강도는 게임이 후원 금액으로 계산
      - 욕설·광고 메시지 -> 이벤트 없음
모든 실행 결과는 logs/ai_results.jsonl, 반영 주기마다 어떤 채팅이 반영됐는지는 logs/reflected_chats.jsonl (DB 저장 없음).
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import statistics
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from ..agents.moderation_agent import ModerationAgent
from ..agents.remote import RemoteModerationAgent
from ..config import settings
from ..logging_setup import anonymize, write_jsonl
from ..schemas import ChatMessage, Donation, EventType, GameEvent, GameState, Intent, PipelineResult
from .event_engine import EventEngine
from .validator import IntentTally, ValidatedBatch, validate_batch

log = logging.getLogger("streamdirector.orchestrator")


@dataclass
class IntentStack:
    """결정 주기 사이에 쌓이는 한 의도(이벤트)의 스택."""
    votes: float = 0.0
    voters: set[str] = field(default_factory=set)
    samples: list[str] = field(default_factory=list)
    chats: list[dict[str, Any]] = field(default_factory=list)   # 이 의도로 분류된 채팅 (로그용, user 는 해시)


@dataclass
class SessionState:
    session_id: str
    game_state: GameState = field(default_factory=GameState)
    buffer: list[ChatMessage] = field(default_factory=list)
    buffer_weights: dict[int, float] = field(default_factory=dict)
    events: deque[GameEvent] = field(default_factory=lambda: deque(maxlen=200))
    seq: int = 0
    last_event_at: dict[str, float] = field(default_factory=dict)
    event_times: deque[float] = field(default_factory=lambda: deque(maxlen=100))
    cond: asyncio.Condition = field(default_factory=asyncio.Condition)
    last_seen: float = field(default_factory=time.time)
    # 수집기(치지직/디스코드)가 보내준 최근 원본 채팅 수 - 대시보드용
    ingested: int = 0
    # 현재 윈도우의 첫 메시지 도착 시각 (고정 주기가 아니라 첫 채팅 기준으로 윈도우를 연다)
    window_started_at: float | None = None
    # 의도별 스택 (EVENT_DECISION_SEC 마다 가장 높은 의도를 발동하고 비움)
    stacks: dict[Intent, IntentStack] = field(default_factory=dict)
    stack_first_ts: float | None = None   # 스택에 처음 쌓인 채팅의 시각 (채팅~이벤트 지연 측정용)
    # 반영 주기: 첫 채팅이 들어오면 열리고, EVENT_DECISION_SEC 뒤 1위 이벤트를 발동하며 닫힌다
    cycle_id: int = 0
    cycle_open: bool = False
    cycle_started_at: float | None = None        # monotonic (주기 계산용)
    cycle_started_wall: float | None = None      # 실제 시각 (로그용)


class Orchestrator:
    def __init__(self, moderation: ModerationAgent | RemoteModerationAgent | None = None,
                 engine: EventEngine | None = None):
        if moderation is None:
            moderation = (RemoteModerationAgent(settings.moderation_agent_url)
                          if settings.moderation_agent_url else ModerationAgent())
        self.moderation = moderation
        self.engine = engine or EventEngine()
        self.sessions: dict[str, SessionState] = {}
        self.latencies_ms: deque[float] = deque(maxlen=1000)  # 파이프라인 처리 시간
        self.chat_to_event_ms: deque[float] = deque(maxlen=1000)  # 채팅 발생 ~ 이벤트 큐 적재
        self.counters = {"runs": 0, "events": 0, "no_event": 0, "throttled": 0, "errors": 0,
                         "messages": 0, "blocked_messages": 0}
        self._loop_task: asyncio.Task | None = None
        self._decision_task: asyncio.Task | None = None
        self._flush_tasks: set[asyncio.Task] = set()
        # 이벤트 발동 시 호출되는 콜백 (디스코드 알림, 오버레이 등)
        self.listeners: list[Any] = []
        # 외부 채팅 수집기(치지직/디스코드)가 채팅을 넣을 대상 게임 세션
        self.active_session_id = "default"
        # 채팅/후원이 들어올 때 호출되는 콜백 (게임 화면 채팅 오버레이 /ws 등)
        self.chat_listeners: list[Any] = []

    def resolve(self, session_id: str) -> str:
        """'active' 는 현재 방송 채팅이 연결된 게임 세션을 뜻한다 (디스코드 봇 등 외부 프로세스용)."""
        return self.active_session_id if session_id in ("", "active") else session_id

    def _notify_chat(self, kind: str, payload: Any) -> None:
        for cb in self.chat_listeners:
            try:
                cb(kind, payload)
            except Exception:
                log.exception("chat listener failed")

    # ------------------------------------------------------------------ 세션
    def session(self, session_id: str) -> SessionState:
        s = self.sessions.get(session_id)
        if s is None:
            s = self.sessions[session_id] = SessionState(session_id)
        s.last_seen = time.time()
        return s

    def update_game_state(self, session_id: str, state: GameState) -> None:
        self.session(session_id).game_state = state

    # ------------------------------------------------------------------ 입력
    def ingest_chat(self, session_id: str, messages: list[ChatMessage]) -> int:
        session_id = self.resolve(session_id)
        s = self.session(session_id)
        if messages and not s.cycle_open:
            self._open_cycle(s)
        for m in messages:
            self._notify_chat("chat", m)
        room = settings.max_messages_per_window * 2 - len(s.buffer)
        accepted = messages[: max(0, room)]
        if accepted and not s.buffer:
            s.window_started_at = time.monotonic()
        s.buffer.extend(accepted)
        s.ingested += len(messages)
        return len(accepted)

    async def ingest_donation(self, session_id: str, donation: Donation) -> dict[str, Any]:
        """후원은 스택을 거치지 않고 금액과 상관없이 즉시 발동.
        요청이 담긴 메시지면 그 요청, 메시지가 없거나 요청이 아니면 후원 전용 보스, 욕설·광고면 이벤트 없음."""
        session_id = self.resolve(session_id)
        self.session(session_id)
        self._notify_chat("donation", donation)
        if not donation.text.strip():
            result = await self._donation_boss(session_id, donation, "메시지 없는 후원")
            return {"mode": "instant", "result": result.model_dump()}
        msg = ChatMessage(user_id=donation.user_id, nickname=donation.nickname, text=donation.text,
                          ts=donation.ts, platform="donation")
        weight = min(1.0 + donation.amount / max(1, settings.donation_vote_unit), 20.0)
        result = await self.run_pipeline(session_id, [msg], {0: weight}, source="donation", donor=donation)
        rejected = result.moderation.get("rejected", {}) if result.moderation else {}
        blocked = any(rejected.get(k, 0) for k in ("ABUSE", "SPAM", "BLOCKED"))
        if result.status == "no_event" and not blocked:
            result = await self._donation_boss(session_id, donation, "요청이 없는 후원 메시지")
        return {"mode": "instant", "result": result.model_dump()}

    async def _donation_boss(self, session_id: str, donation: Donation, why: str) -> PipelineResult:
        """요청 없는 후원 -> 후원 전용 보스(재의 나방 여왕). 체력·피해·경험치는 게임이 후원 금액(1,000치즈 단위)으로 계산."""
        t0 = time.perf_counter()
        request_id = uuid.uuid4().hex[:12]
        s = self.session(session_id)
        lat: dict[str, float] = {}
        log_rec: dict[str, Any] = {"request_id": request_id, "session_id": session_id, "source": "donation",
                                   "input_messages": 1 if donation.text.strip() else 0,
                                   "donation": {"user": anonymize(donation.user_id), "amount": donation.amount,
                                                "text": donation.text},
                                   "game_state": s.game_state.model_dump()}
        throttle = self._throttle_reason(s, Intent.SPAWN_BOSS.value, "donation")
        if throttle:
            self.counters["throttled"] += 1
            return self._finish(log_rec, t0, lat, PipelineResult(
                request_id=request_id, session_id=session_id, event=None, status="throttled", detail=throttle))
        event = GameEvent(event_type=EventType.SPAWN_BOSS, intensity=3, count=1, overlay_text="후원의 불씨에 이끌려 나방 여왕이 나타났다!",
                          reason=f"후원 전용 보스 ({why})", source="donation",
                          donor=donation.nickname or anonymize(donation.user_id), donation_amount=donation.amount)
        await self._publish(s, event, request_id)
        return self._finish(log_rec, t0, lat, PipelineResult(
            request_id=request_id, session_id=session_id, event=event, status="event", detail=why))

    # ------------------------------------------------------------------ 윈도우 처리 (채팅 -> 스택)
    async def flush_window(self, session_id: str) -> PipelineResult | None:
        s = self.session(session_id)
        if not s.buffer:
            return None
        msgs, weights = s.buffer, s.buffer_weights
        s.buffer, s.buffer_weights, s.window_started_at = [], {}, None
        return await self.stack_chats(session_id, msgs, weights)

    async def stack_chats(self, session_id: str, messages: list[ChatMessage],
                          weights: dict[int, float] | None = None) -> PipelineResult:
        """검열·데이터 확인을 거친 채팅의 의도를 스택에 쌓기만 한다 (발동은 decision_loop 가 담당)."""
        t0 = time.perf_counter()
        request_id = uuid.uuid4().hex[:12]
        s = self.session(session_id)
        lat: dict[str, float] = {}
        log_rec: dict[str, Any] = {"request_id": request_id, "session_id": session_id, "source": "vote",
                                   "input_messages": len(messages), "game_state": s.game_state.model_dump()}
        self.counters["runs"] += 1
        self.counters["messages"] += len(messages)
        try:
            mod_summary, batch, accepted = await self._moderate_and_validate(session_id, messages, weights,
                                                                             s.game_state, lat, log_rec)
            for m in accepted:
                if m.intent != Intent.NONE:
                    s.stacks.setdefault(m.intent, IntentStack()).chats.append(
                        {"user": anonymize(m.user_id), "text": m.text, "weight": round(m.weight, 2)})
            if not batch.ok:
                return self._finish(log_rec, t0, lat, PipelineResult(
                    request_id=request_id, session_id=session_id, event=None, status="no_event",
                    detail=batch.reason, moderation=mod_summary, validation=batch.summary()))
            for t in batch.tallies:
                st = s.stacks.setdefault(t.intent, IntentStack())
                st.votes += t.votes
                st.voters.update(t.voter_ids)
                for text in t.samples:
                    if len(st.samples) < 5 and text not in st.samples:
                        st.samples.append(text)
            if messages and s.stack_first_ts is None:
                s.stack_first_ts = min(m.ts for m in messages)
            log_rec["stacks"] = self.stack_summary(s)
            return self._finish(log_rec, t0, lat, PipelineResult(
                request_id=request_id, session_id=session_id, event=None, status="stacked",
                detail="다음 결정 주기에 반영", moderation=mod_summary, validation=batch.summary()))
        except Exception as e:
            log.exception("stack error")
            self.counters["errors"] += 1
            return self._finish(log_rec, t0, lat, PipelineResult(
                request_id=request_id, session_id=session_id, event=None, status="error",
                detail=f"{type(e).__name__}: {e}"))

    @staticmethod
    def stack_summary(s: SessionState) -> dict[str, float]:
        return {i.value: round(st.votes, 2) for i, st in sorted(s.stacks.items(), key=lambda kv: -kv[1].votes)}

    # ------------------------------------------------------------------ 결정 주기 (스택 -> 이벤트)
    def _open_cycle(self, s: SessionState) -> None:
        s.cycle_id += 1
        s.cycle_open = True
        s.cycle_started_at = time.monotonic()
        s.cycle_started_wall = time.time()
        self._notify_chat("cycle", {"phase": "start", "session_id": s.session_id, "cycle": s.cycle_id,
                                    "decision_sec": settings.event_decision_sec})

    async def decide(self, session_id: str) -> PipelineResult | None:
        """반영 주기 마감: 스택이 가장 높은 의도 하나를 발동하고 스택을 비운다.
        어떤 채팅이 반영됐는지 logs/reflected_chats.jsonl 에 남기고, 채팅 오버레이에 주기 끝을 알린다."""
        s = self.session(session_id)
        # 마감 직전까지 들어온 채팅도 이번 주기에 포함 (대기 중인 채팅 묶음과 처리 중인 묶음을 먼저 끝냄)
        await self.flush_window(session_id)
        if self._flush_tasks:
            await asyncio.gather(*list(self._flush_tasks), return_exceptions=True)
        if not s.stacks and not s.cycle_open:
            return None
        cycle, started_wall = s.cycle_id, s.cycle_started_wall
        s.cycle_open, s.cycle_started_at, s.cycle_started_wall = False, None, None
        stacks, first_ts = s.stacks, s.stack_first_ts
        s.stacks, s.stack_first_ts = {}, None
        if not stacks:
            self._close_cycle(s, cycle, started_wall, None, [], "none", "반영할 요청 없음")
            return None

        total = sum(st.votes for st in stacks.values())
        all_voters = set().union(*(st.voters for st in stacks.values()))
        ranked = sorted(stacks.items(), key=lambda kv: (-kv[1].votes, -len(kv[1].voters), kv[0].value))
        intent, top = ranked[0]
        # 이벤트 엔진에는 1위 의도만 넘겨서 반드시 그 이벤트가 나오게 한다 (득표율은 전체 기준)
        batch = ValidatedBatch(
            ok=True, total_votes=total, total_voters=len(all_voters), game_state=s.game_state,
            tallies=[IntentTally(intent=intent, votes=top.votes, voters=len(top.voters),
                                 share=top.votes / total if total else 0, samples=top.samples)])

        t0 = time.perf_counter()
        request_id = uuid.uuid4().hex[:12]
        lat: dict[str, float] = {}
        log_rec: dict[str, Any] = {"request_id": request_id, "session_id": session_id, "source": "decision",
                                   "stacks": {i.value: round(st.votes, 2) for i, st in ranked},
                                   "game_state": s.game_state.model_dump()}
        try:
            result = await self._decide_and_publish(s, batch, "vote", None, request_id, t0, lat, log_rec, {},
                                                    first_ts)
        except Exception as e:
            log.exception("decision error")
            self.counters["errors"] += 1
            result = self._finish(log_rec, t0, lat, PipelineResult(
                request_id=request_id, session_id=session_id, event=None, status="error",
                detail=f"{type(e).__name__}: {e}"))
        self._close_cycle(s, cycle, started_wall, result, ranked, result.status, result.detail)
        return result

    def _close_cycle(self, s: SessionState, cycle: int, started_wall: float | None, result: PipelineResult | None,
                     ranked: list[tuple[Intent, IntentStack]], status: str, detail: str) -> None:
        """반영 주기 끝: 어떤 채팅이 반영됐는지 로그로 남기고 화면에 '게임 반영됨' 구분선을 띄운다."""
        event = result.event if result else None
        reflected = ranked[0] if ranked and status == "event" else None
        write_jsonl("reflected_chats", {
            "session_id": s.session_id,
            "cycle": cycle,
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(started_wall)) if started_wall else None,
            "decided_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "status": status,             # event(반영됨) | throttled(발동 한도로 보류) | none(요청 없음) | error
            "detail": detail,
            "event": {"seq": event.seq, "event_type": event.event_type.value, "variant": event.variant,
                      "overlay_text": event.overlay_text} if event else None,
            "reflected_intent": reflected[0].value if reflected else None,
            "reflected_chats": reflected[1].chats if reflected else [],
            "stacks": [{"intent": i.value, "votes": round(st.votes, 2), "voters": len(st.voters), "chats": st.chats}
                       for i, st in ranked],
        })
        self._notify_chat("cycle", {
            "phase": "end", "session_id": s.session_id, "cycle": cycle, "status": status,
            "overlay_text": event.overlay_text if event else "",
            "tally": [{"intent": i.value, "votes": round(st.votes, 2), "voters": len(st.voters)} for i, st in ranked],
            "reflected_chats": len(reflected[1].chats) if reflected else 0,
        })

    async def decision_loop(self) -> None:
        """반영 주기가 열린 지 EVENT_DECISION_SEC 가 지난 세션의 1위 이벤트를 발동."""
        tick = min(0.5, settings.event_decision_sec / 4)
        while True:
            await asyncio.sleep(tick)
            now = time.monotonic()
            for sid, s in list(self.sessions.items()):
                if s.cycle_open and s.cycle_started_at is not None \
                        and now - s.cycle_started_at >= settings.event_decision_sec:
                    try:
                        await self.decide(sid)
                    except Exception:
                        log.exception("decision failed for %s", sid)

    async def window_loop(self) -> None:
        """첫 채팅 도착 후 window_sec 가 지나면 해당 세션 윈도우를 마감·처리 (어떤 채팅도 window_sec 이상 대기하지 않음)."""
        tick = min(0.1, settings.window_sec / 4)
        while True:
            await asyncio.sleep(tick)
            now = time.monotonic()
            for sid, s in list(self.sessions.items()):
                if s.buffer and s.window_started_at is not None and now - s.window_started_at >= settings.window_sec:
                    task = asyncio.create_task(self._safe_flush(sid))
                    self._flush_tasks.add(task)
                    task.add_done_callback(self._flush_tasks.discard)
                    s.window_started_at = None  # 중복 마감 방지
            # 1시간 이상 비활성 세션 정리
            now = time.time()
            for sid, s in list(self.sessions.items()):
                if now - s.last_seen > 3600 and not s.buffer and not s.stacks:
                    del self.sessions[sid]

    async def _safe_flush(self, sid: str) -> None:
        try:
            await self.flush_window(sid)
        except Exception:
            log.exception("window flush failed for %s", sid)

    def start(self) -> None:
        if self._loop_task is None or self._loop_task.done():
            self._loop_task = asyncio.create_task(self.window_loop())
        if self._decision_task is None or self._decision_task.done():
            self._decision_task = asyncio.create_task(self.decision_loop())

    async def stop(self) -> None:
        for task in (self._loop_task, self._decision_task):
            if task:
                task.cancel()
        if isinstance(self.moderation, RemoteModerationAgent):
            await self.moderation.close()

    # ------------------------------------------------------------------ 핵심 파이프라인
    async def run_pipeline(self, session_id: str, messages: list[ChatMessage], weights: dict[int, float] | None = None,
                           source: str = "vote", donor: Donation | None = None,
                           game_state: GameState | None = None) -> PipelineResult:
        t0 = time.perf_counter()
        request_id = uuid.uuid4().hex[:12]
        s = self.session(session_id)
        if game_state is not None:
            s.game_state = game_state
        gs = s.game_state
        lat: dict[str, float] = {}
        log_rec: dict[str, Any] = {"request_id": request_id, "session_id": session_id, "source": source,
                                   "input_messages": len(messages), "game_state": gs.model_dump()}
        if donor:
            log_rec["donation"] = {"user": anonymize(donor.user_id), "amount": donor.amount, "text": donor.text}
        self.counters["runs"] += 1
        self.counters["messages"] += len(messages)

        try:
            mod_summary, batch, _ = await self._moderate_and_validate(session_id, messages, weights, gs, lat, log_rec)
            if not batch.ok:
                return self._finish(log_rec, t0, lat, PipelineResult(
                    request_id=request_id, session_id=session_id, event=None, status="no_event",
                    detail=batch.reason, moderation=mod_summary, validation=batch.summary()))
            earliest = min(m.ts for m in messages) if messages else None
            return await self._decide_and_publish(s, batch, source, donor, request_id, t0, lat, log_rec,
                                                  mod_summary, earliest)
        except Exception as e:
            log.exception("pipeline error")
            self.counters["errors"] += 1
            return self._finish(log_rec, t0, lat, PipelineResult(
                request_id=request_id, session_id=session_id, event=None, status="error",
                detail=f"{type(e).__name__}: {e}"))

    async def _moderate_and_validate(self, session_id: str, messages: list[ChatMessage],
                                     weights: dict[int, float] | None, gs: GameState,
                                     lat: dict[str, float],
                                     log_rec: dict[str, Any]) -> tuple[dict[str, Any], ValidatedBatch, list]:
        # 1) 검열 에이전트
        t = time.perf_counter()
        mod = await self.moderation.moderate(messages, weights, session_id=session_id)
        lat["moderation"] = round((time.perf_counter() - t) * 1000, 2)
        self.counters["blocked_messages"] += sum(mod.rejected_counts.get(k, 0)
                                                 for k in ("ABUSE", "SPAM", "BLOCKED"))
        mod_summary = {"total": mod.total, "accepted": len(mod.accepted), "rejected": mod.rejected_counts,
                       "llm_used": mod.llm_used}

        # 2) 데이터 확인 (의도별 득표 집계)
        t = time.perf_counter()
        batch = validate_batch(mod, gs)
        lat["validation"] = round((time.perf_counter() - t) * 1000, 2)
        log_rec.update(moderation=mod_summary, validation=batch.summary())
        return mod_summary, batch, mod.accepted

    async def _decide_and_publish(self, s: SessionState, batch: ValidatedBatch, source: str,
                                  donor: Donation | None, request_id: str, t0: float, lat: dict[str, float],
                                  log_rec: dict[str, Any], mod_summary: dict[str, Any],
                                  earliest_ts: float | None) -> PipelineResult:
        # 3) 쿨다운 / 개입 예산 (LLM 호출 전에 검사해 비용 절약)
        throttle = self._throttle_reason(s, batch.top.intent.value if batch.top else "", source)
        if throttle:
            self.counters["throttled"] += 1
            return self._finish(log_rec, t0, lat, PipelineResult(
                request_id=request_id, session_id=s.session_id, event=None, status="throttled",
                detail=throttle, moderation=mod_summary, validation=batch.summary()))

        # 4) Gemini 이벤트 생성 + 클램핑
        t = time.perf_counter()
        event, meta = await self.engine.generate(batch, source=source, donor_text=donor.text if donor else "")
        lat["llm"] = round((time.perf_counter() - t) * 1000, 2)
        log_rec["llm"] = meta
        if donor:
            event.donor = donor.nickname or anonymize(donor.user_id)
            event.donation_amount = donor.amount

        # 5) 이벤트 큐 적재 + 대기 중인 게임 클라이언트 깨우기
        await self._publish(s, event, request_id)
        if earliest_ts is not None:
            self.chat_to_event_ms.append((time.time() - earliest_ts) * 1000)
        return self._finish(log_rec, t0, lat, PipelineResult(
            request_id=request_id, session_id=s.session_id, event=event, status="event",
            moderation=mod_summary, validation=batch.summary()))

    def _throttle_reason(self, s: SessionState, intent: str, source: str) -> str:
        now = time.time()
        while s.event_times and now - s.event_times[0] > 60:
            s.event_times.popleft()
        budget = settings.max_events_per_minute + (2 if source == "donation" else 0)
        if len(s.event_times) >= budget:
            return f"intervention budget exceeded ({budget}/min)"
        if source != "donation":  # 고액 후원은 쿨다운 무시
            last = s.last_event_at.get(intent, 0)
            if now - last < settings.event_cooldown_sec:
                return f"cooldown for {intent}: {settings.event_cooldown_sec - (now - last):.1f}s left"
        return ""

    async def _publish(self, s: SessionState, event: GameEvent, request_id: str) -> None:
        s.seq += 1
        event.seq = s.seq
        event.event_id = request_id
        s.events.append(event)
        now = time.time()
        s.event_times.append(now)
        from .event_engine import INTENT_TO_EVENT  # 쿨다운 키는 의도 기준
        for intent, (et, variant) in INTENT_TO_EVENT.items():
            if et == event.event_type and (et != EventType.ENEMY_SPEED or variant == event.variant):
                s.last_event_at[intent.value] = now
        self.counters["events"] += 1
        async with s.cond:
            s.cond.notify_all()
        for cb in self.listeners:
            try:
                r = cb(s.session_id, event)
                if inspect.isawaitable(r):
                    asyncio.create_task(r)
            except Exception:
                log.exception("event listener failed")

    def _finish(self, rec: dict[str, Any], t0: float, lat: dict[str, float], result: PipelineResult) -> PipelineResult:
        lat["total"] = round((time.perf_counter() - t0) * 1000, 2)
        result.latency_ms = lat
        self.latencies_ms.append(lat["total"])
        if result.status == "no_event":
            self.counters["no_event"] += 1
        rec.update(status=result.status, detail=result.detail, latency_ms=lat,
                   event=result.event.model_dump() if result.event else None)
        write_jsonl("ai_results", rec)
        return result

    # ------------------------------------------------------------------ 출력
    async def poll_events(self, session_id: str, since_seq: int = 0, wait_ms: int = 0) -> list[GameEvent]:
        """since_seq 이후 이벤트 반환. wait_ms>0 이면 새 이벤트가 생길 때까지 최대 그만큼 대기(롱폴링)."""
        s = self.session(self.resolve(session_id))

        def newer() -> list[GameEvent]:
            return [e for e in s.events if e.seq > since_seq]

        found = newer()
        if found or wait_ms <= 0:
            return found
        try:
            async with s.cond:
                await asyncio.wait_for(s.cond.wait_for(lambda: bool(newer())), timeout=wait_ms / 1000)
        except TimeoutError:
            pass
        return newer()

    async def block_user(self, user_id: str) -> None:
        r = self.moderation.block_user(user_id)
        if inspect.isawaitable(r):
            await r

    async def unblock_user(self, user_id: str) -> None:
        r = self.moderation.unblock_user(user_id)
        if inspect.isawaitable(r):
            await r

    def metrics(self) -> dict[str, Any]:
        def pct(values: deque[float], p: float) -> float | None:
            if not values:
                return None
            v = sorted(values)
            return round(v[min(len(v) - 1, int(len(v) * p))], 2)

        mod_stats = dict(getattr(self.moderation, "stats", {}))
        total_msgs = self.counters["messages"] or 1
        eng = self.engine.stats
        return {
            "counters": self.counters,
            "pipeline_latency_ms": {"p50": pct(self.latencies_ms, 0.5), "p95": pct(self.latencies_ms, 0.95),
                                    "max": max(self.latencies_ms) if self.latencies_ms else None,
                                    "mean": round(statistics.fmean(self.latencies_ms), 2) if self.latencies_ms else None},
            "chat_to_event_ms": {"p50": pct(self.chat_to_event_ms, 0.5), "p95": pct(self.chat_to_event_ms, 0.95)},
            "block_rate": round(self.counters["blocked_messages"] / total_msgs, 4),
            "engine": eng,
            # 모델이 응답한 것 중 스키마를 지킨 비율 (타임아웃/네트워크 오류는 제외)
            "schema_compliance": round(1 - eng["schema_violations"] / eng["llm_responses"], 4)
            if eng["llm_responses"] else None,
            "moderation": mod_stats,
            "sessions": {sid: {"buffered": len(s.buffer), "events": s.seq, "ingested": s.ingested,
                               "stacks": self.stack_summary(s)}
                         for sid, s in self.sessions.items()},
        }

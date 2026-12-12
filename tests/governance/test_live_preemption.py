"""The engine stops what it is spending on when the user starts talking (PR B2).

Real implementations throughout: the real pool and its Slice 246 resumable
yield, the real ledger in a temp folder, the real Anthropic SDK over a mock
transport, and a real aiohttp client and loopback server standing in for
DoubleWord. Nothing reaches a provider.
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import sqlite3
from types import SimpleNamespace

import pytest

httpx = pytest.importorskip("httpx")
anthropic = pytest.importorskip("anthropic")

from backend.core import spend_ledger as sl  # noqa: E402
from backend.core import spend_pools  # noqa: E402
from backend.core import voice_activity  # noqa: E402
from backend.core import voice_brain_lane as lane  # noqa: E402
from backend.core.ouroboros.governance import live_preemption as lp  # noqa: E402
from backend.core.ouroboros.governance import metered_claude as mc  # noqa: E402
from backend.core.ouroboros.governance import metered_doubleword as md  # noqa: E402
from backend.core.ouroboros.governance import paid_lanes  # noqa: E402
from backend.core.ouroboros.governance import preemption as pre  # noqa: E402
from backend.core.ouroboros.governance.aegis_provider_bridge import make_async_anthropic_client  # noqa: E402
from backend.core.ouroboros.governance.background_agent_pool import BackgroundAgentPool, BackgroundOp  # noqa: E402
from backend.core.ouroboros.governance.op_context import OperationContext  # noqa: E402
from tests.governance.test_metered_doubleword import FakeDoubleWord, chat_body  # noqa: E402

CLAUDE = "claude-haiku-5-5"


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    from tests.support import fake_credentials as fake
    path = tmp_path / "spend" / "ledger.db"
    monkeypatch.setattr(sl, "ledger_path", lambda: path)
    monkeypatch.setenv("ANTHROPIC_API_KEY", fake.ANTHROPIC_KEY)
    monkeypatch.setenv("DOUBLEWORD_API_KEY", "dw-test-key-not-real")
    monkeypatch.setenv(paid_lanes.MASTER_ENV, "true")
    for env in ("JARVIS_CLAUDE_ENABLED", "JARVIS_DW_ENABLED", "JARVIS_PROVIDER_CLAUDE_DISABLED",
                "JARVIS_PROVIDER_DW_DISABLED", "JARVIS_CLAUDE_DAILY_CAP_USD", "JARVIS_DW_DAILY_CAP_USD",
                "JARVIS_AEGIS_URL", "JARVIS_AEGIS_ENABLED", sl.BUDGET_TZ_ENV, "JARVIS_SPEND_HOLD_TTL_S",
                "JARVIS_HUMAN_PREEMPTION_ENABLED"):
        monkeypatch.delenv(env, raising=False)
    paid_lanes.reset_for_tests()
    spend_pools.reset_for_tests()
    lp.reset_for_tests()
    pre.reset_preemptions()
    voice_activity.reset()
    yield path
    asyncio.run(sl.close_ledger())
    paid_lanes.reset_for_tests()
    spend_pools.reset_for_tests()
    voice_activity.reset()
    pre.reset_preemptions()


class Live:
    """The voice loop's live signal, as a test sets it."""

    def __init__(self) -> None:
        self.why = ""

    def __call__(self) -> str:
        return self.why


@pytest.fixture
def live(ledger):
    signal = Live()
    spend_pools.live_signal(signal)
    return signal


def holds(path):
    if not path.exists():
        return []
    db = sqlite3.connect(str(path))
    try:
        return [(state, job, json.loads(detail or "{}")) for state, job, detail in
                db.execute("SELECT state, job, detail FROM holds ORDER BY rowid")]
    finally:
        db.close()


def hanging_claude(started: asyncio.Event):
    """A transport that takes the request and never answers."""
    async def handler(request):
        started.set()
        await asyncio.Event().wait()
    return make_async_anthropic_client(api_key="test-key", max_retries=0,
                                       http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


async def ask_claude(client):
    return await client.messages.create(model=CLAUDE, max_tokens=64,
                                        messages=[{"role": "user", "content": "plan the fix"}])


# ================================================================== the registry
def test_a_call_outside_an_operation_is_not_registered():
    async def scenario():
        with lp.inflight() as entry:
            return entry
    assert asyncio.run(scenario()) is None


def test_only_its_own_stop_becomes_the_yield_and_another_cancellation_wins():
    async def scenario():
        with lp.bound("op-1"):
            async def call():
                with lp.inflight() as entry:
                    try:
                        await asyncio.Event().wait()
                    except asyncio.CancelledError as exc:
                        swap = lp.yielded(entry, exc)
                        if swap is not None:
                            raise swap from None
                        raise
            ours = asyncio.ensure_future(call())
            await asyncio.sleep(0)
            assert lp.in_flight("op-1") == 1
            assert lp.preempt("op-1") == 1
            with pytest.raises(pre.OperationPreemptedError):
                await ours
            assert lp.in_flight("op-1") == 0                 # gone with its call
            both = asyncio.ensure_future(call())
            await asyncio.sleep(0)
            lp.preempt("op-1")
            both.cancel()                                    # a shutdown, at the same time
            with pytest.raises(asyncio.CancelledError):
                await both
            plain = asyncio.ensure_future(call())
            await asyncio.sleep(0)
            plain.cancel()                                   # not ours at all
            with pytest.raises(asyncio.CancelledError):
                await plain
    asyncio.run(scenario())


def test_a_stop_is_asked_once_and_on_the_calls_own_loop():
    async def scenario():
        hits = []
        with lp.bound("op-2"):
            with lp.inflight(stop=lambda: hits.append("stopped")):
                assert lp.preempt("op-2") == 1
                assert lp.preempt("op-2") == 0               # already asked
                await asyncio.sleep(0)
        return hits
    assert asyncio.run(scenario()) == ["stopped"]


def test_the_ids_bound_reach_the_tasks_an_operation_starts():
    async def scenario():
        with lp.bound("op-3"):
            return await asyncio.ensure_future(asyncio.sleep(0, result=lp.current_op()))
    assert asyncio.run(scenario()) == "op-3"
    assert lp.current_op() == ""


# ================================================================== a Claude call in flight
def test_a_claude_call_in_flight_stops_settles_and_yields(ledger):
    async def scenario():
        started = asyncio.Event()
        client = hanging_claude(started)
        with lp.bound("op-claude"):
            mc.enter("plan", "op:op-claude", asked=False)
            call = asyncio.ensure_future(ask_claude(client))
            await started.wait()
            assert lp.preempt("op-claude") == 1
            with pytest.raises(pre.OperationPreemptedError):
                await call
    asyncio.run(scenario())
    [(state, job, detail)] = holds(ledger)
    assert (state, job) == ("settled", "ouroboros:plan")                       # it left: settled, not released
    assert detail.get("settled_at", "").startswith("cut short")               # at its prompt and what it wrote


def test_work_a_person_asked_for_is_never_stopped(ledger):
    async def scenario():
        started = asyncio.Event()
        client = hanging_claude(started)
        with lp.bound("op-asked"):
            mc.enter("plan", "op:op-asked", asked=True)
            call = asyncio.ensure_future(ask_claude(client))
            await started.wait()
            stopped = lp.preempt("op-asked")
            call.cancel()
            with pytest.raises(asyncio.CancelledError):
                await call
            return stopped
    assert asyncio.run(scenario()) == 0


# ================================================================== a DoubleWord call in flight
def run_dw(fake, scenario):
    from aiohttp.test_utils import TestServer

    async def go():
        server = TestServer(fake.app())
        await server.start_server()
        try:
            async with md.open_session() as session:
                return await scenario(session, str(server.make_url("/v1")))
        finally:
            await server.close()
            for task in list(md._finishing):
                await task
    return asyncio.run(go())


def test_a_doubleword_stream_handed_back_is_stopped_at_its_readers_next_read(ledger):
    fake = FakeDoubleWord()

    async def scenario(session, base):
        fake.hold_back = asyncio.Event()
        with lp.bound("op-dw"):
            mc.enter("generate", "op:op-dw", asked=False)
            async with session.post(f"{base}/chat/completions", json=chat_body(stream=True)) as resp:
                first = await resp.content.readline()
                assert lp.in_flight("op-dw") == 1
                assert lp.preempt("op-dw") == 1
                with pytest.raises(pre.OperationPreemptedError):
                    while True:
                        if not await resp.content.readline():
                            break
            return first
    first = run_dw(fake, scenario)
    assert b"Hel" in first
    [(state, job, detail)] = holds(ledger)
    assert (state, job) == ("settled", "ouroboros:generate")
    assert detail.get("settled_at", "").startswith("cut short") and detail["usage"]["output"] == len("Hel")


def test_a_doubleword_call_waiting_for_its_answer_is_stopped_too(ledger):
    class Slow(FakeDoubleWord):
        async def chat(self, request):
            self.seen.append(("POST", request.path, await request.json()))
            await asyncio.Event().wait()

    fake = Slow()

    async def scenario(session, base):
        with lp.bound("op-dw2"):
            mc.enter("generate", "op:op-dw2", asked=False)
            call = asyncio.ensure_future(session.post(f"{base}/chat/completions", json=chat_body()))
            while not fake.seen:
                await asyncio.sleep(0.01)
            lp.preempt("op-dw2")
            with pytest.raises(pre.OperationPreemptedError):
                await call
    run_dw(fake, scenario)
    assert holds(ledger)[0][0] == "settled"


# ================================================================== a call the ledger holds back
def test_a_call_held_back_while_the_user_is_served_is_a_yield_not_a_failure(ledger, live):
    live.why = "hearing the user"
    wire = []

    async def scenario():
        client = make_async_anthropic_client(api_key="test-key", max_retries=0, http_client=httpx.AsyncClient(
            transport=httpx.MockTransport(lambda request: wire.append(request) or httpx.Response(500))))
        with lp.bound("op-held"):
            mc.enter("generate", "op:op-held", asked=False)
            with pytest.raises(pre.OperationPreemptedError):
                await ask_claude(client)
        # Outside an operation it is the seam's own fault, and says why.
        mc.enter("generate", "", asked=False)
        with pytest.raises(lane.BrainFault) as fault:
            await ask_claude(client)
        return fault.value
    fault = asyncio.run(scenario())
    assert fault.kind == "yield_to_live" and fault.waits_s > 0
    assert wire == [] and holds(ledger) == []                                 # nothing sent, nothing held
    assert "yield_to_live" in lane.STANDING_FAULTS


def test_a_refusal_that_is_not_about_the_user_is_still_the_spending_cap(ledger, monkeypatch):
    monkeypatch.setenv("JARVIS_CLAUDE_DAILY_CAP_USD", "0.000001")

    async def scenario():
        client = make_async_anthropic_client(api_key="test-key", max_retries=0, http_client=httpx.AsyncClient(
            transport=httpx.MockTransport(lambda request: httpx.Response(500))))
        with lp.bound("op-cap"):
            mc.enter("generate", "op:op-cap", asked=False)
            with pytest.raises(lane.BrainFault) as fault:
                await ask_claude(client)
        return fault.value
    assert asyncio.run(scenario()).kind == "spend_cap"


# ================================================================== the pool
def ctx(desc="fix the press wait", source="ai_miner", op_id=None):
    made = OperationContext.create(target_files=("backend/core/app_hands.py",), description=desc,
                                   signal_source=source)
    return dataclasses.replace(made, op_id=op_id) if op_id else made


def running(pool, context):
    pool._ops[context.op_id] = BackgroundOp(op_id=context.op_id, goal="g", context=context, status="running")


def test_the_pool_asks_only_ops_that_yield_and_never_past_their_ceiling(ledger, live):
    pool = BackgroundAgentPool(orchestrator=SimpleNamespace(), pool_size=1, queue_size=16)
    pool._running = True
    engine, asked_for, human = ctx(op_id="engine-op"), ctx(source="voice_human", op_id="asked-op"), \
        ctx(source="voice_human", op_id="human-op")
    for c in (engine, asked_for, human):
        running(pool, c)
    assert pool._preempt_for_live() == []                                    # nobody is being served
    live.why = "hearing the user"
    assert pool._preempt_for_live() == ["engine-op"]
    assert pre.is_preemption_requested("engine-op")                          # at its next round boundary too
    assert pool._preempt_for_live() == []                                    # asked already
    ceiling = spend_pools.pool_of(mc.JOB_PREFIX).live_preemptions_max
    assert ceiling > 0
    pool._live_asked.clear()
    pool._live_yields["engine-op"] = ceiling
    assert pool._preempt_for_live() == []                                    # yielded enough: it finishes


def test_what_the_policy_says_a_person_asked_for_is_never_stopped(ledger, live, monkeypatch):
    """Not a human op by its source, but the policy (spend_pools.asked_by_a_person)
    names its source as a person's request: it is the user's own work."""
    monkeypatch.setattr(spend_pools, "asked_by_a_person", lambda source: source == "trace_goal")
    pool = BackgroundAgentPool(orchestrator=SimpleNamespace(), pool_size=1, queue_size=16)
    pool._running = True
    running(pool, ctx(source="trace_goal", op_id="asked-by-policy"))
    running(pool, ctx(op_id="engine-op"))
    live.why = "hearing the user"
    assert pool._preempt_for_live() == ["engine-op"]


def test_with_no_ceiling_declared_nothing_is_stopped_mid_way(ledger, live, monkeypatch):
    real = spend_pools.pools()
    monkeypatch.setattr(spend_pools, "pools", lambda: {
        name: dataclasses.replace(p, live_preemptions_max=0) for name, p in real.items()})
    pool = BackgroundAgentPool(orchestrator=SimpleNamespace(), pool_size=1, queue_size=16)
    pool._running = True
    running(pool, ctx(op_id="engine-op"))
    live.why = "hearing the user"
    assert pool._preempt_for_live() == []


def completed(pool, ctx_id):
    return any(str(getattr(op.context, "op_id", "")) == ctx_id and op.status == "completed"
               for op in pool._ops.values())


class Orchestrator:
    """Runs an op as the engine would: one paid call (DoubleWord, on the
    metered session), which hangs the first time it is made."""

    def __init__(self, base, session, fake):
        self.base, self.session, self.fake, self.runs = base, session, fake, []

    async def run(self, context):
        self.runs.append(context.op_id)
        mc.enter("generate", mc.goal_of(context), asked=False)
        async with self.session.post(f"{self.base}/chat/completions", json=chat_body(stream=True)) as resp:
            async for _line in resp.content:
                pass
        return context


def test_end_to_end_the_user_starts_talking_and_the_op_yields_then_resumes_and_finishes(ledger, live):
    """The real pool: an op's stream is under way; the voice leaves idle while a
    live session is confirmed; the stream stops and is settled; the op is
    re-ingested with its context; it waits while the user is served; once they
    are not, it runs again and finishes."""
    fake = FakeDoubleWord()

    async def scenario(session, base):
        fake.hold_back = asyncio.Event()
        orch = Orchestrator(base, session, fake)
        pool = BackgroundAgentPool(orchestrator=orch, pool_size=1, queue_size=16)
        await pool.start()
        try:
            work = ctx(op_id="e2e-op")
            await pool.submit(work)
            while not fake.seen:
                await asyncio.sleep(0.01)
            live.why = "hearing the user"
            voice_activity.note(voice_activity.HEARING)          # the push: the pool asks on its own loop
            while pool._live_yields.get("e2e-op", 0) == 0:
                await asyncio.sleep(0.01)
            assert holds(ledger)[0][0] == "settled"               # what it used, settled
            await asyncio.sleep(0.2)
            assert orch.runs == ["e2e-op"]                         # waits while the user is served
            fake.hold_back.set()                                   # the next run streams to its end
            live.why = ""
            voice_activity.note(voice_activity.IDLE)
            while len(orch.runs) < 2 or not completed(pool, "e2e-op"):
                await asyncio.sleep(0.01)
            return orch.runs
        finally:
            await pool.stop()

    runs = run_dw(fake, scenario)
    assert runs == ["e2e-op", "e2e-op"]                                   # the same op, resumed
    states = [state for state, _job, _detail in holds(ledger)]
    assert states == ["settled", "settled"]


def test_a_finished_op_leaves_no_yield_behind(ledger, live):
    """Asked to yield, but it finished before it reached a boundary: the request
    is withdrawn, so a later run of the same op is not stopped by it."""
    async def scenario():
        class Quick:
            async def run(self, context):
                return context
        pool = BackgroundAgentPool(orchestrator=Quick(), pool_size=1, queue_size=16)
        await pool.start()
        try:
            pool._live_asked.add("quick-op")
            pre.request_preemption("quick-op")
            await pool.submit(ctx(op_id="quick-op"))
            while not any(op.status == "completed" for op in pool._ops.values()):
                await asyncio.sleep(0.01)
        finally:
            await pool.stop()
        return pool
    pool = asyncio.run(scenario())
    assert not pre.is_preemption_requested("quick-op") and "quick-op" not in pool._live_asked


def test_the_voice_listener_is_released_when_the_pool_stops(ledger):
    async def scenario():
        pool = BackgroundAgentPool(orchestrator=SimpleNamespace(), pool_size=1, queue_size=16)
        await pool.start()
        armed = len(voice_activity._listeners)
        await pool.stop()
        return armed, len(voice_activity._listeners)
    armed, after = asyncio.run(scenario())
    assert armed == 1 and after == 0


def test_a_claude_stream_in_flight_stops_settles_at_its_first_frame_and_yields(ledger):
    """The stream has said its prompt's size (message_start) and a word; it is
    stopped while waiting for the next: settled at that prompt and that word."""
    def sse(event):
        return f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode()

    first_frame = {"type": "message_start", "message": {
        "id": "msg_1", "type": "message", "role": "assistant", "model": CLAUDE, "content": [],
        "stop_reason": None, "stop_sequence": None,
        "usage": {"input_tokens": 321, "output_tokens": 1, "cache_read_input_tokens": 0,
                  "cache_creation_input_tokens": 0}}}
    said = asyncio.Event()

    async def body():
        yield sse(first_frame)
        yield sse({"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}})
        yield sse({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Step"}})
        said.set()
        await asyncio.Event().wait()

    async def handler(request):
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body())

    async def scenario():
        client = make_async_anthropic_client(api_key="test-key", max_retries=0,
                                             http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        with lp.bound("op-stream"):
            mc.enter("review", "op:op-stream", asked=False)

            async def read():
                async with client.messages.stream(model=CLAUDE, max_tokens=64,
                                                  messages=[{"role": "user", "content": "review"}]) as stream:
                    async for _text in stream.text_stream:
                        pass
            call = asyncio.ensure_future(read())
            await said.wait()
            await asyncio.sleep(0.05)
            assert lp.preempt("op-stream") == 1
            with pytest.raises(pre.OperationPreemptedError):
                await call
    asyncio.run(scenario())
    [(state, job, detail)] = holds(ledger)
    assert (state, job) == ("settled", "ouroboros:review")
    assert detail["usage"]["input"] == 321                                     # the provider's own count

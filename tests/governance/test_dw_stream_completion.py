"""The shared DoubleWord streaming core (voice step 3): the one SSE line
reader every DW stream uses, streamed tool-call assembly, and
``DoublewordProvider.stream_completion`` -- the conversational stream built
from the provider's own transport and failure owners. Plus the shared tool
loop (``run_tool_loop``) and the orchestrator's step hooks it drives.

Real HTTP on loopback (tests.core.dw_stub); no network, no model.
"""
from __future__ import annotations

import asyncio
import sys
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from backend.core.ouroboros.governance import reasoning_stream as rs  # noqa: E402
from tests.core.dw_stub import StubDW, call, chunk, done, keepalive, malformed, refuse, say, sleep  # noqa: E402


@pytest.fixture(autouse=True)
def _held_by_the_seam(monkeypatch):
    """These are tests of the stream below the paid seam (tests.support.paid_seam_stand_in)."""
    from tests.support.paid_seam_stand_in import held_already
    held_already(monkeypatch)


# ------------------------------------------------------------------ SSE lines
@pytest.mark.parametrize("line,expected", [
    (b"data: [DONE]\n", rs.SSE_DONE),
    (b"data:[DONE]", rs.SSE_DONE),
    (b": keep-alive\n", rs.SSE_SKIP),
    (b"\n", rs.SSE_SKIP),
    (b"event: message\n", rs.SSE_SKIP),
    (b"data: {broken\n", rs.SSE_MALFORMED),
    (b"data: [1, 2]\n", rs.SSE_MALFORMED),
    ("data: {\"a\": 1}", {"a": 1}),
    (b'data:{"choices": []}', {"choices": []}),
])
def test_one_line_parser(line, expected):
    assert rs.parse_sse_line(line) == expected if isinstance(expected, dict) else \
        rs.parse_sse_line(line) is expected


def test_streamed_tool_calls_are_assembled_from_fragments():
    asm = rs.ToolCallAssembler()
    assert not asm.feed({"content": "hi"})
    asm.feed({"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "delegate", "arguments": ""}}]})
    for piece in ('{"task": "em', 'ail Sam", "sa', 'y": "ok"}'):
        asm.feed({"tool_calls": [{"index": 0, "function": {"arguments": piece}}]})
    asm.feed({"tool_calls": [{"index": 1, "id": "c2", "function": {"name": "x", "arguments": "{}"}}]})
    first, second = asm.calls()
    assert first.call_id == "c1" and first.name == "delegate"
    assert first.parsed_arguments() == {"task": "email Sam", "say": "ok"}
    assert second.parsed_arguments() == {}
    broken = rs.StreamedToolCall(index=0, name="d", arguments='{"task": "x"')
    with pytest.raises(ValueError):
        broken.parsed_arguments()
    with pytest.raises(ValueError):
        rs.StreamedToolCall(index=0, name="d", arguments="[1]").parsed_arguments()


# ------------------------------------------------------------------ the provider
@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    for name in ("JARVIS_AEGIS_URL", "JARVIS_AEGIS_BOOTSTRAP_PSK", "HTTP_PROXY", "HTTPS_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("JARVIS_PAID_LANES_ENABLED", "true")
    monkeypatch.setenv("DOUBLEWORD_API_KEY", "stub-key")
    from backend.core.ouroboros.governance import paid_lanes
    paid_lanes.reset_for_tests()
    yield
    paid_lanes.reset_for_tests()


async def collect(provider, body, **kw):
    events = []
    gen = provider.stream_completion(body, caller_id="t", **kw)
    try:
        async for event in gen:
            events.append(event)
    finally:
        await gen.aclose()
    return events


def provider_at(url):
    from backend.core.ouroboros.governance.doubleword_provider import DoublewordProvider
    return DoublewordProvider(api_key="stub-key", base_url=url)


def run(coro):
    return asyncio.run(coro)


def test_a_stream_yields_thinking_and_answer_and_ends_with_its_tool_calls(env):
    async def go():
        async with StubDW() as dw:
            dw.script("plan", call("run_steps", {"steps": []}, think="hmm", content="ok "))
            p = provider_at(dw.url)
            try:
                events = await collect(p, {"model": "test/deep", "messages": [], "max_tokens": 9},
                                       first_chunk_timeout_s=5)
            finally:
                await p.close()
            return events, dw.exchanges[0].body
    events, body = run(go())
    assert [e.reasoning for e in events if e.reasoning] == ["hmm"]
    assert "".join(e.content for e in events) == "ok "
    final = events[-1]
    assert final.final and final.finish_reason == "tool_calls" and final.usage["completion_tokens"] == 20
    assert final.tool_calls[0].name == "run_steps" and final.tool_calls[0].parsed_arguments() == {"steps": []}
    assert body["stream"] is True and body["service_tier"] == "priority"
    assert body["stream_options"] == {"include_usage": True}


def test_keepalives_are_not_progress_and_silence_before_the_first_chunk_ruptures(env):
    from backend.core.ouroboros.governance.stream_rupture import StreamRuptureError

    async def go():
        async with StubDW() as dw:
            dw.script("plan", [keepalive(), sleep(2.0), chunk({"content": "late"}), done()])
            p = provider_at(dw.url)
            try:
                with pytest.raises(StreamRuptureError) as info:
                    await collect(p, {"model": "test/deep", "messages": []}, first_chunk_timeout_s=0.3)
                await asyncio.sleep(0.1)
                return info.value, dw.exchanges[0]
            finally:
                await p.close()
    err, exchange = run(go())
    assert err.phase == "ttft" and exchange.closed_early


def test_thinking_without_an_answer_past_the_budget_is_a_cognitive_stall(env):
    from backend.core.ouroboros.governance.stream_rupture import CognitiveStallError

    async def go():
        async with StubDW() as dw:
            dw.script("plan", [chunk({"reasoning_content": "a"}), sleep(0.3),
                               chunk({"reasoning_content": "b"}), sleep(0.3),
                               chunk({"reasoning_content": "c"}), done()])
            p = provider_at(dw.url)
            try:
                with pytest.raises(CognitiveStallError):
                    await collect(p, {"model": "test/deep", "messages": []}, first_chunk_timeout_s=5,
                                  inter_chunk_timeout_s=5, think_budget_s=0.4)
            finally:
                await p.close()
    run(go())


def test_a_consumer_that_stops_reading_closes_the_response(env):
    async def go():
        async with StubDW() as dw:
            dw.script("plan", say("one two three four five six seven", pieces=7, gap=0.3))
            p = provider_at(dw.url)
            try:
                gen = p.stream_completion({"model": "test/deep", "messages": []}, caller_id="t",
                                          first_chunk_timeout_s=5)
                async for event in gen:
                    if event.content:
                        break
                await gen.aclose()
                await asyncio.sleep(0.2)
                return dw.exchanges[0]
            finally:
                await p.close()
    exchange = run(go())
    assert exchange.closed_early and not exchange.finished


def test_only_malformed_events_is_an_error_not_an_empty_answer(env):
    from backend.core.ouroboros.governance.doubleword_provider import DoublewordInfraError

    async def go():
        async with StubDW() as dw:
            dw.script("plan", [malformed(), done()])
            p = provider_at(dw.url)
            try:
                with pytest.raises(DoublewordInfraError, match="malformed"):
                    await collect(p, {"model": "test/deep", "messages": []}, first_chunk_timeout_s=5)
            finally:
                await p.close()
    run(go())


def test_a_402_is_recorded_as_economic_and_the_lane_is_then_refused(env):
    from backend.core.ouroboros.governance import paid_lanes
    from backend.core.ouroboros.governance.doubleword_provider import DoublewordInfraError

    async def go():
        async with StubDW() as dw:
            dw.script("plan", refuse(402, "Account balance too low. Please add credits"))
            p = provider_at(dw.url)
            try:
                with pytest.raises(DoublewordInfraError) as info:
                    await collect(p, {"model": "test/deep", "messages": []}, first_chunk_timeout_s=5)
            finally:
                await p.close()
            return info.value
    err = run(go())
    assert err.status_code == 402
    paid_lanes.reset_for_tests()
    verdict = paid_lanes.allowed_verdict("doubleword")
    assert not verdict.allowed and "unfunded" in verdict.reason


def test_a_429_carries_the_providers_reset_deadline(env):
    from backend.core.ouroboros.governance.doubleword_provider import DoublewordInfraError

    async def go():
        async with StubDW() as dw:
            dw.script("plan", refuse(429, "inflight_limit_exceeded", {"Retry-After": "7"}))
            p = provider_at(dw.url)
            try:
                with pytest.raises(DoublewordInfraError) as info:
                    await collect(p, {"model": "test/deep", "messages": []}, first_chunk_timeout_s=5)
            finally:
                await p.close()
            return info.value
    err = run(go())
    assert err.status_code == 429 and err.ratelimit_reset_ts is not None


def test_credentials_are_read_inside_the_spend_scope_only(env, monkeypatch):
    from contextlib import contextmanager
    entered = []

    @contextmanager
    def scope():
        entered.append("in")
        yield
        entered.append("out")

    async def go():
        async with StubDW() as dw:
            dw.script("plan", say("hi"))
            p = provider_at(dw.url)
            try:
                events = await collect(p, {"model": "test/deep", "messages": []},
                                       first_chunk_timeout_s=5, spend_scope=scope)
            finally:
                await p.close()
            return events
    events = run(go())
    assert entered == ["in", "out"] and events[-1].final


# ------------------------------------------------------------------ the shared loop
def test_the_loop_stops_when_a_call_waits_on_somebody_and_at_a_stop():
    from backend.core import command_cancel as cc
    from backend.hud.tool_definitions import ToolCall
    from backend.hud.tool_use_orchestrator import LoopTurn, run_tool_loop

    class Turns:
        def __init__(self):
            self.n = 0
            self.results = []

        async def next_turn(self, i):
            self.n += 1
            return LoopTurn(tool_calls=[ToolCall(name="t", args={}, call_id=str(i))])

        def note_blocked(self, call, reason):
            pass

        def note_result(self, call, result):
            self.results.append(result)

        def nudge(self):
            pass

    class Box:
        def __init__(self, pending):
            self.pending = pending
            self.ran = 0

        async def admit(self, call):
            return True, ""

        async def run(self, call):
            self.ran += 1
            return types.SimpleNamespace(success=True, output="waiting", error=None,
                                         pending=self.pending)

        async def after(self, call, result):
            if not self.pending:
                cc.current_cancel().cancel("barge_in")

    turns, box = Turns(), Box(pending=True)
    result = run(run_tool_loop(turns, box, max_iterations=5, timeout_s=10))
    assert result.pending is True and box.ran == 1 and turns.n == 1

    async def stopped():
        with cc.cancel_scope("loop-1"):
            return await run_tool_loop(Turns(), Box(pending=False), max_iterations=5, timeout_s=10)
    with pytest.raises(cc.CommandInterrupted):
        run(stopped())
    cc.reset_cancellation_registry()


# ------------------------------------------------------------------ step hooks
def test_without_hooks_a_logical_failure_does_not_block_dependents_as_before():
    from backend.core.runtime_task_orchestrator import RuntimeTaskOrchestrator

    rto = RuntimeTaskOrchestrator()
    ran = []

    async def agent(name, goal, step):
        ran.append(step["capability"])
        return {"success": step["capability"] != "check_calendar", "error": "x"}

    rto._dispatch_to_agent = agent
    plan = [{"goal": "a", "capability": "check_calendar", "dependencies": []},
            {"goal": "b", "capability": "read_email", "dependencies": ["0"]}]
    result = run(rto.execute("t", context={"plan": plan}))
    assert ran == ["check_calendar", "read_email"] and result.success is False


def test_hooks_decide_rewrite_and_block_on_failure_in_the_sequential_fallback_too(monkeypatch):
    from backend.core import dag_execution_engine as dag
    from backend.core.runtime_task_orchestrator import RuntimeTaskOrchestrator, StepNotRun

    class Hooks:
        def __init__(self):
            self.after = []

        async def before_step(self, index, step, parents):
            if index == 2:
                raise StepNotRun("skipped", "condition false")
            return step["goal"] + " (rewritten)"

        async def after_step(self, index, step, result, failure):
            self.after.append((index, failure))

    def broken(*a, **k):
        raise RuntimeError("no dag here")
    monkeypatch.setattr(dag.DAGPlanner, "build", staticmethod(broken))
    rto = RuntimeTaskOrchestrator()
    goals = []

    async def agent(name, goal, step):
        goals.append(step["goal"])
        return {"success": step["capability"] != "read_email", "error": "nope"}

    rto._dispatch_to_agent = agent
    hooks = Hooks()
    plan = [{"goal": "a", "capability": "check_calendar", "dependencies": []},
            {"goal": "b", "capability": "read_email", "dependencies": ["0"]},
            {"goal": "c", "capability": "send_email", "dependencies": []},
            {"goal": "d", "capability": "create_event", "dependencies": ["1"]}]
    result = run(rto.execute("t", context={"plan": plan, "step_hooks": hooks}))
    assert goals == ["a (rewritten)", "b (rewritten)"]
    errors = [s.error for s in result.steps]
    assert errors[0] is None and "nope" in errors[1] and "skipped" in errors[2]
    assert errors[3].startswith("Blocked: dependency node-1")
    assert hooks.after == [(0, ""), (1, "nope")]

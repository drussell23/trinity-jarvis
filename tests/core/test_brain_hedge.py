"""A second request when the first is slow to start answering.

Nothing here reaches a provider: DoubleWord is a stand-in whose requests
start answering when the test lets them, and the spend ledger lives in
``tmp_path``. Delays are real but short.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
from types import SimpleNamespace

import pytest

from backend.core import brain_hedge as bh
from backend.core import spend_ledger as sl
from backend.core import task_budget
from backend.core import voice_brain_lane as lane
from backend.core.brain_hedge import Policy
from backend.core.ouroboros.governance import paid_lanes

FLASH = "deepseek-ai/DeepSeek-V4.1-Flash"
ON = Policy(enabled=True, roles=frozenset({lane.FAST}), quantile=0.90, min_delay_s=0.05, max_delay_s=0.3,
            min_samples=5, max_budget_fraction=0.70)


def run(coro):
    return asyncio.run(coro)


# ------------------------------------------------------------------ the race itself
class Leg:
    """One request: sends *events* once released (or raises *fault*)."""

    def __init__(self, name, events=("a", "b"), fault=None, log=None):
        self.name, self.events, self.fault = name, events, fault
        self.go, self.log = asyncio.Event(), log if log is not None else []

    async def stream(self):
        self.log.append(f"{self.name} asked")
        try:
            await self.go.wait()
            if self.fault is not None:
                raise self.fault
            for event in self.events:
                yield f"{self.name}:{event}"
                await asyncio.sleep(0)
        except asyncio.CancelledError:
            self.log.append(f"{self.name} cancelled")
            raise
        finally:
            self.log.append(f"{self.name} ended")


async def collect(first, second, delay=0.05, *, release=(), **kw):
    """The race's events; *release*: ``(leg, after seconds)`` pairs."""
    started = []

    def make_second():
        started.append(True)
        return second.stream()

    async def let_go():
        for leg, after in release:
            await asyncio.sleep(after)
            leg.go.set()
    letting = asyncio.ensure_future(let_go())
    try:
        return [e async for e in bh.race(first.stream(), make_second, delay, **kw)], bool(started)
    finally:
        letting.cancel()


def test_a_first_request_that_answers_in_time_is_never_asked_twice():
    log = []
    first, second = Leg("first", log=log), Leg("second", log=log)
    decided = []
    events, hedged = run(collect(first, second, release=[(first, 0.0)],
                                 on_decided=lambda w, l: decided.append((w, l))))
    assert events == ["first:a", "first:b"] and hedged is False
    assert "second asked" not in log and decided == [(0, None)]


def test_a_slow_start_is_asked_again_and_the_first_to_answer_is_the_answer():
    log, told = [], []
    first, second = Leg("first", log=log), Leg("second", log=log)
    events, hedged = run(collect(first, second, release=[(second, 0.12)], on_hedge=lambda: told.append("hedged"),
                                 on_decided=lambda w, l: told.append((w, l))))
    assert events == ["second:a", "second:b"] and hedged is True
    assert told == ["hedged", (1, 0)]
    assert "first cancelled" in log and log.index("first ended") < len(log)      # it unwound before the call returned


def test_the_first_request_can_still_win_after_the_second_was_asked():
    log = []
    first, second = Leg("first", log=log), Leg("second", log=log)
    decided = []
    events, hedged = run(collect(first, second, release=[(first, 0.12)], on_decided=lambda w, l: decided.append((w, l))))
    assert events == ["first:a", "first:b"] and hedged is True and decided == [(0, 1)]
    assert "second cancelled" in log


def test_the_loser_is_cancelled_the_instant_the_winner_sends_anything():
    """Not when the answer is over: a request that lost goes on costing
    until it is cancelled."""
    log = []
    first, second = Leg("first", log=log), Leg("second", events=tuple("abcdef"), log=log)

    async def go():
        second.go.set()
        seen = []
        async for event in bh.race(first.stream(), second.stream, 0.03):
            seen.append((event, "first cancelled" in log))
        return seen
    seen = run(go())
    assert [e for e, _ in seen] == [f"second:{c}" for c in "abcdef"]
    assert seen[1][1] is True                                 # by the winner's second event it was already gone


def test_the_window_opens_when_the_first_request_is_sent():
    """*sent*: the delay is counted from it, not from the call. However long
    the first request takes to be sent, a second is not asked before the
    first has had the whole window in the provider's hands."""
    first, second = Leg("first"), Leg("second")
    sent = asyncio.Event()

    async def go():
        async def send_late():
            await asyncio.sleep(0.15)                         # three windows of local work before it is sent
            sent.set()
            first.go.set()                                    # and it answers at once
        sending = asyncio.ensure_future(send_late())
        try:
            return await collect(first, second, 0.05, sent=sent)
        finally:
            await sending
    events, hedged = run(go())
    assert events == ["first:a", "first:b"] and hedged is False


def test_a_first_request_never_sent_is_still_waited_for_alone_until_it_ends():
    """No *sent* signal while it fails: its own fault, with no second asked."""
    first, second = Leg("first", fault=RuntimeError("refused before sending")), Leg("second")
    first.go.set()
    with pytest.raises(RuntimeError, match="refused before sending"):
        run(collect(first, second, 0.01, sent=asyncio.Event()))


def test_once_sent_a_silent_first_request_is_still_hedged():
    first, second = Leg("first"), Leg("second")
    sent = asyncio.Event()
    sent.set()
    events, hedged = run(collect(first, second, 0.05, release=[(second, 0.0)], sent=sent))
    assert events == ["second:a", "second:b"] and hedged is True


# -- an answer beginning, not a frame arriving
def _framed(name, gate, frames=("header", "keep-alive"), events="abc"):
    """A leg that sends *frames* (nothing of an answer) at once, then its answer when *gate* opens."""
    async def stream():
        for frame in frames:
            yield f"{name}:{frame}"
            await asyncio.sleep(0)
        await gate.wait()
        for event in events:
            yield f"{name}:{event}"
            await asyncio.sleep(0)
    return stream()


def _is_answer(event):
    return event.split(":")[1] not in ("header", "keep-alive")


def test_a_frame_that_is_not_an_answer_neither_wins_nor_stops_the_clock():
    """The first request's stream opened at once and then sent nothing but
    keep-alives: it has not begun to answer, the second request is still
    made on time, and the second -- which answers -- is the answer."""
    async def go():
        never, now = asyncio.Event(), asyncio.Event()
        now.set()
        told = []
        events = [e async for e in bh.race(_framed("first", never), lambda: _framed("second", now, frames=()), 0.05,
                                           substantive=_is_answer, on_hedge=lambda: told.append("hedged"),
                                           on_decided=lambda w, l: told.append((w, l)))]
        return events, told
    events, told = run(go())
    assert events == ["second:a", "second:b", "second:c"]     # nothing of the first, not even its header
    assert told == ["hedged", (1, 0)]


def test_the_winners_own_early_frames_come_first_and_in_order():
    async def go():
        gate = asyncio.Event()
        asyncio.get_running_loop().call_later(0.02, gate.set)
        return [e async for e in bh.race(_framed("first", gate), lambda: _framed("second", asyncio.Event()), 5.0,
                                         substantive=_is_answer)]
    assert run(go()) == ["first:header", "first:keep-alive", "first:a", "first:b", "first:c"]


def test_a_stream_that_ends_having_said_nothing_is_still_an_answer():
    """An empty reply is a reply: the call ends with it, frames and all."""
    async def empty():
        yield "first:header"

    async def go():
        return [e async for e in bh.race(empty(), lambda: _framed("second", asyncio.Event()), 5.0,
                                         substantive=_is_answer)]
    assert run(go()) == ["first:header"]


def test_with_no_say_in_what_an_answer_is_any_event_decides():
    async def go():
        stream = bh.race(_framed("first", asyncio.Event(), frames=("header",)),
                         lambda: _framed("second", asyncio.Event()), 5.0)
        first = await stream.__anext__()
        await stream.aclose()
        return first
    assert run(go()) == "first:header"


def test_only_the_winners_events_are_passed_on():
    """Both answer at the same instant: one whole answer comes out, never a
    mixture -- nothing is said or decided twice."""
    first, second = Leg("first", events=("a", "b", "c")), Leg("second", events=("a", "b", "c"))
    events, _ = run(collect(first, second, release=[(first, 0.12), (second, 0.0)]))
    assert len(events) == 3 and len({e.split(":")[0] for e in events}) == 1


def test_a_request_that_fails_before_any_second_is_asked_fails_as_before():
    first, second = Leg("first", fault=ValueError("refused")), Leg("second")
    with pytest.raises(ValueError):
        run(collect(first, second, release=[(first, 0.0)]))


def test_a_request_that_fails_while_the_other_runs_is_waited_past():
    first, second = Leg("first", fault=ValueError("dropped")), Leg("second")
    decided = []
    events, hedged = run(collect(first, second, release=[(first, 0.1), (second, 0.05)],
                                 on_decided=lambda w, l: decided.append((w, l))))
    assert events == ["second:a", "second:b"] and hedged and decided == [(1, None)]      # no loser left to settle


@pytest.mark.parametrize("order", ["second fails first", "first fails first"])
def test_when_both_fail_the_first_requests_fault_is_the_calls(order):
    """Whichever of them failed last: the call was the first request, and
    the second was only ever a second chance at it."""
    first, second = Leg("first", fault=ValueError("first")), Leg("second", fault=KeyError("second"))
    release = [(second, 0.1), (first, 0.05)] if order == "second fails first" else [(first, 0.1), (second, 0.05)]
    with pytest.raises(ValueError):
        run(collect(first, second, release=release))


def test_what_the_loser_sent_before_its_cancel_landed_is_dropped():
    """Both requests begin in the same instant: the second's first event is
    already waiting when the first is chosen. It is not part of the answer."""
    gate = asyncio.Event()

    def leg(name):
        async def stream():
            await gate.wait()
            for event in "abc":
                yield f"{name}:{event}"
                await asyncio.sleep(0)
        return stream()

    async def go():
        asyncio.get_running_loop().call_later(0.1, gate.set)          # after the second request was asked
        return [e async for e in bh.race(leg("first"), lambda: leg("second"), 0.03)]
    events = run(go())
    assert events == ["first:a", "first:b", "first:c"]


def test_a_winner_that_fails_midway_fails_the_call():
    class Breaks(Leg):
        async def stream(self):
            yield "first:a"
            raise ValueError("broke")

    async def go():
        return [e async for e in bh.race(Breaks("first").stream(), lambda: Leg("second").stream(), 5.0)]
    with pytest.raises(ValueError):
        run(go())


def test_a_consumer_that_stops_reading_ends_both_requests():
    log = []
    first, second = Leg("first", log=log), Leg("second", events=tuple("abcdef"), log=log)

    async def go():
        second.go.set()
        stream = bh.race(first.stream(), second.stream, 0.03)
        async for _event in stream:
            break                                             # a barge-in: the caller stops listening
        await stream.aclose()
    run(go())
    assert "first ended" in log and "second ended" in log


def test_a_loser_is_cancelled_once():
    """A request cancelled twice could be stopped in the middle of settling
    what it spent."""
    cancels = []

    async def settles_slowly():
        try:
            await asyncio.Event().wait()
            yield "never"
        except asyncio.CancelledError:
            cancels.append("cancelled")
            await asyncio.sleep(0.05)                          # its ledger write
            cancels.append("settled")
            raise
    second = Leg("second")
    second.go.set()

    async def go():
        return [e async for e in bh.race(settles_slowly(), second.stream, 0.03)]
    assert run(go()) == ["second:a", "second:b"]
    assert cancels == ["cancelled", "settled"]


# ------------------------------------------------------------------ whether, and when
@pytest.fixture
def world(tmp_path, monkeypatch):
    path = tmp_path / "spend" / "ledger.db"
    monkeypatch.setattr(sl, "ledger_path", lambda: path)
    for env in ("JARVIS_DW_DAILY_CAP_USD", "JARVIS_DW_ENABLED", paid_lanes.MASTER_ENV,
                "JARVIS_PROVIDER_DOUBLEWORD_DISABLED", "JARVIS_BRAIN_HEDGING_ENABLED"):
        monkeypatch.delenv(env, raising=False)
    state = SimpleNamespace(path=path, policy=ON, stats=SimpleNamespace(n=50, mean_ms=100.0, stddev_ms=20.0),
                            recorded=[])
    monkeypatch.setattr(bh, "policy", lambda: state.policy)
    from backend.core.ouroboros.governance import dw_discovery_runner
    monkeypatch.setattr(dw_discovery_runner, "get_ttft_observer", lambda: SimpleNamespace(
        stats=lambda model: state.stats, record_ttft=lambda model, ms: state.recorded.append((model, ms))))
    yield state
    asyncio.run(sl.close_ledger())


def window(**kw):
    return bh.window(kw.pop("role", lane.FAST), FLASH, **kw)


def test_the_delay_is_the_models_own_slow_start_within_the_policys_bounds(world):
    world.stats = SimpleNamespace(n=50, mean_ms=100.0, stddev_ms=20.0)
    found = window()
    assert found.delay_s == pytest.approx(0.1 + 1.2816 * 0.02, abs=1e-3) and "p90 of 50" in found.basis
    world.stats = SimpleNamespace(n=50, mean_ms=10.0, stddev_ms=1.0)
    assert window().delay_s == ON.min_delay_s                 # never sooner
    world.stats = SimpleNamespace(n=50, mean_ms=5000.0, stddev_ms=4000.0)
    assert window().delay_s == ON.max_delay_s                 # never later
    world.stats = SimpleNamespace(n=3, mean_ms=10.0, stddev_ms=1.0)
    assert (window().delay_s, window().basis) == (ON.max_delay_s, "no evidence yet")
    world.stats = None
    assert window().delay_s == ON.max_delay_s


@pytest.mark.parametrize("change, kw", [
    (dict(enabled=False), {}),
    ({}, dict(allowed=False)),                                # its caller forbade it
    ({}, dict(mode="batch")),
    ({}, dict(role=lane.DEEP)),                               # not a role the policy lists
    (dict(roles=frozenset()), {}),
])
def test_a_call_that_may_not_be_hedged_is_not(world, change, kw):
    world.policy = Policy(**{**ON.__dict__, **change})
    assert window(**kw) is None
    world.policy = ON
    assert window() is not None


def affordable():
    return run(bh.affordable(lane.LANE))


def test_no_second_request_while_the_days_spend_is_past_the_policys_mark(world, monkeypatch):
    spent = {"usd": 0.0}

    async def standing(provider):
        return sl.Standing(provider, "2026-11-23", spent["usd"], 0.1, 10.0)
    monkeypatch.setattr(sl, "standing", standing)
    spent["usd"] = 6.8                                        # 69% with what is held
    assert affordable() == (True, "")
    spent["usd"] = 6.9                                        # 70%: amber
    assert affordable()[0] is False and "70% of today's cap" in affordable()[1]
    spent["usd"] = 12.0                                       # past the cap
    assert affordable()[0] is False


def test_no_second_request_when_the_spend_cannot_be_checked(world, monkeypatch):
    async def broken(provider):
        raise sqlite3.OperationalError("locked")
    monkeypatch.setattr(sl, "standing", broken)
    assert affordable() == (False, "today's spend could not be checked (OperationalError)")


def test_no_second_request_while_the_task_is_conserving(world, monkeypatch):
    monkeypatch.setattr(task_budget, "current", lambda: SimpleNamespace(conserving=True))
    assert affordable() == (False, "the task is conserving its budget")
    monkeypatch.setattr(task_budget, "current", lambda: SimpleNamespace(conserving=False))
    assert affordable()[0] is True


def test_a_second_request_that_may_not_be_paid_for_is_not_made():
    """Asked at the moment it would be made; refused, the first request is
    simply waited for -- however long it takes."""
    log, asked = [], []
    first, second = Leg("first", log=log), Leg("second", log=log)

    async def may():
        asked.append(len(log))
        return False
    events, hedged = run(collect(first, second, release=[(first, 0.2)], may_hedge=may))
    assert events == ["first:a", "first:b"] and hedged is False and "second asked" not in log
    assert len(asked) == 1                                    # asked once, not at every tick


def test_a_request_that_starts_in_time_never_asks_what_a_second_would_cost():
    asked = []

    async def may():
        asked.append(True)
        return True
    first, second = Leg("first"), Leg("second")
    events, hedged = run(collect(first, second, release=[(first, 0.0)], may_hedge=may))
    assert events == ["first:a", "first:b"] and not hedged and asked == []


def test_a_first_request_that_begins_while_the_cost_is_asked_is_not_doubled():
    first, second = Leg("first"), Leg("second")

    async def may():
        first.go.set()                                        # it starts answering during the ledger read
        await asyncio.sleep(0.02)
        return True
    events, hedged = run(collect(first, second, may_hedge=may))
    assert events == ["first:a", "first:b"] and hedged is False


def test_the_policy_file_hedges_only_the_fast_brain():
    found = bh.policy()
    assert found.roles == frozenset({lane.FAST}) and 0.5 <= found.quantile < 1
    assert 0 < found.min_delay_s <= found.max_delay_s and 0 < found.max_budget_fraction < 1


def test_the_environment_can_switch_it_off(monkeypatch):
    monkeypatch.setenv("JARVIS_BRAIN_HEDGING_ENABLED", "0")
    assert bh.policy().enabled is False


# ------------------------------------------------------------------ through the lane: holds and settlement
def rows(path):
    if not path.exists():
        return []
    db = sqlite3.connect(str(path))
    try:
        return [(state, actual, json.loads(detail or "{}"))
                for state, actual, detail in db.execute("SELECT state, actual_usd, detail FROM holds ORDER BY rowid")]
    finally:
        db.close()


class StandIn:
    """DoubleWord: request *n* starts answering after ``starts[n]`` seconds."""

    def __init__(self, *starts, tool_call=False, keep_alive=False):
        self.starts, self.asked, self.ended, self.tool_call = list(starts), 0, [], tool_call
        self.keep_alive, self.models = keep_alive, []

    async def stream_completion(self, body, **_kw):
        n = self.asked
        self.asked += 1
        self.models.append(body["model"])
        try:
            if self.keep_alive:
                # The stream opens at once and says nothing of an answer yet.
                yield SimpleNamespace(content="", reasoning="", final=False, tool_call_fragment=False)
                yield SimpleNamespace(content="", reasoning="thinking", final=False, tool_call_fragment=False)
            await asyncio.sleep(self.starts[n])
            yield SimpleNamespace(content="" if self.tool_call else f"answer {n}", reasoning="", final=False,
                                  tool_call_fragment=self.tool_call)
            yield SimpleNamespace(content="", reasoning="", final=True, finish_reason="stop",
                                  tool_calls=({"id": f"call-{n}", "name": "delegate"},) if self.tool_call else (),
                                  usage={"prompt_tokens": 900, "completion_tokens": 20})
        finally:
            self.ended.append(n)


async def streamed(role=lane.FAST, **kw):
    events = []
    async for event in lane.stream(role, [{"role": "user", "content": "open the report"}],
                                   decision=lane.LaneDecision(True, "test"), caller_id="t", **kw):
        events.append(event)
    return events


@pytest.fixture
def dw(world, monkeypatch):
    def install(*starts, **kw):
        stand_in = StandIn(*starts, **kw)
        monkeypatch.setattr(lane, "provider_for", lambda _d: stand_in)
        monkeypatch.setattr(lane, "brain_config", lambda role: lane.BrainConfig(role, FLASH, "", 300))
        return stand_in
    return install


def test_a_call_that_starts_in_time_is_one_request_and_one_hold(world, dw):
    stand_in = dw(0.0, 0.0)
    events = run(streamed())
    assert [e.content for e in events] == ["answer 0", ""] and stand_in.asked == 1
    assert [state for state, _a, _d in rows(world.path)] == ["settled"]


def test_slow_bookkeeping_before_the_request_is_sent_is_not_a_slow_start(world, dw, monkeypatch):
    """The window is the model's time to first token, which its observer
    measures from the moment the request is sent. Taking the first request's
    spending hold is this process's own work: on a loaded machine it took
    longer than the window, and a model that answered at once was asked a
    second time (paid twice, and the user told "One second.")."""
    stand_in = dw(0.0, 0.0)
    real, holds = sl.reserve, []

    async def slow_first_hold(*args, **kwargs):
        holds.append(True)
        if len(holds) == 1:
            await asyncio.sleep(ON.max_delay_s * 2)           # the first hold only: a disk busy for a moment
        return await real(*args, **kwargs)
    monkeypatch.setattr(sl, "reserve", slow_first_hold)
    events = run(streamed())
    assert [e.content for e in events] == ["answer 0", ""] and stand_in.asked == 1 and len(holds) == 1
    assert [state for state, _a, _d in rows(world.path)] == ["settled"]


def test_a_second_request_cut_short_before_it_was_sent_is_not_counted_as_a_slow_start(world, dw, monkeypatch,
                                                                                         tmp_path):
    """The first request begins while the second is still taking its spending
    hold: the second never left, so nothing about the model's speed is learned
    from it -- no ``lost`` wait is written, and the call is the first's, whole."""
    from backend.core import turn_trace
    written = tmp_path / "turn-traces.jsonl"
    monkeypatch.setenv("JARVIS_TURN_TRACE_PATH", str(written))
    monkeypatch.setenv("JARVIS_TURN_TRACE_LINGER_S", "0")
    turn_trace.reset_for_tests()
    stand_in = dw(ON.max_delay_s * 3, 0.0)                    # the first is slow enough to be hedged
    real, holds = sl.reserve, []

    async def slow_second_hold(*args, **kwargs):
        holds.append(True)
        if len(holds) == 2:
            await asyncio.sleep(ON.max_delay_s * 20)          # the second is still holding when the first begins
        return await real(*args, **kwargs)
    monkeypatch.setattr(sl, "reserve", slow_second_hold)

    async def go():
        async with turn_trace.turn("hedge-unsent-1", text="open the report"):
            events = await streamed()
        for _ in range(100):
            if written.exists():
                break
            await asyncio.sleep(0.02)
        return events
    events = run(go())
    turn_trace.reset_for_tests()
    assert [e.content for e in events] == ["answer 0", ""] and len(holds) == 2
    record = json.loads(written.read_text().splitlines()[0])
    fast = [s for s in record["spans"] if s["name"] == "brain.fast"]
    assert not any(s["attrs"].get("hedge") == "lost" or "cancelled_after_ms" in s["attrs"] for s in fast)


def test_a_slow_start_is_hedged_and_the_loser_is_settled_as_cut_short(world, dw):
    stand_in = dw(5.0, 0.0)                                   # the first would take five seconds to begin
    events = run(streamed())
    assert [e.content for e in events] == ["answer 1", ""]    # the second request's answer, whole, once
    assert stand_in.asked == 2 and sorted(stand_in.ended) == [0, 1]             # both streams were closed
    found = rows(world.path)
    assert [state for state, _a, _d in found] == ["settled", "settled"]         # neither hold released or left open
    lost, won = found
    assert lost[2]["settled_at"] == "cut short: prompt + what it wrote"         # a request that left, cut
    assert lost[1] > 0 and "settled_at" not in won[2]
    assert lost[2]["usage"]["output"] == 0 and won[2]["usage"]["output"] == 20
    # How long the slow request had taken is kept as evidence: the tail is not forgotten.
    assert world.recorded and world.recorded[0][0] == FLASH and world.recorded[0][1] >= ON.min_delay_s * 1000


def test_a_stream_that_only_opened_has_not_begun_to_answer(world, dw):
    """Both requests' streams open at once with a header and some thinking;
    only the second goes on to an answer. Decided on the first frame of
    anything, the first request would have "won" and the user waited five
    seconds for it."""
    stand_in = dw(5.0, 0.0, keep_alive=True)
    events = run(streamed())
    assert stand_in.asked == 2
    assert [e.content for e in events if e.content] == ["answer 1"]
    assert [e.reasoning for e in events if e.reasoning] == ["thinking"]        # the winner's own, once
    assert [d.get("settled_at") for _s, _a, d in rows(world.path)] == ["cut short: prompt + what it wrote", None]


def test_the_second_request_goes_to_the_model_the_policy_names(world, dw, monkeypatch):
    from tests.support.paid_stand_ins import price_stand_ins
    price_stand_ins(monkeypatch, world.path.parent.parent, lane.LANE, "test/other-fast")
    monkeypatch.setattr(sl, "ledger_path", lambda: world.path)
    world.policy = Policy(**{**ON.__dict__, "secondary_model": "test/other-fast"})
    stand_in = dw(5.0, 0.0)
    events = run(streamed())
    assert stand_in.models == [FLASH, "test/other-fast"] and [e.content for e in events] == ["answer 1", ""]
    db = sqlite3.connect(str(world.path))
    try:
        held = db.execute("SELECT model, state FROM holds ORDER BY rowid").fetchall()
    finally:
        db.close()
    assert held == [(FLASH, "settled"), ("test/other-fast", "settled")]
    assert world.recorded[0][0] == FLASH                      # the wait was the FIRST model's


def test_a_secondary_provider_the_lane_cannot_stream_from_is_not_quietly_replaced(world, dw, caplog):
    world.policy = Policy(**{**ON.__dict__, "secondary_provider": "elsewhere", "secondary_model": "some-model"})
    stand_in = dw(0.3, 0.0)
    with caplog.at_level("INFO"):
        events = run(streamed())
    assert stand_in.asked == 1 and [e.content for e in events] == ["answer 0", ""]
    assert any("no streaming" in r.getMessage() and "elsewhere" in r.getMessage() for r in caplog.records)


def test_a_registered_transport_takes_the_second_request_to_another_provider(world, dw, monkeypatch):
    """What Item 5's benchmark needs: the hedge's second request made to a
    different provider, by policy alone, once something streams from it."""
    from tests.support import fake_credentials as fake
    monkeypatch.setenv("ANTHROPIC_API_KEY", fake.ANTHROPIC_KEY)
    for env in ("JARVIS_CLAUDE_ENABLED", "JARVIS_PROVIDER_CLAUDE_DISABLED", "JARVIS_CLAUDE_DAILY_CAP_USD"):
        monkeypatch.delenv(env, raising=False)
    world.policy = Policy(**{**ON.__dict__, "secondary_provider": "claude", "secondary_model": "claude-haiku-5-5"})
    first, other = dw(5.0), StandIn(0.0)
    lane.stream_transport("claude", lambda decision: other)
    try:
        events = run(streamed())
    finally:
        lane.stream_transport("claude", None)
    assert first.asked == 1 and other.asked == 1 and other.models == ["claude-haiku-5-5"]
    assert [e.content for e in events] == ["answer 0", ""]    # the other provider's first (and only) request
    db = sqlite3.connect(str(world.path))
    try:
        held = db.execute("SELECT provider, model, state FROM holds ORDER BY rowid").fetchall()
    finally:
        db.close()
    assert [(p, m) for p, m, _s in held] == [("doubleword", FLASH), ("claude", "claude-haiku-5-5")]
    assert all(state == "settled" for _p, _m, state in held)
    # Unregistered again: what answers for the provider now is its own adapter, loaded on first use.
    from backend.core.claude_lane_transport import ClaudeLaneTransport
    try:
        assert isinstance(lane._transport("claude", lane.LaneDecision(True, "test")), ClaudeLaneTransport)
    finally:
        lane.stream_transport("claude", None)


def test_a_second_request_that_loses_is_settled_on_what_its_provider_counted(world, dw, monkeypatch):
    """The other provider's transport reports the prompt's exact tokens (and
    what was read from and written to its cache) with its first frame. A
    request cancelled after that -- the first one answered -- is settled on
    those, not on the ceiling it was held at; and the transport was told the
    job, to ask it the way the policy asks that job."""
    from tests.support import fake_credentials as fake
    monkeypatch.setenv("ANTHROPIC_API_KEY", fake.ANTHROPIC_KEY)
    for env in ("JARVIS_CLAUDE_ENABLED", "JARVIS_PROVIDER_CLAUDE_DISABLED", "JARVIS_CLAUDE_DAILY_CAP_USD"):
        monkeypatch.delenv(env, raising=False)
    world.policy = Policy(**{**ON.__dict__, "secondary_provider": "claude", "secondary_model": "claude-haiku-5-5"})
    told = {}

    class Counting:
        async def stream_completion(self, body, **kw):
            told.update(kw)
            yield SimpleNamespace(content="", reasoning="", final=False, tool_call_fragment=False,
                                  usage={"prompt_tokens": 3670, "completion_tokens": 1,
                                         "prompt_tokens_details": {"cached_tokens": 3000},
                                         "cache_creation_input_tokens": 640})
            await asyncio.sleep(30)
    first = dw(0.9)
    lane.stream_transport("claude", lambda decision: Counting())
    try:
        events = run(streamed())
    finally:
        lane.stream_transport("claude", None)
    assert first.asked == 1 and [e.content for e in events if e.content] == ["answer 0"]
    assert told["job"] == f"{lane.FAST}:t" and "job" not in getattr(first, "last_kw", {})
    [_theirs, (state, _usd, detail)] = rows(world.path)
    assert state == "settled" and detail["settled_at"] == "cut short: prompt + what it wrote"
    assert detail["usage"]["input"] == 30 and detail["usage"]["cache_read"] == 3000
    assert [list(w) for w in detail["usage"]["cache_write"]] == [["5m", 640]]


def test_a_second_request_to_another_provider_is_marked_for_its_cache_only_when_that_cache_would_be_read(world, dw, monkeypatch):
    """Through the lane: the first provider has sent this prefix again and
    again; a second request to another provider is that provider's FIRST
    sight of it, and its next comes a quarter of an hour later -- neither is
    marked (a cache write nobody reads). Two within that provider's cache
    lifetime are. And the lane's own provider is never passed what only
    another provider's transport takes."""
    from backend.core import prompt_layout
    from backend.core.ouroboros.governance import dw_cache_economics as econ
    from tests.support import fake_credentials as fake
    monkeypatch.setenv("ANTHROPIC_API_KEY", fake.ANTHROPIC_KEY)
    for env in ("JARVIS_CLAUDE_ENABLED", "JARVIS_PROVIDER_CLAUDE_DISABLED", "JARVIS_CLAUDE_DAILY_CAP_USD",
                "JARVIS_DW_PROMPT_CACHE_ENABLED"):
        monkeypatch.delenv(env, raising=False)
    econ.reset_default_tracker()
    econ.reset_cache_floor_learner()
    clock = {"at": 5000.0}
    monkeypatch.setattr(econ.time, "time", lambda: clock["at"])
    world.policy = Policy(**{**ON.__dict__, "secondary_provider": "claude", "secondary_model": "claude-haiku-5-5"})
    sent = {"own": [], "other": []}

    def is_marked(body):
        content = body["messages"][0]["content"]
        return isinstance(content, list) and any(part.get("cache_control") for part in content)

    class Own:                                    # the lane's own provider: exactly its real arguments
        async def stream_completion(self, body, *, caller_id, first_chunk_timeout_s, inter_chunk_timeout_s=None,
                                    think_budget_s=None, spend_scope=None):
            sent["own"].append(is_marked(body))
            await asyncio.sleep(5.0)
            yield SimpleNamespace(content="late", reasoning="", final=False, tool_call_fragment=False)

    class Other:
        async def stream_completion(self, body, **kw):
            sent["other"].append(is_marked(body))
            yield SimpleNamespace(content="answer", reasoning="", final=False, tool_call_fragment=False)
            yield SimpleNamespace(content="", reasoning="", final=True, finish_reason="stop", tool_calls=(),
                                  usage={"prompt_tokens": 900, "completion_tokens": 2})
    monkeypatch.setattr(lane, "provider_for", lambda _d: Own())
    monkeypatch.setattr(lane, "brain_config", lambda role: lane.BrainConfig(role, FLASH, "", 300))
    lane.stream_transport("claude", lambda decision: Other())
    system = prompt_layout.compose("You are a helper for a test. " * 40, "", "It is now.")

    async def once():
        return [e async for e in lane.stream(lane.FAST, [{"role": "system", "content": system},
                                                         {"role": "user", "content": "open the report"}],
                                             decision=lane.LaneDecision(True, "test"), caller_id="t")]
    try:
        for later in (0, 900, 30, 30):
            clock["at"] += later
            assert [e.content for e in run(once()) if e.content] == ["answer"]
    finally:
        lane.stream_transport("claude", None)
    assert sent["own"] == [False, True, True, True]           # its own cache: counted over its own window, as ever
    assert sent["other"] == [False, False, True, True]        # alone; alone again 15 minutes on; then a burst


def test_a_hedge_that_fires_tells_the_user_one_second(world, dw, monkeypatch, tmp_path):
    """Certain, not predicted: a second request was just made, so the model
    IS slow to start. Said once, through the turn's one ladder."""
    from backend.core import progress_feedback as pf
    from backend.core import turn_trace

    monkeypatch.setenv("JARVIS_TURN_TRACE_PATH", str(tmp_path / "turn-traces.jsonl"))
    monkeypatch.setenv("JARVIS_TURN_TRACE_LINGER_S", "0")
    monkeypatch.setattr(pf, "policy", lambda: pf.Policy(earcon=False, hedge_cue="One second.", work_cue="On it."))
    turn_trace.reset_for_tests()
    said = []

    async def say(text):
        said.append(text)

    async def go(start):
        async with turn_trace.turn(f"hedge-cue-{start}", text="open the report"):
            with pf.bound(pf.Feedback(say)):
                await streamed()
                await asyncio.sleep(0.01)
    stand_in = dw(5.0, 0.0)
    run(go("slow"))
    assert said == ["One second."] and stand_in.asked == 2    # because a second request was made
    said.clear()
    stand_in = dw(0.0, 0.0)
    run(go("fast"))
    turn_trace.reset_for_tests()
    assert said == [] and stand_in.asked == 1                 # a call that starts in time says nothing


def test_a_tool_call_is_decided_once_however_many_requests_were_made(world, dw):
    """The request is pure: what comes back names a tool, and the caller
    runs it. Two requests, one answer, one call to run."""
    dw(5.0, 0.0, tool_call=True)
    events = run(streamed())
    finals = [e for e in events if e.final]
    assert len(finals) == 1 and [c["id"] for c in finals[0].tool_calls] == ["call-1"]


def test_a_caller_can_forbid_it(world, dw):
    stand_in = dw(0.2, 0.0)
    events = run(streamed(hedge=False))
    assert [e.content for e in events] == ["answer 0", ""] and stand_in.asked == 1


def test_the_deep_brain_is_not_hedged(world, dw):
    stand_in = dw(0.2, 0.0)
    run(streamed(role=lane.DEEP))
    assert stand_in.asked == 1


def test_under_budget_pressure_the_call_is_made_once(world, dw, monkeypatch):
    reads = []

    async def standing(provider):
        reads.append(provider)
        return sl.Standing(provider, "2026-11-23", 9.0, 0.0, 10.0)
    monkeypatch.setattr(sl, "standing", standing)
    stand_in = dw(0.3, 0.0)
    events = run(streamed())
    assert stand_in.asked == 1 and [e.content for e in events] == ["answer 0", ""]
    assert reads == [lane.LANE]                               # read once, when the window had passed


def test_a_call_that_starts_in_time_reads_no_ledger_for_the_hedge(world, dw, monkeypatch):
    """Hedging costs a call that begins in time nothing: not a second
    request, and not a look at the day's spend either."""
    reads = []
    real = sl.standing

    async def standing(provider):
        reads.append(provider)
        return await real(provider)
    monkeypatch.setattr(sl, "standing", standing)
    stand_in = dw(0.0, 0.0)
    run(streamed())
    assert stand_in.asked == 1 and reads == []


def test_a_stop_during_a_hedged_call_leaves_no_hold_open(world, dw):
    stand_in = dw(5.0, 5.0)

    async def go():
        task = asyncio.ensure_future(streamed())
        await asyncio.sleep(ON.min_delay_s + 0.15)             # both requests are out, neither has begun
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    run(go())
    assert stand_in.asked == 2 and sorted(stand_in.ended) == [0, 1]
    assert all(state in ("settled", "released") for state, _a, _d in rows(world.path)) and len(rows(world.path)) == 2


async def _heard_one_event_then_stopped(role):
    """A listener who reads the first event and stops (a barge-in)."""
    stream = lane.stream(role, [{"role": "user", "content": "open the report"}],
                         decision=lane.LaneDecision(True, "test"), caller_id="t")
    async for _event in stream:
        break
    await stream.aclose()


@pytest.mark.parametrize("role, starts, asked", [
    (lane.DEEP, (0.0,), 1),                                   # never hedged: one request
    (lane.FAST, (0.0, 0.0), 1),                               # hedgeable, began in time: one request
    (lane.FAST, (5.0, 0.0), 2),                               # hedged: two requests
])
def test_a_listener_who_stops_reading_closes_every_request_at_once(world, dw, role, starts, asked):
    """Before the call returns -- not whenever the garbage collector finds
    them: each provider stream is closed and each hold is settled."""
    stand_in = dw(*starts)

    async def go():
        await _heard_one_event_then_stopped(role)
        return sorted(stand_in.ended), [state for state, _a, _d in rows(world.path)]
    ended, states = run(go())
    assert stand_in.asked == asked and ended == list(range(asked))
    assert states == ["settled"] * asked


def test_the_trace_names_both_requests(world, dw, tmp_path, monkeypatch):
    from backend.core import turn_trace

    written = tmp_path / "turn-traces.jsonl"
    monkeypatch.setenv("JARVIS_TURN_TRACE_PATH", str(written))
    monkeypatch.setenv("JARVIS_TURN_TRACE_LINGER_S", "0")
    turn_trace.reset_for_tests()
    dw(5.0, 0.0)

    async def go():
        async with turn_trace.turn("hedge-trace-1", text="open the report"):
            await streamed()
        for _ in range(100):
            if written.exists():
                return
            await asyncio.sleep(0.02)
    run(go())
    turn_trace.reset_for_tests()
    record = json.loads(written.read_text().splitlines()[0])
    fast = [s for s in record["spans"] if s["name"] == "brain.fast"]
    assert sorted(s["attrs"]["hedge"] for s in fast) == ["lost", "won"]
    lost = next(s for s in fast if s["attrs"]["hedge"] == "lost")
    assert "leg" not in lost["attrs"]                         # the first request lost
    assert float(lost["attrs"]["cancelled_after_ms"]) >= ON.min_delay_s * 1000
    won = next(s for s in fast if s["attrs"]["hedge"] == "won")
    assert won["attrs"]["leg"] == "hedge" and float(won["attrs"]["hedge_after_ms"]) == pytest.approx(
        (0.1 + 1.2816 * 0.02) * 1000, abs=2)
    assert "fast_first_token" in record["milestones"]


# ------------------------------------------------------------------ only a model's streamed answer is ever asked twice
def test_nothing_but_the_lanes_streamed_call_can_hedge():
    """A second request exists in exactly one place: the streamed model call
    (words and tool NAMES come back; what they name is run afterwards, once,
    by the caller). The paid-call seam itself -- which also carries calls
    whose request acts, like a computer-use step -- has no way to ask twice."""
    import ast
    import inspect
    from pathlib import Path

    repo = Path(__file__).resolve().parents[2]
    users = set()
    for path in [repo / "unified_supervisor.py", *sorted((repo / "backend").rglob("*.py"))]:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if "brain_hedge" not in text or path.name == "brain_hedge.py":
            continue
        tree = ast.parse(text)
        if any(isinstance(n, ast.ImportFrom) and any(a.name == "brain_hedge" for a in n.names) for n in ast.walk(tree)) \
                or any(isinstance(n, ast.Import) and any("brain_hedge" in a.name for a in n.names) for n in ast.walk(tree)):
            users.add(path.relative_to(repo).as_posix())
    assert users == {"backend/core/voice_brain_lane.py"}
    lane_tree = ast.parse((repo / "backend" / "core" / "voice_brain_lane.py").read_text(encoding="utf-8"))
    racing = [fn.name for fn in ast.walk(lane_tree) if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
              and any(isinstance(n, ast.Attribute) and n.attr == "race" for n in ast.walk(fn))]
    assert racing == ["stream"]
    assert "hedge" not in inspect.signature(lane.paid_call).parameters
    assert "hedge" in inspect.signature(lane.stream).parameters


def test_the_policy_says_whom_a_second_request_is_made_to(monkeypatch):
    """``hedging.secondary`` in the policy file: empty is the same provider
    and model; what it names is what the plan carries. As shipped (operator
    decision 2026-11-24) it names ANOTHER provider, so one provider's slow
    start or outage is not the second request's too."""
    from backend.core import policy_file

    shipped = bh.policy()
    assert shipped.secondary_provider == "claude" and shipped.secondary_model
    assert shipped.secondary_provider != lane.LANE
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda name: {**real(name), "secondary": {}} if name == "hedging"
                        else real(name))
    same = bh.window(lane.FAST, FLASH, provider=lane.LANE)
    assert same is not None and (same.provider, same.model) == (lane.LANE, FLASH)

    monkeypatch.setattr(policy_file, "section", lambda name: {
        **real(name), "secondary": {"provider": " claude ", "model": "claude-haiku-5-5"}} if name == "hedging"
        else real(name))
    named = bh.policy()
    assert (named.secondary_provider, named.secondary_model) == ("claude", "claude-haiku-5-5")
    other = bh.window(lane.FAST, FLASH, provider=lane.LANE)
    assert (other.provider, other.model) == ("claude", "claude-haiku-5-5")
    monkeypatch.setattr(policy_file, "section", lambda name: {**real(name), "secondary": {"model": "another-model"}}
                        if name == "hedging" else real(name))
    model_only = bh.window(lane.FAST, FLASH, provider=lane.LANE)
    assert (model_only.provider, model_only.model) == (lane.LANE, "another-model")

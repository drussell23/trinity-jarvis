"""core.recurring_failure: a failed tick of a recurring task is said, counted and backed off (kernel audit K6)."""
import asyncio
import importlib.util
import json
import logging
import sys
from pathlib import Path

import pytest

from backend.core import recurring_failure as rf

REPO = Path(__file__).resolve().parents[2]
B = rf.Bounds(first_backoff_s=1.0, max_backoff_s=8.0, streak_gap_s=100.0, say_every_s=50.0, degraded_after=3)
GOOD = {"first_backoff_s": 1, "max_backoff_s": 8, "streak_gap_s": 100, "say_every_s": 50, "degraded_after": 3}


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    rf.reset_for_tests()
    monkeypatch.setattr(rf, "bounds", lambda: B)
    yield
    rf.reset_for_tests()


@pytest.fixture
def said(caplog):
    caplog.set_level(logging.WARNING, logger=rf.logger.name)
    return lambda: [r.getMessage() for r in caplog.records if r.name == rf.logger.name and r.levelno == logging.WARNING]


# ------------------------------------------------------------------ the policy

def test_the_policy_bounds_are_validated():
    assert rf.parse(GOOD) == B
    for key in GOOD:
        assert rf.parse({k: v for k, v in GOOD.items() if k != key}) is None
        for bad in (0, -1, True, "x", None):
            assert rf.parse({**GOOD, key: bad}) is None, (key, bad)
    assert rf.parse({**GOOD, "first_backoff_s": 9}) is None          # first wait past the longest
    assert rf.parse({**GOOD, "first_backoff_s": 8}).first_backoff_s == 8.0


def test_the_shipped_policy_holds(monkeypatch):
    monkeypatch.undo()
    assert rf.bounds() is not None


def test_an_unreadable_policy_gives_no_bounds(monkeypatch):
    monkeypatch.undo()
    from backend.core import policy_file
    monkeypatch.setattr(policy_file, "section", lambda name: (_ for _ in ()).throw(OSError("x")))
    assert rf.bounds() is None


# ------------------------------------------------------------------ backoff and streaks

def test_the_first_failure_keeps_the_loops_pace_then_the_wait_doubles_to_the_cap():
    assert [rf.backoff_s(n, B) for n in range(1, 8)] == [0.0, 1.0, 2.0, 4.0, 8.0, 8.0, 8.0]
    assert rf.backoff_s(5, None) == 0.0


def test_each_failure_in_a_row_waits_longer_and_a_quiet_gap_starts_over():
    waits = [rf.note(ValueError("x"), site="s", now=t) for t in (0.0, 1.0, 2.0, 3.0)]
    assert waits == [0.0, 1.0, 2.0, 4.0]
    assert rf.note(ValueError("x"), site="s", now=3.0 + B.streak_gap_s) == 8.0     # within the gap: same streak
    assert rf.note(ValueError("x"), site="s", now=3.0 + 2 * B.streak_gap_s + 0.1) == 0.0


def test_two_loops_keep_two_streaks():
    rf.note(ValueError("x"), site="a", now=0.0)
    assert rf.note(ValueError("x"), site="b", now=0.0) == 0.0


# ------------------------------------------------------------------ saying it

def test_a_failure_is_said_once_per_period_and_a_new_error_type_at_once(said):
    rf.note(ValueError("first"), site="s", now=0.0)
    rf.note(ValueError("again"), site="s", now=1.0)
    rf.note(KeyError("other"), site="s", now=2.0)
    rf.note(ValueError("later"), site="s", now=B.say_every_s)
    rf.note(ValueError("x"), site="t", now=3.0)
    got = said()
    assert len(got) == 4
    assert got[0] == "[RecurringFailure] s failed (1 in a row): ValueError: first"
    assert "KeyError: 'other'" in got[1] and "(3 in a row)" in got[1]
    assert "ValueError: later" in got[2] and got[3].startswith("[RecurringFailure] t failed (1 in a row)")


def test_a_loop_failing_again_and_again_is_said_degraded_with_its_wait(said):
    for t in range(3):
        rf.note(ValueError("x"), site="s", now=float(t) * B.say_every_s)
    assert "degraded" not in said()[1] and said()[2].endswith("; degraded, next try in 2s")


def test_a_long_error_is_cut(said):
    rf.note(ValueError("y" * 1000), site="s", now=0.0)
    assert len(said()[0]) < 400


def test_without_bounds_every_failure_is_said_and_nothing_waits(monkeypatch, said):
    monkeypatch.setattr(rf, "bounds", lambda: None)
    assert [rf.note(ValueError("x"), site="s", now=float(t)) for t in range(3)] == [0.0, 0.0, 0.0]
    assert len(said()) == 3 and rf.degraded() == {}


def test_cancellation_is_not_a_failure(said):
    assert rf.note(asyncio.CancelledError(), site="s", now=0.0) == 0.0
    assert said() == [] and rf.degraded(now=0.0) == {}


# ------------------------------------------------------------------ degraded

def test_degraded_lists_a_loop_failing_in_a_row_until_it_goes_quiet():
    for t in (0.0, 1.0):
        rf.note(ValueError("x"), site="s", now=t)
    assert rf.degraded(now=1.0) == {}
    rf.note(OSError("disk"), site="s", now=2.0)
    assert rf.degraded(now=2.0) == {"s": {"count": 3, "since_s": 2.0, "last_error": "OSError: disk"}}
    assert rf.degraded(now=2.0 + B.streak_gap_s) != {}
    assert rf.degraded(now=2.1 + B.streak_gap_s) == {}


def test_degraded_is_empty_without_bounds(monkeypatch):
    for t in range(4):
        rf.note(ValueError("x"), site="s", now=float(t))
    monkeypatch.setattr(rf, "bounds", lambda: None)
    assert rf.degraded(now=3.0) == {}


# ------------------------------------------------------------------ after(): the one call a handler makes

class Loops:
    async def _health_monitor_loop(self, exc):
        await rf.after(exc)


class Other:
    async def _health_monitor_loop(self, exc):
        await rf.after(exc)


def test_after_names_the_loop_by_its_qualified_name_and_waits_out_the_backoff(monkeypatch, said):
    slept = []
    async def sleep(s):
        slept.append(s)
    monkeypatch.setattr(rf.asyncio, "sleep", sleep)
    for _ in range(3):
        asyncio.run(Loops()._health_monitor_loop(ValueError("x")))
    asyncio.run(Other()._health_monitor_loop(ValueError("x")))
    assert slept == [1.0, 2.0]
    sites = [m.split(" failed ")[0].removeprefix("[RecurringFailure] ") for m in said()]
    assert sites == ["tests/core/test_recurring_failure.py in Loops._health_monitor_loop",
                     "tests/core/test_recurring_failure.py in Other._health_monitor_loop"]


def test_a_given_site_is_used_as_is(monkeypatch, said):
    asyncio.run(rf.after(ValueError("x"), site="named"))
    assert said()[0].startswith("[RecurringFailure] named failed")


def test_site_of_a_frame_it_cannot_place_is_its_bare_name(monkeypatch):
    from backend.core import turn_trace
    monkeypatch.setattr(turn_trace, "place", lambda *a: (_ for _ in ()).throw(RuntimeError("x")))
    assert rf.site_of(sys._getframe()) == "test_site_of_a_frame_it_cannot_place_is_its_bare_name"
    assert rf.site_of(None) == "unknown"


# ------------------------------------------------------------------ the kernel

def _survey():
    spec = importlib.util.spec_from_file_location("kernel_loops", REPO / "tests/core/kernel_loops.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_no_recurring_loop_in_the_kernel_fails_quietly_beyond_the_recorded_ones():
    """The ratchet: a new quiet loop fails, and so does a converted one going back.
    Converting one more removes it from the baseline (kernel_quiet_loops_baseline.json)."""
    quiet = _survey().quiet_ticks((REPO / "unified_supervisor.py").read_text(encoding="utf-8"))
    baseline = json.loads((REPO / "tests/core/kernel_quiet_loops_baseline.json").read_text(encoding="utf-8"))
    assert sorted(set(quiet) - set(baseline)) == [], "a recurring loop fails quietly: use recurring_failure.after"
    assert sorted(set(baseline) - set(quiet)) == [], "fixed: remove these from the baseline"


#: One module holding each kind of loop the survey must tell apart.
_SURVEY_SAMPLE = '''
async def quiet():
    while True:
        try:
            pass
        except Exception as e:
            log.debug(e)
        await asyncio.sleep(1)

async def said():
    while True:
        try:
            pass
        except Exception as e:
            await recurring_failure.after(e)
        except ValueError:
            pass
        await asyncio.sleep(1)

async def rate_limited():
    while True:
        try:
            pass
        except BaseException:
            _rate_limited_log(log, "warning", "k", "m")
        try:
            pass
        except (OSError, Exception):
            _rate_limited_log(log, "debug", "k", "m")
        await asyncio.wait_for(x, 1)

async def bare():
    while True:
        try:
            pass
        except:
            log.debug("x")
        await asyncio.sleep(1)

class C:
    async def untried(self):
        while True:
            await asyncio.sleep(1)
            def inner():
                while True:
                    time.sleep(1)

def not_a_loop():
    try:
        pass
    except Exception:
        pass
'''


def test_the_survey_tells_quiet_from_said():
    src = _SURVEY_SAMPLE
    assert _survey().quiet_ticks(src) == ["C.untried#untried", "C.untried.inner#untried", "bare#1", "quiet#1",
                                          "rate_limited#1"]


def test_a_kernel_loop_that_keeps_failing_is_said_and_backs_off(monkeypatch, said):
    """The kernel's heartbeat loop, driven for real: each failed write is counted,
    the first is said with the loop's name, and the waits grow."""
    import unified_supervisor as us
    manager = object.__new__(us.ProgressiveReadinessManager)     # no __init__: it writes to the state dir
    manager._heartbeat_interval = 0.0
    writes, slept = [], []
    def write():
        writes.append(1)
        raise OSError("disk full")
    manager._write_heartbeat = write
    real_sleep = asyncio.sleep
    async def sleep(seconds, *args, **kwargs):
        slept.append(seconds)
        if len(writes) >= 4:
            manager._shutdown_event.set()
        await real_sleep(0)
    async def go():
        manager._shutdown_event = asyncio.Event()
        monkeypatch.setattr(asyncio, "sleep", sleep)
        await manager._heartbeat_loop()
    asyncio.run(go())
    assert [s for s in slept if s > 0] == [1.0, 2.0, 4.0]
    assert said()[0] == ("[RecurringFailure] unified_supervisor.py in ProgressiveReadinessManager._heartbeat_loop "
                         "failed (1 in a row): OSError: disk full")


# ------------------------------------------------------------------ a per-turn path

def test_a_per_turn_failure_is_a_failed_stage_on_the_turn_and_is_said(monkeypatch, said):
    from backend.core import turn_trace
    seen = []
    monkeypatch.setattr(turn_trace, "start", lambda name: ("span", name))
    monkeypatch.setattr(turn_trace, "finish", lambda span, error: seen.append((span, error)))
    boom = KeyError("mode")
    rf.on_turn(boom, "mode_dispatcher.on_transcript")
    assert seen == [(("span", "mode_dispatcher.on_transcript"), boom)]
    assert said() == ["[RecurringFailure] turn: mode_dispatcher.on_transcript failed (1 in a row): KeyError: 'mode'"]


def test_a_trace_that_breaks_still_leaves_the_failure_said(monkeypatch, said):
    from backend.core import turn_trace
    monkeypatch.setattr(turn_trace, "start", lambda name: (_ for _ in ()).throw(RuntimeError("no tracer")))
    rf.on_turn(ValueError("x"), "hook")
    assert len(said()) == 1


def test_the_kernels_transcript_hook_reports_on_the_turn():
    import ast
    tree = ast.parse((REPO / "unified_supervisor.py").read_text(encoding="utf-8"))
    hooks = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)
             and n.name == "_forward_transcript_to_mode_dispatcher"]
    handlers = [h for hook in hooks for h in ast.walk(hook) if isinstance(h, ast.ExceptHandler)]
    calls = [getattr(c.func, "attr", "") for h in handlers for c in ast.walk(h) if isinstance(c, ast.Call)]
    assert len(hooks) == 1 and handlers and calls == ["on_turn"]

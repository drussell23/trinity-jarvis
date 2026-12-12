"""backend.core.host_power -- was this machine asleep? One answer, for every watchdog.

2026-11-30: the Mac slept from 09:09 to 10:04 and the log read as a system
falling apart (stalls #103-#110, a "stalled" microphone tap, a slow spawn).
Every one of those lines was within seconds of a wake. These tests pin the
fact the watchdogs now ask for, and what each of them does with it.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, List, Optional

import pytest

from backend.core import host_power as hp
from backend.core import policy_file

POLICY = {"min_sleep_s": 1.0, "wake_settle_s": 30.0}


class Clocks:
    """The machine's clocks, in the test's hands."""

    def __init__(self) -> None:
        self.asleep: Optional[float] = 500.0        # total suspended since "boot"
        self.mono = 1000.0
        self.wall = 1_700_000_000.0

    def sleep(self, seconds: float) -> None:        # the machine is suspended: only these two move
        self.asleep += seconds
        self.wall += seconds

    def run(self, seconds: float) -> None:          # the machine runs
        self.mono += seconds
        self.wall += seconds

    def watch(self) -> hp.Watch:
        return hp.Watch(suspended=lambda: self.asleep, monotonic=lambda: self.mono, wall=lambda: self.wall)


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    held = dict(POLICY)
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: dict(held) if n == "host_power" else real(n, *a, **k))
    hp.reset_for_tests()
    yield held
    hp.reset_for_tests()


# -- the fact ---------------------------------------------------------------------------------------------

def test_this_machines_two_clocks_can_be_read_and_never_run_backwards():
    first = hp.suspended_s()
    assert first is not None and first >= 0.0                              # a Mac or a Linux box: both have a pair
    assert hp.suspended_s() >= first - 0.01 and hp._pair() is not None


def test_where_there_is_no_pair_of_clocks_it_never_slept(monkeypatch):
    monkeypatch.setattr(hp, "_PAIRS", (("CLOCK_NOT_HERE", "CLOCK_NOR_THIS"),))
    assert hp._pair() is None and hp.suspended_s() is None
    watch = hp.Watch()
    assert watch.observe(min_sleep_s=1.0) is None and watch.waking(min_sleep_s=1.0, wake_settle_s=30.0) is None


def test_a_clock_that_cannot_be_read_is_none_never_an_error(monkeypatch):
    def broken(_clock):
        raise OSError("clock")
    monkeypatch.setattr(hp.time, "clock_gettime", broken)
    assert hp.suspended_s() is None


# -- noticing a wake ---------------------------------------------------------------------------------------

def test_a_machine_that_only_runs_never_woke():
    clocks = Clocks()
    watch = clocks.watch()
    for _ in range(5):
        clocks.run(60)
        assert watch.observe(min_sleep_s=1.0) is None
    assert (watch.last, watch.wakes, watch.slept_s) == (None, 0, 0.0)


def test_a_sleep_is_noticed_once_with_how_long_and_when():
    clocks = Clocks()
    watch = clocks.watch()
    clocks.run(10)
    clocks.sleep(276)
    wake = watch.observe(min_sleep_s=1.0)
    assert wake == hp.Wake(276.0, clocks.mono, clocks.wall) and watch.last is wake
    assert watch.observe(min_sleep_s=1.0) is None                          # the same sleep is not a second wake
    assert (watch.wakes, watch.slept_s) == (1, 276.0)
    assert wake.said() == "the Mac was asleep for 276 s until " + time.strftime("%H:%M:%S", time.localtime(clocks.wall))


def test_a_drift_below_the_minimum_is_not_a_sleep_but_short_sleeps_add_up():
    clocks = Clocks()
    watch = clocks.watch()
    clocks.sleep(0.4)
    assert watch.observe(min_sleep_s=1.0) is None
    clocks.sleep(0.4)
    assert watch.observe(min_sleep_s=1.0) is None
    clocks.sleep(0.4)
    wake = watch.observe(min_sleep_s=1.0)
    assert wake is not None and wake.slept_s == pytest.approx(1.2)
    clocks.sleep(1.0)
    assert watch.observe(min_sleep_s=1.0).slept_s == pytest.approx(1.0)    # exactly the minimum counts


def test_waking_holds_for_the_settle_time_after_the_wake_and_no_longer():
    clocks = Clocks()
    watch = clocks.watch()
    assert watch.waking(min_sleep_s=1.0, wake_settle_s=30.0) is None       # it has not slept
    clocks.sleep(100)
    first = watch.waking(min_sleep_s=1.0, wake_settle_s=30.0)              # asking is what notices it
    assert first is not None and first.slept_s == 100.0
    clocks.run(30)
    assert watch.waking(min_sleep_s=1.0, wake_settle_s=30.0) is first      # exactly at the edge: still waking
    clocks.run(0.5)
    assert watch.waking(min_sleep_s=1.0, wake_settle_s=30.0) is None
    clocks.sleep(50)                                                       # it sleeps again: waking again
    assert watch.waking(min_sleep_s=1.0, wake_settle_s=30.0).slept_s == 50.0 and watch.wakes == 2


def test_clocks_that_stop_being_readable_are_not_a_wake_when_they_come_back():
    clocks = Clocks()
    watch = clocks.watch()
    clocks.asleep = None
    assert watch.observe(min_sleep_s=1.0) is None
    clocks.asleep = 9000.0                                                 # readable again, far from where it was
    assert watch.observe(min_sleep_s=1.0) is None and watch.wakes == 0
    clocks.sleep(5)
    assert watch.observe(min_sleep_s=1.0).slept_s == 5.0


# -- the policy and the one question ------------------------------------------------------------------------

def test_the_shipped_policy_holds(monkeypatch):
    monkeypatch.undo()
    hp.reset_for_tests()
    found = hp.policy()
    assert found is not None and found["min_sleep_s"] > 0 and found["wake_settle_s"] > 0


@pytest.mark.parametrize("change", [{"min_sleep_s": 0}, {"wake_settle_s": -1}, {"wake_settle_s": "soon"}])
def test_a_policy_that_does_not_hold_recognises_no_sleep_and_says_so_once(fresh, caplog, change):
    fresh.update(change)
    with caplog.at_level("WARNING", logger=hp.logger.name):
        assert hp.policy() is None and hp.policy() is None and hp.waking() is None
    assert caplog.text.count("a sleeping machine is not recognised") == 1


def test_the_one_question_uses_the_process_watch_and_the_policys_bounds(monkeypatch):
    clocks = Clocks()
    monkeypatch.setattr(hp, "_WATCH", clocks.watch())
    assert hp.waking() is None and hp.status() == {"wakes": 0, "slept_s": 0.0, "last": ""}
    clocks.sleep(276)
    wake = hp.waking()
    assert wake is not None and hp.get().last is wake
    assert hp.status() == {"wakes": 1, "slept_s": 276.0, "last": wake.said()}
    clocks.run(31)
    assert hp.waking() is None


def test_a_broken_watch_is_never_a_wake(monkeypatch):
    def broken():
        raise RuntimeError("watch")
    monkeypatch.setattr(hp, "get", broken)
    assert hp.waking() is None and hp.status() == {"wakes": 0, "slept_s": 0.0, "last": ""}


# -- the loop sentinel: the host's absence is not a stall --------------------------------------------------------

def a_wake(slept: float = 276.0) -> hp.Wake:
    return hp.Wake(slept, time.monotonic(), time.time())


def sentinel(monkeypatch, wake: Optional[hp.Wake]):
    from backend.hud import loop_sentinel as ls
    monkeypatch.setattr(hp, "waking", lambda: wake)
    held = ls.LoopSentinel()
    held._health = ls.LoopHealth(started_at=time.monotonic() - 100.0)
    reported: List[Any] = []
    monkeypatch.setattr(held, "_schedule_ouroboros_report", reported.append)
    return ls, held, reported


async def one_probe(ls: Any, held: Any, monkeypatch, lag: float) -> None:
    """Run the sentinel's own watch loop for exactly one probe that comes back *lag* late."""
    monkeypatch.setattr(ls, "probe_interval_s", lambda: 0.01)
    monkeypatch.setattr(ls, "stall_threshold_s", lambda: 0.25)
    real_sleep = asyncio.sleep
    calls = {"n": 0}

    async def late(seconds: float) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            time.sleep(lag)                                                # the loop is not served
            await real_sleep(0)
            return
        raise asyncio.CancelledError()
    monkeypatch.setattr(ls.asyncio, "sleep", late)
    await held._watch()


def test_the_loop_away_while_the_mac_wakes_is_said_as_that_and_not_counted(monkeypatch, caplog):
    ls, held, reported = sentinel(monkeypatch, a_wake())
    with caplog.at_level("INFO", logger=ls.logger.name):
        asyncio.run(one_probe(ls, held, monkeypatch, 0.4))
    h = held._health
    assert (h.stalls, h.total_stalled_s, h.worst_lag_s, h.recent) == (0, 0.0, 0.0, [])
    assert h.wake_stalls == 1 and 0.3 < h.wake_stalled_s < 2.0 and h.availability == 1.0
    assert reported == []                                                  # never sent to O+V as code to fix
    [line] = [r for r in caplog.records if "while the Mac was waking" in r.getMessage()]
    assert line.levelno == logging.INFO and "the Mac was asleep for 276 s until" in line.getMessage()
    assert "EVENT LOOP STALLED" not in caplog.text
    said = held.health()
    assert said["stalls"] == 0 and said["wake_stalls"] == 1 and said["wake_stalled_s"] == round(h.wake_stalled_s, 3)


def test_the_same_absence_with_no_wake_is_a_stall_as_before(monkeypatch, caplog):
    ls, held, reported = sentinel(monkeypatch, None)
    with caplog.at_level("INFO", logger=ls.logger.name):
        asyncio.run(one_probe(ls, held, monkeypatch, 0.4))
    h = held._health
    assert h.stalls == 1 and h.wake_stalls == 0 and h.total_stalled_s > 0.3 and len(reported) == 1
    assert "EVENT LOOP STALLED" in caplog.text and h.availability < 1.0


def test_a_probe_that_comes_back_on_time_does_not_ask_the_clocks_at_all(monkeypatch):
    from backend.hud import loop_sentinel as ls
    asked: List[int] = []
    monkeypatch.setattr(hp, "waking", lambda: asked.append(1) or None)
    held = ls.LoopSentinel()
    held._health = ls.LoopHealth(started_at=time.monotonic())
    asyncio.run(one_probe(ls, held, monkeypatch, 0.0))
    assert asked == [] and held._health.probes == 1


def test_a_host_power_that_breaks_leaves_the_stall_reported(monkeypatch):
    from backend.hud import loop_sentinel as ls

    def broken():
        raise RuntimeError("clocks")
    monkeypatch.setattr(hp, "waking", broken)
    assert ls.LoopSentinel._waking() is None


# -- the stall sampler: no dump for a waking machine, and a budget that comes back --------------------------------

def sampler(monkeypatch, *, window: Optional[float], cap: int = 2):
    from backend.hud import stall_sampler as st
    monkeypatch.setattr(st, "max_dumps", lambda: cap)
    monkeypatch.setattr(st, "dump_window_s", lambda: window)
    return st, st.StallSampler()


def test_the_budget_is_for_a_window_and_comes_back_when_a_dump_leaves_it(monkeypatch):
    st, held = sampler(monkeypatch, window=100.0)
    held._dumped_at = [10.0, 60.0]
    held._dumps = 2
    assert held._spent(100.0) == 2                                         # both inside the last 100 s
    assert held._spent(110.0) == 1 and held._dumped_at == [60.0]           # exactly a window old: out
    assert held._spent(200.0) == 0 and held._dumps == 2                    # the lifetime count is still the count


def test_with_no_window_in_the_policy_the_budget_is_for_the_process_as_it_was(monkeypatch):
    st, held = sampler(monkeypatch, window=None)
    held._dumped_at, held._dumps = [10.0], 7
    assert held._spent(10_000.0) == 7


def run_once(st: Any, held: Any, monkeypatch, *, beat: float, waking: bool) -> List[float]:
    """One pass of the sampler's own loop over a loop that has been wedged since *beat*."""
    captured: List[float] = []
    monkeypatch.setattr(st, "trigger_s", lambda: 0.5)
    monkeypatch.setattr(st, "min_gap_s", lambda: 1.0)
    monkeypatch.setattr(st, "severe_stall_s", lambda: None)
    monkeypatch.setattr(held, "_heartbeat", lambda: beat)
    monkeypatch.setattr(held, "_capture", captured.append)
    monkeypatch.setattr(held, "_host_is_waking", lambda: waking)
    waits = iter([False, True])
    monkeypatch.setattr(held._stop, "wait", lambda _interval: next(waits))
    held._run()
    return captured


def test_a_wedged_loop_is_dumped_and_one_on_a_waking_machine_is_not(monkeypatch):
    st, held = sampler(monkeypatch, window=100.0)
    assert len(run_once(st, held, monkeypatch, beat=time.monotonic() - 5.0, waking=True)) == 0
    assert held._dumps == 0 and held._dumped_at == []                      # no budget spent on the host's waking
    assert len(run_once(st, held, monkeypatch, beat=time.monotonic() - 5.0, waking=False)) == 1
    assert held._dumps == 1 and len(held._dumped_at) == 1


def test_a_spent_budget_stops_dumps_says_so_once_and_resumes_when_the_window_frees(monkeypatch, caplog):
    st, held = sampler(monkeypatch, window=100.0, cap=1)
    now = time.monotonic()
    held._dumped_at, held._dumps = [now - 5.0], 1
    held._last_dump = now - 50.0
    with caplog.at_level("WARNING", logger=st.logger.name):
        assert run_once(st, held, monkeypatch, beat=now - 3.0, waking=False) == []
        assert run_once(st, held, monkeypatch, beat=now - 2.0, waking=False) == []
    assert caplog.text.count("dump cap (1 in 100 s) reached") == 1
    assert "until the oldest leaves that window" in caplog.text
    held._dumped_at = [now - 150.0]                                        # the old dump has left the window
    assert len(run_once(st, held, monkeypatch, beat=now - 1.0, waking=False)) == 1
    assert held._capped_announced is False and held._dumps == 2


def test_the_shipped_policy_gives_the_dump_budget_a_window():
    from backend.hud import stall_sampler as st
    assert st.dump_window_s() is not None and st.dump_window_s() > st.min_gap_s()


def test_the_samplers_question_is_host_powers_and_a_fault_there_still_dumps(monkeypatch):
    from backend.hud import stall_sampler as st
    monkeypatch.setattr(hp, "waking", lambda: a_wake())
    assert st.StallSampler._host_is_waking() is True
    monkeypatch.setattr(hp, "waking", lambda: None)
    assert st.StallSampler._host_is_waking() is False

    def broken():
        raise RuntimeError("clocks")
    monkeypatch.setattr(hp, "waking", broken)
    assert st.StallSampler._host_is_waking() is False


# -- the spawn seam ----------------------------------------------------------------------------------------------

class Probe:
    """The loop has already answered, 616.9 ms late (the measured line of 2026-11-30 10:05:01)."""

    def worst_ms(self) -> float:
        return 616.9

    def seal(self, settled) -> None:
        settled()


def told(monkeypatch, caplog, wake: Optional[hp.Wake]) -> List[logging.LogRecord]:
    from backend.core import spawn_seam as seam
    monkeypatch.setattr(hp, "waking", lambda: wake)
    monkeypatch.setattr(seam, "stall_bound_s", lambda: 0.25)
    record = seam.SpawnRecord(spawner="native_posix_spawn", program="screencapture", pid=70246, thread="jarvis-default_11",
                              on_loop_thread=False, wall_ms=65.3)
    done: List[Any] = []
    with caplog.at_level("DEBUG", logger=seam.logger.name):
        seam._told(record, Probe(), done.append)                           # type: ignore[arg-type]
    assert done == [record] and record.loop_answer_ms == 616.9
    return [r for r in caplog.records if "screencapture" in r.getMessage()]


def test_a_slow_answer_to_a_spawn_on_a_waking_machine_is_information_not_a_warning(monkeypatch, caplog):
    [line] = told(monkeypatch, caplog, a_wake())
    assert line.levelno == logging.INFO and "while the Mac was waking (the Mac was asleep for 276 s" in line.getMessage()


def test_the_same_slow_answer_on_a_machine_that_did_not_sleep_is_still_the_warning(monkeypatch, caplog):
    [line] = told(monkeypatch, caplog, None)
    assert line.levelno == logging.WARNING and "kept the loop waiting past the stall bound (250 ms)" in line.getMessage()


# -- what the hand mutants showed was unpinned ----------------------------------------------------------------------

def test_the_suspended_time_is_the_clock_that_runs_through_sleep_minus_the_one_that_stops(monkeypatch):
    through, stops = hp._pair()
    readings = {through: 600.0, stops: 100.0}
    monkeypatch.setattr(hp.time, "clock_gettime", lambda clock: readings[clock])
    assert hp.suspended_s() == 500.0
    readings[through] = 99.0                                               # never negative, whatever the clocks say
    assert hp.suspended_s() == 0.0


def test_a_spawn_the_loop_answered_in_time_is_not_about_waking_and_does_not_ask(monkeypatch, caplog):
    from backend.core import spawn_seam as seam

    class Quick(Probe):
        def worst_ms(self) -> float:
            return 3.0
    asked: List[int] = []
    monkeypatch.setattr(hp, "waking", lambda: asked.append(1) or a_wake())
    monkeypatch.setattr(seam, "stall_bound_s", lambda: 0.25)
    record = seam.SpawnRecord(spawner="native_posix_spawn", program="screencapture", pid=1, thread="t",
                              on_loop_thread=False, wall_ms=5.0)
    with caplog.at_level("DEBUG", logger=seam.logger.name):
        seam._told(record, Quick(), None)                                  # type: ignore[arg-type]
    [line] = [r for r in caplog.records if "screencapture" in r.getMessage()]
    assert line.levelno == logging.DEBUG and "waking" not in line.getMessage() and asked == []


# -- the epoch: for a watchdog that resets itself once per wake ------------------------------------------------------

def test_the_wake_state_carries_an_epoch_that_only_grows_and_the_one_settle_bound(monkeypatch):
    clocks = Clocks()
    monkeypatch.setattr(hp, "_WATCH", clocks.watch())
    assert hp.wake_state() == hp.WakeState(0, None, 0.0, False)            # it never slept
    clocks.run(5)
    clocks.sleep(276)
    first = hp.wake_state()                                                # asking is what notices the wake
    assert first == hp.WakeState(1, clocks.mono, 276.0, True)
    clocks.run(10)
    assert hp.wake_state() == first                                        # the same wake: the same epoch
    clocks.run(21)                                                         # past wake_settle_s (30)
    settled = hp.wake_state()
    assert settled == hp.WakeState(1, first.last_wake_monotonic_s, 276.0, False)
    clocks.sleep(12)
    second = hp.wake_state()
    assert second.epoch == 2 and second.slept_duration_s == 12.0 and second.waking is True
    assert second.last_wake_monotonic_s > first.last_wake_monotonic_s
    assert hp.waking() is hp.get().last                                    # the one-shot answer and the state agree


def test_a_watchdog_resets_exactly_once_per_wake_by_comparing_epochs(monkeypatch):
    clocks = Clocks()
    monkeypatch.setattr(hp, "_WATCH", clocks.watch())
    seen, resets = hp.wake_state().epoch, 0
    for step in ("run", "sleep", "run", "run", "sleep", "sleep", "run"):
        (clocks.sleep if step == "sleep" else clocks.run)(40)
        now = hp.wake_state().epoch
        if now != seen:
            seen, resets = now, resets + 1
    assert resets == 3 and seen == 3                                       # three sleeps were seen: three resets, no more


def test_without_a_policy_or_with_a_broken_watch_the_state_is_that_it_never_slept(monkeypatch, fresh):
    fresh.update(wake_settle_s=0)
    assert hp.wake_state() == hp.WakeState(0, None, 0.0, False)
    fresh.update(wake_settle_s=30.0)

    def broken():
        raise RuntimeError("watch")
    monkeypatch.setattr(hp, "get", broken)
    assert hp.wake_state() == hp.WakeState(0, None, 0.0, False)

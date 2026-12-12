"""backend.core.power_leases + backend.core.power_source -- when JARVIS keeps the Mac awake.

No test asks macOS to keep the Mac awake except the one native round trip
(an idle-sleep assertion held for milliseconds, then checked gone). The
registry under test asks a recording stand-in (``Assertions(real=False)``),
and power changes come from a real thread through the same callback macOS's
notifications use.
"""
from __future__ import annotations

import asyncio
import copy
import json
import os
import stat
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend.core import power_leases as pl
from backend.core import power_source as ps
from backend.core import policy_file

ROOT = Path(__file__).resolve().parents[2]
SHIPPED = pl.checked(policy_file.section("power_management"))


@pytest.fixture(autouse=True)
def no_real_state(monkeypatch):
    """A registry here writes only where the test says: asking for the real
    state folders fails the test instead of writing there."""
    from backend.core import state_dirs

    def refused():
        raise AssertionError("a test asked for the real state folders")
    monkeypatch.setattr(state_dirs, "get", refused)


def P(**over: Any) -> Dict[str, Any]:
    """The shipped policy with dotted overrides: P(**{"on_ac.max_idle_awake_s": 5})."""
    found = copy.deepcopy(SHIPPED)
    for dotted, value in over.items():
        where = found
        *path, last = dotted.split(".")
        for key in path:
            where = where[key]
        where[last] = value
    return found


def R(source=ps.AC, pct=None, low=False, thermal=ps.NOMINAL, charging=None) -> ps.PowerReading:
    return ps.PowerReading(source, pct, charging, low, thermal)


def L(holder: str, *, kind=pl.TASK, display=False, expires=None, said=None, scope="") -> pl.Lease:
    return pl.Lease(holder=holder, scope=scope, kind=kind, said=said or holder, display=display, ttl_s=None,
                    started=0.0, expires=expires)


# -- the decision: the whole policy matrix ---------------------------------------------------------------------------

IDLE = L("voice_listening_ac", kind=pl.IDLE, said="the microphone is listening")
TASK = L("active_turn", said="a reply is under way")
SHOW = L("ghost_hands", display=True, said="a task on the screen is running")


@pytest.mark.parametrize("reading, leases, now, system, display, yielded", [
    (R(ps.AC), [IDLE], 1.0, True, False, ""),                                  # mains: listening keeps it awake
    (R(ps.AC), [IDLE], 99.0, False, False, ""),                                # ...until the idle window ends
    (R(ps.AC), [], 1.0, False, False, ""),                                     # nothing asks: nothing held
    (R(ps.BATTERY, 80), [IDLE], 1.0, False, False, ""),                        # battery: idle never counts
    (R(ps.BATTERY, 80), [TASK], 1.0, True, False, ""),                         # ...a task does
    (R(ps.BATTERY, 80), [IDLE, TASK], 1.0, True, False, ""),
    (R(ps.BATTERY, 20), [TASK], 1.0, False, False, "the battery is at 20%"),   # at the floor: yield
    (R(ps.BATTERY, 21), [TASK], 1.0, True, False, ""),
    (R(ps.AC, 10), [TASK], 1.0, True, False, ""),                              # a low charge on mains is charging
    (R(ps.AC, low=True), [IDLE, TASK], 1.0, False, False, "Low Power Mode is on"),
    (R(ps.BATTERY, 90, low=True), [TASK], 1.0, False, False, "Low Power Mode is on"),
    (R(ps.AC, thermal=ps.FAIR), [TASK], 1.0, True, False, ""),
    (R(ps.AC, thermal=ps.SERIOUS), [TASK], 1.0, False, False, "the Mac is running hot (thermal state serious)"),
    (R(ps.BATTERY, 90, thermal=ps.CRITICAL), [SHOW], 1.0, False, False, "the Mac is running hot (thermal state critical)"),
    (R(ps.AC), [SHOW], 1.0, True, True, ""),                                    # the display only for a display lease
    (R(ps.BATTERY, 50), [SHOW, IDLE], 1.0, True, True, ""),
    (R(ps.UPS, 50), [IDLE], 1.0, False, False, ""),                            # a UPS is not mains
    (R(ps.UPS, 15), [TASK], 1.0, False, False, "the battery is at 15%"),
    (R(ps.UNKNOWN), [IDLE], 1.0, False, False, ""),                            # unknown power: battery's rules
    (R(ps.UNKNOWN), [TASK], 1.0, True, False, ""),
    (R(ps.AC), [L("active_turn", expires=1.0)], 1.0, False, False, ""),        # lapsed at this moment
])
def test_what_the_leases_and_the_power_ask_of_macos(reading, leases, now, system, display, yielded):
    decision = pl.decide(P(), reading, leases, now=now, idle_until=10.0)
    assert (decision.system, decision.display, decision.yielded) == (system, display, yielded)
    if system:
        assert decision.why == " and ".join(dict.fromkeys(decision.holders))
    elif yielded:
        assert decision.why == f"{yielded}, so the Mac sleeps as macOS decides"


def test_the_policy_moves_each_bound():
    task = [TASK]
    assert not pl.decide(P(**{"on_battery.allow_active_task_leases": False}), R(ps.BATTERY, 80), task, now=0,
                         idle_until=1).system
    assert pl.decide(P(**{"on_battery.idle_system_awake": True}), R(ps.BATTERY, 80), [IDLE], now=0, idle_until=1).system
    assert not pl.decide(P(**{"on_ac.idle_system_awake": False}), R(ps.AC), [IDLE], now=0, idle_until=1).system
    assert pl.decide(P(**{"on_ac.idle_display_awake": True}), R(ps.AC), [IDLE], now=0, idle_until=1).display
    off_mains = P(**{"on_ac.idle_display_awake": True, "on_battery.idle_system_awake": True})
    kept = pl.decide(off_mains, R(ps.BATTERY, 80), [IDLE], now=0, idle_until=1)
    assert kept.system and not kept.display                     # the idle display rule is for mains only
    assert not pl.decide(P(**{"on_ac.idle_display_awake": True}), R(ps.BATTERY, 80), [IDLE, TASK], now=0,
                         idle_until=1).display
    assert pl.decide(P(**{"on_battery.min_battery_pct": 10}), R(ps.BATTERY, 15), task, now=0, idle_until=1).system
    assert pl.decide(P(**{"on_battery.yield_on_low_power_mode": False}), R(ps.AC, low=True), task, now=0,
                     idle_until=1).system
    assert pl.decide(P(**{"thermal.yield_at_states": ("critical",)}), R(ps.AC, thermal=ps.SERIOUS), task, now=0,
                     idle_until=1).system


def test_why_nothing_is_held_is_said_plainly():
    assert pl.decide(P(), R(ps.AC), [IDLE], now=50, idle_until=10).why == (
        "nothing has been asked of JARVIS for a while, so the Mac may sleep when idle")
    assert pl.decide(P(), R(ps.BATTERY, 70), [IDLE], now=0, idle_until=10).why == (
        "on battery the Mac may sleep when idle; only a task in progress keeps it awake")
    assert pl.decide(P(), R(ps.AC), [], now=0, idle_until=10).why == "nothing needs the Mac awake"


# -- the policy, checked -----------------------------------------------------------------------------------------------

def test_the_shipped_policy_is_the_operators_decision():
    assert SHIPPED["enabled"] is True
    assert SHIPPED["on_ac"]["idle_system_awake"] is True and SHIPPED["on_ac"]["idle_display_awake"] is False
    assert SHIPPED["on_battery"]["idle_system_awake"] is False
    assert SHIPPED["on_battery"]["allow_active_task_leases"] is True
    assert SHIPPED["on_battery"]["yield_on_low_power_mode"] is True
    assert SHIPPED["thermal"]["yield_at_states"] == ("serious", "critical")
    holders = SHIPPED["leases"]["holders"]
    assert holders["voice_listening_ac"]["kind"] == pl.IDLE
    assert {h for h, spec in holders.items() if spec["kind"] == pl.TASK} == {
        "active_turn", "voice_enrollment", "ghost_hands", "ov_worktree_op"}
    assert [h for h, spec in holders.items() if spec["display"]] == ["ghost_hands"]
    assert SHIPPED["speech"]["speak_on_unplug_with_active_task"] and SHIPPED["speech"]["speak_on_safety_yield"]


@pytest.mark.parametrize("dotted, bad, words", [
    ("leases.holders.active_turn.kind", "forever", "kind is idle or task"),
    ("thermal.yield_at_states", ["hot"], "are not thermal states"),
    ("on_battery.min_battery_pct", True, "must be a number"),
    ("on_ac.max_idle_awake_s", 0, "must be a number >= 0.01"),
    ("on_ac.idle_system_awake", "yes", "must be true or false"),
    ("speech", None, "TypeError"),
])
def test_a_policy_that_does_not_hold_is_refused_by_name(monkeypatch, caplog, dotted, bad, words):
    raw = copy.deepcopy(policy_file.section("power_management"))
    where = raw
    *path, last = dotted.split(".")
    for key in path:
        where = where[key]
    where[last] = bad
    with pytest.raises(pl.PolicyError, match=words):
        pl.checked(raw)
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: raw if n == "power_management" else real(n, *a, **k))
    with caplog.at_level("WARNING", logger=pl.logger.name):
        assert pl.policy() is None
    assert "JARVIS keeps nothing awake" in caplog.text


# -- the registry -----------------------------------------------------------------------------------------------------

class Events:
    """macOS's notifications, stood in for: ``push`` delivers from a real thread."""

    made: List["Events"] = []

    def __init__(self, on_change, *, read, stop_wait_s):
        self.on_change, self.read, self.stop_wait_s = on_change, read, stop_wait_s
        self.started = self.stopped = False
        Events.made.append(self)

    def start(self):
        self.started = True
        return True

    def stop(self):
        self.stopped = True

    def push(self, reading):
        thread = threading.Thread(target=self.on_change, args=(reading,))
        thread.start()
        thread.join()


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class Trace:
    """turn_trace, stood in for: every lease is "in a turn"."""

    def __init__(self):
        self.started: List[tuple] = []
        self.finished: List[tuple] = []

    def start(self, name, **attributes):
        self.started.append((name, attributes))
        return name

    def finish(self, stage, error=None):
        self.finished.append((stage, error))


def registry(tmp_path, *, found=None, reading=None, said=None, trace=None, clock=None, events=Events):
    Events.made.clear()
    power = {"now": reading or R(ps.AC)}
    reg = pl.Registry(policy_reader=lambda: found if found is not None else P(), assertions=pl.Assertions(real=False),
                      read_power=lambda: power["now"], events=events, clock=clock or Clock(),
                      wall=lambda: 1_796_000_000.0, ledger=tmp_path / "power" / "ledger.jsonl",
                      say=(said.append if said is not None else None), trace=trace if trace is not None else Trace(),
                      states=tmp_path / "states")
    reg.power = power
    return reg


async def flush(reg):
    for _ in range(5):
        await asyncio.sleep(0)
        await reg.settled()


def test_a_lease_holds_the_system_awake_from_before_the_task_runs_until_it_ends(tmp_path):
    async def run():
        reg = registry(tmp_path, reading=R(ps.BATTERY, 70))
        await reg.start()
        assert reg.assertions.held() == {}
        async with reg.hold("active_turn", "what's the weather") as lease:
            assert reg.assertions.held() == {pl.SYSTEM_ASSERTION: "JARVIS: a reply is under way (what's the weather)"}
            assert lease.kind == pl.TASK and lease.ttl_s == 300.0
        await flush(reg)
        assert reg.assertions.held() == {} and lease.ended == "released"
        await reg.stop()
    asyncio.run(run())


def test_a_task_that_raises_still_lets_go(tmp_path):
    async def run():
        reg = registry(tmp_path)
        await reg.start()
        with pytest.raises(RuntimeError):
            async with reg.hold("ghost_hands", "send the email"):
                raise RuntimeError("the step failed")
        await flush(reg)
        assert reg.assertions.held() == {}
        await reg.stop()
    asyncio.run(run())


def test_overlapping_holders_share_one_assertion_and_it_goes_only_with_the_last(tmp_path):
    async def run():
        reg = registry(tmp_path, reading=R(ps.BATTERY, 70))
        await reg.start()
        first = reg.acquire("active_turn")
        second = reg.acquire("ov_worktree_op", "verify #12")
        await flush(reg)
        assert reg.assertions.held() == {
            pl.SYSTEM_ASSERTION: "JARVIS: a reply is under way and O+V is working on code (verify #12)"}
        reg.release(first)
        await flush(reg)
        assert reg.assertions.held() == {pl.SYSTEM_ASSERTION: "JARVIS: O+V is working on code (verify #12)"}
        kinds = [(kind, on) for kind, on, _ in reg.assertions.asked]
        # two leases taken together are one change to macOS; the release another, made before the old went
        assert kinds == [(pl.SYSTEM_ASSERTION, True)] * 2
        reg.release(second)
        reg.release(second)                                           # twice: once
        await flush(reg)
        assert reg.assertions.held() == {} and reg.assertions.asked[-1][:2] == (pl.SYSTEM_ASSERTION, False)
        await reg.stop()
    asyncio.run(run())


def test_many_concurrent_tasks_end_with_nothing_held(tmp_path):
    async def run():
        reg = registry(tmp_path, reading=R(ps.BATTERY, 70))
        await reg.start()

        async def task(i):
            async with reg.hold("ov_worktree_op", f"op {i}"):
                await asyncio.sleep(0.001 * (i % 5))
        await asyncio.gather(*(task(i) for i in range(40)))
        await flush(reg)
        assert reg.assertions.held() == {} and reg.state().holders == ()
        await reg.stop()
    asyncio.run(run())


def test_on_mains_listening_keeps_the_system_awake_until_the_idle_window_ends_and_activity_reopens_it(tmp_path):
    async def run():
        clock = Clock()
        reg = registry(tmp_path, found=P(**{"on_ac.max_idle_awake_s": 60}), clock=clock)
        await reg.start()
        reg.acquire("voice_listening_ac", "session")
        await flush(reg)
        assert reg.state().system_awake and not reg.state().display_awake
        clock.now += 61
        await reg.reconcile("tick")
        assert not reg.state().system_awake and reg.assertions.held() == {}
        reg.touch()
        await flush(reg)
        assert reg.state().system_awake
        await reg.stop()
    asyncio.run(run())


def test_the_next_lapse_is_one_timer_and_it_fires_by_itself(tmp_path):
    async def run():
        found = P(**{"leases.holders.active_turn.ttl_s": 0.05})
        trace = Trace()
        reg = registry(tmp_path, found=found, trace=trace, clock=__import__("time").monotonic)
        await reg.start()
        lease = reg.acquire("active_turn", "a hung reply")
        await flush(reg)
        assert reg.state().system_awake
        assert reg._timer is not None
        await asyncio.sleep(0.2)                                 # no reconcile asked for: the timer's own
        await flush(reg)
        assert not reg.state().system_awake and lease.ended == "expired"
        assert trace.finished[0][0] == "power_lease.active_turn" and isinstance(trace.finished[0][1], TimeoutError)
        reg.release(lease)                                       # the task ends late: nothing to undo
        await reg.stop()
    asyncio.run(run())


def test_a_hung_lease_expires_at_its_ttl_is_reported_and_renewing_keeps_a_live_one(tmp_path):
    async def run():
        clock = Clock()
        trace = Trace()
        reg = registry(tmp_path, clock=clock, trace=trace)
        await reg.start()
        hung = reg.acquire("voice_enrollment", "sample 3")
        alive = reg.acquire("voice_enrollment", "sample 4")
        clock.now += 800
        assert reg.renew(alive)
        clock.now += 101                                         # 901 s: past enrollment's 900
        await reg.reconcile("tick")
        assert hung.ended == "expired" and not alive.ended       # renewed at 800: lives to 1700
        assert alive.expires == 1000.0 + 800 + 900
        assert trace.started[0] == ("power_lease.voice_enrollment", {"scope": "sample 3", "ttl_s": 900.0})
        (stage, error), = trace.finished                          # the live one has not finished
        assert stage == "power_lease.voice_enrollment" and isinstance(error, TimeoutError)
        assert str(error) == "voice_enrollment held the Mac awake 901 s, its TTL is 900 s"
        assert reg.state().holders == ("your voice is being enrolled (sample 4)",)
        assert not reg.renew(hung)
        await reg.stop()
    asyncio.run(run())


def test_a_lease_is_never_longer_than_its_holders_ttl_and_unknown_holders_get_the_default(tmp_path, caplog):
    async def run():
        reg = registry(tmp_path)
        await reg.start()
        assert reg.acquire("active_turn", ttl_s=10_000).ttl_s == 300.0
        assert reg.acquire("active_turn", ttl_s=5).ttl_s == 5.0
        with caplog.at_level("INFO", logger=pl.logger.name):
            stranger = reg.acquire("someone_new")
        assert stranger.kind == pl.TASK and stranger.ttl_s == 600.0 and "is not a holder in the policy" in caplog.text
        await reg.stop()
    asyncio.run(run())


def test_the_display_is_kept_only_for_a_holder_allowed_it_and_never_long(tmp_path, caplog):
    async def run():
        reg = registry(tmp_path)
        await reg.start()
        with caplog.at_level("WARNING", logger=pl.logger.name):
            refused = reg.acquire("active_turn", display=True)
        assert refused.display is False and "may not keep the display awake" in caplog.text
        shown = reg.acquire("ghost_hands", "drag the file", display=True)
        assert shown.display and shown.ttl_s == 120.0
        await flush(reg)
        assert set(reg.assertions.held()) == {pl.SYSTEM_ASSERTION, pl.DISPLAY_ASSERTION}
        reg.release(shown)
        await flush(reg)
        assert set(reg.assertions.held()) == {pl.SYSTEM_ASSERTION}
        await reg.stop()
    asyncio.run(run())


def test_switched_off_or_without_a_policy_nothing_is_ever_held(tmp_path):
    async def run():
        for found in (P(enabled=False), None):
            reg = pl.Registry(policy_reader=lambda f=found: f, assertions=pl.Assertions(real=False),
                              read_power=lambda: R(ps.AC), events=Events, ledger=tmp_path / "l.jsonl",
                              states=tmp_path / "states")
            await reg.start()
            async with reg.hold("ghost_hands", display=True):
                await flush(reg)
                assert reg.assertions.held() == {} and not reg.state().system_awake
            assert "switched off" in reg.answer() or "switched off" in reg.state().why
            await reg.stop()
    asyncio.run(run())


def test_a_lease_taken_before_start_is_harmless():
    async def run():
        reg = pl.Registry(policy_reader=P, assertions=pl.Assertions(real=False), read_power=lambda: R(ps.AC),
                          events=Events)
        async with reg.hold("active_turn") as lease:
            assert lease.ended == ""
        assert reg.assertions.asked == []
    asyncio.run(run())


def test_a_lease_taken_after_stop_on_another_loop_is_harmless(tmp_path):
    """The governed loop starts and stops the process's registry on its own
    loop; the next user (an O+V op, on a later loop) took a lease and the
    stopped registry scheduled its reconcile onto the closed loop
    (RuntimeError: Event loop is closed), failing the op."""
    reg = registry(tmp_path)

    async def first():
        await reg.start()
        await reg.stop()

    async def later():
        async with reg.hold("active_turn") as lease:
            assert lease.ended == ""
    asyncio.run(first())
    asyncio.run(later())
    assert reg.assertions.held() == {}


def test_a_loop_that_closed_without_stop_never_receives_work(tmp_path):
    """A session ends (asyncio.run returns, or it crashed) without stop(): the
    registry must not keep its dead loop, its lock or its timer. A lease on
    the next loop is harmless, a reading from macOS's thread is dropped, and
    start() binds afresh on the new loop."""
    reg = registry(tmp_path)

    async def first():
        await reg.start()
    asyncio.run(first())                                   # closed, never stopped
    assert reg.started is False                            # the dead binding is seen, not trusted
    reg._from_thread(reg._reading)                         # macOS's thread after the close: dropped

    async def later():
        async with reg.hold("active_turn") as lease:
            assert lease.ended == ""
        await reg.start()
        assert reg.started and reg._live_loop() is asyncio.get_running_loop()
        await reg.stop()
    asyncio.run(later())
    assert reg.assertions.held() == {}


def test_a_collected_loop_unbinds_the_registry(tmp_path):
    import gc
    reg = registry(tmp_path)
    loop = asyncio.new_event_loop()
    loop.run_until_complete(reg.start())
    loop.close()
    del loop
    gc.collect()
    assert reg._loop_ref is not None and reg._loop_ref() is None
    assert reg._live_loop() is None and reg._loop_ref is None and reg._lock is None


# -- power changes, from macOS's thread ---------------------------------------------------------------------------------

def test_unplugged_with_a_task_running_is_said_once_and_the_task_still_holds(tmp_path):
    async def run():
        said: List[str] = []
        reg = registry(tmp_path, said=said)
        await reg.start()
        events = Events.made[-1]
        assert events.started and events.stop_wait_s == 2.0
        lease = reg.acquire("ghost_hands", "file the report")
        await flush(reg)
        events.push(R(ps.BATTERY, 80))
        await flush(reg)
        assert said == ["On battery now; I'll let the Mac sleep once this finishes."]
        assert reg.state().system_awake and reg.state().reading.source == ps.BATTERY
        events.push(R(ps.AC, 80))
        events.push(R(ps.BATTERY, 79))                           # again, within the cooldown: not said again
        await flush(reg)
        assert len(said) == 1
        reg.release(lease)
        await flush(reg)
        assert not reg.state().system_awake                      # on battery, nothing else holds it
        await reg.stop()
        assert events.stopped
    asyncio.run(run())


def test_unplugged_with_only_the_microphone_listening_is_not_said(tmp_path):
    async def run():
        said: List[str] = []
        reg = registry(tmp_path, said=said)
        await reg.start()
        reg.acquire("voice_listening_ac")
        await flush(reg)
        assert reg.state().system_awake
        Events.made[-1].push(R(ps.BATTERY, 80))
        await flush(reg)
        assert said == [] and not reg.state().system_awake and reg.assertions.held() == {}
        await reg.stop()
    asyncio.run(run())


@pytest.mark.parametrize("change, words", [
    (R(ps.BATTERY, 19), "The battery is at 19%, so I've stopped keeping the Mac awake."),
    (R(ps.BATTERY, 70, low=True), "Low Power Mode is on, so I've stopped keeping the Mac awake."),
    (R(ps.BATTERY, 70, thermal=ps.SERIOUS),
     "The Mac is running hot (thermal state serious), so I've stopped keeping the Mac awake."),
])
def test_a_safety_yield_lets_go_at_once_is_said_and_watchers_see_it(tmp_path, change, words):
    async def run():
        said: List[str] = []
        seen: List[pl.PowerState] = []
        reg = registry(tmp_path, reading=R(ps.BATTERY, 70), said=said)
        await reg.start()
        reg.watch(seen.append)
        reg.acquire("ov_worktree_op")
        await flush(reg)
        assert reg.assertions.held()
        Events.made[-1].push(change)
        await flush(reg)
        assert reg.assertions.held() == {} and said == [words]
        assert seen[-1].yielded and seen[-1].badge().startswith("Battery") and "Yielded" in seen[-1].badge()
        await reg.stop()
    asyncio.run(run())


def test_a_yield_while_nothing_was_held_is_not_said(tmp_path):
    async def run():
        said: List[str] = []
        reg = registry(tmp_path, reading=R(ps.BATTERY, 70), said=said)
        await reg.start()
        Events.made[-1].push(R(ps.BATTERY, 10))
        await flush(reg)
        assert said == [] and reg.state().yielded == "the battery is at 10%"
        await reg.stop()
    asyncio.run(run())


def test_a_registry_whose_events_cannot_start_says_so_and_still_works(tmp_path, caplog):
    class Dead(Events):
        def start(self):
            return False

    async def run():
        reg = registry(tmp_path, events=Dead)
        with caplog.at_level("WARNING", logger=pl.logger.name):
            await reg.start()
        assert "not seen as they happen" in caplog.text
        async with reg.hold("active_turn"):
            assert reg.assertions.held()
        await reg.stop()
    asyncio.run(run())


# -- what is told -----------------------------------------------------------------------------------------------------------

def test_every_change_is_a_private_ledger_line(tmp_path):
    async def run():
        reg = registry(tmp_path, reading=R(ps.BATTERY, 70))
        await reg.start()
        async with reg.hold("active_turn", "a question"):
            await flush(reg)
        await flush(reg)
        await reg.stop()
        return tmp_path / "power" / "ledger.jsonl"
    path = asyncio.run(run())
    lines = [json.loads(line) for line in path.read_text().splitlines()]
    assert [(l["system_awake"], l["cause"].split(" ")[0]) for l in lines] == [
        (False, "start"), (True, "acquired"), (False, "released")]
    assert lines[1]["holders"] == ["a reply is under way (a question)"] and lines[1]["battery_pct"] == 70
    assert stat.S_IMODE(path.stat().st_mode) == 0o600 and stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_the_ledger_keeps_its_newer_half_past_its_bound(tmp_path):
    path = tmp_path / "p" / "ledger.jsonl"
    for i in range(400):
        pl.append_ledger(path, {"i": i, "pad": "x" * 40}, max_bytes=4096)
    kept = [json.loads(line)["i"] for line in path.read_text().splitlines()]
    assert path.stat().st_size <= 4096 + 80 and kept[-1] == 399 and kept == sorted(kept) and kept[0] > 0
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_a_ledger_that_cannot_be_written_is_said_never_raised(tmp_path, caplog):
    blocker = tmp_path / "file"
    blocker.write_text("")
    with caplog.at_level("WARNING", logger=pl.logger.name):
        pl.append_ledger(blocker / "ledger.jsonl", {"i": 1}, max_bytes=4096)
    assert "could not be written" in caplog.text


@pytest.mark.parametrize("reading, lease, badge, answer", [
    (R(ps.AC), "voice_listening_ac", "AC · Awake (the microphone is listening)",
     "Yes, since {t}: the Mac is on mains power, and I'm keeping it from sleeping while idle because the microphone "
     "is listening; the display can still sleep. Closing the lid or choosing Sleep still sleeps it."),
    (R(ps.BATTERY, 64), "voice_listening_ac", "Battery 64% · Sleep allowed",
     "No. The Mac is on battery, battery 64%, and on battery the Mac may sleep when idle; only a task in progress "
     "keeps it awake."),
    (R(ps.BATTERY, 64, low=True), "active_turn", "Battery 64% · Yielded: Low Power Mode is on",
     "No. Low Power Mode is on, so I stopped keeping the Mac awake at {t}."),
    (R(ps.BATTERY, 64), "ghost_hands", "Battery 64% · Awake (a task on the screen is running)",
     "Yes, since {t}: the Mac is on battery, battery 64%, and I'm keeping it from sleeping while idle because a task "
     "on the screen is running; the display can still sleep. Closing the lid or choosing Sleep still sleeps it."),
])
def test_the_badge_and_the_spoken_answer_come_from_the_live_state(tmp_path, reading, lease, badge, answer):
    async def run():
        reg = registry(tmp_path, reading=reading)
        await reg.start()
        reg.acquire(lease)
        await flush(reg)
        state = reg.state()
        stamp = __import__("time").strftime("%H:%M", __import__("time").localtime(state.since_wall))
        assert state.badge() == badge
        assert reg.answer() == answer.format(t=stamp)
        await reg.stop()
    asyncio.run(run())


def test_before_start_the_answer_is_still_true():
    assert pl.Registry(assertions=pl.Assertions(real=False)).answer() == (
        "No. JARVIS's power control has not started, so I'm not keeping the Mac awake.")


def test_a_watcher_gets_the_current_state_at_once_and_a_failing_one_harms_nothing(tmp_path):
    async def run():
        reg = registry(tmp_path)
        await reg.start()
        seen: List[pl.PowerState] = []
        reg.watch(lambda _s: 1 / 0)
        reg.watch(seen.append)
        assert len(seen) == 1 and seen[0].badge() == "AC · Sleep allowed"
        async with reg.hold("active_turn"):
            await flush(reg)
        await flush(reg)
        assert [s.system_awake for s in seen] == [False, True, False]
        await reg.stop()
    asyncio.run(run())


# -- never a subprocess, never a real assertion in a test ---------------------------------------------------------------

def test_no_process_is_started_to_keep_the_mac_awake(tmp_path):
    code = f"""
import asyncio, sys
sys.path.insert(0, {str(ROOT)!r})
started = []
sys.addaudithook(lambda event, args: started.append(event) if event in (
    "subprocess.Popen", "os.posix_spawn", "os.spawn", "os.exec", "os.system", "os.fork") else None)
from backend.core import power_leases as pl, power_source as ps
async def main():
    reg = pl.Registry(assertions=pl.Assertions(real=False), ledger=__import__("pathlib").Path({str(tmp_path / 'l.jsonl')!r}),
                      states=__import__("pathlib").Path({str(tmp_path / 'states')!r}))
    await reg.start()
    async with reg.hold("ghost_hands", display=True):
        await reg.settled()
    await reg.settled()
    await reg.stop()
asyncio.run(main())
print("started:", started)
"""
    out = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-2000:]
    assert "started: []" in out.stdout
    for module in (pl, ps):
        text = Path(module.__file__).read_text()
        assert "caffeinate" not in text.replace("``caffeinate``", "") and "subprocess" not in text


@pytest.mark.parametrize("env, expected", [
    ({"PYTEST_CURRENT_TEST": "t.py::x"}, True), ({"CI": "true"}, True), ({"CI": "1"}, True),
    ({"CI": "false"}, False), ({}, False)])
def test_a_test_run_or_ci_never_makes_a_real_assertion(env, expected):
    assert pl.under_tests(env) is expected
    assert pl.Registry().assertions.real is False                # this run is a test run


def test_a_refused_assertion_is_said_and_retried_at_the_next_change(tmp_path, caplog):
    class Refusing(pl.Assertions):
        def __init__(self):
            super().__init__(real=False)
            self.refuse = True

        def _create(self, kind, details):
            return (None, "IOPMAssertionCreateWithDescription returned 0xe00002c2") if self.refuse else super()._create(kind, details)

    async def run():
        reg = pl.Registry(policy_reader=P, assertions=Refusing(), read_power=lambda: R(ps.AC), events=Events,
                          ledger=tmp_path / "l.jsonl", states=tmp_path / "states")
        await reg.start()
        with caplog.at_level("WARNING", logger=pl.logger.name):
            lease = reg.acquire("active_turn")
            await flush(reg)
        assert "macOS refused" in caplog.text and reg.state().failed.endswith("0xe00002c2")
        reg.assertions.refuse = False
        reg.touch()
        await flush(reg)
        assert reg.assertions.held()                              # it held once macOS allowed it
        reg.release(lease)
        await reg.stop()
    asyncio.run(run())


# -- the native layer, on this Mac ------------------------------------------------------------------------------------------

mac = pytest.mark.skipif(sys.platform != "darwin", reason="macOS only")


@mac
def test_the_power_is_read_natively():
    reading = ps.read_native()
    assert reading.source in (ps.AC, ps.BATTERY, ps.UPS)
    assert reading.thermal in ps.THERMAL_STATES and isinstance(reading.low_power_mode, bool)
    assert reading.battery_pct is None or 0 <= reading.battery_pct <= 100
    assert reading.said()


@mac
def test_the_events_thread_starts_hands_on_the_first_reading_and_stops_cleanly():
    got: List[ps.PowerReading] = []
    events = ps.Events(got.append, stop_wait_s=2.0)
    try:
        assert events.start() is True
        assert any(t.name == "power-source-events" for t in threading.enumerate())
        for _ in range(200):
            if got:
                break
            threading.Event().wait(0.01)
        assert len(got) == 1 and got[0].key() == ps.read_native().key()
        assert events.changed() is None                            # nothing changed: nothing handed on
    finally:
        events.stop()
    assert not any(t.name == "power-source-events" for t in threading.enumerate())


def test_only_a_change_is_handed_on():
    readings = iter([R(ps.AC), R(ps.AC), R(ps.BATTERY, 90), R(ps.BATTERY, 90), R(ps.BATTERY, 89)])
    got: List[ps.PowerReading] = []
    events = ps.Events(got.append, read=lambda: next(readings), stop_wait_s=1.0)
    for _ in range(5):
        events.changed()
    assert [r.key() for r in got] == [R(ps.AC).key(), R(ps.BATTERY, 90).key(), R(ps.BATTERY, 89).key()]


@mac
def test_one_real_assertion_is_made_visible_and_gone():
    """The one test that asks macOS: an idle-sleep assertion held for the
    time it takes to list it, then let go and checked gone."""
    native = pl.Assertions(real=True)
    marker = f"JARVIS: test {os.getpid()}"
    try:
        assert native.apply(pl.SYSTEM_ASSERTION, True, marker) == ""
        listed = subprocess.run(["pmset", "-g", "assertions"], capture_output=True, text=True, timeout=30).stdout
        assert marker in listed and "PreventUserIdleSystemSleep" in listed
    finally:
        assert native.release_all() == ""
    listed = subprocess.run(["pmset", "-g", "assertions"], capture_output=True, text=True, timeout=30).stdout
    assert marker not in listed


def test_a_released_lease_ends_its_stage_cleanly_and_outside_a_turn_nothing_is_traced(tmp_path):
    async def run():
        trace = Trace()
        reg = registry(tmp_path, trace=trace)
        await reg.start()
        async with reg.hold("active_turn", "the weather"):
            pass
        assert trace.finished == [("power_lease.active_turn", None)]
        await reg.stop()
        from backend.core import turn_trace
        real = pl.Registry(policy_reader=P, assertions=pl.Assertions(real=False), read_power=lambda: R(ps.AC),
                           events=Events, ledger=tmp_path / "l.jsonl", trace=turn_trace, states=tmp_path / "states")
        await real.start()
        lease = real.acquire("ghost_hands")
        assert lease.stage is None                                # no turn: no stage
        real.release(lease)
        await real.stop()
    asyncio.run(run())


def test_each_process_keeps_its_state_privately_and_the_answer_counts_the_others(tmp_path):
    async def run():
        kernel = registry(tmp_path, reading=R(ps.BATTERY, 70))
        await kernel.start()
        ov = pl.Registry(policy_reader=P, assertions=pl.Assertions(real=False), read_power=lambda: R(ps.BATTERY, 70),
                         events=Events, ledger=tmp_path / "ov.jsonl", trace=Trace(), role="ov",
                         states=tmp_path / "states")
        await ov.start()
        assert kernel.answer().startswith("No.")
        lease = ov.acquire("ov_worktree_op", "verify #12")
        await flush(ov)
        mine = kernel._own_answer()
        record = json.loads((tmp_path / "states" / "ov.json").read_text())
        assert record["role"] == "ov" and record["pid"] == os.getpid() and record["system_awake"] is True
        assert stat.S_IMODE((tmp_path / "states" / "ov.json").stat().st_mode) == 0o600
        assert stat.S_IMODE((tmp_path / "states").stat().st_mode) == 0o700
        # the same pid is this process: another role's file from a LIVE other process counts
        record["pid"] = os.getppid()
        (tmp_path / "states" / "ov.json").write_text(json.dumps(record))
        assert kernel.answer() == (f"Yes: not for me, but O+V is working on code (verify #12), and that keeps the "
                                   f"Mac from sleeping while idle. For my part: {mine}")
        kernel.acquire("active_turn")
        await flush(kernel)
        assert kernel.answer() == kernel._own_answer() + " O+V is working on code (verify #12) as well."
        record["pid"] = 2 ** 22 + 12345                            # a process that is not there
        (tmp_path / "states" / "ov.json").write_text(json.dumps(record))
        assert kernel.others() == []
        (tmp_path / "states" / "ov.json").write_text("{not json")
        assert kernel.others() == []
        ov.release(lease)
        await ov.stop()
        await kernel.stop()
    asyncio.run(run())


def test_the_same_assertion_asked_again_is_not_asked_of_macos_again():
    native = pl.Assertions(real=False)
    assert native.apply(pl.SYSTEM_ASSERTION, True, "JARVIS: a") == ""
    assert native.apply(pl.SYSTEM_ASSERTION, True, "JARVIS: a") == ""
    assert native.apply(pl.SYSTEM_ASSERTION, False, "") == "" and native.apply(pl.SYSTEM_ASSERTION, False, "") == ""
    assert native.asked == [(pl.SYSTEM_ASSERTION, True, "JARVIS: a"), (pl.SYSTEM_ASSERTION, False, "")]


def test_the_idle_window_on_mains_ends_by_itself(tmp_path):
    async def run():
        reg = registry(tmp_path, found=P(**{"on_ac.max_idle_awake_s": 0.05}), clock=__import__("time").monotonic)
        await reg.start()
        reg.acquire("voice_listening_ac")
        await flush(reg)
        assert reg.state().system_awake
        await asyncio.sleep(0.2)                                 # no reconcile asked for: the timer's own
        await flush(reg)
        assert not reg.state().system_awake and reg.assertions.held() == {}
        await reg.stop()
    asyncio.run(run())


def test_a_state_file_of_this_role_from_another_process_is_not_an_other(tmp_path):
    async def run():
        reg = registry(tmp_path)
        await reg.start()
        (tmp_path / "states").mkdir(exist_ok=True)
        (tmp_path / "states" / "kernel.json").write_text(json.dumps(
            {"role": "kernel", "pid": os.getppid(), "system_awake": True, "holders": ["stale"]}))
        assert reg.others() == []
        await reg.stop()
    asyncio.run(run())


def test_the_badge_on_mains_does_not_show_a_charge():
    state = pl.PowerState(enabled=True, reading=R(ps.AC, 80, charging=True), system_awake=False, display_awake=False,
                          why="", yielded="", holders=(), since_wall=0.0)
    assert state.badge() == "AC · Sleep allowed"


# -- a loop that closed but is still referenced (asyncio.run collects its loop, so these hold one) -------------------

def _closed_but_held(reg):
    loop = asyncio.new_event_loop()
    loop.run_until_complete(reg.start())
    loop.close()
    return loop                                            # kept alive: closed, not collected


def test_a_closed_loop_still_referenced_is_not_trusted(tmp_path):
    reg = registry(tmp_path)
    held = _closed_but_held(reg)
    assert reg._loop_ref() is held, "the loop must still be reachable for this test to mean anything"
    assert reg.started is False and reg._live_loop() is None
    assert reg._loop_ref is None and reg._lock is None


def test_nothing_is_scheduled_onto_a_closed_loop_still_referenced(tmp_path):
    reg = registry(tmp_path)
    held = _closed_but_held(reg)
    reg._soon("late")                                      # must not raise "Event loop is closed"
    assert reg._pending is None and held.is_closed()


def test_starting_again_after_a_dead_loop_stops_its_listener(tmp_path):
    reg = registry(tmp_path)
    held = _closed_but_held(reg)
    old = Events.made[-1]
    assert reg.started is False

    async def later():
        await reg.start()
        await reg.stop()
    asyncio.run(later())
    assert old.stopped, "the dead binding's macOS listener was left running"
    assert held.is_closed()


def test_stop_forgets_the_loop_it_ran_on(tmp_path):
    reg = registry(tmp_path)
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(reg.start())
        loop.run_until_complete(reg.stop())
        assert loop.is_closed() is False
        assert reg._loop_ref is None and reg._lock is None and reg.started is False
    finally:
        loop.close()

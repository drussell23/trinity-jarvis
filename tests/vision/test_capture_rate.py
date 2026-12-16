"""capture_rate: one envelope for every capture stream, the display's refresh as its ceiling, and a
governor that steps down only under sustained motion and strain, with hysteresis, and below the floor
only through the K6-said emergency valve.

Everything runs on a virtual clock (an injected ``clock``) and fake displays, streams and power: no
stream is started and no screen is read.
"""
from __future__ import annotations

import asyncio
import math
import sys
import types
from typing import Any, Dict, List

import pytest

from backend.core import native_display, power_leases
from backend.vision import capture_rate as cr
from backend.vision.realtime import frame_pipeline as fp

RAW: Dict[str, Any] = {
    "active_target_fps": 60, "active_floor_fps": 30, "skip_idle_frames": True, "fallback_refresh_hz": 60,
    "apply_timeout_ms": 500,
    "governor": {"high_motion_fps_threshold": 24, "motion_window_s": 1.0, "downshift_dwell_s": 5.0,
                 "upshift_dwell_s": 10.0, "strained_thermal": "serious", "conditions_max_age_s": 2.0},
    "emergency": {"fps": 15, "thermal": "critical", "memory_pressure_level": 4},
}
def ENV() -> cr.Envelope:
    """The test envelope, parsed when a test asks (a broken parser fails that test, not collection)."""
    return cr.envelope(RAW)


AC = cr.Conditions()
BATTERY = cr.Conditions(on_battery=True)
CRITICAL = cr.Conditions(thermal="critical")


def raw(**changes: Any) -> Dict[str, Any]:
    """RAW with dotted keys replaced (``governor.motion_window_s=...``); a value of ... removes it."""
    out = {k: dict(v) if isinstance(v, dict) else v for k, v in RAW.items()}
    for dotted, value in changes.items():
        *path, key = dotted.split("__")
        node = out
        for step in path:
            node = node[step]
        if value is ...:
            node.pop(key)
        else:
            node[key] = value
    return out


# ------------------------------------------------------------------ the envelope

def test_the_policy_declares_the_envelope_and_no_fixed_rate():
    from backend.core import policy_file
    capture = policy_file.section("vision_loop")["capture"]
    env = cr.envelope()
    assert (env.target_fps, env.floor_fps, env.skip_idle_frames) == (60.0, 30.0, True)
    assert env.high_motion_fps <= env.floor_fps and env.emergency_fps < env.floor_fps
    assert "fps" not in capture and "sck_direct_fps" not in capture


def test_every_part_of_the_envelope_is_read():
    assert ENV() == cr.Envelope(60.0, 30.0, 60.0, True, 500, 24.0, 1.0, 5.0, 10.0, "serious", 2.0, 15.0, "critical", 4)


NUMBERS = ["active_target_fps", "active_floor_fps", "fallback_refresh_hz", "apply_timeout_ms",
           "governor__high_motion_fps_threshold", "governor__motion_window_s", "governor__downshift_dwell_s",
           "governor__upshift_dwell_s", "governor__conditions_max_age_s", "emergency__fps",
           "emergency__memory_pressure_level"]


@pytest.mark.parametrize("key", NUMBERS)
@pytest.mark.parametrize("bad", [..., 0, -1, True, "60", math.inf, math.nan])
def test_a_number_missing_or_not_positive_stops_the_stream_and_is_named(key, bad):
    with pytest.raises(RuntimeError, match=r"envelope\." + key.replace("__", r"\.") + " is not a positive number"):
        cr.envelope(raw(**{key: bad}))


@pytest.mark.parametrize("key", ["governor__strained_thermal", "emergency__thermal"])
@pytest.mark.parametrize("bad", [..., "hot", 3, None])
def test_a_thermal_state_that_macos_does_not_have_is_refused(key, bad):
    with pytest.raises(RuntimeError, match=key.replace("__", r"\.") + " is not one of"):
        cr.envelope(raw(**{key: bad}))


@pytest.mark.parametrize("bad", [..., "yes", 1, None])
def test_skip_idle_frames_must_be_true_or_false(bad):
    with pytest.raises(RuntimeError, match="skip_idle_frames is not true or false"):
        cr.envelope(raw(skip_idle_frames=bad))


@pytest.mark.parametrize("changes,why", [
    ({"active_floor_fps": 61}, "active_floor_fps is above active_target_fps"),
    ({"emergency__fps": 30}, "emergency.fps is not below active_floor_fps"),
    ({"emergency__fps": 31, "governor__high_motion_fps_threshold": 20}, "emergency.fps is not below"),
    ({"governor__high_motion_fps_threshold": 31}, "high_motion_fps_threshold is above active_floor_fps"),
])
def test_rules_between_the_numbers_are_checked(changes, why):
    with pytest.raises(RuntimeError, match=why):
        cr.envelope(raw(**changes))


def test_the_rules_allow_their_edges():
    env = cr.envelope(raw(active_floor_fps=60, governor__high_motion_fps_threshold=60))
    assert env.floor_fps == env.target_fps == env.high_motion_fps == 60.0


def test_two_broken_rules_are_said_together():
    with pytest.raises(RuntimeError, match="above active_target_fps; .*threshold is above"):
        cr.envelope(raw(active_floor_fps=61, governor__high_motion_fps_threshold=62))


def test_an_undeclared_envelope_stops_the_stream(monkeypatch):
    from backend.core import policy_file
    monkeypatch.setattr(policy_file, "section", lambda name: {"capture": {}})
    with pytest.raises(RuntimeError, match="vision_loop.capture.envelope is not declared"):
        cr.envelope()


def test_an_absent_governor_or_emergency_section_is_named():
    with pytest.raises(RuntimeError, match=r"governor\.high_motion_fps_threshold"):
        cr.envelope(raw(governor=...))
    with pytest.raises(RuntimeError, match=r"emergency\.fps"):
        cr.envelope(raw(emergency=...))


# ------------------------------------------------------------------ the ceiling

@pytest.mark.parametrize("hz,ceiling", [(60.0, 60.0), (120.0, 60.0), (144.0, 60.0), (50.0, 50.0), (24.0, 24.0),
                                        (59.94, 59.94), (0.0, 60.0), (None, 60.0), (-60.0, 60.0),
                                        (math.nan, 60.0), (math.inf, 60.0), (True, 60.0), ("120", 60.0)])
def test_the_ceiling_is_the_target_held_to_the_displays_live_refresh(hz, ceiling):
    assert cr.ceiling_fps(ENV(), hz) == ceiling


def test_a_display_that_cannot_say_takes_the_policys_fallback_not_the_target():
    env = cr.envelope(raw(fallback_refresh_hz=48))
    assert cr.ceiling_fps(env, 0.0) == 48.0 and cr.ceiling_fps(env, 120.0) == 60.0
    assert cr.ceiling_fps(env, math.inf) == 48.0 and cr.ceiling_fps(env, math.nan) == 48.0


def test_the_floor_is_never_above_the_ceiling():
    assert cr.floor_fps(ENV(), 60.0) == 30.0 and cr.floor_fps(ENV(), 24.0) == 24.0 and cr.floor_fps(ENV(), 30.0) == 30.0


@pytest.mark.parametrize("fps,asked", [(59.94, 59), (60.0, 60), (30.0, 30), (30 - 1e-12, 30), (0.2, 1), (1.0, 1)])
def test_the_source_is_asked_whole_frames_never_above_the_rate(fps, asked):
    assert cr.asked(fps) == asked


# ------------------------------------------------------------------ conditions

@pytest.mark.parametrize("c,is_strained", [
    (AC, False), (BATTERY, True), (cr.Conditions(low_power=True), True),
    (cr.Conditions(thermal="serious"), True), (CRITICAL, True), (cr.Conditions(thermal="fair"), False),
    (cr.Conditions(thermal="nominal"), False), (cr.Conditions(thermal="unknown"), False),
    (cr.Conditions(memory_level=4), False)])
def test_strain_is_battery_low_power_or_heat_at_the_policys_state(c, is_strained):
    assert cr.strained(ENV(), c) is is_strained


@pytest.mark.parametrize("c,is_emergency", [
    (CRITICAL, True), (cr.Conditions(thermal="serious"), False), (cr.Conditions(memory_level=4), True),
    (cr.Conditions(memory_level=3), False), (cr.Conditions(memory_level=2), False), (AC, False),
    (BATTERY, False), (cr.Conditions(thermal="unknown", memory_level=None), False)])
def test_the_emergency_valve_is_critical_heat_or_memory_at_the_policys_level(c, is_emergency):
    assert cr.emergency(ENV(), c) is is_emergency


@pytest.mark.parametrize("source,battery", [("battery", True), ("ups", True), ("ac", False), ("unknown", False)])
def test_a_power_reading_becomes_conditions(source, battery):
    reading = types.SimpleNamespace(source=source, low_power_mode=None, thermal="fair")
    assert cr.conditions_from(reading, 2) == cr.Conditions(battery, False, "fair", 2)
    lpm = types.SimpleNamespace(source=source, low_power_mode=True, thermal="critical")
    assert cr.conditions_from(lpm, None) == cr.Conditions(battery, True, "critical", None)


def test_conditions_are_read_from_power_source_and_the_memory_observer(monkeypatch):
    from backend.core import power_source
    from backend.vision import stream_supervisor
    monkeypatch.setattr(power_source, "read_native",
                        lambda: types.SimpleNamespace(source="battery", low_power_mode=False, thermal="serious"))
    monkeypatch.setattr(stream_supervisor, "pressure_level", lambda: 2)
    assert cr.read_conditions() == cr.Conditions(True, False, "serious", 2)


# ------------------------------------------------------------------ motion

def test_motion_counts_changed_pictures_over_the_window_only():
    meter = cr.MotionMeter(1.0)
    meter.observe(0.0, 100)                       # the first sighting is the baseline, not motion
    assert meter.rate(0.0) == 0.0 and meter.quiet_at() is None
    for i in range(1, 33):
        meter.observe(i / 32, 100 + i)
    assert meter.rate(1.0) == 32.0
    assert meter.quiet_at() == 1 / 32 + 1.0
    assert meter.rate(1.0 + 1 / 32) == 31.0       # the change at exactly now - window has left it
    assert meter.quiet_at() == 2 / 32 + 1.0
    assert meter.rate(2.5) == 0.0 and meter.quiet_at() is None


def test_a_jump_counts_every_frame_and_a_counter_going_back_counts_nothing():
    meter = cr.MotionMeter(2.0)
    meter.observe(0.0, 10)
    meter.observe(0.5, 16)
    assert meter.rate(0.5) == 3.0
    meter.observe(0.6, 5)                          # a new stream's counter: not motion, baseline kept
    meter.observe(0.7, 16)
    assert meter.rate(0.7) == 3.0
    meter.observe(0.8, 17)
    assert meter.rate(0.8) == 3.5


def test_an_unchanged_counter_leaves_no_mark_to_wake_for():
    meter = cr.MotionMeter(2.0)
    meter.observe(0.0, 10)
    meter.observe(0.5, 16)
    meter.observe(1.0, 16)
    assert meter.rate(2.6) == 0.0 and meter.quiet_at() is None


# ------------------------------------------------------------------ the governor (virtual clock)

def run(gov: cr.CadenceGovernor, start: float, end: float, rate: float, c: cr.Conditions,
        ceiling: float = 60.0, step: float = 0.1) -> List[int]:
    out, t = [], start
    while t <= end + 1e-9:
        out.append(gov.decide(t, rate, c, ceiling).fps)
        t = round(t + step, 6)
    return out


def test_plugged_in_motion_never_leaves_the_target():
    gov = cr.CadenceGovernor(ENV())
    assert set(run(gov, 0, 600, 60.0, AC)) == {60} and gov.mode == cr.TARGET


def test_motion_on_battery_steps_down_after_exactly_the_dwell():
    gov = cr.CadenceGovernor(ENV())
    assert gov.decide(0.0, 60.0, BATTERY, 60.0).fps == 60
    assert gov.due() == 5.0
    assert gov.decide(4.99, 60.0, BATTERY, 60.0).fps == 60
    verdict = gov.decide(5.0, 60.0, BATTERY, 60.0)
    assert (verdict.mode, verdict.fps) == (cr.FLOOR, 30) and "battery" in verdict.why


def test_held_at_the_floor_moving_at_the_floors_rate_it_does_not_swing_back():
    gov = cr.CadenceGovernor(ENV())
    run(gov, 0, 5, 60.0, BATTERY)
    assert set(run(gov, 5.1, 300, 30.0, BATTERY)) == {30}           # 30 changed frames a second still reads as moving


def test_it_steps_up_only_after_the_whole_upshift_dwell_without_strain():
    gov = cr.CadenceGovernor(ENV())
    run(gov, 0, 5, 60.0, BATTERY)
    assert gov.decide(10.0, 30.0, AC, 60.0).fps == 30                # plugged in: the clear dwell starts
    assert gov.due() == 20.0
    assert gov.decide(19.99, 30.0, AC, 60.0).fps == 30
    assert gov.decide(20.0, 30.0, AC, 60.0).fps == 60 and gov.mode == cr.TARGET


def test_strain_returning_inside_the_upshift_dwell_restarts_it():
    gov = cr.CadenceGovernor(ENV())
    run(gov, 0, 5, 60.0, BATTERY)
    gov.decide(10.0, 0.0, BATTERY, 60.0)                             # still: no longer pressing
    gov.decide(15.0, 30.0, BATTERY, 60.0)                            # pressing again
    assert gov.decide(21.0, 0.0, BATTERY, 60.0).fps == 30            # 6 s clear, not 11
    assert gov.decide(31.0, 0.0, BATTERY, 60.0).fps == 60


def test_a_lull_inside_the_downshift_dwell_restarts_it():
    gov = cr.CadenceGovernor(ENV())
    gov.decide(0.0, 60.0, BATTERY, 60.0)
    gov.decide(4.0, 10.0, BATTERY, 60.0)                             # typing-rate: not sustained motion
    assert gov.decide(8.0, 60.0, BATTERY, 60.0).fps == 60
    assert gov.decide(12.99, 60.0, BATTERY, 60.0).fps == 60
    assert gov.decide(13.0, 60.0, BATTERY, 60.0).fps == 30


def test_the_threshold_itself_counts_as_sustained_motion():
    gov = cr.CadenceGovernor(ENV())
    gov.decide(0.0, 24.0, BATTERY, 60.0)
    assert gov.decide(5.0, 24.0, BATTERY, 60.0).fps == 30
    gov2 = cr.CadenceGovernor(ENV())
    gov2.decide(0.0, 23.9, BATTERY, 60.0)
    assert gov2.decide(50.0, 23.9, BATTERY, 60.0).fps == 60


def test_the_emergency_valve_drops_at_once_and_says_why():
    gov = cr.CadenceGovernor(ENV())
    verdict = gov.decide(0.0, 0.0, CRITICAL, 60.0)
    assert (verdict.mode, verdict.fps) == (cr.EMERGENCY, 15) and "critical" in verdict.why and gov.due() is None
    assert gov.decide(0.1, 0.0, cr.Conditions(memory_level=4), 10.0).fps == 10   # never above the display either


def test_leaving_the_emergency_valve_it_steps_to_the_floor_then_up_after_the_dwell():
    gov = cr.CadenceGovernor(ENV())
    gov.decide(0.0, 60.0, CRITICAL, 60.0)
    assert gov.decide(1.0, 60.0, AC, 60.0).fps == 30
    assert gov.decide(10.99, 60.0, AC, 60.0).fps == 30
    assert gov.decide(11.0, 60.0, AC, 60.0).fps == 60


def test_the_emergency_valve_restarts_both_dwells():
    gov = cr.CadenceGovernor(ENV())
    gov.decide(0.0, 0.0, AC, 60.0)                                   # clear since 0
    gov.decide(5.0, 0.0, CRITICAL, 60.0)
    assert gov.decide(6.0, 0.0, AC, 60.0).fps == 30                  # clear since 6, not since 0
    assert gov.decide(15.0, 0.0, AC, 60.0).fps == 30
    assert gov.decide(16.0, 0.0, AC, 60.0).fps == 60
    gov2 = cr.CadenceGovernor(ENV())
    gov2.decide(0.0, 60.0, BATTERY, 60.0)                            # pressing since 0
    gov2.decide(2.0, 60.0, CRITICAL, 60.0)
    gov2.decide(3.0, 0.0, AC, 60.0)
    run(gov2, 13.0, 13.0, 60.0, AC)                                  # back at the target
    gov2.decide(14.0, 60.0, BATTERY, 60.0)
    assert gov2.due() == 19.0


def test_the_rates_follow_the_display():
    gov = cr.CadenceGovernor(ENV())
    assert gov.decide(0.0, 0.0, AC, 50.0).fps == 50
    run(gov, 0, 5, 50.0, BATTERY, ceiling=50.0)
    assert gov.decide(5.1, 50.0, BATTERY, 24.0).fps == 24            # a 24 Hz display: floor held to it


def test_nothing_is_due_when_nothing_is_pending():
    gov = cr.CadenceGovernor(ENV())
    gov.decide(0.0, 0.0, AC, 60.0)
    assert gov.due() is None
    run(gov, 0, 5, 60.0, BATTERY)
    assert gov.due() is None                                          # at the floor, still pressing


def test_the_why_names_each_strain():
    assert cr._strain(cr.Conditions(True, True, "serious")) == "(battery, Low Power Mode, thermal serious)"
    assert cr._strain(cr.Conditions(thermal="fair")) == "(none)"


# ------------------------------------------------------------------ the keeper

class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class Stream:
    def __init__(self, takes: bool = True) -> None:
        self.asked: List[int] = []
        self.takes = takes

    async def apply(self, fps: int) -> bool:
        self.asked.append(fps)
        return self.takes


def keeper(*, hz: float = 60.0, conditions: cr.Conditions = AC, takes: bool = True, env=None):
    clock, stream, notes, reads = Clock(), Stream(takes), [], {"refresh": 0, "conditions": 0}
    state = {"hz": hz, "conditions": conditions}

    async def refresh():
        reads["refresh"] += 1
        return state["hz"]

    async def read_conditions():
        reads["conditions"] += 1
        return state["conditions"]

    k = cr.RateKeeper(env or ENV(), apply=stream.apply, refresh=refresh, conditions=read_conditions, clock=clock,
                      note=lambda exc, site: notes.append((type(exc).__name__, str(exc), site)) or 0.0)
    return k, clock, stream, notes, reads, state


def test_the_first_rate_is_the_displays_ceiling_under_the_conditions_now():
    k, clock, stream, notes, reads, _ = keeper(hz=120.0)
    assert asyncio.run(k.first()) == 60 and k.applied == 60 and k.ceiling == 60.0
    assert reads == {"refresh": 1, "conditions": 1} and stream.asked == [] and notes == []


def test_starting_under_the_emergency_valve_is_said_through_k6():
    k, *_, notes, _r, _s = keeper(conditions=CRITICAL)
    assert asyncio.run(k.first()) == 15
    assert notes and notes[0][0] == "FloorBreach" and notes[0][2] == cr.SITE and k.breaches == 1


def test_a_frame_wakes_the_keeper_only_when_the_rate_would_change_or_the_conditions_are_stale():
    k, clock, *_ = keeper(conditions=BATTERY)
    asyncio.run(k.first())
    clock.now = 1.0
    k.observe(0)
    assert not k._wake.is_set()
    for i in range(1, 61):                    # 60 changed frames a second, on battery
        clock.now = 1.0 + i / 60
        k.observe(i)
    assert k._wake.is_set()                   # the conditions are 2 s old
    k._wake.clear()
    k._conditions_at = clock.now
    clock.now = 6.5
    k.observe(400)
    assert k._wake.is_set() and k.governor.mode == cr.FLOOR


def test_settling_moves_the_stream_in_place_and_counts_it():
    k, clock, stream, notes, reads, state = keeper(conditions=CRITICAL)
    asyncio.run(k.first())
    state["conditions"] = AC
    k.nudge(conditions=AC)
    clock.now = 0.5
    verdict = asyncio.run(k.settle())
    assert (verdict.fps, stream.asked, k.applied, k.changes) == (30, [30], 30, 1)
    clock.now = 10.5
    assert asyncio.run(k.settle()).fps == 60 and stream.asked == [30, 60] and k.changes == 2


def test_a_change_the_source_refuses_is_said_and_the_rate_is_not_assumed():
    k, clock, stream, notes, *_ = keeper(conditions=CRITICAL, takes=False)
    asyncio.run(k.first())
    notes.clear()
    k.nudge(conditions=AC)
    asyncio.run(k.settle())
    assert stream.asked == [30] and k.applied == 15 and k.refused == 1 and k.changes == 0
    assert notes[0][0] == "RateNotApplied" and "30 fps" in notes[0][1]


def test_a_display_change_rereads_the_refresh_once():
    k, clock, stream, notes, reads, state = keeper()
    asyncio.run(k.first())
    state["hz"] = 50.0
    asyncio.run(k.settle())
    assert reads["refresh"] == 1 and stream.asked == []          # not told: not re-read
    k.nudge(display=True)
    assert asyncio.run(k.settle()).fps == 50 and reads["refresh"] == 2 and stream.asked == [50]
    asyncio.run(k.settle())
    assert reads["refresh"] == 2


def test_conditions_are_reread_only_when_stale_and_a_power_event_counts_as_fresh():
    k, clock, stream, notes, reads, state = keeper()
    asyncio.run(k.first())
    clock.now = 1.99
    asyncio.run(k.settle())
    assert reads["conditions"] == 1
    clock.now = 2.0
    asyncio.run(k.settle())
    assert reads["conditions"] == 2
    clock.now = 3.0
    k.nudge(conditions=CRITICAL)
    clock.now = 4.9
    assert asyncio.run(k.settle()).fps == 15 and reads["conditions"] == 2


def test_each_emergency_step_is_said_but_holding_it_is_not_said_again():
    k, clock, stream, notes, *_ = keeper()
    asyncio.run(k.first())
    k.nudge(conditions=CRITICAL)
    asyncio.run(k.settle())
    asyncio.run(k.settle())
    assert [n[0] for n in notes] == ["FloorBreach"] and k.breaches == 1


def test_the_keeper_wakes_itself_when_a_dwell_ends():
    env = cr.envelope(raw(governor__downshift_dwell_s=0.05, governor__upshift_dwell_s=0.05,
                          governor__motion_window_s=0.05))
    k, clock, stream, *_ = keeper(env=env, conditions=BATTERY)

    async def go():
        loop = asyncio.get_running_loop()
        k._clock = loop.time
        await k.first()
        task = asyncio.create_task(k.run())
        seq, end = 0, loop.time() + 0.2
        while loop.time() < end:                                     # 600 changed frames a second, on battery
            seq += 3
            k.observe(seq)
            await asyncio.sleep(0.005)
        await asyncio.sleep(0.4)                                     # still: no frame wakes it any more
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    asyncio.run(go())
    assert stream.asked == [30, 60]                                  # down under motion, back up by its own timer


def test_with_nothing_pending_the_keeper_waits_only_for_a_wake():
    k, *_ = keeper()

    async def go():
        await k.first()
        task = asyncio.create_task(k._wait())
        await asyncio.sleep(0.05)
        waiting = not task.done()
        k.nudge()
        await asyncio.wait_for(task, 1.0)
        return waiting
    assert asyncio.run(go()) is True


def test_the_status_says_the_rate_and_its_history():
    k, *_ = keeper()
    asyncio.run(k.first())
    assert k.status() == {"fps": 60, "mode": cr.TARGET, "ceiling": 60.0, "changes": 0, "refused": 0, "breaches": 0}


def test_the_default_note_is_k6(monkeypatch):
    from backend.core import recurring_failure
    said = []
    monkeypatch.setattr(recurring_failure, "note", lambda exc, site: said.append((exc, site)) or 0.0)
    k = keeper()[0]
    k._note = cr._k6
    k._said(cr.Verdict(cr.EMERGENCY, 15, "x"))
    assert isinstance(said[0][0], cr.FloorBreach) and said[0][1] == cr.SITE


# ------------------------------------------------------------------ the ring under the faster rate

def test_the_ring_health_counts_retries_and_their_worst():
    h = cr.RingHealth()
    for attempts in (1, 3, 2, None, "4"):
        h.read(attempts)
    assert h.status() == {"wakes": 0, "laps": 0, "reads": 5, "retries": 3, "retries_max": 2}


# ------------------------------------------------------------------ the display server

class FakeQuartz(types.ModuleType):
    def __init__(self, *, hz: float = 120.0, mode: bool = True, windows=None, display_err: int = 0) -> None:
        super().__init__("Quartz")
        self.hz, self.mode, self.windows, self.display_err = hz, mode, windows or [], display_err
        self.kCGWindowListOptionIncludingWindow = 8
        self.asked: List[Any] = []

    def CGMainDisplayID(self):
        return 1

    def CGDisplayCopyDisplayMode(self, display):
        self.asked.append(display)
        return object() if self.mode else None

    def CGDisplayModeGetRefreshRate(self, mode):
        return self.hz

    def CGWindowListCopyWindowInfo(self, option, window_id):
        return [w for w in self.windows if w["kCGWindowNumber"] == window_id]

    def CGPointMake(self, x, y):
        return (x, y)

    def CGGetDisplaysWithPoint(self, point, most, ids, count):
        self.asked.append(point)
        return self.display_err, [7], 1


@pytest.mark.parametrize("hz,mode,display,expected,asked", [
    (120.0, True, 0, 120.0, 1), (50.0, True, 3, 50.0, 3), (0.0, True, 2, 0.0, 2), (120.0, False, 2, 0.0, 2),
    (-1.0, True, 2, 0.0, 2)])
def test_the_refresh_is_the_displays_current_mode(monkeypatch, hz, mode, display, expected, asked):
    quartz = FakeQuartz(hz=hz, mode=mode)
    monkeypatch.setitem(sys.modules, "Quartz", quartz)
    assert native_display.refresh_hz(display) == expected and quartz.asked == [asked]


def test_no_display_server_is_no_refresh(monkeypatch):
    monkeypatch.setitem(sys.modules, "Quartz", None)
    assert native_display.refresh_hz(0) == 0.0 and native_display.display_of_window(5) == 0


def test_a_windows_display_is_the_one_under_its_centre(monkeypatch):
    window = {"kCGWindowNumber": 5, "kCGWindowBounds": {"X": 100, "Y": 50, "Width": 200, "Height": 100}}
    quartz = FakeQuartz(windows=[window])
    monkeypatch.setitem(sys.modules, "Quartz", quartz)
    assert native_display.display_of_window(5) == 7 and quartz.asked == [(200.0, 100.0)]
    assert native_display.display_of_window(6) == 0
    monkeypatch.setitem(sys.modules, "Quartz", FakeQuartz(windows=[window], display_err=1))
    assert native_display.display_of_window(5) == 0
    monkeypatch.setitem(sys.modules, "Quartz", FakeQuartz(windows=[{"kCGWindowNumber": 5}]))
    assert native_display.display_of_window(5) == 0


def test_a_window_not_listed_is_an_answer_not_a_failure(monkeypatch, caplog):
    monkeypatch.setitem(sys.modules, "Quartz", FakeQuartz(windows=[{"kCGWindowNumber": 5, "kCGWindowBounds": {}}]))
    with caplog.at_level("DEBUG", logger=native_display.logger.name):
        assert native_display.display_of_window(5) == 0 and native_display.display_of_window(6) == 0
    assert not [r for r in caplog.records if "unavailable" in r.getMessage()]


# ------------------------------------------------------------------ the pipeline's side

def test_a_desktop_event_names_its_window_by_detail_then_by_state():
    ev = lambda detail, wid: types.SimpleNamespace(detail=detail, state=types.SimpleNamespace(window_id=wid))
    assert fp._window_of(ev({"window_id": 9}, 3)) == 9
    assert fp._window_of(ev({}, 3)) == 3
    assert fp._window_of(ev({"window_id": True}, None)) == 0
    assert fp._window_of(types.SimpleNamespace(detail=None, state=None)) == 0


class Registry:
    def __init__(self) -> None:
        self.watchers: List[Any] = []

    def watch(self, cb):
        self.watchers.append(cb)

    def unwatch(self, cb):
        self.watchers.remove(cb)


def test_a_power_change_reaches_the_keeper_with_its_memory_reading_kept(monkeypatch):
    registry = Registry()
    monkeypatch.setattr(power_leases, "get", lambda: registry)
    k, clock, *_ = keeper()
    k.conditions = cr.Conditions(memory_level=2)
    stop = fp._watch_power(k)
    clock.now = 7.0
    registry.watchers[0](types.SimpleNamespace(reading=types.SimpleNamespace(
        source="battery", low_power_mode=True, thermal="serious")))
    assert k.conditions == cr.Conditions(True, True, "serious", 2) and k._conditions_at == 7.0 and k._wake.is_set()
    stop()
    assert registry.watchers == []


def test_no_power_registry_is_no_watch(monkeypatch):
    monkeypatch.setattr(power_leases, "get", lambda: (_ for _ in ()).throw(RuntimeError("none")))
    assert fp._watch_power(object())() is None


def test_the_power_registry_lets_a_watcher_go():
    registry = power_leases.Registry()
    told = []
    registry.watch(told.append)
    registry.unwatch(told.append)
    registry.unwatch(told.append)
    assert registry._watchers == []


class Watch:
    def __init__(self) -> None:
        self.told: List[Any] = []

    def subscribe(self, cb):
        self.told.append(cb)
        return lambda: self.told.remove(cb)


@pytest.mark.parametrize("window_id,kind,about,nudged", [
    (0, "displays_changed", 0, True), (0, "screens_woke", 0, True), (0, "space_changed", 0, True),
    (0, "window_moved", 0, False), (0, "app_activated", 0, False),
    (5, "window_moved", 5, True), (5, "window_changed", 5, True), (5, "window_moved", 6, False),
    (5, "screens_slept", 5, False)])
def test_the_refresh_is_reread_when_the_display_or_this_windows_place_changes(monkeypatch, window_id, kind, about,
                                                                               nudged):
    from backend.core import desktop_watch
    watch = Watch()
    monkeypatch.setattr(desktop_watch, "get_desktop_watch", lambda: watch)
    k, *_ = keeper()
    pipe = fp.FramePipeline(use_sck=False, window_id=window_id)
    stop = pipe._subscribe_displays(k)
    watch.told[0](types.SimpleNamespace(kind=kind, detail={"window_id": about}, state=None))
    assert k._reread_display is nudged and k._wake.is_set() is nudged
    stop()
    assert watch.told == []


def test_the_pipeline_takes_the_envelopes_skip_idle_unless_its_owner_said(monkeypatch):
    monkeypatch.setattr(cr, "read_conditions", cr.Conditions)
    for said, kept in ((None, True), (False, False), (True, True)):
        pipe = fp.FramePipeline(use_sck=False, skip_idle_frames=said)

        async def refresh():
            return 144.0
        pipe._refresh_hz = refresh
        assert asyncio.run(pipe._first_rate()) == 60 and pipe._skip_idle_frames is kept
        assert pipe.rate_keeper.env == cr.envelope()


def test_the_refresh_asked_is_of_the_display_or_the_windows_display(monkeypatch):
    asked = []
    monkeypatch.setattr(native_display, "display_of_window", lambda wid: asked.append(("window", wid)) or 4)
    monkeypatch.setattr(native_display, "refresh_hz", lambda d: asked.append(("display", d)) or 75.0)
    assert asyncio.run(fp.FramePipeline(use_sck=False, window_id=9)._refresh_hz()) == 75.0
    assert asyncio.run(fp.FramePipeline(use_sck=False, display_id=3)._refresh_hz()) == 75.0
    assert asyncio.run(fp.FramePipeline(use_sck=False)._refresh_hz()) == 75.0
    assert asked == [("window", 9), ("display", 4), ("display", 3), ("display", 0)]


def test_the_rate_is_set_on_the_running_native_stream_with_the_policys_timeout():
    pipe = fp.FramePipeline(use_sck=False)
    assert asyncio.run(pipe._set_rate(30)) is False                      # no keeper, no stream
    pipe.rate_keeper = keeper()[0]
    assert asyncio.run(pipe._set_rate(30)) is False                      # no stream
    calls = []
    pipe._native_stream = types.SimpleNamespace(set_frame_rate=lambda fps, ms: calls.append((fps, ms)) or 1)
    assert asyncio.run(pipe._set_rate(30)) is True and calls == [(30, 500)]


def test_a_wake_is_told_counted_and_handed_to_the_keeper(monkeypatch):
    from backend.vision import ring_commits
    woke = []
    monkeypatch.setattr(ring_commits, "woke", woke.append)
    pipe = fp.FramePipeline(use_sck=False)
    reader = types.SimpleNamespace(content_seq=lambda: 42)
    pipe._woke(reader)
    assert woke == [pipe._ring] and pipe.ring_health.wakes == 1
    k, clock, *_ = keeper()
    pipe.rate_keeper = k
    pipe._woke(reader)
    clock.now = 0.5
    pipe._woke(types.SimpleNamespace(content_seq=lambda: 45))
    assert pipe.ring_health.wakes == 3 and k.meter.rate(0.5) == 3.0


def test_while_running_starts_the_keeper_and_one_call_ends_everything(monkeypatch):
    pipe = fp.FramePipeline(use_sck=False)
    ended = []
    monkeypatch.setattr(pipe, "_subscribe_suspensions", lambda liveness: lambda: ended.append("liveness"))
    monkeypatch.setattr(pipe, "_subscribe_displays", lambda k: lambda: ended.append("displays"))
    monkeypatch.setattr(fp, "_watch_power", lambda k: lambda: ended.append("power"))

    async def go():
        end = pipe._while_running(None)
        assert ended == []
        pipe.rate_keeper = keeper()[0]
        end_all = pipe._while_running(None)
        task = [t for t in asyncio.all_tasks() if t.get_name() == "capture-rate-keeper"][0]
        end()
        end_all()
        await asyncio.gather(task, return_exceptions=True)
        return task.cancelled()
    assert asyncio.run(go()) is True
    assert ended == ["liveness", "liveness", "displays", "power"]


def test_a_lapped_read_and_a_retried_copy_are_counted():
    pipe = fp.FramePipeline(use_sck=False)
    pipe._latest_frame = object()  # type: ignore[assignment]  # any frame: not the stream's first
    changes = types.SimpleNamespace(counter=9, lapped=True, changes=())
    reader = types.SimpleNamespace(changes_since=lambda after: changes)
    assert pipe._ring_changed(reader)[0] is True and pipe.ring_health.laps == 1
    changes.lapped = False
    pipe._ring_changed(reader)
    assert pipe.ring_health.laps == 1


def test_a_copy_that_met_the_writer_is_counted_as_retries(monkeypatch):
    pipe = fp.FramePipeline(use_sck=False)
    monkeypatch.setattr(pipe, "_ring_changed", lambda reader: (True, None))
    monkeypatch.setattr(pipe, "_should_process", lambda frame, changes: True)
    import numpy as np
    reader = types.SimpleNamespace(read_latest=lambda rgb: (np.zeros((2, 2, 3), np.uint8), 1), width=2, height=2,
                                   last_info={"attempts": 3})
    pipe._take_frame(reader)
    reader.last_info = {}
    pipe._take_frame(reader)
    assert pipe.ring_health.status() == {"wakes": 0, "laps": 0, "reads": 2, "retries": 2, "retries_max": 2}


def test_the_screencapturekit_direct_path_asks_the_same_envelope_of_its_display(monkeypatch):
    made = []

    class Config:
        def __init__(self, **kwargs):
            made.append(kwargs["target_fps"])

    class Stream:
        def __init__(self, window_id, config):
            pass

        async def start(self):
            return False
    monkeypatch.setitem(sys.modules, "backend.native_extensions.macos_sck_stream",
                        types.SimpleNamespace(AsyncCaptureStream=Stream, StreamingConfig=Config))
    for hz, fps in ((144.0, 60), (50.0, 50), (0.0, 60)):
        pipe = fp.FramePipeline(use_sck=True)

        async def refresh(hz=hz):
            return hz
        pipe._refresh_hz = refresh
        asyncio.run(pipe._sck_stream_loop())
        assert made[-1] == fps

"""The stream supervisor: one owner of a capture stream's phase, restarts and epoch.

Every test runs on a virtual clock: time, waiting and sleeping are injected, so
no test sleeps and every outcome is exact. The stream (its liveness) and its
target (the visibility probe) are fakes.
"""
from __future__ import annotations

import asyncio
import random
from typing import Any, List, Optional

import pytest

from backend.vision import stream_supervisor as ss
from backend.vision.stream_liveness import Verdict
from backend.vision.stream_supervisor import Phase, Seen

BOUNDS = ss.Settings(wait_floor_s=0.5, wait_cap_s=5.0, stall_floor_s=3.0, healthy_reset_s=60.0,
                     max_consecutive_restarts=3, defer_pressure_level=4)
ALIVE = Verdict(True, "active")
WEDGED = Verdict(False, "active", "wedged: no delivery within 1.000s of being asked", recoverable=True)
QUIET = Verdict(False, "active", "quiet for 9.000s (it has needed at most 1.000s)")
STOPPED = Verdict(False, "user_stopped", "the capture was stopped by the user", terminal=True)


class Clock:
    """Virtual time: waits and sleeps move it; nothing real elapses."""

    def __init__(self, wake_on_wait: Optional[int] = None) -> None:
        self.ns, self.slept, self.waits = 0, [], []
        self.event: Optional[asyncio.Event] = None
        self.wake_on_wait = wake_on_wait                       # the stream delivers during this wait (1-based)

    def __call__(self) -> int:
        return self.ns

    def advance(self, seconds: float) -> None:
        self.ns += int(seconds * 1e9)

    async def wait_for(self, awaitable: Any, timeout: float) -> Any:
        self.waits.append(timeout)
        if self.wake_on_wait == len(self.waits):
            self.event.set()
        if self.event.is_set():
            return await awaitable
        awaitable.close()
        self.advance(timeout)
        raise asyncio.TimeoutError

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.advance(seconds)


class Liveness:
    def __init__(self, *verdicts: Verdict, expected: Optional[float] = 1.0) -> None:
        self.verdicts, self.expected, self.checks = list(verdicts), expected, 0

    def expected_gap_s(self) -> Optional[float]:
        return self.expected

    async def check(self) -> Verdict:
        self.checks += 1
        return self.verdicts.pop(0) if len(self.verdicts) > 1 else self.verdicts[0]


class Probe:
    def __init__(self, seen: Seen = Seen(True)) -> None:
        self.seen_as, self.asked = seen, 0

    def seen(self) -> Seen:
        self.asked += 1
        return self.seen_as


class K6:
    def __init__(self, delays: Optional[List[float]] = None) -> None:
        self.noted: List[BaseException] = []
        self.delays = delays or []

    def __call__(self, exc: BaseException, *, site: str) -> float:
        assert site == ss.SITE
        self.noted.append(exc)
        return self.delays.pop(0) if self.delays else 0.0


def made(clock: Clock, probe: Optional[Probe] = None, *, pressure=lambda: 1, k6: Optional[K6] = None,
         bounds: ss.Settings = BOUNDS) -> ss.StreamSupervisor:
    sup = ss.StreamSupervisor(probe or Probe(), bounds=bounds, clock_ns=clock, wait_for=clock.wait_for,
                              sleep=clock.sleep, pressure=pressure, note=k6 or K6(), rng=random.Random(7))
    clock.event = sup.wake
    return sup


# -- policy -----------------------------------------------------------------------------------------

def test_the_bounds_come_from_the_policy_whole_or_not_at_all():
    whole = dict(wait_floor_s=0.5, wait_cap_s=5, stall_floor_s=3, healthy_reset_s=60, max_consecutive_restarts=5,
                 defer_pressure_level=4)
    assert ss.settings(whole) == ss.Settings(0.5, 5.0, 3.0, 60.0, 5, 4)
    for missing in whole:
        with pytest.raises(ValueError, match="sight.liveness"):
            ss.settings({k: v for k, v in whole.items() if k != missing})
    with pytest.raises(ValueError):
        ss.settings({**whole, "wait_floor_s": 6})                 # floor above the cap
    with pytest.raises(ValueError):
        ss.settings({**whole, "max_consecutive_restarts": 0})
    with pytest.raises(ValueError):
        ss.settings({**whole, "stall_floor_s": "soon"})


def test_the_shipped_policy_gives_every_bound():
    found = ss.settings()
    assert found.wait_floor_s <= found.wait_cap_s and found.max_consecutive_restarts >= 1


# -- waiting ----------------------------------------------------------------------------------------

def test_the_wait_is_the_streams_own_rhythm_within_the_policys_floor_and_cap():
    sup = made(Clock())
    assert sup.wait_s(None) == 5.0                               # nothing learned: the cap
    assert sup.wait_s(0.1) == 0.5 and sup.wait_s(2.0) == 2.0 and sup.wait_s(60.0) == 5.0


def test_a_wake_returns_at_once_and_judges_nothing():
    async def go():
        clock = Clock()
        sup, live = made(clock), Liveness(WEDGED)
        sup.wake.set()
        await sup.next_wake(live)
        return clock, live, sup
    clock, live, sup = asyncio.run(go())
    assert live.checks == 0 and clock.ns == 0 and clock.waits == [1.0] and sup.phase is Phase.ACTIVE


def test_a_quiet_wait_asks_the_stream_and_a_live_answer_keeps_waiting_without_a_restart():
    async def go():
        clock, live = Clock(wake_on_wait=3), Liveness(ALIVE)
        sup = made(clock)
        await sup.next_wake(live)
        return clock, live, sup
    clock, live, sup = asyncio.run(go())
    assert live.checks == 2 and clock.waits == [1.0, 1.0, 1.0] and sup.phase is Phase.ACTIVE


def test_a_static_screen_with_live_idle_beats_stays_active():
    clock = Clock()
    sup = made(clock)
    sup._enter(Phase.PAUSED_OFFSCREEN, "covered")
    clock.advance(30)
    sup.delivered()                                              # an idle beat: no content change
    assert sup.phase is Phase.ACTIVE and sup.readable


# -- judging ----------------------------------------------------------------------------------------

def judged(verdict: Verdict, seen: Seen, quiet_s: float = 10.0):
    async def go():
        clock = Clock()
        sup = made(clock, Probe(seen))
        clock.advance(quiet_s)
        try:
            await sup.judge(Liveness(verdict))
        except (ss.StreamStalled, ss.StreamTerminated) as exc:
            return sup, exc
        return sup, None
    return asyncio.run(go())


def test_a_stream_wedged_while_its_target_is_seen_and_quiet_past_the_floor_stalls():
    sup, raised = judged(WEDGED, Seen(True))
    assert isinstance(raised, ss.StreamStalled) and sup.phase is Phase.STALLED_RECOVERING and "wedged" in sup.why


def test_a_stream_whose_target_cannot_be_told_is_judged_by_the_stream_alone():
    sup, raised = judged(WEDGED, Seen(None, why="the window server could not be read"))
    assert isinstance(raised, ss.StreamStalled)


def test_a_wedge_quieter_than_the_floor_waits():
    sup, raised = judged(WEDGED, Seen(True), quiet_s=2.9)
    assert raised is None and sup.phase is Phase.ACTIVE
    sup, raised = judged(WEDGED, Seen(True), quiet_s=3.0)
    assert isinstance(raised, ss.StreamStalled)


def test_quiet_without_evidence_of_a_wedge_is_never_restarted():
    sup, raised = judged(QUIET, Seen(True))
    assert raised is None and sup.phase is Phase.ACTIVE


def test_a_target_not_seen_pauses_and_is_never_restarted():
    sup, raised = judged(WEDGED, Seen(False, why="the window is covered by windows above it"))
    assert raised is None and sup.phase is Phase.PAUSED_OFFSCREEN and "covered" in sup.why and not sup.readable


def test_a_stream_that_delivers_is_active_even_when_its_target_is_covered():
    """A covered window is still captured: not being seen explains silence, never overrules delivery."""
    sup, raised = judged(ALIVE, Seen(False, why="the window is covered by windows above it"))
    assert raised is None and sup.phase is Phase.ACTIVE


def test_an_ended_stream_stays_ended_whatever_arrives_after():
    sup = made(Clock())
    sup._enter(Phase.TERMINATED, "gone")
    sup.delivered()
    assert sup.phase is Phase.TERMINATED and not sup.readable


def test_a_live_answer_brings_a_paused_stream_back():
    async def go():
        sup = made(Clock())
        sup._enter(Phase.PAUSED_OFFSCREEN, "asleep")
        await sup.judge(Liveness(ALIVE))
        return sup
    assert asyncio.run(go()).phase is Phase.ACTIVE


def test_a_target_gone_or_a_stream_stopped_for_good_terminates():
    sup, raised = judged(ALIVE, Seen(False, gone=True, why="the window is not on screen"))
    assert isinstance(raised, ss.StreamTerminated) and sup.phase is Phase.TERMINATED
    sup, raised = judged(STOPPED, Seen(True))
    assert isinstance(raised, ss.StreamTerminated) and "stopped by the user" in str(raised)


# -- readers ----------------------------------------------------------------------------------------

def test_readers_asking_together_share_one_judgement_and_asking_changes_nothing():
    async def go():
        clock = Clock()
        sup, live = made(clock), Liveness(ALIVE)
        sup._enter(Phase.PAUSED_OFFSCREEN, "asleep")
        first, second = sup.request_probe(), sup.request_probe()
        unchanged = (sup.phase, first.done())
        await sup.next_wake(live)
        return first, second, unchanged, live
    first, second, unchanged, live = asyncio.run(go())
    assert first is second and unchanged == (Phase.PAUSED_OFFSCREEN, False)
    assert first.result() is Phase.ACTIVE and live.checks == 1


def test_a_reader_is_answered_when_the_session_ends_before_a_judgement():
    async def go():
        sup = made(Clock())
        asked = None

        async def session() -> None:
            nonlocal asked
            asked = sup.request_probe()
        await sup.supervise(session, lambda: True)
        return asked
    assert asyncio.run(go()).result() is Phase.ACTIVE


def test_an_ended_stream_answers_at_once():
    async def go():
        sup = made(Clock())
        sup._enter(Phase.TERMINATED, "gone")
        return sup.request_probe()
    assert asyncio.run(go()).result() is Phase.TERMINATED


def test_readers_find_a_stream_by_its_ring():
    sup = made(Clock())
    ss.register(b"/r", sup)
    assert ss.of(b"/r") is sup
    ss.unregister(b"/r", made(Clock()))                          # another's unregister leaves it
    assert ss.of(b"/r") is sup
    ss.unregister(b"/r", sup)
    assert ss.of(b"/r") is None


# -- restarts ---------------------------------------------------------------------------------------

def stalls(times: int):
    count = 0

    async def session() -> None:
        nonlocal count
        count += 1
        if count <= times:
            raise ss.StreamStalled("wedged")
    return session, lambda: count


def test_a_stalled_session_is_started_again_paced_by_k6_and_each_start_is_a_new_epoch():
    async def go():
        clock, k6 = Clock(), K6([0.0, 1.0])
        sup = made(clock, k6=k6)
        session, runs = stalls(2)
        await sup.supervise(session, lambda: True)
        return sup, clock, k6, runs()
    sup, clock, k6, runs = asyncio.run(go())
    assert runs == 3 and sup.epoch == 2 and sup.restarts == 2 and len(k6.noted) == 2
    assert clock.slept == [0.0, 1.0]                             # K6's waits; jitter has nothing earlier to spread over


def test_the_restart_wait_is_decorrelated_jitter_between_k6s_wait_and_three_times_the_last(monkeypatch):
    from backend.core import recurring_failure
    monkeypatch.setattr(recurring_failure, "bounds", lambda: recurring_failure.Bounds(1, 300, 900, 300, 3))
    sup = made(Clock(), k6=K6([2.0, 2.0, 2.0, 400.0]))
    first = sup._paced(RuntimeError())
    assert first == 2.0                                          # nothing before: K6's own wait
    second = sup._paced(RuntimeError())
    assert 2.0 <= second <= 6.0
    third = sup._paced(RuntimeError())
    assert 2.0 <= third <= 3 * second
    assert sup._paced(RuntimeError()) <= 400.0                   # never past K6's ceiling (here its floor)


def test_the_ceiling_is_k6s_longest_wait(monkeypatch):
    from backend.core import recurring_failure
    monkeypatch.setattr(recurring_failure, "bounds", lambda: recurring_failure.Bounds(1, 10, 900, 300, 3))
    sup = made(Clock(), k6=K6([8.0, 9.0]))
    sup._last_delay = 100.0
    assert 8.0 <= sup._paced(RuntimeError()) <= 10.0
    monkeypatch.setattr(recurring_failure, "bounds", lambda: None)
    sup._last_delay = 100.0
    assert sup._paced(RuntimeError()) == 9.0                     # no K6 bounds: its wait, no more


def test_too_many_restarts_in_a_row_terminate_and_say_why():
    async def go():
        sup = made(Clock())
        session, runs = stalls(99)
        with pytest.raises(ss.StreamTerminated) as raised:
            await sup.supervise(session, lambda: True)
        return sup, raised.value, runs()
    sup, raised, runs = asyncio.run(go())
    assert runs == 4 and sup.restarts == 3 and sup.phase is Phase.TERMINATED and "3 times" in str(raised)


def test_a_streak_is_forgotten_only_after_healthy_reset_s_of_delivery():
    clock = Clock()
    sup = made(clock)
    sup.restarts, sup._last_delay = 2, 4.0
    clock.advance(59.9)
    sup.delivered()
    assert sup.restarts == 2
    clock.advance(0.1)
    sup.delivered()
    assert sup.restarts == 0 and sup._last_delay == 0.0


def test_a_restart_with_no_reader_left_terminates_at_once():
    async def go():
        clock = Clock()
        sup = made(clock)
        session, runs = stalls(1)
        with pytest.raises(ss.StreamTerminated, match="no reader"):
            await sup.supervise(session, lambda: False)
        return sup, runs(), clock
    sup, runs, clock = asyncio.run(go())
    assert runs == 1 and sup.epoch == 0 and sup.phase is Phase.TERMINATED


def test_a_restart_waits_out_critical_memory_said_through_k6():
    async def go():
        clock, k6 = Clock(), K6([0.0, 0.0, 7.0])
        levels = [4, 4, 2]
        sup = made(clock, pressure=lambda: levels.pop(0), k6=k6)
        session, runs = stalls(1)
        await sup.supervise(session, lambda: True)
        return sup, clock, k6, runs()
    sup, clock, k6, runs = asyncio.run(go())
    deferred = [exc for exc in k6.noted if isinstance(exc, ss.MemoryDeferred)]
    assert runs == 2 and sup.epoch == 1 and len(deferred) == 2 and "level 4" in str(deferred[0])
    assert clock.slept[1:] == [0.5, 7.0]                         # at least the floor; K6's wait when longer


def test_memory_that_cannot_be_read_never_defers_a_restart():
    async def go():
        sup = made(Clock(), pressure=lambda: None)
        session, _ = stalls(1)
        await sup.supervise(session, lambda: True)
        return sup
    assert asyncio.run(go()).epoch == 1


def test_a_reader_leaving_during_a_memory_wait_terminates():
    async def go():
        wanted = [True, False]
        sup = made(Clock(), pressure=lambda: 4)
        session, _ = stalls(1)
        with pytest.raises(ss.StreamTerminated):
            await sup.supervise(session, lambda: wanted.pop(0))
        return sup
    assert asyncio.run(go()).epoch == 0


# -- what can be seen -------------------------------------------------------------------------------

def window(wid: int, x: float, y: float, w: float, h: float, *, alpha: float = 1.0, layer: int = 0) -> dict:
    return {"kCGWindowNumber": wid, "kCGWindowLayer": layer, "kCGWindowAlpha": alpha,
            "kCGWindowBounds": {"X": x, "Y": y, "Width": w, "Height": h}}


def test_a_window_on_screen_and_uncovered_is_seen():
    probe = ss.WindowProbe(7, read=lambda: [window(3, 0, 0, 50, 50), window(7, 0, 0, 200, 100)], exists=lambda _: True)
    assert probe.seen() == Seen(True)


def test_a_window_wholly_covered_by_opaque_windows_above_is_not_seen():
    above = [window(3, 0, 0, 120, 100), window(4, 100, 0, 100, 100)]
    probe = ss.WindowProbe(7, read=lambda: [*above, window(7, 0, 0, 200, 100)], exists=lambda _: True)
    assert probe.seen().visible is False


def test_a_window_partly_covered_or_covered_by_a_translucent_one_is_seen():
    part = ss.WindowProbe(7, read=lambda: [window(3, 0, 0, 199, 100), window(7, 0, 0, 200, 100)], exists=lambda _: True)
    glass = ss.WindowProbe(7, read=lambda: [window(3, 0, 0, 300, 300, alpha=0.5), window(7, 0, 0, 200, 100)],
                           exists=lambda _: True)
    below = ss.WindowProbe(7, read=lambda: [window(7, 0, 0, 200, 100), window(3, 0, 0, 300, 300)], exists=lambda _: True)
    assert part.seen().visible and glass.seen().visible and below.seen().visible


def test_a_window_on_another_space_or_minimized_is_not_seen_but_not_gone():
    probe = ss.WindowProbe(7, read=lambda: [window(3, 0, 0, 10, 10)], exists=lambda wid: wid == 7)
    assert probe.seen() == Seen(False, gone=False, why="the window is not on screen")


def test_a_window_the_server_no_longer_has_is_gone():
    probe = ss.WindowProbe(7, read=lambda: [], exists=lambda _: False)
    assert probe.seen().gone


def test_a_window_server_that_cannot_be_read_tells_nothing():
    assert ss.WindowProbe(7, read=lambda: None, exists=lambda _: False).seen().visible is None


def state(*displays: dict, asleep: bool = False, jarviss: int = 21) -> Any:
    kind = type("State", (), {"is_jarviss": staticmethod(lambda d: (d or {}).get("id") == jarviss)})
    found = kind()
    found.displays, found.screens_asleep = displays, asleep
    return found


def test_a_display_is_seen_paused_while_the_screens_sleep_and_gone_when_unplugged():
    assert ss.DisplayProbe(2, lambda: state({"id": 1}, {"id": 2})).seen() == Seen(True)
    assert ss.DisplayProbe(2, lambda: state({"id": 2}, asleep=True)).seen().visible is False
    assert ss.DisplayProbe(2, lambda: state({"id": 1})).seen().gone
    assert ss.DisplayProbe(0, lambda: state({"id": 1})).seen() == Seen(True)        # the main display, whatever its id
    assert ss.DisplayProbe(2, lambda: None).seen().visible is None


def test_jarviss_display_ignores_sleep_and_spaces_and_ends_only_when_it_is_gone():
    assert ss.VirtualDisplayProbe(21, lambda: state({"id": 21}, asleep=True)).seen() == Seen(True)
    assert ss.VirtualDisplayProbe(21, lambda: state({"id": 1})).seen().gone
    assert ss.VirtualDisplayProbe(21, lambda: state()).seen().visible is None


def test_each_target_gets_the_probe_of_its_kind():
    reader = lambda: state({"id": 1}, {"id": 21})                # noqa: E731
    assert type(ss.probe_for(7, 1, reader)) is ss.WindowProbe
    assert type(ss.probe_for(0, 21, reader)) is ss.VirtualDisplayProbe
    assert type(ss.probe_for(0, 1, reader)) is ss.DisplayProbe
    assert type(ss.probe_for(0, 0, lambda: None)) is ss.DisplayProbe


def test_coverage_is_the_union_of_the_rectangles_above():
    box = (0.0, 0.0, 100.0, 100.0)
    assert ss.covered(box, [(0, 0, 50, 100), (50, 0, 50, 100)])
    assert not ss.covered(box, [(0, 0, 50, 100), (51, 0, 49, 100)])
    assert not ss.covered(box, [])
    assert not ss.covered(None, [(0, 0, 1000, 1000)]) and not ss.covered((0, 0, 0, 10), [(0, 0, 10, 10)])
    assert ss.covered(box, [(-10, -10, 200, 200), None])


# -- the pipeline is its only writer ----------------------------------------------------------------

def test_the_pipeline_never_falls_back_to_another_backend_on_the_supervisors_word(monkeypatch):
    from backend.vision.realtime.frame_pipeline import FramePipeline
    pipeline = FramePipeline(use_sck=False)
    fallback = []

    async def stalls_once() -> None:
        raise ss.StreamStalled("wedged")

    async def coregraphics() -> None:
        fallback.append(True)
    monkeypatch.setattr(pipeline, "_shm_capture_loop", stalls_once)
    monkeypatch.setattr(pipeline, "_coregraphics_capture_loop", coregraphics)
    monkeypatch.setenv("VISION_CAPTURE_BACKEND", "auto")
    with pytest.raises(ss.StreamStalled):
        asyncio.run(pipeline._sck_capture_loop())
    assert not fallback


def test_an_ended_stream_is_the_pipelines_terminal_failure(monkeypatch):
    from backend.vision.realtime.frame_pipeline import FramePipeline
    pipeline = FramePipeline(use_sck=False)

    async def go() -> None:
        pipeline.supervisor = made(Clock())

        async def ends() -> None:
            raise ss.StreamTerminated("the window is gone")
        monkeypatch.setattr(pipeline, "_sck_capture_loop", ends)
        await pipeline._run_capture()
    asyncio.run(go())
    assert pipeline.failure == "the window is gone" and pipeline.failure_terminal
    assert ss.of(pipeline._ring) is None and pipeline.stream_epoch == 0


def test_a_restarted_session_starts_through_the_pipelines_whole_start(monkeypatch):
    """The privacy scope is re-resolved by each session's own start: a restart reruns the whole
    capture loop (its start thread resolves the scope), never a resumed old stream."""
    from backend.vision.realtime.frame_pipeline import FramePipeline
    pipeline = FramePipeline(use_sck=False)
    pipeline._running = True
    runs: List[int] = []

    async def go() -> None:
        pipeline.supervisor = made(Clock())

        async def session() -> None:
            runs.append(pipeline.stream_epoch)
            if len(runs) == 1:
                raise ss.StreamStalled("wedged")
        monkeypatch.setattr(pipeline, "_sck_capture_loop", session)
        await pipeline._run_capture()
    asyncio.run(go())
    assert runs == [0, 1] and pipeline.failure is None


def test_the_capture_loop_waits_through_its_supervisor_never_unbounded():
    import inspect
    from backend.vision.realtime import frame_pipeline as fp
    loop = inspect.getsource(fp.FramePipeline._shm_capture_loop)
    waits = inspect.getsource(fp.FramePipeline._await_wake)
    assert "await woken.wait()" not in loop and "supervisor.delivered()" in loop
    assert "supervisor.next_wake(self.liveness)" in waits


def test_a_new_session_after_a_restart_drops_the_frame_from_before_it():
    from backend.vision.realtime.frame_pipeline import FramePipeline

    async def go():
        pipeline = FramePipeline(use_sck=False)
        pipeline.supervisor = sup = made(Clock())
        pipeline._latest_frame = "from the first session"
        sup.wake.set()
        assert pipeline._new_session() is sup and not sup.wake.is_set()
        kept = pipeline._latest_frame
        sup.epoch = 1
        pipeline._new_session()
        return kept, pipeline._latest_frame
    assert asyncio.run(go()) == ("from the first session", None)

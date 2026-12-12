"""A capture stream's liveness: what it says, what it has needed, and asking it when quiet.

stream_liveness reads a ring (here a scripted reader: no screen, no native
build) and answers alive / terminal / recoverable. These pin:

* the stream's own state settles a verdict first -- stopped by the user, or
  not authorised, is TERMINAL (never started again); an error is
  recoverable; a window stream whose windows all closed is neither;
* the cadence learned is the writer's longest gap between deliveries, only
  over a stretch the stream was active throughout (a suspension's is
  discarded), kept per stream class across runs;
* a stream that sends nothing while unchanged (silent idle) is never judged
  by its heartbeat;
* a quiet stream is ASKED (a probe, one per stream however many callers),
  and is wedged only when nothing comes -- and asking changes nothing.
"""
from __future__ import annotations

import asyncio
import json
from typing import Callable, Optional

import pytest

from backend.core.adaptive_poll import Learned, LearnedStore
from backend.vision import stream_liveness
from backend.vision.stream_liveness import StreamLiveness


class Ring:
    """A ShmFrameReader, scripted: the ring as the writer left it."""

    def __init__(self) -> None:
        self.state = "active"
        self.code = 0
        self.beat = 0
        self.beats = 0
        self.frames = 0
        self.gap_max_s = 0.0
        self.age: Optional[float] = None
        self.can_probe = True
        self.probes = 0
        self.taken = 0
        self.on_probe: Optional[Callable[[], None]] = None      # what the writer does when asked

    def deliver(self, n: int = 1, *, frames: int = 0, gap_s: float = 0.0, at_ns: int = 0) -> None:
        self.beats += n
        self.frames += frames
        self.beat = at_ns or self.beat + 1
        self.gap_max_s = max(self.gap_max_s, gap_s)

    # the reader's surface stream_liveness uses
    def stream_state(self): return self.state
    def last_error_code(self): return self.code
    def heartbeat_ns(self): return self.beat
    def beat_count(self): return self.beats
    def counter(self): return self.frames
    def heartbeat_age_s(self): return self.age

    def take_beat_gap_max_s(self):
        self.taken += 1
        gap, self.gap_max_s = self.gap_max_s, 0.0
        return gap

    def probe(self):
        if not self.can_probe:
            return False
        self.probes += 1
        if self.on_probe is not None:
            asyncio.get_running_loop().call_soon(self.on_probe)
        return True


@pytest.fixture
def store(tmp_path):
    return LearnedStore(tmp_path / "cadence.json")


def learned(ring: Ring, store, *gaps: float, stream_class="display:main", **kw) -> StreamLiveness:
    """A liveness that has seen *gaps* as the longest gap of successive stretches."""
    live = StreamLiveness(ring, stream_class, store=store, **kw)
    ring.deliver(1)
    live.observe()                                   # the first reading: nothing to learn from yet
    for gap in gaps:
        ring.deliver(3, frames=1, gap_s=gap)
        live.observe()
    return live


# -- what the stream says --------------------------------------------------------------------------------

@pytest.mark.parametrize("state", ["user_stopped", "permission_denied"])
def test_a_stop_by_the_user_or_a_refusal_is_terminal_and_never_probed(store, state):
    ring = Ring()
    live = learned(ring, store, 0.03)
    ring.state = state
    verdict = asyncio.run(live.check())
    assert not verdict.alive and verdict.terminal and not verdict.recoverable
    assert ring.probes == 0


def test_a_stop_with_an_error_is_recoverable_and_says_its_code(store):
    ring = Ring()
    live = learned(ring, store, 0.03)
    ring.state, ring.code = "stopped_error", -3821
    verdict = live.assess()
    assert not verdict.alive and verdict.recoverable and not verdict.terminal and "-3821" in verdict.reason


@pytest.mark.parametrize("state", ["inactive", "stopped"])
def test_closed_windows_or_its_own_stop_are_neither_terminal_nor_recoverable(store, state):
    ring = Ring()
    ring.state = state
    verdict = StreamLiveness(ring, "window", store=store).assess()
    assert not verdict.alive and not verdict.terminal and not verdict.recoverable


def test_an_unknown_state_is_not_taken_for_alive(store):
    ring = Ring()
    ring.state = "unknown"
    assert not StreamLiveness(ring, "window", store=store).assess().alive


def test_a_stream_that_has_not_delivered_yet_is_alive_but_says_so(store):
    ring = Ring()
    ring.state = "starting"
    verdict = asyncio.run(StreamLiveness(ring, "display:main", store=store).check())
    assert verdict.alive and "not delivered" in verdict.reason and ring.probes == 0


# -- layer 2: what it has needed -------------------------------------------------------------------------

def test_the_longest_gap_of_each_active_stretch_is_learned(store):
    ring = Ring()
    live = learned(ring, store, 0.030, 0.035, 0.039)
    expected = live.expected_gap_s()
    assert expected is not None and expected >= 0.039          # never below a gap it has needed


def test_nothing_is_learned_before_two_active_readings(store):
    ring = Ring()
    live = StreamLiveness(ring, "display:main", store=store)
    ring.deliver(5, gap_s=9.0)
    live.observe()
    assert live.expected_gap_s() is None and ring.taken == 1   # taken (and dropped) all the same


def test_a_gap_across_a_suspension_is_taken_and_discarded(store):
    ring = Ring()
    live = learned(ring, store, 0.03)
    before = (store.get("display:main").mean, store.get("display:main").count)
    live.suspend()                                             # the screens slept
    ring.deliver(1, gap_s=3600.0)                              # an hour asleep
    live.observe()
    assert (store.get("display:main").mean, store.get("display:main").count) == before
    ring.deliver(3, frames=1, gap_s=0.031)                     # awake again: learning resumes
    live.observe()
    assert store.get("display:main").count == before[1] + 1 and live.expected_gap_s() < 1.0


def test_a_stretch_the_stream_was_not_active_through_is_not_learned(store):
    ring = Ring()
    live = learned(ring, store, 0.03)
    count = store.get("display:main").count
    ring.state = "inactive"
    ring.deliver(1, gap_s=50.0)
    live.observe()
    ring.state = "active"
    ring.deliver(1, gap_s=60.0)
    live.observe()                                             # previous reading was not active
    assert store.get("display:main").count == count


def test_what_is_learned_is_kept_per_stream_class_across_runs(tmp_path):
    path = tmp_path / "cadence.json"
    first = LearnedStore(path)
    ring = Ring()
    learned(ring, first, 0.03, 0.04, stream_class="display:other").save()
    again = LearnedStore(path)
    assert again.get("display:other").count == 2
    assert again.get("display:main").count == 0                # another class learned nothing
    assert oct(path.stat().st_mode & 0o777) == "0o600"


@pytest.mark.parametrize("content", ["not json", json.dumps([1, 2]),
                                     json.dumps({"window": {"mean": -1, "deviation": 0, "count": 3}}),
                                     json.dumps({"window": {"mean": "x"}})])
def test_an_unreadable_store_is_nothing_learned(tmp_path, content):
    path = tmp_path / "cadence.json"
    path.write_text(content)
    assert LearnedStore(path).get("window").count == 0


def test_learned_round_trips_and_rejects_nonsense():
    value = Learned()
    for x in (0.02, 0.03, 0.05):
        value.observe(x)
    again = Learned.from_dict(value.as_dict())
    assert (again.mean, again.deviation, again.count) == (value.mean, value.deviation, value.count)
    assert Learned.from_dict({"mean": 1, "deviation": -1, "count": 1}).count == 0
    assert Learned.from_dict(None).count == 0


# -- silent idle -----------------------------------------------------------------------------------------

def test_a_silent_idle_stream_is_never_judged_by_its_heartbeat(store):
    ring = Ring()
    live = StreamLiveness(ring, "display:other", store=store, is_running=lambda: True)
    ring.deliver(1, frames=1)
    live.observe()
    ring.deliver(1, frames=1, gap_s=0.05)                      # every delivery a frame: no idle beats
    live.observe()
    assert live.silent_idle
    ring.age = 600.0                                           # ten minutes of an unchanged ghost display
    verdict = asyncio.run(live.check())
    assert verdict.alive and ring.probes == 0


def test_a_silent_idle_stream_whose_native_stream_stopped_is_recoverable(store):
    ring = Ring()
    running = [True]
    live = StreamLiveness(ring, "display:other", store=store, is_running=lambda: running[0])
    ring.deliver(1, frames=1)
    live.observe()
    ring.deliver(1, frames=1, gap_s=0.05)
    live.observe()
    running[0] = False
    ring.age = 600.0
    verdict = live.assess()
    assert not verdict.alive and verdict.recoverable and not verdict.terminal


def test_a_stream_with_idle_deliveries_is_not_silent_idle(store):
    ring = Ring()
    assert not learned(ring, store, 0.03).silent_idle


# -- layer 3: asking a quiet stream ----------------------------------------------------------------------

def test_a_stream_within_its_cadence_is_alive_without_asking(store):
    ring = Ring()
    live = learned(ring, store, 0.03, 0.03)
    ring.age = 0.001
    assert asyncio.run(live.check()).alive and ring.probes == 0


def test_a_quiet_stream_that_answers_the_probe_is_alive(store):
    ring = Ring()
    live = learned(ring, store, 0.03, 0.03)
    ring.age = 5.0

    def answer():
        ring.deliver(1)
        live.observe()                                          # the capture loop, woken by the answer
    ring.on_probe = answer
    verdict = asyncio.run(live.check())
    assert verdict.alive and ring.probes == 1


def test_a_quiet_stream_that_answers_nothing_is_wedged_and_recoverable(store):
    ring = Ring()
    live = learned(ring, store, 0.01, 0.01, is_running=lambda: True)
    ring.age = 5.0
    verdict = asyncio.run(live.check())
    assert not verdict.alive and verdict.recoverable and not verdict.terminal and "wedged" in verdict.reason


def test_a_stop_said_while_asking_wins_over_wedged(store):
    ring = Ring()
    live = learned(ring, store, 0.01, 0.01, is_running=lambda: True)
    ring.age = 5.0

    def user_stops():
        ring.state = "user_stopped"
    ring.on_probe = user_stops
    verdict = asyncio.run(live.check())
    assert verdict.terminal and not verdict.recoverable


def test_concurrent_checks_share_one_probe(store):
    ring = Ring()
    live = learned(ring, store, 0.02, 0.02, is_running=lambda: True)
    ring.age = 5.0

    async def many():
        return await asyncio.gather(*(live.check() for _ in range(8)))
    verdicts = asyncio.run(many())
    assert ring.probes == 1 and len({v for v in verdicts}) == 1


def test_a_cancelled_caller_does_not_cancel_the_shared_check(store):
    ring = Ring()
    live = learned(ring, store, 0.02, 0.02, is_running=lambda: True)
    ring.age = 5.0

    async def go():
        first = asyncio.ensure_future(live.check())
        second = asyncio.ensure_future(live.check())
        await asyncio.sleep(0)
        first.cancel()
        return await second
    verdict = asyncio.run(go())
    assert not verdict.alive and verdict.recoverable and ring.probes == 1


def test_a_later_check_asks_again(store):
    ring = Ring()
    live = learned(ring, store, 0.01, 0.01, is_running=lambda: True)
    ring.age = 5.0
    asyncio.run(live.check())
    asyncio.run(live.check())
    assert ring.probes == 2


def test_a_quiet_stream_whose_writer_is_elsewhere_is_not_called_wedged(store):
    ring = Ring()
    live = learned(ring, store, 0.01, 0.01)
    ring.age = 5.0
    ring.can_probe = False
    verdict = asyncio.run(live.check())
    assert verdict.alive and "cannot be asked" in verdict.reason


def test_a_check_changes_nothing(store):
    """Non-destructive: the reader it is given is only read (the scripted
    ring has no way to stop or start anything, and nothing else is passed)."""
    ring = Ring()
    live = learned(ring, store, 0.01, 0.01, is_running=lambda: True)
    ring.age = 5.0
    before = (ring.state, ring.beats, ring.frames)
    asyncio.run(live.check())
    assert (ring.state, ring.beats, ring.frames) == before


def test_live_streams_are_found_by_ring_and_only_their_own_registration_is_removed(store):
    stream_liveness.reset_for_tests()
    a = StreamLiveness(Ring(), "window", store=store)
    b = StreamLiveness(Ring(), "window", store=store)
    stream_liveness.register(b"/r", a)
    stream_liveness.register(b"/r", b)                         # a newer stream of that ring
    stream_liveness.unregister(b"/r", a)                       # the old one leaving
    assert stream_liveness.of(b"/r") is b
    stream_liveness.unregister(b"/r", b)
    assert stream_liveness.of(b"/r") is None


# -- the edges the mutation run found unpinned ------------------------------------------------------------

def test_what_is_learned_is_kept_in_state_dirs_unless_a_path_is_given(monkeypatch, tmp_path):
    from backend.core import state_dirs
    monkeypatch.delenv("JARVIS_STREAM_LIVENESS_STATE_PATH", raising=False)
    monkeypatch.setattr(state_dirs, "get", lambda: type("D", (), {"data_dir": tmp_path / "data"})())
    assert stream_liveness._store_path() == tmp_path / "data" / "vision" / "stream_cadence.json"
    monkeypatch.setenv("JARVIS_STREAM_LIVENESS_STATE_PATH", str(tmp_path / "elsewhere.json"))
    assert stream_liveness._store_path() == tmp_path / "elsewhere.json"


@pytest.mark.parametrize("state, says", [("user_stopped", "stopped by the user"),
                                         ("permission_denied", "Screen Recording"),
                                         ("stopped_error", "stopped with an error"),
                                         ("stopped", "was stopped"), ("inactive", "is closed")])
def test_each_state_says_why_in_words(store, state, says):
    ring = Ring()
    ring.state = state
    verdict = StreamLiveness(ring, "window", store=store).assess()
    assert says in verdict.reason and verdict.state == state


def test_a_wake_that_brings_no_delivery_does_not_answer_the_probe(store):
    ring = Ring()
    live = learned(ring, store, 0.01, 0.01, is_running=lambda: True)
    ring.age = 5.0
    ring.on_probe = live.observe                                 # woken (a state change), nothing delivered
    verdict = asyncio.run(live.check())
    assert not verdict.alive and verdict.recoverable and verdict.state == "active"


def test_one_idle_delivery_is_enough_to_not_be_silent_idle(store):
    ring = Ring()
    live = StreamLiveness(ring, "display:other", store=store)
    ring.deliver(1, frames=1)
    live.observe()
    ring.deliver(2, frames=1, gap_s=0.05)                        # one frame, one idle delivery
    live.observe()
    assert not live.silent_idle


def test_deliveries_without_frames_are_not_silent_idle(store):
    ring = Ring()
    live = StreamLiveness(ring, "display:other", store=store)
    ring.deliver(1)
    live.observe()
    ring.deliver(1, gap_s=0.05)                                  # an idle delivery, no frame
    live.observe()
    assert not live.silent_idle


def test_unanswered_without_a_running_check_is_still_recoverable_not_alive(store):
    ring = Ring()
    live = learned(ring, store, 0.01, 0.01)                      # no is_running given
    ring.age = 5.0
    verdict = asyncio.run(live.check())
    assert not verdict.alive and verdict.recoverable and not verdict.terminal
    assert verdict.state == "active" and "no delivery" in verdict.reason


def test_answered_and_unreachable_verdicts_are_of_an_active_stream(store):
    ring = Ring()
    live = learned(ring, store, 0.03, 0.03)
    ring.age = 5.0

    def answer():
        ring.deliver(1)
        live.observe()
    ring.on_probe = answer
    assert asyncio.run(live.check()).state == "active"
    ring.can_probe = False
    assert asyncio.run(live.check()).state == "active"


def test_a_quiet_silent_idle_stream_says_why_either_way(store):
    ring = Ring()
    running = [True]
    live = StreamLiveness(ring, "display:other", store=store, is_running=lambda: running[0])
    ring.deliver(1, frames=1)
    live.observe()
    ring.deliver(1, frames=1, gap_s=0.05)
    live.observe()
    ring.age = 600.0
    assert "does not deliver while unchanged" in live.assess().reason
    running[0] = False
    assert "not running" in live.assess().reason


def test_silent_idle_is_judged_on_the_deliveries_since_the_last_reading(store):
    """Counted as differences from the reading before (deliveries from
    deliveries, frames from frames), never across the two counters."""
    ring = Ring()
    live = StreamLiveness(ring, "display:other", store=store)
    ring.deliver(3, frames=1)                                    # before: 3 deliveries, 1 frame
    live.observe()
    ring.deliver(1, frames=1, gap_s=0.05)                        # since: one delivery, a frame
    live.observe()
    assert live.silent_idle

"""The cockpit's audio scope state (ui/scope_tracker): four honest states,
no frame unless one is due, and a read-only probe."""
from __future__ import annotations

import pytest

from backend.core.ouroboros.ui import scope_tracker
from backend.core.ouroboros.ui.cockpit_view_model import (
    ACTIVE_VOICE, LISTENING_QUIET, MIC_OFF, STREAM_UNAVAILABLE,
)
from backend.core.ouroboros.ui.scope_gate import parse
from backend.core.ouroboros.ui.scope_tracker import ScopeTracker, probe_line

S = parse({"noise_floor": 0.004, "decay_ms": 400, "heartbeat_ms": 1000, "stale_ms": 3000,
           "scope_max_hz": 20, "history_samples": 8})


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def tracker(clock):
    return ScopeTracker(read=lambda: S, clock=clock)


def level(value, plane="user"):
    return {"type": "rms_level", "level": value, "plane": plane}


def beat(state="capturing"):
    return {"type": "rms_heartbeat", "bridge_state": state}


def state(tracker):
    return tracker.view().state


# -- the four states ----------------------------------------------------------


def test_nothing_armed_and_nothing_heard_is_mic_off(tracker):
    assert state(tracker) == MIC_OFF
    assert tracker.frame_delay() is None, "mic off must cost no frames"


def test_a_level_is_active_voice_in_the_operators_colour(tracker):
    tracker.on_message(level(0.6))
    view = tracker.view()
    assert (view.state, view.plane, view.levels) == (ACTIVE_VOICE, "user", (0.6,))


@pytest.mark.parametrize("plane", ["system", "karen", "tts", "KAREN"])
def test_karen_is_the_system_plane(tracker, plane):
    tracker.on_message(level(0.6, plane))
    assert tracker.view().plane == "system"


def test_an_unknown_plane_is_the_operator(tracker):
    tracker.on_message(level(0.6, "martian"))
    assert tracker.view().plane == "user"


def test_voice_ends_at_decay_with_no_frame(tracker, clock):
    tracker.on_message(beat())
    tracker.on_message(level(0.6))
    clock.t += S.decay_s - 1e-6
    assert state(tracker) == ACTIVE_VOICE
    clock.t += 2e-6
    view = tracker.view()
    assert (view.state, view.levels, view.plane) == (LISTENING_QUIET, (), "")


def test_the_settle_returns_to_the_baseline_at_once(tracker):
    tracker.on_message(beat())
    tracker.on_message(level(0.6))
    tracker.on_message(level(0.0))
    view = tracker.view()
    assert (view.state, view.levels) == (LISTENING_QUIET, ())


def test_a_capturing_heartbeat_is_listening_quiet(tracker):
    tracker.set_connected(True, "/x/audio.sock")
    tracker.on_message(beat("capturing"))
    assert state(tracker) == LISTENING_QUIET


def test_a_stale_stream_turns_amber(tracker, clock):
    tracker.set_connected(True)
    tracker.on_message(beat("capturing"))
    clock.t += S.stale_s - 1e-6
    assert state(tracker) == LISTENING_QUIET
    clock.t += 2e-6
    assert state(tracker) == STREAM_UNAVAILABLE


def test_a_lost_connection_turns_amber_after_stale(tracker, clock):
    tracker.set_connected(True)
    tracker.on_message(beat("capturing"))
    tracker.set_connected(False)
    clock.t += S.stale_s + 0.01
    assert state(tracker) == STREAM_UNAVAILABLE


def test_a_degraded_stream_is_amber_at_once(tracker):
    tracker.set_connected(True)
    tracker.on_message(beat("degraded"))
    assert state(tracker) == STREAM_UNAVAILABLE


def test_an_idle_supervisor_with_nothing_armed_is_mic_off(tracker):
    tracker.set_connected(True)
    tracker.on_message(beat("idle"))
    assert state(tracker) == MIC_OFF


def test_waking_with_no_stream_is_quiet_then_amber(tracker, clock):
    tracker.set_armed(True)
    assert state(tracker) == LISTENING_QUIET
    assert tracker.frame_delay() == pytest.approx(S.stale_s)
    clock.t += S.stale_s
    assert state(tracker) == STREAM_UNAVAILABLE
    assert tracker.frame_delay() is None


def test_waking_while_the_supervisor_says_idle_turns_amber(tracker, clock):
    tracker.set_connected(True)
    tracker.set_armed(True)
    clock.t += S.stale_s / 2
    tracker.on_message(beat("idle"))
    assert state(tracker) == LISTENING_QUIET
    clock.t += S.stale_s / 2
    tracker.on_message(beat("idle"))
    assert state(tracker) == STREAM_UNAVAILABLE


def test_sleep_puts_the_mic_off(tracker):
    tracker.set_armed(True)
    tracker.set_armed(False)
    assert state(tracker) == MIC_OFF


def test_voice_shows_even_with_nothing_armed(tracker):
    """Karen speaks whether or not this cockpit armed a mic."""
    tracker.on_message(level(0.5, "system"))
    assert state(tracker) == ACTIVE_VOICE


# -- frames -------------------------------------------------------------------


def test_while_speaking_the_only_timer_is_the_settle(tracker, clock):
    tracker.on_message(level(0.6))
    clock.t += 0.1
    assert tracker.frame_delay() == pytest.approx(S.decay_s - 0.1)


def test_listening_quiet_wakes_only_to_turn_amber(tracker, clock):
    tracker.set_connected(True)
    tracker.on_message(beat())
    clock.t += 1.0
    assert tracker.frame_delay() == pytest.approx(S.stale_s - 1.0)


def test_amber_costs_no_frames(tracker):
    tracker.set_connected(True)
    tracker.on_message(beat("degraded"))
    assert tracker.frame_delay() is None


# -- frames in ---------------------------------------------------------------


@pytest.mark.parametrize("msg", [None, "rms_level", 3, {}, {"type": "event", "kind": "VAD_ACTIVE"},
                                 {"type": "transcript", "chunk": "hi"}])
def test_other_frames_change_nothing(tracker, msg):
    assert tracker.on_message(msg) is False
    assert tracker.view().rx_count == 0


def test_scope_frames_say_to_repaint(tracker):
    assert tracker.on_message(level(0.3)) is True
    assert tracker.on_message(beat()) is True
    assert tracker.view().rx_count == 2


@pytest.mark.parametrize("bad", [None, "loud", float("nan"), float("inf"), -1])
def test_a_garbage_level_is_the_settle(tracker, bad):
    tracker.on_message(level(0.6))
    tracker.on_message(level(bad))
    assert tracker.view().levels == ()


def test_levels_above_full_scale_are_clamped(tracker):
    tracker.on_message(level(7.0))
    assert tracker.view().levels == (1.0,)


def test_history_is_bounded_by_policy(tracker):
    for i in range(20):
        tracker.on_message(level((i + 1) / 20))
    levels = tracker.view().levels
    assert len(levels) == S.history_samples
    assert levels[-1] == 1.0 and levels[0] == pytest.approx(13 / 20)


def test_without_a_policy_there_is_no_scope(clock):
    t = ScopeTracker(read=lambda: None, clock=clock)
    assert t.on_message(level(0.6)) is False
    assert t.view() is None and t.frame_delay() is None


# -- the probe ------------------------------------------------------------------


def test_the_probe_says_what_this_cockpit_received(tracker, clock):
    tracker.set_connected(True, "/r/.jarvis/audio_state.sock")
    tracker.on_message(beat("capturing"))
    clock.t += 0.12
    line = probe_line(tracker.view())
    assert line == ("audio scope: listening, quiet · received 1 · last 120 ms ago · "
                    "supervisor capturing · /r/.jarvis/audio_state.sock")


def test_the_probe_before_anything_arrived(tracker):
    line = probe_line(tracker.view())
    assert line == "audio scope: mic off · received 0 · nothing received yet · no heartbeat yet · not connected"


def test_the_probe_names_the_speaker_plane(tracker):
    tracker.on_message(level(0.4, "karen"))
    assert probe_line(tracker.view()).startswith("audio scope: voice (system) · received 1")


def test_the_probe_with_no_policy():
    assert probe_line(None) == "audio scope: not shown (audio_scope policy not read)"


def test_one_tracker_per_cockpit():
    scope_tracker.reset_for_tests()
    try:
        assert scope_tracker.cockpit_tracker() is scope_tracker.cockpit_tracker()
    finally:
        scope_tracker.reset_for_tests()


def test_the_operators_voice_keeps_the_stream_fresh(tracker, clock):
    tracker.set_connected(True)
    tracker.on_message(beat("capturing"))
    clock.t += S.stale_s - 0.5
    tracker.on_message(level(0.5))
    clock.t += 1.0
    assert state(tracker) == LISTENING_QUIET, "a live mic read as stale while the operator spoke"


def test_karens_voice_is_no_proof_the_mic_captures(tracker, clock):
    tracker.set_armed(True)
    clock.t += S.stale_s - 0.5
    tracker.on_message(level(0.5, "system"))
    clock.t += 1.0
    assert state(tracker) == STREAM_UNAVAILABLE


def test_a_degraded_report_after_capturing_is_amber_at_once(tracker):
    tracker.set_connected(True)
    tracker.on_message(beat("capturing"))
    tracker.on_message(beat("degraded"))
    assert state(tracker) == STREAM_UNAVAILABLE, "a shedding stream read as listening"


def test_degraded_holds_until_a_heartbeat_says_otherwise(tracker, clock):
    tracker.set_connected(True)
    tracker.on_message(beat("degraded"))
    clock.t += S.stale_s + 1.0
    tracker.set_armed(True)
    assert state(tracker) == STREAM_UNAVAILABLE, "a wake cleared a degraded stream nothing had recovered"
    tracker.on_message(beat("capturing"))
    assert state(tracker) == LISTENING_QUIET, "the recovery heartbeat did not clear it"


def test_voice_shows_over_a_degraded_stream_and_amber_returns_after_it(tracker, clock):
    tracker.set_connected(True)
    tracker.on_message(beat("degraded"))
    tracker.on_message(level(0.5))
    assert state(tracker) == ACTIVE_VOICE
    clock.t += S.decay_s + 1e-6
    assert state(tracker) == STREAM_UNAVAILABLE


def test_a_new_utterance_after_decay_starts_on_a_flat_baseline(tracker, clock):
    tracker.on_message(level(0.6))
    clock.t += S.decay_s + 1e-6
    tracker.on_message(level(0.3))
    assert tracker.view().levels == (0.3,), "the decayed utterance bled into the next"


def test_within_an_utterance_the_trace_keeps_its_samples(tracker, clock):
    tracker.on_message(level(0.6))
    clock.t += S.decay_s / 2
    tracker.on_message(level(0.3))
    assert tracker.view().levels == (0.6, 0.3)


@pytest.mark.parametrize("leave", ["sleep", "lost feed"])
def test_sleep_and_a_lost_feed_end_the_utterance(tracker, leave):
    tracker.set_connected(True)
    tracker.set_armed(True)
    tracker.on_message(level(0.6))
    tracker.set_armed(False) if leave == "sleep" else tracker.set_connected(False)
    tracker.set_armed(True)
    tracker.set_connected(True)
    assert state(tracker) != ACTIVE_VOICE
    tracker.on_message(level(0.3))
    assert tracker.view().levels == (0.3,)


def test_after_a_settle_the_next_voice_starts_a_fresh_trace(tracker):
    tracker.on_message(level(0.6))
    tracker.on_message(level(0.0))
    tracker.on_message(level(0.3))
    assert tracker.view().levels == (0.3,), "the last utterance's samples came back after the settle"


def test_a_lost_feed_does_not_clear_a_degraded_stream(tracker):
    tracker.set_connected(True)
    tracker.set_armed(True)
    tracker.on_message(beat("degraded"))
    tracker.set_connected(False)
    assert state(tracker) == STREAM_UNAVAILABLE, "losing the feed read as recovery"

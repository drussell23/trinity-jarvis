"""A stop is logged as what silenced JARVIS's voice: its own fade, or the soft
pause before it (2026-11-17: the daemon never sent ``stop_fade_ms``, so a stop
over a pause that had already faded Daniel out was logged "was cut")."""
from __future__ import annotations

import pytest

from backend.audio import mac_voice_loop as mvl


@pytest.mark.parametrize("payload,said", [
    ({"silenced_by": "stop_fade", "stop_fade_ms": 15}, "faded out over 15.000 ms"),
    ({"silenced_by": "pause_fade", "stop_fade_ms": 0, "pause_fade_ms": 15},
     "was already silent: the pause had faded it out over 15.000 ms"),
    ({"silenced_by": "pause_fade_then_stop_fade", "stop_fade_ms": 15, "pause_fade_ms": 15},
     "was fading at a pause, and the stop faded it the rest of the way over 15.000 ms"),
    ({"silenced_by": "pause_cut", "stop_fade_ms": 0}, "was already silent: the pause had cut it"),
    ({"silenced_by": "cut", "stop_fade_ms": 0}, "was cut"),
    ({"silenced_by": "nothing_playing", "stop_fade_ms": 0}, "was not playing"),
    ({"stop_fade_ms": 15}, "faded out over 15.000 ms"),                 # an older daemon: its figure alone
    ({}, "was cut"),
])
def test_a_stop_is_said_as_what_silenced_the_voice(payload, said):
    assert mvl._stop_said(payload) == said

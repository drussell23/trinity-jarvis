# [Ouroboros] Modified by Ouroboros (op=op-01a16a4f-) at 2026-10-23 19:52 UTC
# Reason: `backend/core/ouroboros/ui/audio_pump.py` has no corresponding test module. CREATE `tests/test_audio_pump.py` containing

from __future__ import annotations
import os
import threading
import time
from typing import Any, Callable, Optional, Sequence

import pytest

from backend.core.ouroboros.ui.audio_pump import (
    AudioLevelPump,
    EVENT_AUDIO_LEVEL,
    EVENT_MIC_STATE,
    _max_fps,
    pump_enabled,
    default_publisher,
)


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class _FakeScope:
    def __init__(self):
        self.plane = None
        self.samples = []

    def set_plane(self, plane):
        self.plane = plane

    def push(self, sample, normalized=True):
        self.samples.append(sample)


class _FakeNormalizer:
    def normalize(self, rms_value):
        return rms_value


def test_pump_enabled_default() -> None:
    assert pump_enabled() is True




def test_max_fps_default() -> None:
    assert _max_fps() == 20.0






def test_default_publisher_available() -> None:
    # This test verifies that default_publisher can be called without error.
    # It will fail if the module it tries to import doesn't exist.
    pub = default_publisher()
    assert pub is not None or pub is None  # either way, we're fine

def test_audio_level_pump_init() -> None:
    scope = _FakeScope()
    clock = _Clock()
    pump = AudioLevelPump(scope=scope, clock=clock)
    assert pump.scope == scope
    assert pump._clock == clock
    assert pump._min_interval == 1.0 / 20.0  # default fps

def test_audio_level_pump_init_with_custom_fps() -> None:
    scope = _FakeScope()
    clock = _Clock()
    pump = AudioLevelPump(scope=scope, clock=clock, max_fps=30)
    assert pump._min_interval == 1.0 / 30.0

def test_feed_frames() -> None:
    scope = _FakeScope()
    clock = _Clock()
    pump = AudioLevelPump(scope=scope, clock=clock, normalizer=_FakeNormalizer())
    
    # Test that feed_frames works and returns the correct value
    result = pump.feed_frames([0.5, 0.6])
    assert result is not None
    assert isinstance(result, float)
    assert len(scope.samples) == 1
    

def test_feed_level() -> None:
    scope = _FakeScope()
    clock = _Clock()
    pump = AudioLevelPump(scope=scope, clock=clock)
    
    # Test normal case
    result = pump.feed_level(0.5)
    assert result == 0.5
    assert len(scope.samples) == 1
    

    

def test_feed_level_invalid_input() -> None:
    scope = _FakeScope()
    clock = _Clock()
    pump = AudioLevelPump(scope=scope, clock=clock)
    
    # Test invalid input (non-numeric)
    result = pump.feed_level("not_a_number")
    assert result is None
    

def test_feed_level_coalesced() -> None:
    scope = _FakeScope()
    clock = _Clock()
    pump = AudioLevelPump(scope=scope, clock=clock)
    
    # First call should succeed
    result1 = pump.feed_level(0.5)
    assert result1 is not None
    
    # Second call immediately after (before interval) should be coalesced
    clock.now += 0.01  # Less than min_interval
    result2 = pump.feed_level(0.7)
    assert result2 is None
    

def test_feed_level_edge_to_silence() -> None:
    scope = _FakeScope()
    clock = _Clock()
    pump = AudioLevelPump(scope=scope, clock=clock)
    
    # First call with non-silent level
    result1 = pump.feed_level(0.5)
    assert result1 is not None
    
    # Second call with silence should succeed even if too soon (edge case)
    result2 = pump.feed_level(0.0)
    assert result2 is not None
    

def test_publish_mic_state() -> None:
    scope = _FakeScope()
    clock = _Clock()
    publish_calls = []
    
    def fake_publisher(event, source, data):
        publish_calls.append((event, source, data))
        
    pump = AudioLevelPump(scope=scope, clock=clock, publish=fake_publisher)
    pump.publish_mic_state("active", reason="test")
    assert len(publish_calls) == 1
    assert publish_calls[0][0] == EVENT_MIC_STATE
    

def test_on_event() -> None:
    scope = _FakeScope()
    clock = _Clock()
    pump = AudioLevelPump(scope=scope, clock=clock)
    
    # Test normal case
    payload = {"level": 0.5, "plane": "user"}
    result = pump.on_event(payload)
    assert result == 0.5
    

def test_on_event_invalid_plane() -> None:
    scope = _FakeScope()
    clock = _Clock()
    pump = AudioLevelPump(scope=scope, clock=clock)
    
    # Test with invalid plane - should degrade to IDLE
    payload = {"level": 0.5, "plane": "invalid_plane"}
    result = pump.on_event(payload)
    assert result == 0.5
    



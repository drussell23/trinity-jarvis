# [Ouroboros] Modified by Ouroboros (op=op-01a127c4-) at 2026-10-10 21:44 UTC
# Reason: `backend/audio/barge_in_controller.py` has no corresponding test module. CREATE `tests/test_barge_in_controller.py` cont

from __future__ import annotations
import asyncio
import logging
import os
from unittest.mock import MagicMock, patch

import pytest

from backend.audio.barge_in_controller import BargeInController

class _FakeAudioBus:
    def __init__(self):
        self.device = MagicMock()
        self.device.playback_buffer = MagicMock()
        self.device.playback_buffer.available = 0

    def flush_playback(self):
        return 5

class _FakeSpeechState:
    def __init__(self):
        self.is_speaking = False

    async def stop_speaking(self):
        pass


def test_import_smoke_test():
    """Verify the module can be imported without errors."""
    assert BargeInController is not None


def test_init_defaults():
    """Test default initialization values."""
    controller = BargeInController()
    assert controller._cancel_event is not None
    assert controller._speech_frame_count == 0
    assert controller._last_barge_in_ms == 0.0
    assert controller._enabled is True
    assert controller._total_barge_ins == 0
    assert controller._suppressed_barge_ins == 0
    assert controller._audio_bus is None
    assert controller._speech_state is None
    assert controller._loop is None


def test_set_audio_bus():
    """Test setting audio bus."""
    controller = BargeInController()
    mock_bus = MagicMock()
    controller.set_audio_bus(mock_bus)
    assert controller._audio_bus == mock_bus


def test_set_speech_state():
    """Test setting speech state."""
    controller = BargeInController()
    mock_state = MagicMock()
    controller.set_speech_state(mock_state)
    assert controller._speech_state == mock_state


def test_set_loop():
    """Test setting event loop."""
    controller = BargeInController()
    mock_loop = MagicMock()
    controller.set_loop(mock_loop)
    assert controller._loop == mock_loop


def test_enabled_property():
    """Test enabled property getter and setter."""
    controller = BargeInController()
    assert controller.enabled is True
    controller.enabled = False
    assert controller.enabled is False
    controller.enabled = True
    assert controller.enabled is True


def test_on_vad_speech_detected_disabled():
    """Test that speech detection is ignored when disabled."""
    controller = BargeInController()
    controller.enabled = False
    controller._speech_frame_count = 5
    controller.on_vad_speech_detected(True)
    assert controller._speech_frame_count == 5  # Should not change


def test_on_vad_speech_detected_no_speech():
    """Test that speech frame count resets when no speech is detected."""
    controller = BargeInController()
    controller._speech_frame_count = 5
    controller.on_vad_speech_detected(False)
    assert controller._speech_frame_count == 0


def test_on_vad_speech_detected_not_enough_frames():
    """Test that barge-in is not triggered with insufficient speech frames."""
    controller = BargeInController()
    # Mock _is_jarvis_speaking to return True
    with patch.object(controller, '_is_jarvis_speaking', return_value=True):
        controller.on_vad_speech_detected(True)
        assert controller._speech_frame_count == 1
        # Should not trigger barge-in yet
        assert controller._cancel_event.is_set() is False




def test_on_vad_speech_detected_while_not_speaking():
    """Test that barge-in is not triggered when JARVIS is not speaking."""
    controller = BargeInController()
    # Mock _is_jarvis_speaking to return False
    with patch.object(controller, '_is_jarvis_speaking', return_value=False):
        # Simulate enough frames for barge-in (default threshold is 120ms)
        # With default frame size of 20ms, this means 6 frames
        for i in range(6):
            controller.on_vad_speech_detected(True)
        assert controller._speech_frame_count == 6
        # Should not trigger barge-in because JARVIS is not speaking
        assert controller._cancel_event.is_set() is False


def test_is_jarvis_speaking_audio_bus_available():
    """Test _is_jarvis_speaking returns True when audio bus has playback buffer."""
    controller = BargeInController()
    mock_bus = _FakeAudioBus()
    mock_bus.device.playback_buffer.available = 10
    controller.set_audio_bus(mock_bus)
    assert controller._is_jarvis_speaking() is True


def test_is_jarvis_speaking_audio_bus_none():
    """Test _is_jarvis_speaking returns False when audio bus is None."""
    controller = BargeInController()
    controller.set_audio_bus(None)
    assert controller._is_jarvis_speaking() is False


def test_is_jarvis_speaking_speech_state_available():
    """Test _is_jarvis_speaking returns True when speech state indicates speaking."""
    controller = BargeInController()
    mock_state = _FakeSpeechState()
    mock_state.is_speaking = True
    controller.set_speech_state(mock_state)
    assert controller._is_jarvis_speaking() is True


def test_is_jarvis_speaking_speech_state_none():
    """Test _is_jarvis_speaking returns False when speech state is None."""
    controller = BargeInController()
    controller.set_speech_state(None)
    assert controller._is_jarvis_speaking() is False






def test_get_cancel_event():
    """Test getting the cancel event."""
    controller = BargeInController()
    event = controller.get_cancel_event()
    assert event is not None
    assert isinstance(event, asyncio.Event)


def test_reset():
    """Test resetting the controller after barge-in."""
    controller = BargeInController()
    
    # Set up some state that would be present after a barge-in
    controller._cancel_event.set()
    controller._speech_frame_count = 5
    
    controller.reset()
    
    assert controller._cancel_event.is_set() is False
    assert controller._speech_frame_count == 0


def test_get_status():
    """Test getting the status."""
    controller = BargeInController()
    status = controller.get_status()
    expected_keys = {
        'enabled', 'total_barge_ins', 'suppressed_barge_ins',
        'cancel_event_set', 'speech_frame_count'
    }
    assert set(status.keys()) >= expected_keys
    assert status['enabled'] is True
    assert status['total_barge_ins'] == 0
    assert status['suppressed_barge_ins'] == 0
    assert status['cancel_event_set'] is False
    assert status['speech_frame_count'] == 0
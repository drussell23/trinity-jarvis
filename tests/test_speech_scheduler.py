# [Ouroboros] Modified by Ouroboros (op=op-01a127cf-) at 2026-10-10 21:56 UTC
# Reason: `backend/audio/speech_scheduler.py` has no corresponding test module. CREATE `tests/test_speech_scheduler.py` containing

"""Tests for backend/audio/speech_scheduler.py

This mirrors the structure of tests/governance/test_op_park_store.py but is tailored
for the speech scheduler's specific functionality.
"""
from __future__ import annotations
import asyncio
import os
import threading
import time
from unittest.mock import AsyncMock, patch

import pytest

from backend.audio.speech_scheduler import (
    SpeechRole,
    SpeechScheduler,
    get_scheduler,
    reset_scheduler,
    scheduler_enabled,
    acoustic_tail_s,
    hardware_idle_timeout_s,
    ticket_timeout_s,
    queue_maxsize,
    mark_hardware_busy,
    mark_hardware_idle,
    hardware_busy,
    reset_hardware_state,
)


def test_scheduler_enabled_env_var_parsing():
    """Test that scheduler_enabled() correctly parses environment variables."""
    # Test truthy values
    for val in ("true", "1", "yes", "on"):
        with patch.dict(os.environ, {"JARVIS_TTS_SCHEDULER_ENABLED": val}):
            assert scheduler_enabled() is True

    # Test falsy values
    for val in ("false", "0", "no", "", "garbage"):
        with patch.dict(os.environ, {"JARVIS_TTS_SCHEDULER_ENABLED": val}):
            assert scheduler_enabled() is False


def test_scheduler_env_vars_default_values():
    """Test that environment variable defaults are correct."""
    # Test default acoustic_tail_s
    with patch.dict(os.environ, {}, clear=True):  # Clear all env vars
        assert acoustic_tail_s() == 0.300

    # Test default hardware_idle_timeout_s
    with patch.dict(os.environ, {}, clear=True):
        assert hardware_idle_timeout_s() == 30.0

    # Test default ticket_timeout_s
    with patch.dict(os.environ, {}, clear=True):
        assert ticket_timeout_s() == 60.0

    # Test default queue_maxsize
    with patch.dict(os.environ, {}, clear=True):
        assert queue_maxsize() == 16

def test_hardware_state_functions():
    """Test hardware state management functions."""
    reset_hardware_state()
    assert hardware_busy() is False

    mark_hardware_busy()
    assert hardware_busy() is True

    mark_hardware_idle()
    assert hardware_busy() is False

    # Test that multiple busy marks work correctly
    mark_hardware_busy()
    mark_hardware_busy()
    assert hardware_busy() is True

    mark_hardware_idle()
    assert hardware_busy() is True  # Still busy because one more to go

    mark_hardware_idle()
    assert hardware_busy() is False

def test_get_scheduler_singleton():
    """Test that get_scheduler returns the same instance on multiple calls."""
    sched1 = get_scheduler()
    sched2 = get_scheduler()
    assert sched1 is sched2


def test_reset_scheduler_resets_global_instance():
    """Test reset_scheduler properly resets the global scheduler instance."""
    original_sched = get_scheduler()
    reset_scheduler()
    new_sched = get_scheduler()
    # Should be a different object now
    assert original_sched is not new_sched


class _FakeSpeechTicket:
    """Minimal mock for SpeechTicket to avoid dependency on full implementation."""
    def __init__(self, role: int, seq: int):
        self.role = role
        self.seq = seq
        self.granted = asyncio.Event()
        self.done = asyncio.Event()
        self.cancelled = False

class _FakeSpeechScheduler:
    """Minimal mock for SpeechScheduler to avoid dependency on full implementation."""
    def __init__(self):
        self._queue = None  # Avoid queue instantiation in tests
        self.granted_order = []

    async def speak(self, play, *, agent="", role=SpeechRole.PRIMARY, text=""):
        return True


def test_speech_scheduler_instantiation():
    """Test SpeechScheduler can be instantiated."""
    sched = SpeechScheduler()
    assert isinstance(sched, SpeechScheduler)


async def _fake_playback():
    await asyncio.sleep(0.01)  # Minimal async operation


def test_speech_scheduler_disabled_behavior():
    """Test that speech scheduler bypasses when disabled."""
    with patch.dict(os.environ, {"JARVIS_TTS_SCHEDULER_ENABLED": "false"}):
        sched = SpeechScheduler()
        result = asyncio.run(sched.speak(_fake_playback))
        assert result is True



def test_cancel_pending_with_no_queue():
    """Test that cancel_pending returns zero when there's no queue."""
    sched = SpeechScheduler()
    result = sched.cancel_pending()
    assert result == 0


def test_pending_returns_zero_when_no_queue():
    """Test that pending() returns zero when there is no queue."""
    sched = SpeechScheduler()
    result = sched.pending()
    assert result == 0

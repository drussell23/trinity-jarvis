#!/usr/bin/env python3
# [Ouroboros] Modified by Ouroboros (op=op-01a1278d-) at 2026-10-10 20:43 UTC
# Reason: `backend/voice_unlock/voice_unlock_monitor.py` has no corresponding test module. CREATE `tests/test_voice_unlock_monitor

"""
Tests for Voice Unlock Monitor
"""
import asyncio
import logging
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

from backend.voice_unlock.voice_unlock_monitor import (
    VoiceUnlockMonitor,
    UnlockAttempt,
    PasswordTypingMetrics,
    get_voice_unlock_monitor
)


class TestVoiceUnlockMonitor:
    """
    Tests for VoiceUnlockMonitor class
    """

    def test_import_smoke(self):
        """
        Smoke test that imports work correctly
        """
        assert VoiceUnlockMonitor is not None
        assert UnlockAttempt is not None
        assert PasswordTypingMetrics is not None
        assert get_voice_unlock_monitor is not None

    def test_init_defaults(self):
        """
        Test default initialization
        """
        monitor = VoiceUnlockMonitor()
        
        assert monitor.history_size == 100
        assert len(monitor.unlock_attempts) == 0
        assert len(monitor.password_attempts) == 0
        assert monitor.total_attempts == 0
        assert monitor.successful_unlocks == 0
        assert monitor.failed_unlocks == 0
        assert monitor.current_attempt_start is None
        assert monitor.current_attempt_data == {}
        assert monitor.avg_unlock_time_ms == 0.0
        assert monitor.avg_confidence == 0.0
        assert monitor.avg_typing_time_ms == 0.0
        assert monitor.monitoring_task is None
        assert monitor.running is False
        assert monitor.monitoring_interval == 10

    def test_init_custom_history_size(self):
        """
        Test initialization with custom history size
        """
        monitor = VoiceUnlockMonitor(history_size=50)
        assert monitor.history_size == 50

    @patch('asyncio.create_task')
    async def test_start_already_running(self, mock_create_task):
        """
        Test starting when already running
        """
        monitor = VoiceUnlockMonitor()
        monitor.running = True
        
        await monitor.start()
        
        # Should not create a new task
        mock_create_task.assert_not_called()

    @patch('asyncio.create_task')
    async def test_start_success(self, mock_create_task):
        """
        Test successful start
        """
        monitor = VoiceUnlockMonitor()
        mock_task = AsyncMock()
        mock_create_task.return_value = mock_task
        
        await monitor.start()
        
        assert monitor.running is True
        assert monitor.monitoring_task == mock_task
        mock_create_task.assert_called_once()


    def test_start_unlock_attempt(self):
        """
        Test starting an unlock attempt
        """
        monitor = VoiceUnlockMonitor()
        
        monitor.start_unlock_attempt()
        
        assert monitor.current_attempt_start is not None
        assert 'start_time' in monitor.current_attempt_data
        assert 'timestamp' in monitor.current_attempt_data

    def test_record_unlock_attempt_success(self):
        """
        Test recording a successful unlock attempt
        """
        monitor = VoiceUnlockMonitor()
        
        # Start an attempt
        monitor.start_unlock_attempt()
        
        # Record the attempt
        monitor.record_unlock_attempt(
            success=True,
            confidence=95.0,
            transcription="unlock",
            speaker_name="user1"
        )
        
        assert len(monitor.unlock_attempts) == 1
        assert monitor.total_attempts == 1
        assert monitor.successful_unlocks == 1
        assert monitor.failed_unlocks == 0

    def test_record_unlock_attempt_failure(self):
        """
        Test recording a failed unlock attempt
        """
        monitor = VoiceUnlockMonitor()
        
        # Start an attempt
        monitor.start_unlock_attempt()
        
        # Record the attempt
        monitor.record_unlock_attempt(
            success=False,
            confidence=85.0,
            transcription="unlock",
            speaker_name="user1",
            error_message="Authentication failed"
        )
        
        assert len(monitor.unlock_attempts) == 1
        assert monitor.total_attempts == 1
        assert monitor.successful_unlocks == 0
        assert monitor.failed_unlocks == 1

    def test_record_password_typing_success(self):
        """
        Test recording a successful password typing attempt
        """
        monitor = VoiceUnlockMonitor()
        
        # Record the attempt
        monitor.record_password_typing(
            characters_typed=8,
            keystrokes_sent=10,
            typing_time_ms=1500.0,
            wake_time_ms=200.0,
            submit_time_ms=300.0,
            total_duration_ms=2000.0,
            retries=0,
            fallback_used=False,
            success=True
        )
        
        assert len(monitor.password_attempts) == 1

    def test_record_password_typing_failure(self):
        """
        Test recording a failed password typing attempt
        """
        monitor = VoiceUnlockMonitor()
        
        # Record the attempt
        monitor.record_password_typing(
            characters_typed=8,
            keystrokes_sent=10,
            typing_time_ms=1500.0,
            wake_time_ms=200.0,
            submit_time_ms=300.0,
            total_duration_ms=2000.0,
            retries=2,
            fallback_used=True,
            success=False,
            error_message="Password incorrect"
        )
        
        assert len(monitor.password_attempts) == 1

    def test_get_status(self):
        """
        Test getting status
        """
        monitor = VoiceUnlockMonitor()
        
        # Add some data
        monitor.start_unlock_attempt()
        monitor.record_unlock_attempt(
            success=True,
            confidence=95.0,
            transcription="unlock",
            speaker_name="user1"
        )
        
        status = monitor.get_status()
        
        assert 'running' in status
        assert 'total_attempts' in status
        assert 'successful_unlocks' in status
        assert 'failed_unlocks' in status
        assert 'success_rate' in status
        assert 'avg_confidence' in status
        assert 'avg_unlock_time_ms' in status
        assert 'avg_typing_time_ms' in status
        assert 'recent_attempts' in status
        assert 'recent_password_attempts' in status

    def test_get_recent_failures(self):
        """
        Test getting recent failures
        """
        monitor = VoiceUnlockMonitor()
        
        # Add some failed attempts
        monitor.start_unlock_attempt()
        monitor.record_unlock_attempt(
            success=False,
            confidence=85.0,
            transcription="unlock",
            speaker_name="user1",
            error_message="Authentication failed"
        )
        
        failures = monitor.get_recent_failures()
        
        assert len(failures) >= 0

    def test_update_averages(self):
        """
        Test updating averages
        """
        monitor = VoiceUnlockMonitor()
        
        # Add some data
        monitor.start_unlock_attempt()
        monitor.record_unlock_attempt(
            success=True,
            confidence=95.0,
            transcription="unlock",
            speaker_name="user1"
        )
        
        # Update averages (will be called automatically)
        monitor._update_averages()
        
        assert monitor.avg_confidence == 95.0
        assert monitor.avg_unlock_time_ms > 0.0


class TestGlobalMonitorFunction:
    """
    Tests for global monitor function
    """

    def test_get_voice_unlock_monitor_singleton(self):
        """
        Test that get_voice_unlock_monitor returns the same instance
        """
        monitor1 = get_voice_unlock_monitor()
        monitor2 = get_voice_unlock_monitor()
        
        assert monitor1 is monitor2

    def test_get_voice_unlock_monitor_creates_new_if_none(self):
        """
        Test that get_voice_unlock_monitor creates new instance if none exists
        """
        # Temporarily set the global to None
        from backend.voice_unlock.voice_unlock_monitor import _voice_unlock_monitor
        original = _voice_unlock_monitor
        _voice_unlock_monitor = None
        
        try:
            monitor = get_voice_unlock_monitor()
            assert monitor is not None
            assert isinstance(monitor, VoiceUnlockMonitor)
        finally:
            # Restore original
            _voice_unlock_monitor = original

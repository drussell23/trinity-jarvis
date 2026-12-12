# [Ouroboros] Modified by Ouroboros (op=op-01a16d10-) at 2026-10-24 08:41 UTC
# Reason: `backend/core/supervisor/idle_detector.py` has no corresponding test module. CREATE `tests/test_idle_detector.py` contai

from __future__ import annotations
import asyncio
import logging
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from backend.core.supervisor.idle_detector import (
    ActivityLevel,
    IdleDetector,
    IdleState,
    check_idle,
)
from backend.core.supervisor.supervisor_config import SupervisorConfig, IdleConfig

class MockSupervisorConfig:
    def __init__(self):
        self.idle = MagicMock()
        self.idle.enabled = True
        self.idle.threshold_seconds = 300
        self.idle.min_consecutive_seconds = 60
        self.idle.monitor_keyboard = True
        self.idle.monitor_mouse = True
        self.idle.monitor_audio = False
        self.idle.silent_update_enabled = True
        self.idle.announce_on_resume = True

class MockIdleDetector(IdleDetector):
    """Mock implementation to avoid actual subprocess calls."""
    def __init__(self, config=None):
        super().__init__(config=config)
        # Override the _get_macos_idle_time_subprocess with a mock
        self._get_macos_idle_time_subprocess = AsyncMock(return_value=0.0)


def test_import_smoke_test():
    """Test that the module can be imported and basic classes are accessible."""
    from backend.core.supervisor.idle_detector import (
        ActivityLevel,
        IdleDetector,
        IdleState,
        check_idle,
    )

    # Test that we can create instances of the dataclasses
    idle_state = IdleState(
        level=ActivityLevel.ACTIVE,
        idle_seconds=10.0,
        last_activity=datetime.now(),
        threshold_seconds=300,
        is_idle=False,
        checked_at=datetime.now(),
    )

    # Test that we can instantiate the detector
    config = MockSupervisorConfig()
    detector = IdleDetector(config=config)
    assert detector is not None


@pytest.mark.asyncio
async def test_record_activity():
    """Test record_activity method."""
    config = MockSupervisorConfig()
    detector = IdleDetector(config=config)

    # Record activity
    detector.record_activity()
    
    # Should reset idle tracking
    assert detector._idle_start is None
    assert detector._consecutive_idle_seconds == 0.0








@pytest.mark.asyncio
async def test_is_system_idle_disabled_config():
    """Test is_system_idle when config is disabled."""
    config = MockSupervisorConfig()
    config.idle.enabled = False
    detector = IdleDetector(config=config)
    
    result = await detector.is_system_idle()
    assert result is False


@pytest.mark.asyncio
async def test_is_system_idle_active():
    """Test is_system_idle when system is active."""
    config = MockSupervisorConfig()
    detector = MockIdleDetector(config=config)
    
    # Mock idle time to be less than 60 seconds (active)
    detector._get_macos_idle_time_subprocess = AsyncMock(return_value=30.0)
    
    result = await detector.is_system_idle()
    assert result is False
    assert detector._idle_start is None
    assert detector._consecutive_idle_seconds == 0.0






@pytest.mark.asyncio
async def test_wait_for_idle_timeout():
    """Test wait_for_idle with timeout."""
    config = MockSupervisorConfig()
    detector = MockIdleDetector(config=config)
    
    # Mock to always return False (not idle)
    detector.is_system_idle = AsyncMock(return_value=False)
    
    result = await detector.wait_for_idle(timeout=1.0, check_interval=0.1)
    assert result is False


@pytest.mark.asyncio
async def test_wait_for_idle_success():
    """Test wait_for_idle with success."""
    config = MockSupervisorConfig()
    detector = MockIdleDetector(config=config)
    
    # Mock to return False first, then True
    detector.is_system_idle = AsyncMock(side_effect=[False, True])
    
    result = await detector.wait_for_idle(timeout=5.0, check_interval=0.1)
    assert result is True


@pytest.mark.asyncio
async def test_callbacks():
    """Test callback registration and execution."""
    config = MockSupervisorConfig()
    detector = IdleDetector(config=config)
    
    # Test idle callback
    idle_callback_called = False
    def idle_callback():
        nonlocal idle_callback_called
        idle_callback_called = True
    
    detector.on_idle(idle_callback)
    assert len(detector._on_idle) == 1
    
    # Test active callback
    active_callback_called = False
    def active_callback():
        nonlocal active_callback_called
        active_callback_called = True
    
    detector.on_active(active_callback)
    assert len(detector._on_active) == 1


@pytest.mark.asyncio
async def test_check_idle_utility_function():
    """Test the check_idle utility function."""
    config = MockSupervisorConfig()
    
    # Mock the detector's is_system_idle method
    with patch('backend.core.supervisor.idle_detector.IdleDetector') as mock_detector_class:
        mock_detector = AsyncMock()
        mock_detector.is_system_idle = AsyncMock(return_value=True)
        mock_detector_class.return_value = mock_detector
        
        result = await check_idle(config=config)
        assert result is True
        mock_detector.is_system_idle.assert_awaited_once()

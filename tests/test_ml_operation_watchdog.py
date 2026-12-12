# [Ouroboros] Modified by Ouroboros (op=op-01a16892-) at 2026-10-23 11:45 UTC
# Reason: `backend/core/ml_operation_watchdog.py` has no corresponding test module. CREATE `tests/test_ml_operation_watchdog.py` c

from __future__ import annotations
import asyncio
import os
import socket
import psutil
import logging
from unittest.mock import patch, MagicMock
from dataclasses import dataclass

# Import the module under test
from backend.core.ml_operation_watchdog import (
    WatchdogConfig,
    get_watchdog_config,
    update_watchdog_config,
    MLOperationTimeout,
    MLOperationError,
    OperationStats,
    WatchdogStats,
    get_watchdog_stats,
    reset_watchdog_stats,
    check_port_available,
    find_zombie_processes,
    get_process_state,
    is_process_stuck,
    wait_for_port,
    run_with_timeout,
    with_timeout,
    EventLoopWatchdog,
    get_event_loop_watchdog,
    start_event_loop_watchdog,
    stop_event_loop_watchdog,
    is_event_loop_healthy,
)


def test_watchdog_config_from_environment():
    """Test that WatchdogConfig.from_environment() loads from environment variables."""
    # Test default values
    config = WatchdogConfig.from_environment()
    assert config.enabled is True
    assert config.check_interval == 5.0
    assert config.warning_threshold == 2.0
    assert config.critical_threshold == 10.0
    assert config.default_timeout == 30.0
    assert config.use_multiprocessing is False
    assert config.max_consecutive_failures == 5
    assert config.auto_restart_on_stuck is False

    # Test custom values
    with patch.dict(os.environ, {
        'ML_WATCHDOG_ENABLED': 'false',
        'ML_WATCHDOG_CHECK_INTERVAL': '10.0',
        'ML_WATCHDOG_WARNING_THRESHOLD': '5.0',
        'ML_WATCHDOG_CRITICAL_THRESHOLD': '20.0',
        'ML_WATCHDOG_DEFAULT_TIMEOUT': '60.0',
        'ML_WATCHDOG_USE_MULTIPROCESSING': 'true',
        'ML_WATCHDOG_MAX_FAILURES': '10',
        'ML_WATCHDOG_AUTO_RESTART': 'true',
    }):
        config = WatchdogConfig.from_environment()
        assert config.enabled is False
        assert config.check_interval == 10.0
        assert config.warning_threshold == 5.0
        assert config.critical_threshold == 20.0
        assert config.default_timeout == 60.0
        assert config.use_multiprocessing is True
        assert config.max_consecutive_failures == 10
        assert config.auto_restart_on_stuck is True


def test_get_watchdog_config():
    """Test that get_watchdog_config() returns the correct configuration."""
    # Test initial state
    config = get_watchdog_config()
    assert isinstance(config, WatchdogConfig)
    assert config.enabled is True

    # Test updating config
    update_watchdog_config(enabled=False)
    config = get_watchdog_config()
    assert config.enabled is False


def test_mloperation_timeout_exception():
    """Test MLOperationTimeout exception creation."""
    exc = MLOperationTimeout("test_operation", 30.0)
    assert str(exc) == "ML operation 'test_operation' timed out after 30.0s"
    assert exc.operation_name == "test_operation"
    assert exc.timeout == 30.0


def test_mloperation_error_exception():
    """Test MLOperationError exception creation."""
    original_error = ValueError("test error")
    exc = MLOperationError("test_operation", original_error)
    assert str(exc) == "ML operation 'test_operation' failed: test error"
    assert exc.operation_name == "test_operation"
    assert exc.original_error is original_error


def test_operation_stats():
    """Test OperationStats functionality."""
    stats = OperationStats(name="test_operation")
    assert stats.name == "test_operation"
    assert stats.total_calls == 0
    assert stats.successful_calls == 0
    assert stats.timeout_calls == 0
    assert stats.error_calls == 0
    assert stats.total_time_ms == 0.0
    assert stats.min_time_ms == float('inf')
    assert stats.max_time_ms == 0.0

    # Test avg_time_ms with no successful calls
    assert stats.avg_time_ms == 0.0

    # Test success rate with no calls
    assert stats.success_rate == 1.0

    # Add some calls
    stats.total_calls = 5
    stats.successful_calls = 3
    stats.total_time_ms = 150.0
    stats.min_time_ms = 20.0
    stats.max_time_ms = 50.0

    assert stats.avg_time_ms == 50.0  # 150 / 3
    assert stats.success_rate == 0.6  # 3 / 5


def test_watchdog_stats():
    """Test WatchdogStats functionality."""
    stats = WatchdogStats()
    assert stats.total_operations == 0
    assert stats.successful_operations == 0
    assert stats.timeout_operations == 0
    assert stats.error_operations == 0
    assert stats.total_time_ms == 0.0
    assert stats.operations_by_name == {}

    # Test record_operation
    stats.record_operation("test_op", 100.0, True)
    assert stats.total_operations == 1
    assert stats.successful_operations == 1
    assert stats.total_time_ms == 100.0
    assert "test_op" in stats.operations_by_name

    # Test get_summary
    summary = stats.get_summary()
    assert 'total_operations' in summary
    assert 'successful' in summary
    assert 'timeouts' in summary
    assert 'errors' in summary
    assert 'success_rate' in summary
    assert 'avg_time_ms' in summary
    assert 'event_loop_warnings' in summary
    assert 'event_loop_critical' in summary
    assert 'consecutive_failures' in summary
    assert 'operations' in summary


def test_reset_watchdog_stats():
    """Test that reset_watchdog_stats() resets the global stats."""
    # Record an operation to make sure we have data
    stats = get_watchdog_stats()
    stats.record_operation("test_op", 100.0, True)
    assert stats.total_operations == 1

    # Reset stats
    reset_watchdog_stats()
    new_stats = get_watchdog_stats()
    assert new_stats.total_operations == 0




def test_find_zombie_processes():
    """Test find_zombie_processes function."""
    # Test with a port that has no processes
    zombies = find_zombie_processes(9999)
    assert isinstance(zombies, list)
    assert len(zombies) == 0


def test_get_process_state():
    """Test get_process_state function."""
    # Test with a non-existent process
    state = get_process_state(999999)
    assert state is None


def test_is_process_stuck():
    """Test is_process_stuck function."""
    # Test with a non-existent process
    stuck = is_process_stuck(999999)
    assert stuck is False


def test_with_timeout_decorator():
    """Test the with_timeout decorator."""
    # This tests that the decorator can be applied without errors
    @with_timeout(timeout=1.0, operation_name="test")
    async def test_func():
        await asyncio.sleep(0.1)
        return "success"

    # The decorator should not modify the function itself
    assert callable(test_func)


def test_run_with_timeout_success():
    """Test run_with_timeout with a successful operation."""
    async def fast_operation():
        await asyncio.sleep(0.1)
        return "success"

    # Test that it works without timeout issues
    result = asyncio.run(run_with_timeout(fast_operation, timeout=5.0, operation_name="fast_test"))
    assert result == "success"




def test_event_loop_watchdog():
    """Test basic EventLoopWatchdog functionality."""
    # Test that we can create an instance
    watchdog = EventLoopWatchdog()
    assert isinstance(watchdog, EventLoopWatchdog)

    # Test start/stop functionality (no real thread started in test)
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    
    try:
        watchdog.start(loop)
        watchdog.stop()
    finally:
        loop.close()


def test_is_event_loop_healthy():
    """Test is_event_loop_healthy function."""
    # Should not crash, even without a watchdog running
    healthy = is_event_loop_healthy()
    assert isinstance(healthy, bool)

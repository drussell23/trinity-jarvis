# [Ouroboros] Modified by Ouroboros (op=op-01a16d78-) at 2026-10-24 10:34 UTC
# Reason: `backend/loading_server/self_healing.py` has no corresponding test module. CREATE `tests/test_self_healing.py` containin

from __future__ import annotations
import asyncio
import logging
from unittest.mock import MagicMock, patch
from backend.loading_server.self_healing import (
    RestartReason,
    HealthStatus,
    RestartEvent,
    SelfHealingRestartManager,
    DeadlockDetector,
)


class TestSelfHealingImport:
    """Smoke test for imports."""

    def test_imports_succeed(self) -> None:
        # This test ensures all imports work correctly
        assert RestartReason is not None
        assert HealthStatus is not None
        assert RestartEvent is not None
        assert SelfHealingRestartManager is not None
        assert DeadlockDetector is not None


class TestSelfHealingRestartManager:
    """Tests for the main self-healing restart manager."""

    async def test_start_stop_watchdog(self) -> None:
        manager = SelfHealingRestartManager()
        await manager.start_watchdog()
        assert manager._running is True
        assert manager._watchdog_task is not None
        await manager.stop_watchdog()
        assert manager._running is False

    async def test_request_restart(self) -> None:
        manager = SelfHealingRestartManager()
        # Mock the _handle_restart method to avoid actual restart logic
        with patch.object(manager, '_handle_restart') as mock_handle:
            manager.request_restart(RestartReason.CRASH)
            # Should have created a task
            assert len(manager._background_tasks) == 1
            # The task should be called with the correct reason
            mock_handle.assert_called_once_with(RestartReason.CRASH)

    async def test_get_stats(self) -> None:
        manager = SelfHealingRestartManager()
        stats = manager.get_stats()
        assert isinstance(stats, dict)
        assert "total_restarts" in stats
        assert "restarts_in_window" in stats
        assert "max_restarts" in stats
        assert "consecutive_failures" in stats
        assert "last_health_check" in stats
        assert "running" in stats
        assert "recent_restarts" in stats

    async def test_reset_restart_count(self) -> None:
        manager = SelfHealingRestartManager()
        # Add some restart times to simulate previous restarts
        manager._restart_times.append(100.0)
        manager._restart_times.append(200.0)
        manager._restart_count = 2
        manager._consecutive_failures = 3
        
        manager.reset_restart_count()
        
        assert len(manager._restart_times) == 0
        assert manager._restart_count == 0
        assert manager._consecutive_failures == 0

    async def test_is_in_recovery(self) -> None:
        manager = SelfHealingRestartManager()
        # Initially not in recovery
        assert manager.is_in_recovery is False
        
        # After adding a restart time, should be in recovery
        manager._restart_times.append(100.0)
        assert manager.is_in_recovery is True

    async def test_restart_budget_remaining(self) -> None:
        manager = SelfHealingRestartManager()
        # Default max_restarts is 5
        assert manager.restart_budget_remaining == 5
        
        # Add some restarts
        for _ in range(3):
            manager._restart_times.append(100.0)
        assert manager.restart_budget_remaining == 2


    async def test_health_check_with_custom_function(self) -> None:
        manager = SelfHealingRestartManager()
        
        # Mock a custom health check that returns True (healthy)
        async def healthy_check():
            return True
        
        manager.health_check = healthy_check
        
        status = await manager._perform_health_check()
        assert status == HealthStatus.HEALTHY

    async def test_health_check_with_failing_function(self) -> None:
        manager = SelfHealingRestartManager()
        
        # Mock a custom health check that raises an exception
        def failing_check():
            raise Exception("Health check failed")
        
        manager.health_check = failing_check
        
        status = await manager._perform_health_check()
        assert status == HealthStatus.UNHEALTHY

    async def test_memory_limit_check(self) -> None:
        manager = SelfHealingRestartManager()
        # Set a memory limit
        manager.memory_limit_mb = 100.0
        
        # Mock resource.getrusage to return high memory usage
        with patch("resource.getrusage") as mock_getrusage:
            mock_usage = MagicMock()
            mock_usage.ru_maxrss = 150 * 1024 * 1024  # 150MB in bytes (Linux)
            mock_getrusage.return_value = mock_usage
            
            # Mock _handle_restart to capture if restart is triggered
            with patch.object(manager, '_handle_restart') as mock_handle:
                await manager._check_memory_usage()
                # Should have been called since memory limit exceeded
                mock_handle.assert_called_once_with(RestartReason.MEMORY_LIMIT)


class TestDeadlockDetector:
    """Tests for the deadlock detector."""

    async def test_start_stop_monitoring(self) -> None:
        detector = DeadlockDetector()
        
        # Start monitoring a task
        detector.start_monitoring("task1")
        assert len(detector._monitored_tasks) == 1
        
        # Stop monitoring the task
        detector.stop_monitoring("task1")
        assert len(detector._monitored_tasks) == 0

    async def test_check_for_deadlocks(self) -> None:
        detector = DeadlockDetector()
        
        # Add a monitored task that's past the timeout threshold
        detector.start_monitoring("task1")
        
        # Manually set the start time to be in the past (past the timeout)
        import time
        detector._monitored_tasks["task1"] = time.time() - 60.0  # 60 seconds ago
        
        deadlocked = await detector.check_for_deadlocks()
        assert "task1" in deadlocked

    async def test_get_monitored_count(self) -> None:
        detector = DeadlockDetector()
        
        # Initially no tasks
        assert detector.get_monitored_count() == 0
        
        # Add some tasks
        detector.start_monitoring("task1")
        detector.start_monitoring("task2")
        
        assert detector.get_monitored_count() == 2

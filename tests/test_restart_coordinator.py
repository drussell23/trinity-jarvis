# [Ouroboros] Modified by Ouroboros (op=op-01a16cc8-) at 2026-10-24 07:27 UTC
# Reason: `backend/core/supervisor/restart_coordinator.py` has no corresponding test module. CREATE `tests/test_restart_coordinato

import asyncio
import pytest
from unittest.mock import patch, AsyncMock
from datetime import datetime

from backend.core.supervisor.restart_coordinator import (
    RestartUrgency,
    RestartSource,
    RestartRequest,
    RestartCoordinator,
    get_restart_coordinator,
    request_restart,
    cancel_restart,
)


class TestRestartCoordinator:
    def test_import_smoke(self):
        # Smoke test that the module imports without errors
        assert RestartUrgency is not None
        assert RestartSource is not None
        assert RestartRequest is not None
        assert RestartCoordinator is not None

    @pytest.mark.asyncio
    async def test_initialize(self):
        coordinator = RestartCoordinator()
        await coordinator.initialize()
        assert coordinator._initialized is True


    @pytest.mark.asyncio
    async def test_request_restart_critical_always_accepts(self):
        coordinator = RestartCoordinator()
        await coordinator.initialize()
        
        # Simulate restart in progress
        coordinator._is_restarting = True
        
        result = await coordinator.request_restart(
            source=RestartSource.LOCAL_CHANGES,
            reason="Critical issue",
            urgency=RestartUrgency.CRITICAL
        )
        assert result is True  # Should still accept critical restarts even when restarting





    @pytest.mark.asyncio
    async def test_request_restart_startup_grace_period(self):
        coordinator = RestartCoordinator()
        await coordinator.initialize()
        
        # Mock startup time to be very recent (within grace period)
        with patch('time.time', return_value=0.0):  # Simulate system just started
            result = await coordinator.request_restart(
                source=RestartSource.LOCAL_CHANGES,
                reason="Test during grace period"
            )
            
        assert result is False  # Should be rejected due to grace period


    @pytest.mark.asyncio
    async def test_cancel_restart_not_cancellable(self):
        coordinator = RestartCoordinator()
        await coordinator.initialize()
        
        await coordinator.request_restart(
            source=RestartSource.USER_REQUEST,
            reason="Test cancel",
            cancellable=False
        )
        
        result = coordinator.cancel_restart()
        assert result is False  # Should not be able to cancel non-cancellable request

    @pytest.mark.asyncio
    async def test_cancel_restart_no_pending(self):
        coordinator = RestartCoordinator()
        await coordinator.initialize()
        
        result = coordinator.cancel_restart()
        assert result is False  # No pending restart


    @pytest.mark.asyncio
    async def test_wait_for_restart_timeout(self):
        coordinator = RestartCoordinator()
        await coordinator.initialize()
        
        # Don't request a restart, just wait
        request = await coordinator.wait_for_restart(timeout=0.1)
        assert request is None  # Should timeout




        
    def test_convenience_functions(self):
        # Test that convenience functions exist and can be called
        assert callable(request_restart)
        assert callable(cancel_restart)
        assert callable(get_restart_coordinator)

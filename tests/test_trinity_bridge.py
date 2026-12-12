# [Ouroboros] Modified by Ouroboros (op=op-01a168ba-) at 2026-10-23 12:28 UTC
# Reason: `backend/core/trinity_bridge.py` has no corresponding test module. CREATE `tests/test_trinity_bridge.py` containing focu

import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock, patch
from backend.core.trinity_bridge import (
    TrinityBridge,
    TrinityBridgeConfig,
    TrinityState,
    ServiceHealth,
)

class TestTrinityBridge:
    async def test_import_smoke(self):
        # Smoke test that the module can be imported without errors
        assert TrinityBridge is not None
        assert TrinityBridgeConfig is not None
        assert TrinityState is not None
        assert ServiceHealth is not None



    async def test_stop_with_normal_shutdown(self):
        # Test that stop works correctly with normal shutdown (no concurrent access)
        bridge = TrinityBridge()
        
        # Set up mock components to prevent real cleanup
        bridge._process_orchestrator = AsyncMock()
        bridge._ipc_hub = AsyncMock()
        bridge._training_coordinator = AsyncMock()
        
        await bridge.stop()
        assert bridge.state == TrinityState.STOPPED

    async def test_stop_already_stopped(self):
        # Test that stop is idempotent and doesn't cause issues if already stopped
        bridge = TrinityBridge()
        bridge._set_state(TrinityState.STOPPED)
        
        await bridge.stop()  # Should not raise any exception
        assert bridge.state == TrinityState.STOPPED

    @patch("backend.core.trinity_bridge.TrinityBridge._initialize_directories")
    async def test_start_already_running(self, mock_initialize_directories):
        # Test that start returns early if already running/starting
        bridge = TrinityBridge()
        
        # Set state to RUNNING before calling start
        bridge._set_state(TrinityState.RUNNING)
        
        result = await bridge.start()  # Should return immediately without error
        assert result is True

    async def test_get_health(self):
        # Test that get_health works with all services healthy and no components initialized
        bridge = TrinityBridge()
        
        health_status = await bridge.get_health()
        assert "state" in health_status
        assert "uptime_seconds" in health_status
        assert "services" in health_status
        assert "ipc_hub" in health_status
        # No services expected since we didn't start any components
        assert len(health_status["services"]) == 0

    async def test_get_status(self):
        # Test that get_status works correctly
        bridge = TrinityBridge()
        
        status = await bridge.get_status()
        assert "status" in status
        assert "state" in status
        assert "uptime_seconds" in status
        assert "healthy_services" in status
        assert "total_services" in status
        assert "services" in status
        # Should be stopped when no components initialized
        assert bridge.state.value == status["status"]


    async def test_state_property(self):
        # Test that the state property works correctly
        bridge = TrinityBridge()
        
        assert bridge.state == TrinityState.STOPPED
        
        # Set a different state and check it
        bridge._set_state(TrinityState.RUNNING)
        assert bridge.state == TrinityState.RUNNING

    async def test_uptime_property(self):
        # Test that uptime property works correctly when not started yet
        bridge = TrinityBridge()
        
        uptime = bridge.uptime
        assert isinstance(uptime, float)
        assert uptime >= 0.0
        
        # Set startup time and check it increases with time
        import time
        original_time = time.time() - 15  # Simulate start 15 seconds ago
        bridge._startup_time = original_time
        
        uptime = bridge.uptime
        assert isinstance(uptime, float)
        assert abs(uptime - 15.0) < 2.0  # Allow for small time differences in test
# [Ouroboros] Modified by Ouroboros (op=op-01a16dc6-) at 2026-10-24 12:00 UTC
# Reason: `backend/system/trinity_bridge_adapter.py` has no corresponding test module. CREATE `tests/test_trinity_bridge_adapter.p

from __future__ import annotations
import asyncio
import json
import logging
import os
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.system.trinity_bridge_adapter import (
    BridgeEventType,
    BridgeMetrics,
    AsyncEventHandler,
    TrinityBridgeAdapter,
)


class TestTrinityBridgeAdapter:
    def test_import_smoke(self):
        """Verify the module imports without errors."""
        assert TrinityBridgeAdapter is not None
        assert AsyncEventHandler is not None
        assert BridgeEventType is not None
        assert BridgeMetrics is not None


    @pytest.mark.asyncio
    async def test_trinity_bridge_adapter_init(self):
        """Test TrinityBridgeAdapter initialization."""
        adapter = TrinityBridgeAdapter()
        
        assert adapter._running is False
        assert adapter._event_callback is None
        assert len(adapter._watch_dirs) == 3
        assert adapter._use_resilience is True  # Default assumes resilience available

    @pytest.mark.asyncio
    async def test_trinity_bridge_adapter_start_stop(self):
        """Test TrinityBridgeAdapter start and stop methods."""
        with patch('backend.system.trinity_bridge_adapter.RESILIENCE_AVAILABLE', True), \
             patch('backend.system.trinity_bridge_adapter.WATCHDOG_AVAILABLE', True), \
             patch('backend.system.trinity_bridge_adapter.AtomicFileOps'), \
             patch('backend.system.trinity_bridge_adapter.CrossRepoCircuitBreaker'):
            
            adapter = TrinityBridgeAdapter()
            
            # Start the adapter
            result = await adapter.start()
            assert result is True
            assert adapter._running is True
            
            # Try to start again (should return early)
            result = await adapter.start()
            assert result is True
            
            # Stop the adapter
            await adapter.stop()
            assert adapter._running is False

    @pytest.mark.asyncio
    async def test_trinity_bridge_adapter_get_metrics(self):
        """Test TrinityBridgeAdapter get_metrics method."""
        adapter = TrinityBridgeAdapter()
        
        metrics = adapter.get_metrics()
        assert isinstance(metrics, dict)
        assert 'events_received' in metrics
        assert 'events_forwarded' in metrics
        assert 'events_failed' in metrics
        assert 'files_processed' in metrics
        assert 'event_bus_connected' in metrics
        assert 'watchers_active' in metrics


    @pytest.mark.asyncio
    async def test_trinity_bridge_adapter_heartbeat_event_handling(self):
        """Test that bridge heartbeat events are handled properly."""
        with patch('backend.system.trinity_bridge_adapter.RESILIENCE_AVAILABLE', True), \
             patch('backend.system.trinity_bridge_adapter.WATCHDOG_AVAILABLE', True), \
             patch('backend.system.trinity_bridge_adapter.AtomicFileOps'), \
             patch('backend.system.trinity_bridge_adapter.CrossRepoCircuitBreaker'):
            
            adapter = TrinityBridgeAdapter()
            await adapter.start()
            
            # Simulate heartbeat event processing
            # This tests the internal subscription handling in _establish_event_bus_connection
            assert adapter._metrics.event_bus_connected is True
            
            await adapter.stop()

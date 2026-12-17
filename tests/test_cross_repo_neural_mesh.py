# [Ouroboros] Modified by Ouroboros (op=op-01a16c1f-) at 2026-10-24 04:18 UTC
# Reason: `backend/core/registry/cross_repo_neural_mesh.py` has no corresponding test module. CREATE `tests/test_cross_repo_neural

"""
Cross-Repo Neural Mesh Bridge tests
==================================

Tests for the CrossRepoNeuralMeshBridge functionality.
"""
from __future__ import annotations
import asyncio
import json
import os
import time
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.core.registry.cross_repo_neural_mesh import (
    CrossRepoNeuralMeshBridge,
    ExternalRepoAgent,
    ExternalRepoCapability,
    ExternalRepoStatus,
    HealthProbeResult,
)


class TestCrossRepoNeuralMeshBridge:
    """
    Tests for the CrossRepoNeuralMeshBridge class.
    """

    def test_import_smoke(self):
        """Verify we can import and instantiate the bridge."""
        # This should not raise any exceptions
        bridge = CrossRepoNeuralMeshBridge(use_resilience=False)
        assert isinstance(bridge, CrossRepoNeuralMeshBridge)

    @pytest.mark.asyncio
    async def test_start_stop(self):
        """Test start and stop methods."""
        bridge = CrossRepoNeuralMeshBridge(use_resilience=False)
        
        # Start should return True (initially not running)
        result = await bridge.start()
        assert result is True
        assert bridge._running is True
        
        # Stop should work without error
        await bridge.stop()
        assert bridge._running is False

    def test_get_prime_agent(self):
        """Test get_prime_agent method."""
        bridge = CrossRepoNeuralMeshBridge(use_resilience=False)
        agent = bridge.get_prime_agent()
        assert isinstance(agent, ExternalRepoAgent)
        assert agent.repo_name == "jarvis_prime"

    def test_get_reactor_agent(self):
        """Test get_reactor_agent method."""
        bridge = CrossRepoNeuralMeshBridge(use_resilience=False)
        agent = bridge.get_reactor_agent()
        assert isinstance(agent, ExternalRepoAgent)
        assert agent.repo_name == "reactor_core"

    def test_is_prime_available(self):
        """Test is_prime_available method."""
        bridge = CrossRepoNeuralMeshBridge(use_resilience=False)
        # Initially should be False (not healthy, not started)
        assert bridge.is_prime_available() is False

    def test_is_reactor_available(self):
        """Test is_reactor_available method."""
        bridge = CrossRepoNeuralMeshBridge(use_resilience=False)
        # Initially should be False (not healthy, not started)
        assert bridge.is_reactor_available() is False



    @pytest.mark.asyncio
    async def test_probe_health(self):
        """Test probe_health method."""
        bridge = CrossRepoNeuralMeshBridge(use_resilience=False)
        
        # Test with non-existent repo
        result = await bridge.probe_health("non_existent")
        assert isinstance(result, HealthProbeResult)
        assert result.healthy is False
        
        # Test with jarvis_prime (will fail due to missing files)
        result = await bridge.probe_health("jarvis_prime")
        assert isinstance(result, HealthProbeResult)
        assert result.healthy is False
        
        # Test with reactor_core (will fail due to missing files)
        result = await bridge.probe_health("reactor_core")
        assert isinstance(result, HealthProbeResult)
        assert result.healthy is False


    def test_get_metrics(self):
        """Test get_metrics method."""
        bridge = CrossRepoNeuralMeshBridge(use_resilience=False)
        
        # Should return a dictionary with metrics
        metrics = bridge.get_metrics()
        assert isinstance(metrics, dict)
        assert "running" in metrics
        assert "mesh_registered" not in metrics  # the local mesh half is gone
        assert "health_checks" in metrics

    @pytest.mark.asyncio
    async def test_route_to_prime_no_heartbeat(self):
        """Test route_to_prime when prime is not healthy (no heartbeat)."""
        bridge = CrossRepoNeuralMeshBridge(use_resilience=False)
        
        # Should return None since prime is not healthy
        result = await bridge.route_to_prime("test_task", {"data": "test"})
        assert result is None

    @pytest.mark.asyncio
    async def test_route_to_reactor_no_heartbeat(self):
        """Test route_to_reactor when reactor is not healthy (no heartbeat)."""
        bridge = CrossRepoNeuralMeshBridge(use_resilience=False)
        
        # Should return None since reactor is not healthy
        result = await bridge.route_to_reactor("test_task", {"data": "test"})
        assert result is None



    def test_on_status_change(self):
        """Test on_status_change method."""
        bridge = CrossRepoNeuralMeshBridge(use_resilience=False)
        
        # Should not raise any exceptions when adding a callback
        def dummy_callback():
            pass
        
        bridge.on_status_change(dummy_callback)
        assert len(bridge._status_change_callbacks) == 1

    def test_get_last_probe_result(self):
        """Test get_last_probe_result method."""
        bridge = CrossRepoNeuralMeshBridge(use_resilience=False)
        
        # Should return None for non-existent repo
        result = bridge.get_last_probe_result("non_existent")
        assert result is None

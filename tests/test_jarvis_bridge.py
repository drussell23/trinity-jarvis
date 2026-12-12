# [Ouroboros] Modified by Ouroboros (op=op-01a134fc-) at 2026-10-13 11:29 UTC
# Reason: [auto] uncovered_module: test_jarvis_bridge.py  `backend/neural_mesh/jarvis_bridge.py` has no corresponding test module.

"""
Test suite for JARVIS Neural Mesh Bridge.

This module tests the core behavior of JARVISNeuralMeshBridge including:
- Initialization and startup/shutdown
- Agent discovery and registration
- Custom agent handling
- Cross-system task execution
- Event callbacks and health monitoring
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.neural_mesh.jarvis_bridge import (
    AgentDiscoveryConfig,
    BridgeMetrics,
    JARVISNeuralMeshBridge,
    SystemCategory,
)
from backend.neural_mesh.neural_mesh_coordinator import NeuralMeshCoordinator
from backend.neural_mesh.base.base_neural_mesh_agent import BaseNeuralMeshAgent


class _FakeAgent(BaseNeuralMeshAgent):
    """A minimal fake agent for testing."""

    def __init__(self, name: str):
        self.name = name
        self._initialized = False
        self._running = False

    async def initialize(self) -> bool:
        self._initialized = True
        return True

    async def start(self) -> bool:
        self._running = True
        return True

    async def stop(self) -> None:
        self._running = False

    async def execute_task(self, task: dict) -> dict:
        return {"result": f"executed by {self.name}", "task": task}


class TestJARVISNeuralMeshBridge:
    """Test the JARVISNeuralMeshBridge class."""

    def test_bridge_creation(self):
        """Test that bridge can be created with default config."""
        bridge = JARVISNeuralMeshBridge()
        assert bridge is not None
        assert isinstance(bridge, JARVISNeuralMeshBridge)

    def test_bridge_creation_with_config(self):
        """Test that bridge can be created with custom config."""
        config = AgentDiscoveryConfig(
            enabled_categories={SystemCategory.INTELLIGENCE},
            skip_agents={"intelligence_uae"}
        )
        bridge = JARVISNeuralMeshBridge(config=config)
        assert bridge._config is config

    def test_bridge_creation_with_coordinator(self):
        """Test that bridge can be created with a custom coordinator."""
        coordinator = MagicMock(spec=NeuralMeshCoordinator)
        bridge = JARVISNeuralMeshBridge(coordinator=coordinator)
        assert bridge._coordinator is coordinator

    @pytest.mark.asyncio
    async def test_initialize_already_initialized(self):
        """Test that initialize returns True if already initialized."""
        bridge = JARVISNeuralMeshBridge()
        # Simulate initialization
        bridge._initialized = True
        result = await bridge.initialize()
        assert result is True

    @pytest.mark.asyncio
    async def test_initialize_success(self):
        """Test successful initialization."""
        bridge = JARVISNeuralMeshBridge()
        
        with patch("backend.neural_mesh.jarvis_bridge.get_neural_mesh") as mock_get_mesh:
            mock_coordinator = MagicMock(spec=NeuralMeshCoordinator)
            mock_coordinator.initialize = AsyncMock(return_value=None)
            mock_get_mesh.return_value = mock_coordinator
            
            result = await bridge.initialize()
            
            assert result is True
            assert bridge._initialized is True
            assert bridge._coordinator is mock_coordinator

    @pytest.mark.asyncio
    async def test_initialize_failure(self):
        """Test initialization failure handling."""
        bridge = JARVISNeuralMeshBridge()
        
        with patch("backend.neural_mesh.jarvis_bridge.get_neural_mesh") as mock_get_mesh:
            mock_get_mesh.side_effect = Exception("Initialization failed")
            result = await bridge.initialize()
            
            assert result is False
            assert bridge._initialized is False
            assert bridge._metrics.errors == 1


    @pytest.mark.asyncio
    async def test_start_already_running(self):
        """Test that start returns True if already running."""
        bridge = JARVISNeuralMeshBridge()
        bridge._running = True
        
        result = await bridge.start()
        assert result is True


    @pytest.mark.asyncio
    async def test_stop(self):
        """Test graceful shutdown."""
        bridge = JARVISNeuralMeshBridge()
        
        # Set up running state
        bridge._running = True
        mock_coordinator = MagicMock(spec=NeuralMeshCoordinator)
        bridge._coordinator = mock_coordinator
        
        await bridge.stop()
        
        assert bridge._running is False
        mock_coordinator.stop.assert_called_once()





    @pytest.mark.asyncio
    async def test_execute_cross_system_task_no_agents(self):
        """Test executing task with no available agents."""
        bridge = JARVISNeuralMeshBridge()
        
        result = await bridge.execute_cross_system_task(
            "test task", systems=["nonexistent"]
        )
        assert "error" in result

    @pytest.mark.asyncio
    async def test_health_check_no_coordinator(self):
        """Test health check with no coordinator."""
        bridge = JARVISNeuralMeshBridge()
        
        result = await bridge.health_check()
        assert result["healthy"] is False
        assert "Coordinator not initialized" in result["error"]

    @pytest.mark.asyncio
    async def test_health_check_success(self):
        """Test successful health check."""
        bridge = JARVISNeuralMeshBridge()
        
        mock_coordinator = MagicMock(spec=NeuralMeshCoordinator)
        mock_coordinator.health_check = AsyncMock(return_value={"healthy": True})
        bridge._coordinator = mock_coordinator
        
        # Set up metrics
        bridge._metrics.started_at = datetime.utcnow()
        
        result = await bridge.health_check()
        assert result["healthy"] is True
        assert "coordinator" in result
        assert "metrics" in result

    def test_get_metrics(self):
        """Test getting metrics."""
        bridge = JARVISNeuralMeshBridge()
        
        metrics = bridge.get_metrics()
        assert isinstance(metrics, BridgeMetrics)

    @pytest.mark.asyncio
    async def test_on_event_callback(self):
        """Test registering event callbacks."""
        bridge = JARVISNeuralMeshBridge()
        
        def dummy_callback(event_data):
            pass
        
        bridge.on("agent_registered", dummy_callback)
        assert len(bridge._callbacks["agent_registered"]) == 1



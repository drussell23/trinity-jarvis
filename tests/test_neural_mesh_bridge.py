# [Ouroboros] Modified by Ouroboros (op=op-01a16c23-) at 2026-10-24 04:23 UTC
# Reason: `backend/core/registry/neural_mesh_bridge.py` has no corresponding test module. CREATE `tests/test_neural_mesh_bridge.py

"""
Neural Mesh Bridge Test Suite
============================

Tests for the NeuralMeshBridge class and its public interface.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.core.registry.neural_mesh_bridge import (
    AgentTranslator,
    BridgeMetrics,
    NeuralMeshBridge,
    SyncDirection,
    SyncResult,
)


class TestNeuralMeshBridge:
    """Tests for NeuralMeshBridge class."""

    def test_import_smoke(self):
        """Test that the module can be imported without errors."""
        # This test ensures all imports work correctly
        assert NeuralMeshBridge is not None
        assert AgentTranslator is not None
        assert SyncDirection is not None
        assert BridgeMetrics is not None
        assert SyncResult is not None

    @pytest.mark.asyncio
    async def test_bridge_initialization(self):
        """Test bridge initialization."""
        bridge = NeuralMeshBridge()
        assert bridge._running is False
        assert bridge._sync_task is None
        assert len(bridge._synced_from_unified) == 0
        assert len(bridge._synced_from_mesh) == 0
        assert isinstance(bridge._metrics, BridgeMetrics)
        assert len(bridge._on_sync_callbacks) == 0

    @pytest.mark.asyncio
    async def test_bridge_start_disabled(self):
        """Test bridge start when disabled via environment."""
        with patch('backend.core.registry.neural_mesh_bridge.BRIDGE_ENABLED', False):
            bridge = NeuralMeshBridge()
            result = await bridge.start()
            assert result is False
            assert bridge._running is False

    @pytest.mark.asyncio
    async def test_bridge_start_success(self):
        """Test successful bridge start."""
        with patch('backend.core.registry.neural_mesh_bridge.BRIDGE_ENABLED', True), \
             patch.object(NeuralMeshBridge, '_connect_unified_registry', return_value=AsyncMock(return_value=True)), \
             patch.object(NeuralMeshBridge, '_connect_mesh_coordinator', return_value=AsyncMock(return_value=True)), \
             patch.object(NeuralMeshBridge, '_setup_unified_handlers'), \
             patch.object(NeuralMeshBridge, '_setup_mesh_handlers'), \
             patch.object(NeuralMeshBridge, '_sync_loop', return_value=AsyncMock()):
            bridge = NeuralMeshBridge()
            result = await bridge.start()
            assert result is True
            assert bridge._running is True

    @pytest.mark.asyncio
    async def test_bridge_stop(self):
        """Test bridge stop functionality."""
        with patch('backend.core.registry.neural_mesh_bridge.BRIDGE_ENABLED', True), \
             patch.object(NeuralMeshBridge, '_connect_unified_registry', return_value=AsyncMock(return_value=True)), \
             patch.object(NeuralMeshBridge, '_connect_mesh_coordinator', return_value=AsyncMock(return_value=True)), \
             patch.object(NeuralMeshBridge, '_setup_unified_handlers'), \
             patch.object(NeuralMeshBridge, '_setup_mesh_handlers'), \
             patch.object(NeuralMeshBridge, '_sync_loop', return_value=AsyncMock()):
            bridge = NeuralMeshBridge()
            await bridge.start()
            await bridge.stop()
            assert bridge._running is False




class TestAgentTranslator:
    """Tests for AgentTranslator class."""

    def test_unified_to_mesh_success(self):
        """Test successful translation from unified to mesh format."""
        # Mock unified agent with basic attributes
        unified_agent = MagicMock()
        unified_agent.name = "test-agent"
        unified_agent.agent_id = "agent-123"
        unified_agent.agent_type = "worker"
        unified_agent.capabilities = ["cap1", "cap2"]
        unified_agent.metadata = {"backend": "distributed", "custom": "value"}
        unified_agent.version = "1.0.0"
        unified_agent.status = "online"
        unified_agent.load = 0.5
        unified_agent.health_score = 0.8
        unified_agent.task_queue_size = 10

        # Call the translator
        result = AgentTranslator.unified_to_mesh(unified_agent)

        assert result is not None
        assert result["agent_name"] == "test-agent"
        assert result["agent_type"] == "worker"
        assert result["capabilities"] == {"cap1", "cap2"}
        assert result["backend"] == "distributed"
        assert result["version"] == "1.0.0"
        assert result["status"] == "online"
        assert result["load"] == 0.5
        assert result["health"] == "healthy"
        assert result["task_queue_size"] == 10
        assert "unified_agent_id" in result["metadata"]
        assert "synced_from" in result["metadata"]

    def test_unified_to_mesh_error_handling(self):
        """Test error handling in unified to mesh translation."""
        # Mock agent with missing attributes
        unified_agent = MagicMock()
        unified_agent.name = None
        unified_agent.agent_id = None  # This will cause an error

        result = AgentTranslator.unified_to_mesh(unified_agent)
        assert result is None

    def test_mesh_to_unified_success(self):
        """Test successful translation from mesh to unified format."""
        # Mock mesh agent with basic attributes
        mesh_agent = MagicMock()
        mesh_agent.agent_name = "test-agent"
        mesh_agent.agent_type = "worker"
        mesh_agent.capabilities = {"cap1", "cap2"}
        mesh_agent.version = "1.0.0"
        mesh_agent.status = "online"
        mesh_agent.health = "healthy"
        mesh_agent.load = 0.5
        mesh_agent.task_queue_size = 10
        mesh_agent.backend = "distributed"
        mesh_agent.metadata = {"unified_host": "localhost", "unified_port": 8000}
        mesh_agent.dependencies = {"dep1", "dep2"}

        # Call the translator
        result = AgentTranslator.mesh_to_unified(mesh_agent)

        assert result is not None
        assert result["name"] == "test-agent"
        assert result["agent_type"] is not None  # Will be mapped to AgentType.WORKER
        assert result["capabilities"] == ["cap1", "cap2"]
        assert result["version"] == "1.0.0"
        assert result["host"] == "localhost"
        assert result["port"] == 8000
        assert "mesh_backend" in result["metadata"]
        assert "synced_from" in result["metadata"]



class TestBridgeMetrics:
    """Tests for BridgeMetrics dataclass."""

    def test_bridge_metrics_initialization(self):
        """Test BridgeMetrics initialization."""
        metrics = BridgeMetrics()
        assert metrics.syncs_unified_to_mesh == 0
        assert metrics.syncs_mesh_to_unified == 0
        assert metrics.agents_synced == 0
        assert metrics.translation_errors == 0
        assert metrics.sync_errors == 0
        assert metrics.capability_queries_unified == 0
        assert metrics.capability_queries_mesh == 0
        assert metrics.event_propagations == 0
        assert metrics.heartbeats_forwarded == 0
        assert metrics.last_sync_time == 0.0
        assert metrics.last_sync_duration_ms == 0.0


class TestSyncResult:
    """Tests for SyncResult dataclass."""

    def test_sync_result_initialization(self):
        """Test SyncResult initialization."""
        result = SyncResult(True, SyncDirection.UNIFIED_TO_MESH, 5)
        assert result.success is True
        assert result.direction == SyncDirection.UNIFIED_TO_MESH
        assert result.agents_synced == 5
        assert result.errors == []
        assert result.duration_ms == 0.0

    def test_sync_result_with_errors(self):
        """Test SyncResult with errors."""
        result = SyncResult(False, SyncDirection.BIDIRECTIONAL, 2, ["error1", "error2"])
        assert result.success is False
        assert result.direction == SyncDirection.BIDIRECTIONAL
        assert result.agents_synced == 2
        assert result.errors == ["error1", "error2"]
        assert result.duration_ms == 0.0

# [Ouroboros] Modified by Ouroboros (op=op-01a15bfe-) at 2026-10-21 01:24 UTC
# Reason: `backend/neural_mesh/agents/agent_initializer.py` has no corresponding test module. CREATE `tests/test_agent_initializer

import os
import sys
from unittest.mock import MagicMock, patch
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import pytest
from backend.neural_mesh.agents.agent_initializer import (
    AgentInitializer,
    get_agent_initializer,
    initialize_production_agents,
    shutdown_production_agents,
    start_capability_gap_sensor,
    PRODUCTION_AGENTS,
)
from backend.neural_mesh.base.base_neural_mesh_agent import BaseNeuralMeshAgent
from backend.neural_mesh.neural_mesh_coordinator import NeuralMeshCoordinator

class _MockAgent(BaseNeuralMeshAgent):
    def __init__(self, agent_name="mock_agent", agent_type="intelligence", capabilities=None):
        super().__init__(agent_name, agent_type, capabilities or set())
        self._initialized = True
        self._running = True

    async def on_initialize(self, **kwargs):
        pass

    async def execute_task(self, payload):
        return "mock_result"


class TestAgentInitializer:
    """Test AgentInitializer class functionality."""

    @pytest.mark.asyncio
    async def test_init_with_coordinator(self):
        coordinator = MagicMock(spec=NeuralMeshCoordinator)
        initializer = AgentInitializer(coordinator)
        assert initializer.coordinator is coordinator
        assert initializer.registered_agents == {}
        assert initializer.agent_count == 0

    @pytest.mark.asyncio
    async def test_initialize_all_agents(self):
        coordinator = MagicMock(spec=NeuralMeshCoordinator)
        initializer = AgentInitializer(coordinator)
        
        # Mock agent registration
        with patch.object(initializer, '_initialize_agents_once', return_value={"mock": _MockAgent()}):
            result = await initializer.initialize_all_agents()
            assert isinstance(result, dict)
            assert "mock" in result

    @pytest.mark.asyncio
    async def test_initialize_agent(self):
        coordinator = MagicMock(spec=NeuralMeshCoordinator)
        initializer = AgentInitializer(coordinator)
        
        # Mock successful agent initialization
        with patch.object(initializer, '_initialize_agent', return_value=_MockAgent()):
            result = await initializer.initialize_agent(_MockAgent)
            assert isinstance(result, BaseNeuralMeshAgent)

    @pytest.mark.asyncio
    async def test_shutdown_all_agents(self):
        coordinator = MagicMock(spec=NeuralMeshCoordinator)
        initializer = AgentInitializer(coordinator)
        
        # Add mock agents
        mock_agent = _MockAgent()
        initializer._registered_agents["mock"] = mock_agent
        initializer._initialization_order = ["mock"]
        
        await initializer.shutdown_all_agents()
        assert initializer.registered_agents == {}
        assert initializer._initialization_order == []

    @pytest.mark.asyncio
    async def test_verify_agents(self):
        coordinator = MagicMock(spec=NeuralMeshCoordinator)
        initializer = AgentInitializer(coordinator)
        
        # Add mock agents
        mock_agent = _MockAgent()
        initializer._registered_agents["mock"] = mock_agent
        
        result = await initializer.verify_agents()
        assert isinstance(result, dict)
        assert "mock" in result

    @pytest.mark.asyncio
    async def test_get_agent(self):
        coordinator = MagicMock(spec=NeuralMeshCoordinator)
        initializer = AgentInitializer(coordinator)
        
        # Add mock agent
        mock_agent = _MockAgent()
        initializer._registered_agents["mock"] = mock_agent
        
        result = initializer.get_agent("mock")
        assert result is mock_agent

    @pytest.mark.asyncio
    async def test_get_agents_by_type(self):
        coordinator = MagicMock(spec=NeuralMeshCoordinator)
        initializer = AgentInitializer(coordinator)
        
        # Add mock agents
        mock_agent = _MockAgent(agent_type="intelligence")
        initializer._registered_agents["mock"] = mock_agent
        
        result = initializer.get_agents_by_type("intelligence")
        assert len(result) == 1
        assert result[0] is mock_agent

    @pytest.mark.asyncio
    async def test_get_agents_by_capability(self):
        coordinator = MagicMock(spec=NeuralMeshCoordinator)
        initializer = AgentInitializer(coordinator)
        
        # Add mock agents
        mock_agent = _MockAgent(capabilities={"search"})
        initializer._registered_agents["mock"] = mock_agent
        
        result = initializer.get_agents_by_capability("search")
        assert len(result) == 1
        assert result[0] is mock_agent


class TestGlobalFunctions:
    """Test global functions in agent_initializer module."""

    @pytest.mark.asyncio
    async def test_get_agent_initializer(self):
        coordinator = MagicMock(spec=NeuralMeshCoordinator)
        
        # First call should create initializer
        initializer1 = await get_agent_initializer(coordinator)
        assert isinstance(initializer1, AgentInitializer)
        
        # Second call should return same instance
        initializer2 = await get_agent_initializer()
        assert initializer1 is initializer2



    @pytest.mark.asyncio
    async def test_start_capability_gap_sensor_not_available(self):
        # Test when capability gap sensor is not available
        with patch("backend.neural_mesh.agents.agent_initializer._CAPABILITY_GAP_SENSOR_AVAILABLE", False):
            result = await start_capability_gap_sensor(MagicMock(), "test_repo")
            assert result is None



class TestEdgeCases:
    """Test edge cases in agent initialization."""

    @pytest.mark.asyncio
    async def test_initialize_agents_once_empty(self):
        coordinator = MagicMock(spec=NeuralMeshCoordinator)
        initializer = AgentInitializer(coordinator)
        
        # Mock empty pending agents
        with patch("backend.core.agent_bindings.get_agent_bindings", side_effect=Exception()):
            result = await initializer._initialize_agents_once(None, None)
            assert isinstance(result, dict)

    @pytest.mark.asyncio
    async def test_initialize_agents_once_with_exclude(self):
        coordinator = MagicMock(spec=NeuralMeshCoordinator)
        initializer = AgentInitializer(coordinator)
        
        # Mock agent that will be excluded
        with patch("backend.core.agent_bindings.get_agent_bindings", return_value={}):
            result = await initializer._initialize_agents_once(["_MockAgent"], None)
            assert isinstance(result, dict)

    @pytest.mark.asyncio
    async def test_initialize_agents_once_with_include_only(self):
        coordinator = MagicMock(spec=NeuralMeshCoordinator)
        initializer = AgentInitializer(coordinator)
        
        # Mock agent that will be included
        with patch("backend.core.agent_bindings.get_agent_bindings", return_value={}):
            result = await initializer._initialize_agents_once(None, ["_MockAgent"])
            assert isinstance(result, dict)

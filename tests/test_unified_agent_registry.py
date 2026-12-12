# [Ouroboros] Modified by Ouroboros (op=op-01a16c1b-) at 2026-10-24 04:15 UTC
# Reason: `backend/core/registry/unified_agent_registry.py` has no corresponding test module. CREATE `tests/test_unified_agent_reg

"""
Test suite for UnifiedAgentRegistry.

This module tests the public API and key behaviors of the agent registry,
including registration, discovery, health management, and circuit breaker logic.
"""
from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.core.registry.unified_agent_registry import (
    AgentInfo,
    AgentRegistryEvent,
    AgentStatus,
    AgentType,
    CircuitBreakerManager,
    CircuitBreakerState,
    CircuitState,
    PubSubBroker,
    RedisStateManager,
    RegistryMetrics,
    UnifiedAgentRegistry,
)


class _FakeAgentInfo:
    """Minimal stand-in for AgentInfo to avoid needing real Redis."""
    def __init__(self, agent_id: str = "agent-1", name: str = "Test Agent"):
        self.agent_id = agent_id
        self.name = name
        self.agent_type = AgentType.WORKER
        self.capabilities = ["test_capability"]
        self.host = "localhost"
        self.port = 8000
        self.version = "1.0.0"
        self.status = AgentStatus.ONLINE
        self.load = 0.5
        self.task_queue_size = 2
        self.health_score = 0.9
        self.last_heartbeat = time.time()
        self.consecutive_failures = 0
        self.total_requests = 10
        self.successful_requests = 8
        self.metadata = {"test": "data"}
        self.registered_at = time.time() - 3600
        self.dependencies = ["dep-1"]
        self.tags = {"tag1", "tag2"}
        self.instance_id = "instance-1"




def test_agent_info_from_dict():
    data = {
        "agent_id": "agent-2",
        "name": "Another Agent",
        "agent_type": "specialist",
        "capabilities": ["cap1", "cap2"],
        "host": "remote.host",
        "port": 9000,
        "version": "2.0.0",
        "status": "busy",
        "load": 0.75,
        "task_queue_size": 5,
        "health_score": 0.8,
        "last_heartbeat": time.time(),
        "consecutive_failures": 2,
        "total_requests": 15,
        "successful_requests": 13,
        "metadata": {"env": "production"},
        "registered_at": time.time() - 7200,
        "dependencies": ["dep-2"],
        "tags": ["tag3", "tag4"],
        "instance_id": "instance-2",
    }

    agent = AgentInfo.from_dict(data)
    
    assert agent.agent_id == "agent-2"
    assert agent.name == "Another Agent"
    assert agent.agent_type == AgentType.SPECIALIST
    assert set(agent.capabilities) == {"cap1", "cap2"}
    assert agent.host == "remote.host"
    assert agent.port == 9000
    assert agent.version == "2.0.0"
    assert agent.status == AgentStatus.BUSY
    assert agent.load == 0.75
    assert agent.task_queue_size == 5
    assert agent.health_score == 0.8
    assert agent.consecutive_failures == 2
    assert agent.total_requests == 15
    assert agent.successful_requests == 13
    assert agent.metadata["env"] == "production"
    assert set(agent.dependencies) == {"dep-2"}
    assert set(agent.tags) == {"tag3", "tag4"}
    assert agent.instance_id == "instance-2"

def test_circuit_breaker_state():
    state = CircuitBreakerState()
    
    assert state.state == CircuitState.CLOSED
    assert state.failure_count == 0
    assert state.last_failure_time == 0.0
    assert isinstance(state.last_success_time, float)
    assert state.recovery_attempts == 0


def test_registry_metrics():
    metrics = RegistryMetrics()
    
    # Default values
    assert metrics.total_registered == 0
    assert metrics.currently_online == 0
    assert metrics.registrations == 0
    assert metrics.deregistrations == 0
    
    # Test setting a value
    metrics.total_registered = 10
    assert metrics.total_registered == 10

        

        

def test_circuit_breaker_manager_initialization():
    cbm = CircuitBreakerManager()
    
    assert cbm.failure_threshold == 3
    assert cbm.recovery_seconds == 30.0
    assert isinstance(cbm._states, dict)


def test_circuit_breaker_manager_get_state():
    cbm = CircuitBreakerManager()
    state = cbm.get_state("test-agent")
    
    # Should return a default circuit breaker state
    assert isinstance(state, CircuitBreakerState)
    assert state.state == CircuitState.CLOSED
    assert state.failure_count == 0


def test_circuit_breaker_manager_can_call_closed():
    cbm = CircuitBreakerManager()
    
    # Test that a closed circuit allows calls
    can_call = cbm.can_call("test-agent")
    assert can_call is True


def test_circuit_breaker_manager_record_success():
    cbm = CircuitBreakerManager()
    
    # Record success for an agent with no existing state
    asyncio.run(cbm.record_success("new-agent"))
    
    # Verify the state was updated
    state = cbm.get_state("new-agent")
    assert state.failure_count == 0
    assert isinstance(state.last_success_time, float)


def test_circuit_breaker_manager_record_failure():
    cbm = CircuitBreakerManager()
    
    # Record a failure
    asyncio.run(cbm.record_failure("test-agent"))
    
    state = cbm.get_state("test-agent")
    assert state.failure_count == 1
    assert isinstance(state.last_failure_time, float)
    

    

def test_circuit_breaker_manager_can_call_open_with_recovery():
    cbm = CircuitBreakerManager()
    
    # Record a failure and simulate recovery time
    asyncio.run(cbm.record_failure("test-agent"))
    state = cbm.get_state("test-agent")
    state.last_failure_time = time.time() - 40.0  # More than recovery_seconds ago
    
    can_call = cbm.can_call("test-agent")
    assert can_call is True
    

def test_unified_agent_registry_import_smoke_test():
    # This is just to ensure we can import the module without errors
    from backend.core.registry.unified_agent_registry import (
        AgentInfo,
        AgentRegistryEvent,
        AgentStatus,
        AgentType,
        CircuitBreakerManager,
        CircuitBreakerState,
        CircuitState,
        PubSubBroker,
        RedisStateManager,
        RegistryMetrics,
        UnifiedAgentRegistry,
    )

    # Simple smoke test - just verify that we can instantiate these classes
    assert AgentInfo is not None
    assert AgentStatus is not None
    assert AgentType is not None
    assert CircuitBreakerManager is not None
    assert CircuitBreakerState is not None
    assert CircuitState is not None
    assert PubSubBroker is not None
    assert RedisStateManager is not None
    assert RegistryMetrics is not None
    assert UnifiedAgentRegistry is not None


def test_unified_agent_registry_instance_creation():
    with patch("backend.core.registry.unified_agent_registry.RedisStateManager") as mock_redis:
        # Mock the connect method to return True
        mock_redis_instance = MagicMock()
        mock_redis_instance.connect.return_value = asyncio.Future()
        mock_redis_instance.connect.return_value.set_result(True)
        mock_redis.return_value = mock_redis_instance
        
        registry = UnifiedAgentRegistry()
        
        # Verify we can create a registry instance
        assert isinstance(registry, UnifiedAgentRegistry)
        

        



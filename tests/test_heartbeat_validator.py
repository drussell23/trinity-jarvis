# [Ouroboros] Modified by Ouroboros (op=op-01a16b90-) at 2026-10-24 01:41 UTC
# Reason: `backend/core/coding_council/trinity/heartbeat_validator.py` has no corresponding test module. CREATE `tests/test_heartb

from __future__ import annotations
import asyncio
import json
import logging
import os
import platform
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

# Import the module under test
from backend.core.coding_council.trinity.heartbeat_validator import (
    Heartbeat,
    ComponentHealth,
    HeartbeatStatus,
    HeartbeatValidator,
    acquire_shared_heartbeat_validator,
    release_shared_heartbeat_validator,
)

class _FakeOrchestrationConfig:
    """
    Mock orchestration config for testing component-specific thresholds.
    """

    class FakeProfile:
        def __init__(self, heartbeat_stale: float = 45.0, effective_dead_threshold: float = 180.0, startup_grace_period: float = 60.0):
            self.heartbeat_stale = heartbeat_stale
            self.effective_dead_threshold = effective_dead_threshold
            self.startup_grace_period = startup_grace_period

    def get_profile_by_name(self, name: str) -> FakeProfile:
        # Map component types to specific profiles for testing
        if name == "jarvis_body":
            return self.FakeProfile(heartbeat_stale=30.0, effective_dead_threshold=120.0, startup_grace_period=45.0)
        elif name == "jarvis_prime":
            return self.FakeProfile(heartbeat_stale=60.0, effective_dead_threshold=240.0, startup_grace_period=90.0)
        else:
            return self.FakeProfile()


def test_import_smoke_test():
    """Test that we can import all key classes and functions from heartbeat_validator."""
    assert HeartbeatStatus is not None
    assert ComponentHealth is not None
    assert Heartbeat is not None
    assert HeartbeatValidator is not None
    assert acquire_shared_heartbeat_validator is not None
    assert release_shared_heartbeat_validator is not None


def test_heartbeat_from_dict_to_dict_roundtrip():
    """Test that heartbeat serialization and deserialization works correctly."""
    data = {
        'component_id': 'test_component',
        'component_type': 'jarvis_body',
        'timestamp': 1234567890.0,
        'pid': 12345,
        'host': 'localhost',
        'version': '77.0',
        'status': 'running',
        'metrics': {'cpu_percent': 50.0},
    }

    heartbeat = Heartbeat.from_dict(data)
    assert heartbeat.component_id == data['component_id']
    assert heartbeat.component_type == data['component_type']
    assert heartbeat.timestamp == data['timestamp']
    assert heartbeat.pid == data['pid']
    assert heartbeat.host == data['host']
    assert heartbeat.version == data['version']
    assert heartbeat.status == data['status']
    assert heartbeat.metrics == data['metrics']

    # Test roundtrip
    serialized = heartbeat.to_dict()
    assert serialized['component_id'] == data['component_id']
    assert serialized['timestamp'] == data['timestamp']
    assert serialized['pid'] == data['pid']


def test_component_health_to_dict():
    """Test that ComponentHealth serialization works correctly."""
    health = ComponentHealth(
        component_id='test_component',
        component_type='jarvis_body',
        status=HeartbeatStatus.HEALTHY,
        last_heartbeat=1234567890.0,
        pid=12345,
        host='localhost',
        metrics={'cpu_percent': 50.0},
        health_score=0.8,
        consecutive_failures=2,
    )

    serialized = health.to_dict()
    assert serialized['component_id'] == 'test_component'
    assert serialized['component_type'] == 'jarvis_body'
    assert serialized['status'] == 'healthy'
    assert serialized['last_heartbeat'] == 1234567890.0
    assert serialized['pid'] == 12345
    assert serialized['host'] == 'localhost'
    assert serialized['metrics'] == {'cpu_percent': 50.0}
    assert serialized['health_score'] == 0.8
    assert serialized['consecutive_failures'] == 2


def test_heartbeat_validator_init():
    """Test that HeartbeatValidator initializes correctly."""
    validator = HeartbeatValidator()
    assert validator.heartbeat_dir is not None
    assert isinstance(validator._components, dict)
    assert isinstance(validator._callbacks, list)
    assert validator._monitor_task is None
    assert validator._running is False


def test_heartbeat_validator_get_stale_threshold_with_orchestration_config():
    """Test get_stale_threshold when TrinityOrchestrationConfig is available."""
    with patch('backend.core.trinity_orchestration_config.get_orchestration_config') as mock_get_config:
        mock_config = _FakeOrchestrationConfig()
        mock_get_config.return_value = mock_config

        validator = HeartbeatValidator()
        
        # Test default fallback behavior when no config is available
        stale_threshold = validator.get_stale_threshold('jarvis_body')
        assert stale_threshold == 30.0
        
        # Check cache was populated
        assert 'jarvis_body' in validator._threshold_cache
        assert validator._threshold_cache['jarvis_body']['stale'] == 30.0


def test_heartbeat_validator_get_dead_threshold_with_orchestration_config():
    """Test get_dead_threshold when TrinityOrchestrationConfig is available."""
    with patch('backend.core.trinity_orchestration_config.get_orchestration_config') as mock_get_config:
        mock_config = _FakeOrchestrationConfig()
        mock_get_config.return_value = mock_config

        validator = HeartbeatValidator()
        
        # Test default fallback behavior when no config is available
        dead_threshold = validator.get_dead_threshold('jarvis_prime')
        assert dead_threshold == 240.0
        
        # Check cache was populated
        assert 'jarvis_prime' in validator._threshold_cache
        assert validator._threshold_cache['jarvis_prime']['dead'] == 240.0


def test_heartbeat_validator_get_dead_threshold_fallback():
    """Test get_dead_threshold falls back to default values when config is unavailable."""
    with patch('backend.core.trinity_orchestration_config.get_orchestration_config') as mock_get_config:
        # Simulate ImportError
        mock_get_config.side_effect = ImportError()

        validator = HeartbeatValidator()
        
        dead_threshold = validator.get_dead_threshold('unknown_component')
        assert dead_threshold == validator.DEAD_THRESHOLD_SECONDS


def test_heartbeat_validator_record_component_startup():
    """Test record_component_startup correctly records component startup time."""
    validator = HeartbeatValidator()
    
    # Record startup for a component
    validator.record_component_startup('test_component', 'jarvis_body')
    
    assert 'test_component' in validator._component_startup_times
    assert isinstance(validator._component_startup_times['test_component'], float)


def test_heartbeat_validator_is_in_startup_grace_period():
    """Test is_in_startup_grace_period correctly handles grace periods."""
    # Test within global startup period (default 120 seconds)
    validator = HeartbeatValidator()
    
    # Simulate a component started just now
    validator._component_startup_times['test_component'] = time.time() - 50.0
    
    result = validator.is_in_startup_grace_period('test_component', 'jarvis_body')
    assert result is True




def test_heartbeat_validator_is_not_in_global_startups_grace_period():
    """Test that components outside global startup grace period are handled correctly."""
    # Create a validator with long global grace time (300 seconds)
    validator = HeartbeatValidator()
    validator._global_startup_time = time.time() - 350.0  # More than 300 sec ago
    validator._global_startup_grace_seconds = 300.0
    
    result = validator.is_in_startup_grace_period('test_component', 'jarvis_body')
    assert result is False




def test_shared_validator_singleton():
    """Test that shared validator instance returns same object for same heartbeat directory."""
    # Get first instance
    validator1 = asyncio.run(acquire_shared_heartbeat_validator())
    
    # Get second instance with same directory
    validator2 = asyncio.run(acquire_shared_heartbeat_validator())
    
    assert validator1 is validator2  # Should be the same object
    
    # Release both references
    asyncio.run(release_shared_heartbeat_validator(validator1))
    asyncio.run(release_shared_heartbeat_validator(validator2))

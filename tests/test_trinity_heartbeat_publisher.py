# [Ouroboros] Modified by Ouroboros (op=op-01a16994-) at 2026-10-23 16:26 UTC
# Reason: `backend/core/trinity_heartbeat_publisher.py` has no corresponding test module. CREATE `tests/test_trinity_heartbeat_pub

from __future__ import annotations
from unittest.mock import MagicMock, patch, AsyncMock
import asyncio
import pytest
from backend.core.trinity_heartbeat_publisher import (
    ComponentStatus,
    HeartbeatConfig,
    HeartbeatMetricsCollector,
    HeartbeatPublisher,
    HeartbeatSubscriber,
    TrinityIPCBus,
    ComponentType,
)


class _FakeIPCBus:
    def __init__(self):
        self.published_heartbeats = []
        self.read_heartbeat_calls = []

    async def publish_heartbeat(self, component, status, pid, metrics, dependencies_ready):
        self.published_heartbeats.append({
            'component': component,
            'status': status,
            'pid': pid,
            'metrics': metrics,
            'dependencies_ready': dependencies_ready,
        })

    async def read_heartbeat(self, component, max_age_seconds):
        self.read_heartbeat_calls.append((component, max_age_seconds))
        return None  # Simulate offline


@pytest.mark.asyncio
async def test_heartbeat_publisher_smoke_test():
    """Smoke test: HeartbeatPublisher can be instantiated and started."""
    publisher = HeartbeatPublisher(component_type=ComponentType.JARVIS_BODY)
    assert publisher.component_type == ComponentType.JARVIS_BODY
    assert publisher.status == ComponentStatus.STARTING
    assert not publisher.is_running


@pytest.mark.asyncio
async def test_heartbeat_publisher_start_stop():
    """Test start and stop functionality."""
    publisher = HeartbeatPublisher(component_type=ComponentType.JARVIS_BODY)
    
    with patch('backend.core.trinity_heartbeat_publisher.get_trinity_ipc_bus', return_value=AsyncMock()):
        await publisher.start()
        assert publisher.is_running
        
        # Stop it
        await publisher.stop()
        assert not publisher.is_running


@pytest.mark.asyncio
async def test_heartbeat_publisher_status_management():
    """Test status management and transitions."""
    publisher = HeartbeatPublisher(component_type=ComponentType.JARVIS_BODY)
    
    # Check initial state
    assert publisher.status == ComponentStatus.STARTING
    
    # Set status manually
    publisher.set_status(ComponentStatus.READY)
    assert publisher.status == ComponentStatus.READY
    
    # Set to same status - should not trigger callback
    with patch.object(publisher, '_status_callbacks', []):
        publisher.set_status(ComponentStatus.READY)
    
    # Test setting different status
    publisher.set_status(ComponentStatus.DEGRADED)
    assert publisher.status == ComponentStatus.DEGRADED


@pytest.mark.asyncio
async def test_heartbeat_publisher_metrics():
    """Test metrics collection and publishing."""
    publisher = HeartbeatPublisher(component_type=ComponentType.JARVIS_BODY)
    
    # Add custom metric
    publisher.metrics.set_metric('test_metric', 42)
    
    # Increment counter
    publisher.metrics.increment_counter('request_count')
    assert publisher.metrics.get_counter('request_count') == 1
    
    # Test collect method
    collected = publisher.metrics.collect()
    assert 'uptime_seconds' in collected
    assert collected['test_metric'] == 42
    assert collected['counters']['request_count'] == 1


@pytest.mark.asyncio
async def test_heartbeat_publisher_dependencies():
    """Test dependency management."""
    publisher = HeartbeatPublisher(component_type=ComponentType.JARVIS_BODY)
    
    # Test adding dependencies
    publisher.add_dependency(ComponentType.JARVIS_PRIME)
    assert ComponentType.JARVIS_PRIME in publisher._dependencies
    
    # Test removing dependency
    publisher.remove_dependency(ComponentType.JARVIS_PRIME)
    assert ComponentType.JARVIS_PRIME not in publisher._dependencies
    
    # Test setting dependency ready state
    publisher.set_dependency_ready(ComponentType.JARVIS_PRIME, True)
    assert publisher._dependencies_ready[ComponentType.JARVIS_PRIME.value] is True


@pytest.mark.asyncio
async def test_heartbeat_publisher_auto_status_detection():
    """Test automatic status detection logic."""
    
    # Test in warmup period
    with patch('time.time', return_value=0.0):
        publisher = HeartbeatPublisher(component_type=ComponentType.JARVIS_BODY)
        publisher._config.warmup_seconds = 5.0
        
        # Should still be starting during warmup
        publisher._auto_detect_status()
        assert publisher.status == ComponentStatus.STARTING
        
        # Test after warmup period
        with patch('time.time', return_value=10.0):
            publisher._auto_detect_status()
            assert publisher.status == ComponentStatus.READY
    
    # Test with dependencies that are not ready
    with patch('time.time', return_value=10.0):
        publisher = HeartbeatPublisher(component_type=ComponentType.JARVIS_BODY)
        publisher.add_dependency(ComponentType.JARVIS_PRIME)
        publisher._config.warmup_seconds = 0.0
        
        # Initially not ready due to dependency
        publisher._auto_detect_status()
        assert publisher.status == ComponentStatus.STARTING
        
        # Set dependency as ready
        publisher.set_dependency_ready(ComponentType.JARVIS_PRIME, True)
        publisher._auto_detect_status()
        assert publisher.status == ComponentStatus.READY


@pytest.mark.asyncio
async def test_heartbeat_publisher_publish_heartbeat():
    """Test heartbeat publishing logic."""
    publisher = HeartbeatPublisher(component_type=ComponentType.JARVIS_BODY)
    
    # Mock IPC bus
    mock_ipc_bus = _FakeIPCBus()
    publisher._ipc_bus = mock_ipc_bus
    
    # Test publishing
    await publisher._publish_heartbeat()
    
    assert len(mock_ipc_bus.published_heartbeats) == 1
    heartbeat = mock_ipc_bus.published_heartbeats[0]
    assert heartbeat['component'] == ComponentType.JARVIS_BODY
    assert heartbeat['status'] == ComponentStatus.STARTING


@pytest.mark.asyncio
async def test_heartbeat_subscriber_smoke_test():
    """Smoke test: HeartbeatSubscriber can be instantiated."""
    subscriber = HeartbeatSubscriber()
    assert subscriber is not None


@pytest.mark.asyncio
async def test_heartbeat_subscriber_callbacks():
    """Test status change callbacks."""
    subscriber = HeartbeatSubscriber()
    
    # Register callback
    mock_callback = MagicMock()
    subscriber.on_status_change(ComponentType.JARVIS_BODY, mock_callback)
    
    # Register any change callback
    mock_any_change_callback = MagicMock()
    subscriber.on_any_change(mock_any_change_callback)
    
    assert len(subscriber._status_callbacks[ComponentType.JARVIS_BODY]) == 1
    assert len(subscriber._any_change_callbacks) == 1

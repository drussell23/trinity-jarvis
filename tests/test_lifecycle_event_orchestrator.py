# [Ouroboros] Modified by Ouroboros (op=op-01a16832-) at 2026-10-23 10:01 UTC
# Reason: `backend/core/lifecycle_event_orchestrator.py` has no corresponding test module. CREATE `tests/test_lifecycle_event_orch

import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock, patch

# Import the module we're testing
from backend.core.lifecycle_event_orchestrator import (
    ComponentDefinition,
    ComponentState,
    ComponentStatus,
    EventPriority,
    HealthCheckStrategy,
    LifecycleConfig,
    LifecycleEvent,
    LifecycleEventOrchestrator,
    LifecycleEventPublisher,
    ResilientHealthChecker,
    DependencyValidator,
    BackoffState,
    get_lifecycle_orchestrator,
    shutdown_lifecycle_orchestrator,
    publish_lifecycle_event,
    register_component_for_monitoring,
)


class TestLifecycleConfig:
    def test_default_values(self):
        # Test that default values are set correctly
        assert LifecycleConfig.INITIAL_RETRY_DELAY_MS == 500
        assert LifecycleConfig.MAX_RETRY_DELAY_MS == 30000
        assert LifecycleConfig.BACKOFF_MULTIPLIER == 2.0
        assert LifecycleConfig.MAX_RETRIES_BEFORE_UNHEALTHY == 5
        assert LifecycleConfig.JITTER_FACTOR == 0.1
        assert LifecycleConfig.HEALTH_CHECK_INTERVAL_MS == 5000
        assert LifecycleConfig.HEALTH_CHECK_TIMEOUT_MS == 10000
        assert LifecycleConfig.CONSECUTIVE_HEALTHY_FOR_RECOVERY == 3
        assert LifecycleConfig.DEPENDENCY_WAIT_TIMEOUT_MS == 60000
        assert LifecycleConfig.DEPENDENCY_POLL_INTERVAL_MS == 500
        assert LifecycleConfig.PUBLISH_TIMEOUT_MS == 5000
        assert LifecycleConfig.ENABLE_EVENT_PERSISTENCE is True


class TestComponentDefinition:
    def test_hash(self):
        # Test that ComponentDefinition has a proper __hash__ method
        comp1 = ComponentDefinition(name="test")
        comp2 = ComponentDefinition(name="test")
        assert hash(comp1) == hash(comp2)


class TestComponentStatus:
    def test_is_ready_property(self):
        # Test is_ready property
        status = ComponentStatus(name="test", state=ComponentState.READY)
        assert status.is_ready is True

        status.state = ComponentState.STARTING
        assert status.is_ready is False

    def test_is_healthy_property(self):
        # Test is_healthy property
        status = ComponentStatus(name="test", state=ComponentState.READY)
        assert status.is_healthy is True

        status.state = ComponentState.UNHEALTHY
        assert status.is_healthy is False

    def test_startup_duration_ms(self):
        # Test startup_duration_ms property
        import datetime
        start_time = datetime.datetime.now()
        ready_time = start_time + datetime.timedelta(seconds=5)
        
        status = ComponentStatus(name="test")
        status.started_at = start_time
        status.ready_at = ready_time
        
        duration = status.startup_duration_ms
        assert duration == 5000.0

        # Test with no times set
        status.started_at = None
        status.ready_at = None
        assert status.startup_duration_ms is None


class TestLifecycleEvent:
    def test_to_dict(self):
        # Test to_dict method
        event = LifecycleEvent(
            event_type="test.event",
            component="test_component",
            state=ComponentState.READY,
            priority=EventPriority.HIGH,
            payload={"key": "value"},
            correlation_id="test-correlation"
        )

        event_dict = event.to_dict()
        assert event_dict["event_type"] == "test.event"
        assert event_dict["component"] == "test_component"
        assert event_dict["state"] == "ready"
        assert event_dict["priority"] == 1
        assert event_dict["payload"] == {"key": "value"}
        assert event_dict["correlation_id"] == "test-correlation"


class TestBackoffState:
    def test_next_delay(self):
        # Test next_delay method with default values
        backoff = BackoffState()
        delay1 = backoff.next_delay()
        assert delay1 >= 500.0  # Should be at least initial delay

        delay2 = backoff.next_delay()
        assert delay2 > delay1  # Should increase with each call

    def test_reset(self):
        # Test reset method
        backoff = BackoffState()
        backoff.next_delay()  # Advance the state
        backoff.reset()
        assert backoff.current_delay_ms == 500.0
        assert backoff.retry_count == 0


class TestLifecycleEventPublisher:
    async def test_start_stop(self):
        # Test start and stop methods
        publisher = LifecycleEventPublisher()
        await publisher.start()
        assert publisher._running is True
        
        await publisher.stop()
        assert publisher._running is False

    @patch("backend.core.trinity_event_bus.get_trinity_event_bus")
    async def test_start_with_event_bus(self, mock_get_bus):
        # Test start with event bus available
        mock_bus = AsyncMock()
        mock_get_bus.return_value = mock_bus
        
        publisher = LifecycleEventPublisher()
        await publisher.start()
        
        assert publisher._running is True
        assert publisher._event_bus == mock_bus

    async def test_publish(self):
        # Test publish method
        publisher = LifecycleEventPublisher()
        await publisher.start()
        
        # Mock the queue to capture events
        with patch.object(publisher, '_event_queue') as mock_queue:
            mock_queue.put = AsyncMock()
            
            await publisher.publish(
                event_type="test.event",
                component="test_component",
                state=ComponentState.READY
            )
            
            # Check that put was called
            mock_queue.put.assert_called_once()
            
        await publisher.stop()


class TestResilientHealthChecker:
    async def test_start_stop(self):
        # Test start and stop methods
        checker = ResilientHealthChecker()
        await checker.start()
        assert checker._running is True
        
        await checker.stop()
        assert checker._running is False

    async def test_get_component_status(self):
        # Test get_component_status method
        checker = ResilientHealthChecker()
        status = checker.get_component_status("nonexistent")
        assert status is None

    async def test_get_all_statuses(self):
        # Test get_all_statuses method
        checker = ResilientHealthChecker()
        statuses = checker.get_all_statuses()
        assert isinstance(statuses, dict)


class TestDependencyValidator:
    def test_register_component(self):
        # Test register_component method
        validator = DependencyValidator(ResilientHealthChecker())
        comp = ComponentDefinition(name="test")
        validator.register_component(comp)
        
        # Should not raise an exception
        assert True

    def test_get_startup_order(self):
        # Test get_startup_order method
        validator = DependencyValidator(ResilientHealthChecker())
        order = validator.get_startup_order()
        assert isinstance(order, list)

    def test_mark_ready(self):
        # Test mark_ready method
        validator = DependencyValidator(ResilientHealthChecker())
        validator.mark_ready("test")
        
        # Should not raise an exception
        assert True

    def test_mark_not_ready(self):
        # Test mark_not_ready method
        validator = DependencyValidator(ResilientHealthChecker())
        validator.mark_not_ready("test")
        
        # Should not raise an exception
        assert True

    def test_get_ready_components(self):
        # Test get_ready_components method
        validator = DependencyValidator(ResilientHealthChecker())
        ready = validator.get_ready_components()
        assert isinstance(ready, set)

    def test_get_dependency_graph(self):
        # Test get_dependency_graph method
        validator = DependencyValidator(ResilientHealthChecker())
        graph = validator.get_dependency_graph()
        assert isinstance(graph, dict)


class TestLifecycleEventOrchestrator:

    async def test_shutdown_lifecycle_orchestrator(self):
        # Test shutdown_lifecycle_orchestrator function
        await shutdown_lifecycle_orchestrator()
        
        # Should not raise an exception
        assert True





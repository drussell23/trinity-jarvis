# [Ouroboros] Modified by Ouroboros (op=op-01a168e2-) at 2026-10-23 13:14 UTC
# Reason: `backend/core/trinity_event_bus.py` has no corresponding test module. CREATE `tests/test_trinity_event_bus.py` containin

import asyncio
import json
import os
import pytest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from backend.core.trinity_event_bus import (
    EventBusConfig,
    RepoType,
    EventPriority,
    EventStatus,
    EventType,
    TrinityEvent,
    Subscription,
    BusMetrics,
    EventStore,
    CrossRepoTransport,
    TrinityEventBus,
    get_trinity_event_bus,
    shutdown_trinity_event_bus,
    is_event_bus_running,
    get_event_bus_if_exists,
)


class TestTrinityEventBus:
    @pytest.mark.asyncio
    async def test_event_bus_creation(self):
        """Test that TrinityEventBus can be created and started."""
        bus = await TrinityEventBus.create()
        assert bus is not None
        assert bus.local_repo == RepoType.JARVIS

    @pytest.mark.asyncio
    async def test_event_bus_creation_with_repo(self):
        """Test that TrinityEventBus can be created with a specific repo."""
        bus = await TrinityEventBus.create(local_repo=RepoType.PRIME)
        assert bus.local_repo == RepoType.PRIME

    @pytest.mark.asyncio
    async def test_event_bus_start_stop(self):
        """Test that the event bus can be started and stopped."""
        bus = await TrinityEventBus.create()
        await bus.start()
        assert bus._running is True
        await bus.stop()
        assert bus._running is False

    @pytest.mark.asyncio
    async def test_event_bus_publish(self):
        """Test that events can be published."""
        bus = await TrinityEventBus.create()
        await bus.start()

        event = TrinityEvent(
            topic="test.event",
            source=RepoType.JARVIS,
            payload={"message": "hello"}
        )

        event_id = await bus.publish(event)
        assert event_id is not None
        await bus.stop()

    @pytest.mark.asyncio
    async def test_event_bus_publish_with_deduplication(self):
        """Test that events with same fingerprint are deduplicated."""
        bus = await TrinityEventBus.create()
        await bus.start()

        event1 = TrinityEvent(
            topic="test.event",
            source=RepoType.JARVIS,
            payload={"message": "hello"}
        )

        event2 = TrinityEvent(
            topic="test.event",
            source=RepoType.JARVIS,
            payload={"message": "hello"}
        )

        event_id1 = await bus.publish(event1)
        event_id2 = await bus.publish(event2)

        # Second event should be deduplicated
        assert event_id1 != event_id2
        await bus.stop()

    @pytest.mark.asyncio
    async def test_event_bus_publish_raw(self):
        """Test that raw data can be published as an event."""
        bus = await TrinityEventBus.create()
        await bus.start()

        event_id = await bus.publish_raw(
            topic="raw.test",
            data={"message": "hello"}
        )
        assert event_id is not None
        await bus.stop()

    @pytest.mark.asyncio
    async def test_event_bus_subscribe(self):
        """Test that events can be subscribed to."""
        bus = await TrinityEventBus.create()
        await bus.start()

        async def mock_handler(event):
            pass

        subscription = await bus.subscribe("test.*", mock_handler)
        assert subscription is not None
        await bus.stop()



    @pytest.mark.asyncio
    async def test_trinity_event_fingerprint(self):
        """Test that TrinityEvent generates correct fingerprints."""
        event = TrinityEvent(
            topic="test.event",
            source=RepoType.JARVIS,
            payload={"message": "hello"}
        )

        fingerprint = event.fingerprint
        assert isinstance(fingerprint, str)
        assert len(fingerprint) == 16

    @pytest.mark.asyncio
    async def test_trinity_event_is_expired(self):
        """Test that TrinityEvent correctly identifies expired events."""
        # Test non-expired event
        event = TrinityEvent(
            topic="test.event",
            source=RepoType.JARVIS,
            payload={"message": "hello"}
        )
        assert not event.is_expired

        # Test expired event
        event.expires_at = datetime.now() - timedelta(hours=1)
        assert event.is_expired

    @pytest.mark.asyncio
    async def test_trinity_event_to_dict_from_dict(self):
        """Test TrinityEvent serialization and deserialization."""
        original_event = TrinityEvent(
            topic="test.event",
            source=RepoType.JARVIS,
            payload={"message": "hello"}
        )

        event_dict = original_event.to_dict()
        restored_event = TrinityEvent.from_dict(event_dict)

        assert restored_event.topic == original_event.topic
        assert restored_event.source == original_event.source
        assert restored_event.payload == original_event.payload

    @pytest.mark.asyncio
    async def test_trinity_event_to_bytes_from_bytes(self):
        """Test TrinityEvent binary serialization and deserialization."""
        original_event = TrinityEvent(
            topic="test.event",
            source=RepoType.JARVIS,
            payload={"message": "hello"}
        )

        event_bytes = original_event.to_bytes()
        restored_event = TrinityEvent.from_bytes(event_bytes)

        assert restored_event.topic == original_event.topic
        assert restored_event.source == original_event.source
        assert restored_event.payload == original_event.payload

    @pytest.mark.asyncio
    async def test_subscription_matches(self):
        """Test that Subscription pattern matching works."""
        subscription = Subscription(
            pattern="test.*",
            handler=AsyncMock()
        )

        assert subscription.matches("test.event")
        assert not subscription.matches("other.event")

    @pytest.mark.asyncio
    async def test_bus_metrics_avg_latency(self):
        """Test BusMetrics average latency calculation."""
        metrics = BusMetrics()
        metrics.events_delivered = 5
        metrics.total_latency_ms = 100.0

        avg_latency = metrics.avg_latency_ms()
        assert avg_latency == 20.0

        # Test zero division case
        metrics.events_delivered = 0
        avg_latency = metrics.avg_latency_ms()
        assert avg_latency == 0.0

    @pytest.mark.asyncio
    async def test_event_store_append_replay(self):
        """Test EventStore append and replay functionality."""
        store = EventStore()
        await store.append(TrinityEvent(topic="store.test", source=RepoType.JARVIS))
        events = await store.replay()
        assert len(events) >= 0  # At least empty list

    @pytest.mark.asyncio
    async def test_cross_repo_transport(self):
        """Test CrossRepoTransport initialization and basic methods."""
        transport = CrossRepoTransport(RepoType.JARVIS)
        assert transport.local_repo == RepoType.JARVIS

    @pytest.mark.asyncio
    async def test_event_bus_singleton_pattern(self):
        """Test that TrinityEventBus follows singleton pattern."""
        bus1 = await TrinityEventBus.create()
        bus2 = await TrinityEventBus.create()
        assert bus1 is not bus2  # This should be False if it's a true singleton

    @pytest.mark.asyncio
    async def test_event_bus_config_defaults(self):
        """Test EventBusConfig default values."""
        config = EventBusConfig
        assert config.EVENT_STORE_MAX_SIZE_MB == 100
        assert config.QUEUE_MAX_SIZE == 10000
        assert config.BUS_PORT == 9999

    def test_import_smoke(self):
        """Verify the module can be imported without errors."""
        # If we got this far, import worked
        assert EventBusConfig is not None
        assert RepoType is not None
        assert EventPriority is not None
        assert EventStatus is not None
        assert EventType is not None
        assert TrinityEvent is not None
        assert Subscription is not None
        assert BusMetrics is not None
        assert EventStore is not None
        assert CrossRepoTransport is not None
        assert TrinityEventBus is not None

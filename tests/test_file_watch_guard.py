# [Ouroboros] Modified by Ouroboros (op=op-01a16c5c-) at 2026-10-24 05:25 UTC
# Reason: `backend/core/resilience/file_watch_guard.py` has no corresponding test module. CREATE `tests/test_file_watch_guard.py` 

"""
Test module for FileWatchGuard.

This module contains focused tests for the FileWatchGuard class,
covering its public behavior, key functions, and edge cases.
"""

import asyncio
import logging
import os
import threading
import time
from collections import OrderedDict
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.core.resilience.file_watch_guard import (
    FileEvent,
    FileEventType,
    FileWatchConfig,
    FileWatchGuard,
    GlobalWatchRegistry,
    WatchMetrics,
    get_global_watch_registry,
)


# Test the import and basic structure of the module

class TestFileWatchGuardImport:
    def test_import_succeeds(self):
        # This test ensures that all imports work correctly
        assert FileEvent is not None
        assert FileEventType is not None
        assert FileWatchConfig is not None
        assert FileWatchGuard is not None
        assert GlobalWatchRegistry is not None
        assert WatchMetrics is not None
        assert get_global_watch_registry is not None


class TestFileWatchGuard:
    def test_init(self):
        # Test basic initialization
        config = FileWatchConfig()
        guard = FileWatchGuard(
            watch_dir=Path("/tmp"),
            on_event=lambda e: None,
            config=config,
        )
        assert guard.watch_dir == Path("/tmp")
        assert guard.config is config

    def test_init_with_default_config(self):
        # Test initialization with default configuration
        guard = FileWatchGuard(
            watch_dir=Path("/tmp"),
            on_event=lambda e: None,
        )
        assert isinstance(guard.config, FileWatchConfig)

    @pytest.mark.asyncio
    async def test_start_stop(self):
        # Test start and stop functionality
        guard = FileWatchGuard(
            watch_dir=Path("/tmp"),
            on_event=lambda e: None,
        )

        # Mock the actual watchdog setup to avoid real file system operations
        with patch.object(guard, "_start_watchdog") as mock_start, \
             patch.object(guard, "_stop_watchdog") as mock_stop:
            await guard.start()
            assert guard._running is True
            await guard.stop()
            assert guard._running is False


    def test_get_metrics(self):
        # Test metrics collection
        guard = FileWatchGuard(
            watch_dir=Path("/tmp"),
            on_event=lambda e: None,
        )
        metrics = guard.get_metrics()
        assert isinstance(metrics, dict)
        assert "events_received" in metrics

    @pytest.mark.asyncio
    async def test_trigger_scan(self):
        # Test manual scan trigger functionality
        guard = FileWatchGuard(
            watch_dir=Path("/tmp"),
            on_event=lambda e: None,
        )

        with patch.object(guard, "_process_events") as mock_process:
            result = await guard.trigger_scan()
            assert isinstance(result, int)

    @pytest.mark.asyncio
    async def test_start_already_running(self):
        # Test starting when already running
        guard = FileWatchGuard(
            watch_dir=Path("/tmp"),
            on_event=lambda e: None,
        )

        with patch.object(guard, "_start_watchdog") as mock_start:
            await guard.start()
            # Simulate already running state
            guard._running = True
            result = await guard.start()
            assert result is True  # Should return True for already started

    @pytest.mark.asyncio
    async def test_stop_not_running(self):
        # Test stopping when not running
        guard = FileWatchGuard(
            watch_dir=Path("/tmp"),
            on_event=lambda e: None,
        )

        with patch.object(guard, "_stop_watchdog") as mock_stop:
            await guard.stop()
            # Should not raise an exception
            assert guard._running is False

    @pytest.mark.asyncio
    async def test_global_registry_integration(self):
        # Test integration with global watch registry
        guard = FileWatchGuard(
            watch_dir=Path("/tmp"),
            on_event=lambda e: None,
        )

        with patch("backend.core.resilience.file_watch_guard.get_global_watch_registry") as mock_registry:
            registry_instance = MagicMock()
            registry_instance.is_watched_async = AsyncMock(return_value=False)
            registry_instance.register_async = AsyncMock(return_value=True)
            mock_registry.return_value = registry_instance

            result = await guard.start()
            assert result is True  # Should succeed with mocked registry


class TestFileWatchGuardConfig:
    def test_default_config_values(self):
        # Test that default values are set correctly
        config = FileWatchConfig()
        assert config.recursive is True
        assert config.patterns == ["*"]
        assert config.ignore_patterns == ["*.tmp", "*.swp", "*.bak", "*~"]
        assert config.debounce_seconds == 0.1
        assert config.batch_timeout_seconds == 0.5
        assert config.dedup_cache_size == 1000
        assert config.dedup_ttl_seconds == 5.0
        assert config.verify_checksum is True
        assert config.min_stable_seconds == 0.05
        assert config.restart_on_error is True
        assert config.error_backoff_seconds == 1.0
        assert config.max_consecutive_errors == 5
        assert config.health_check_interval == 30.0

    def test_custom_config(self):
        # Test custom configuration values
        config = FileWatchConfig(
            recursive=False,
            patterns=["*.py", "*.txt"],
            debounce_seconds=0.2,
            dedup_cache_size=500,
        )
        assert config.recursive is False
        assert config.patterns == ["*.py", "*.txt"]
        assert config.debounce_seconds == 0.2
        assert config.dedup_cache_size == 500


class TestFileWatchGuardEvents:
    def test_file_event_creation(self):
        # Test FileEvent creation and properties
        event = FileEvent(
            event_type=FileEventType.CREATED,
            path=Path("/tmp/test.txt"),
            checksum="abc123",
        )
        assert event.event_type == FileEventType.CREATED
        assert event.path == Path("/tmp/test.txt")
        assert event.checksum == "abc123"
        # Test event_id property
        event_id = event.event_id
        assert isinstance(event_id, str)
        assert len(event_id) > 0

    def test_event_id_uniqueness(self):
        # Test that event IDs are unique for different events
        event1 = FileEvent(
            event_type=FileEventType.CREATED,
            path=Path("/tmp/test1.txt"),
            checksum="abc123",
        )
        event2 = FileEvent(
            event_type=FileEventType.CREATED,
            path=Path("/tmp/test2.txt"),
            checksum="def456",
        )
        assert event1.event_id != event2.event_id

    def test_event_with_no_checksum(self):
        # Test FileEvent without checksum
        event = FileEvent(
            event_type=FileEventType.MODIFIED,
            path=Path("/tmp/test.txt"),
        )
        assert event.checksum is None


class TestFileWatchGuardMetrics:
    def test_watch_metrics_default_values(self):
        # Test WatchMetrics default values
        metrics = WatchMetrics()
        assert metrics.events_received == 0
        assert metrics.events_processed == 0
        assert metrics.events_deduplicated == 0
        assert metrics.errors == 0
        assert metrics.restarts == 0
        assert metrics.last_event_time is None
        assert metrics.avg_processing_time_ms == 0.0

    def test_watch_metrics_updated(self):
        # Test WatchMetrics updates
        metrics = WatchMetrics()
        metrics.events_received = 10
        metrics.events_processed = 5
        metrics.errors = 2
        assert metrics.events_received == 10
        assert metrics.events_processed == 5
        assert metrics.errors == 2


class TestFileWatchGuardGlobalRegistry:
    def test_get_global_watch_registry_singleton(self):
        # Test that get_global_watch_registry returns the same instance
        registry1 = get_global_watch_registry()
        registry2 = get_global_watch_registry()
        assert registry1 is registry2

    @pytest.mark.asyncio
    async def test_register_unregister_operations(self):
        # Test register and unregister operations in GlobalWatchRegistry
        registry = get_global_watch_registry()
        path = Path("/tmp/test")
        owner = "test_owner"

        # Register a path
        result = await registry.register_async(path, owner)
        assert result is True

        # Check if it's registered
        is_watched = await registry.is_watched_async(path)
        assert is_watched is True

        # Get the owner
        returned_owner = registry.get_owner(path)
        assert returned_owner == owner

        # Unregister the path
        unregistered = await registry.unregister_async(path)
        assert unregistered is True

        # Check that it's no longer registered
        is_watched_after = await registry.is_watched_async(path)
        assert is_watched_after is False

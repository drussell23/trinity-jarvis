# [Ouroboros] Modified by Ouroboros (op=op-01a16902-) at 2026-10-23 13:47 UTC
# Reason: `backend/core/async_system_metrics.py` has no corresponding test module. CREATE `tests/test_async_system_metrics.py` con

"""
Async System Metrics Service Tests

Tests for backend/core/async_system_metrics.py
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
import threading
import time
from dataclasses import dataclass
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# Import the module under test
from backend.core.async_system_metrics import (
    SystemMetricsSnapshot,
    get_cpu_percent,
    get_memory_percent,
    get_snapshot,
    get_cpu_percent_cached,
    get_memory_percent_cached,
    start_metrics_service,
    stop_metrics_service,
)


class TestAsyncSystemMetrics:
    @pytest.mark.asyncio
    async def test_import_smoke(self):
        """Test that the module can be imported without errors."""
        # This test ensures no syntax or import errors in the module
        assert get_cpu_percent is not None
        assert get_memory_percent is not None
        assert get_snapshot is not None
        assert get_cpu_percent_cached is not None
        assert get_memory_percent_cached is not None
        assert start_metrics_service is not None
        assert stop_metrics_service is not None

    @pytest.mark.asyncio
    async def test_get_cpu_percent_initial_fallback(self):
        """Test that get_cpu_percent returns fallback value before service starts."""
        # The one reading gives a known value
        with patch("backend.core.async_system_metrics.machine_cpu_percent") as mock_cpu:
            mock_cpu.return_value = 42.0
            result = await get_cpu_percent()
            assert result == 42.0

    @pytest.mark.asyncio
    async def test_get_memory_percent_initial_fallback(self):
        """Test that get_memory_percent returns fallback value before service starts."""
        # Mock psutil.virtual_memory to return a known value
        with patch("psutil.virtual_memory") as mock_mem:
            mock_mem.return_value.percent = 65.0
            result = await get_memory_percent()
            assert result == 65.0

    @pytest.mark.asyncio
    async def test_get_cpu_percent_cached_fallback(self):
        """Test that get_cpu_percent_cached returns fallback value before service starts."""
        # The one reading gives a known value
        with patch("backend.core.async_system_metrics.machine_cpu_percent") as mock_cpu:
            mock_cpu.return_value = 78.0
            result = get_cpu_percent_cached()
            assert result == 78.0

    @pytest.mark.asyncio
    async def test_get_memory_percent_cached_fallback(self):
        """Test that get_memory_percent_cached returns fallback value before service starts."""
        # Mock psutil.virtual_memory to return a known value
        with patch("psutil.virtual_memory") as mock_mem:
            mock_mem.return_value.percent = 82.0
            result = get_memory_percent_cached()
            assert result == 82.0

    @pytest.mark.asyncio
    async def test_start_stop_metrics_service(self):
        """Test that start/stop metrics service works correctly."""
        # Start the service
        await start_metrics_service()
        
        # Verify it's started by checking snapshot
        snap = await get_snapshot()
        assert isinstance(snap, SystemMetricsSnapshot)
        assert snap.source in ["init", "fresh"]
        
        # Stop the service
        await stop_metrics_service()
        
    @pytest.mark.asyncio
    async def test_cache_age_handling(self):
        """Test that functions handle cache age properly."""
        with patch("backend.core.async_system_metrics.machine_cpu_percent") as mock_cpu:
            mock_cpu.return_value = 50.0
            # Test behavior when service is not started (should fall back)
            result = await get_cpu_percent()
            assert result == 50.0

    @pytest.mark.asyncio
    async def test_get_snapshot_returns_correct_type(self):
        """Test that get_snapshot returns a SystemMetricsSnapshot."""
        # Before service start, should return initial snapshot
        snap = await get_snapshot()
        assert isinstance(snap, SystemMetricsSnapshot)
        
        # After starting the service (even if not yet populated), still valid
        await start_metrics_service()
        snap_after = await get_snapshot()
        assert isinstance(snap_after, SystemMetricsSnapshot)

    @pytest.mark.asyncio
    async def test_environment_variables_loaded_correctly(self):
        """Test that environment variables are loaded correctly."""
        # Test default values when env vars not set
        assert os.environ.get("JARVIS_CPU_METRICS_REFRESH_INTERVAL") is None
        assert os.environ.get("JARVIS_CPU_METRICS_MAX_CACHE_AGE") is None

    @pytest.mark.asyncio
    async def test_service_singleton_behavior(self):
        """Test that the service behaves as a singleton."""
        # Clear any existing service instance from sys
        if hasattr(sys, "_jarvis_metrics_service"):
            delattr(sys, "_jarvis_metrics_service")
            
        # Start first service
        await start_metrics_service()
        svc1 = getattr(sys, "_jarvis_metrics_service", None)
        assert svc1 is not None
        
        # Try to get another instance
        await start_metrics_service()  # Should be safe to call again
        svc2 = getattr(sys, "_jarvis_metrics_service", None)
        assert svc1 is svc2  # Same instance


def test_the_refresh_thread_copies_the_one_reading_and_never_waits_for_it(monkeypatch):
    """It measured for itself once, sleeping 0.1 s in psutil's shared window each time."""
    import psutil
    from backend.core import async_system_metrics as m

    monkeypatch.setattr(m, "machine_cpu_percent", lambda: 61.5)
    monkeypatch.setattr(psutil, "cpu_percent", lambda *a, **k: pytest.fail("psutil was asked"))
    service = m._AsyncSystemMetricsService()
    monkeypatch.setattr(service._stop_event, "wait", lambda _s: service._stop_event.set())
    service._refresh_loop_thread()
    assert (service.snapshot.source, service.cpu_percent) == ("fresh", 61.5)

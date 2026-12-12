# [Ouroboros] Modified by Ouroboros (op=op-01a16aad-) at 2026-10-23 21:34 UTC
# Reason: `backend/core/ouroboros/telemetry/loop_sink.py` has no corresponding test module. CREATE `tests/test_loop_sink.py` conta

from __future__ import annotations
import asyncio
import logging
import os
from collections import deque
from contextlib import contextmanager, asynccontextmanager
from dataclasses import dataclass
from typing import List, Optional
import backend.core.ouroboros.telemetry.loop_sink as ls

class _FakeLogger:
    """Records log calls; returns a scripted result."""

    def __init__(self, result=None):
        self.calls: List[tuple] = []
        self._result = result

    def log(self, level, msg, *args):
        self.calls.append((level, msg, args))
        return self._result

    def info(self, msg, *args):
        self.calls.append((logging.INFO, msg, args))
        return self._result

    def warning(self, msg, *args):
        self.calls.append((logging.WARNING, msg, args))
        return self._result

class _FakeTime:
    """Records time calls; returns a scripted result."""

    def __init__(self, monotonic_result=0.0, thread_time_result=None):
        self.monotonic_calls: List[tuple] = []
        self.thread_time_calls: List[tuple] = []
        self._monotonic_result = monotonic_result
        self._thread_time_result = thread_time_result

    def monotonic(self):
        self.monotonic_calls.append(())
        return self._monotonic_result

    def thread_time(self):
        self.thread_time_calls.append(())
        if self._thread_time_result is None:
            raise Exception("Not implemented")
        return self._thread_time_result

def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)

def test_import_smoke_test():
    # Smoke test: ensure the module can be imported without errors
    assert ls.is_enabled is not None
    assert ls.CallsiteStats is not None
    assert ls.get_stats is not None
    assert ls.reset_stats is not None
    assert ls.get_leaderboard is not None
    assert ls.sink_sync is not None
    assert ls.sink_async is not None
    assert ls.instrument_sync is not None
    assert ls.instrument_async is not None

def test_is_enabled_default_true(monkeypatch):
    # Test that is_enabled returns True by default when env var is unset
    monkeypatch.delenv(ls._ENABLED_ENV, raising=False)
    assert ls.is_enabled() == True

def test_is_enabled_false_when_disabled(monkeypatch):
    # Test that is_enabled returns False when disabled via environment variable
    monkeypatch.setenv(ls._ENABLED_ENV, "false")
    assert ls.is_enabled() == False

def test_get_or_create_stats_creates_new_stat(monkeypatch):
    # Test _get_or_create_stats creates new stats if not exists
    ls.reset_stats()
    stats = ls._get_or_create_stats("test_site")
    assert stats.callsite == "test_site"
    assert stats.count == 0

def test_get_or_create_stats_reuses_existing_stat(monkeypatch):
    # Test _get_or_create_stats reuses existing stats if exists
    ls.reset_stats()
    stat1 = ls._get_or_create_stats("test_site")
    stat2 = ls._get_or_create_stats("test_site")
    assert stat1 is stat2

@asynccontextmanager
async def _fake_sink_async(callsite: str, threshold_ms: Optional[float] = None):
    # A fake implementation of sink_async for testing without real timing
    yield

@contextmanager
def _fake_sink_sync(callsite: str, threshold_ms: Optional[float] = None):
    # A fake implementation of sink_sync for testing without real timing
    yield

def test_get_stats_empty(monkeypatch):
    # Test that get_stats returns empty dict when no stats recorded
    ls.reset_stats()
    assert ls.get_stats() == {}


def test_callsite_stats_record_under_threshold(monkeypatch):
    # Test CallsiteStats when recording under threshold
    stat = ls.CallsiteStats("test_site", samples=deque(maxlen=2))
    stat.record(3.0, 5.0)
    assert stat.over_threshold_count == 0


def test_get_leaderboard_no_stats(monkeypatch):
    # Test get_leaderboard when no stats exist
    ls.reset_stats()
    leaderboard = ls.get_leaderboard()
    assert "no instrumented call-sites recorded any samples" in leaderboard


def test_sink_sync_disabled_noops(monkeypatch):
    # Test that sink_sync does nothing when disabled
    monkeypatch.setenv(ls._ENABLED_ENV, "false")
    
    fake_logger = _FakeLogger()
    monkeypatch.setattr(ls, 'logger', fake_logger)
    
    def test_func():
        with ls.sink_sync("test_site"):
            pass
    
    test_func()
    assert len(fake_logger.calls) == 0


def test_sink_async_disabled_noops(monkeypatch):
    # Test that sink_async does nothing when disabled
    monkeypatch.setenv(ls._ENABLED_ENV, "false")
    
    fake_logger = _FakeLogger()
    monkeypatch.setattr(ls, 'logger', fake_logger)
    
    async def test_func():
        async with ls.sink_async("test_site"):
            pass
    
    _run(test_func())
    assert len(fake_logger.calls) == 0


def test_instrument_sync_decorator(monkeypatch):
    # Test that instrument_sync decorator works correctly
    monkeypatch.setenv(ls._ENABLED_ENV, "true")
    
    @ls.instrument_sync("decorated_test")
    def decorated_func():
        return 42
    
    result = decorated_func()
    assert result == 42


def test_instrument_async_decorator(monkeypatch):
    # Test that instrument_async decorator works correctly
    monkeypatch.setenv(ls._ENABLED_ENV, "true")
    
    @ls.instrument_async("decorated_test_async")
    async def decorated_async_func():
        return 42
    
    result = _run(decorated_async_func())
    assert result == 42
# [Ouroboros] Modified by Ouroboros (op=op-01a162ae-) at 2026-10-22 08:18 UTC
# Reason: `backend/core/app_lifecycle.py` has no corresponding test module. CREATE `tests/test_app_lifecycle.py` containing focuse

# Copyright (c) 2026, JARVIS AI. All rights reserved.
# 
# This file is part of the JARVIS AI system, which is distributed under
# the terms of the MIT License. See the LICENSE file in the root directory
# for full license information.
"""Tests for backend/core/app_lifecycle.py."""
from __future__ import annotations

import asyncio
import os
import threading
import time
from unittest.mock import patch, MagicMock

import pytest

from backend.core.app_lifecycle import (
    AppLifecycle,
    ManagedTaskRegistry,
    ShutdownInProgress,
    _block_late_spawn,
    total_budget_s,
    LIFECYCLE,
    shutdown_requested,
    sleep_or_shutdown,
    spawn_managed_task,
    cancel_all_managed,
    stats,
)


class _FakeTask:
    """Minimal mock for asyncio.Task to test registry operations."""
    def __init__(self, name="fake"):
        self._name = name
        self._done = False
        
    def done(self):
        return self._done
        
    def add_done_callback(self, callback):
        pass  # Mock for testing


class _FakePhaseTask(_FakeTask):
    """Fake task that also stores its phase."""
    def __init__(self, name="fake-phase", phase=0):
        super().__init__(name)
        self._phase = phase


def test_import_smoke_test():
    # This is a basic smoke test to ensure the module imports correctly.
    assert AppLifecycle is not None
    assert ManagedTaskRegistry is not None
    assert ShutdownInProgress is not None
    assert _block_late_spawn is not None
    assert total_budget_s is not None
    assert LIFECYCLE is not None
    assert shutdown_requested is not None
    assert sleep_or_shutdown is not None
    assert spawn_managed_task is not None
    assert cancel_all_managed is not None
    assert stats is not None


def test_total_budget_s_default():
    # Test default value when env var not set or invalid.
    with patch.dict(os.environ, {}, clear=True):
        assert total_budget_s() == 5.0


def test_total_budget_s_custom():
    # Test custom valid value from environment variable.
    with patch.dict(os.environ, {"JARVIS_SHUTDOWN_TOTAL_BUDGET_S": "12.34"}):
        assert total_budget_s() == 12.34


def test_total_budget_s_invalid_clamped():
    # Test invalid value is clamped to minimum.
    with patch.dict(os.environ, {"JARVIS_SHUTDOWN_TOTAL_BUDGET_S": "-5.0"}):
        assert total_budget_s() == 0.5


def test_total_budget_s_non_numeric_clamped():
    # Test non-numeric value is clamped to default.
    with patch.dict(os.environ, {"JARVIS_SHUTDOWN_TOTAL_BUDGET_S": "invalid"}):
        assert total_budget_s() == 5.0


def test_block_late_spawn_default_true():
    # Test default behavior for late spawn blocking.
    with patch.dict(os.environ, {}, clear=True):
        assert _block_late_spawn() is True


def test_block_late_spawn_false_values():
    # Test various false-like values for the env var.
    for val in ["0", "false", "no", "off"]:
        with patch.dict(os.environ, {"JARVIS_LIFECYCLE_BLOCK_LATE_SPAWN": val}):
            assert _block_late_spawn() is False


def test_block_late_spawn_true_values():
    # Test various truth-like values for the env var.
    for val in ["1", "true", "yes", "on"]:
        with patch.dict(os.environ, {"JARVIS_LIFECYCLE_BLOCK_LATE_SPAWN": val}):
            assert _block_late_spawn() is True

def test_app_lifecycle_initial_state():
    # Test initial state of AppLifecycle.
    lifecycle = AppLifecycle()
    assert not lifecycle.shutdown_requested
    assert lifecycle.reason == ""
    assert lifecycle.since_s == 0.0


def test_app_lifecycle_request_shutdown():
    # Test requesting shutdown sets token and records reason.
    lifecycle = AppLifecycle()
    result = lifecycle.request_shutdown("test_reason")
    assert result is True
    assert lifecycle.shutdown_requested
    assert lifecycle.reason == "test_reason"
    assert lifecycle.since_s > 0.0


def test_app_lifecycle_request_shutdown_idempotent():
    # Test requesting shutdown multiple times only records first reason.
    lifecycle = AppLifecycle()
    result1 = lifecycle.request_shutdown("first")
    result2 = lifecycle.request_shutdown("second")
    assert result1 is True
    assert result2 is False  # Should return False on second call
    assert lifecycle.reason == "first"  # First reason should be kept


def test_app_lifecycle_wait_for_shutdown():
    # Test waiting for shutdown.
    lifecycle = AppLifecycle()
    
    async def wait_for_shutdown_async():
        return await lifecycle.wait_for_shutdown(0.1)
    
    loop = asyncio.new_event_loop()
    result = loop.run_until_complete(wait_for_shutdown_async())
    assert not result  # Should timeout
    
    # Test that it returns True after shutdown is requested.
    lifecycle.request_shutdown("test")
    result2 = loop.run_until_complete(wait_for_shutdown_async())
    assert result2 is True








def test_managed_task_registry_add_and_discard():
    # Test adding and discarding tasks in the registry.
    registry = ManagedTaskRegistry()
    task1 = _FakePhaseTask("task1", 0)
    task2 = _FakePhaseTask("task2", 1)
    
    registry.add(task1, 0)
    registry.add(task2, 1)
    assert registry._spawned == 2
    
    # Check tasks_for method works.
    tasks_phase_0 = registry.tasks_for(0)
    tasks_phase_1 = registry.tasks_for(1)
    assert len(tasks_phase_0) == 1
    assert len(tasks_phase_1) == 1
    assert tasks_phase_0[0] is task1
    assert tasks_phase_1[0] is task2


def test_managed_task_registry_refused():
    # Test the refused method increments counter.
    registry = ManagedTaskRegistry()
    assert registry._refused == 0
    registry.refused()
    assert registry._refused == 1
    registry.refused()
    assert registry._refused == 2


def test_managed_task_registry_stats():
    # Test stats method returns expected structure.
    registry = ManagedTaskRegistry()
    task = _FakePhaseTask("test", 0)
    registry.add(task, 0)
    
    stats_result = registry.stats()
    assert "schema_version" in stats_result
    assert "spawned" in stats_result
    assert "refused_late_spawn" in stats_result
    assert "live_by_phase" in stats_result
    assert stats_result["spawned"] == 1
    assert stats_result["refused_late_spawn"] == 0
    assert stats_result["live_by_phase"][0] == 1


def test_managed_task_registry_all_tasks():
    # Test all_tasks method.
    registry = ManagedTaskRegistry()
    task1 = _FakePhaseTask("task1", 0)
    task2 = _FakePhaseTask("task2", 1)
    
    registry.add(task1, 0)
    registry.add(task2, 1)
    all_tasks = registry.all_tasks()
    assert len(all_tasks) == 2






def test_cancel_all_managed_empty_registry():
    # Test canceling all managed tasks when registry is empty.
    assert asyncio.run(cancel_all_managed()) == 0


def test_stats_function_returns_expected_structure():
    # Test that stats function returns expected structure.
    result = stats()
    assert "schema_version" in result
    assert "spawned" in result
    assert "refused_late_spawn" in result
    assert "live_by_phase" in result
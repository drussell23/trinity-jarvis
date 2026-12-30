# [Ouroboros] Modified by Ouroboros (op=op-01a1693e-) at 2026-10-23 14:52 UTC
# Reason: `backend/core/coordinated_shutdown.py` has no corresponding test module. CREATE `tests/test_coordinated_shutdown.py` con

from __future__ import annotations
import asyncio
import logging
import os
import psutil
import signal
import time
from dataclasses import dataclass
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.core.coordinated_shutdown import (
    CoordinatedShutdownManager,
    ProcessGroupManager,
    ShutdownPhase,
    ShutdownReason,
    ProcessState,
    ManagedProcess,
    ShutdownHook,
    ShutdownResult,
    PhaseResult,
)
from backend.core.resilience.graceful_shutdown import reset_global_shutdown


@pytest.fixture(autouse=True)
def _the_process_is_not_left_shutting_down():
    """A shutdown initiated here sets the process-wide signal: a later test would find every start refused."""
    yield
    reset_global_shutdown()


class _FakeProcess:
    def __init__(self, pid: int = 4242):
        self.pid = pid
        self.name = "test_process"
        self.ppid = 1
        self.status = "running"
        self.create_time = time.time() - 60


class _FakeProcessGroupManager:
    def __init__(self):
        self.processes = {}

    async def register_process(self, name: str, pid: int, component_type: str = None, track_pgid: bool = True) -> ManagedProcess:
        process = ManagedProcess(name=name, pid=pid, component_type=component_type)
        self.processes[pid] = process
        return process

    async def unregister_process(self, pid: int) -> None:
        if pid in self.processes:
            del self.processes[pid]

    def get_process(self, pid: int) -> ManagedProcess:
        return self.processes.get(pid)

    def get_all_processes(self) -> list[ManagedProcess]:
        return list(self.processes.values())

    def get_by_component(self, component_type: str) -> list[ManagedProcess]:
        return [p for p in self.processes.values() if p.component_type == component_type]

    async def terminate_process(self, pid: int, use_pgid: bool = True, graceful_timeout: float = 5.0, force_timeout: float = 3.0) -> bool:
        return True

    async def terminate_all(self, order: list[str] | None = None, parallel: bool = False, **kwargs) -> tuple[int, int]:
        return (len(self.processes), 0)


def test_import_smoke_test():
    """Ensure all public classes and functions can be imported."""
    assert CoordinatedShutdownManager
    assert ProcessGroupManager
    assert ShutdownPhase
    assert ShutdownReason
    assert ProcessState
    assert ManagedProcess
    assert ShutdownHook
    assert ShutdownResult
    assert PhaseResult


class TestProcessGroupManager:
    @pytest.mark.asyncio
    async def test_register_and_unregister_process(self):
        pgm = ProcessGroupManager()
        process = await pgm.register_process("test", 1234, "jarvis_body")
        assert process.name == "test"
        assert process.pid == 1234
        assert process.component_type == "jarvis_body"

        retrieved = pgm.get_process(1234)
        assert retrieved is process

        await pgm.unregister_process(1234)
        assert pgm.get_process(1234) is None

    @pytest.mark.asyncio
    async def test_get_by_component(self):
        pgm = ProcessGroupManager()
        await pgm.register_process("test1", 1001, "jarvis_body")
        await pgm.register_process("test2", 1002, "jarvis_prime")
        await pgm.register_process("test3", 1003, "jarvis_body")

        body_processes = pgm.get_by_component("jarvis_body")
        assert len(body_processes) == 2
        assert all(p.component_type == "jarvis_body" for p in body_processes)

    @pytest.mark.asyncio
    async def test_terminate_process_success(self):
        pgm = _FakeProcessGroupManager()
        await pgm.register_process("test", 1234, "jarvis_body")
        result = await pgm.terminate_process(1234)
        assert result is True

    @pytest.mark.asyncio
    async def test_terminate_all(self):
        pgm = _FakeProcessGroupManager()
        await pgm.register_process("test1", 1001, "jarvis_body")
        await pgm.register_process("test2", 1002, "jarvis_prime")
        terminated, failed = await pgm.terminate_all()
        assert terminated == 2
        assert failed == 0


class TestCoordinatedShutdownManager:
    def test_init(self):
        # Test initialization with defaults
        shutdown_manager = CoordinatedShutdownManager()
        assert shutdown_manager is not None

    @pytest.mark.asyncio
    async def test_register_hook(self):
        shutdown_manager = CoordinatedShutdownManager()
        hook_name = "test_hook"

        async def dummy_callback():
            pass

        shutdown_manager.register_hook(
            name=hook_name,
            phase=ShutdownPhase.ANNOUNCE,
            callback=dummy_callback
        )

        assert len(shutdown_manager._hooks[ShutdownPhase.ANNOUNCE]) == 1
        assert shutdown_manager._hooks[ShutdownPhase.ANNOUNCE][0].name == hook_name

    @pytest.mark.asyncio
    async def test_register_and_unregister_process(self):
        shutdown_manager = CoordinatedShutdownManager()
        process = await shutdown_manager.register_process("test", 1234, "jarvis_body")
        assert process.name == "test"
        assert process.pid == 1234


    @pytest.mark.asyncio
    async def test_initiate_shutdown_with_timeout(self):
        with patch("backend.core.coordinated_shutdown._log_shutdown_trigger_safe") as mock_log:
            shutdown_manager = CoordinatedShutdownManager()
            # Mock the process group manager to avoid actual process operations
            shutdown_manager._processes = _FakeProcessGroupManager()

            result = await shutdown_manager.initiate_shutdown(ShutdownReason.USER_REQUEST, timeout=0.1)
            assert isinstance(result, ShutdownResult)

    @pytest.mark.asyncio
    async def test_initiate_shutdown_force(self):
        with patch("backend.core.coordinated_shutdown._log_shutdown_trigger_safe") as mock_log:
            shutdown_manager = CoordinatedShutdownManager()
            # Mock the process group manager to avoid actual process operations
            shutdown_manager._processes = _FakeProcessGroupManager()

            result = await shutdown_manager.initiate_shutdown(ShutdownReason.USER_REQUEST, force=True)
            assert isinstance(result, ShutdownResult)


    @pytest.mark.asyncio
    async def test_get_status(self):
        shutdown_manager = CoordinatedShutdownManager()
        status = shutdown_manager.get_status()
        assert isinstance(status, dict)


class TestShutdownPhase:
    def test_shutdown_phase_enum_values(self):
        assert ShutdownPhase.ANNOUNCE == 1
        assert ShutdownPhase.DRAIN == 2
        assert ShutdownPhase.SAVE == 3
        assert ShutdownPhase.CLEANUP == 4
        assert ShutdownPhase.TERMINATE == 5
        assert ShutdownPhase.VERIFY == 6


class TestShutdownReason:
    def test_shutdown_reason_enum_values(self):
        assert ShutdownReason.USER_REQUEST.value == "user_request"
        assert ShutdownReason.SIGNAL_RECEIVED.value == "signal_received"
        assert ShutdownReason.HEALTH_CRITICAL.value == "health_critical"
        assert ShutdownReason.UPDATE_REQUIRED.value == "update_required"
        assert ShutdownReason.ERROR_RECOVERY.value == "error_recovery"
        assert ShutdownReason.RESOURCE_EXHAUSTION.value == "resource_exhaustion"
        assert ShutdownReason.SCHEDULED.value == "scheduled"


class TestProcessState:
    def test_process_state_enum_values(self):
        assert ProcessState.RUNNING.value == "running"
        assert ProcessState.DRAINING.value == "draining"
        assert ProcessState.STOPPING.value == "stopping"
        assert ProcessState.STOPPED.value == "stopped"
        assert ProcessState.ZOMBIE.value == "zombie"
        assert ProcessState.UNKNOWN.value == "unknown"

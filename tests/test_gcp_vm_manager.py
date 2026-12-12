# [Ouroboros] Modified by Ouroboros (op=op-01a1654f-) at 2026-10-22 20:33 UTC
# Reason: `backend/core/gcp_vm_manager.py` has no corresponding test module. CREATE `tests/test_gcp_vm_manager.py` containing focu

"""
GCP VM Manager Test Suite
========================

Tests for backend/core/gcp_vm_manager.py functionality.
This is a focused test suite targeting the public API and edge cases.
"""

from __future__ import annotations
import asyncio
import logging
import os
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

# Import the module under test
from backend.core.gcp_vm_manager import (
    GCPVMManager,
    VMState,
    VMAction,
    HealthVerdict,
    CircuitBreaker,
    CircuitState,
    mark_gcp_shutdown,
    is_gcp_shutdown_requested,
    get_gcp_vm_manager_safe,
    get_gcp_vm_manager_with_force_enable,
)


class _FakeResp:
    def __init__(self, payload):
        self._p = payload
        self.status = 200

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def json(self):
        return self._p

class _FakeSession:
    def __init__(self, payload):
        self._p = payload
        self.closed = False
        self.posts = []

    def post(self, url, **kw):
        self.posts.append((url, kw))
        return _FakeResp(self._p)

    async def close(self):
        self.closed = True


def test_import_smoke_test():
    """
    Smoke test: ensure all imports work correctly.
    """
    # This should not raise any ImportError
    assert GCPVMManager is not None
    assert VMState is not None
    assert VMAction is not None
    assert HealthVerdict is not None
    assert CircuitBreaker is not None
    assert mark_gcp_shutdown is not None
    assert is_gcp_shutdown_requested is not None




def test_circuit_breaker_record_success():
    """
    Test circuit breaker resets properly after success.
    """
    cb = CircuitBreaker("test", failure_threshold=2, recovery_timeout=1.0)
    
    # Fail twice to open circuit
    cb.record_failure(Exception("test error"))
    cb.record_failure(Exception("test error"))
    assert cb.state == CircuitState.OPEN
    
    # Record success - should close circuit
    cb.record_success()
    assert cb.state == CircuitState.CLOSED
    assert cb.failure_count == 0


def test_circuit_breaker_record_failure():
    """
    Test circuit breaker opens properly after threshold exceeded.
    """
    cb = CircuitBreaker("test", failure_threshold=2, recovery_timeout=1.0)
    
    # Fail once - should not open yet
    cb.record_failure(Exception("test error"))
    assert cb.state == CircuitState.CLOSED
    
    # Fail second time - should open circuit
    cb.record_failure(Exception("test error"))
    assert cb.state == CircuitState.OPEN
    assert cb.failure_count == 2


def test_shutdown_markers():
    """
    Test GCP shutdown markers work correctly.
    """
    # Initially should not be requested
    assert is_gcp_shutdown_requested() is False
    
    # Marking as shutdown should make it return True
    mark_gcp_shutdown()
    assert is_gcp_shutdown_requested() is True
    
    # Reset the flag by marking again (this test ensures function works)
    # The function itself doesn't reset it, but we can call it multiple times
    mark_gcp_shutdown()
    assert is_gcp_shutdown_requested() is True






def test_vm_state_enums():
    """
    Test that VM state enums work correctly.
    """
    states = [VMState.CREATING, VMState.PROVISIONING, VMState.STAGING,
              VMState.RUNNING, VMState.STOPPING, VMState.STOPPED,
              VMState.TERMINATED, VMState.FAILED, VMState.UNKNOWN]
    
    assert len(states) == 9
    for state in states:
        assert isinstance(state, VMState)
        assert hasattr(VMState, state.name)


def test_health_verdict_enums():
    """
    Test that HealthVerdict enums work correctly.
    """
    verdicts = [HealthVerdict.READY, HealthVerdict.ALIVE_NOT_READY,
                HealthVerdict.UNREACHABLE, HealthVerdict.UNHEALTHY]
    
    assert len(verdicts) == 4
    for verdict in verdicts:
        assert isinstance(verdict, HealthVerdict)
        assert hasattr(HealthVerdict, verdict.name)

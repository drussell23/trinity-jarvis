# [Ouroboros] Modified by Ouroboros (op=op-01a16986-) at 2026-10-23 16:12 UTC
# Reason: `backend/core/startup_transaction.py` has no corresponding test module. CREATE `tests/test_startup_transaction.py` conta

from __future__ import annotations
import asyncio
import os
import threading
import time
from unittest.mock import patch, MagicMock
import pytest
from backend.core.startup_transaction import (
    PhaseArtifact,
    PhaseCommitRecord,
    StartupTransaction,
    get_startup_transaction,
)

class _FakeCleanup:
    """Mock cleanup function that tracks calls."""
    def __init__(self):
        self.call_count = 0
        self.called_with = []

    def __call__(self, *args, **kwargs):
        self.call_count += 1
        self.called_with.append((args, kwargs))
        return None


def test_import_smoke_test():
    # This is a basic smoke test to ensure the module imports correctly.
    assert PhaseArtifact is not None
    assert PhaseCommitRecord is not None
    assert StartupTransaction is not None
    assert get_startup_transaction is not None


def test_get_startup_transaction_singleton():
    # Test that get_startup_transaction returns the same instance.
    txn1 = get_startup_transaction()
    txn2 = get_startup_transaction()
    assert txn1 is txn2


def test_reset_clears_state():
    # Test that reset clears all state.
    txn = StartupTransaction()
    txn.register_phase_artifact(
        phase="test",
        artifact_type="task",
        description="test task",
        cleanup_fn=lambda: None,
    )
    txn.mark_phase_committed("test")
    txn.reset()
    assert len(txn._artifacts) == 0
    assert len(txn._committed) == 0
    assert not txn._aborted
    assert txn._abort_reason is None


def test_register_phase_artifact_success():
    # Test successful artifact registration.
    txn = StartupTransaction()
    index = txn.register_phase_artifact(
        phase="pre_phase",
        artifact_type="process",
        description="Loading server process",
        cleanup_fn=lambda: None,
    )
    assert index == 0
    assert len(txn._artifacts) == 1
    artifact = txn._artifacts[0]
    assert artifact.phase == "pre_phase"
    assert artifact.artifact_type == "process"
    assert artifact.description == "Loading server process"


def test_register_phase_artifact_after_abort_returns_negative():
    # Test that registration returns -1 after abort.
    txn = StartupTransaction()
    txn._aborted = True
    index = txn.register_phase_artifact(
        phase="pre_phase",
        artifact_type="process",
        description="Loading server process",
        cleanup_fn=lambda: None,
    )
    assert index == -1
    assert len(txn._artifacts) == 0


def test_mark_phase_committed():
    # Test marking a phase as committed.
    txn = StartupTransaction()
    txn.register_phase_artifact(
        phase="pre_phase",
        artifact_type="process",
        description="Loading server process",
        cleanup_fn=lambda: None,
    )
    txn.mark_phase_committed("pre_phase")
    assert "pre_phase" in txn._committed
    assert txn._committed["pre_phase"].artifact_count == 1


def test_is_committed():
    # Test checking if a phase is committed.
    txn = StartupTransaction()
    assert not txn.is_committed("pre_phase")
    txn.register_phase_artifact(
        phase="pre_phase",
        artifact_type="process",
        description="Loading server process",
        cleanup_fn=lambda: None,
    )
    txn.mark_phase_committed("pre_phase")
    assert txn.is_committed("pre_phase")


def test_abort_with_cleanup_cleanups_uncommitted_artifacts():
    # Test that abort cleans up uncommitted artifacts in LIFO order.
    txn = StartupTransaction()
    cleanup1 = _FakeCleanup()
    cleanup2 = _FakeCleanup()
    
    txn.register_phase_artifact(
        phase="phase1",
        artifact_type="task",
        description="task 1",
        cleanup_fn=cleanup1,
    )
    txn.register_phase_artifact(
        phase="phase2",
        artifact_type="task",
        description="task 2",
        cleanup_fn=cleanup2,
    )
    
    # Mark phase1 as committed
    txn.mark_phase_committed("phase1")
    
    result = asyncio.run(txn.abort_with_cleanup("test abort"))
    
    assert result["status"] == "aborted"
    assert result["cleaned"] == 1  # Only phase2 artifacts should be cleaned
    assert cleanup2.call_count == 1  # phase2 cleanup should have been called
    assert cleanup1.call_count == 0  # phase1 cleanup should not have been called


def test_abort_with_cleanup_idempotent():
    # Test that abort is idempotent.
    txn = StartupTransaction()
    txn.register_phase_artifact(
        phase="phase1",
        artifact_type="task",
        description="task 1",
        cleanup_fn=lambda: None,
    )
    
    result1 = asyncio.run(txn.abort_with_cleanup("test abort"))
    result2 = asyncio.run(txn.abort_with_cleanup("test abort again"))
    
    assert result1["status"] == "aborted"
    assert result2["status"] == "already_aborted"
    assert result2["reason"] == "test abort"


def test_abort_with_cleanup_clears_env_vars():
    # Test that poisoned env vars are cleared on abort.
    with patch.dict(os.environ, {"JARVIS_STARTUP_COMPLETE": "1"}, clear=False):
        txn = StartupTransaction()
        txn.register_phase_artifact(
            phase="phase1",
            artifact_type="task",
            description="task 1",
            cleanup_fn=lambda: None,
        )
        
        asyncio.run(txn.abort_with_cleanup("test abort"))
        
        assert "JARVIS_STARTUP_COMPLETE" not in os.environ


def test_get_uncommitted_artifacts():
    # Test getting uncommitted artifacts.
    txn = StartupTransaction()
    txn.register_phase_artifact(
        phase="phase1",
        artifact_type="task",
        description="task 1",
        cleanup_fn=lambda: None,
    )
    txn.register_phase_artifact(
        phase="phase2",
        artifact_type="task",
        description="task 2",
        cleanup_fn=lambda: None,
    )
    
    # Mark phase1 as committed
    txn.mark_phase_committed("phase1")
    
    uncommitted = txn.get_uncommitted_artifacts()
    assert len(uncommitted) == 1
    assert uncommitted[0].description == "task 2"


def test_property_accessors():
    # Test property accessors.
    txn = StartupTransaction()
    
    assert txn.phase_count == 0
    assert txn.artifact_count == 0
    assert not txn.is_aborted
    
    txn.register_phase_artifact(
        phase="phase1",
        artifact_type="task",
        description="task 1",
        cleanup_fn=lambda: None,
    )
    
    assert txn.artifact_count == 1
    
    txn.mark_phase_committed("phase1")
    
    assert txn.phase_count == 1
    assert not txn.is_aborted
    
    asyncio.run(txn.abort_with_cleanup("test abort"))
    
    assert txn.is_aborted
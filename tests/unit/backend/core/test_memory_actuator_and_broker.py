"""Tests for memory actuator epoch fencing and broker observer backpressure."""

import pytest
import time


# ===================================================================
# MemoryActuatorCoordinator.drain_pending epoch-fencing tests
# ===================================================================


def _make_envelope(epoch: int, sequence: int):
    """Helper: create a DecisionEnvelope for testing."""
    from backend.core.memory_types import DecisionEnvelope, PressureTier

    return DecisionEnvelope(
        snapshot_id="test-snap",
        epoch=epoch,
        sequence=sequence,
        policy_version="1.0.0",
        pressure_tier=PressureTier.ELEVATED,
        timestamp=time.monotonic(),
    )


def test_drain_pending_rejects_stale_actions():
    """Actions submitted at an old epoch must be filtered out at drain time."""
    from backend.core.memory_actuator_coordinator import MemoryActuatorCoordinator
    from backend.core.memory_types import ActuatorAction

    coord = MemoryActuatorCoordinator()
    coord.advance_epoch(1, 1)

    # Submit an action at epoch=1, sequence=1
    envelope = _make_envelope(epoch=1, sequence=1)
    decision_id = coord.submit(ActuatorAction.CLEANUP, envelope, source="test")
    assert decision_id is not None  # accepted at submit time

    # Advance epoch — the queued action is now stale
    coord.advance_epoch(2, 1)

    # drain_pending should filter out the stale action
    actions = coord.drain_pending()
    assert len(actions) == 0

    # Verify stats reflect the rejection
    stats = coord.get_stats()
    assert stats["total_rejected_stale"] >= 1


def test_drain_pending_keeps_fresh_actions():
    """Actions whose epoch/sequence match current should survive drain."""
    from backend.core.memory_actuator_coordinator import MemoryActuatorCoordinator
    from backend.core.memory_types import ActuatorAction

    coord = MemoryActuatorCoordinator()
    coord.advance_epoch(1, 5)

    # Submit an action at epoch=1, sequence=5 (matches current)
    envelope = _make_envelope(epoch=1, sequence=5)
    decision_id = coord.submit(ActuatorAction.CLEANUP, envelope, source="test")
    assert decision_id is not None

    # Do NOT advance epoch — action should remain fresh
    actions = coord.drain_pending()
    assert len(actions) == 1
    assert actions[0].decision_id == decision_id


# ===================================================================
# MemoryBudgetBroker observer tests
# ===================================================================

import asyncio
import logging
from unittest.mock import MagicMock


@pytest.mark.asyncio
async def test_broker_observer_backpressure_timeout():
    """Slow observer should be skipped after timeout, not block others."""
    from backend.core.memory_budget_broker import MemoryBudgetBroker
    from backend.core.memory_types import PressureTier

    import threading
    broker = MemoryBudgetBroker.__new__(MemoryBudgetBroker)
    # Minimal init for observer notification
    broker._pressure_observers = []
    broker._latest_snapshot = None
    broker._current_sequence = 0
    broker._sequence = 0
    broker._epoch = 1
    broker._seq_lock = threading.Lock()
    broker._coordinator = MagicMock()
    broker.logger = logging.getLogger("test")

    results = []

    async def slow_observer(tier, snapshot):
        await asyncio.sleep(10)  # Will be timed out
        results.append("slow")

    async def fast_observer(tier, snapshot):
        results.append("fast")

    broker.register_pressure_observer(slow_observer)
    broker.register_pressure_observer(fast_observer)

    start = time.monotonic()
    await broker.notify_pressure_observers(PressureTier.CRITICAL, None)
    elapsed = time.monotonic() - start

    assert "fast" in results, "Fast observer must still run"
    assert "slow" not in results, "Slow observer should be timed out"
    assert elapsed < 5.0, f"Should not block for slow observer ({elapsed:.1f}s)"

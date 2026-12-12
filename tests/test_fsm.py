# [Ouroboros] Modified by Ouroboros (op=op-01a169a5-) at 2026-10-23 16:45 UTC
# Reason: `backend/core/fsm.py` has no corresponding test module. CREATE `tests/test_fsm.py` containing focused tests for its publ

from __future__ import annotations
import asyncio
import logging
from enum import Enum, auto
from typing import Any, Dict
import pytest

from backend.core.fsm import (
    FiniteStateMachine,
    TransitionError,
    TransitionRecord,
    TransitionRule,
)


class TestState(Enum):
    STATE_A = auto()
    STATE_B = auto()
    STATE_C = auto()


@pytest.mark.asyncio
async def test_fsm_initialization():
    """Test basic FSM initialization."""
    rules = [
        TransitionRule(TestState.STATE_A, TestState.STATE_B),
        TransitionRule(TestState.STATE_B, TestState.STATE_C),
    ]
    fsm = FiniteStateMachine(TestState.STATE_A, allowed_transitions=rules)

    assert fsm.state == TestState.STATE_A
    assert fsm.transition_count == 0
    assert fsm.get_stats()["current_state"] == "STATE_A"


@pytest.mark.asyncio
async def test_fsm_try_transition_success():
    """Test successful async transition."""
    rules = [
        TransitionRule(TestState.STATE_A, TestState.STATE_B),
    ]
    fsm = FiniteStateMachine(TestState.STATE_A, allowed_transitions=rules)

    success = await fsm.try_transition(
        TestState.STATE_A, TestState.STATE_B, reason="test transition"
    )
    assert success is True
    assert fsm.state == TestState.STATE_B
    assert fsm.transition_count == 1


@pytest.mark.asyncio
async def test_fsm_try_transition_blocked():
    """Test blocked transition."""
    rules = [
        TransitionRule(TestState.STATE_A, TestState.STATE_B),
    ]
    fsm = FiniteStateMachine(TestState.STATE_A, allowed_transitions=rules)

    success = await fsm.try_transition(
        TestState.STATE_B, TestState.STATE_C, reason="test transition"
    )
    assert success is False
    assert fsm.state == TestState.STATE_A


@pytest.mark.asyncio
async def test_fsm_try_transition_wrong_from_state():
    """Test transition with wrong from state."""
    rules = [
        TransitionRule(TestState.STATE_A, TestState.STATE_B),
    ]
    fsm = FiniteStateMachine(TestState.STATE_A, allowed_transitions=rules)

    success = await fsm.try_transition(
        TestState.STATE_B, TestState.STATE_C, reason="test transition"
    )
    assert success is False
    assert fsm.state == TestState.STATE_A


@pytest.mark.asyncio
async def test_fsm_try_transition_sync_success():
    """Test successful sync transition."""
    rules = [
        TransitionRule(TestState.STATE_A, TestState.STATE_B),
    ]
    fsm = FiniteStateMachine(TestState.STATE_A, allowed_transitions=rules)

    success = fsm.try_transition_sync(
        TestState.STATE_A, TestState.STATE_B, reason="test sync transition"
    )
    assert success is True
    assert fsm.state == TestState.STATE_B
    assert fsm.transition_count == 1


@pytest.mark.asyncio
async def test_fsm_force_transition():
    """Test force transition."""
    rules = [
        TransitionRule(TestState.STATE_A, TestState.STATE_B),
    ]
    fsm = FiniteStateMachine(TestState.STATE_A, allowed_transitions=rules)

    old_state = await fsm.force_transition(
        TestState.STATE_C, reason="force transition test"
    )
    assert old_state == TestState.STATE_A
    assert fsm.state == TestState.STATE_C
    assert fsm.transition_count == 1


@pytest.mark.asyncio
async def test_fsm_observer_callbacks():
    """Test observer callbacks."""
    rules = [
        TransitionRule(TestState.STATE_A, TestState.STATE_B),
    ]
    fsm = FiniteStateMachine(TestState.STATE_A, allowed_transitions=rules)

    records = []
    def callback(record: TransitionRecord):
        records.append(record)

    fsm.add_observer(callback)

    await fsm.try_transition(
        TestState.STATE_A, TestState.STATE_B, reason="observer test"
    )

    assert len(records) == 1
    assert records[0].from_state == TestState.STATE_A
    assert records[0].to_state == TestState.STATE_B
    assert records[0].reason == "observer test"


@pytest.mark.asyncio
async def test_fsm_get_history():
    """Test transition history."""
    rules = [
        TransitionRule(TestState.STATE_A, TestState.STATE_B),
        TransitionRule(TestState.STATE_B, TestState.STATE_C),
    ]
    fsm = FiniteStateMachine(TestState.STATE_A, allowed_transitions=rules)

    await fsm.try_transition(TestState.STATE_A, TestState.STATE_B, reason="first")
    await fsm.try_transition(TestState.STATE_B, TestState.STATE_C, reason="second")

    history = fsm.get_history()
    assert len(history) == 2
    assert history[0].reason == "first"
    assert history[1].reason == "second"

    # Test limit parameter
    limited_history = fsm.get_history(limit=1)
    assert len(limited_history) == 1
    assert limited_history[0].reason == "second"


@pytest.mark.asyncio
async def test_fsm_get_allowed_from():
    """Test allowed transitions from a state."""
    rules = [
        TransitionRule(TestState.STATE_A, TestState.STATE_B),
        TransitionRule(TestState.STATE_A, TestState.STATE_C),
        TransitionRule(TestState.STATE_B, TestState.STATE_C),
    ]
    fsm = FiniteStateMachine(TestState.STATE_A, allowed_transitions=rules)

    allowed = fsm.get_allowed_from(TestState.STATE_A)
    assert len(allowed) == 2
    assert TestState.STATE_B in allowed
    assert TestState.STATE_C in allowed

    allowed = fsm.get_allowed_from(TestState.STATE_B)
    assert len(allowed) == 1
    assert TestState.STATE_C in allowed

    allowed = fsm.get_allowed_from(TestState.STATE_C)
    assert len(allowed) == 0


@pytest.mark.asyncio
async def test_fsm_stats():
    """Test FSM statistics."""
    rules = [
        TransitionRule(TestState.STATE_A, TestState.STATE_B),
    ]
    fsm = FiniteStateMachine(TestState.STATE_A, allowed_transitions=rules)

    stats = fsm.get_stats()
    assert stats["current_state"] == "STATE_A"
    assert stats["transition_count"] == 0
    assert stats["history_size"] == 0
    assert stats["constrained"] is True

    await fsm.try_transition(TestState.STATE_A, TestState.STATE_B, reason="test")

    stats = fsm.get_stats()
    assert stats["transition_count"] == 1
    assert stats["history_size"] == 1


@pytest.mark.asyncio
async def test_fsm_is_in():
    """Test state membership check."""
    rules = [
        TransitionRule(TestState.STATE_A, TestState.STATE_B),
    ]
    fsm = FiniteStateMachine(TestState.STATE_A, allowed_transitions=rules)

    assert fsm.is_in(TestState.STATE_A) is True
    assert fsm.is_in(TestState.STATE_B) is False
    assert fsm.is_in(TestState.STATE_A, TestState.STATE_B) is True
    assert fsm.is_in(TestState.STATE_C) is False




@pytest.mark.asyncio
async def test_fsm_transition_with_metadata():
    """Test transition with metadata."""
    rules = [
        TransitionRule(TestState.STATE_A, TestState.STATE_B),
    ]
    fsm = FiniteStateMachine(TestState.STATE_A, allowed_transitions=rules)

    metadata: Dict[str, Any] = {
        "user_id": 123,
        "action": "start",
    }

    success = await fsm.try_transition(
        TestState.STATE_A,
        TestState.STATE_B,
        reason="with metadata",
        metadata=metadata,
    )
    assert success is True

    history = fsm.get_history()
    assert len(history) == 1
    assert history[0].metadata == metadata

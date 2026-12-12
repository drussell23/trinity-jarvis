# [Ouroboros] Modified by Ouroboros (op=op-01a16c71-) at 2026-10-24 05:48 UTC
# Reason: `backend/core/resilience/vector_clock.py` has no corresponding test module. CREATE `tests/test_vector_clock.py` containi

"""
Test module for vector clock implementation.

Tests public functions and edge cases in backend/core/resilience/vector_clock.py
"""

from __future__ import annotations
import asyncio
import json
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# Import the module under test
from backend.core.resilience.vector_clock import (
    CausalityRelation,
    LamportTimestamp,
    VectorClock,
    CausalEvent,
    CausalEventManager,
)


class TestLamportTimestamp:
    """Test Lamport timestamp functionality."""

    def test_increment(self):
        ts = LamportTimestamp(counter=5, repo_id="repo1")
        new_ts = ts.increment()
        assert new_ts.counter == 6
        assert new_ts.repo_id == "repo1"

    def test_merge(self):
        ts1 = LamportTimestamp(counter=5, repo_id="repo1")
        ts2 = LamportTimestamp(counter=10, repo_id="repo1")
        merged = ts1.merge(ts2)
        assert merged.counter == 11  # max + 1
        assert merged.repo_id == "repo1"

    def test_to_dict(self):
        ts = LamportTimestamp(counter=5, repo_id="repo1", wall_time=123.456)
        data = ts.to_dict()
        assert data["counter"] == 5
        assert data["repo_id"] == "repo1"
        assert data["wall_time"] == 123.456

    def test_from_dict(self):
        data = {
            "counter": 5,
            "repo_id": "repo1",
            "wall_time": 123.456,
        }
        ts = LamportTimestamp.from_dict(data)
        assert ts.counter == 5
        assert ts.repo_id == "repo1"
        assert ts.wall_time == 123.456

    def test_less_than(self):
        ts1 = LamportTimestamp(counter=5, repo_id="repo1")
        ts2 = LamportTimestamp(counter=10, repo_id="repo1")
        assert ts1 < ts2

        # Test tie-breaking by repo_id
        ts3 = LamportTimestamp(counter=5, repo_id="repo1")
        ts4 = LamportTimestamp(counter=5, repo_id="repo2")
        assert ts3 < ts4


class TestVectorClock:
    """Test vector clock functionality."""

    def test_tick(self):
        vc = VectorClock(clocks={"repo1": 5}, repo_id="repo1")
        new_vc = vc.tick()
        assert new_vc.clocks["repo1"] == 6
        assert new_vc.repo_id == "repo1"

    def test_merge(self):
        vc1 = VectorClock(clocks={"repo1": 5, "repo2": 3}, repo_id="repo1")
        vc2 = VectorClock(clocks={"repo1": 3, "repo2": 7}, repo_id="repo1")
        merged = vc1.merge(vc2)
        assert merged.clocks["repo1"] == 5  # max(5, 3)
        assert merged.clocks["repo2"] == 7  # max(3, 7)

    def test_compare_happens_before(self):
        vc1 = VectorClock(clocks={"repo1": 5, "repo2": 3}, repo_id="repo1")
        vc2 = VectorClock(clocks={"repo1": 6, "repo2": 3}, repo_id="repo1")
        assert vc1.compare(vc2) == CausalityRelation.HAPPENS_BEFORE

    def test_compare_happens_after(self):
        vc1 = VectorClock(clocks={"repo1": 6, "repo2": 3}, repo_id="repo1")
        vc2 = VectorClock(clocks={"repo1": 5, "repo2": 3}, repo_id="repo1")
        assert vc1.compare(vc2) == CausalityRelation.HAPPENS_AFTER

    def test_compare_equal(self):
        vc1 = VectorClock(clocks={"repo1": 5, "repo2": 3}, repo_id="repo1")
        vc2 = VectorClock(clocks={"repo1": 5, "repo2": 3}, repo_id="repo1")
        assert vc1.compare(vc2) == CausalityRelation.EQUAL

    def test_compare_concurrent(self):
        vc1 = VectorClock(clocks={"repo1": 5, "repo2": 3}, repo_id="repo1")
        vc2 = VectorClock(clocks={"repo1": 3, "repo2": 7}, repo_id="repo1")
        assert vc1.compare(vc2) == CausalityRelation.CONCURRENT

    def test_happens_before(self):
        vc1 = VectorClock(clocks={"repo1": 5, "repo2": 3}, repo_id="repo1")
        vc2 = VectorClock(clocks={"repo1": 6, "repo2": 3}, repo_id="repo1")
        assert vc1.happens_before(vc2)

    def test_is_concurrent_with(self):
        vc1 = VectorClock(clocks={"repo1": 5, "repo2": 3}, repo_id="repo1")
        vc2 = VectorClock(clocks={"repo1": 3, "repo2": 7}, repo_id="repo1")
        assert vc1.is_concurrent_with(vc2)

    def test_to_dict(self):
        vc = VectorClock(clocks={"repo1": 5, "repo2": 3}, repo_id="repo1", wall_time=123.456)
        data = vc.to_dict()
        assert data["clocks"] == {"repo1": 5, "repo2": 3}
        assert data["repo_id"] == "repo1"
        assert data["wall_time"] == 123.456

    def test_from_dict(self):
        data = {
            "clocks": {"repo1": 5, "repo2": 3},
            "repo_id": "repo1",
            "wall_time": 123.456,
        }
        vc = VectorClock.from_dict(data)
        assert vc.clocks == {"repo1": 5, "repo2": 3}
        assert vc.repo_id == "repo1"
        assert vc.wall_time == 123.456


class TestCausalEvent:
    """Test causal event functionality."""

    def test_happens_before(self):
        vc1 = VectorClock(clocks={"repo1": 5, "repo2": 3}, repo_id="repo1")
        vc2 = VectorClock(clocks={"repo1": 6, "repo2": 3}, repo_id="repo1")
        event1 = CausalEvent(
            event_id="event1",
            event_type="test",
            data={},
            vector_clock=vc1,
            lamport_timestamp=LamportTimestamp(counter=1, repo_id="repo1"),
            source_repo="repo1",
        )
        event2 = CausalEvent(
            event_id="event2",
            event_type="test",
            data={},
            vector_clock=vc2,
            lamport_timestamp=LamportTimestamp(counter=2, repo_id="repo1"),
            source_repo="repo1",
        )
        assert event1.happens_before(event2)

    def test_is_concurrent_with(self):
        vc1 = VectorClock(clocks={"repo1": 5, "repo2": 3}, repo_id="repo1")
        vc2 = VectorClock(clocks={"repo1": 3, "repo2": 7}, repo_id="repo1")
        event1 = CausalEvent(
            event_id="event1",
            event_type="test",
            data={},
            vector_clock=vc1,
            lamport_timestamp=LamportTimestamp(counter=1, repo_id="repo1"),
            source_repo="repo1",
        )
        event2 = CausalEvent(
            event_id="event2",
            event_type="test",
            data={},
            vector_clock=vc2,
            lamport_timestamp=LamportTimestamp(counter=2, repo_id="repo1"),
            source_repo="repo1",
        )
        assert event1.is_concurrent_with(event2)


class TestCausalEventManager:
    """Test causal event manager functionality."""

    def test_create_event(self):
        event_manager = CausalEventManager(repo_id="test_repo")
        event = asyncio.run(event_manager.create_event("test_type", {"key": "value"}))
        assert event.event_type == "test_type"
        assert event.data["key"] == "value"
        assert event.source_repo == "test_repo"

    def test_receive_event(self):
        event_manager = CausalEventManager(repo_id="test_repo")
        # Create an initial event to establish state
        initial_event = asyncio.run(event_manager.create_event("initial", {}))
        
        # Create a new event from another repo
        vc = VectorClock(clocks={"test_repo": 1, "other_repo": 2}, repo_id="test_repo")
        other_event = CausalEvent(
            event_id="event2",
            event_type="test",
            data={},
            vector_clock=vc,
            lamport_timestamp=LamportTimestamp(counter=5, repo_id="other_repo"),
            source_repo="other_repo",
        )
        
        # Receive the event
        received_event, reordered = asyncio.run(event_manager.receive_event(other_event))
        assert received_event.event_id == "event2"

    def test_get_current_clock(self):
        event_manager = CausalEventManager(repo_id="test_repo")
        clock = event_manager.get_current_clock()
        assert isinstance(clock, VectorClock)
        assert clock.repo_id == "test_repo"

    def test_get_metrics(self):
        event_manager = CausalEventManager(repo_id="test_repo")
        metrics = event_manager.get_metrics()
        assert isinstance(metrics, dict)
        assert "events_created" in metrics
        assert "events_received" in metrics


class TestVectorClockIntegration:
    """Test integration between vector clocks and causal events."""

    def test_clocks_in_events(self):
        vc = VectorClock(clocks={"repo1": 5, "repo2": 3}, repo_id="repo1")
        ts = LamportTimestamp(counter=10, repo_id="repo1")
        event = CausalEvent(
            event_id="test_event",
            event_type="test",
            data={"message": "hello"},
            vector_clock=vc,
            lamport_timestamp=ts,
            source_repo="repo1",
        )
        
        # Ensure event has correct clocks
        assert event.vector_clock.clocks == {"repo1": 5, "repo2": 3}
        assert event.lamport_timestamp.counter == 10
        assert event.event_id == "test_event"

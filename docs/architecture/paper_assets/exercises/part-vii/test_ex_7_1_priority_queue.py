"""Tests for Exercise 7.1. Run: pytest docs/architecture/paper_assets/exercises/part-vii -k ex_7_1"""
from __future__ import annotations

import random

import pytest

from _exlib import load

m = load("ex_7_1_priority_queue")


@pytest.mark.parametrize("args, want", [
    (("test_failure", "high", 3, 0.92, 0), 1 - 1 + 1 - 1 - 0),   # the §50.2 worked example, signal D
    (("backlog", "normal", 1, 0.5, 0), 2),
    (("backlog", "normal", 0, 0.5, 0), 2),                        # no target files counts as one
    (("exploration", "low", 5, 0.95, 0), 4 + 1 + 2 - 1),
    (("ai_miner", "critical", 2, 0.9, 7), 3 - 3 + 1 - 1 - 3),      # credit capped at 3; 0.9 earns the bonus
    (("not_a_source", "normal", 1, 0.0, 0), 99),
    (("runtime_health", "unknown_urgency", 4, 0.89, 1), 6 + 0 + 1 - 0 - 1),
])
def test_priority(args, want):
    assert m.priority(*args) == want


def test_queue_orders_by_priority_then_arrival():
    q = m.DispatchQueue()
    for item, p in [("a", 5), ("b", 1), ("c", 5), ("d", 1), ("e", 0)]:
        q.push(item, p)
    assert len(q) == 5 and q.peek() == "e"
    assert [q.pop() for _ in range(5)] == ["e", "b", "d", "a", "c"]
    assert len(q) == 0 and q.peek() is None
    with pytest.raises(IndexError):
        q.pop()


def test_queue_never_compares_items():
    q = m.DispatchQueue()
    q.push({"op": 1}, 2)
    q.push({"op": 2}, 2)          # dicts are not orderable: a tie must not fall through to them
    assert q.pop() == {"op": 1}


def test_queue_matches_stable_sort_on_random_input():
    rng = random.Random(7)
    q, pushed = m.DispatchQueue(), []
    for i in range(500):
        p = rng.randint(-3, 8)
        q.push(i, p)
        pushed.append((p, i))
    assert [q.pop() for _ in range(500)] == [i for _, i in sorted(pushed, key=lambda t: t[0])]


@pytest.mark.oracle
def test_constants_match_the_real_router():
    u = pytest.importorskip("backend.core.ouroboros.governance.intake.unified_intake_router")
    assert m.PRIORITY_MAP == u._PRIORITY_MAP
    assert m.URGENCY_BOOST == u._URGENCY_BOOST

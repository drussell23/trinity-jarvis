"""Tests for Exercise 122.2: the reach grid."""
from __future__ import annotations

import random

from _exlib import load

m = load("ex_122_2_reach_grid")


def search(calls, start):
    seen, todo = set(), list(calls[start])
    while todo:
        b = todo.pop()
        if b not in seen:
            seen.add(b)
            todo.extend(calls[b])
    return seen


def test_a_chain_and_a_cycle():
    assert m.grid([[1], [2], []]) == [0b110, 0b100, 0]
    assert m.grid([[1], [0], [0]]) == [0b11, 0b11, 0b11]
    assert m.grid([[0], []]) == [0b1, 0]
    assert m.grid([]) == []


def test_random_graphs_match_a_plain_search():
    rng = random.Random(122)
    for _ in range(60):
        n = rng.randint(1, 25)
        calls = [[rng.randrange(n) for _ in range(rng.randint(0, 3))] for _ in range(n)]
        rows = m.grid(calls)
        for a in range(n):
            assert rows[a] == sum(1 << b for b in search(calls, a))
        b = rng.randrange(n)
        assert m.affected(rows, b) == [a for a in range(n) if b in search(calls, a)]


def test_a_long_chain_does_not_overflow():
    n = 5000
    rows = m.grid([[i + 1] if i + 1 < n else [] for i in range(n)])
    assert rows[0] == (1 << n) - 2 and rows[-1] == 0


def test_the_sizes_in_the_paper():
    assert m.grid_bytes(9913) == 9913 * 1240 == 12_292_120
    assert round(m.grid_bytes(155_841) / 1e9, 1) == 3.0
    n = m.largest(64_000_000)
    assert 22_600 <= n <= 22_650
    assert m.grid_bytes(n) <= 64_000_000 < m.grid_bytes(n + 1)
    assert m.largest(0) == 0 and m.largest(1) == 1

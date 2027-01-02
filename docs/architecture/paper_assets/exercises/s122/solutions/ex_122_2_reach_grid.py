"""Exercise 122.2 (reference solution): the whole codebase in one glance (§122.7, idea 4).

Each function calls others. Entry b is in row a when a change to b can reach a: when a calls b,
directly or through others. A row is one Python int used as a set of bits. Run:

    pytest docs/architecture/paper_assets/exercises/s122 -k ex_122_2
"""
from __future__ import annotations


def grid(calls: list[list[int]]) -> list[int]:
    """rows[a] has bit b set when a reaches b in one or more calls. calls[a] lists what a calls.

    a's own bit is set only when a lies on a cycle (or calls itself). Cycles must be handled, and a
    chain of 5,000 calls must not overflow the stack.
    """
    rows = [0] * len(calls)
    for a, outs in enumerate(calls):
        for b in outs:
            rows[a] |= 1 << b
    callers: list[set[int]] = [set() for _ in calls]
    for a, outs in enumerate(calls):
        for b in outs:
            callers[b].add(a)
    work = list(range(len(calls)))
    queued = [True] * len(calls)
    while work:                                  # a row that grew is handed to its callers again
        b = work.pop()
        queued[b] = False
        for a in callers[b]:
            grown = rows[a] | rows[b]
            if grown != rows[a]:
                rows[a] = grown
                if not queued[a]:
                    queued[a] = True
                    work.append(a)
    return rows


def affected(rows: list[int], changed: int) -> list[int]:
    """Every entry a change to `changed` can reach, in order: the column, read from the rows."""
    return [a for a, row in enumerate(rows) if row >> changed & 1]


def grid_bytes(n: int) -> int:
    """Bytes of an n by n grid whose rows are each rounded up to whole bytes."""
    return n * ((n + 7) // 8)


def largest(budget_bytes: int) -> int:
    """The largest n whose grid fits in the budget (0 when not even one entry fits)."""
    low, high = 0, 1
    while grid_bytes(high) <= budget_bytes:
        high *= 2
    while high - low > 1:
        mid = (low + high) // 2
        low, high = (mid, high) if grid_bytes(mid) <= budget_bytes else (low, mid)
    return low

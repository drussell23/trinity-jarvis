"""Exercise 122.2: the whole codebase in one glance (§122.7, idea 4).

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
    raise NotImplementedError


def affected(rows: list[int], changed: int) -> list[int]:
    """Every entry a change to `changed` can reach, in order: the column, read from the rows."""
    raise NotImplementedError


def grid_bytes(n: int) -> int:
    """Bytes of an n by n grid whose rows are each rounded up to whole bytes."""
    raise NotImplementedError


def largest(budget_bytes: int) -> int:
    """The largest n whose grid fits in the budget (0 when not even one entry fits)."""
    raise NotImplementedError

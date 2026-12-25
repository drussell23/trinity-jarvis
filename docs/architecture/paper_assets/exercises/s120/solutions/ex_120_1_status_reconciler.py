"""Exercise 120.1 — a status-checklist reconciler (§120.16, §120.17). Reference solution.

§120 gives every one of the 212 design items two statuses: the one the 9 December checklist gave
it and the one the recheck found at 6cb13aea1b. Tables 120-21 and 120-22 summarise them as tallies
and as a list of moves. Write the reconciler that turns rows into those tables, builds the full
transition matrix, and says which moves go backwards under a declared order of the status words.

The paper's tables are copied below. Nothing here reads JARVIS code: the source is the paper.
Run the tests with
    pytest docs/architecture/paper_assets/exercises/s120 -k ex_120_1
Use only the standard library.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Mapping, Sequence, Tuple

MERGED = "merged"
BUILT = "built, not merged"
PARTLY = "partly done"
DESIGN = "design only"
NOT_STARTED = "not started"
UNVERIFIED = "unverified"

#: The status words of Table 120-1 that an item can hold, in the order of Table 120-21's columns.
STATUSES: Tuple[str, ...] = (MERGED, BUILT, PARTLY, DESIGN, NOT_STARTED, UNVERIFIED)

#: A declared order: a move to a lower rank is backwards. "Built, not merged" and "partly done"
#: share a rank, so a move between them is sideways. "Unverified" has no rank.
RANK: Dict[str, int] = {NOT_STARTED: 0, DESIGN: 1, PARTLY: 2, BUILT: 2, MERGED: 3}

#: Table 120-21, the 9 December reading, by set.
DEC9: Dict[str, Dict[str, int]] = {
    "cockpit": {MERGED: 4, BUILT: 22, PARTLY: 21, DESIGN: 10, NOT_STARTED: 23, UNVERIFIED: 1},
    "north_star": {MERGED: 12, BUILT: 8, PARTLY: 11, DESIGN: 9, NOT_STARTED: 14, UNVERIFIED: 0},
    "memory_sovereign": {MERGED: 17, BUILT: 0, PARTLY: 16, DESIGN: 8, NOT_STARTED: 36, UNVERIFIED: 0},
}

#: Table 120-20 / 120-21, the reading verified on 23 December, by set.
DEC23: Dict[str, Dict[str, int]] = {
    "cockpit": {MERGED: 23, BUILT: 1, PARTLY: 30, DESIGN: 10, NOT_STARTED: 16, UNVERIFIED: 1},
    "north_star": {MERGED: 18, BUILT: 1, PARTLY: 17, DESIGN: 7, NOT_STARTED: 11, UNVERIFIED: 0},
    "memory_sovereign": {MERGED: 23, BUILT: 4, PARTLY: 22, DESIGN: 6, NOT_STARTED: 22, UNVERIFIED: 0},
}

#: Table 120-22, the 60 moves: (9 December, 23 December) -> count, by set.
CHANGES: Dict[str, Dict[Tuple[str, str], int]] = {
    "cockpit": {(BUILT, MERGED): 15, (NOT_STARTED, PARTLY): 7, (BUILT, PARTLY): 6, (PARTLY, MERGED): 4},
    "north_star": {(BUILT, MERGED): 6, (NOT_STARTED, PARTLY): 3, (BUILT, PARTLY): 1, (DESIGN, PARTLY): 2},
    "memory_sovereign": {(NOT_STARTED, PARTLY): 5, (NOT_STARTED, MERGED): 6, (DESIGN, PARTLY): 1,
                         (NOT_STARTED, BUILT): 3, (DESIGN, BUILT): 1},
}

#: §120.17's stricter reading, as moves from the verified reading of all 212 items: North Star 9,
#: 20 and 21 and Memory Sovereign 2, 55 and 57 back to not started; Memory Sovereign 71 to design only.
STRICTER: Dict[Tuple[str, str], int] = {(PARTLY, NOT_STARTED): 6, (PARTLY, DESIGN): 1}


@dataclass(frozen=True)
class Row:
    """One item: its identifier and its two statuses."""
    item: str
    old: str
    new: str


def _check(status: str) -> None:
    if status not in STATUSES:
        raise ValueError(f"unknown status {status!r}")


def rows_from_tables(old_totals: Mapping[str, int], changes: Mapping[Tuple[str, str], int],
                     prefix: str = "") -> List[Row]:
    """See the starter: rows consistent with a tally and a list of moves."""
    left = {s: 0 for s in STATUSES}
    for s, k in old_totals.items():
        _check(s)
        left[s] = k
    rows: List[Row] = []
    for (old, new), k in changes.items():
        _check(old)
        _check(new)
        if old == new or k < 0:
            raise ValueError(f"not a move: {old!r} -> {new!r} x {k}")
        left[old] -= k
        if left[old] < 0:
            raise ValueError(f"more items leave {old!r} than it had")
        base = len(rows)
        rows.extend([Row(f"{prefix}{base + i + 1}", old, new) for i in range(k)])
    for s in STATUSES:                       # what no move took stays where it was
        base = len(rows)
        rows.extend([Row(f"{prefix}{base + i + 1}", s, s) for i in range(left[s])])
    return rows


def tally(rows: Sequence[Row], side: str) -> Dict[str, int]:
    """See the starter."""
    if side not in ("old", "new"):
        raise ValueError("side is 'old' or 'new'")
    out = {s: 0 for s in STATUSES}
    for r in rows:
        status = getattr(r, side)
        _check(status)
        out[status] += 1
    return out


def transitions(rows: Sequence[Row]) -> Dict[Tuple[str, str], int]:
    """See the starter."""
    out: Dict[Tuple[str, str], int] = {}
    for r in rows:
        if r.old != r.new:
            out[(r.old, r.new)] = out.get((r.old, r.new), 0) + 1
    return out


def matrix(rows: Sequence[Row], order: Sequence[str] = STATUSES) -> List[List[int]]:
    """See the starter."""
    index = {s: i for i, s in enumerate(order)}
    m = [[0] * len(order) for _ in order]
    for r in rows:
        if r.old not in index or r.new not in index:
            raise ValueError(f"{r.item}: a status outside the declared order")
        m[index[r.old]][index[r.new]] += 1
    return m


def moves_against(rows: Sequence[Row], rank: Mapping[str, int] = RANK) -> Dict[str, List[str]]:
    """See the starter."""
    out: Dict[str, List[str]] = {"backward": [], "sideways": [], "unranked": []}
    for r in rows:
        if r.old == r.new:
            continue
        if r.old not in rank or r.new not in rank:
            out["unranked"].append(r.item)
        elif rank[r.new] < rank[r.old]:
            out["backward"].append(r.item)
        elif rank[r.new] == rank[r.old]:
            out["sideways"].append(r.item)
    return {k: sorted(v) for k, v in out.items()}


def apply_changes(old_totals: Mapping[str, int], changes: Mapping[Tuple[str, str], int]) -> Dict[str, int]:
    """See the starter."""
    out = {s: 0 for s in STATUSES}
    for s, k in old_totals.items():
        _check(s)
        out[s] = k
    for (old, new), k in changes.items():
        _check(old)
        _check(new)
        out[old] -= k
        out[new] += k
    if any(v < 0 for v in out.values()):
        raise ValueError("a count fell below zero")
    return out

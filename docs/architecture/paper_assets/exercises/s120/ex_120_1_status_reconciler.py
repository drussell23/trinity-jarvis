"""Exercise 120.1 — a status-checklist reconciler (§120.16, §120.17).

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


def rows_from_tables(old_totals: Mapping[str, int], changes: Mapping[Tuple[str, str], int],
                     prefix: str = "") -> List[Row]:
    """Rows consistent with a tally and a list of moves.

    For each ``(old, new) -> k`` in *changes*, k rows move from *old* to *new*; every item of
    *old_totals* that no move takes stays where it was. Items are named ``f"{prefix}{n}"`` with n
    counting from 1 in a deterministic order (moves first, in the order given, then the items that
    stay, in STATUSES order).

    Raises ValueError when a status is not in STATUSES, when a move has old == new or a negative
    count, or when more items leave a status than *old_totals* gives it.
    O(total items).
    """
    raise NotImplementedError


def tally(rows: Sequence[Row], side: str) -> Dict[str, int]:
    """Count the rows by their ``old`` or ``new`` status (*side* is "old" or "new").

    Every status of STATUSES is a key, zero included. ValueError for any other *side*. O(n).
    """
    raise NotImplementedError


def transitions(rows: Sequence[Row]) -> Dict[Tuple[str, str], int]:
    """``(old, new) -> count`` for the rows whose status changed; unchanged rows are left out. O(n)."""
    raise NotImplementedError


def matrix(rows: Sequence[Row], order: Sequence[str] = STATUSES) -> List[List[int]]:
    """The full transition matrix: ``M[i][j]`` counts rows with old == order[i] and new == order[j].

    The diagonal holds the rows that did not move. ValueError when a row holds a status not in
    *order*. O(n + k*k) for k statuses.
    """
    raise NotImplementedError


def moves_against(rows: Sequence[Row], rank: Mapping[str, int] = RANK) -> Dict[str, List[str]]:
    """Classify every row that changed status under the declared *rank*.

    Returns ``{"backward": [...], "sideways": [...], "unranked": [...]}``, each a sorted list of
    item identifiers: backward when rank[new] < rank[old]; sideways when the ranks are equal (the
    statuses differ); unranked when either status has no rank. Rows that did not move are in no
    list. O(n log n).
    """
    raise NotImplementedError


def apply_changes(old_totals: Mapping[str, int], changes: Mapping[Tuple[str, str], int]) -> Dict[str, int]:
    """The tally after *changes*: for each status, subtract the moves that leave it and add those
    that enter it (§120 Problem 2 by machine).

    Every status of STATUSES is a key. ValueError when a count would fall below zero or a status
    is unknown. O(k + m) for k statuses and m kinds of move.
    """
    raise NotImplementedError

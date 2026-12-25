"""Exercise 118.2: held futures. Admission by effect class and memory, expiry by a heap, a
digest-checked commit that cancels every sibling, the stop control and the discard test.

Sections §118.4, §118.7, §118.8, §118.9 and §118.10. As a whole Prepared Futures is design only
at 6cb13aea1b: the clone store, the swap and the discard are missing there (§118.7, steps 4, 7
and 8). LOCKED: only undoable work is prepared (L2), and the effect classes A to F (L5), of which
only A (local read) and B (private write) are prepared ahead. Everything else here is PROPOSED,
and the rules marked "this exercise's rule" are choices §118 leaves open. The merged patterns
§118.7 points to are consent bound to exact content and used once
(backend/core/consent_lattice.py:127-164, ``Receipt``), memory admission (``may_load``,
backend/core/memory_budget_broker.py:1282) and stopping at safe points
(backend/core/app_hands.py:40-42). Real clones, real files and the card are left out: a future
is a record, and the caller passes the digests it reads now. Run the tests with
    pytest docs/architecture/paper_assets/exercises/s118 -k ex_118_2
Use only the standard library.
"""
from __future__ import annotations

import heapq
import itertools
from dataclasses import dataclass
from typing import Dict, List, Mapping, Set, Tuple

CLASSES = ("A", "B", "C", "D", "E", "F")    # §118.8 (LOCKED, L5)
PREPARABLE = frozenset({"A", "B"})          # the only classes prepared ahead
GB_SLACK = 1e-9

COMMITTED = "committed"          # every input matched: swap the new file in, keep the old one
PLACED_BESIDE = "placed_beside"  # matched, but the target is open in an app that may autosave
STALE = "stale"                  # an input changed: commit nothing, say what changed
GONE = "gone"                    # not held: expired, discarded, stopped, or already used


@dataclass(frozen=True)
class Future:
    fid: str
    card: str
    cls: str
    gb: float
    expires_at: float
    inputs: Mapping[str, str]          # path -> digest recorded when the clone was made


@dataclass(frozen=True)
class Outcome:
    status: str
    changed: Tuple[str, ...] = ()      # inputs whose digest differs now, sorted
    discarded: Tuple[str, ...] = ()    # every future the signal removed, sorted


class FutureStore:
    """Futures held for cards, under a memory budget in GB.

    A future is alive while ``now < expires_at``; at ``now >= expires_at`` it has expired (the
    same convention as ``Receipt.satisfies``: ``now < self.until``)."""

    def __init__(self, budget_gb: float) -> None:
        """ValueError unless budget_gb > 0. The store starts empty and not stopped."""
        raise NotImplementedError

    @property
    def used_gb(self) -> float:
        """The GB held now (0.0 exactly when nothing is held)."""
        raise NotImplementedError

    def held(self) -> frozenset:
        """The ids held now."""
        raise NotImplementedError

    def expire(self, now: float) -> List[str]:
        """Remove every future with ``expires_at <= now`` and return their ids, earliest deadline
        first (equal deadlines in the order they were prepared). A future already removed by a
        commit or a stop must not reappear here, and an id that is reused must not be expired by its
        old deadline. O(log n) amortised per future removed: use a heap with lazy deletion."""
        raise NotImplementedError

    def prepare(self, fid: str, card: str, cls: str, gb: float, now: float, lifetime_s: float,
                inputs: Mapping[str, str]) -> bool:
        """Hold a future for *card* that expires at ``now + lifetime_s``; True when admitted.

        ValueError if gb <= 0 or lifetime_s <= 0. First ``expire(now)``. Then ValueError if *fid*
        is still held. Return False, holding nothing, when: the store is stopped; *cls* is not in
        PREPARABLE (C, D, E, F and anything unknown are never prepared); or ``used_gb + gb`` exceeds
        the budget (beyond GB_SLACK). Memory is a stop and not a cost (§118.9): a refusal never
        evicts another future. *inputs* is copied. O(log n)."""
        raise NotImplementedError

    def commit(self, fid: str, now: float, current: Mapping[str, str],
               autosave_open: bool = False) -> Outcome:
        """The signal for *fid* at *now*. It starts a commit and is not the commit (§118.7).

        First ``expire(now)``. Not held: ``Outcome(GONE)`` and nothing else changes. Otherwise
        compare every recorded input digest with ``current`` (a path missing from ``current`` has
        changed). Then remove *fid* and every sibling on its card (this exercise's rule: one signal
        closes the card, whatever the check finds). Return, with ``discarded`` = the removed ids
        sorted: STALE with the changed paths sorted, if any changed; else PLACED_BESIDE if
        *autosave_open*; else COMMITTED. A second commit of the same id is GONE: used once.
        O(inputs + siblings + log n)."""
        raise NotImplementedError

    def stop(self) -> List[str]:
        """The stop control (§118.10): stop the feature and delete every held future; return their
        ids sorted. It needs no owner proof. While stopped, ``prepare`` returns False."""
        raise NotImplementedError

    def resume(self, owner_proof: bool) -> bool:
        """Turn the feature on again only when *owner_proof*; return whether it is on now."""
        raise NotImplementedError


def discard_test(before: Mapping[str, object], after: Mapping[str, object]) -> Set[str]:
    """§118.8 trap 4: the keys of a snapshot (file digests, recent items, clipboard, open
    connections, windows) whose state differs after a discard: added, removed, or with another
    value. A key whose value is None on one side and absent on the other differs. O(keys)."""
    raise NotImplementedError

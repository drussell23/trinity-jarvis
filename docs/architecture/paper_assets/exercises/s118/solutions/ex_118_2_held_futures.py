"""Exercise 118.2 (reference solution): held futures. Admission by effect class and memory, expiry by
a heap, a digest-checked commit that cancels every sibling, the stop control and the discard test.

Sections §118.4, §118.7, §118.8, §118.9 and §118.10. Prepared Futures is design only at
6cb13aea1b; the classes are LOCKED (L5) and so is "only undoable work is prepared" (L2); the rest
is PROPOSED. Run the tests with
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

_MISSING = object()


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
    def __init__(self, budget_gb: float) -> None:
        if budget_gb <= 0:
            raise ValueError("the budget must be positive")
        self.budget_gb = budget_gb
        self.stopped = False
        self._held: Dict[str, Tuple[Future, int]] = {}   # fid -> (future, heap sequence)
        self._cards: Dict[str, Set[str]] = {}
        self._heap: List[Tuple[float, int, str]] = []
        self._seq = itertools.count()
        self._used = 0.0

    @property
    def used_gb(self) -> float:
        return self._used

    def held(self) -> frozenset:
        return frozenset(self._held)

    def _remove(self, fid: str) -> None:
        fut, _ = self._held.pop(fid)
        self._used -= fut.gb
        siblings = self._cards[fut.card]
        siblings.discard(fid)
        if not siblings:
            del self._cards[fut.card]
        if not self._held:
            self._used = 0.0          # no drift from float sums once nothing is held

    def expire(self, now: float) -> List[str]:
        """Drop every future whose time has come (expires_at <= now), oldest deadline first."""
        out = []
        while self._heap and self._heap[0][0] <= now:
            _, seq, fid = heapq.heappop(self._heap)
            # Lazy deletion: a heap entry for a future already removed (or a reused fid) is skipped.
            if fid in self._held and self._held[fid][1] == seq:
                self._remove(fid)
                out.append(fid)
        return out

    def _admissible(self, cls: str, gb: float) -> bool:
        # Memory is a stop, not a cost (§118.9): refuse, never evict another future to make room.
        return (not self.stopped and cls in PREPARABLE
                and self._used + gb <= self.budget_gb + GB_SLACK)

    def prepare(self, fid: str, card: str, cls: str, gb: float, now: float, lifetime_s: float,
                inputs: Mapping[str, str]) -> bool:
        if gb <= 0 or lifetime_s <= 0:
            raise ValueError("gb and lifetime_s must be positive")
        self.expire(now)               # release what has expired before judging the budget
        if fid in self._held:
            raise ValueError(f"{fid!r} is already held")
        if not self._admissible(cls, gb):
            return False
        seq = next(self._seq)
        fut = Future(fid, card, cls, gb, now + lifetime_s, dict(inputs))
        self._held[fid] = (fut, seq)
        self._cards.setdefault(card, set()).add(fid)
        heapq.heappush(self._heap, (fut.expires_at, seq, fid))
        self._used += gb
        return True

    def _discard_card(self, card: str) -> Tuple[str, ...]:
        fids = tuple(sorted(self._cards.get(card, ())))
        for fid in fids:
            self._remove(fid)
        return fids

    def commit(self, fid: str, now: float, current: Mapping[str, str],
               autosave_open: bool = False) -> Outcome:
        """The signal starts a commit; it is not the commit (§118.7)."""
        self.expire(now)
        if fid not in self._held:
            return Outcome(GONE)
        fut, _ = self._held[fid]
        changed = tuple(sorted(p for p, d in fut.inputs.items() if current.get(p) != d))
        discarded = self._discard_card(fut.card)   # one signal closes the card
        if changed:
            return Outcome(STALE, changed, discarded)
        return Outcome(PLACED_BESIDE if autosave_open else COMMITTED, (), discarded)

    def stop(self) -> List[str]:
        """Turn the feature off and delete every held clone. Needs no owner proof."""
        self.stopped = True
        gone = sorted(self._held)
        for fid in gone:
            self._remove(fid)
        self._heap.clear()
        return gone

    def resume(self, owner_proof: bool) -> bool:
        """Turn it on again, only with owner proof."""
        if owner_proof:
            self.stopped = False
        return not self.stopped


def discard_test(before: Mapping[str, object], after: Mapping[str, object]) -> Set[str]:
    """Every key whose state differs: added, removed or changed. Empty means no trace."""
    keys = set(before) | set(after)
    return {k for k in keys if before.get(k, _MISSING) != after.get(k, _MISSING)}

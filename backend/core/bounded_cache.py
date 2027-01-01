"""
bounded_cache - a least-recently-used cache whose size somebody else says.

WHY
---
2026-12-28 (measured): ``asr_bias_tiers`` remembered what it worked out about
the dictionary under ``id()`` of the set it was handed, in a table nothing
ever emptied. Every rebuild of the recogniser's list handed it a new set:
no lookup was ever answered from the cache, and every set was kept for good
(8 MB a rebuild, 104 MB in seven spoken turns).

WHAT
----
:class:`BoundedCache` keeps at most as many answers as its ``max_entries``
says WHEN ASKED (a callable: the policy is read, never a number written
here), drops the one unused longest, and counts what it did
(:meth:`BoundedCache.stats`). With no size to go by -- the callable raises,
or says nothing above 0 -- it keeps nothing and every answer is made again:
slower, never wrong, never unbounded.

A key says WHAT is asked about (a digest of the words, the word itself),
never which object it was asked with. Thread-safe; an answer is made outside
the lock, so making one may ask the cache for another (two threads may make
the same answer once each: both are right). NEVER raises of its own: an
error making an answer is the caller's, and that answer is not kept.
"""
from __future__ import annotations

import threading
from collections import OrderedDict
from typing import Any, Callable, Dict, Hashable

_MISSING = object()


class BoundedCache:
    """At most ``max_entries()`` answers, the one unused longest dropped first."""

    def __init__(self, max_entries: Callable[[], int]) -> None:
        self._max_entries = max_entries
        self._lock = threading.Lock()
        self._held: "OrderedDict[Hashable, Any]" = OrderedDict()
        self._hits = self._misses = self._evictions = 0

    def _limit(self) -> int:
        try:
            found = self._max_entries()
        except Exception:  # noqa: BLE001 -- no size to go by: nothing is kept
            return 0
        if isinstance(found, bool) or not isinstance(found, int):
            return 0
        return max(found, 0)

    def get(self, key: Hashable, make: Callable[[], Any]) -> Any:
        """The answer kept under *key*, or ``make()`` -- kept, if there is room to keep anything."""
        with self._lock:
            found = self._held.get(key, _MISSING)
            if found is not _MISSING:
                self._held.move_to_end(key)
                self._hits += 1
                return found
            self._misses += 1
        made = make()
        self._keep(key, made)
        return made

    def _keep(self, key: Hashable, made: Any) -> None:
        limit = self._limit()
        with self._lock:
            if limit:
                self._held[key] = made
            while len(self._held) > limit:
                self._held.popitem(last=False)
                self._evictions += 1

    def stats(self) -> Dict[str, int]:
        """Lookups answered from the cache and not, answers dropped for room, how many are kept, and of how many."""
        limit = self._limit()
        with self._lock:
            return {"hits": self._hits, "misses": self._misses, "evictions": self._evictions,
                    "size": len(self._held), "max_entries": limit}

    def clear(self) -> None:
        """Nothing kept, nothing counted."""
        with self._lock:
            self._held.clear()
            self._hits = self._misses = self._evictions = 0


__all__ = ["BoundedCache"]

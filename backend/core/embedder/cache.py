"""Vectors a client has already been given, so that a hit needs no process.

Bounded by bytes; the least recently used go first. Keys are
:meth:`VectorSpace.key` digests: no text is kept, and vectors of two spaces
never meet. Safe from any thread.
"""
from __future__ import annotations

import threading
from collections import OrderedDict
from typing import Optional

import numpy as np

#: What one entry costs besides its numbers: the key, the array object, the slot.
ENTRY_BYTES = 256


class VectorCache:
    def __init__(self, limit_bytes: int) -> None:
        self._limit, self.bytes = limit_bytes, 0
        self._held: "OrderedDict[bytes, np.ndarray]" = OrderedDict()
        self._guard = threading.Lock()

    def get(self, key: bytes) -> Optional[np.ndarray]:
        with self._guard:
            found = self._held.get(key)
            if found is not None:
                self._held.move_to_end(key)
            return found

    def put(self, key: bytes, vector: np.ndarray) -> None:
        cost = vector.nbytes + ENTRY_BYTES
        if cost > self._limit:
            return
        kept = np.array(vector)  # its own copy: a row would keep its whole table
        kept.flags.writeable = False
        with self._guard:
            self._drop(key)
            self._held[key] = kept
            self.bytes += cost
            while self.bytes > self._limit:
                self._drop(next(iter(self._held)))

    def _drop(self, key: bytes) -> None:
        gone = self._held.pop(key, None)
        if gone is not None:
            self.bytes -= gone.nbytes + ENTRY_BYTES

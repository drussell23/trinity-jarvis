"""The client's vectors: bounded by bytes, the least used go first, no text kept."""
from __future__ import annotations

import threading

import numpy as np
import pytest

from backend.core.embedder.cache import ENTRY_BYTES, VectorCache

ONE = 8 * 4 + ENTRY_BYTES


def _row(n):
    return np.full(8, n, np.float32)


def _key(n):
    return bytes([n]) * 32


def test_what_was_put_is_found_and_the_rest_is_not():
    cache = VectorCache(10 * ONE)
    cache.put(_key(1), _row(1))
    assert np.array_equal(cache.get(_key(1)), _row(1)) and cache.get(_key(2)) is None


def test_it_never_holds_more_than_its_bytes_and_drops_the_least_used():
    cache = VectorCache(3 * ONE)
    for n in (1, 2, 3):
        cache.put(_key(n), _row(n))
    cache.get(_key(1))
    cache.put(_key(4), _row(4))
    assert cache.bytes == 3 * ONE
    assert [n for n in (1, 2, 3, 4) if cache.get(_key(n)) is not None] == [1, 3, 4]


def test_putting_the_same_key_again_counts_once():
    cache = VectorCache(3 * ONE)
    for n in (1, 2):
        cache.put(_key(1), _row(n))
    assert cache.bytes == ONE and np.array_equal(cache.get(_key(1)), _row(2))


def test_a_vector_larger_than_the_cache_is_not_kept_and_evicts_nothing():
    cache = VectorCache(2 * ONE)
    cache.put(_key(1), _row(1))
    cache.put(_key(2), np.zeros(4096, np.float32))
    assert cache.get(_key(1)) is not None and cache.get(_key(2)) is None


def test_one_row_does_not_keep_its_whole_table_alive():
    table = np.zeros((1000, 8), np.float32)
    cache = VectorCache(10 * ONE)
    cache.put(_key(1), table[3])
    assert cache.get(_key(1)).base is None


def test_a_found_vector_cannot_be_changed_for_the_next_caller():
    cache = VectorCache(10 * ONE)
    cache.put(_key(1), _row(1))
    with pytest.raises(ValueError):
        cache.get(_key(1))[0] = 5


def test_several_threads_leave_the_count_right():
    cache, wrong = VectorCache(20 * ONE), []

    def work(seed):
        try:
            for i in range(2000):
                cache.put(_key((seed * 7 + i) % 60), _row(i))
                cache.get(_key(i % 60))
        except Exception as exc:  # noqa: BLE001
            wrong.append(exc)
    threads = [threading.Thread(target=work, args=(n,)) for n in range(4)]
    [t.start() for t in threads], [t.join(30) for t in threads]
    held = sum(cache.get(_key(n)) is not None for n in range(60))
    assert not wrong and cache.bytes == held * ONE <= 20 * ONE

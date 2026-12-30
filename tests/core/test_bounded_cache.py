"""A least-recently-used cache whose size somebody else says: it keeps at most that many,
drops the one unused longest, counts what it did, and never fails because the size could not be read."""
from __future__ import annotations

import threading

import pytest

from backend.core.bounded_cache import BoundedCache


def counting():
    made = []

    def make(value):
        return lambda: made.append(value) or value
    return made, make


def test_a_value_is_made_once_and_then_answered_from_the_cache():
    made, make = counting()
    cache = BoundedCache(lambda: 4)
    assert [cache.get("a", make(1)), cache.get("a", make(2)), cache.get("a", make(3))] == [1, 1, 1]
    assert made == [1] and cache.stats() == {"hits": 2, "misses": 1, "evictions": 0, "size": 1, "max_entries": 4}


def test_a_value_that_is_nothing_is_still_a_value():
    made, make = counting()
    cache = BoundedCache(lambda: 4)
    assert cache.get("a", make(None)) is None and cache.get("a", make(7)) is None and made == [None]


def test_over_its_size_the_one_unused_longest_goes_and_a_hit_is_a_use():
    made, make = counting()
    cache = BoundedCache(lambda: 2)
    cache.get("a", make("a1"))
    cache.get("b", make("b1"))
    cache.get("a", make("a2"))                                       # a hit: "b" is now the one unused longest
    cache.get("c", make("c1"))                                       # ... and goes
    assert cache.get("a", make("a3")) == "a1" and cache.get("b", make("b2")) == "b2"
    assert cache.stats() == {"hits": 2, "misses": 4, "evictions": 2, "size": 2, "max_entries": 2}


def test_the_size_is_asked_for_each_time_so_a_smaller_one_takes_hold():
    size = {"now": 3}
    cache = BoundedCache(lambda: size["now"])
    for key in "abc":
        cache.get(key, lambda: key)
    size["now"] = 1
    cache.get("d", lambda: "d")
    assert cache.stats()["size"] == 1 and cache.stats()["evictions"] == 3 and cache.get("d", lambda: "again") == "d"


def _refuses():
    raise ValueError("the policy does not hold")


@pytest.mark.parametrize("size", [lambda: 0, lambda: -3, _refuses, lambda: "many", lambda: True, lambda: 2.5])
def test_with_no_size_to_go_by_nothing_is_kept_and_every_answer_is_made(size):
    made, make = counting()
    cache = BoundedCache(size)
    assert [cache.get("a", make(1)), cache.get("a", make(2))] == [1, 2] and made == [1, 2]
    assert cache.stats() == {"hits": 0, "misses": 2, "evictions": 0, "size": 0, "max_entries": 0}


def test_a_value_that_could_not_be_made_is_not_kept_and_the_error_is_the_callers():
    cache = BoundedCache(lambda: 4)
    with pytest.raises(KeyError):
        cache.get("a", lambda: {}["missing"])
    assert cache.get("a", lambda: "made") == "made" and cache.stats()["misses"] == 2 and cache.stats()["size"] == 1


def test_making_a_value_may_ask_the_cache_for_another():
    cache = BoundedCache(lambda: 4)
    assert cache.get("outer", lambda: cache.get("inner", lambda: 2) * 10) == 20
    assert cache.get("inner", lambda: 99) == 2 and cache.stats()["size"] == 2


def test_cleared_it_holds_nothing_and_counts_from_nothing():
    cache = BoundedCache(lambda: 4)
    cache.get("a", lambda: 1)
    cache.get("a", lambda: 1)
    cache.clear()
    assert cache.stats() == {"hits": 0, "misses": 0, "evictions": 0, "size": 0, "max_entries": 4}
    assert cache.get("a", lambda: 5) == 5


def test_asked_from_many_threads_it_never_holds_more_than_its_size_and_counts_every_ask():
    cache = BoundedCache(lambda: 8)
    start = threading.Barrier(8)

    def ask(worker):
        start.wait()
        for i in range(400):
            assert cache.get((worker + i) % 40, lambda i=i: (worker + i) % 40) == (worker + i) % 40
    threads = [threading.Thread(target=ask, args=(n,)) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    found = cache.stats()
    assert found["size"] == 8 and found["hits"] + found["misses"] == 8 * 400

"""memory_retainers: who holds an object, as text -- the container that will not let it go."""
from __future__ import annotations

import gc
import sys
import weakref

import pytest

from backend.core import memory_retainers as mr

RAW = {"max_depth": 8, "width": 32, "budget_s": 30, "scan_items": 1000, "label_chars": 60}
LIMITS = mr.parse(RAW)
ME = __name__


class Blob:
    """What leaks."""


class Cache:
    def __init__(self):
        self.entries = {}


_LEAK: list = []
_CACHE = Cache()
_BY_ID: dict = {}


@pytest.fixture(autouse=True)
def _emptied():
    yield
    _LEAK.clear()
    _CACHE.entries.clear()
    _BY_ID.clear()


def _paths(targets, limits=LIMITS, **more):
    return mr.paths(targets, limits, **more)


def test_a_module_global_list_is_named_with_its_length():
    _LEAK.extend(Blob() for _ in range(3))
    assert _paths([_LEAK[-1]]) == [f"module {ME}._LEAK -> list[3] -> {ME}.Blob"]


def test_an_attribute_of_an_object_is_named_as_the_class_writes_it():
    _CACHE.entries["newest"] = Blob()
    assert _paths([_CACHE.entries["newest"]]) == [f"module {ME}._CACHE -> {ME}.Cache.entries -> dict[1].newest -> {ME}.Blob"]


def test_a_key_that_is_not_a_name_is_told_by_its_type_never_its_value():
    _BY_ID[("a private", "key")] = Blob()
    said = _paths(list(_BY_ID.values()))[0]
    assert said == f"module {ME}._BY_ID -> dict[1][tuple] -> {ME}.Blob" and "private" not in said


def test_a_dict_too_large_to_search_is_named_without_the_key():
    _BY_ID.update({f"k{n}": n for n in range(300)})
    _BY_ID["held"] = Blob()
    small = mr.parse({**RAW, "scan_items": 200})             # this module's own names are fewer than that
    assert _paths([_BY_ID["held"]], small) == [f"module {ME}._BY_ID -> dict[301] -> {ME}.Blob"]


def test_a_suspended_function_holding_it_is_named():
    def waiting():
        mine = Blob()
        yield mine

    _LEAK.append(waiting())
    here = "tests/core/test_memory_retainers.py in waiting"
    assert _paths([next(_LEAK[0])]) == [f"module {ME}._LEAK -> list[1] -> generator {here} -> {ME}.Blob"]


def test_what_only_running_code_holds_is_said_to_be_so():
    assert _paths([Blob()]) == [f"(held by running code, or by native code) {ME}.Blob"]


def test_the_tracer_never_names_itself_or_the_list_it_was_handed():
    _LEAK.append(Blob())
    targets = [_LEAK[0]]
    said = _paths(targets, mine=[targets])[0]
    assert said == f"module {ME}._LEAK -> list[1] -> {ME}.Blob"          # no frame of the tracer, no list of ours


def test_only_text_is_kept_so_what_was_traced_can_still_be_freed():
    _LEAK.append(Blob())
    watched = weakref.ref(_LEAK[0])
    said = _paths([_LEAK[0]])
    _LEAK.clear()
    gc.collect()
    assert watched() is None and all(isinstance(one, str) for one in said)


def test_a_chain_longer_than_the_bound_says_so_with_what_it_reached():
    _LEAK.append([[[Blob()]]])
    said = _paths([_LEAK[0][0][0][0]], mr.parse({**RAW, "max_depth": 2}))[0]
    assert said == f"(deeper than 2) list[1] -> list[1] -> {ME}.Blob"


def test_a_budget_already_spent_stops_the_walk():
    _LEAK.append(Blob())
    clock = iter([0.0, 99.0, 99.0]).__next__
    assert _paths([_LEAK[0]], clock=clock) == [f"(budget spent) {ME}.Blob"]


def test_the_budget_is_one_for_every_target_together():
    _LEAK.extend([Blob(), Blob()])
    clock = iter([0.0, 1.0, 1.0, 1.0, 99.0, 99.0, 99.0]).__next__
    first, second = _paths(list(_LEAK), clock=clock)
    assert first.startswith("module ") and second.startswith("(budget spent)")


def test_no_more_holders_than_the_width_are_followed_and_a_root_goes_first():
    globals()["_DIRECT"] = Blob()
    try:
        crowd = [[globals()["_DIRECT"]] for _ in range(50)]
        narrow = mr.parse({**RAW, "width": 1, "max_depth": 1})
        assert _paths([globals()["_DIRECT"]], narrow) == [f"module {ME}._DIRECT -> {ME}.Blob"] and crowd
    finally:
        del globals()["_DIRECT"]


def test_one_step_up_follows_no_more_holders_than_the_width():
    target = Blob()
    crowd = [[one] for one in [target] * 50]                         # no closure: a cell would be a holder too
    walk, frontier = mr._Walk(mr.parse({**RAW, "width": 3}), {id(target): target}), [target]
    walk.mine = {id(frontier), id(walk.nodes), id(walk.via)}
    root, higher = mr._climb(frontier, walk)
    assert root is None and len(higher) == 3 and all(any(one is held for held in crowd) for one in higher)


def test_a_frame_the_tracers_own_code_left_behind_is_never_the_holder():
    _LEAK.append(Blob())
    ticks = iter([0.0])

    def clock():
        try:
            return next(ticks)
        except StopIteration:
            raise RuntimeError("the walk dies on its first step") from None

    with pytest.raises(RuntimeError) as died:                         # its frames live on in the traceback, holding the target
        mr.paths([_LEAK[-1]], LIMITS, clock=clock)
    assert mr.paths([_LEAK[-1]], LIMITS) == [f"module {ME}._LEAK -> list[1] -> {ME}.Blob"] and died


def test_an_untracked_container_is_a_holder_only_when_the_caller_says_where_it_is():
    import numpy as np

    array = np.ones(8)
    globals()["_BOX"] = {"frame": array, "name": "x"}
    try:
        box = globals()["_BOX"]
        gc.collect()
        assert not gc.is_tracked(box)                                 # so the collector lists it as nobody's holder
        assert mr.paths([array], LIMITS) == [f"{mr.UNSEEN} numpy.ndarray"]
        assert mr.paths([array], LIMITS, loose={id(array): box}) == [f"module {ME}._BOX -> dict[2].frame -> numpy.ndarray"]
    finally:
        del globals()["_BOX"]


def test_the_callers_map_of_untracked_containers_is_never_itself_the_holder():
    import numpy as np

    array = np.ones(8)
    box = {"frame": array}
    globals()["_DEEP"], globals()["_TRAIL"] = [[[box]]], {id(array): box}      # the map is nearer a root than the truth
    try:
        assert not gc.is_tracked(box)
        assert mr.paths([array], LIMITS, loose=globals()["_TRAIL"]) == [
            f"module {ME}._DEEP -> list[1] -> list[1] -> list[1] -> dict[1].frame -> numpy.ndarray"]
    finally:
        del globals()["_DEEP"], globals()["_TRAIL"]


def test_a_class_attribute_is_named_by_its_class():
    Cache.shared = Blob()
    try:
        assert _paths([Cache.shared]) == [f"class {ME}.Cache.shared -> {ME}.Blob"]
    finally:
        del Cache.shared


def test_a_limit_missing_from_the_policy_is_named():
    with pytest.raises(ValueError, match="width"):
        mr.parse({k: v for k, v in RAW.items() if k != "width"})

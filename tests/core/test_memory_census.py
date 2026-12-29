"""memory_census: what the interpreter holds, counted by type, and the native buffers Python objects own."""
from __future__ import annotations

import gc
import sys
import types

import numpy as np
import pytest

from backend.core import memory_census as mc

MB = 1024 * 1024


CHUNK = 256            # small, so every census here crosses many chunk boundaries
DEEP = 6               # untracked containers, one inside the other


class Blob:
    """Something a leak would be made of."""


def _census(deep=False, big_kb=64):
    gc.collect()
    objects = gc.get_objects()
    held = mc.buffers(objects, big_kb * 1024, CHUNK, DEEP) if deep else ()
    return mc.take(objects, top=10, chunk=CHUNK, held=held)


def test_every_tracked_object_is_counted_under_its_own_name():
    before = _census()
    kept = [Blob() for _ in range(37)]
    grown = mc.delta(before, _census(), 5)
    assert grown["types"][f"{__name__}.Blob"] == len(kept)
    assert mc.type_name(dict) == "dict" and mc.type_name(Blob) == f"{__name__}.Blob"


def test_growth_is_ranked_largest_first_and_what_shrank_is_left_out():
    before = {"objects": 10, "types": {"a": 5, "b": 5, "c": 9}, "native": {"ndarray": {"count": 1, "mb": 1.0}}}
    after = {"objects": 60, "types": {"a": 6, "b": 45, "c": 2, "d": 7}, "native": {"ndarray": {"count": 4, "mb": 9.5}}}
    grown = mc.delta(before, after, 2)
    assert list(grown["types"].items()) == [("b", 40), ("d", 7)]              # top 2 only; c shrank
    assert grown["objects"] == 50 and grown["native"] == {"ndarray": {"count": 3, "mb": 8.5}}


def test_a_native_array_leak_is_counted_in_bytes_with_what_held_it():
    before = _census(deep=True)
    kept = {"frames": [np.ones(MB, dtype=np.uint8) for _ in range(6)]}
    after = _census(deep=True)
    grown = mc.delta(before, after, 5)["native"]["ndarray"]
    assert grown["count"] == 6 and grown["mb"] == pytest.approx(6.0, abs=0.01)
    assert after["holders"]["list"] >= 6 * MB and kept


def test_a_view_owns_nothing_so_one_buffer_is_never_counted_twice():
    before = _census(deep=True)
    whole = np.ones(2 * MB, dtype=np.uint8)
    kept = [whole, whole[:MB], whole[MB:]]
    grown = mc.delta(before, _census(deep=True), 5)["native"]["ndarray"]
    assert grown["count"] == 3 and grown["mb"] == pytest.approx(2.0, abs=0.01) and kept


def test_only_byte_buffers_over_the_bound_are_counted():
    before = _census(deep=True, big_kb=64)
    kept = [bytes(63 * 1024), bytes(64 * 1024), bytearray(128 * 1024)]
    grown = mc.delta(before, _census(deep=True, big_kb=64), 5)["native"]["bytes"]
    assert grown["count"] == 2 and grown["mb"] == pytest.approx(192 / 1024, abs=0.01) and kept


def test_only_the_holders_of_the_most_are_named():
    kept = [[np.ones(2 * MB, dtype=np.uint8)], {"a": np.ones(MB, dtype=np.uint8)}]
    held = mc.buffers(kept, 64 * 1024, CHUNK, DEEP)
    assert mc.take(kept, top=1, chunk=CHUNK, held=held)["holders"] == {"list": 2 * MB}
    assert mc.take(kept, top=5, chunk=CHUNK, held=held)["holders"] == {"list": 2 * MB, "dict": MB}


def test_a_type_that_did_not_change_has_not_grown():
    before = {"objects": 3, "types": {"same": 3}, "native": {}}
    assert mc.delta(before, {"objects": 3, "types": {"same": 3}, "native": {}}, 10)["types"] == {}


def test_the_plain_census_never_looks_for_untracked_buffers():
    kept = [np.ones(MB, dtype=np.uint8)]
    assert "ndarray" not in _census(deep=False)["native"] and kept


def test_a_tensor_is_sized_by_what_it_owns_without_the_library_being_imported(monkeypatch):
    class Tensor:
        def __init__(self, items, base=None):
            self._items, self._base, self.refs = items, base, []

        def element_size(self):
            return 4

        def nelement(self):
            return self._items

    monkeypatch.setitem(sys.modules, "torch", types.SimpleNamespace(Tensor=Tensor))
    before = _census()
    owner = Tensor(MB)
    kept = [owner, Tensor(MB, base=owner)]
    grown = mc.delta(before, _census(), 5)["native"]["tensor"]
    assert grown == {"count": 2, "mb": 4.0} and kept


def test_a_library_that_is_not_loaded_is_not_loaded_by_the_census(monkeypatch):
    monkeypatch.delitem(sys.modules, "torch", raising=False)
    monkeypatch.delitem(sys.modules, "PIL.Image", raising=False)
    _census(deep=True)
    assert "torch" not in sys.modules and "PIL.Image" not in sys.modules


def test_a_buffer_that_will_not_say_its_size_counts_as_nothing(monkeypatch):
    class Tensor:
        def element_size(self):
            raise RuntimeError("freed")

    monkeypatch.setitem(sys.modules, "torch", types.SimpleNamespace(Tensor=Tensor))
    kept = [Tensor()]
    assert _census()["native"]["tensor"]["mb"] == 0.0 and kept


def test_the_instances_of_the_named_types_are_handed_back_and_no_others():
    blobs, others = [Blob() for _ in range(5)], [Other() for _ in range(3)]
    objects = gc.get_objects()
    kinds = mc.kinds_named(objects, [f"{__name__}.Blob", "no.such.Type"])
    found = list(mc.of_kinds(objects, kinds))
    assert kinds == {Blob} and {id(one) for one in found} >= {id(one) for one in blobs}
    assert all(type(one) is Blob for one in found)
    assert mc.kinds_named(objects, []) == set() and list(mc.of_kinds(objects, set())) == [] and others


def test_the_count_is_the_same_however_the_objects_are_chunked():
    from collections import Counter

    gc.collect()
    objects = gc.get_objects()
    truth = Counter(map(type, objects))
    for chunk in (1, 7, CHUNK, len(objects), len(objects) + 5):
        assert mc._counts(objects, chunk) == truth, chunk
    assert mc._counts([], CHUNK) == {}


def test_an_array_is_found_whichever_chunk_its_holder_is_in_with_what_holds_it():
    arrays = [np.zeros((n + 1) * MB, dtype=np.uint8) for n in range(3)]
    crowd = [[Blob()] for _ in range(4 * CHUNK)]
    for holder, array in zip([crowd[0], crowd[2 * CHUNK + 1], crowd[-1]], arrays):   # first chunk, a middle one, the last
        holder.append(array)
    found = mc.buffers(crowd, 64 * 1024, CHUNK, DEEP)
    assert [(size, label, holder) for size, label, holder, _ in found] == [(MB, "ndarray", "list"),
                                                                           (2 * MB, "ndarray", "list"), (3 * MB, "ndarray", "list")]
    assert [id(thing) for *_, thing in found] == [id(array) for array in arrays]


def test_a_buffer_inside_a_container_the_collector_does_not_track_is_found_with_the_way_down_to_it():
    array, deep = np.ones(MB, dtype=np.uint8), np.ones(2 * MB, dtype=np.uint8)
    box = {"frame": array, "pair": ("label", ("inner", deep)), "name": "x", "nothing": ("here", ("or", "here"))}
    gc.collect(), gc.collect(), gc.collect()
    pair, inner = box["pair"], box["pair"][1]
    assert not gc.is_tracked(box) and not gc.is_tracked(pair) and not gc.is_tracked(inner)      # what this test is about
    trail = {}
    found = mc.buffers([[box]], 64 * 1024, CHUNK, DEEP, trail)
    assert sorted((size, label, holder) for size, label, holder, _ in found) == [(MB, "ndarray", "list"), (2 * MB, "ndarray", "list")]
    assert trail[id(array)] is box and trail[id(deep)] is inner and trail[id(inner)] is pair and trail[id(pair)] is box
    assert set(trail) == {id(array), id(deep), id(inner), id(pair)}     # only the way to a buffer is remembered
    assert mc.buffers([[{"name": "x", "n": (1, (2, 3))}]], 64 * 1024, CHUNK, DEEP) == []
    assert len(mc.buffers([[box]], 64 * 1024, CHUNK, DEEP)) == 2            # no trail asked for
    direct: dict = {}
    assert len(mc.buffers([[array]], 64 * 1024, CHUNK, DEEP, direct)) == 1 and direct == {}   # the collector sees that holder


def test_a_buffer_in_two_untracked_containers_is_remembered_in_the_first():
    array = np.ones(MB, dtype=np.uint8)
    first, second = {"f": array}, {"g": array}
    gc.collect()
    assert not gc.is_tracked(first) and not gc.is_tracked(second)
    trail: dict = {}
    assert len(mc.buffers([[first], [second]], 64 * 1024, CHUNK, DEEP, trail)) == 1 and trail == {id(array): first}


def test_a_buffer_is_looked_for_no_deeper_than_asked():
    array = np.ones(MB, dtype=np.uint8)
    box = {"a": ("b", ("c", ("d", array)))}
    gc.collect(), gc.collect(), gc.collect(), gc.collect()
    assert not gc.is_tracked(box)
    assert sum(one is array for one in mc._inside([box], 4)) == 1 and len(mc._inside([box], 4)) == 7 == len(mc._inside([box], 9))
    assert not any(one is array for one in mc._inside([box], 3)) and mc._inside([box], 0) == []
    assert len(mc.buffers([[box]], 64 * 1024, CHUNK, 4)) == 1 and mc.buffers([[box]], 64 * 1024, CHUNK, 3) == []


def test_untracked_containers_that_hold_each_other_end_the_search():
    import ctypes

    box: dict = {}
    pair = ("x", box)
    ctypes.pythonapi.PyObject_GC_UnTrack(ctypes.py_object(pair))      # what an extension module may hand out
    box["back"] = pair                                                 # a ring the collector does not see
    array = np.ones(MB, dtype=np.uint8)
    try:
        assert not gc.is_tracked(box) and not gc.is_tracked(pair)
        inside = mc._inside([box], 5)                                  # pair, box, pair, box, pair
        assert sum(one is pair for one in inside) == 3 and sum(one is box for one in inside) == 2
        assert mc.buffers([[box]], 64 * 1024, CHUNK, DEEP) == []
        box["frame"] = array
        assert [one[3] is array for one in mc.buffers([[box]], 64 * 1024, CHUNK, DEEP)] == [True]   # found once, and it ends
    finally:
        box.clear()


def test_a_buffer_two_objects_hold_is_one_buffer():
    shared = bytearray(MB)
    found = mc.buffers([[shared], {"again": shared}, (shared,)], 64 * 1024, CHUNK, DEEP)
    assert [(size, label, holder) for size, label, holder, _ in found] == [(MB, "bytes", "list")]


def test_the_plain_dicts_objects_hold_are_learned_each_once_and_nothing_else_is():
    # A dict of strings and numbers only: the collector never lists it, so no survivor is ever one.
    names, counts, tracked = {"a": "text"}, {1: 2.5}, {"holds": [1]}
    pair = ("label", ("inner", 3))
    gc.collect(), gc.collect(), gc.collect()
    assert not gc.is_tracked(names) and not gc.is_tracked(counts) and gc.is_tracked(tracked) and not gc.is_tracked(pair)
    crowd = [[Blob()] for _ in range(3 * CHUNK)]
    crowd[0].append(names), crowd[CHUNK + 5].append(names), crowd[-1].append(counts)      # one of them held twice
    crowd[7].extend([tracked, pair, "text", 12])
    plain: list = []
    assert mc.buffers(crowd, 64 * 1024, CHUNK, DEEP, None, plain) == []
    assert [id(box) for box in plain] == [id(names), id(counts)]         # in the order found; the one held twice, once
    again = [names]
    mc.buffers(crowd, 64 * 1024, CHUNK, DEEP, None, again)
    assert [id(box) for box in again] == [id(names), id(names), id(counts)]   # it adds to the caller's list


def test_a_plain_dict_is_learned_beside_the_buffers_of_the_same_pass():
    array, names = np.ones(MB, dtype=np.uint8), {"a": "text"}
    plain: list = []
    found = mc.buffers([[array, names]], 64 * 1024, CHUNK, DEEP, None, plain)
    assert [(size, label) for size, label, _, _ in found] == [(MB, "ndarray")] and plain == [names] and plain[0] is names
    frames = {"frame": array}                                           # a plain dict that holds a buffer is both
    plain.clear()
    assert len(mc.buffers([[frames]], 64 * 1024, CHUNK, DEEP, None, plain)) == 1 and plain[0] is frames


class Other:
    """A second type, rarer and older than the first."""

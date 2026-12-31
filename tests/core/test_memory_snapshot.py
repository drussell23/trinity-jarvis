"""memory_snapshot: what is new since the last look, said from numbers -- no object kept alive to say it."""
from __future__ import annotations

import array
import gc
import sys
from collections import OrderedDict, defaultdict, deque

import numpy as np
import pytest

from backend.core import memory_snapshot as ms

CHUNK = 7                                                              # small, so every list spans several chunks
RULE = ms.Rule(1, True)                                                # one more is "grew"; every look counts
NONE = frozenset()


class Thing:
    """Something the collector lists."""

    def __init__(self):
        self.held = []


class Liar(dict):
    """A dict that answers ``len`` itself."""

    def __len__(self):
        raise RuntimeError("asked")


class Unsized:
    def __sizeof__(self):
        raise RuntimeError("asked")


def _ids(snapshot):
    return list(snapshot.ids)


def _take(objects, loose, chunk):
    return ms.look(objects, loose, None, chunk, NONE, RULE).now


def _since(things, seen, chunk, mine=NONE, rule=RULE):
    found = ms.look(things, [], seen, chunk, mine, rule)
    return found.fresh, [(more, thing) for more, thing, _ in found.grown]


def _seen(*rows):
    """A snapshot written by hand: (id, how many it held, looks in a row) for each, ascending."""
    ids, lens, runs = zip(*sorted(rows))
    return ms.Snapshot(array.array("Q", [*ids, 2 ** 64 - 1]), array.array("Q", [*lens, 0]), array.array("I", [*runs, 0]))


def test_a_snapshot_is_the_ids_in_order_then_one_above_them_all_and_keeps_nothing_alive():
    things = [Thing() for _ in range(20)]
    before = [sys.getrefcount(thing) for thing in things]
    found = _take(things, [], CHUNK)
    assert _ids(found) == sorted(map(id, things)) + [2 ** 64 - 1]
    assert [sys.getrefcount(thing) for thing in things] == before      # numbers only: nothing holds them
    assert type(found.ids) is array.array and found.ids.typecode == "Q" and found.ids.itemsize == 8
    assert list(found.lens) == [0] * 21 and found.lens.typecode == "Q"
    assert list(found.runs) == [0] * 21 and found.runs.typecode == "I"


def test_an_id_is_kept_whole_all_64_bits_of_it(monkeypatch):
    # Addresses on a 64-bit machine differ above bit 32 (two arenas more than 4 GB apart): kept in 32 bits,
    # two such objects would be one. These ids differ ONLY above bit 32.
    a, b, c = Thing(), Thing(), Thing()
    low = id(a) & 0xFFFFFFFF
    far = {id(a): low | 1 << 32, id(b): low | 1 << 33, id(c): low | 0xFFFFFFFE << 32}
    monkeypatch.setattr(ms, "id", lambda thing: far.get(id(thing), id(thing)), raising=False)
    first = ms.look([a], [], None, CHUNK, NONE, RULE)
    assert _ids(first.now) == [far[id(a)], 2 ** 64 - 1] and first.now.ids.itemsize == 8      # nothing cut off
    second = ms.look([a, b, c], [], first.now, CHUNK, NONE, RULE)
    assert second.fresh == [b, c]                                       # same low half as a: still not a
    assert _ids(second.now) == sorted(far.values()) + [2 ** 64 - 1]


def test_an_object_is_new_when_only_the_high_half_of_its_id_differs_from_one_alive_then():
    thing = Thing()
    for other in (id(thing) + 2 ** 32, id(thing) ^ 1 << 40, id(thing) | 1 << 63):
        assert _since([thing], _seen((other, 0, 0)), CHUNK) == ([thing], [])
    assert _since([thing], _seen((id(thing), 0, 0)), CHUNK) == ([], [])


def test_an_empty_look_is_still_a_snapshot_and_everything_after_it_is_new():
    empty = _take([], [], CHUNK)
    assert (_ids(empty), list(empty.lens)) == ([2 ** 64 - 1], [0])
    one = Thing()
    assert _since([one], empty, CHUNK) == ([one], [])


def test_what_was_not_alive_then_is_new_and_what_was_is_not():
    old = [Thing() for _ in range(30)]
    seen = _take(old, [], CHUNK)
    new = [Thing() for _ in range(9)]
    fresh, grown = _since(old[:15] + new + old[15:], seen, CHUNK)
    assert fresh == new and grown == []
    assert _since(old, seen, CHUNK) == ([], [])


def test_the_first_and_the_last_of_a_chunk_are_judged_like_the_rest():
    old = [Thing() for _ in range(CHUNK * 2)]
    seen = _take(old, [], CHUNK)
    first, last = Thing(), Thing()
    fresh, _ = _since([first] + old[:CHUNK - 2] + [last] + old[CHUNK - 2:], seen, CHUNK)
    assert fresh == [first, last]


def test_what_the_collector_does_not_list_is_remembered_too():
    arrays = [np.zeros(8) for _ in range(5)]
    kept = Thing()                                                     # kept: a freed one's address is the next one's
    seen = _take([kept], arrays, CHUNK)
    late, thing = np.zeros(8), Thing()
    found = ms.look([thing], arrays + [late], seen, CHUNK, NONE, RULE)
    assert (found.fresh, found.grown, found.loose) == ([thing], [], [late])   # each told on its own side
    assert set(map(id, arrays)) < set(_ids(seen))


def test_one_look_is_both_the_new_snapshot_and_what_changed_since_the_last():
    old, box = [Thing() for _ in range(CHUNK + 3)], [1]
    first = ms.look(old + [box], [], None, CHUNK, NONE, RULE)
    assert (first.fresh, first.grown, first.loose) == ([], [], [])       # nothing to compare with: nothing is told
    late = Thing()
    box.append(2)
    second = ms.look(old + [box, late], [], first.now, CHUNK, NONE, RULE)
    assert (second.fresh, second.grown) == ([late], [(1, box, 1)])
    assert _ids(second.now) == sorted(map(id, old + [box, late])) + [2 ** 64 - 1]
    third = ms.look(old + [box, late], [], second.now, CHUNK, NONE, RULE)
    assert (third.fresh, third.grown) == ([], [])                        # measured from the look before, not the first


def test_every_id_is_asked_for_once_a_look(monkeypatch):
    asked = []
    monkeypatch.setattr(ms, "id", lambda thing: asked.append(thing) or id(thing), raising=False)
    things, loose = [Thing() for _ in range(CHUNK * 2)], [np.zeros(4)]
    ms.look(things, loose, _take(things, loose, CHUNK), CHUNK, NONE, RULE)
    assert len(asked) == 2 * (len(things) + len(loose))                   # two looks: once each


def test_a_container_that_holds_more_is_told_by_how_many_more_the_most_first():
    a, b, c, same = {"k": 1}, [1, 2], deque([1]), {1, 2}
    seen = _take([a, b, c, same], [], CHUNK)
    a.update(x=1, y=2, z=3)
    b.append(3)
    c.extend([2, 3])
    fresh, grown = _since([a, b, c, same], seen, CHUNK)
    assert fresh == [] and [(more, thing is one) for (more, thing), one in zip(grown, (a, c, b))] == [(3, True), (2, True), (1, True)]


def test_a_container_that_shrank_or_stayed_is_not_told():
    box, other = list(range(10)), {"a": 1}
    seen = _take([box, other], [], CHUNK)
    del box[5:]
    assert _since([box, other], seen, CHUNK) == ([], [])


@pytest.mark.parametrize("kind", [dict, list, set, deque, OrderedDict, defaultdict])
def test_every_builtin_container_and_its_plain_subclasses_are_counted(kind):
    box = kind()
    seen = _take([box], [], CHUNK)
    box.update({1: 1, 2: 2}) if isinstance(box, dict) else box.extend([1, 2]) if not isinstance(box, set) else box.update({1, 2})
    assert _since([box], seen, CHUNK)[1] == [(2, box)]
    assert list(_take([box], [], CHUNK).lens) == [2, 0]


def test_a_container_made_since_is_new_and_is_told_by_all_it_holds_and_a_tuple_never_is():
    kept = Thing()
    seen = _take([kept], [], CHUNK)
    box, empty, pair = {"a": 1, "b": 2}, [], (1, 2, 3)
    assert _since([kept, box, empty, pair], seen, CHUNK) == ([box, empty, pair], [(2, box)])
    # What was alive at the address above it held 7 and had grown 3 looks in a row: nothing to do with this one.
    beside = _seen((id(box) + 16, 7, 3))
    assert ms.look([box], [], beside, CHUNK, NONE, RULE).grown == [(2, box, 1)]


def test_only_a_container_that_holds_the_least_more_is_told():
    two, three, four = [0], [0], [0]
    seen = _take([two, three, four], [], CHUNK)
    two.extend([1, 2]), three.extend([1, 2, 3]), four.extend([1, 2, 3, 4])
    assert _since([two, three, four], seen, CHUNK, rule=ms.Rule(3, True)) == ([], [(4, four), (3, three)])
    fresh = list(range(3))
    assert _since([two, fresh], seen, CHUNK, rule=ms.Rule(3, True))[1] == [(3, fresh)]
    assert _since([two, fresh], seen, CHUNK, rule=ms.Rule(4, True))[1] == []


def test_a_container_is_told_at_how_many_looks_in_a_row_it_has_grown():
    leak, once, kept = [], [], Thing()
    low, mid, high = sorted([leak, once, kept], key=id)
    things = [mid, high, low]                                          # never the order of their ids
    step = ms.look(things, [], None, CHUNK, NONE, RULE)
    runs = []
    for turn in range(4):
        leak.append(turn)
        once.append(turn) if turn == 0 else None
        step = ms.look(things, [], step.now, CHUNK, NONE, RULE)
        runs.append({id(thing): looks for _, thing, looks in step.grown})
    assert [found.get(id(leak)) for found in runs] == [1, 2, 3, 4]
    assert [found.get(id(once)) for found in runs] == [1, None, None, None]
    assert list(step.now.runs) == [looks for _, looks in sorted([(id(leak), 4), (id(once), 0), (id(kept), 0)])] + [0]


def test_a_look_that_did_not_grow_it_ends_the_run():
    box = []
    step = ms.look([box], [], None, CHUNK, NONE, RULE)
    for grows, said in ((True, [(1, box, 1)]), (True, [(1, box, 2)]), (False, []), (True, [(1, box, 1)])):
        box.append(0) if grows else None
        step = ms.look([box], [], step.now, CHUNK, NONE, RULE)
        assert step.grown == said


def test_a_look_that_does_not_count_neither_adds_to_a_run_nor_ends_it():
    box, still = [], []
    step = ms.look([box, still], [], None, CHUNK, NONE, RULE)
    box.append(0), still.append(0)
    step = ms.look([box, still], [], step.now, CHUNK, NONE, RULE)            # both: 1 look in a row
    box.append(0)
    step = ms.look([box, still], [], step.now, CHUNK, NONE, ms.Rule(1, False))
    assert step.grown == [(1, box, 1)]                                       # told, and its run is where it was
    box.append(0), still.append(0)
    step = ms.look([box, still], [], step.now, CHUNK, NONE, RULE)
    assert sorted(step.grown, key=lambda one: one[1] is still) == [(1, box, 2), (1, still, 2)]   # still's run was kept too
    fresh = [1, 2]
    assert ms.look([fresh], [], step.now, CHUNK, NONE, ms.Rule(1, False)).grown == [(2, fresh, 0)]


def test_a_container_the_collector_does_not_list_is_counted_like_any_other():
    plain, kept = {"a": "text"}, Thing()
    assert not gc.is_tracked(plain)                                          # strings only: the collector never sees it
    step = ms.look([kept], [plain], None, CHUNK, NONE, RULE)
    assert list(step.now.lens) == [length for _, length in sorted([(id(kept), 0), (id(plain), 1)])] + [0]
    plain.update(b="more", c="and more")
    step = ms.look([kept], [plain], step.now, CHUNK, NONE, RULE)
    assert (step.fresh, step.grown, step.loose) == ([], [(2, plain, 1)], [])
    late = {"x": "1", "y": "2", "z": "3"}
    step = ms.look([kept], [plain, late], step.now, CHUNK, NONE, RULE)
    assert (step.fresh, step.grown, step.loose) == ([], [(3, late, 1)], [late])   # new on its own side, and told


def test_a_container_made_where_something_else_used_to_be_is_told_by_what_it_holds():
    # CPython gives a freed object's address to the next one: its id says "alive then". The count beside
    # the id does not: nothing was held there, and three things are now.
    box = {"a": 1, "b": 2, "c": 3}
    assert _since([box], _seen((id(box), 0, 0)), CHUNK) == ([], [(3, box)])
    assert _since([box], _seen((id(box), 1, 0)), CHUNK) == ([], [(2, box)])
    assert ms.look([box], [], _seen((id(box), 1, 5)), CHUNK, NONE, RULE).grown == [(2, box, 6)]   # the run goes with the id


def test_a_subclass_that_answers_len_itself_is_never_asked():
    liar = Liar(a=1)
    seen = _take([liar], [], CHUNK)                                  # would raise if it were asked
    dict.__setitem__(liar, "b", 2)
    assert list(seen.lens) == [0, 0] and _since([liar], seen, CHUNK) == ([], [])


def test_the_callers_own_things_are_left_out_of_both():
    old_box, mine_box, mine_new, theirs = [], [], Thing(), Thing()
    seen = _take([old_box, mine_box], [], CHUNK)
    old_box.append(1), mine_box.append(1)
    fresh, grown = _since([old_box, mine_box, mine_new, theirs], seen, CHUNK, {id(mine_box), id(mine_new)})
    assert fresh == [theirs] and grown == [(1, old_box)]


def test_the_real_collectors_list_is_read_whole():
    keep = [Thing() for _ in range(50)]
    seen = _take(gc.get_objects(), [], 2000)
    late = [Thing() for _ in range(7)]
    keep.extend(late)
    fresh, grown = _since(gc.get_objects(), seen, 2000)
    assert [thing for thing in fresh if type(thing) is Thing] == late
    assert (7, keep) in [(more, thing) for more, thing in grown if thing is keep]


def test_things_are_weighed_by_type_the_heaviest_first():
    things = [Thing(), Thing(), bytearray(4096), [1, 2, 3]]
    found = ms.weigh(things)
    assert list(found) == ["bytearray", f"{__name__}.Thing", "list"]
    assert found[f"{__name__}.Thing"] == [2, 2 * sys.getsizeof(things[0])]
    assert found["bytearray"] == [1, sys.getsizeof(things[2])] and ms.weigh([]) == {}


def test_a_thing_that_will_not_say_its_size_weighs_nothing_and_is_still_counted():
    assert ms.weigh([Unsized(), Unsized()]) == {f"{__name__}.Unsized": [2, 0]}


def test_own_state_is_reached_through_plain_containers_and_no_further():
    inner, thing = {"deep": [1, 2]}, Thing()
    snapshot = ms.Snapshot(array.array("Q", [1]), array.array("Q", [0]), array.array("I", [0]))
    roots = [{"a": inner, "t": thing}, (snapshot,), "text", 7]
    found = ms.reach(roots)
    for one in (roots[0], inner, inner["deep"], thing, roots[1], snapshot, snapshot.ids, snapshot.lens, snapshot.runs):
        assert id(one) in found
    assert id(thing.held) not in found and id(type(thing)) not in found   # an object's own insides are not followed


def test_reaching_ends_where_containers_hold_each_other():
    a: list = []
    b = [a]
    a.append(b)
    assert ms.reach([a]) == {id(a), id(b)}


# -- what one more entry costs a container ---------------------------------------------------------

def test_an_entry_costs_what_it_holds_that_the_collector_does_not_list_and_its_share_of_the_table():
    box = {f"k{n}": "v" * 100 for n in range(10)}
    each = sys.getsizeof("k0") + sys.getsizeof("v" * 100)
    assert ms.entry_bytes(box, 4, False, NONE) == each
    assert ms.entry_bytes(box, 4, True, NONE) == each + sys.getsizeof(box) / 10
    assert ms.entry_bytes(box, 1000, False, NONE) == each                    # fewer than asked for: all of them


def test_the_newest_entries_are_the_ones_read():
    box = {f"k{n}": "" for n in range(8)}
    box.update(zz="v" * 1000, yy="v" * 1000)
    big, small = sys.getsizeof("zz") + sys.getsizeof("v" * 1000), sys.getsizeof("k0") + sys.getsizeof("")
    assert ms.entry_bytes(box, 2, False, NONE) == big
    assert ms.entry_bytes(box, 4, False, NONE) == (2 * big + 2 * small) / 4
    many = ["x"] * 8 + ["v" * 500]
    assert ms.entry_bytes(many, 1, False, NONE) == sys.getsizeof("v" * 500)


def test_what_the_collector_lists_and_what_a_census_weighed_are_not_weighed_again():
    thing, blob = Thing(), b"\x01" * 4096
    assert ms.entry_bytes([thing, thing], 2, False, NONE) == 0.0             # survivors, weighed as such
    assert ms.entry_bytes([blob, "ab"], 2, False, NONE) == (sys.getsizeof(blob) + sys.getsizeof("ab")) / 2
    assert ms.entry_bytes([blob, "ab"], 2, False, {id(blob)}) == sys.getsizeof("ab") / 2


def test_a_set_and_a_deque_are_read_too_and_an_empty_or_unreadable_one_costs_nothing():
    assert ms.entry_bytes({"only"}, 3, False, NONE) == sys.getsizeof("only")
    assert ms.entry_bytes(deque(["a", "bb"]), 1, False, NONE) == sys.getsizeof("bb")
    assert ms.entry_bytes({}, 3, True, NONE) == 0.0 and ms.entry_bytes([], 3, True, NONE) == 0.0
    assert ms.entry_bytes(Liar(a="text"), 3, True, NONE) == 0.0              # its len raises: nothing is said

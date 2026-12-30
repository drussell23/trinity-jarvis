"""memory_snapshot -- which objects are new since the last look, with nothing kept alive to say it.

The first tier of a measured run's memory attribution (``memory_attribution``). Nothing is hooked:
no allocation is traced, no callback is installed, so between two looks Python runs at its own
speed. A look asks the collector for its list and compares it with numbers kept from the look
before:

* **the ids alive then**, ascending in one packed array -- 8 bytes an object and no object kept
  alive. (As a ``set`` the same ids measured 92 MB a million objects on 2026-12-28, which would
  itself be the largest thing a look found.) An object alive now whose id was not alive then is
  new: with a collection run first, a survivor.
* **how many things each container held then**, beside its id. An id says nothing once its object
  is freed and another is made at the same address; a count does. A container that holds
  ``least`` more than it did -- one that was there, one made since, or one made where something
  else used to be -- is told by how many more it holds. It is the only sign of a leak made of
  things the collector does not list (a string, a number, an array) put into a container.
* **at how many looks in a row it had grown**, beside that: a cache that fills once grew at one
  look; a leak grows at every one. Only the looks the caller says count (a settled block's) move
  it, so what is loaded at a first use does not look like a leak.

The collector does not list a dict that holds only such things (``{"name": "text"}``): the caller
finds those one step from what it does list (``memory_census.buffers``) and hands them in beside
the buffers, and they are counted like any other container.

Pure: lists of objects in, numbers and lists out. ``numpy`` sorts and searches the ids without
making an int object for each of them, a chunk at a time, so no hold of the interpreter is long.
"""
from __future__ import annotations

import array
import gc
import sys
from collections import deque
from itertools import compress, islice
from typing import Any, Collection, Dict, List, NamedTuple, Optional, Sequence, Set, Tuple

from backend.core.memory_census import type_name

_CONTAINERS = (dict, list, set, deque)
#: An id is an address: 64 bits, kept whole. A count of looks fits in 32.
_WORD, _RUN = "Q", "I"
#: Above every id: the last entry, so a search for any real id lands on an entry.
_LAST = 2 ** 64 - 1
#: (how many more it holds, the container, at how many counted looks in a row it has grown).
Grown = Tuple[int, Any, int]


class Rule(NamedTuple):
    """What counts as a container that grew."""

    least: int                  # it holds at least this many more than at the look before
    counts: bool                # does this look move "looks in a row"? (a settled block's does)


class Snapshot(NamedTuple):
    """Every object alive at one look, as numbers."""

    ids: "array.array"          # ascending, then _LAST
    lens: "array.array"         # beside each id: how many things it held if it was a container, else 0
    runs: "array.array"         # beside each id: at how many counted looks in a row it had grown


def _containers(things: Sequence[Any]) -> Set[type]:
    """The types among *things* whose length is a builtin container's own (a subclass that answers
    ``len`` itself is not asked: its answer is its own code, and may not be a count)."""
    return {kind for kind in set(map(type, things))
            if any(issubclass(kind, base) and kind.__len__ is base.__len__ for base in _CONTAINERS)}


def _sizes(np: Any, part: Sequence[Any], kinds: Set[type]) -> Any:
    """How many things each of *part* holds: a container's length, 0 for anything else."""
    boxes = list(map(kinds.__contains__, map(type, part)))
    sizes = np.zeros(len(part), np.int64)
    sizes[boxes] = list(map(len, compress(part, boxes)))
    return sizes


def _packed(values: Any, word: str, last: int) -> "array.array":
    out = array.array(word)
    out.frombytes(values.tobytes())
    out.append(last)
    return out


class Look(NamedTuple):
    """One reading of everything alive, and what changed since the reading before it."""

    now: Snapshot
    fresh: List[Any]            # of the collector's list: not alive then
    grown: List[Grown]          # holding the rule's least more than then (0 then, if made since): the most first
    loose: List[Any]            # of what the collector does not list: not alive then


def _compare(np: Any, part: Sequence[Any], got: Any, sizes: Any, then: Tuple[Any, Any, Any], rule: Rule,
             fresh: List[Any], grown: List[Grown]) -> Any:
    """*fresh* and *grown* learn which of *part* (its ids *got*, its lengths *sizes*) were not alive
    *then* (the ids, and the lengths and looks beside them), and which hold the rule's least more.
    Returned: at how many counted looks in a row each has now grown."""
    known, held, ran = then
    at = np.searchsorted(known, got)
    old = known[at] == got
    more = sizes - np.where(old, held[at], 0)
    grew, before = more >= rule.least, np.where(old, ran[at], 0)
    runs = np.where(grew, before + 1, 0) if rule.counts else before
    fresh += compress(part, (~old).tolist())
    grown += zip(more[grew].tolist(), compress(part, grew.tolist()), runs[grew].tolist())
    return runs


def _sorted(np: Any, ids: "array.array", lens: "array.array", runs: "array.array") -> Snapshot:
    order = np.frombuffer(ids, np.uint64).argsort(kind="stable")
    return Snapshot(_packed(np.frombuffer(ids, np.uint64)[order], _WORD, _LAST),
                    _packed(np.frombuffer(lens, np.uint64)[order], _WORD, 0),
                    _packed(np.frombuffer(runs, np.uint32)[order], _RUN, 0))


def _then(np: Any, seen: Optional[Snapshot]) -> Optional[Tuple[Any, Any, Any]]:
    """*seen* as arrays to search and subtract from; None for no look before."""
    if seen is None:
        return None
    return (np.frombuffer(seen.ids, np.uint64), np.frombuffer(seen.lens, np.uint64).astype(np.int64),
            np.frombuffer(seen.runs, np.uint32).astype(np.int64))


def look(objects: Sequence[Any], loose: Sequence[Any], seen: Optional[Snapshot], chunk: int,
         mine: Collection[int], rule: Rule) -> Look:
    """*objects* (the collector's list) and *loose* (what it does not list: the buffers and plain
    dicts a census found) as numbers, and what changed since *seen* (None: nothing is compared).
    Every id is asked for once, *chunk* at a time. *mine*: ids never reported (the caller's own
    state). The caller holds real objects in what is returned: drop it as soon as it is read."""
    import numpy as np

    then, kinds = _then(np, seen), _containers(objects) | _containers(loose)
    kept = (array.array(_WORD), array.array(_WORD), array.array(_RUN))
    found: Tuple[List[Any], List[Grown], List[Any]] = ([], [], [])
    for group, fresh in ((objects, found[0]), (loose, found[2])):
        for start in range(0, len(group), chunk):
            part = group[start:start + chunk]
            got, sizes = np.fromiter(map(id, part), np.uint64, len(part)), _sizes(np, part, kinds)
            runs = (np.zeros(len(part), np.int64) if then is None
                    else _compare(np, part, got, sizes, then, rule, fresh, found[1]))
            for column, values, word in zip(kept, (got, sizes, runs), (np.uint64, np.uint64, np.uint32)):
                column.frombytes(values.astype(word).tobytes())
    grown = sorted((one for one in found[1] if id(one[1]) not in mine), key=lambda one: -one[0])
    return Look(_sorted(np, *kept), [thing for thing in found[0] if id(thing) not in mine], grown, found[2])


def entry_bytes(box: Any, most: int, own: bool, counted: Collection[int]) -> float:
    """About how many bytes one more entry costs *box*: what its newest *most* entries hold that the
    collector does not list (a string, a number, bytes) and nothing else counts (*counted*: the ids
    of the buffers a census weighed), and -- when *own* -- its own table's share an entry. An
    estimate: a string two containers share is counted in both. 0.0 for an empty one, and for one
    that changes while it is read."""
    try:
        source = box.items() if isinstance(box, dict) else box
        held = list(islice(reversed(source) if hasattr(source, "__reversed__") else iter(source), most))
        parts = [part for one in held for part in (one if isinstance(box, dict) else (one,))]
        loose = sum(sys.getsizeof(part) for part in parts if not gc.is_tracked(part) and id(part) not in counted)
        return loose / len(held) + (sys.getsizeof(box) / len(box) if own else 0.0)
    except Exception:  # noqa: BLE001 -- emptied or changed under us by the thread that owns it
        return 0.0


def _size(thing: Any) -> int:
    """Bytes of *thing* itself; 0 for one that will not say."""
    try:
        return sys.getsizeof(thing)
    except Exception:  # noqa: BLE001 -- a __sizeof__ of somebody's that raises
        return 0


def weigh(things: Sequence[Any]) -> Dict[str, List[int]]:
    """[how many, bytes] of *things* by the name of their type, the heaviest first."""
    found: Dict[type, List[int]] = {}
    for thing in things:
        tally = found.get(type(thing)) or found.setdefault(type(thing), [0, 0])
        tally[0] += 1
        tally[1] += _size(thing)
    ranked = sorted(found.items(), key=lambda item: -item[1][1])
    return {type_name(kind): tally for kind, tally in ranked}


def reach(roots: Sequence[Any]) -> Set[int]:
    """The ids of *roots* and of everything inside the plain dicts, lists and tuples among them: a
    caller's own state, to leave out of what it reports."""
    found: Set[int] = set()
    todo = list(roots)
    while todo:
        thing = todo.pop()
        if id(thing) not in found:
            found.add(id(thing))
            if isinstance(thing, (dict, list, tuple)):
                todo += gc.get_referents(thing)
    return found

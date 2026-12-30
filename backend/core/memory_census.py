"""memory_census -- what the interpreter is holding, counted.

Two questions a growing footprint asks of Python, answered from the collector's own list
(``gc.get_objects()``) in one pass:

* **how many of each type** -- a leak made of objects shows as a type whose count only rises;
* **how much native memory those objects own** -- an array, a tensor or an image is a small Python
  object over a large buffer the allocator of its library holds, which ``tracemalloc`` may never see.
  A view owns nothing (its base does), so one buffer is counted once.

The collector does not track every object: an ``ndarray`` and a ``bytes`` hold no references, so they
are not in its list. :func:`buffers` finds them one step from what is (the list, dict or attribute
that holds them); a census given them says how many bytes each kind of holder holds. Nor does it
track a dict or a tuple that holds only such things -- ``{"frame": array}`` is in no list of its --
so a buffer is looked for inside those too, however deep, and the way down to it is remembered:
``gc.get_referrers`` will never name an untracked container as anything's holder. (A dict that holds
a dict, and a tuple that holds one, are always tracked; the untracked chains are a dict or a tuple of
tuples.)

The collector's list has NO useful order: a full collection re-lists what it reaches in the order it
reached it (a list's items backwards), so "the last ones" are not the newest. What was made lately
is the tracer's to say, not this module's.

A library is read only when it is ALREADY loaded: the census never imports one. Pure: a list of
objects in, numbers and names out -- it keeps no object. NEVER raises on an object that will not
answer (it counts as nothing).

It is read beside ``tracemalloc``, which traces every allocation -- measured at 1 to 2 microseconds
each -- so nothing here allocates once an object: a ``Counter`` over two million objects took 3 s
traced (an int for each), against 0.1 s untraced. The objects are read a *chunk* at a time through
C-level iterators, which also keeps each hold of the interpreter short.
"""
from __future__ import annotations

import functools
import gc
import sys
from bisect import bisect_right
from collections import Counter
from itertools import compress
from operator import not_
from typing import Any, Callable, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence, Set, Tuple

MB = 1024.0 * 1024.0
BYTES = "bytes"
#: (what it is called, the module that must already be loaded, the type's name in it).
_NATIVE = (("ndarray", "numpy", "ndarray"), ("tensor", "torch", "Tensor"), ("image", "PIL.Image", "Image"))
#: Of those, the kinds the collector does not track: found through what holds them.
_UNTRACKED = ("ndarray",)


def type_name(kind: type) -> str:
    """``module.Qualified.Name``; a builtin by its bare name."""
    module = getattr(kind, "__module__", "") or ""
    name = getattr(kind, "__qualname__", "") or getattr(kind, "__name__", "?")
    return name if module in ("", "builtins") else f"{module}.{name}"


def native_kinds() -> Dict[type, str]:
    """The buffer-owning types of the libraries loaded so far, by what each is called."""
    found: Dict[type, str] = {}
    for label, module, name in _NATIVE:
        kind = getattr(sys.modules.get(module), name, None)
        if isinstance(kind, type):
            found[kind] = label
    return found


def owned_bytes(label: str, thing: Any) -> int:
    """Bytes of native memory *thing* itself owns; 0 for a view, and for one that will not say."""
    try:
        if label == "ndarray":
            return int(thing.nbytes) if thing.base is None else 0
        if label == "tensor":
            return int(thing.element_size() * thing.nelement()) if thing._base is None else 0
        if label == "image":
            return int(thing.size[0] * thing.size[1] * len(thing.getbands())) if thing.im is not None else 0
        return len(thing)
    except Exception:  # noqa: BLE001 -- freed under us, or a subclass that answers otherwise
        return 0


def _labels(kinds: Iterable[type]) -> Dict[type, str]:
    """Which of *kinds* is (a subclass of) a tracked buffer-owning type, and what it is called."""
    native = {kind: label for kind, label in native_kinds().items() if label not in _UNTRACKED}
    return {kind: label for kind in kinds for base, label in native.items() if issubclass(kind, base)}


def of_kinds(things: Sequence[Any], kinds: Any) -> Iterator[Any]:
    """Those of *things* whose type is one of *kinds* (a dict or a set), with no step of Python for the rest."""
    return compress(things, map(kinds.__contains__, map(type, things)))


def _counts(objects: List[Any], chunk: int) -> Dict[type, int]:
    """How many of each type. Each chunk's types are numbered, the numbers sorted, and a run of one
    number is that many objects: no allocation an object."""
    number: Dict[type, int] = {}
    kinds: List[type] = []
    counts: List[int] = []
    for start in range(0, len(objects), chunk):
        part = objects[start:start + chunk]
        for kind in set(map(type, part)) - number.keys():
            number[kind] = len(kinds)
            kinds.append(kind)
            counts.append(0)
        order, at = sorted(map(number.__getitem__, map(type, part))), 0
        while at < len(order):
            end = bisect_right(order, order[at], at)
            counts[order[at]] += end - at
            at = end
    return dict(zip(kinds, counts))


def _tracked(objects: List[Any], labels: Mapping[type, str], native: Dict[str, List[int]]) -> None:
    for thing in of_kinds(objects, labels) if labels else ():
        label = labels[type(thing)]
        native.setdefault(label, [0, 0])[0] += 1
        native[label][1] += owned_bytes(label, thing)


def _buffers(things: Sequence[Any], kinds: Mapping[type, str], big_bytes: int) -> List[Any]:
    """Of *things*: the arrays, and the byte buffers of *big_bytes* or more."""
    return [thing for thing in of_kinds(things, kinds) if kinds[type(thing)] != BYTES or len(thing) >= big_bytes]


Held = Tuple[int, str, str, Any]


_BOXES = frozenset({dict, tuple})


def _loose(things: Sequence[Any]) -> List[Any]:
    """The dicts and tuples among *things* that the collector does not track."""
    return list(compress(of_kinds(things, _BOXES), map(not_, map(gc.is_tracked, of_kinds(things, _BOXES)))))


def _inside(things: Sequence[Any], deep: int) -> List[Any]:
    """Everything the untracked containers among *things* hold, *deep* levels of them down and no
    further: no step of Python for any one of them, and an end even if they hold each other."""
    out: List[Any] = []
    boxes = _loose(things)
    for _ in range(deep):
        held = gc.get_referents(*boxes) if boxes else []
        out += held
        boxes = _loose(held)
    return out


def _find(things: Sequence[Any], within: Any, wanted: Callable[[Sequence[Any]], List[Any]],
          trail: Dict[int, Any], seen: Set[int]) -> Iterator[Any]:
    """The buffers among *things* and inside the untracked containers among them. *trail* learns, for a
    buffer found inside a container and for each container on the way to it, the container it was
    found in (*within*: the one *things* came out of; None at the top, where the collector can see)."""
    for thing in wanted(things):
        if within is not None:
            trail.setdefault(id(thing), within)
        yield thing
    for box in _loose(things):
        if id(box) not in seen:
            seen.add(id(box))
            inner = list(_find(gc.get_referents(box), box, wanted, trail, seen))
            if inner and within is not None:
                trail.setdefault(id(box), within)
            yield from inner


def _plain(things: Sequence[Any], known: Set[int]) -> List[Any]:
    """The dicts among *things* that the collector does not track, each once (*known*: the ids of
    those told before). Such a dict holds only things the collector does not list either."""
    found = {id(box): box for box in _loose(things) if type(box) is dict}
    new = [box for key, box in found.items() if key not in known]
    known.update(found)
    return new


def buffers(objects: List[Any], big_bytes: int, chunk: int, deep: int,
            trail: Optional[Dict[int, Any]] = None, plain: Optional[List[Any]] = None) -> List[Held]:
    """Every array and every byte buffer of *big_bytes* or more held by one of *objects* (directly, or
    through at most *deep* untracked containers, one inside the other), each once: (bytes it owns, its
    kind, the type holding it, the buffer itself). *trail* learns the untracked container each one
    was found in, by its id; *plain* learns every dict the collector does not track that one of
    *objects* holds (each once): the same pass sees them. A chunk is
    asked at once what it holds; only one that holds a buffer is asked object by object. The caller
    holds real objects: drop the lists, and the trail, as soon as they are read."""
    kinds = {kind: label for kind, label in native_kinds().items() if label in _UNTRACKED}
    kinds.update({bytes: BYTES, bytearray: BYTES})
    wanted = functools.partial(_buffers, kinds=kinds, big_bytes=big_bytes)
    way: Dict[int, Any] = {} if trail is None else trail
    seen, boxes, found, known = set(), set(), [], set()
    for start in range(0, len(objects), chunk):
        part = objects[start:start + chunk]
        flat = gc.get_referents(*part)
        if plain is not None:
            plain += _plain(flat, known)
        for holder in part if wanted(flat + _inside(flat, deep)) else ():
            for thing in _find(gc.get_referents(holder), None, wanted, way, boxes):
                if id(thing) not in seen:
                    seen.add(id(thing))
                    label = kinds[type(thing)]
                    found.append((owned_bytes(label, thing), label, type_name(type(holder)), thing))
    return found


def take(objects: List[Any], *, top: int, chunk: int, held: Sequence[Held] = ()) -> Dict[str, Any]:
    """The census of *objects*, read *chunk* at a time: ``objects`` (how many), ``types`` (count by
    name), ``native`` (count and MB by kind, those of *held* among them) and ``holders`` (bytes of
    *held* by the type that holds them, the *top* of them)."""
    kinds = _counts(objects, chunk)
    native: Dict[str, List[int]] = {}
    holders: Counter = Counter()
    _tracked(objects, _labels(kinds), native)
    for size, label, holder, _ in held:
        native.setdefault(label, [0, 0])[0] += 1
        native[label][1] += size
        holders[holder] += size
    types: Counter = Counter()
    for kind, count in kinds.items():
        types[type_name(kind)] += count
    return {"objects": len(objects), "types": dict(types), "holders": dict(holders.most_common(top)),
            "native": {label: {"count": count, "mb": round(size / MB, 2)} for label, (count, size) in native.items()}}


def delta(before: Mapping[str, Any], after: Mapping[str, Any], top: int) -> Dict[str, Any]:
    """What grew from *before* to *after*: the *top* types by count (one that shrank is left out), the
    objects in all, and each native kind's change."""
    old, then = before.get("types") or {}, before.get("native") or {}
    grown = {name: count - old.get(name, 0) for name, count in after["types"].items() if count > old.get(name, 0)}
    native = {label: {"count": now["count"] - then.get(label, {}).get("count", 0),
                      "mb": round(now["mb"] - then.get(label, {}).get("mb", 0.0), 2)}
              for label, now in after["native"].items()}
    return {"objects": after["objects"] - before.get("objects", 0), "native": native,
            "types": dict(sorted(grown.items(), key=lambda item: -item[1])[:top])}


def kinds_named(objects: List[Any], names: Iterable[str]) -> Set[type]:
    """The types among *objects* called one of *names*."""
    wanted = set(names)
    return {kind for kind in set(map(type, objects)) if type_name(kind) in wanted}

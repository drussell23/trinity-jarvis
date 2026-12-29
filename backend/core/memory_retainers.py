"""memory_retainers -- who holds an object: the container that will not let it go.

An allocation's stack says where memory was made; it does not say why it is still there. For an
object that should have been freed, this walks ``gc.get_referrers`` upward, breadth first, to the
nearest thing that is alive for a reason of its own -- a module's global, a class, a frame -- and
says the way down in one line (a suspended function on the way is named as its coroutine)::

    module backend.voice.cache._SEEN -> backend.voice.cache.Store.rows -> dict[1532].last -> numpy.ndarray

Each step names its holder: a module or class attribute by name, an object's attribute as the class
writes it, a container by its type and length. A dict key that is not a plain name is told by its
type, never its value (a key can be what somebody said).

Every bound is the caller's (the policy's): how deep, how many holders a step follows, how long the
whole walk may take, how large a dict is searched for a key. The walk keeps real objects only while
it runs; what it returns is text, so the tracer holds nothing it traced. Its own frames and
containers are never reported as holders.

NEVER raises on an object that will not answer: that step is named by its type alone.
"""
from __future__ import annotations

import gc
import sys
import time
import types
from collections import deque
from dataclasses import dataclass, field
from itertools import chain
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from backend.core.memory_census import type_name

_KEYS = ("max_depth", "width", "budget_s", "scan_items", "label_chars")
_CONTAINERS = (list, tuple, set, frozenset, deque)
_ROOTS = (types.ModuleType, type, types.FrameType)
SPENT, UNSEEN = "(budget spent)", "(held by running code, or by native code)"
#: Code that is running or suspended, and where each kind keeps its code object. Python 3.11 keeps a
#: running function's locals out of the collector's sight; a suspended one is seen as its generator
#: or coroutine.
_RUNNING = ((types.FrameType, "frame", "f_code"), (types.GeneratorType, "generator", "gi_code"),
            (types.CoroutineType, "coroutine", "cr_code"), (types.AsyncGeneratorType, "async generator", "ag_code"))


@dataclass(frozen=True)
class Limits:
    max_depth: int
    width: int
    budget_s: float
    scan_items: int
    label_chars: int
    own_files: FrozenSet[str] = frozenset()


def parse(raw: Any, own_files: Iterable[str] = ()) -> Limits:
    """The policy's limits; ValueError names the first that is missing. *own_files*: code whose frames
    are the caller's own machinery, never a holder."""
    from backend.core.measured_run import positive

    found = positive(raw, *_KEYS)
    return Limits(int(found["max_depth"]), int(found["width"]), found["budget_s"], int(found["scan_items"]),
                  int(found["label_chars"]), frozenset({__file__, *own_files}))


@dataclass
class _Walk:
    limits: Limits
    nodes: Dict[int, Any]                                   # every object on the way, by id
    via: Dict[int, Any] = field(default_factory=dict)       # holder id -> what it holds, one step down
    mine: Set[int] = field(default_factory=set)             # the walk's own containers: never holders
    loose: Mapping[int, Any] = field(default_factory=dict)  # id -> the untracked container that holds it


def _module_of(space: Any) -> str:
    """The module whose namespace the dict *space* is, or ''."""
    name = space.get("__name__") if type(space) is dict else None
    module = sys.modules.get(name) if isinstance(name, str) else None
    return name if module is not None and getattr(module, "__dict__", None) is space else ""


def _is_root(holder: Any) -> bool:
    return isinstance(holder, _ROOTS) or bool(_module_of(holder))


def _skipped(holder: Any, walk: _Walk) -> bool:
    """Is *holder* the walk's own (a container of it, a frame of its code) or already on the way?"""
    if id(holder) in walk.mine or id(holder) in walk.nodes:
        return True
    return isinstance(holder, types.FrameType) and holder.f_code.co_filename in walk.limits.own_files


def _climb(frontier: List[Any], walk: _Walk) -> Tuple[Any, List[Any]]:
    """One step up from *frontier*: (a root holding one of them, or None; else the holders to go on from)."""
    wanted = {id(one) for one in frontier}
    unseen = (walk.loose[id(one)] for one in frontier if id(one) in walk.loose)       # the collector names no untracked holder
    holders = [holder for holder in chain(gc.get_referrers(*frontier), unseen) if not _skipped(holder, walk)]
    fresh: List[Any] = []
    for holder in sorted(holders, key=_is_root, reverse=True)[:walk.limits.width]:
        held = next((one for one in gc.get_referents(holder) if id(one) in wanted), None)
        if held is None:
            continue
        walk.via[id(holder)], walk.nodes[id(holder)] = held, holder
        if _is_root(holder):
            return holder, []
        fresh.append(holder)
    return None, fresh


def _namespace(holder: Any) -> Optional[dict]:
    """The dict *holder* keeps its attributes in, or None."""
    try:
        space = vars(holder)
    except TypeError:
        return None
    return space if type(space) is dict else None


def _key(space: Any, held: Any, limits: Limits) -> str:
    """How *space* names *held*: ``.name``, ``[KeyType]``, or '' (not found, or too large to search)."""
    if len(space) > limits.scan_items:
        return ""
    try:
        key = next(key for key, value in list(space.items()) if value is held)
    except (StopIteration, RuntimeError):
        return ""
    plain = isinstance(key, str) and key.isidentifier()
    return f".{key[:limits.label_chars]}" if plain else f"[{type(key).__name__}]"


def _running(holder: Any) -> str:
    """``coroutine path in function`` for code that is running or suspended; '' for anything else."""
    from backend.core.turn_trace import place

    for kind, word, attribute in _RUNNING:
        if isinstance(holder, kind):
            code = getattr(holder, attribute)
            return f"{word} {place(code.co_filename, code.co_name)}"
    return ""


def _label(holder: Any, held: Any, limits: Limits) -> str:
    """One holder, named, with how it names what it holds."""
    if _running(holder):
        return _running(holder)
    if _module_of(holder):
        return f"module {_module_of(holder)}{_key(holder, held, limits)}"
    if type(holder) is dict:
        return f"dict[{len(holder)}]{_key(holder, held, limits)}"
    if isinstance(holder, _CONTAINERS):
        return f"{type(holder).__name__}[{len(holder)}]"
    name = f"class {type_name(holder)}" if isinstance(holder, type) else (
        f"module {holder.__name__}" if isinstance(holder, types.ModuleType) else type_name(type(holder)))
    space = _namespace(holder)
    return name if space is None or space is held else name + _key(space, held, limits)


def _owns(owner: Any, space: Any) -> bool:
    """Is the dict *space* where *owner* keeps its attributes?"""
    return type(space) is dict and not _module_of(space) and (isinstance(owner, type) or _namespace(owner) is space)


def said(top: Any, walk: _Walk) -> str:
    """The way down from *top* to the object the walk began at, in one line."""
    hops: List[Tuple[Any, Any]] = []
    while id(top) in walk.via:
        hops.append((top, walk.via[id(top)]))
        top = walk.via[id(top)]
    parts: List[str] = []
    for index, (holder, held) in enumerate(hops):
        if index and parts and _owns(hops[index - 1][0], holder):
            parts[-1] += _key(holder, held, walk.limits)        # the attribute, written after its owner
        else:
            parts.append(_label(holder, held, walk.limits))
    return " -> ".join([*parts, type_name(type(top))])


def trace(target: Any, limits: Limits, base: Set[int], spent: Callable[[], bool],
          loose: Optional[Mapping[int, Any]] = None) -> str:
    """The shortest chain of holders from a root down to *target*, or how far the walk got and why."""
    walk, frontier, why = _Walk(limits, {id(target): target}, loose=loose or {}), [target], ""
    for _ in range(limits.max_depth):
        if spent():
            why = SPENT
            break
        walk.mine = base | {id(frontier), id(walk.via), id(walk.nodes)}
        root, higher = _climb(frontier, walk)
        if root is not None:
            return said(root, walk)
        if not higher:
            why = UNSEEN
            break
        frontier = higher
    return f"{why or f'(deeper than {limits.max_depth})'} {said(frontier[0], walk)}"


def paths(targets: Sequence[Any], limits: Limits, *, clock: Callable[[], float] = time.monotonic,
          mine: Iterable[Any] = (), loose: Optional[Mapping[int, Any]] = None) -> List[str]:
    """For each of *targets*, who holds it, as text. *mine*: containers of the caller's that hold the
    targets and are not to be named. *loose*: by id, the untracked container that holds an object
    (``memory_census.buffers`` learns them): the collector lists no such holder. One time budget for
    all of them."""
    deadline = clock() + limits.budget_s
    base = {id(targets), id(loose), *(id(one) for one in mine)}
    return [trace(target, limits, base, lambda: clock() >= deadline, loose) for target in targets]

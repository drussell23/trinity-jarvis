"""Exercise 12.7 — reference solution. See the starter for the statement."""
from __future__ import annotations

from collections import OrderedDict
from typing import Any, Callable, Dict, Optional, Tuple

TOOL_PREFIX, DIFF_PREFIX, OP_PREFIX = "t-", "d-", "o-"
TOOL_SIZE = (50, 1, 10_000)
DIFF_SIZE = (30, 1, 1_000)
OP_SIZE = (50, 1, 5_000)

BUFFERING, COMMITTED, EXPANDED = "buffering", "committed", "expanded"
DIFF_OUTCOMES = ("pending", "applied", "rejected", "superseded", "failed")
OTHER_PREFIXES = ("n-", "p-", "q-", "b-", "a-")


def capacity_from_env(raw: Optional[str], default: int, lo: int, hi: int) -> int:
    s = (raw or "").strip()
    if not s:
        return default
    try:
        n = int(s)
    except (TypeError, ValueError):
        return default
    return lo if n < lo else hi if n > hi else n


class RefRing:
    def __init__(self, prefix: str, capacity: int,
                 on_evict: Optional[Callable[[str, Any], None]] = None) -> None:
        self._prefix = prefix
        self._cap = max(1, int(capacity))
        self._items: "OrderedDict[str, Any]" = OrderedDict()
        self._next = 1
        self._on_evict = on_evict

    def add(self, value: Any) -> str:
        ref = f"{self._prefix}{self._next}"
        self._next += 1                      # never reused: the safety contract of /expand
        return self.put(ref, value)

    def put(self, ref: str, value: Any) -> str:
        self._items.pop(ref, None)           # an earlier entry of this name goes, and is not "evicted"
        self._items[ref] = value
        while len(self._items) > self._cap:
            old_ref, old = self._items.popitem(last=False)
            if self._on_evict is not None:
                self._on_evict(old_ref, old)
        return ref

    def get(self, ref: Any) -> Any:
        return self._items.get(ref) if isinstance(ref, str) else None

    def replace(self, ref: str, value: Any) -> bool:
        if ref not in self._items:
            return False
        self._items[ref] = value             # assignment to an existing key keeps its position
        return True

    def pop(self, ref: str) -> Any:
        return self._items.pop(ref, None) if isinstance(ref, str) else None

    def clear(self) -> None:
        self._items.clear()                  # the counter survives

    def refs(self) -> Tuple[str, ...]:
        return tuple(self._items)

    @property
    def next_seq(self) -> int:
        return self._next

    def __len__(self) -> int:
        return len(self._items)


def _s(x: Any) -> str:
    return "" if x is None else str(x)


class OpNumbers:
    """The event spine's ``o-`` numbers as the op buffer sees them: ``op_events.ref_for``
    (governance/op_events.py:85) over ``event_spine.new_id``. One counter, never reset. An op keeps the
    number it was first given, for the newest ``remember`` ops (the one numbered first is forgotten first).
    """

    def __init__(self, remember: int = 512) -> None:
        self._next = 1
        self._remember = remember
        self._refs: "OrderedDict[str, str]" = OrderedDict()

    def new(self) -> str:
        """The next ``o-N``. O(1)."""
        ref = f"{OP_PREFIX}{self._next}"
        self._next += 1
        return ref

    def ref_for(self, op_id: str) -> Optional[str]:
        """The op's ``o-N``, given on first asking; None for an empty id. O(1)."""
        if not op_id:
            return None
        if op_id not in self._refs:
            self._refs[op_id] = self.new()
            while len(self._refs) > self._remember:
                self._refs.popitem(last=False)
        return self._refs.get(op_id)


class OpBlocks:
    def __init__(self, capacity: int = OP_SIZE[0], numbers: Optional[OpNumbers] = None) -> None:
        self._numbers = numbers
        self._active: Dict[str, str] = {}
        self._ring = RefRing(OP_PREFIX, capacity, on_evict=self._evicted)

    def _evicted(self, ref: str, block: Dict[str, Any]) -> None:
        # Prune only if the index still points at THIS block (a newer start may have re-indexed).
        if block["state"] == BUFFERING and self._active.get(block["op_id"]) == ref:
            del self._active[block["op_id"]]

    def start(self, op_id: Any) -> Optional[str]:
        op_id = _s(op_id)
        if not op_id:
            return None
        ref = self._active.get(op_id)
        if ref is not None:
            cur = self._ring.get(ref)
            if cur is not None and cur["state"] == BUFFERING:
                return ref
        ref = self._name(op_id)
        self._active[op_id] = ref            # index first: eviction inside put may consult it
        return self._ring.put(ref, {"ref": ref, "op_id": op_id, "lines": (), "summary": "", "state": BUFFERING})

    def _name(self, op_id: str) -> str:
        if self._numbers is None:
            return op_id                     # never a number of our own: it could be another op's
        ref = self._numbers.ref_for(op_id)
        if ref is not None and self._ring.get(ref) is not None:
            ref = self._numbers.new()        # its first block is still here: a second number
        return op_id if ref is None or self._ring.get(ref) is not None else ref

    def append(self, op_id: Any, line: Any) -> bool:
        ref = self._active.get(_s(op_id))
        cur = self._ring.get(ref)
        if cur is None or cur["state"] != BUFFERING:
            return False
        self._ring.replace(ref, dict(cur, lines=cur["lines"] + (_s(line),)))
        return True

    def commit(self, op_id: Any, summary: Any) -> Optional[Dict[str, Any]]:
        ref = self._active.pop(_s(op_id), None)
        cur = self._ring.get(ref)
        if cur is None:
            return None
        if cur["state"] != BUFFERING:
            return cur
        new = dict(cur, summary=_s(summary), state=COMMITTED)
        self._ring.replace(ref, new)
        return new

    def discard(self, op_id: Any) -> Optional[Dict[str, Any]]:
        ref = self._active.pop(_s(op_id), None)
        return None if ref is None else self._ring.pop(ref)

    def mark_expanded(self, ref: Any) -> Optional[Dict[str, Any]]:
        cur = self._ring.get(ref)
        if cur is None or cur["state"] != COMMITTED:
            return cur
        new = dict(cur, state=EXPANDED)
        self._ring.replace(ref, new)
        return new

    def lookup(self, ref: Any) -> Optional[Dict[str, Any]]:
        return self._ring.get(ref)

    def find_by_op(self, op_id: Any) -> Tuple[Dict[str, Any], ...]:
        if not isinstance(op_id, str) or not op_id:
            return ()
        return tuple(self._ring.get(r) for r in self._ring.refs() if self._ring.get(r)["op_id"] == op_id)

    def active(self) -> Tuple[str, ...]:
        return tuple(self._active)

    def refs(self) -> Tuple[str, ...]:
        return self._ring.refs()


class Diffs:
    def __init__(self, capacity: int = DIFF_SIZE[0]) -> None:
        self._ring = RefRing(DIFF_PREFIX, capacity)

    def add(self, op_id: str) -> str:
        return self._ring.add({"op_id": op_id, "outcome": "pending"})

    def mark_applied(self, ref: Any, outcome: Any) -> Optional[str]:
        cur = self._ring.get(ref)
        if cur is None:
            return None
        if cur["outcome"] != "pending":      # terminal: frozen
            return cur["outcome"]
        s = outcome.strip().lower() if isinstance(outcome, str) else ""
        new = s if s in DIFF_OUTCOMES else "pending"
        self._ring.replace(ref, dict(cur, outcome=new))
        return new

    def outcome(self, ref: Any) -> Optional[str]:
        cur = self._ring.get(ref)
        return None if cur is None else cur["outcome"]

    def refs(self) -> Tuple[str, ...]:
        return self._ring.refs()


def expand(arg: str, tools: RefRing, diffs: Diffs, ops: OpBlocks) -> Tuple[str, Any]:
    a = (arg or "").strip()
    if not a:
        return ("summary", None)
    if a.startswith(TOOL_PREFIX):
        return ("tool", tools.get(a))
    if a.startswith(DIFF_PREFIX):
        return ("diff", diffs.outcome(a))
    if a.startswith(OP_PREFIX):
        return ("op", ops.mark_expanded(a) if ops.lookup(a) is not None else None)
    if a.startswith(OTHER_PREFIXES):
        return ("other", None)
    matches = ops.find_by_op(a)
    return ("op", ops.mark_expanded(matches[-1]["ref"]) if matches else None)

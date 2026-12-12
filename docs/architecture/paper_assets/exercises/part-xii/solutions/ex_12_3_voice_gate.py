"""Exercise 12.3 — reference solution. See the starter for the statement."""
from __future__ import annotations

import hashlib
from collections import OrderedDict, deque
from typing import Any, Deque, Dict, Optional, Tuple

NARRATE_TYPES = frozenset({"INTENT", "DECISION", "POSTMORTEM"})
MAX_NARRATED_IDS = 1000
QUEUE_MAXSIZE = 50
DEFAULT_DEBOUNCE_S = 60.0

DISABLED, FILTERED, DUPLICATE, QUEUED = "disabled", "filtered", "duplicate", "queued"
NARRATED, DEBOUNCED, SILENT = "narrated", "debounced", "silent"


def notification_id(op_id: str, msg_type: str) -> str:
    return hashlib.sha256(f"{op_id}:{msg_type}".encode()).hexdigest()[:12]


def map_phase(msg_type: str, payload: Optional[Dict[str, Any]] = None) -> str:
    p = payload or {}
    if msg_type == "INTENT":
        return "signal_detected"
    if msg_type == "POSTMORTEM":
        rc = p.get("root_cause", "")
        return "verify_regression" if isinstance(rc, str) and rc.startswith("verify_regression") else "postmortem"
    if msg_type == "DECISION":
        reason = p.get("reason_code", "")
        if reason == "duplication":
            return "duplication_blocked"
        if reason == "similarity_escalation":
            return "similarity_escalated"
        # "applied"/"validated" and the fall-through both map to "applied": a ROUTE decision
        # (outcome "standard") is announced as an application.
        return "approve" if p.get("outcome", "") == "blocked" else "applied"
    return "signal_detected"


class NarrationGate:
    def __init__(self, debounce_s: float = DEFAULT_DEBOUNCE_S, *, enabled: bool = True,
                 synth_available: bool = True) -> None:
        self._debounce_s = debounce_s
        self._enabled = enabled
        self._synth = synth_available
        self._queue: Deque[Tuple[str, str, Dict[str, Any]]] = deque()
        # Insertion-ordered and never refreshed on a hit: a FIFO-bounded set (the source calls it
        # an LRU, but nothing moves an id to the end when it is seen again).
        self._ids: "OrderedDict[str, None]" = OrderedDict()
        self._last = float("-inf")
        self._shed = 0

    def send(self, msg_type: str, op_id: str, payload: Optional[Dict[str, Any]] = None) -> str:
        if not self._enabled:
            return DISABLED
        if msg_type not in NARRATE_TYPES:
            return FILTERED
        if notification_id(op_id, msg_type) in self._ids:
            return DUPLICATE
        if len(self._queue) >= QUEUE_MAXSIZE:
            self._queue.popleft()          # DROP_OLDEST, whatever its type
            self._shed += 1
        self._queue.append((op_id, msg_type, dict(payload or {})))
        return QUEUED

    def narrate_next(self, now: float) -> Optional[Tuple[str, str, str, str]]:
        if not self._queue:
            return None
        op_id, msg_type, payload = self._queue.popleft()
        phase = map_phase(msg_type, payload)
        nid = notification_id(op_id, msg_type)
        if nid in self._ids:
            return (DUPLICATE, op_id, msg_type, phase)
        if msg_type == "INTENT" and (now - self._last) < self._debounce_s:
            return (DEBOUNCED, op_id, msg_type, phase)
        if not self._synth:
            return (SILENT, op_id, msg_type, phase)
        self._ids[nid] = None
        if len(self._ids) > MAX_NARRATED_IDS:
            self._ids.popitem(last=False)
        self._last = now
        return (NARRATED, op_id, msg_type, phase)

    @property
    def shed_count(self) -> int:
        return self._shed

    def queued(self) -> Tuple[Tuple[str, str], ...]:
        return tuple((op, t) for op, t, _ in self._queue)

    def narrated_ids(self) -> Tuple[str, ...]:
        return tuple(self._ids)

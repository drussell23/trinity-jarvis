"""Exercise 12.1 — reference solution. See the starter for the statement."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

MESSAGE_TYPES: Tuple[str, ...] = ("INTENT", "PLAN", "HEARTBEAT", "DECISION", "POSTMORTEM")

DUPLICATE = "duplicate"
FIRST_NOT_INTENT = "first_not_intent"
SEQ_GAP = "seq_gap"
SEQ_REGRESS = "seq_regress"
BAD_PARENT = "bad_parent"
AFTER_POSTMORTEM = "after_postmortem"


@dataclass
class Message:
    msg_type: str
    op_id: str
    seq: int
    causal_parent_seq: Optional[int]
    payload: Dict[str, Any] = field(default_factory=dict)
    idempotency_key: str = ""
    global_seq: int = 0
    correlation_id: str = ""


class Emitter:
    def __init__(self, transports: Sequence[Any], boot_id: str, global_start: int = 1) -> None:
        self._transports = list(transports)
        self._boot_id = boot_id
        self._seq: Dict[str, int] = {}
        self._next_global = global_start
        self._correlation = ""
        self.failures: List[Tuple[int, int]] = []

    def set_correlation_id(self, correlation_id: str) -> None:
        self._correlation = correlation_id

    def emit(self, msg_type: str, op_id: str, payload: Optional[Dict[str, Any]] = None) -> Message:
        if msg_type not in MESSAGE_TYPES:
            raise ValueError(f"unknown message type {msg_type!r}")
        current = self._seq.get(op_id, 0)
        # _prev_seq is read BEFORE _next_seq; INTENT ignores it and always has no parent.
        parent = None if msg_type == "INTENT" else (current if current >= 1 else None)
        seq = current + 1
        self._seq[op_id] = seq
        msg = Message(msg_type, op_id, seq, parent, dict(payload or {}))
        msg.idempotency_key = f"{op_id}:{self._boot_id}:{msg_type.lower()}:{seq}"
        msg.global_seq = self._next_global
        self._next_global += 1
        if not msg.correlation_id:
            msg.correlation_id = self._correlation or op_id
        for i, transport in enumerate(self._transports):
            try:
                transport.send(msg)
            except Exception:  # fault isolation: the next transport still gets the message
                self.failures.append((i, seq))
        return msg


def postmortem_is_failure(payload: Any) -> bool:
    try:
        return bool((payload or {}).get("failed_phase"))
    except Exception:  # no .get: unreadable is not evidence of failure
        return False


def audit(stream: Sequence[Message]) -> List[Tuple[str, str, int]]:
    out: List[Tuple[str, str, int]] = []
    keys: Dict[str, set] = {}
    high: Dict[str, int] = {}
    closed: set = set()
    for m in stream:
        op = m.op_id
        seen = keys.setdefault(op, set())
        if m.idempotency_key in seen:
            out.append((op, DUPLICATE, m.seq))
            continue
        first = op not in high
        h = high.get(op, 0)
        if first and m.msg_type != "INTENT":
            out.append((op, FIRST_NOT_INTENT, m.seq))
        if op in closed:
            out.append((op, AFTER_POSTMORTEM, m.seq))
        if m.seq <= h:
            out.append((op, SEQ_REGRESS, m.seq))
        elif m.seq > h + 1:
            out.append((op, SEQ_GAP, m.seq))
        expected = None if (m.msg_type == "INTENT" or m.seq == 1) else m.seq - 1
        if m.causal_parent_seq != expected:
            out.append((op, BAD_PARENT, m.seq))
        seen.add(m.idempotency_key)
        high[op] = max(h, m.seq)
        if m.msg_type == "POSTMORTEM":
            closed.add(op)
    return out


def open_ops(stream: Sequence[Message]) -> List[str]:
    order: Dict[str, None] = {}
    closed = set()
    for m in stream:
        order.setdefault(m.op_id, None)
        if m.msg_type == "POSTMORTEM":
            closed.add(m.op_id)
    return [op for op in order if op not in closed]

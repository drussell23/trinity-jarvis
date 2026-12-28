"""op_events - an operation's life, said on the event spine under one ``o-N`` reference.

WHY
---
An operation had two names: the engine's op id (a long opaque string in the
logs) and the cockpit's ``o-N`` (a per-run counter in ``op_block_buffer``).
Neither could be searched for in the other's output, and ``o-3`` meant a
different operation after every restart.

WHAT
----
:func:`ref_for` gives an op id its ``o-N`` from the spine's shared counter
(``backend.core.event_spine``), once, and remembers it (the newest
``op_refs_max`` operations). The cockpit's block buffer asks here too, so the
journal, the supervisor's log and ``/replay o-N`` name an operation alike.

:func:`started`, :func:`phase` and :func:`ended` publish the operation's
events. They are called from the engine's own seams (the orchestrator's
``run`` and the phase dispatcher), cost a dict and an enqueue, and NEVER
raise: an operation is never slowed or failed by its own reporting. With no
spine in this process they do nothing and :func:`ref_for` answers None.
"""
from __future__ import annotations

import asyncio
import logging
import threading
from collections import OrderedDict
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_refs: "OrderedDict[str, str]" = OrderedDict()

#: The terminal phases an operation can end in, and the event each is.
_ENDED = {"COMPLETE": "op.completed", "CANCELLED": "op.cancelled", "POSTMORTEM": "op.failed", "EXPIRED": "op.failed"}
_FAILED = "op.failed"


def known_ref(op_id: Any) -> Optional[str]:
    """The ``o-N`` *op_id* already has; None when it has none. Mints nothing."""
    with _lock:
        return _refs.get(str(op_id))


def ref_for(op_id: Any) -> Optional[str]:
    """The ``o-N`` of *op_id*, given on first asking. None when this process
    has no spine, the id is empty, or no identifier could be had. NEVER raises."""
    key = str(op_id or "")
    if not key:
        return None
    try:
        from backend.core import event_spine
        attached = event_spine.spine()
        if attached is None:
            return None
        with _lock:
            ref = _refs.get(key)
            if ref is None:
                ref = event_spine.new_id("op")
                if ref is None:
                    return None
                _refs[key] = ref
                while len(_refs) > attached.s.op_refs_max:
                    _refs.popitem(last=False)
            return ref
    except Exception as exc:  # noqa: BLE001 -- reporting never fails the operation
        logger.debug("[op_events] no reference for %s: %s", key[:16], exc)
        return None


def _publish(kind: str, op_id: Any, say: str, data: Dict[str, Any]) -> bool:
    try:
        ref = ref_for(op_id)
        if ref is None:
            return False
        from backend.core import event_spine
        return event_spine.publish(kind, say, id=ref, data=dict(data, op_id=str(op_id)))
    except Exception as exc:  # noqa: BLE001
        logger.debug("[op_events] %s not published: %s", kind, exc)
        return False


def started(ctx: Any) -> bool:
    """The operation *ctx* has begun: what it is for, in its own words."""
    said = str(getattr(ctx, "description", "") or "").strip() or "an operation with no description"
    return _publish("op.started", getattr(ctx, "op_id", ""), said, {})


def phase(ctx: Any, phase_name: Any) -> bool:
    """The operation *ctx* is entering *phase_name* (a phase or its name)."""
    name = str(getattr(phase_name, "name", phase_name))
    return _publish("op.phase", getattr(ctx, "op_id", ""), name.lower().replace("_", " "), {"phase": name})


def ended(ctx: Any, raised: Optional[BaseException] = None) -> bool:
    """The operation ended as *ctx* (its terminal context) says: completed,
    cancelled, failed, or -- left in a phase that is not an ending -- failed. The reason is
    the context's own ``terminal_reason_code``, as it is. *raised* is what
    is leaving the pipeline, if anything is: an operation left mid-phase by
    its task's cancellation was cancelled, not failed."""
    name = str(getattr(getattr(ctx, "phase", None), "name", "") or "")
    reason = str(getattr(ctx, "terminal_reason_code", "") or "")
    kind = _ENDED.get(name, _FAILED)
    if name not in _ENDED and isinstance(raised, asyncio.CancelledError):
        kind, reason = "op.cancelled", reason or "task_cancelled"
    said = kind.split(".", 1)[1] + (f": {reason}" if reason else "")
    return _publish(kind, getattr(ctx, "op_id", ""), said, {"phase": name, "reason": reason})


def attachment(op_id: Any, said: str, data: Dict[str, Any]) -> bool:
    """An attachment of operation *op_id* was refused or withheld: what, where, and why
    (``attachment_admission.record`` is the one caller)."""
    return _publish("op.attachment", op_id, said, data)


def plan_waiting(ctx: Any, plan_sha256: str) -> bool:
    """The operation *ctx*'s plan (digest *plan_sha256*) waits for a person."""
    return _publish("plan.waiting", getattr(ctx, "op_id", ""), "its plan waits for a person's approval",
                    {"plan_sha256": str(plan_sha256 or "")})


def plan_resolved(ctx: Any, decision: Any) -> bool:
    """How the operation *ctx*'s plan was decided (a ``plan_gate.Decision``):
    its verdict, what was said with it, and the digest it was about."""
    verdict = str(getattr(getattr(decision, "verdict", None), "value", "") or "")
    return _publish("plan.resolved", getattr(ctx, "op_id", ""), f"plan: {verdict}",
                    {"verdict": verdict, "detail": str(getattr(decision, "detail", "") or "")[:200],
                     "approver": str(getattr(decision, "approver", "") or ""),
                     "plan_sha256": str(getattr(decision, "plan_sha256", "") or "")})


def reset_for_tests() -> None:
    with _lock:
        _refs.clear()


__all__ = ["attachment", "ended", "known_ref", "phase", "plan_resolved", "plan_waiting", "ref_for",
           "reset_for_tests", "started"]

"""Slice 246 — cooperative human-override preemption registry.

A non-blocking, resumable interrupt distinct from the terminal CancelToken path
(``cancel_token.py``). When a live human intent is submitted while a resurrected
op is actively running, the BackgroundAgentPool sentinel calls
:func:`request_preemption` for that op. The op's tool loop calls
:func:`check_preemption` at each round boundary; if a preemption is pending it
raises :class:`OperationPreemptedError` — a GRACEFUL yield (no hard SIGTERM), at
a coherent round boundary. The pool worker catches it and re-ingests the op via
Slice 245's ``resubmit_resurrected`` (micro-hibernation), so the survivor
re-enters the VIP lane below the human and resumes from its last durable phase.

Kept separate from CancelToken on purpose: a CancelToken fires → terminal
POSTMORTEM. A preemption fires → resumable re-ingest. Conflating them would route
preempted survivors to terminal death. Pure, thread-safe, NEVER raises except the
intentional OperationPreemptedError.
"""
from __future__ import annotations

import contextlib
import os
import threading
from typing import Dict, Iterator, Set

_ENV_ENABLED = "JARVIS_HUMAN_PREEMPTION_ENABLED"

_REQUESTED: Set[str] = set()
#: op id -> how many runs of it stand shielded (:func:`shielded`).
_SHIELDED: Dict[str, int] = {}
_LOCK = threading.Lock()


class OperationPreemptedError(BaseException):
    """Raised at a tool-round boundary when a human override preempts a running
    (resurrected) op. RESUMABLE — the pool re-ingests the op rather than
    terminating it. Distinct from cancel_token.OperationCancelledError.

    Inherits from BaseException (NOT Exception) — deliberately, mirroring
    asyncio.CancelledError. The tool loop is wrapped by broad ``except Exception``
    handlers in candidate_generator / orchestrator that convert failures into
    terminal GenerationResults; a preemption must slip PAST those and reach the
    BackgroundAgentPool worker's explicit ``except OperationPreemptedError`` so
    the survivor is re-ingested, not terminated. finally-blocks still run, so
    resources release cleanly."""

    #: What the cockpit says the op is in while it is aside.
    phase = "PAUSED"

    def __init__(self, op_id: str) -> None:
        self.op_id = op_id
        super().__init__(f"operation preempted by human override: {op_id}")


def human_preemption_enabled() -> bool:
    """Master gate (default-TRUE). NEVER raises."""
    try:
        return os.getenv(_ENV_ENABLED, "true").strip().lower() in (
            "1", "true", "yes", "on",
        )
    except Exception:  # noqa: BLE001
        return False


@contextlib.contextmanager
def shielded(op_id: str) -> Iterator[None]:
    """The enclosed run of *op_id* is the owner's own work: nothing preempts
    it. A preemption is asked FOR the owner -- so an op the owner asked for is
    never its subject, whoever asks and by whatever path (a voice turn, another
    op's arrival, the spend ledger holding a call back): a request for it is
    refused here, at the registry every path goes through, and one already
    pending is dropped. The pool shields the op where it starts it."""
    name = str(op_id or "")
    if not name:
        yield
        return
    with _LOCK:
        _SHIELDED[name] = _SHIELDED.get(name, 0) + 1
        _REQUESTED.discard(name)
    try:
        yield
    finally:
        with _LOCK:
            left = _SHIELDED.get(name, 0) - 1
            if left > 0:
                _SHIELDED[name] = left
            else:
                _SHIELDED.pop(name, None)


def is_shielded(op_id: str) -> bool:
    """True while a run of this op stands shielded. NEVER raises."""
    try:
        with _LOCK:
            return bool(op_id) and op_id in _SHIELDED
    except Exception:  # noqa: BLE001
        return False


def request_preemption(op_id: str) -> bool:
    """Mark an op for graceful preemption at its next round boundary. Returns
    whether it was marked: a shielded op (the owner's own) never is. NEVER raises."""
    if not op_id:
        return False
    try:
        with _LOCK:
            if op_id in _SHIELDED:
                return False
            _REQUESTED.add(op_id)
            return True
    except Exception:  # noqa: BLE001
        return False


def is_preemption_requested(op_id: str) -> bool:
    """True iff a preemption is pending for this op. NEVER raises."""
    if not op_id:
        return False
    try:
        with _LOCK:
            return op_id in _REQUESTED
    except Exception:  # noqa: BLE001
        return False


def clear_preemption(op_id: str) -> None:
    """Clear a pending preemption (after the op has yielded). NEVER raises."""
    try:
        with _LOCK:
            _REQUESTED.discard(op_id)
    except Exception:  # noqa: BLE001
        pass


def check_preemption(op_id: str) -> None:
    """Cooperative checkpoint — raise OperationPreemptedError iff a preemption is
    pending for this op AND the gate is on. The ONLY function here that raises
    (intentionally). Call at coherent boundaries (between tool rounds)."""
    if not human_preemption_enabled():
        return
    if is_preemption_requested(op_id):
        raise OperationPreemptedError(op_id)


def reset_preemptions() -> None:
    """Test isolation — clear all pending preemptions."""
    try:
        with _LOCK:
            _REQUESTED.clear()
    except Exception:  # noqa: BLE001
        pass

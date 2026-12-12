"""Which op the transcript follows when several run at once.

Claude Code keeps its main thread flat and readable and puts parallel work
(subagents) in contained blocks that show only their latest step and
collapse to a summary when done. O+V runs two or three ops at once as a
matter of course, and with a flat transcript their steps interleave: nobody
can tell which ``Read`` belongs to which op. So one op is IN FOCUS and
renders flat; every other op renders as a live task block.

The rule (approved 2026-10-20):

* the operator's own op -- a ``/goal``, a ``/session`` apply, anything the
  human-primacy predicate (``intent_envelope.context_is_sovereign``) calls
  theirs -- oldest first;
* else the OLDEST op running. Focus stays put while it runs and moves on
  when it finishes, so the transcript never jumps between ops mid-step;
* a pin (``/follow <op>``) overrides both while that op runs; ``/follow all``
  renders every op flat (the legacy view), ``/follow auto`` restores the rule.

Policy only: no rendering, no I/O beyond the in-flight registry lookup that
tells an operator's op from the organism's. Thread-safe. NEVER raises.
"""
from __future__ import annotations

import itertools
import os
import threading
import weakref
from typing import Any, Callable, Dict, Optional

FOCUS_MODE_ENV = "JARVIS_OV_FOCUS_MODE"

AUTO = "auto"
ALL = "all"
PINNED = "pinned"
_MODES = (AUTO, ALL)


def default_mode() -> str:
    """``JARVIS_OV_FOCUS_MODE``: ``auto`` (default) or ``all``."""
    raw = os.environ.get(FOCUS_MODE_ENV, "").strip().lower()
    return raw if raw in _MODES else AUTO


def context_is_operators(op_id: str) -> bool:
    """Is ``op_id`` the operator's? Asked of the op's own context, through
    the ONE human-primacy predicate intake, pool ordering and preemption use,
    so the transcript cannot disagree with them about who the human is."""
    try:
        from backend.core.ouroboros.governance.in_flight_registry import (
            get_default_registry,
        )
        from backend.core.ouroboros.governance.intake.intent_envelope import (
            context_is_sovereign,
        )
        entry = get_default_registry().lookup(op_id)
        ctx = getattr(entry, "ctx_ref", None) if entry is not None else None
        return bool(ctx is not None and context_is_sovereign(ctx))
    except Exception:  # noqa: BLE001
        return False


class OpFocus:
    """The focus state of one transcript."""

    def __init__(self, *, is_operators: Callable[[str], bool] = context_is_operators,
                 mode: Optional[str] = None) -> None:
        self._is_operators = is_operators
        self._mode = mode if mode in _MODES else default_mode()
        self._pin = ""
        self._open: Dict[str, tuple] = {}          # op_id -> (order, operator's)
        self._order = itertools.count()
        self._lock = threading.Lock()

    # -- the ops -------------------------------------------------------

    def open(self, op_id: str) -> None:
        """An op began. Idempotent: an op keeps its first place in line."""
        if not op_id:
            return
        with self._lock:
            if op_id in self._open:
                return
        mine = False
        try:
            mine = bool(self._is_operators(op_id))
        except Exception:  # noqa: BLE001
            mine = False
        with self._lock:
            self._open.setdefault(op_id, (next(self._order), mine))

    def close(self, op_id: str) -> None:
        with self._lock:
            self._open.pop(op_id, None)
            if self._pin == op_id:
                self._pin = ""

    def is_open(self, op_id: str) -> bool:
        with self._lock:
            return op_id in self._open

    # -- the question ----------------------------------------------------

    def current(self) -> str:
        """The op in focus, or "" when none is open."""
        with self._lock:
            if self._pin and self._pin in self._open:
                return self._pin
            if not self._open:
                return ""
            # Operator's ops sort first; within each kind, the oldest.
            return min(self._open.items(), key=lambda kv: (not kv[1][1], kv[1][0]))[0]

    def in_focus(self, op_id: str) -> bool:
        """Whether ``op_id`` renders flat. Everything renders flat under
        ``all``; an op this focus never saw open (a gate held it before it
        announced itself) is news, not a background step, and renders flat."""
        if self.mode == ALL:
            return True
        if not self.is_open(op_id):
            return True
        return self.current() == op_id

    # -- steering (``/follow``) ----------------------------------------------

    @property
    def mode(self) -> str:
        with self._lock:
            return PINNED if self._pin and self._pin in self._open else self._mode

    def steer(self, target: str) -> str:
        """``auto`` | ``all`` | an op id (full, or any unique prefix of an
        open op). Returns what changed, in words. NEVER raises."""
        target = str(target or "").strip()
        low = target.lower()
        with self._lock:
            if low in _MODES:
                self._mode, self._pin = low, ""
                return ("following every op flat" if low == ALL
                        else "following your op, else the oldest running")
            matches = [op for op in self._open if op == target or op.startswith(target)]
            if target and len(matches) == 1:
                self._pin = matches[0]
                return f"following {matches[0]}"
        return f"no running op matches '{target}'" if target else "no op named"


# The transcript a ``/follow`` reaches. One per process in production (the
# harness builds one transport); held weakly so a test's transport that is
# gone never steers the next one.
_active: "weakref.ReferenceType[OpFocus] | None" = None


def set_active(focus: OpFocus) -> None:
    global _active
    _active = weakref.ref(focus)


def active() -> Optional[OpFocus]:
    ref = _active
    return ref() if ref is not None else None


def steer_active(target: str) -> str:
    """``/follow`` for the live transcript; "" when there is none."""
    focus = active()
    return focus.steer(target) if focus is not None else ""


__all__ = [
    "ALL", "AUTO", "FOCUS_MODE_ENV", "PINNED", "OpFocus", "active",
    "context_is_operators", "default_mode", "set_active", "steer_active",
]

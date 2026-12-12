"""Exercise 8.5 — cancel from the REPL (Refinement 16): the cancel set, the token registry and the verb (§52.9, §52.13).

Fill in ``LoopService``, ``TokenRegistry``, ``handle_cancel``, ``resolve_class_d``, ``checkpoints``,
``observed`` and ``short_id``. Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-viii -k ex_8_5
Use only the standard library.

The real code, at jarvis ``9d0399add4``:
  * ``backend/core/ouroboros/governance/governed_loop_service.py``: ``_cancel_requested`` (:1710),
    ``operator_ops_active`` (:3969-3987), ``request_cancel`` (:4008-4021), ``request_cancel_all``
    (:4023-4057), ``is_cancel_requested`` (:4059-4061);
  * ``backend/core/ouroboros/governance/cancel_token.py``: ``CancelTokenRegistry`` (:702-751);
  * ``backend/core/ouroboros/battle_test/serpent_flow.py``: ``SerpentREPL._cancel_operation``
    (:8219-8294 at aeeea84852; ``_handle_cancel`` until b9895eaefc), ``_emit_class_d_cancel``
    (:8296-8350) and ``_short_id`` (:449-463);
  * the four cooperative checkpoints: ``phase_runners/plan_runner.py:1125-1135`` (pre-GENERATE),
    ``phase_runners/gate_runner.py:1101-1149`` (green preview), ``:1151-1281`` (yellow window),
    ``phase_runners/slice4b_runner.py:467-475`` (pre-APPLY).

Left out: logging, Rich markup in the messages, the CancelRecord itself and its persistence, the
cockpit and review branches of the yellow window (each can supply its own reason; this exercise
uses the default ``user_rejected_notify_apply``), and the dispatcher-level token check of
``--immediate`` once Slice 2 propagation is on.
"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

NOTHING_OF_YOURS = "nothing of yours is running — autonomous work keeps going"
FOUND_SUFFIX = " — will take effect at next phase boundary"
FOUND_SUFFIX_IMMEDIATE = (" — Class D recorded; will take effect at next phase boundary "
                          "(Slice 1 observability only)")


class LoopService:
    """The cancel half of GovernedLoopService. ``start``/``finish`` stand in for the code that adds
    an op to ``_active_ops`` and removes it at its terminal (``:4418``, ``:4924``)."""

    def __init__(self) -> None:
        raise NotImplementedError

    def start(self, op_id: str, operator: bool = False) -> None:
        """The op becomes active. ``operator=True`` also appends it to the operator ring."""
        raise NotImplementedError

    def finish(self, op_id: str) -> None:
        """The op leaves the active set. Nothing else is touched (the cancel set is never pruned)."""
        raise NotImplementedError

    def request_cancel(self, op_id: str) -> bool:
        """Every ACTIVE op whose id starts with ``op_id`` is added to the cancel set. Return True iff
        at least one matched (already-marked ops count as matches). O(active ops)."""
        raise NotImplementedError

    def request_cancel_all(self) -> List[str]:
        """Mark every active op not already marked; return the newly marked ids, sorted."""
        raise NotImplementedError

    def is_cancel_requested(self, op_id: str) -> bool:
        """Exact membership in the cancel set. O(1)."""
        raise NotImplementedError

    def operator_ops_active(self) -> List[str]:
        """Operator-started ops that are still active, most recent first, each once."""
        raise NotImplementedError

    def cancel_set_size(self) -> int:
        raise NotImplementedError


class TokenRegistry:
    """``CancelTokenRegistry``: op id -> token. A token here is just a ``cancelled`` flag."""

    def __init__(self) -> None:
        raise NotImplementedError

    def get_or_create(self, op_id: str) -> None:
        raise NotImplementedError

    def discard(self, op_id: str) -> None:
        raise NotImplementedError

    def find_by_prefix(self, prefix: str) -> Optional[str]:
        """The op id of the UNIQUE registered token whose id starts with ``prefix``; None when zero
        or more than one match."""
        raise NotImplementedError

    def set_cancelled(self, op_id: str) -> None:
        raise NotImplementedError

    def is_cancelled(self, op_id: str) -> bool:
        """False for an unknown op."""
        raise NotImplementedError


def handle_cancel(gls: LoopService, arg: str, immediate: bool = False) -> Tuple[str, Optional[str]]:
    """``SerpentREPL._cancel_operation`` without markup: return ``(message, class_d_arg)``.

    * If ``str(arg or "").strip()`` is empty (bare ``cancel``, Esc, ``/cancel``): target the first of
      ``gls.operator_ops_active()``; if there is none, return ``(NOTHING_OF_YOURS, None)``.
    * Otherwise the argument is passed to ``request_cancel`` exactly as given (not stripped).
    * Found: message ``f"Cancel requested for {op_id}"`` plus ``FOUND_SUFFIX_IMMEDIATE`` or
      ``FOUND_SUFFIX``; ``class_d_arg`` is ``op_id`` when ``immediate``, else None.
    * Not found: ``(f"No active operation matching '{op_id}'", None)``.
    """
    raise NotImplementedError


def resolve_class_d(registry: TokenRegistry, prefix: str, enabled: bool = True) -> Optional[str]:
    """``_emit_class_d_cancel``: return the op id written into the Class D record, or None when the
    master flag is off. If ``registry.find_by_prefix(prefix)`` finds a unique token, that token is
    set cancelled and its full id is returned; otherwise a fresh, unregistered token is used, which
    cancels nothing, and the record carries ``prefix`` itself."""
    raise NotImplementedError


def checkpoints(risk_tier: str, human_watching: bool, has_candidate: bool,
                green_delay_s: float = 2.0, notify_delay_s: float = 5.0,
                diff_nonempty: bool = True) -> List[Tuple[str, str]]:
    """The cooperative checkpoints an op meets, in order, as ``(name, terminal_reason)``.

    Always ``("pre_generate", "user_cancelled")`` first and ``("pre_apply", "user_cancelled")`` last.
    Between them: ``("green_preview", "user_rejected_safe_auto_preview")`` when the tier is
    ``"SAFE_AUTO"``, a human is watching, there is a candidate, ``green_delay_s > 0`` and its diff
    is non-empty; ``("yellow_window", "user_rejected_notify_apply")`` when the tier is
    ``"NOTIFY_APPLY"``, there is a candidate and ``notify_delay_s > 0``.
    """
    raise NotImplementedError


def observed(points: List[Tuple[str, str]], passed: int) -> Optional[Tuple[str, str]]:
    """A cancel requested after the op has passed its first ``passed`` checkpoints is observed at the
    next one; None if it has passed them all (the op runs on and the id stays in the set)."""
    raise NotImplementedError


def short_id(op_id: str) -> str:
    """``serpent_flow._short_id`` (:449-463), the id the cockpit prints for an op (e.g. on the
    op-open line, :1762-1766): drop a leading ``"op-"``, remove every ``"-"``, and return hex
    characters 12 to 17 (``[12:18]``) when more than 18 remain; otherwise the last 6 characters, or
    the whole string when it is shorter than 6."""
    raise NotImplementedError

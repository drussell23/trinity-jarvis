"""RR Pass B Slice 2 — Order-2 manifest classifier (pure function).

Per ``memory/project_reverse_russian_doll_pass_b.md`` §4.2:

  > The classifier hook lives at GATE phase, in
  > ``phase_runners/gate_runner.py``. Pseudocode::
  >
  >     def classify_order2(candidate, manifest: Order2Manifest) -> bool:
  >         for change in candidate.iter_changes():  # multi-file aware
  >             for entry in manifest.entries:
  >                 if change.repo == entry.repo and \\
  >                    fnmatch(change.path, entry.path_glob):
  >                     return True
  >         return False
  >
  > If ``classify_order2(...)`` returns ``True``, GATE forces
  > ``risk_tier = ORDER_2_GOVERNANCE`` after the existing risk-tier-floor
  > composition (so a ``JARVIS_PARANOIA_MODE=1`` override cannot
  > accidentally lower an Order-2 op below itself).

This module is the **pure-function classifier**. Slice 2 ships the
function only; Slice 2b (or Slice 5 MetaPhaseRunner) wires the call
site in ``gate_runner.py``. Splitting the wiring from the function
keeps the cage-touching change isolated to a separate, smaller PR.

Authority invariants (Pass B §3.4):
  * No imports of orchestrator / policy / iron_gate / risk_tier_floor
    / change_engine / candidate_generator / gate / semantic_guardian
    / semantic_firewall / scoped_tool_backend.
  * Allowed: ``meta.order2_manifest`` (own-package primitive) +
    ``risk_engine.RiskTier`` (the new enum value).
  * Pure data — no I/O, no subprocess, no env mutation.
  * The classifier is **observability** until the GATE wiring lands.
    Calling it from a test or a future caller is safe; the function
    returns a boolean + does not mutate any state.

Default-off behind ``JARVIS_ORDER2_RISK_CLASS_ENABLED``. When off,
:func:`apply_order2_floor` returns its input tier unchanged
regardless of manifest match — preserves the hot-revert even when
the manifest is loaded.
"""
from __future__ import annotations

import logging
import os
from typing import Optional, Sequence

from backend.core.ouroboros.governance.meta.order2_manifest import (
    ManifestLoadStatus,
    Order2Manifest,
    get_default_manifest,
)
from backend.core.ouroboros.governance.risk_engine import RiskTier

logger = logging.getLogger(__name__)


_TRUTHY = ("1", "true", "yes", "on")

# Each fail-closed fault (the boundary gate behind the fallback, the
# classifier behind the GATE seam) is logged at WARNING once per process,
# then at DEBUG.
_logged_faults: set = set()


def _log_fault_once(key: str, message: str) -> None:
    level = logging.DEBUG if key in _logged_faults else logging.WARNING
    _logged_faults.add(key)
    logger.log(level, message, exc_info=True)


def is_enabled() -> bool:
    """Master flag — ``JARVIS_ORDER2_RISK_CLASS_ENABLED`` (default
    TRUE post Q4 Priority #3 graduation, 2026-05-02).

    Operator-authorized graduation: when an op's target_files match
    a manifest entry, the risk-tier floor elevates to
    ``ORDER_2_GOVERNANCE`` (above ``BLOCKED``). This DOES NOT
    permit Order-2 mutations — the only path is operator approval
    via ``/order2 amend`` (gated by ``JARVIS_ORDER2_REPL_ENABLED``,
    still default-false). What graduating Slice 2 enables: the
    classifier elevates governance-path ops to the highest tier;
    autonomous attempts to modify governance code are structurally
    blocked at the gate.

    Note: there are TWO independent flags in the Pass B revert
    matrix:
      1. ``JARVIS_ORDER2_MANIFEST_LOADED`` (Slice 1) — when off, the
         manifest is empty so :func:`classify_order2_match` returns
         False before this function is even called.
      2. ``JARVIS_ORDER2_RISK_CLASS_ENABLED`` (Slice 2, this module)
         — when off, this function returns input tier unchanged
         even if the manifest is loaded AND classifier matches.

    Either flag off → no behaviour change. Both must be on for the
    Order-2 risk class to fire. Hot-revert: single env knob
    (``JARVIS_ORDER2_RISK_CLASS_ENABLED=false``)."""
    raw = os.environ.get(
        "JARVIS_ORDER2_RISK_CLASS_ENABLED", "",
    ).strip().lower()
    if raw == "":
        return True  # graduated 2026-05-02
    return raw in _TRUTHY


# ---------------------------------------------------------------------------
# Pure classifier
# ---------------------------------------------------------------------------


def classify_order2_match(
    target_files: Sequence[str],
    repo: str = "jarvis",
    manifest: Optional[Order2Manifest] = None,
) -> bool:
    """Return True iff any path in ``target_files`` matches a manifest
    entry for ``repo``.

    Pure data. No state mutation, no I/O. Multi-file aware: the GATE
    classifier-hook (Pass B §4.2) iterates a candidate's full file
    set so a multi-file op touching even ONE governance path is
    classified Order-2.

    Defensive contract:
      * Empty / None ``target_files`` → False (no files = no match).
      * Manifest ``NOT_LOADED`` (the operator's explicit off switch)
        → False.
      * Manifest that fails closed (missing / unreadable / symlinked /
        empty / invalid) → True for any path inside the governance
        package, as the boundary gate defines it; if that gate cannot
        be asked, True for any path at all. The failure itself is
        logged once by ``get_default_manifest``.
      * The function NEVER raises.
    """
    if not target_files:
        return False
    m = manifest if manifest is not None else get_default_manifest()
    paths = [p for p in target_files if isinstance(p, str) and p]
    if m.fails_closed:
        return _governance_fallback(paths)
    if m.status is not ManifestLoadStatus.LOADED:
        return False
    return any(m.matches(repo, path) for path in paths)


def _governance_fallback(paths: Sequence[str]) -> bool:
    """Fail-closed answer without a manifest: any path inside the
    governance package is Order-2. A boundary gate that cannot be
    asked answers yes."""
    if not paths:
        return False
    try:
        from backend.core.ouroboros.governance.governance_boundary_gate import (  # noqa: E501
            governance_paths,
        )
        return bool(governance_paths(paths))
    except Exception:  # noqa: BLE001 — fail closed
        _log_fault_once(
            "boundary_gate",
            "[Order2RiskClass] manifest unavailable and the governance "
            "boundary gate failed: every target is treated as Order-2",
        )
        return True


# ---------------------------------------------------------------------------
# Risk-floor application
# ---------------------------------------------------------------------------


def apply_order2_floor(
    current_tier: RiskTier,
    target_files: Sequence[str],
    repo: str = "jarvis",
    *,
    manifest: Optional[Order2Manifest] = None,
) -> RiskTier:
    """Apply the Order-2 risk floor to ``current_tier``.

    Returns ``RiskTier.ORDER_2_GOVERNANCE`` when:
      1. ``JARVIS_ORDER2_RISK_CLASS_ENABLED`` is truthy (master flag on).
      2. ``classify_order2_match(...)`` returns True for the candidate.

    Else returns ``current_tier`` unchanged.

    Per Pass B §4.2: this composition runs **after** the existing
    ``risk_tier_floor`` composition (the ``JARVIS_MIN_RISK_TIER`` /
    ``JARVIS_PARANOIA_MODE`` / quiet-hours stack). Order-2 always wins
    when its conditions are met — no other knob can lower an Order-2
    op below itself. This is the "strictest wins, with Order-2
    strictly above all" property.

    Slice 2b (or Slice 5 MetaPhaseRunner) wires this call into
    ``phase_runners/gate_runner.py``; this module ships the function
    only."""
    if not is_enabled():
        return current_tier
    if classify_order2_match(target_files, repo, manifest):
        # Telemetry: pinned to make Slice 2 graduation evidence
        # observable in session logs.
        logger.info(
            "[Order2RiskClass] target_files=%d repo=%s -> "
            "ORDER_2_GOVERNANCE (was %s)",
            len(target_files), repo, current_tier.name,
        )
        return RiskTier.ORDER_2_GOVERNANCE
    return current_tier


def apply_order2_floor_safe(
    current_tier: RiskTier,
    target_files: Sequence[str],
    op_id: str = "",
    repo: str = "jarvis",
) -> RiskTier:
    """Single-source GATE seam (Slice 1 drift repair, 2026-07-18): the never-raise
    wrapper both GATE paths call identically — the drift audit found the floor
    wired ONLY in the extracted ``gate_runner``, so the inline kill-switch path
    silently dropped the Order-2 governance floor. Logs the op-scoped transition.

    Fails closed, like the classifier's own fallback: if the classifier
    raises, an op with targets gets ``ORDER_2_GOVERNANCE`` (nothing then
    shows its targets are outside the governance list), logged at WARNING
    once per process. An op with no targets keeps its tier: there is
    nothing to classify. NEVER raises."""
    files: list = []
    try:
        files = list(target_files or ())
        _raised = apply_order2_floor(current_tier, files, repo=repo)
    except Exception:  # noqa: BLE001 — the floor must never break GATE
        _log_fault_once(
            "classifier",
            "[Orchestrator] GATE: ORDER_2 classifier failed: an op with "
            "targets fails closed to ORDER_2_GOVERNANCE",
        )
        _raised = (
            RiskTier.ORDER_2_GOVERNANCE if files or target_files else current_tier
        )
    if _raised is not current_tier:
        logger.info(
            "[Orchestrator] GATE: ORDER_2 floor → %s→%s op=%s files=%d",
            current_tier.name, _raised.name, op_id or "?", len(files),
        )
    return _raised


__all__ = [
    "apply_order2_floor",
    "apply_order2_floor_safe",
    "classify_order2_match",
    "is_enabled",
]


# ---------------------------------------------------------------------------
# Pass B Graduation Slice 2 — substrate AST pin
# ---------------------------------------------------------------------------


def register_shipped_invariants() -> list:
    from backend.core.ouroboros.governance.meta._invariant_helpers import (
        make_pass_b_substrate_invariant,
    )
    inv = make_pass_b_substrate_invariant(
        invariant_name="pass_b_order2_classifier_substrate",
        target_file=(
            "backend/core/ouroboros/governance/meta/order2_classifier.py"
        ),
        description=(
            "Pass B Slice 2 substrate: is_enabled + "
            "classify_order2_match + apply_order2_floor present; "
            "no dynamic-code calls."
        ),
        required_funcs=(
            "is_enabled",
            "classify_order2_match",
            "apply_order2_floor",
        ),
    )
    return [inv] if inv is not None else []

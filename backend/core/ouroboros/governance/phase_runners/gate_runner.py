"""GATERunner — Slice 4a.2 of Wave 2 item (5).

Extracts orchestrator.py GATE body (~600 lines, post-Slice-4a.1 lines
~5496-6098) into a :class:`PhaseRunner` behind
``JARVIS_PHASE_RUNNER_GATE_EXTRACTED`` (default ``true`` — graduated;
this runner IS the shipping GATE path).

**Zero behavior change per slice.** Verbatim transcription with
``self.`` → ``orch.`` substitutions.

## GATE body composition (ORDER MATTERS for approval semantics)

1. ``self._stack.can_write`` policy check (hard terminal on deny)
2. SecurityReviewer (LLM-as-a-Judge) — BLOCK terminal or WARN alert
3. Diff-Aware Similarity Gate — escalates to APPROVAL_REQUIRED
4. Frozen autonomy tier ("observe" → APPROVAL_REQUIRED)
5. JARVIS_RISK_CEILING env floor (REPL /risk)
6. SemanticGuardian (10 AST/regex patterns, hard→APPROVAL_REQUIRED,
   soft→NOTIFY_APPLY) — always emits the ``[SemanticGuard]`` structured line
7. REVIEW subagent shadow (observer-only)
8. MutationGate (enforce mode upgrades to APPROVAL_REQUIRED or BLOCKED)
9. MIN_RISK_TIER floor (paranoia + quiet hours composed)
10. RR Pass B Slice 2b: ORDER_2_GOVERNANCE floor (governance-code
    paths from governance/meta/order2_manifest.yaml escalate to the
    Order-2 tier, strictly above BLOCKED). Default-off behind the
    dual flag (Slice 1 manifest + Slice 2 risk-class).
11. Phase 5a-green: SAFE_AUTO diff preview + cancel-check window
12. Phase 5b: NOTIFY_APPLY diff preview + cancel-check window

## Four terminal exit paths

* ``gate_blocked:<reason>`` (can_write denied)
* ``security_review_blocked`` (SecurityReviewer BLOCK verdict)
* ``user_rejected_safe_auto_preview`` (5a green cancel)
* ``user_rejected_notify_apply`` (5b yellow cancel)

## Success path — ``next_phase = APPROVE``

ctx stays in GATE phase (APPROVE inline decides its own advance). The
``risk_tier`` local mutates extensively inside GATE and is the primary
artifact passed back for APPROVE to read.

## Cross-phase artifact — ``risk_tier``

GATE mutates ``risk_tier`` at up to 7 sites: SimilarityGate (→APPROVAL),
frozen_tier==observe (→APPROVAL), JARVIS_RISK_CEILING (env floor),
SemanticGuardian (soft/hard upgrade), MutationGate (block/approval upgrade),
MIN_RISK_TIER (paranoia/quiet hours floor), ORDER_2_GOVERNANCE floor
(RR Pass B governance-code paths). Runner returns the final
``risk_tier`` via ``PhaseResult.artifacts["risk_tier"]`` so the
orchestrator hook rebinds the local before APPROVE-inline reads it.

## Dependencies injected via constructor

* ``orchestrator`` — reads ``_stack.*``, ``_config.project_root``,
  ``_run_review_shadow``, ``_is_cancel_requested``,
  ``_discover_tests_for_gate``, ``_record_ledger``
* ``serpent`` — pipeline serpent handle (optional)
* ``best_candidate`` — from VALIDATE artifacts (37 refs in GATE)
* ``risk_tier`` — from CLASSIFY (mutated inside GATE)

## Authority invariant

Runner imports match inline block's surface: ``ledger``, ``op_context``,
``phase_runner``, ``risk_engine.RiskTier``, plus function-local imports
(``security_reviewer``, ``similarity_gate``, ``semantic_guardian``,
``mutation_gate``, ``risk_tier_floor``). No execution-authority widening.

## Operator-visible affordance preserved

The ``_human_is_watching()`` TTY detection (SAFE_AUTO preview trigger)
is resolved through the orchestrator module so env-driven overrides
(``JARVIS_DIFF_PREVIEW_ALL``) still work identically.
"""
from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

from backend.core.ouroboros.governance.ledger import OperationState
# Module level, not inside GATE: an import fault here must stop the module
# loading, never quietly drop the Order-2 floor (it used to be swallowed at
# DEBUG). The module, not the name, so the seam stays one patchable object.
from backend.core.ouroboros.governance.meta import order2_classifier
from backend.core.ouroboros.governance.op_context import (
    OperationContext,
    OperationPhase,
)
from backend.core.ouroboros.governance.phase_runner import (
    PhaseResult,
    PhaseRunner,
)
from backend.core.ouroboros.governance.risk_engine import RiskTier

if TYPE_CHECKING:  # pragma: no cover
    from backend.core.ouroboros.governance.orchestrator import Orchestrator


logger = logging.getLogger("Ouroboros.Orchestrator")


def settled_reason(ctx: Any, gate_why: str = "") -> str:
    """Why the op is at the tier GATE settled: the gate change that put it
    there, else CLASSIFY's reason for the tier it kept. The one rule for both
    GATE paths (this runner and the orchestrator's inline twin), and what an
    approval gate names as the KIND of change it is asking about."""
    return gate_why or str(getattr(ctx, "risk_reason_code", "") or "")


def _as_tier(value: Any) -> Optional[RiskTier]:
    """A ``RiskTier``, or a tier spelled by name in any case
    (``approval_required``), as the enum; anything else is ``None``."""
    if isinstance(value, RiskTier):
        return value
    try:
        return RiskTier[str(value or "").strip().upper()]
    except KeyError:
        return None


def notify_apply_reason(ctx: Any, gate_why: str = "") -> str:
    """Why an op auto-applies with notice (:func:`settled_reason`), else the
    tier itself."""
    return settled_reason(ctx, gate_why) or "notify_apply"


NOTIFY_APPLY_ASKS_ENV = "JARVIS_NOTIFY_APPLY_ASKS"


def _changes_as_diff(changes: Any) -> str:
    """The FileChange list as one unified diff, for the question's preview.
    NEVER raises."""
    try:
        import difflib
        out: list = []
        for ch in changes or ():
            path = str(getattr(ch, "path", "") or "")
            out.extend(difflib.unified_diff(
                str(getattr(ch, "old_content", "") or "").splitlines(keepends=True),
                str(getattr(ch, "new_content", "") or "").splitlines(keepends=True),
                fromfile=f"a/{path}", tofile=f"b/{path}",
            ))
        return "".join(out)
    except Exception:  # noqa: BLE001
        return ""


async def ask_cockpit_notify_apply(
    flow: Any, ctx: Any, reason: str, best_candidate: Any, changes: Any,
) -> Optional[tuple]:
    """Ask an attached cockpit whether a NOTIFY_APPLY op may apply.

    The operator's choice (2026-10-22): a yellow-tier change is put to them
    the way the Iron Gate puts an APPROVAL_REQUIRED one -- the same question,
    numbered choices, standing approvals and Sentinel -- through
    ``request_execution_permission``, and no answer by the gate's deadline
    is a rejection. Before this the op was parked on a review branch nobody
    was asked about and expired as a failure 900 attended seconds later.

    Returns ``None`` when there is nobody to ask (no cockpit attached, no
    flow, ``JARVIS_NOTIFY_APPLY_ASKS`` off) -- the caller keeps its review
    branch / preview path. Otherwise ``(cancelled, reason, operator_said)``.
    NEVER raises."""
    if os.environ.get(NOTIFY_APPLY_ASKS_ENV, "1").strip().lower() in (
        "0", "false", "no", "off",
    ):
        return None
    ask = getattr(flow, "request_execution_permission", None)
    if ask is None:
        return None
    try:
        from backend.core.ouroboros.battle_test.operator_prompt_bridge import (
            remote_answerers,
        )
        if remote_answerers() <= 0:
            return None
    except Exception:  # noqa: BLE001
        return None
    op_id = str(getattr(ctx, "op_id", "") or "")
    cand = best_candidate if isinstance(best_candidate, dict) else {}
    try:
        approved = bool(await ask(
            op_id,
            str(getattr(ctx, "description", "") or ""),
            list(getattr(ctx, "target_files", ()) or ()),
            risk_reason=reason or "",
            diff_text=str(cand.get("unified_diff") or "") or _changes_as_diff(changes),
            candidate_rationale=str(cand.get("rationale") or ""),
            ctx=ctx,
            risk_tier=RiskTier.NOTIFY_APPLY.name,
        ))
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 -- a human was meant to be asked: fail closed
        logger.warning(
            "[Orchestrator] NOTIFY_APPLY ask failed; not applying op=%s",
            op_id, exc_info=True,
        )
        return True, "notify_apply_ask_failed", ""
    if approved:
        return False, "", ""
    decision = (getattr(flow, "_gate_decisions", None) or {}).get(op_id)
    said = str(getattr(decision, "reason", "") or "")
    stated = bool(getattr(decision, "is_stated", False))
    if not stated and ("timeout" in said or "no answer" in said):
        return True, "notify_apply_unanswered", ""
    return True, "user_rejected_notify_apply", said if stated else ""


class GATERunner(PhaseRunner):
    """Verbatim transcription of orchestrator.py GATE block (~5496-6098)."""

    phase = OperationPhase.GATE

    def __init__(
        self,
        orchestrator: "Orchestrator",
        serpent: Optional[Any],
        best_candidate: Optional[Any],
        risk_tier: RiskTier,
    ) -> None:
        self._orchestrator = orchestrator
        self._serpent = serpent
        self._best_candidate = best_candidate
        self._risk_tier = risk_tier
        # Every tier change GATE makes, as (from, to, why): what the cockpit
        # shows as the op's risk path and what NOTIFY_APPLY reports as reason.
        self._tier_steps: list = []
        # Every check that asked for a person (see ``_settle``), stamped on the
        # context with the rest of GATE's evidence once the tier settles.
        self._review_demands: list = []

    def _settle(
        self, before: RiskTier, after: Any, why: Any, *,
        asks_human: Optional[bool] = None, at_least: bool = False,
    ) -> RiskTier:
        """The tier after one gate check, recording the change if it made
        one. Every site that moves ``risk_tier`` goes through here.

        ``at_least`` marks ``after`` as the floor a check that FIRED demands
        (a ``RiskTier`` or its name): the result is the stricter of the two,
        never a weaker one, and -- unless ``asks_human`` says otherwise -- the
        check asked for a person exactly when its floor is APPROVAL_REQUIRED
        or above.

        It also records whether the check asked for a person. ``asks_human``
        says so for a check that fired with a floor of APPROVAL_REQUIRED or
        above; left ``None``, a check that RAISED the tier to orange or above
        is taken to have asked. It has to be said when the op was already
        orange: the tier does not move, and an approver reading only the tier
        cannot tell "a gate asked for a human" from "the change is large"."""
        if at_least:
            floor = _as_tier(after)
            if floor is None:
                return before
            if asks_human is None:
                asks_human = floor.value >= RiskTier.APPROVAL_REQUIRED.value
            after = floor if floor.value > before.value else before
        if not isinstance(after, RiskTier):
            return before
        if after is not before:
            self._tier_steps.append((before.name, after.name, str(why or "")))
        if asks_human is None:
            asks_human = (after.value > before.value
                          and after.value >= RiskTier.APPROVAL_REQUIRED.value)
        _why = str(why or "")
        if asks_human and _why and _why not in self._review_demands:
            self._review_demands.append(_why)
        return after

    def _write_verdict(
        self, ctx: OperationContext, orch: Any, written: Any,
    ) -> "tuple[Optional[RiskTier], str, bool]":
        """The floor the op's classification sets over what it WROTE, why, and
        whether that verdict is a mandate for a person (the classification's
        own ``requires_human`` -- size alone is not); ``(None, "", False)``
        when everything written was declared.

        CLASSIFY judges ``target_files`` -- what the op declared. Generation
        can write more (multi-file candidates, the tool loop's own edits), and
        an undeclared file was never classified at all: a candidate declaring
        one ordinary file could also rewrite a cage test and be judged on the
        ordinary one (report item #3). So when the files GATE inspected are not
        a subset of the declared ones, the op is classified again -- the same
        profile, the same rules, over every file it touches -- and the tier
        becomes at least that verdict. NEVER raises; a classification that
        cannot run on undeclared writes asks for a person, since unknown is
        never safe."""
        unknown = RiskTier.APPROVAL_REQUIRED
        root = Path(getattr(getattr(orch, "_config", None), "project_root", "") or ".")

        def _rel(p: Any) -> str:
            q = Path(str(p))
            try:
                return str(q.resolve().relative_to(root.resolve())) if q.is_absolute() else str(q)
            except (OSError, ValueError):
                return str(q)

        try:
            declared = [_rel(p) for p in (ctx.target_files or ())]
            undeclared = sorted({_rel(p) for p in (written or ()) if p} - set(declared))
        except Exception:  # noqa: BLE001
            return unknown, "undeclared_writes:unreadable", True
        if not undeclared:
            return None, "", False
        why = "undeclared_writes:" + ",".join(undeclared[:3]) + (
            f"(+{len(undeclared) - 3})" if len(undeclared) > 3 else "")
        try:
            import dataclasses
            profile = dataclasses.replace(
                orch._build_profile(ctx),
                files_affected=[Path(p) for p in [*declared, *undeclared]],
            )
            verdict = orch._stack.risk_engine.classify(profile)
        except Exception:  # noqa: BLE001
            logger.warning("[GATE] undeclared writes could not be classified op=%s",
                           getattr(ctx, "op_id", "?"), exc_info=True)
            return unknown, why + ":unclassifiable", True
        return (verdict.tier, f"{why}:{verdict.reason_code}",
                bool(getattr(verdict, "requires_human", False)))

    def _stamp_evidence(
        self, ctx: OperationContext, *, guardian_status: str,
        guardian_findings: Any, inspected_paths: Any,
    ) -> OperationContext:
        """Put what GATE checked on the context, so whoever approves the op
        judges it on that and not on an empty argument. NEVER raises: on a
        fault the context goes on without evidence, which every approver
        reads as unknown, never as clean."""
        try:
            from backend.core.ouroboros.governance.op_context import GateEvidence
            from backend.core.ouroboros.governance.semantic_guardian import (
                recommend_tier_floor,
            )
            findings = list(guardian_findings or ())
            return ctx.with_gate_evidence(
                GateEvidence(
                    guardian_status=guardian_status,
                    guardian_floor=recommend_tier_floor(findings) or "",
                    guardian_findings=tuple(
                        f"{getattr(f, 'severity', '?')}:{getattr(f, 'pattern', '?')}"
                        f"@{getattr(f, 'file_path', '') or ''}"
                        for f in findings
                    ),
                    inspected_paths=tuple(
                        dict.fromkeys(str(p) for p in (inspected_paths or ()) if p)),
                    tier_steps=tuple(self._tier_steps),
                ),
                demands=self._review_demands,
            )
        except Exception:  # noqa: BLE001
            logger.warning("[GATE] evidence not recorded op=%s",
                           getattr(ctx, "op_id", "?"), exc_info=True)
            return ctx

    def _tier_reason(self, tier: RiskTier) -> str:
        """Why the op is at ``tier``: the last gate change that put it
        there, or "" when the tier came from CLASSIFY unchanged."""
        return next((why for _f, to, why in reversed(self._tier_steps)
                     if to == tier.name and why), "")

    async def _announce_tier(self, ctx: OperationContext, tier: RiskTier) -> None:
        """Tell the cockpit where GATE settled the tier and how it got
        there. Rides HEARTBEAT, the channel for live per-op metadata.
        NEVER raises."""
        try:
            from backend.core.ouroboros.governance.pipeline_progress import (
                forward_flow_length, phase_index,
            )
            _idx, _len = phase_index(self.phase), forward_flow_length()
            _pct = 100.0 * _idx / _len if _idx is not None and _len else 0.0
            await self._orchestrator._stack.comm.emit_heartbeat(
                op_id=ctx.op_id, phase="gate", progress_pct=_pct,
                risk_tier=tier.name,
                risk_steps=[{"from": f, "to": t, "why": w}
                            for f, t, w in self._tier_steps],
            )
        except Exception:  # noqa: BLE001 — visibility must never break GATE
            logger.debug("[GATE] tier announcement skipped", exc_info=True)

    async def run(self, ctx: OperationContext) -> PhaseResult:
        orch = self._orchestrator
        _serpent = self._serpent
        best_candidate = self._best_candidate
        risk_tier = self._risk_tier

        # Autonomy Gap 4 — earned-trust WIDENING, applied at GATE ENTRY BEFORE
        # the floor stack so every immutable floor (the cage, governance
        # boundary, paranoia, the trust NARROWING floor) re-clamps afterwards.
        # Relaxes a human-gated APPROVAL_REQUIRED op to auto NOTIFY_APPLY ONLY on
        # sustained HIGH scope trust, within the operator ceiling, never for cage
        # surfaces. DEFAULT-INERT (double opt-in) — a no-op until enabled. Wrapped
        # so trust can NEVER break GATE.
        try:
            from backend.core.ouroboros.governance.trust_calibration import (
                relax_tier_for_op as _trust_relax,
            )
            _relaxed, _trust_why = _trust_relax(risk_tier, ctx)
            risk_tier = self._settle(risk_tier, _relaxed, _trust_why or "trust_calibration")
            if _trust_why and _trust_why != "cage_excluded":
                logger.info("[TrustCalibration] GATE %s", _trust_why)
        except Exception:  # noqa: BLE001 — trust widening must never break GATE
            pass

        # ---- REVIEW subagent → risk gate (graduated, Phase 1b) ----
        # The ONE seam (shared with the inline twin) that folds the REVIEW
        # verdict into the tier: REJECT escalates (safety veto), a CLEAN approve
        # down-levels a ROUTINE APPROVAL_REQUIRED to NOTIFY_APPLY. Applied HERE
        # at GATE entry, BEFORE similarity / frozen / ceiling / SemanticGuardian
        # / mutation / the MIN_RISK_TIER floor, so each re-clamps a relaxed tier
        # on its own — the down-level can never outrun a hard gate. NEVER breaks
        # GATE (fail-soft inside).
        risk_tier = self._settle(
            risk_tier,
            await orch._apply_review_gate(ctx, best_candidate, risk_tier),
            "review_verdict",
        )

        # Resolve _human_is_watching through the orchestrator module
        # namespace so env overrides remain test-patchable.
        from backend.core.ouroboros.governance.orchestrator import (
            _SENTINEL_GUARDIAN_CRASH,
            _attribution_scope_risk_floor,
            _attribution_test_only_notify_floor,
            _human_is_watching,
        )

        # ---- VERBATIM transcription of orchestrator.py 5496-6098 ----
        if _serpent: _serpent.update_phase("GATE")
        # ---- Phase 5: GATE ----
        allowed, reason = orch._stack.can_write(
            {"files": list(ctx.target_files)}
        )
        logger.info(
            "[Orchestrator] GATE can_write decision for op=%s: "
            "allowed=%s reason=%s",
            ctx.op_id, allowed, reason,
        )
        if not allowed:
            logger.warning(
                "[Orchestrator] GATE BLOCKED: can_write=%s for op=%s files=%s",
                reason, ctx.op_id, list(ctx.target_files)[:3],
            )
            ctx = ctx.advance(
                OperationPhase.CANCELLED,
                terminal_reason_code=f"gate_blocked:{reason}",
            )
            await orch._record_ledger(
                ctx,
                OperationState.BLOCKED,
                {"reason": f"gate_blocked:{reason}"},
            )
            return PhaseResult(
                next_ctx=ctx, next_phase=None, status="fail",
                reason=f"gate_blocked:{reason}",
                artifacts={"risk_tier": risk_tier, "best_candidate": best_candidate},
            )

        # ---- Security Review (LLM-as-a-Judge) before APPROVE gate ----
        try:
            from backend.core.ouroboros.governance.security_reviewer import SecurityReviewer, SecurityVerdict
            _sec_client = getattr(orch._stack, "prime_client", None)
            _sec_reviewer = SecurityReviewer(prime_client=_sec_client)
            if _sec_reviewer.is_enabled and best_candidate is not None:
                _sec_result = await _sec_reviewer.review(
                    candidate=best_candidate,
                    target_files=list(ctx.target_files),
                    description=ctx.description,
                )
                if _sec_result.verdict == SecurityVerdict.BLOCK:
                    logger.warning(
                        "[Orchestrator] Security review BLOCKED: %s [%s]",
                        _sec_result.summary, ctx.op_id,
                    )
                    ctx = ctx.advance(
                        OperationPhase.CANCELLED,
                        terminal_reason_code="security_review_blocked",
                    )
                    await orch._record_ledger(
                        ctx, OperationState.BLOCKED,
                        {"reason": "security_review_blocked", "summary": _sec_result.summary},
                    )
                    return PhaseResult(
                        next_ctx=ctx, next_phase=None, status="fail",
                        reason="security_review_blocked",
                        artifacts={"risk_tier": risk_tier, "best_candidate": best_candidate},
                    )
                elif _sec_result.verdict == SecurityVerdict.WARN:
                    logger.info(
                        "[Orchestrator] Security review WARN: %s [%s]",
                        _sec_result.summary, ctx.op_id,
                    )
                    try:
                        _warn_msg = type("_Msg", (), {
                            "payload": {
                                "proactive_alert": True,
                                "alert_title": "Security Review Warning",
                                "alert_body": _sec_result.summary or "Potential security concern detected.",
                                "alert_severity": "warning",
                                "alert_source": "SecurityReviewer",
                            },
                            "op_id": ctx.op_id,
                            "msg_type": type("_T", (), {"value": "HEARTBEAT"})(),
                        })()
                        for _t in getattr(orch._stack.comm, "_transports", []):
                            try:
                                await _t.send(_warn_msg)
                            except Exception:
                                pass
                    except Exception:
                        pass
        except Exception:
            logger.debug("[Orchestrator] SecurityReviewer not available", exc_info=True)

        # ---- Diff-Aware Similarity Gate (Sub-project C) ----
        if best_candidate is not None:
            try:
                from backend.core.ouroboros.governance.similarity_gate import check_similarity
                _src_content = ""
                if ctx.target_files:
                    _src_path = orch._config.project_root / ctx.target_files[0]
                    if _src_path.exists():
                        _src_content = _src_path.read_text(encoding="utf-8", errors="replace")
                _cand_content = ""
                if isinstance(best_candidate, dict):
                    _cand_content = best_candidate.get("full_content", "") or ""
                    if not _cand_content and isinstance(best_candidate.get("files"), list):
                        _target0 = ctx.target_files[0] if ctx.target_files else None
                        for _entry in best_candidate["files"]:
                            if not isinstance(_entry, dict):
                                continue
                            if _target0 is None or _entry.get("file_path") == _target0:
                                _cand_content = _entry.get("full_content", "") or ""
                                if _cand_content:
                                    break
                if _src_content and _cand_content:
                    _sim_reason = check_similarity(_cand_content, _src_content)
                    if _sim_reason is not None:
                        logger.info(
                            "[Orchestrator] GATE similarity escalation: %s [%s]",
                            _sim_reason, ctx.op_id,
                        )
                        risk_tier = self._settle(
                            risk_tier, RiskTier.APPROVAL_REQUIRED,
                            f"similarity_escalation: {_sim_reason}", at_least=True,
                        )
                        try:
                            await orch._stack.comm.emit_decision(
                                op_id=ctx.op_id,
                                outcome="escalated",
                                reason_code="similarity_escalation",
                                target_files=list(ctx.target_files),
                            )
                        except Exception:
                            pass
            except Exception:
                logger.debug("[Orchestrator] Similarity gate skipped", exc_info=True)

        # Autonomy tier gate
        _frozen_tier = getattr(ctx, "frozen_autonomy_tier", "governed")
        if _frozen_tier == "observe":
            risk_tier = self._settle(
                risk_tier, RiskTier.APPROVAL_REQUIRED, "autonomy_tier_observe", at_least=True)
            logger.info(
                "[Orchestrator] GATE: frozen_tier=observe → APPROVAL_REQUIRED; op=%s",
                ctx.op_id,
            )

        # ---- Risk floor override (REPL /risk command) ----
        from backend.core.ouroboros.governance.risk_tier_floor import (
            apply_operator_risk_override,
        )
        _before_override = risk_tier
        # The override itself (what it demands of the lowest tier), not just
        # whether it moved this op: an orange op under an orange override was
        # still put to a person by the operator's own floor.
        _op_floor, _override = apply_operator_risk_override(RiskTier.SAFE_AUTO)
        if _override is not None:
            risk_tier = self._settle(
                risk_tier, _op_floor, f"operator_risk_floor: {_override}", at_least=True)
        if _override is not None and risk_tier is not _before_override:
            logger.info(
                "[Orchestrator] GATE: risk floor %s → escalating %s to %s; op=%s",
                _override, _before_override.name, risk_tier.name, ctx.op_id,
            )

        # ---- SemanticGuardian: deterministic pre-APPLY pattern check ----
        _guardian_findings: list = []
        # How far the guardian got, and the files it compared -- GATE evidence
        # (``_stamp_evidence``). Only "ran" is evidence about the code.
        _guardian_status = "no_candidate"
        _inspected_paths: list = []
        if best_candidate is not None:
            try:
                from backend.core.ouroboros.governance.semantic_guardian import (
                    SemanticGuardian,
                    guardian_enabled,
                    recommend_tier_floor,
                )
                _guardian = SemanticGuardian()
                _pairs: list = []
                _candidate_files = best_candidate.get("files") if isinstance(
                    best_candidate.get("files"), list,
                ) else None
                if _candidate_files:
                    _iter = [
                        (entry.get("file_path", ""), entry.get("full_content", ""))
                        for entry in _candidate_files
                        if isinstance(entry, dict)
                    ]
                else:
                    _iter = [(
                        best_candidate.get("file_path", ""),
                        best_candidate.get("full_content", ""),
                    )]
                # Anti-Venom S2 — guardian git-HEAD baseline (live path).
                # Mirror orchestrator.py: Venom may have written files DURING
                # generation (in-loop edit_file/write_file). For those paths the
                # on-disk content is the *post-write* state, so an on-disk read
                # compares candidate→candidate and the guardian sees no change.
                # For any path Venom touched in this op we read the ORIGINAL
                # from ``git show HEAD:<path>`` so the guardian compares
                # original→candidate. Fail-SOFT: a new file (not in HEAD) or
                # any git error yields _old="" (treated as creation). The venom
                # history lives on ``ctx.generation`` (GenerationResult), which
                # GENERATE stamps before GATE runs.
                _venom_paths: set = set()
                try:
                    _gen = getattr(ctx, "generation", None)
                    _vhist = getattr(_gen, "venom_edit_history", ()) or ()
                    _venom_paths = {
                        e.get("path", "")
                        for e in _vhist
                        if isinstance(e, dict) and e.get("path")
                    }
                except Exception:
                    _venom_paths = set()

                for _path, _new in _iter:
                    if not _path or not isinstance(_new, str):
                        continue
                    _old = ""
                    # Repo-relative form for venom-history matching + git show.
                    _rel = _path
                    try:
                        _pp = Path(_path)
                        if _pp.is_absolute():
                            _rel = str(_pp.relative_to(orch._config.project_root))
                    except Exception:
                        _rel = _path
                    if _rel in _venom_paths or _path in _venom_paths:
                        # In-loop write landed → baseline from git HEAD.
                        try:
                            _proc = subprocess.run(
                                ["git", "show", f"HEAD:{_rel}"],
                                cwd=str(orch._config.project_root),
                                capture_output=True,
                                text=True,
                                timeout=10,
                            )
                            _old = _proc.stdout if _proc.returncode == 0 else ""
                        except Exception:
                            _old = ""
                    else:
                        try:
                            _abs = (
                                orch._config.project_root / _path
                                if not Path(_path).is_absolute()
                                else Path(_path)
                            )
                            if _abs.is_file():
                                _old = _abs.read_text(encoding="utf-8", errors="replace")
                        except Exception:
                            _old = ""
                    _pairs.append((_path, _old, _new))

                _sg_t0 = time.monotonic()
                _guardian_findings = _guardian.inspect_batch(_pairs)
                _sg_duration_ms = int((time.monotonic() - _sg_t0) * 1000)

                _hard_count = sum(
                    1 for f in _guardian_findings if f.severity == "hard"
                )
                _soft_count = sum(
                    1 for f in _guardian_findings if f.severity == "soft"
                )
                _risk_before_name = risk_tier.name

                _guardian_status = "ran" if guardian_enabled() else "disabled"
                _inspected_paths.extend(_p for (_p, _o, _n) in _pairs)
                _floor_name = recommend_tier_floor(_guardian_findings)
                if _floor_name is not None:
                    risk_tier = self._settle(
                        risk_tier, _floor_name,
                        "semantic_guardian: " + ",".join(
                            sorted({f.pattern for f in _guardian_findings})), at_least=True,
                    )

                # Slice 6 Task 5 — attribution scope gate (extracted path;
                # mirrors orchestrator.py inline site). Reuses ``_pairs``
                # (the EXACT filtered file list the guardian just batch-
                # inspected) so gate and guardian provably agree on scope.
                # An unresolved-attribution op whose candidate mutates ONLY
                # test loci is the Run-16 blind class — escalate to human
                # approval (NOT reject: the test itself may be the legitimate
                # fix target). Stricter-wins; helper is fail-soft (never
                # fatal). Resulting tier lands in the [SemanticGuard]
                # risk_after telemetry below.
                _floored, _attr_violation = _attribution_scope_risk_floor(
                    ctx, [_p for (_p, _o, _n) in _pairs], risk_tier,
                    repo_root=str(orch._config.project_root),
                )
                risk_tier = self._settle(
                    risk_tier, _floored, _attr_violation or "attribution_scope",
                    asks_human=bool(_attr_violation))
                if _attr_violation:
                    logger.warning(
                        "[Attribution] gate: %s op=%s",
                        _attr_violation, ctx.op_id,
                    )
                from backend.core.ouroboros.governance.orchestrator import (
                    _external_telemetry_risk_floor,
                )
                _floored, _telemetry_note = _external_telemetry_risk_floor(ctx, risk_tier)
                risk_tier = self._settle(
                    risk_tier, _floored, _telemetry_note or "external_telemetry",
                    asks_human=bool(_telemetry_note))
                if _telemetry_note:
                    logger.warning(
                        "[ExternalTelemetry] gate: %s op=%s", _telemetry_note, ctx.op_id,
                    )
                # Slice 15 T4 — adaptive-ceiling halt (SHIPPING path):
                # oracle-band work above the ceiling queues for the human
                # exception-handler; Orange preserved, never demoted.
                from backend.core.ouroboros.governance.orchestrator import (
                    _value_ceiling_risk_floor,
                )
                _floored, _vc_note = _value_ceiling_risk_floor(
                    ctx, risk_tier,
                )
                risk_tier = self._settle(risk_tier, _floored, _vc_note or "value_ceiling",
                                         asks_human=bool(_vc_note))
                if _vc_note:
                    logger.warning(
                        "[SignalValue] gate: %s op=%s", _vc_note, ctx.op_id,
                    )

                # Slice 8 — test-only NOTIFY_APPLY floor (extracted path;
                # mirrors orchestrator.py inline site). Companion to the
                # Slice 6 Task 5 escalation above: a RESOLVED-attribution
                # op whose candidate mutates ONLY test loci is a
                # legitimate lane (Slice 7's subset waiver) but a
                # sensitive one (assertion-weakening test edits auto-apply
                # green) — floor at NOTIFY_APPLY, never blocking, never
                # downgrading. Same ``_pairs``-derived scope + repo_root
                # as the escalation above. Fail-soft.
                _floored, _attr_test_only = _attribution_test_only_notify_floor(
                    ctx, [_p for (_p, _o, _n) in _pairs], risk_tier,
                    repo_root=str(orch._config.project_root),
                )
                risk_tier = self._settle(
                    risk_tier, _floored, _attr_test_only or "test_only_notify_floor")
                if _attr_test_only:
                    logger.info(
                        "[Attribution] notify: %s op=%s",
                        _attr_test_only, ctx.op_id,
                    )

                # Epistemic Humility floor (extracted path — SHIPPING;
                # mirrors the orchestrator.py inline twin). An op whose
                # blast radius resolved to provenance=unknown at
                # CLASSIFY (cold-cache global + localized scans both
                # unresolved) is floored at NOTIFY_APPLY via the
                # advisor_locality epistemic ledger — uncertainty
                # surfaces to the operator instead of a fabricated
                # blast=50 payload or a silent green. Stricter-wins;
                # fail-soft.
                from backend.core.ouroboros.governance.orchestrator import (
                    _advisor_epistemic_notify_floor,
                )
                _floored, _epi_note = _advisor_epistemic_notify_floor(
                    ctx, risk_tier,
                )
                risk_tier = self._settle(
                    risk_tier, _floored, _epi_note or "epistemic_notify_floor")
                if _epi_note:
                    logger.info(
                        "[Advisor] gate: %s op=%s", _epi_note, ctx.op_id,
                    )

                _pattern_names = (
                    ",".join(sorted({f.pattern for f in _guardian_findings}))
                    if _guardian_findings else "none"
                )
                logger.info(
                    "[SemanticGuard] op=%s findings=%d hard=%d soft=%d "
                    "patterns=[%s] risk_before=%s risk_after=%s "
                    "duration_ms=%d files_scanned=%d",
                    ctx.op_id,
                    len(_guardian_findings),
                    _hard_count, _soft_count,
                    _pattern_names,
                    _risk_before_name, risk_tier.name,
                    _sg_duration_ms,
                    len(_pairs),
                )

                # ---- Anti-Venom T11: second pass — non-candidate venom paths ---
                # Venom may have written files (in-loop edit_file/write_file) that
                # are NOT part of the candidate's proposed changes. Those helper
                # writes bypass the first-pass candidate inspection. We re-gate
                # every venom-touched path not already in _pairs so the guardian
                # sees original→modified for ALL disk mutations, not just the
                # declared candidate surface. Covered by the same fail-closed
                # except handler below — crashes escalate to APPROVAL_REQUIRED.
                _candidate_path_set = {p for p, _, _ in _pairs}
                _noncandidate_pairs: list = []
                for _vp in _venom_paths:
                    if _vp in _candidate_path_set:
                        continue  # already inspected in the first pass
                    # Baseline from git HEAD (original before any in-loop write)
                    _vp_old = ""
                    try:
                        _vp_proc = subprocess.run(
                            ["git", "show", f"HEAD:{_vp}"],
                            cwd=str(orch._config.project_root),
                            capture_output=True,
                            text=True,
                            timeout=10,
                        )
                        _vp_old = _vp_proc.stdout if _vp_proc.returncode == 0 else ""
                    except Exception:
                        _vp_old = ""
                    # Current on-disk content (post-Venom-write state)
                    _vp_new = ""
                    try:
                        _vp_abs = (
                            orch._config.project_root / _vp
                            if not Path(_vp).is_absolute()
                            else Path(_vp)
                        )
                        if _vp_abs.is_file():
                            _vp_new = _vp_abs.read_text(encoding="utf-8", errors="replace")
                    except Exception:
                        _vp_new = ""
                    _noncandidate_pairs.append((_vp, _vp_old, _vp_new))

                if _noncandidate_pairs:
                    _nc_findings = _guardian.inspect_batch(_noncandidate_pairs)
                    _guardian_findings = _guardian_findings + _nc_findings
                    _inspected_paths.extend(_p for (_p, _o, _n) in _noncandidate_pairs)
                    # Apply same tier-escalation logic as the candidate pass.
                    _nc_floor_name = recommend_tier_floor(_nc_findings)
                    if _nc_floor_name is not None:
                        risk_tier = self._settle(
                            risk_tier, _nc_floor_name,
                            "semantic_guardian_on_tool_writes: " + ",".join(
                                sorted({f.pattern for f in _nc_findings})), at_least=True,
                        )
                    _nc_hard = sum(1 for f in _nc_findings if f.severity == "hard")
                    logger.info(
                        "[SemanticGuard] op=%s noncandidate_pass files=%d "
                        "findings=%d hard=%d risk_after=%s",
                        ctx.op_id,
                        len(_noncandidate_pairs),
                        len(_nc_findings),
                        _nc_hard,
                        risk_tier.name,
                    )
            except Exception:
                # Anti-Venom Lock A — FAIL CLOSED (live phase-runner path).
                # Mirror orchestrator.py: a guardian crash used to be swallowed
                # at DEBUG (fail-OPEN): empty findings → no tier floor → a
                # SAFE_AUTO candidate auto-applied with the semantic net
                # silently down. Now: inject one hard sentinel finding and force
                # APPROVAL_REQUIRED so the op parks at GATE for a human (reuses
                # the existing approval branch — no new FSM phase). risk_tier is
                # set directly (the authoritative arm); _guardian_findings
                # carries the sentinel for observability. The guardian crash
                # must NEVER leave risk_tier below APPROVAL_REQUIRED.
                logger.warning(
                    "[Orchestrator] SemanticGuardian raised — FAILING "
                    "CLOSED; APPROVAL_REQUIRED op=%s",
                    ctx.op_id,
                    exc_info=True,
                )
                risk_tier = self._settle(
                    risk_tier, RiskTier.APPROVAL_REQUIRED, "semantic_guardian_crashed", at_least=True)
                _guardian_findings = [_SENTINEL_GUARDIAN_CRASH]
                _guardian_status = "crashed"

        # ---- REVIEW subagent → risk gate ----
        # Dispatched + folded into the tier at GATE ENTRY above (see
        # orch._apply_review_gate) so the hard gates between here and there
        # re-clamp a relaxed tier. Re-dispatching here would double the review
        # cost and could re-lower a tier a hard gate just raised, so it is NOT
        # repeated — this comment marks the moved seam.

        # ---- MutationGate: APPLY-phase execution boundary (cached) ----
        if best_candidate is not None:
            try:
                from backend.core.ouroboros.governance import mutation_gate as _mg
                if _mg.gate_enabled():
                    _mg_allowlist = _mg.load_allowlist()
                    _candidate_pairs = []
                    _candidate_files_mg = best_candidate.get("files") if isinstance(
                        best_candidate.get("files"), list,
                    ) else None
                    if _candidate_files_mg:
                        _candidate_pairs = [
                            entry.get("file_path", "")
                            for entry in _candidate_files_mg
                            if isinstance(entry, dict)
                        ]
                    else:
                        _single = best_candidate.get("file_path", "")
                        if _single:
                            _candidate_pairs = [_single]
                    _critical = [
                        Path(p) for p in _candidate_pairs
                        if _mg.is_path_critical(Path(p), allowlist=_mg_allowlist)
                    ]
                    if _critical:
                        _verdicts = []
                        for _sp in _critical:
                            _abs_sp = (
                                orch._config.project_root / _sp
                                if not _sp.is_absolute() else _sp
                            )
                            _tests = await orch._discover_tests_for_gate(_sp)
                            _verdicts.append(
                                _mg.evaluate_file(_abs_sp, _tests)
                            )
                        if _verdicts:
                            _merged = _mg.merge_verdicts(_verdicts)
                            _risk_before_mg = risk_tier.name
                            _mg_mode = _mg.gate_mode()
                            _enforced = (_mg_mode == _mg.MODE_ENFORCE)
                            _applied_change = ""
                            if _enforced:
                                if _merged.decision == "block":
                                    risk_tier = self._settle(
                                        risk_tier, RiskTier.BLOCKED,
                                        f"mutation_gate: {_merged.grade}")
                                    _applied_change = (
                                        f"{_risk_before_mg}->BLOCKED"
                                    )
                                elif _merged.decision == "upgrade_to_approval":
                                    _mg_before = risk_tier
                                    risk_tier = self._settle(
                                        risk_tier, RiskTier.APPROVAL_REQUIRED,
                                        f"mutation_gate: {_merged.grade}", at_least=True)
                                    if risk_tier is not _mg_before:
                                        _applied_change = (
                                            f"{_risk_before_mg}->APPROVAL_REQUIRED"
                                        )
                            try:
                                _mg.append_ledger(
                                    op_id=ctx.op_id, verdict=_merged,
                                    mode=_mg_mode, enforced=_enforced,
                                    applied_tier_change=_applied_change,
                                )
                            except Exception:
                                logger.debug(
                                    "[MutationGate] ledger append skipped",
                                    exc_info=True,
                                )
                            logger.info(
                                "[MutationGate] op=%s mode=%s enforced=%s "
                                "decision=%s score=%.2f grade=%s "
                                "caught=%d/%d survivors=%d cache_hits=%d "
                                "cache_misses=%d duration=%.1fs "
                                "risk_before=%s risk_after=%s",
                                ctx.op_id, _mg_mode, _enforced,
                                _merged.decision, _merged.score,
                                _merged.grade, _merged.caught,
                                _merged.total_mutants, len(_merged.survivors),
                                _merged.cache_hits, _merged.cache_misses,
                                _merged.duration_s,
                                _risk_before_mg, risk_tier.name,
                            )
            except Exception:
                logger.debug(
                    "[Orchestrator] MutationGate skipped",
                    exc_info=True,
                )

        # ---- MIN_RISK_TIER floor (paranoia mode + quiet hours) ----
        try:
            from backend.core.ouroboros.governance.risk_tier_floor import (
                apply_floor_to_name,
                floor_reason,
            )
            # The floor itself -- what it demands of the lowest tier -- so an
            # op already at the floor is still recorded as put to a person
            # when the floor is orange.
            _effective, _applied = apply_floor_to_name("safe_auto", target_files=[*ctx.effective_targets(), *_inspected_paths])
            if _applied is not None:
                _mrt_before = risk_tier
                risk_tier = self._settle(
                    risk_tier, _effective, f"min_risk_tier: {floor_reason()}", at_least=True)
                if risk_tier is not _mrt_before:
                    logger.info(
                        "[Orchestrator] GATE: MIN_RISK_TIER floor → %s→%s "
                        "op=%s reason=%s",
                        _mrt_before.name, risk_tier.name, ctx.op_id, floor_reason(),
                    )
        except Exception:
            # Slice 163 — FAIL-CLOSED last resort. If the floor block itself errors
            # (import / mapping / recommendation), the operator's configured
            # MIN_RISK_TIER must STILL apply — a governance floor that a stray
            # exception can silently bypass is not a floor.
            logger.warning(
                "[Orchestrator] MIN_RISK_TIER floor block errored — applying "
                "fail-closed floor", exc_info=True,
            )
            try:
                risk_tier = self._settle(
                    risk_tier, os.environ.get("JARVIS_MIN_RISK_TIER", ""),
                    "min_risk_tier", at_least=True)
            except Exception:  # noqa: BLE001
                pass

        # ---- RR Pass B Slice 2b: ORDER_2_GOVERNANCE floor ----
        # Runs AFTER the MIN_RISK_TIER floor so paranoia/quiet-hours
        # can't accidentally lower an Order-2 op below itself.
        # Single-source seam (Slice 1 drift repair): identical call on
        # BOTH GATE paths. See memory/project_reverse_russian_doll_pass_b.md
        # §4.2 + tests/governance/test_order2_classifier.py. The seam never
        # raises and fails closed on its own; nothing here may swallow it.
        risk_tier = self._settle(
            risk_tier,
            order2_classifier.apply_order2_floor_safe(
                risk_tier,
                list(dict.fromkeys([*ctx.target_files, *_inspected_paths])),
                op_id=ctx.op_id,
            ),
            "order2_governance_path",
        )
        # The cage judges what the op wrote, not only what it declared.
        _write_floor, _write_why, _write_asks = self._write_verdict(
            ctx, orch, _inspected_paths)
        risk_tier = self._settle(risk_tier, _write_floor, _write_why,
                                 asks_human=_write_asks, at_least=True)

        # Every floor has run: the tier is settled. Carry what GATE saw to
        # whoever approves the op, then say where it settled, and why.
        ctx = self._stamp_evidence(
            ctx, guardian_status=_guardian_status,
            guardian_findings=_guardian_findings, inspected_paths=_inspected_paths,
        )
        await self._announce_tier(ctx, risk_tier)

        # A tier GATE settled at BLOCKED or above ends the op HERE. APPROVE
        # only asks about APPROVAL_REQUIRED, so before this exit a red verdict
        # GATE itself reached -- an undeclared write into the cage, a hard
        # floor, the Order-2 floor -- walked on through APPROVE into APPLY.
        # BLOCKED means "not autonomously"; ORDER_2_GOVERNANCE means "not even
        # with REPL approval -- only the amendment protocol" (risk_engine.py).
        # Either way nothing downstream may write it. Same shape as CLASSIFY's
        # and can_write's BLOCKED exits: terminal CANCELLED, a BLOCKED row.
        if risk_tier.value >= RiskTier.BLOCKED.value:
            why = next((w for _b, a, w in reversed(self._tier_steps) if a == risk_tier.name),
                       "") or (getattr(ctx, "risk_reason_code", "") or "gate_settled_blocked")
            code = f"gate_{risk_tier.name.lower()}:{why}"[:200]
            logger.warning("[Orchestrator] GATE %s: op=%s stops here (%s)",
                           risk_tier.name, ctx.op_id, why)
            ctx = ctx.advance(
                OperationPhase.CANCELLED,
                risk_tier=risk_tier,
                terminal_reason_code=code,
            )
            await orch._record_ledger(
                ctx, OperationState.BLOCKED,
                {"reason": code, "risk_tier": risk_tier.name,
                 "tier_steps": [list(t) for t in self._tier_steps]},
            )
            return PhaseResult(
                next_ctx=ctx, next_phase=None, status="fail", reason=code,
                artifacts={"risk_tier": risk_tier, "best_candidate": best_candidate},
            )

        # ---- Slice 101 Phase 5: Proof Carrier (pre-APPLY proof artifact) ----
        # Single-source seam (Slice 1 drift repair): the drift audit found this
        # inline-only — DEAD on this (default) extracted path. Master
        # JARVIS_PROOF_CARRIER_ENABLED §33.1 default-FALSE. NEVER raises.
        try:
            from backend.core.ouroboros.governance.proof_carrier_transport import (
                emit_gate_proof_carrier,
            )
            emit_gate_proof_carrier(ctx.op_id, list(ctx.target_files))
        except Exception:  # noqa: BLE001 — proof artifact must never touch GATE
            pass

        # ---- Phase 5a-green: SAFE_AUTO diff preview ----
        if risk_tier is RiskTier.SAFE_AUTO and _human_is_watching():
            _green_delay_s = float(
                os.environ.get("JARVIS_SAFE_AUTO_PREVIEW_DELAY_S", "2")
            )
            if best_candidate is not None and _green_delay_s > 0:
                _diff_preview = (
                    best_candidate.get("unified_diff")
                    or best_candidate.get("full_content", "")
                )
                if _diff_preview:
                    try:
                        for _t in getattr(orch._stack.comm, "_transports", []):
                            try:
                                _preview_msg = type("_Msg", (), {
                                    "payload": {
                                        "phase": "safe_auto_diff_preview",
                                        "diff_preview": str(_diff_preview)[:4000],
                                        "delay_s": _green_delay_s,
                                        "target_files": list(ctx.target_files),
                                    },
                                    "op_id": ctx.op_id,
                                    "msg_type": type("_T", (), {"value": "HEARTBEAT"})(),
                                })()
                                await _t.send(_preview_msg)
                            except Exception:
                                pass
                    except Exception:
                        pass
                    logger.info(
                        "[Orchestrator] SAFE_AUTO diff preview shown (human watching), "
                        "waiting %.0fs for /reject; op=%s",
                        _green_delay_s, ctx.op_id,
                    )
                    await asyncio.sleep(_green_delay_s)
                    if orch._is_cancel_requested(ctx.op_id):
                        ctx = ctx.advance(
                            OperationPhase.CANCELLED,
                            terminal_reason_code="user_rejected_safe_auto_preview",
                        )
                        await orch._record_ledger(
                            ctx, OperationState.FAILED,
                            {"reason": "user_rejected_safe_auto_preview"},
                        )
                        return PhaseResult(
                            next_ctx=ctx, next_phase=None, status="fail",
                            reason="user_rejected_safe_auto_preview",
                            artifacts={"risk_tier": risk_tier, "best_candidate": best_candidate},
                        )

        # ---- Phase 5b: NOTIFY_APPLY ----
        if risk_tier is RiskTier.NOTIFY_APPLY:
            _reason = notify_apply_reason(ctx, self._tier_reason(risk_tier))
            logger.info(
                "[Orchestrator] GATE: NOTIFY_APPLY (Yellow) — asking an attached "
                "cockpit, else previewing before apply; op=%s reason=%s",
                ctx.op_id, _reason,
            )
            try:
                await orch._stack.comm.emit_decision(
                    op_id=ctx.op_id,
                    outcome="notify_apply",
                    reason_code=_reason,
                    target_files=list(ctx.target_files),
                )
            except Exception:
                pass

            _notify_delay_s = float(os.environ.get("JARVIS_NOTIFY_APPLY_DELAY_S", "5"))
            if best_candidate is not None and _notify_delay_s > 0:
                _changes: list = []
                try:
                    from backend.core.ouroboros.battle_test.diff_preview import (
                        build_changes_from_candidate,
                    )
                    _changes = build_changes_from_candidate(
                        best_candidate, orch._config.project_root,
                    )
                except Exception:
                    logger.debug(
                        "[Orchestrator] build_changes_from_candidate failed; "
                        "using legacy plain preview",
                        exc_info=True,
                    )
                    _changes = []

                _serpent_flow = getattr(orch._stack, "serpent_flow", None)
                _cancel_check = lambda: orch._is_cancel_requested(ctx.op_id)
                _cancelled = False
                _cancel_reason = "user_rejected_notify_apply"
                _operator_said = ""

                # An attached cockpit is ASKED, as at the Iron Gate (the
                # operator's choice, 2026-10-22). None = nobody to ask.
                _asked = await ask_cockpit_notify_apply(
                    _serpent_flow, ctx, _reason, best_candidate, _changes,
                )
                _review = None
                if _asked is None:
                    # IDE-native review branch: decides when enabled and a
                    # reviewer exists; otherwise None and the preview below runs.
                    from backend.core.ouroboros.governance.review_coordinator import (
                        coordinate_notify_apply_review,
                    )
                    _review = await coordinate_notify_apply_review(
                        orch._config.project_root, ctx.op_id, _changes,
                        summary=_reason or "", cancel_check=_cancel_check,
                    )

                if _asked is not None:
                    _cancelled, _cancel_reason, _operator_said = _asked
                elif _review is not None:
                    _cancelled, _cancel_reason = _review
                elif _serpent_flow is not None and hasattr(_serpent_flow, "show_notify_apply_preview"):
                    logger.info(
                        "[Orchestrator] NOTIFY_APPLY rich preview — op=%s "
                        "files=%d delay=%.1fs",
                        ctx.op_id, len(_changes), _notify_delay_s,
                    )
                    try:
                        _cancelled = await _serpent_flow.show_notify_apply_preview(
                            op_id=ctx.op_id,
                            reason=_reason,
                            changes=_changes,
                            delay_s=_notify_delay_s,
                            cancel_check=_cancel_check,
                        )
                    except Exception:
                        logger.debug(
                            "[Orchestrator] rich NOTIFY_APPLY preview raised; "
                            "plain-sleep fallback",
                            exc_info=True,
                        )
                        await asyncio.sleep(_notify_delay_s)
                        _cancelled = _cancel_check()
                else:
                    _diff_preview = (
                        best_candidate.get("unified_diff")
                        or best_candidate.get("full_content", "")
                    )
                    if _diff_preview:
                        try:
                            for _t in getattr(orch._stack.comm, "_transports", []):
                                try:
                                    _preview_msg = type("_Msg", (), {
                                        "payload": {
                                            "phase": "notify_apply_diff",
                                            "diff_preview": str(_diff_preview)[:4000],
                                            "delay_s": _notify_delay_s,
                                            "target_files": list(ctx.target_files),
                                        },
                                        "op_id": ctx.op_id,
                                        "msg_type": type("_T", (), {"value": "HEARTBEAT"})(),
                                    })()
                                    await _t.send(_preview_msg)
                                except Exception:
                                    pass
                        except Exception:
                            pass
                    logger.info(
                        "[Orchestrator] NOTIFY_APPLY diff preview shown, "
                        "waiting %.0fs for /reject",
                        _notify_delay_s,
                    )
                    await asyncio.sleep(_notify_delay_s)
                    _cancelled = _cancel_check()

                if _cancelled:
                    ctx = ctx.advance(
                        OperationPhase.CANCELLED,
                        terminal_reason_code=_cancel_reason,
                    )
                    _ledger = {"reason": _cancel_reason}
                    if _operator_said:
                        _ledger["operator_said"] = _operator_said
                    await orch._record_ledger(ctx, OperationState.FAILED, _ledger)
                    return PhaseResult(
                        next_ctx=ctx, next_phase=None, status="fail",
                        reason=_cancel_reason,
                        artifacts={"risk_tier": risk_tier, "best_candidate": best_candidate},
                    )
        # ---- end verbatim transcription ----

        # Phase 1 Slice 1.3.c — capture the GATE risk-tier verdict.
        # Audit-only: risk_tier mutates through 7+ sites inside this
        # runner (SimilarityGate, frozen_tier, RISK_CEILING,
        # SemanticGuardian, MutationGate, MIN_RISK_TIER floor); we
        # capture the FINAL value at the success path. Fail paths
        # have their own structured reason codes already.
        # Closure-over-risk_tier means REPLAY does NOT alter the
        # mutation flow — gate logic always runs live; only the
        # terminal verdict is recorded/replayed/verified.
        try:
            from backend.core.ouroboros.governance.determinism.phase_capture import (
                capture_phase_decision,
            )

            async def _gate_digest_compute() -> Any:
                return {
                    "risk_tier": (
                        risk_tier.name
                        if hasattr(risk_tier, "name")
                        else str(risk_tier)
                    ),
                    "has_best_candidate": bool(best_candidate),
                }

            await capture_phase_decision(
                op_id=ctx.op_id,
                phase="GATE",
                kind="risk_tier_assignment",
                ctx=ctx,
                compute=_gate_digest_compute,
            )
        except Exception:  # noqa: BLE001 — defensive
            logger.debug(
                "[Orchestrator] capture_phase_decision failed for "
                "GATE/risk_tier_assignment; gate verdict still applies",
                exc_info=True,
            )

        return PhaseResult(
            next_ctx=ctx,
            next_phase=OperationPhase.APPROVE,
            status="ok",
            reason="gated",
            artifacts={
                "risk_tier": risk_tier,
                # Why it settled there -- APPROVE stamps both onto the
                # context, so the gate that asks a human can say what kind of
                # change it is asking about.
                "risk_reason": settled_reason(ctx, self._tier_reason(risk_tier)),
                "best_candidate": best_candidate,
            },
        )


__all__ = ["GATERunner"]

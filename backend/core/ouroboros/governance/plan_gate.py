"""plan_gate - a plan that needs a person waits for one, and only an approval goes on.

WHY
---
Audit 2026-12-02 (Item 6, finding 7), re-checked 2026-12-09: the plan gate
never held an operation. It asked the loop's approval provider for
``request_plan``; the default provider has none, so the call raised and the
operation went on to GENERATE "without approval". So did an infrastructure
fault, an expiry under the "grace" knob, a decision status the gate did not
name, and -- in the console's own panel -- a process without a terminal, a
missing ``prompt_toolkit``, or a bare Enter. Every one of those is a plan
that needed a person reaching code generation without one.

WHAT
----
* **One rendezvous.** A plan is asked of :class:`PlanApprovalController`
  (``plan_approval``), which ``/plan approve|reject`` answers from the
  console or any attached cockpit, and which the console's Plan Gate panel
  presents. Nothing asks a provider whether it happens to have a method.
* **Only an approval goes on.** :func:`ask` returns a closed
  :class:`Verdict`; :attr:`Decision.proceeds` is true for APPROVED alone, so
  a status nobody anticipated ends the operation instead of slipping past.
* **Attended time, and nobody to ask.** The wait is
  ``attention_ledger.attended_wait``, the same one the review window uses:
  the decision window is spent only while a cockpit or the console is
  attached. With no surface attached for ``absent_s`` the operation is
  DEFERRED (nothing ran, nothing changed; the sense that found it finds it
  again, and a person's goal is said) -- distinct from EXPIRED, where
  someone could see the plan and did not decide.
* **No memory held while waiting.** The wait runs inside
  ``op_context.held_for_person``: the work state stops counting the
  operation and the burst gate gives its room away; the checkpoint before
  GENERATE asks again.
* **Cancel ends it at once.** ``/cancel`` reaches the controller
  (:func:`note_cancel_requested`), which ends the wait as CANCELLED: the
  plan was never judged, so it is never a rejection.

* **An answer is about one plan.** Every plan asked about carries its
  :func:`plan_sha256` -- the canonical digest of what it says, under the
  domain tag ``jarvis.plan.v1`` -- on the controller's request, the
  decision, the ledger record and the spine. A request of the same
  operation still pending about a DIFFERENT plan is withdrawn and the new
  plan asked: an approval never carries over to a plan nobody saw. A plan
  that cannot be digested is refused (UNAVAILABLE).
* **Seen on the spine.** ``plan.waiting`` when a person is asked, and one
  ``plan.resolved`` for every plan that needed a person -- after a
  ``plan.waiting`` however the wait ends (an answer, the clock, a cancel,
  the operation's task ending, a fault), and alone when nobody was asked
  (the policy did not hold, a cancel came first, the request failed): no
  approval is ever left showing as pending.

Every bound is the policy's (``plan_approval``). A policy that does not hold
refuses every plan that needs a person (UNREADABLE_POLICY, distinct from a
controller fault, UNAVAILABLE): a gate that cannot know its bounds does
less, never more. Python 3.9+.
"""
from __future__ import annotations

import enum
import logging
from dataclasses import dataclass
from typing import Any, Callable, Dict, FrozenSet, Mapping, Optional

logger = logging.getLogger(__name__)

SECTION = "plan_approval"


class Verdict(str, enum.Enum):
    """How a plan's wait ended. The value is the terminal reason code."""

    APPROVED = "plan_approved"
    REJECTED = "plan_rejected"
    EXPIRED = "plan_approval_expired"
    DEFERRED = "deferred_approval_channel"
    CANCELLED = "user_cancelled"
    UNAVAILABLE = "plan_review_unavailable"           # the controller (or the plan's digest) failed
    UNREADABLE_POLICY = "plan_policy_unreadable"      # the plan_approval policy does not hold


@dataclass(frozen=True)
class Decision:
    """A plan's verdict, who gave it, and what was said with it."""

    verdict: Verdict
    detail: str = ""
    approver: str = ""
    reason: str = ""            # a rejection's reason, as the person gave it
    provenance: str = "unstated"
    plan_sha256: str = ""       # the digest of the plan decided (:func:`plan_sha256`)

    @property
    def proceeds(self) -> bool:
        return self.verdict is Verdict.APPROVED


@dataclass(frozen=True)
class Settings:
    """``plan_approval`` in the policy file (see its comment there)."""

    enabled: bool
    routes: FrozenSet[str]
    complexities: FrozenSet[str]
    decision_s: float
    absent_s: float
    max_wall_mult: float

    @property
    def wall_ceiling_s(self) -> float:
        return self.decision_s * self.max_wall_mult


# -- policy -------------------------------------------------------------------------------------------------

_said: set = set()


def _say_once(key: str, message: str, *args: Any) -> None:
    if key not in _said:
        _said.add(key)
        logger.warning(message, *args)


def _names(value: Any, key: str) -> FrozenSet[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise ValueError(f"{SECTION}.gate.{key} is a list of names")
    return frozenset(v.strip().lower() for v in value)


def _positive(found: Mapping[str, Any], key: str) -> float:
    value = found[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not value > 0:
        raise ValueError(f"{SECTION}.{key} is a number above 0")
    return float(value)


def parse(found: Any) -> Settings:
    """*found* as :class:`Settings`; raises ``ValueError``/``KeyError`` when it does not hold."""
    gate = found["gate"]
    if not isinstance(gate.get("enabled"), bool):
        raise ValueError(f"{SECTION}.gate.enabled is true or false")
    out = Settings(enabled=gate["enabled"], routes=_names(gate["routes"], "routes"),
                   complexities=_names(gate["complexities"], "complexities"),
                   decision_s=_positive(found, "decision_s"), absent_s=_positive(found, "absent_s"),
                   max_wall_mult=_positive(found, "max_wall_mult"))
    if out.max_wall_mult < 1:
        raise ValueError(f"{SECTION}.max_wall_mult bounds the whole wait: it is at least 1")
    return out


#: Knobs the gate read before its bounds moved to the policy. Set, they are
#: said once and ignored: two authorities for one bound is how a gate drifts.
RETIRED_KNOBS = ("JARVIS_PLAN_APPROVAL_ENABLED", "JARVIS_PLAN_APPROVAL_ROUTES",
                 "JARVIS_PLAN_APPROVAL_COMPLEXITIES", "JARVIS_PLAN_APPROVAL_EXPIRE_GRACE")


def _say_retired_knobs() -> None:
    import os
    found = [k for k in RETIRED_KNOBS if os.environ.get(k)]
    if found:
        _say_once("knobs", "[PlanGate] %s no longer read: the gate's bounds are %s in "
                  "brain_selection_policy.yaml (and an expiry never goes on)", ", ".join(found), SECTION)


def settings() -> Optional[Settings]:
    """The policy's settings; None when they do not hold (said once)."""
    _say_retired_knobs()
    try:
        from backend.core import policy_file
        return parse(policy_file.section(SECTION))
    except Exception as exc:  # noqa: BLE001
        _say_once("policy", "[PlanGate] %s does not hold (%s): every plan that needs a person is refused",
                  SECTION, exc)
        return None


# -- which plans need a person ------------------------------------------------------------------------------

def _plan_mode(ctx: Any) -> bool:
    try:
        from backend.core.ouroboros.governance.plan_approval import should_force_plan_review
        return bool(should_force_plan_review(ctx))
    except Exception:  # noqa: BLE001
        return False


def _complexities(ctx: Any, plan: Any) -> FrozenSet[str]:
    return frozenset(str(getattr(obj, attr, "") or "").strip().lower()
                     for obj, attr in ((ctx, "task_complexity"), (plan, "complexity"))) - {""}


def _lands_by_itself(ctx: Any) -> bool:
    """Whether what *ctx* writes needs nobody at the end (``self_landing``):
    its plan then needs nobody either (operator, 2026-12-31)."""
    from backend.core.ouroboros.governance import self_landing
    return self_landing.lands_by_itself(getattr(ctx, "target_files", ()) or ())


def needs_person(ctx: Any, plan: Any, required_now: bool, found: Optional[Settings]) -> bool:
    """Whether *plan* must be approved by a person before GENERATE: a posture
    that requires plan review, plan mode, or the policy's routes and
    complexities -- the last two not for work the engine lands by itself. With no policy, only the first two are known."""
    if plan is None or getattr(plan, "skipped", True):
        return False
    if required_now or _plan_mode(ctx):
        return True
    if found is None or not found.enabled or _lands_by_itself(ctx):
        return False
    route = str(getattr(ctx, "provider_route", "") or "").strip().lower()
    return route in found.routes or bool(_complexities(ctx, plan) & found.complexities)


#: The domain tag of a plan's digest: a digest made for a plan never stands for anything else.
PLAN_DOMAIN = "jarvis.plan.v1"


def _declared_schema(plan: Any) -> str:
    """The schema the plan says it follows (its ``plan_json``), else the
    planner's own: a plan of another schema is another plan."""
    import json
    try:
        declared = json.loads(getattr(plan, "plan_json", "") or "").get("schema_version")
    except Exception:  # noqa: BLE001 -- unparsed or not an object: the planner's schema
        declared = None
    if isinstance(declared, str) and declared:
        return declared
    from backend.core.ouroboros.governance.plan_generator import _PLAN_SCHEMA_VERSION
    return _PLAN_SCHEMA_VERSION


def semantic(plan: Any) -> Dict[str, Any]:
    """What *plan* says, and nothing about how or when it was made: no
    timing, no model, no rendering (``plan_json`` is the model's text; its
    content is these fields). What a person approves, and what is digested."""
    return {"schema_version": _declared_schema(plan),
            "approach": getattr(plan, "approach", "") or "",
            "complexity": getattr(plan, "complexity", "") or "",
            "ordered_changes": list(getattr(plan, "ordered_changes", ()) or ()),
            "risk_factors": list(getattr(plan, "risk_factors", ()) or ()),
            "test_strategy": getattr(plan, "test_strategy", "") or "",
            "architectural_notes": getattr(plan, "architectural_notes", "") or ""}


def plan_sha256(plan: Any) -> str:
    """The digest of *plan*: the canonical JSON of :func:`semantic` under
    :data:`PLAN_DOMAIN` (``determinism_substrate.domain_hash``, the one
    serializer a signed approval's ``payload_sha256`` is checked with).
    ``"error:<reason>"`` when it cannot be made. NEVER raises."""
    from backend.core.ouroboros.governance.observability.determinism_substrate import domain_hash
    try:
        return domain_hash(PLAN_DOMAIN, semantic(plan))
    except Exception as exc:  # noqa: BLE001
        return f"error:{type(exc).__name__}:{exc}"[:200]


def payload(ctx: Any, plan: Any) -> Dict[str, Any]:
    """What a person sees of *plan* (the one projection every surface renders)."""
    try:
        markdown = plan.to_prompt_section()
    except Exception:  # noqa: BLE001
        markdown = getattr(plan, "plan_json", "") or "(no plan)"
    return dict(semantic(plan), markdown=markdown, description=getattr(ctx, "description", "") or "",
                target_files=list(getattr(ctx, "target_files", ()) or ()))


# -- the wait -----------------------------------------------------------------------------------------------

def _bounds(found: Settings) -> Any:
    from backend.core.ouroboros.governance.attention_ledger import WaitBounds, read_flap_grace_s
    return WaitBounds(budget_s=found.decision_s, wall_ceiling_s=found.wall_ceiling_s,
                      absent_s=found.absent_s, grace_s=read_flap_grace_s())


def _of_outcome(outcome: Any) -> Decision:
    """The controller's outcome as a verdict. A state not named here ends
    the operation (UNAVAILABLE): only APPROVED ever goes on."""
    from backend.core.ouroboros.governance import plan_approval as pa
    verdict = {pa.STATE_APPROVED: Verdict.APPROVED, pa.STATE_REJECTED: Verdict.REJECTED,
               pa.STATE_EXPIRED: Verdict.DEFERRED, pa.STATE_CANCELLED: Verdict.CANCELLED}.get(
        str(getattr(outcome, "state", "") or ""), Verdict.UNAVAILABLE)
    said = str(getattr(outcome, "reason", "") or "")
    stated = verdict is Verdict.REJECTED and said not in ("", pa.NO_REASON)
    return Decision(verdict, detail=said, approver=str(getattr(outcome, "reviewer", "") or ""),
                    reason=said if verdict is Verdict.REJECTED else "",
                    provenance="stated" if stated else "unstated")


#: The verdicts a person gives. Anything else the controller ends with is the
#: gate's own clock or a cancel, and never outranks how the wait ended.
_PERSONS = (Verdict.APPROVED, Verdict.REJECTED)


def _of_wait_end(reason: str) -> Verdict:
    """A wait that ended without a decision: someone could see it and did not
    decide (EXPIRED), or nobody could (DEFERRED), or it was cancelled."""
    from backend.core.ouroboros.governance import attention_ledger as al
    if reason == al.CANCELLED:
        return Verdict.CANCELLED
    if reason in (al.ABSENT, al.UNATTENDED_CEILING):
        return Verdict.DEFERRED
    return Verdict.EXPIRED


def _close(controller: Any, op_id: str, verdict: Verdict, reason: str) -> bool:
    """End the pending plan on the controller too, so every surface sees it
    go. False when a decision got there first (it then stands)."""
    from backend.core.ouroboros.governance.plan_approval import PlanApprovalStateError
    if verdict is Verdict.CANCELLED:
        return controller.cancel(op_id) is not None
    try:
        controller.expire(op_id, reason=f"{verdict.value}: {reason}", reviewer="plan_gate")
        return True
    except PlanApprovalStateError:
        return False


def _register(controller: Any, ctx: Any, plan: Any, found: Settings, digest: str) -> Any:
    """Ask *controller* for a decision on *plan* (digest *digest*); the
    future its answer resolves. Asked once per operation: a request of the
    same operation still pending about the same plan is the same question,
    and its answer is awaited; one about another plan is withdrawn first."""
    import asyncio
    from backend.core.ouroboros.governance.plan_approval import PlanApprovalStateError
    op_id = str(ctx.op_id)

    def request() -> Any:
        return controller.request_approval(op_id, payload(ctx, plan), timeout_s=found.wall_ceiling_s,
                                           plan_sha256=digest)
    try:
        return request()
    except PlanApprovalStateError:
        pending = controller.snapshot(op_id)
        if pending is None:
            raise
        if pending.get("plan_sha256") == digest:
            return asyncio.ensure_future(controller.await_outcome(op_id))
    controller.cancel(op_id, reason="superseded by a new plan")
    return request()


async def _wait(controller: Any, op_id: str, answer: Any, found: Settings) -> Decision:
    """Wait for *answer* while held for a person; a wait that ends first
    also ends the plan on the controller."""
    from backend.core.ouroboros.governance.attention_ledger import attended_wait
    from backend.core.ouroboros.governance.op_context import held_for_person
    try:
        with held_for_person(op_id):
            waited = await attended_wait(answer, _bounds(found))
    except BaseException:                                  # the operation's own task ended: so does its plan
        controller.cancel(op_id, reason="operation_task_ended")
        raise
    if waited.decided:
        return _of_outcome(await answer)
    verdict = _of_wait_end(waited.reason)
    if not _close(controller, op_id, verdict, waited.reason) and answer.done():
        landed = _of_outcome(await answer)                 # something ended it in the same instant:
        if landed.verdict in _PERSONS:                     # a person's decision stands
            return landed
    return Decision(verdict, detail=f"{waited.reason} after {waited.attended_s:.0f} attended s")


async def _decide(ctx: Any, plan: Any, found: Optional[Settings], cancel_requested: Callable[[], bool],
                  digest: str) -> Decision:
    """:func:`ask`'s decision, before its digest is stamped on it."""
    from backend.core.ouroboros.governance import op_events
    from backend.core.ouroboros.governance.observability.determinism_substrate import is_digest
    if found is None:
        return Decision(Verdict.UNREADABLE_POLICY, detail=f"the {SECTION} policy does not hold")
    if not is_digest(digest):
        return Decision(Verdict.UNAVAILABLE, detail=f"the plan cannot be digested ({digest})"[:200])
    if cancel_requested():
        return Decision(Verdict.CANCELLED, detail="cancelled before its plan was asked")
    from backend.core.ouroboros.governance.plan_approval import get_default_controller
    controller, op_id = get_default_controller(), str(ctx.op_id)
    try:
        answer = _register(controller, ctx, plan, found, digest)
        op_events.plan_waiting(ctx, digest)
        return await _wait(controller, op_id, answer, found)
    except Exception as exc:  # noqa: BLE001 -- a gate that fails holds the operation back
        logger.warning("[PlanGate] %s: the plan could not be asked (%s): the operation ends", op_id, exc)
        return Decision(Verdict.UNAVAILABLE, detail=f"{type(exc).__name__}: {exc}"[:200])


#: How a wait the operation's own task left (it was cancelled) is said.
TASK_ENDED = "the operation's task ended while its plan waited"


async def ask(ctx: Any, plan: Any, found: Optional[Settings],
              cancel_requested: Callable[[], bool]) -> Decision:
    """Ask a person to approve *plan* and wait for the answer (module
    docstring); one ``plan.resolved`` however it ends. NEVER raises but for
    a cancellation of the caller's task."""
    import dataclasses
    from backend.core.ouroboros.governance import op_events
    from backend.core.ouroboros.governance.observability.determinism_substrate import is_digest
    digest = plan_sha256(plan)
    stamped = digest if is_digest(digest) else ""
    decided: Optional[Decision] = None
    try:
        decided = dataclasses.replace(await _decide(ctx, plan, found, cancel_requested, digest),
                                      plan_sha256=stamped)
        return decided
    finally:
        op_events.plan_resolved(ctx, decided or Decision(Verdict.CANCELLED, detail=TASK_ENDED,
                                                         plan_sha256=stamped))


def note_cancel_requested(op_id: str) -> None:
    """``/cancel`` of *op_id*: a plan of it that waits ends at once. NEVER raises."""
    try:
        from backend.core.ouroboros.governance.plan_approval import get_default_controller
        get_default_controller().cancel(op_id)
    except Exception:  # noqa: BLE001
        logger.debug("[PlanGate] the cancel did not reach the plan controller", exc_info=True)


def is_persons_goal(ctx: Any) -> bool:
    try:
        from backend.core.ouroboros.governance.owner_first import ctx_is_owner_direct
        return bool(ctx_is_owner_direct(ctx))
    except Exception:  # noqa: BLE001
        return False


def say_deferred(ctx: Any, decision: Decision) -> None:
    """A person's goal put off for want of anyone to ask is said, never silent."""
    if decision.verdict is Verdict.DEFERRED and is_persons_goal(ctx):
        from backend.core.ouroboros.governance.burst_gate import notice
        notice(f"⚠ your goal ({str(ctx.op_id)[:16]}) was put off: its plan needs your approval and no "
               f"cockpit or console was attached to ask ({decision.detail}). Nothing was changed.",
               who="PlanGate")


# -- the PLAN phase's use of it ----------------------------------------------------------------------------

def _terminal_phase(verdict: Verdict) -> Any:
    """The phase an operation ends in: EXPIRED for an expiry (as before), CANCELLED for the rest."""
    from backend.core.ouroboros.governance.op_context import OperationPhase
    return OperationPhase.EXPIRED if verdict is Verdict.EXPIRED else OperationPhase.CANCELLED


def _remember_rejection(orch: Any, ctx: Any, decision: Decision) -> None:
    """A person's rejection is a lesson for this session and a preference
    kept across sessions (as it always was). Best-effort."""
    if decision.reason:
        try:
            from backend.core.ouroboros.governance.user_preference_memory import get_default_store
            get_default_store().record_approval_rejection(
                op_id=ctx.op_id, description=f"[PLAN] {ctx.description}", target_files=list(ctx.target_files),
                reason=decision.reason, provenance=decision.provenance, approver=decision.approver or "human")
        except Exception:  # noqa: BLE001
            logger.debug("[PlanGate] the rejection was not kept as a preference", exc_info=True)
    files = ", ".join(p.rsplit("/", 1)[-1] for p in list(ctx.target_files)[:3])
    orch._add_session_lesson(
        "code", f"[PLAN REJECTED] {ctx.description[:60]} ({files}) -- human rejected the approach: "
                f"{decision.reason[:80] or 'no reason given'}. Reconsider strategy before retry.", op_id=ctx.op_id)


async def conclude(orch: Any, ctx: Any, decision: Decision, plan: Any) -> Any:
    """End *ctx* for a decision that does not proceed: its terminal phase,
    its ledger record (nothing ran and nothing changed: the reason says
    which), the person told when it was their goal put off. Returns the
    terminal context."""
    from backend.core.ouroboros.governance.ledger import OperationState
    verdict = decision.verdict
    ctx = ctx.advance(_terminal_phase(verdict), terminal_reason_code=verdict.value)
    record = {"reason": verdict.value, "detail": decision.detail[:200], "plan_sha256": decision.plan_sha256}
    if verdict is Verdict.REJECTED:
        record.update(approver=decision.approver, rejection_reason=decision.reason,
                      plan_complexity=str(getattr(plan, "complexity", "") or ""))
    await orch._record_ledger(ctx, OperationState.FAILED, record)
    if verdict is Verdict.REJECTED:
        _remember_rejection(orch, ctx, decision)
    say_deferred(ctx, decision)
    logger.info("[PlanGate] %s: %s (%s)", ctx.op_id, verdict.value, decision.detail or decision.reason)
    return ctx


async def _engaged(orch: Any, ctx: Any) -> None:
    try:
        await orch._stack.comm.emit_heartbeat(op_id=ctx.op_id, phase="plan", progress_pct=30.0,
                                              plan_gate_engaged=True)
    except Exception:  # noqa: BLE001 -- a heartbeat never decides anything
        logger.debug("[PlanGate] engaged heartbeat not sent", exc_info=True)


async def run(orch: Any, ctx: Any, plan: Any, required_now: bool) -> Optional[Any]:
    """The plan gate for one operation in PLAN: None to go on to GENERATE
    (no person was needed, or a person approved), else the terminal context."""
    found = settings()
    if not needs_person(ctx, plan, required_now, found):
        return None
    logger.info("[PlanGate] %s: its plan needs a person (route=%r)", ctx.op_id,
                getattr(ctx, "provider_route", ""))
    await _engaged(orch, ctx)
    decision = await ask(ctx, plan, found, lambda: bool(orch._is_cancel_requested(ctx.op_id)))
    if decision.proceeds:
        logger.info("[PlanGate] %s: plan approved by %s", ctx.op_id, decision.approver)
        return None
    return await conclude(orch, ctx, decision, plan)


__all__ = ["conclude", "run", "Decision", "PLAN_DOMAIN", "RETIRED_KNOBS", "SECTION", "Settings", "TASK_ENDED", "Verdict",
           "ask", "is_persons_goal", "needs_person", "note_cancel_requested", "parse", "payload", "plan_sha256",
           "say_deferred", "semantic", "settings"]


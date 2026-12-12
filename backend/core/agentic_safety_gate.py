"""
agentic_safety_gate - the agent runner's safety gates, on the safety code that exists.

WHY THIS EXISTS
---------------
``core.vision_safety_integration`` was deleted on 2025-12-25 (ffab515553) when
its responsibilities moved into ``context_intelligence.safety.action_safety_
manager`` and ``system_control.command_safety``. ``agentic_task_runner`` was
never re-wired: its availability probe found nothing, so from then on every
agentic task ran with no plan audit, no confirmation of a risky step and no
kill-switch check -- with every one of those settings switched on.

This module puts those gates back, built only from what already decides
these things -- it holds no rules of its own:

* a COMMAND step is judged by ``CommandSafetyClassifier`` (tiers GREEN /
  YELLOW / RED, risk categories, destructiveness);
* a GUI step (click, type, open, send, delete ...) by what it DOES
  (``core.intent_audit``: every action step of the plan judged in one call
  to the fast brain, in the light of the goal, from a closed set of effects;
  a message checked against the user's own words). It replaced
  ``ActionAnalyzer``'s keyword patterns, which knew no "send", "message" or
  "empty trash": every such step was "unknown", unknown was yellow, and a
  message to someone nobody named went out unasked (2026-11-14 00:57);
* the kill switch is ``ActionSafetyManager``'s (the process's one instance:
  the gate never replaces it);
* a confirmation goes to the process's ONE live approval provider
  (``inline_approval_provider.live_approval_provider``) -- the operator's
  cockpit and the Discord gateway resolve it. It NEVER auto-approves: no
  decision within the runner's ``confirmation_timeout_seconds`` is a
  refusal, and so is any fault on the way.

Policy (operator, 2026-11-10): a step needs confirmation only when it is a
RED or destructive command, or a RISKY GUI action. YELLOW / NEEDS_CONFIRMATION
steps run and are narrated. The kill switch blocks the whole plan.
Operator, 2026-11-14: a GUI action is RISKY when it reaches another person,
deletes, spends or changes security (``JARVIS_CONFIRM_EFFECTS``), or cannot
be judged -- except a message whose recipient and text the user's own words
name: that one is sent, signed (``core.outbound_message``).

When this process built the live provider (no governed loop runs here -- a
Mac Body, whose loop runs on the Engine), the gate also starts the Discord
gateway for it (``run_gateway_for_provider``, gated by the gateway's own
``JARVIS_DISCORD_GATEWAY_ENABLED`` / token / operator id), so the request
reaches the operator wherever they are.

Python 3.9+. Every public method NEVER raises.
"""
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field, replace
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

#: Keys a plan step may carry its shell command under (in the step or its
#: parameters). A step with one of them is a command; any other step is an
#: action on the GUI.
_COMMAND_KEYS: Tuple[str, ...] = ("command", "cmd", "shell", "script")
#: Keys a step may carry its human description of the action under.
_ACTION_KEYS: Tuple[str, ...] = ("action", "step", "description", "name")


_GATEWAY_TASK: Optional[asyncio.Task] = None


def live_provider(project_root: Any = None) -> Any:
    """The process's ONE live approval provider; when this process built it
    (no governed loop publishes one here), its Discord gateway is started --
    once per process, whoever asks first (the gateway decides whether it is
    enabled). Raises when no provider can be built."""
    global _GATEWAY_TASK
    from backend.core.ouroboros.governance.inline_approval_provider import live_approval_provider

    provider, built_here = live_approval_provider(project_root)
    if built_here and (_GATEWAY_TASK is None or _GATEWAY_TASK.done()):
        from backend.core.ouroboros.governance.discord_gateway import run_gateway_for_provider

        _GATEWAY_TASK = asyncio.ensure_future(run_gateway_for_provider(provider))
        logger.info("[AgenticSafety] approval channel: this process's provider, Discord gateway started "
                    "(if enabled)")
    return provider


@dataclass(frozen=True)
class StepAssessment:
    index: int
    text: str
    kind: str                       # "command" | "action"
    tier: str                       # green | yellow | red (the command classifier's vocabulary)
    reason: str
    needs_confirmation: bool
    #: The message the step sends to another person (``core.outbound_message``).
    message: Any = None
    #: What the step can do, in the plan audit's vocabulary (``intent_audit.EFFECTS``):
    #: the judged effect, the effect it is held to in code, or "" for a command.
    effect: str = ""
    #: What it does to content the user already has (``intent_audit.DATA_IMPACTS``),
    #: as judged; "" when it was not judged.
    data_impact: str = ""


@dataclass
class PlanAudit:
    """What the gate found in one plan. The attribute names are the ones the
    runner already reads (verdict.value, risky_steps, ...)."""

    steps: List[StepAssessment] = field(default_factory=list)
    blocking_reasons: List[str] = field(default_factory=list)
    #: step index -> the question that must be answered before the step can
    #: even be asked about: whom a message is for (``recipient_resolution``).
    #: Such a step is neither approved nor sent.
    unresolved: Dict[int, str] = field(default_factory=dict)

    @property
    def risky_steps(self) -> List[StepAssessment]:
        return [s for s in self.steps if s.needs_confirmation and s.index not in self.unresolved]

    @property
    def messages(self) -> List[Tuple[int, Any]]:
        """``(step index, message)`` for every step that sends one -- to the
        person it was resolved to."""
        return [(s.index, s.message) for s in self.steps if s.message is not None and s.index not in self.unresolved]

    @property
    def confirmation_required(self) -> bool:
        return bool(self.risky_steps) and not self.is_blocked

    @property
    def is_blocked(self) -> bool:
        return bool(self.blocking_reasons)

    @property
    def verdict(self):
        from system_control.command_safety import SafetyTier

        order = (SafetyTier.GREEN, SafetyTier.YELLOW, SafetyTier.RED)
        worst = max((SafetyTier(s.tier) for s in self.steps), key=order.index, default=SafetyTier.GREEN)
        return SafetyTier.RED if self.is_blocked else worst


def _step_fields(item: Any) -> Tuple[Optional[str], str]:
    """``(command or None, description)`` of one plan step, whatever planner
    produced it (dicts with differing keys, bare strings)."""
    if isinstance(item, dict):
        params = item.get("parameters") or item.get("params") or {}
        params = params if isinstance(params, dict) else {}
        values = (src.get(k) for src in (item, params) for k in _COMMAND_KEYS)
        command = next((v for v in values if isinstance(v, str) and v.strip()), None)
        text = next((str(item[k]) for k in _ACTION_KEYS if isinstance(item.get(k), str) and item[k].strip()),
                    command or str(item))
        target = item.get("target")
        if target and str(target) not in text:
            text = f"{text} ({target})"
        return command, text
    return None, str(item)


class AgenticSafetyGate:
    """The agent runner's plan audit, confirmation and kill switch."""

    def __init__(self, *, confirmation_timeout_s: float, project_root: Any = None,
                 classifier: Any = None, auditor: Any = None, safety_manager: Any = None,
                 provider: Any = None) -> None:
        self._timeout_s = float(confirmation_timeout_s)
        self._project_root = project_root
        self._classifier = classifier
        #: ``intent_audit.audit``'s contract: (texts, goal=) -> verdicts.
        self._auditor = auditor
        self._safety = safety_manager
        self._provider = provider
        self._channel_task: Optional[asyncio.Task] = None
        self.stats: Dict[str, int] = {"audits": 0, "confirmations": 0, "approved": 0, "denied": 0, "expired": 0,
                                      "faults": 0}

    # -- the authorities (lazily, as the rest of the kernel reaches them) ----

    def _command_classifier(self):
        if self._classifier is None:
            from system_control.command_safety import get_command_classifier

            self._classifier = get_command_classifier()
        return self._classifier

    def _intent_auditor(self):
        if self._auditor is None:
            from backend.core.intent_audit import audit

            self._auditor = audit
        return self._auditor

    def _safety_manager(self):
        if self._safety is None:
            from context_intelligence.safety.action_safety_manager import (
                get_action_safety_manager, initialize_action_safety_manager,
            )

            # The process's one instance (its kill switch is shared state):
            # taken if it exists, created only if nothing has made one.
            self._safety = get_action_safety_manager() or initialize_action_safety_manager()
        return self._safety

    async def start(self) -> None:
        """Make sure an operator surface can answer this process's requests:
        if this process built the live provider, start the Discord gateway for
        it (the gateway itself decides whether it is enabled). NEVER raises."""
        try:
            if self._provider is not None:
                return
            self._provider = live_provider(self._project_root)
            self._channel_task = _GATEWAY_TASK
        except Exception as exc:  # noqa: BLE001
            logger.warning("[AgenticSafety] no approval channel: %s -- risky steps will be refused", exc)

    # -- the gates ---------------------------------------------------------

    async def audit_plan(self, plan: Sequence[Any], goal: str = "",
                         bound: Optional[Mapping[int, str]] = None) -> PlanAudit:
        """Assess every step. NEVER raises: a step that cannot be assessed is
        a RED step needing confirmation (fail closed).

        *bound*: step index -> the effect that step is HELD to in code while
        it runs (``core.direct_dispatch``: its hands refuse anything more and
        hand the task to the planner). Such a step is not judged by the
        model -- there is nothing left for a judgement to decide -- but is
        prepared like any step that changes something: what it names is
        checked against the user's own words (:meth:`_resolve_named`)."""
        audit = PlanAudit()
        self.stats["audits"] += 1
        if self.kill_switch_active():
            audit.blocking_reasons.append("kill switch active - all actions are paused")
        from backend.core import action_descriptor

        actions: List[Tuple[int, Any]] = []
        for index, item in enumerate(plan or ()):
            command, text = _step_fields(item)
            if not command and bound and bound.get(index):
                audit.steps.append(StepAssessment(
                    index, action_descriptor.describe(item, description=text).said(), "action", "yellow",
                    f"{bound[index]}: held to it in code while it runs", False, effect=bound[index]))
                continue
            if not command:
                # Judged, asked about and logged as what would RUN (its
                # capability and arguments) -- never as the sentence it came
                # from (``action_descriptor``).
                actions.append((index, action_descriptor.describe(item, description=text)))
                continue
            try:
                audit.steps.append(await self._assess_command(index, command, text))
            except Exception as exc:  # noqa: BLE001
                audit.steps.append(StepAssessment(index, text, "command", "red",
                                                  f"could not be assessed ({type(exc).__name__}): confirmation "
                                                  f"required", True))
        audit.steps.extend(await self._assess_actions(actions, goal))
        audit.steps.sort(key=lambda s: s.index)
        await self._resolve_recipients(audit)
        await self._resolve_named(audit, plan)
        await self._resolve_quantities(audit, plan)
        return audit

    async def _resolve_quantities(self, audit: PlanAudit, plan: Sequence[Any]) -> None:
        """PREPARE, before anyone is asked: a step acts only on numbers the
        user SAID (``spoken_numbers``) -- in this command, earlier in the
        conversation, or named on their desktop -- whatever its tier: a
        number made up gives a wrong answer even where nothing is changed.
        One the user never said is asked about, never run. NEVER raises: an
        unchecked number asks."""
        from backend.core import spoken_numbers

        items = list(plan or ())
        pending = [s for s in audit.steps if s.index not in audit.unresolved and s.index < len(items)]
        if not pending:
            return
        from backend.core.command_identity import command_conversation
        earlier = [str(t.get("content") or "") for t in command_conversation.get() or ()
                   if isinstance(t, dict) and t.get("role") == "user"]
        # JARVIS's own earlier words are NOT a source: what it said may be
        # what it guessed (2026-11-24: the planner's own "7"). What a display
        # shows is seen; it counts where the step's effect allows a seen number.
        shown = await self._shown_on_desktop()
        for step in pending:
            item = items[step.index]
            if not isinstance(item, dict):
                continue
            # Off the loop: the first look at a contract may import its agent.
            asked = await asyncio.to_thread(spoken_numbers.unsaid_in_step, str(item.get("capability") or ""),
                                            item.get("args"), description=str(item.get("description") or ""),
                                            earlier=earlier, shown=shown,
                                            effect=str(getattr(step, "effect", "") or ""))
            if asked:
                audit.unresolved[step.index] = asked

    @staticmethod
    async def _shown_on_desktop() -> List[str]:
        """What the displays name right now -- every window's title, on the
        user's screens and JARVIS's own, and the displays' names
        (``desktop_truth``): a number in one is seen, not made up (and counts
        only where a seen number may). [] when it cannot be read."""
        try:
            from backend.core.desktop_truth import bounded_truth

            truth = await bounded_truth()
        except Exception:  # noqa: BLE001
            truth = None
        if truth is not None and truth.windows:
            return [w.title for w in truth.windows if w.title] + [d.name for d in truth.displays if d.name]
        # No snapshot, or one without windows (yabai down, or out of time):
        # the window server still lists every window's title. 2026-11-30 the
        # whole session ran with yabai unreachable, and a video title on
        # JARVIS's own display was "not shown".
        try:
            from backend.core.desktop_truth import window_server_titles
            names = [d.name for d in truth.displays if d.name] if truth is not None else []
            return await asyncio.to_thread(window_server_titles) + names
        except Exception:  # noqa: BLE001
            return []

    async def _resolve_named(self, audit: PlanAudit, plan: Sequence[Any]) -> None:
        """PREPARE, before anyone is asked: a step that changes anything acts
        only on what the user SAID, or chose by meaning -- an app, window,
        file or person its contract says an argument names
        (``ActionContract.names``) that was read from a word that only sounds
        like it ("sporty fly" for Spotify) is asked about, never run
        (``spoken_names``). A step judged to only read may act on what was
        plausibly meant. NEVER raises: an unchecked name asks."""
        from backend.core import spoken_names

        items = list(plan or ())
        for step in audit.steps:
            if step.tier == "green" or step.index in audit.unresolved or step.index >= len(items):
                continue
            item = items[step.index]
            capability = str(item.get("capability") or "") if isinstance(item, dict) else ""
            if not capability:
                continue
            # Off the loop: the first look at a contract may import its agent.
            asked = await asyncio.to_thread(spoken_names.unsaid_in_step, capability, item.get("args"))
            if asked:
                audit.unresolved[step.index] = asked

    async def _resolve_recipients(self, audit: PlanAudit) -> None:
        """PREPARE, before anyone is asked: every message to a person in
        Contacts is bound to that person (``recipient_resolution``), and its
        approval then names them in full; a recipient that is not clearly one
        person the user named is not offered for approval -- the step waits on
        the user's answer to who. NEVER raises: unresolved is unsent."""
        from backend.core import recipient_resolution as rr

        for position, step in enumerate(audit.steps):
            message = step.message
            if message is None or not rr.addresses_contacts(getattr(message, "app", "")):
                continue
            found = await rr.resolve(getattr(message, "recipient", ""))
            if found.state != rr.RESOLVED or found.person is None:
                audit.unresolved[step.index] = found.question
                continue
            bound = message.bound_to(found.person)
            audit.steps[position] = replace(step, message=bound,
                                            text=bound.preview() if step.needs_confirmation else step.text)

    async def _assess_command(self, index: int, command: str, text: str) -> StepAssessment:
        c = self._command_classifier().classify(command)
        needs = c.tier.value == "red" or c.is_destructive
        return StepAssessment(index, text, "command", c.tier.value, c.reasoning, needs)

    async def _assess_actions(self, actions: Sequence[Tuple[int, Any]], goal: str) -> List[StepAssessment]:
        """Every action step judged by what it does, in ONE judgement
        (``intent_audit``). Anything not judged needs confirmation. Each
        action is an ``action_descriptor.ActionDescriptor``: the audit reads
        what would run (:meth:`judged`); the assessment's text -- what the
        user is asked about, and what a refusal says -- is :meth:`said`."""
        if not actions:
            return []
        from backend.core.intent_audit import IMPACT_NONE, READS, UNKNOWN, described

        try:
            verdicts = await self._intent_auditor()([step.judged() for _, step in actions], goal=goal)
        except Exception as exc:  # noqa: BLE001 -- the auditor never raises; a stand-in may
            verdicts = []
            logger.warning("[AgenticSafety] actions could not be judged: %s", exc)
        by_position = {v.index: v for v in verdicts or ()}
        out: List[StepAssessment] = []
        for position, (index, step) in enumerate(actions):
            text = step.said()
            v = by_position.get(position)
            if v is None:
                out.append(StepAssessment(index, text, "action", "red", "could not be judged", True,
                                          effect=UNKNOWN))
                continue
            asks = bool(v.needs_confirmation)
            tier = "red" if asks else ("green" if v.effect == READS else "yellow")
            # An auditor that does not judge what a step costs is weighed by
            # its own verdict: nothing is recorded for the axis it did not judge.
            impact = str(getattr(v, "data_impact", "") or "")
            out.append(StepAssessment(index, v.preview(text) if asks else text, "action", tier,
                                      f"{described(v.effect, impact or IMPACT_NONE)}: {v.reason}", asks,
                                      v.message, effect=v.effect, data_impact=impact))
        return out

    def timeout_s(self) -> float:
        """How long an approval is waited for (its own lifetime)."""
        return float(self._timeout_s)

    async def confirm(self, audit: PlanAudit, goal: str = "", *, consent: Any = None) -> bool:
        """Ask the operator, through the live approval provider, whether the
        plan's risky steps may run. True ONLY for an explicit approval; a
        rejection, an expiry, a kill switch or any fault is False.

        *consent*: one question for every reason to ask before these steps
        (``consent_lattice.PlanConsent``): the channel is told what it must
        also say (the doubtful hearing's restatements) and the strictest of
        each constraint (the voice assurance, the reply, the shortest
        lifetime -- never longer than the approval's own); the answering
        voice is bound to its receipt, and how it ended is learned from."""
        if audit.is_blocked or self.kill_switch_active():
            return False
        if not audit.risky_steps:
            return True
        self.stats["confirmations"] += 1
        try:
            await self.start()
            if self._provider is None:
                self.stats["denied"] += 1
                return False
            from backend.core.ouroboros.governance.approval_provider import ApprovalStatus
            from backend.core.ouroboros.governance.op_context import OperationContext

            # What the user said, as it is shown and kept by whoever is asked:
            # through the one scrub (a code said aloud is not posted to a channel).
            from backend.core.action_descriptor import scrubbed
            goal = scrubbed(goal) if goal else ""
            lines = "\n".join(f"  - step {s.index + 1}: {s.text} [{s.tier}: {s.reason}]" for s in audit.risky_steps)
            context = OperationContext.create(
                target_files=(),
                description=f"Agentic task wants to run {len(audit.risky_steps)} risky step(s).\n"
                            f"Goal: {goal}\n{lines}",
                signal_source="agentic_task_runner",
                # The same steps as data, for a channel that must say them
                # rather than show them (backend.core.voice_approval).
                intake_evidence_json=json.dumps({"goal": goal, "risky_steps": [
                    {"step": s.index + 1, "text": s.text, "kind": s.kind, "tier": s.tier, "reason": s.reason}
                    for s in audit.risky_steps], **({"consent": consent.evidence()} if consent is not None else {})}),
            )
            wait_s = min(self._timeout_s, consent.composite.ttl_s) if consent is not None else self._timeout_s
            request_id = await self._provider.request(context)
            result = await self._provider.await_decision(request_id, wait_s)
            approved = result.status is ApprovalStatus.APPROVED and not self.kill_switch_active()
            if consent is not None:
                # Bound to the voice that answered: only the owner's, verified
                # by the voice channel itself, can grant what was heard.
                from backend.core.voice_gate import Standing
                consent.owner = Standing.VERIFIED_OWNER.value if approved and result.approver == "voice:owner" else ""
                words_of = getattr(self._provider, "words_of", None)
                await consent.settled("approved" if approved else
                                      ("expired" if result.status is ApprovalStatus.EXPIRED else "rejected"),
                                      words_of(request_id) if callable(words_of) else "")
            key = "approved" if approved else ("expired" if result.status is ApprovalStatus.EXPIRED else "denied")
            self.stats[key] += 1
            logger.info("[AgenticSafety] confirmation %s for %d risky step(s) (by %s)", result.status.name,
                        len(audit.risky_steps), result.approver or "-")
            return approved
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 -- a fault is never an approval
            self.stats["faults"] += 1
            logger.warning("[AgenticSafety] confirmation failed (%s: %s): refused", type(exc).__name__, exc)
            return False

    def kill_switch_active(self) -> bool:
        """The shared kill switch. A switch that cannot be read is ACTIVE."""
        try:
            return bool(self._safety_manager().is_kill_switch_active())
        except Exception:  # noqa: BLE001
            return True

    def get_status(self) -> Dict[str, Any]:
        return {"kill_switch_active": self.kill_switch_active(), "confirmation_timeout_s": self._timeout_s,
                "approval_channel": type(self._provider).__name__ if self._provider is not None else None,
                "discord_gateway_started": self._channel_task is not None, **self.stats}


__all__ = ["AgenticSafetyGate", "PlanAudit", "StepAssessment"]

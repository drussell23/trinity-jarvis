"""RuntimeTaskOrchestrator — universal dispatcher for any user request.

The bridge between "user says something" and "agents figure it out."
Connects three systems that were previously independent:

1. Neural Mesh (runtime task execution) — browser, native apps, web search
2. Ouroboros Governance (code changes) — generate, validate, apply
3. Topology Package (capability synthesis) — create what doesn't exist

Decision flow for ANY request:
    User: "search YouTube for CS videos and play the first one"
      ↓
    PredictivePlanningAgent decomposes into steps
      ↓
    For each step, check: does an agent with this capability exist?
      ├─ YES → route to existing Neural Mesh agent
      ├─ NO, but simple tool needed → synthesize EPHEMERAL tool via J-Prime
      └─ NO, and it's a recurring need → synthesize PERSISTENT capability via Ouroboros
      ↓
    MultiAgentOrchestrator executes the workflow (parallel where possible)
      ↓
    ConsciousnessMemory records what worked for next time

Design:
    - Zero hardcoded agent-to-task mappings
    - AgentRegistry is the single source of truth for "what can I do?"
    - TopologyMap is the single source of truth for "what DON'T I know?"
    - ComplexityClassifier decides ephemeral vs persistent
    - All async, all parallel where dependencies allow
    - Trinity Consciousness feeds memory + prediction into every decision

This is the module that makes JARVIS universal — tell it anything,
it figures out how to do it.
"""
from __future__ import annotations

try:
    from backend.core.state_dirs import get as _state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core.state_dirs import get as _state_dirs  # type: ignore[no-redef]
import asyncio
import json
import hashlib
import logging
import os
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Protocol, Tuple

from backend.core import ghost_watch
from backend.core.action_contract import agent_action

logger = logging.getLogger(__name__)


class TaskResolution(str, Enum):
    """How a step was resolved."""
    EXISTING_AGENT = "existing_agent"      # found in AgentRegistry
    VISION_ACTION = "vision_action"        # v305.0: browser/UI task → VisionActionLoop
    DESKTOP_ACTION = "desktop_action"      # a JARVIS route run by its own handler (close, look)
    EPHEMERAL_TOOL = "ephemeral_tool"      # synthesized on-the-fly, discarded after
    GOVERNANCE_OP = "governance_op"        # routed to Ouroboros for code change
    PERSISTENT_PROPOSAL = "persistent"     # synthesized + proposed for permanent add
    UNRESOLVABLE = "unresolvable"          # no agent, no synthesis possible
    DECLINED = "declined"                  # needed the user's approval and did not get it (never run)


class ActionOutcome(str, Enum):
    """Outcome of a single action within the agentic vision loop."""
    SUCCESS = "success"
    FAILURE = "failure"
    UNKNOWN = "unknown"
    SKIPPED = "skipped"


class VerifyTier(str, Enum):
    """Which verification tier was used."""
    NONE = "none"
    EXECUTOR = "executor"
    FRAME_DELTA = "frame_delta"
    MODEL_VERIFY = "model_verify"


class StopReason(str, Enum):
    """Why the agentic vision loop terminated."""
    GOAL_SATISFIED = "goal_satisfied"
    USER_CONFIRMATION = "user_visible_confirmation"
    BEST_EFFORT = "best_effort"
    STAGNATION = "stagnation"
    MAX_TURNS = "max_turns"
    MODEL_REFUSAL = "model_refusal"
    ERROR = "error"
    #: What the task starts with could not be opened: no screen work follows.
    OPEN_FAILED = "open_failed"


@dataclass(frozen=True)
class StepResolution:
    """How a single step in a task plan was resolved."""
    step_goal: str
    resolution: TaskResolution
    agent_name: Optional[str]            # which agent handled it
    capability_used: Optional[str]       # which capability was matched
    synthesized: bool                    # was a new tool created for this?
    result: Optional[Any] = None
    error: Optional[str] = None
    elapsed_s: float = 0.0
    #: The step will not run BY DECISION (``backend.core.refusal.Refusal``):
    #: a question for the user, an approval not given, a rule. Terminal for
    #: the task and never planned around -- not an error to retry.
    refusal: Optional[Any] = None


@dataclass
class TaskResult:
    """Complete result of a runtime task."""
    task_id: str
    original_query: str
    steps: List[StepResolution]
    success: bool
    summary: str
    total_elapsed_s: float
    plan_reasoning: str
    # JARVIS's own voice is delivering the summary (set where it is scheduled),
    # so a client showing this result must not speak it a second time.
    spoken: bool = False
    # The user stopped the command (backend.core.command_cancel) and its
    # steps stopped at their next safe point; ``notes`` say what had already
    # been done and what never started.
    interrupted: bool = False
    notes: List[str] = field(default_factory=list)

    @property
    def acted(self) -> bool:
        """Whether any step already changed the user's desktop (opened something).

        A caller must not re-run such a task through another route: the
        side effect would happen twice (the same browser opened twice).
        """
        return any(isinstance(s.result, dict) and s.result.get("opened") for s in self.steps)

    @property
    def handled(self) -> bool:
        """Whether something serving the request ran and reported back --
        an answer, or why it could not ("Google Workspace email is not
        connected"). Its report is the reply: a caller that routed such a
        task elsewhere had a model invent one ("I don't have access to your
        Gmail"). A task where nothing ran (no handler) is not handled."""
        return any(s.result is not None for s in self.steps)

    @property
    def facts(self) -> List[str]:
        """What each step that worked on the desktop reported doing, in its
        own evidence-worded terms ("Opened Firefox; its window ... is in
        front") or the error it hit -- the record a reply is phrased from."""
        facts = []
        for step in self.steps:
            if step.resolution not in (TaskResolution.VISION_ACTION, TaskResolution.DESKTOP_ACTION):
                continue
            fact = step.error or RuntimeTaskOrchestrator._step_message(step)
            if fact:
                facts.append(fact)
        facts.extend(self.notes)
        return facts


#: The error of a step that never started because its command was stopped.
_NOT_STARTED = "not started: the user interrupted"
#: ...and of one that never started because another step of its plan was refused.
_HALTED = "not started: another step of this request was refused first"


class StepNotRun(Exception):
    """A step its caller's hooks decided not to run (``kind``: "skipped" -- a
    condition did not hold; "held" -- waiting on the user, or a bound was
    reached; "refused" -- the voice check refused it). Raised inside the
    DAG node, so every step that depends on it is BLOCKED, never run."""

    def __init__(self, kind: str, reason: str) -> None:
        super().__init__(f"{kind}: {reason}")
        self.kind = kind
        self.reason = reason


@dataclass
class _Authorized:
    """A plan after its audit (``RuntimeTaskOrchestrator._authorize``)."""

    steps: List[Dict[str, Any]]
    #: step index -> why it will not run
    declined: Dict[int, str] = field(default_factory=dict)
    #: step index -> the same, typed (``backend.core.refusal.Refusal``)
    refusals: Dict[int, Any] = field(default_factory=dict)
    #: the messages its steps may send (``outbound_message.Outbound``)
    messages: List[Any] = field(default_factory=list)
    blocked: str = ""


class StepFailed(Exception):
    """A hooked step's own result said it did not work: raised so that the
    steps depending on it are BLOCKED instead of running on a failure."""


class StepHooks(Protocol):
    """What a caller that planned the steps itself (``context["plan"]``)
    decides around each one (``context["step_hooks"]``):

    * :meth:`before_step` -- given the results of the steps it depends on,
      return the goal to run now (a condition evaluated, earlier results
      written into it), or raise :class:`StepNotRun`;
    * :meth:`after_step` -- what the step returned (``failure``: why it did
      not work, "" when it did).

    Without hooks every path below is unchanged."""

    async def before_step(self, index: int, step: Dict[str, Any],
                          parents: Dict[int, Any]) -> str: ...

    async def after_step(self, index: int, step: Dict[str, Any], result: Any,
                         failure: str) -> None: ...


def _command_preflight(command: Any) -> str:
    """run_command's own refusal, read ahead (``headless_command.preflight``)."""
    from backend.core.headless_command import preflight
    return preflight(command)


class RuntimeTaskOrchestrator:
    """Universal task dispatcher — handles any user request dynamically.

    Injected dependencies (all optional, graceful degradation):
        registry:       AgentRegistry for capability discovery
        orchestrator:   MultiAgentOrchestrator for workflow execution
        planner:        PredictivePlanningAgent for goal decomposition
        tier_router:    ExecutionTierRouter for API/native/browser decision
        topology:       TopologyMap for capability gap detection
        classifier:     OperationComplexityClassifier for ephemeral/persistent
        consciousness:  ConsciousnessBridge for memory + prediction
        gls:            GovernedLoopService for code change operations
        prime_client:   PrimeClient for on-the-fly tool synthesis
    """

    def __init__(
        self,
        registry: Any = None,
        orchestrator: Any = None,
        planner: Any = None,
        tier_router: Any = None,
        topology: Any = None,
        classifier: Any = None,
        consciousness: Any = None,
        gls: Any = None,
        prime_client: Any = None,
        telemetry_bus: Any = None,
    ) -> None:
        self._registry = registry
        self._orchestrator = orchestrator
        self._planner = planner
        self._tier_router = tier_router
        self._topology = topology
        self._classifier = classifier
        self._consciousness = consciousness
        self._gls = gls
        self._prime = prime_client
        self._bus = telemetry_bus
        self._live_agents: Dict[str, Any] = {}  # lazy agent instance cache

    async def execute(self, query: str, context: Optional[Dict[str, Any]] = None) -> TaskResult:
        """Execute any user request. The universal entry point.

        Args:
            query: Natural language request ("search YouTube for CS videos")
            context: Optional context (current app, screen state, etc.)

        Returns:
            TaskResult with step-by-step resolution and overall success.
        """
        task_id = f"task-{uuid.uuid4().hex[:12]}"
        start = time.monotonic()
        ctx = context or {}

        logger.info("[RuntimeTask] %s: %s", task_id, query)

        from backend.core.command_cancel import checkpoint, interrupted

        # --- Step 1: Decompose the goal into executable steps ---
        # Safe points (backend.core.command_cancel) sit between the stages
        # below: a command its user stopped starts nothing further, and a
        # step already carrying out a side effect is never cut off.
        checkpoint()
        from backend.core import turn_trace
        async with turn_trace.span("task.plan") as _plan_stage:
            plan_steps, plan_reasoning = await self._decompose(query, ctx)
            turn_trace.annotate(_plan_stage, steps=len(plan_steps or ()))
        turn_trace.milestone("plan_ready")
        checkpoint()
        if not plan_steps:
            return TaskResult(
                task_id=task_id,
                original_query=query,
                steps=[],
                success=False,
                summary="Could not decompose request into actionable steps",
                total_elapsed_s=time.monotonic() - start,
                plan_reasoning=plan_reasoning,
            )

        logger.info("[RuntimeTask] %s: %d steps planned", task_id, len(plan_steps))

        # --- Step 1b: what the plan DOES, judged before any of it runs ---
        # (resolving a step can already carry it out -- the Core Context
        # facade -- so this comes first.) A step that reaches another person,
        # deletes, spends or changes security asks the user, once for the
        # plan, unless their own words named it; a message is signed.
        authorized = await self._authorize(plan_steps, query)
        checkpoint()
        if authorized.blocked:
            return TaskResult(
                task_id=task_id, original_query=query, steps=[], success=False,
                summary=f"I didn't do that: {authorized.blocked}.",
                total_elapsed_s=time.monotonic() - start, plan_reasoning=plan_reasoning,
            )
        plan_steps = authorized.steps
        # A caller that planned the steps itself sees the plan as authorized
        # -- what each step can do (``effect_class``) -- before any step runs.
        told = getattr(ctx.get("step_hooks"), "plan_authorized", None)
        if callable(told):
            told([dict(step) for step in plan_steps])

        # --- Step 2: Resolve each step to an agent or synthesis path ---
        halted = next((r for r in authorized.refusals.values() if getattr(r, "halts_plan", False)), None)
        if halted is not None:
            # A step of this plan asks the user something first: NOTHING of
            # the plan runs. Running "the rest" did part of a request whose
            # other part was waiting on an answer, and handed the planner a
            # failure to work around (backend.core.refusal).
            logger.info("[RuntimeTask] %s: HALTED before any step (%s): %s", task_id, halted.kind,
                        halted.spoken()[:200])
            steps = [StepResolution(
                step_goal=step["goal"], resolution=TaskResolution.DECLINED, agent_name=None,
                capability_used=step.get("capability"), synthesized=False,
                error=authorized.declined.get(index) or _HALTED, refusal=authorized.refusals.get(index))
                for index, step in enumerate(plan_steps)]
            return TaskResult(task_id=task_id, original_query=query, steps=steps, success=False,
                              summary=halted.spoken(), total_elapsed_s=time.monotonic() - start,
                              plan_reasoning=plan_reasoning)
        resolutions: List[StepResolution] = []
        for index, step in enumerate(plan_steps):
            checkpoint()
            if index in authorized.declined:
                resolutions.append(StepResolution(
                    step_goal=step["goal"], resolution=TaskResolution.DECLINED, agent_name=None,
                    capability_used=step.get("capability"), synthesized=False,
                    error=authorized.declined[index], refusal=authorized.refusals.get(index)))
                continue
            resolution = await self._resolve_step(step, ctx)
            resolutions.append(resolution)

        # --- Step 3: Execute resolved steps (respecting dependencies) ---
        # Only the messages the audit let through may be sent, signed
        # (backend.core.outbound_message: the hands sign what they type).
        checkpoint()
        from backend.core.outbound_message import allowing
        with allowing(authorized.messages):
            executed = await self._execute_steps(resolutions, plan_steps, ctx)
        # However the steps were executed (each path rebuilds their records),
        # a step refused by decision is still that when it is reported: typed,
        # so its caller ends the task on it and never plans round it.
        if authorized.refusals:
            from dataclasses import replace as _with
            executed = [_with(step, refusal=authorized.refusals[index]) if index in authorized.refusals else step
                        for index, step in enumerate(executed)]

        # --- Step 4: Record outcome in consciousness memory ---
        await self._record_outcome(task_id, query, executed)

        success = all(s.error is None for s in executed)
        elapsed = time.monotonic() - start

        if interrupted():
            # Stopped while its steps ran: what ran is reported as it is; no
            # phrasing by the model, no spoken "Done."
            notes = self._interruption_notes(executed)
            logger.info("[RuntimeTask] %s: INTERRUPTED (%.1fs) %s", task_id, elapsed, notes)
            return TaskResult(
                task_id=task_id,
                original_query=query,
                steps=executed,
                success=False,
                summary=" ".join(notes),
                total_elapsed_s=elapsed,
                plan_reasoning=plan_reasoning,
                interrupted=True,
                notes=notes,
            )

        summary = self._build_summary(query, executed)
        # A caller that planned the steps itself says what happened in its own
        # words (the voice deep brain): no second phrasing by the model here.
        hooked = ctx.get("step_hooks") is not None
        if not hooked and self._worked_on_desktop(executed) and not self._addressed_to_user(executed):
            # What JARVIS did, said the way a person would say it, from the
            # facts of what happened -- not the outcome's log line ("Opened
            # https://www.google.com/search?q=dogs", read out URL and all).
            summary = await self._phrase_for_user(query, summary)
        logger.info("[RuntimeTask] %s: %s (%.1fs)", task_id, "SUCCESS" if success else "PARTIAL", elapsed)

        result = TaskResult(
            task_id=task_id,
            original_query=query,
            steps=executed,
            success=success,
            summary=summary,
            total_elapsed_s=elapsed,
            plan_reasoning=plan_reasoning,
        )

        # --- Step 5: Emit telemetry for Trinity-wide observability ---
        # This feeds: EliteDashboard ticker, LifecycleVoiceNarrator, ConsciousnessBridge
        self._emit_task_telemetry(result)

        # --- Step 5.5: Voice feedback — tell the user what happened ---
        # v305.0: Fire-and-forget voice announcement on success so the user
        # gets audible confirmation that JARVIS completed their request.
        if result.success and not hooked:
            result.spoken = True
            asyncio.create_task(
                self._speak_completion(result),
                name=f"voice_completion_{task_id}",
            )

        return result

    # -----------------------------------------------------------------------
    # Step 1: Goal Decomposition
    # -----------------------------------------------------------------------

    async def _decompose(
        self, query: str, ctx: Dict[str, Any],
    ) -> Tuple[List[Dict[str, Any]], str]:
        """Decompose a natural language goal into executable steps.

        Uses PredictivePlanningAgent if available, falls back to
        single-step execution for simple commands.

        IMPORTANT: Vision/UI tasks are NEVER decomposed. The lean vision
        loop handles multi-step goals internally via its see-think-act
        cycle. Decomposition breaks it by splitting the goal into sub-tasks
        that each claim success independently without full context.

        Detection is agentic (Manifesto §5): we ask the same classifier
        the facade uses to determine if this is an executor/vision task.
        No hardcoded app lists.
        """
        # A plan its caller made itself (the voice deep brain): its steps run
        # as given -- goals, capabilities, dependencies -- and are never
        # re-planned, re-classified or split here.
        plan = ctx.get("plan")
        if isinstance(plan, list) and plan:
            steps = [dict(step) for step in plan if isinstance(step, dict) and step.get("goal")]
            if steps:
                return steps, f"explicit plan of {len(steps)} step(s)"

        # A chain the Mind split into requests of their own ("close notepad and
        # open my downloads folder"): each is classified on its own -- its own
        # capability, app, query -- and runs after the one before it. Before
        # this, a command with one capability ran as one step and every
        # request after the first was dropped.
        chain = [s for s in (ctx.get("steps") or []) if isinstance(s, str) and s.strip()]
        if len(chain) >= 2:
            return await self._chain_steps(chain), f"chain of {len(chain)} requests"

        # Agentic check: ask the facade classifier if this is a vision/UI task.
        # If so, skip decomposition — the lean loop handles multi-step goals.
        if await self._is_vision_goal_agentic(query, ctx):
            logger.info(
                "[RuntimeTask] Vision/UI goal detected (agentic) — single-step: %s",
                query[:80],
            )
            return self._single_step(query, ctx), "single-step (vision goal)"

        # A request the Mind assigned to one agent capability is one goal for
        # that agent; splitting it would also drop the capability.
        if self._named_capability(ctx):
            return self._single_step(query, ctx), f"single-step ({self._named_capability(ctx)})"

        if self._planner is not None:
            try:
                prediction = await self._planner.expand_intent(query)
                steps = []
                for task in prediction.expanded_tasks:
                    steps.append({
                        "goal": task.goal,
                        "priority": task.priority,
                        "target_app": getattr(task, "target_app", None),
                        "workspace_service": getattr(task, "workspace_service", None),
                        "dependencies": getattr(task, "dependencies", []),
                        "category": str(getattr(task, "category", "")),
                    })
                return steps, prediction.reasoning
            except Exception as exc:
                logger.warning("[RuntimeTask] PredictivePlanner failed: %s — using single step", exc)

        return self._single_step(query, ctx), "single-step fallback"

    async def _chain_steps(self, chain: List[str]) -> List[Dict[str, Any]]:
        """One step per request of a chain, each classified by the Mind on its
        own, each depending on the one before (they run in the order said)."""
        from backend.core.intent_classifier import get_intent_classifier

        classifier = get_intent_classifier()
        steps: List[Dict[str, Any]] = []
        for i, request in enumerate(chain):
            decision = await classifier.classify_async(request)
            step = self._single_step(request, decision.to_task_context())[0]
            step["dependencies"] = [str(i - 1)] if i else []
            steps.append(step)
            logger.info("[RuntimeTask] chain step %d/%d %r -> %s", i + 1, len(chain),
                        request[:60], step.get("capability") or "-")
        return steps

    @staticmethod
    def _single_step(query: str, ctx: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Build a single-step plan from the query and context."""
        step: Dict[str, Any] = {
            "goal": query,
            "priority": 1,
            "dependencies": [],
        }
        # requires_vision is the classifier's PRIMARY browser/UI signal
        # (_is_browser_or_ui_task); it was dropped here, so only the
        # structural fallbacks ever saw a step.
        for field_name in ("provider", "url", "search_query", "target_app",
                           "workspace_service", "action_category", "requires_vision",
                           "capability", "classification_source"):
            val = ctx.get(field_name)
            if val:
                step[field_name] = val
        return [step]

    @staticmethod
    async def _is_vision_goal_agentic(query: str, ctx: Dict[str, Any]) -> bool:
        """Agentically determine if a goal is a vision/UI task.

        Uses the same classification pipeline as the Core Context facade
        (Manifesto §5: intelligence-driven routing, no hardcoded lists).
        Falls back to structural signals from the IntentClassifier output.
        """
        # 1. Structural signals from IntentClassifier (already agentic)
        if ctx.get("requires_vision"):
            return True
        if ctx.get("target_app"):
            return True

        # 2. Ask the facade's classifier (uses Claude or keyword fallback)
        try:
            from backend.core_contexts.facade import _classify_to_context
            context_name = await _classify_to_context(query)
            if context_name == "executor":
                return True
        except ImportError:
            pass
        except Exception:
            pass

        return False

    # -----------------------------------------------------------------------
    # Step 2: Capability Resolution
    # -----------------------------------------------------------------------

    async def _resolve_step(
        self, step: Dict[str, Any], ctx: Dict[str, Any],
    ) -> StepResolution:
        """Resolve a single step to an agent, synthesis path, or failure."""
        goal = step["goal"]
        start = time.monotonic()

        # Check -1: the capability the Mind chose (intent_classifier, from the
        # live agent catalogue) outranks every keyword route below.
        resolved = await self._resolve_named_capability(step, goal, start)
        planned_for = str(step.get("agent") or "")
        if planned_for:
            # A caller that planned this step for one agent (the voice deep
            # brain): it runs there or not at all. Falling through to keyword
            # routing, the facade or synthesis ran it on something else and
            # reported THAT as done.
            return self._held_to_plan(step, goal, start, resolved, planned_for)
        if resolved is not None:
            return resolved
        mind_decided = step.get("classification_source") == "jprime"

        # Browser/UI task: open what it starts with, then the perception-action
        # loop (vision only when opening did not already accomplish the goal).
        if self._is_browser_or_ui_task(goal, step):
            return StepResolution(
                step_goal=goal,
                resolution=TaskResolution.VISION_ACTION,
                agent_name="vision_action_loop",
                capability_used="browser_navigation",
                synthesized=False,
                elapsed_s=time.monotonic() - start,
            )

        # Check 0: Core Context facade — new architecture (per-vertical flags)
        try:
            from backend.core_contexts.facade import dispatch as ctx_dispatch
            ctx_result = await ctx_dispatch(
                goal=goal,
                task_type=step.get("task_type", ""),
                command=goal,
                step=step,
            )
            if ctx_result is not None:
                return StepResolution(
                    step_goal=goal,
                    resolution=TaskResolution.VISION_ACTION,
                    agent_name=f"core_context",
                    capability_used="core_contexts_facade",
                    synthesized=False,
                    result=ctx_result,
                    error=None if ctx_result.get("success") else ctx_result.get("result"),
                    elapsed_s=time.monotonic() - start,
                )
        except ImportError:
            pass  # Facade not available — fall through to legacy
        except Exception as _ctx_exc:
            logger.debug("[RuntimeTask] Core Context facade error: %s", _ctx_exc)

        # Check 1: AgentRegistry by goal keywords (LEGACY) -- only for steps
        # the Mind did not decide (planner sub-steps, degraded mode). For a
        # Mind-decided step, "no capability" IS the decision; re-deciding by
        # keyword is what routed "look up the news" to the wrong place.
        agent_name, capability = (None, None) if mind_decided else await self._find_agent(goal, step)
        if agent_name:
            return StepResolution(
                step_goal=goal,
                resolution=TaskResolution.EXISTING_AGENT,
                agent_name=agent_name,
                capability_used=capability,
                synthesized=False,
                elapsed_s=time.monotonic() - start,
            )

        # (Browser/UI tasks are routed at Check -1, ahead of keyword matching.)

        # Check 2: Is this a code change? Route to Ouroboros governance.
        if not mind_decided and self._is_code_change(goal):
            return StepResolution(
                step_goal=goal,
                resolution=TaskResolution.GOVERNANCE_OP,
                agent_name="ouroboros_governance",
                capability_used="code_generation",
                synthesized=False,
                elapsed_s=time.monotonic() - start,
            )

        # Check 3: TopologyMap — is this a known gap we can synthesize?
        if self._topology is not None:
            matched_gap = self._find_topology_gap(goal)
            if matched_gap:
                # Classify: ephemeral or persistent?
                persistence = self._classify_persistence(goal)
                resolution = (
                    TaskResolution.PERSISTENT_PROPOSAL
                    if persistence == "persistent"
                    else TaskResolution.EPHEMERAL_TOOL
                )
                return StepResolution(
                    step_goal=goal,
                    resolution=resolution,
                    agent_name=None,
                    capability_used=matched_gap,
                    synthesized=True,
                    elapsed_s=time.monotonic() - start,
                )

        # Check 4: Can we synthesize an ephemeral tool via J-Prime?
        if self._prime is not None:
            return StepResolution(
                step_goal=goal,
                resolution=TaskResolution.EPHEMERAL_TOOL,
                agent_name=None,
                capability_used=None,
                synthesized=True,
                elapsed_s=time.monotonic() - start,
            )

        # Nothing matched
        return StepResolution(
            step_goal=goal,
            resolution=TaskResolution.UNRESOLVABLE,
            agent_name=None,
            capability_used=None,
            synthesized=False,
            error=f"No agent or synthesis path for: {goal}",
            elapsed_s=time.monotonic() - start,
        )

    async def _find_agent(
        self, goal: str, step: Dict[str, Any],
    ) -> Tuple[Optional[str], Optional[str]]:
        """Find an existing agent that can handle this goal."""
        if self._registry is None:
            return None, None

        # Strategy 1: ExecutionTierRouter decides the tier
        tier = None
        if self._tier_router is not None:
            try:
                tier = self._tier_router.decide_tier(
                    goal=goal,
                    workspace_service=step.get("workspace_service"),
                    target_app=step.get("target_app"),
                )
            except Exception:
                pass

        # Strategy 2: Search by capability keywords from the goal
        goal_lower = goal.lower()
        capability_keywords = self._extract_capability_keywords(goal_lower)

        for keyword in capability_keywords:
            try:
                agents = await self._registry.find_by_capability(keyword)
                if agents:
                    # Pick the healthiest, lowest-load agent
                    best = min(agents, key=lambda a: getattr(a, "load", 0))
                    return best.agent_name, keyword
            except Exception:
                continue

        # Strategy 3: Tier-based fallback
        if tier is not None:
            tier_to_agent = {
                "browser": "visual_browser_agent",
                "native_app": "native_app_control_agent",
                "api": "google_workspace_agent",
            }
            agent_name = tier_to_agent.get(str(tier).lower())
            if agent_name:
                try:
                    info = await self._registry.get_agent(agent_name)
                    if info:
                        return agent_name, str(tier)
                except Exception:
                    pass

        return None, None

    @staticmethod
    def _extract_capability_keywords(goal_lower: str) -> List[str]:
        """Extract capability keywords from a goal string."""
        keywords = []
        # Browser/web patterns
        if any(w in goal_lower for w in ("browse", "website", "url", "youtube", "google", "search online")):
            keywords.extend(["visual_browser", "web_browsing", "browser"])
        # Search patterns
        if any(w in goal_lower for w in ("search", "find", "look up", "research")):
            keywords.extend(["web_search", "search", "research"])
        # App control patterns
        if any(w in goal_lower for w in ("open", "launch", "switch to", "close app")):
            keywords.extend(["native_app_control", "app_control", "open_app"])
        # Email/calendar
        if any(w in goal_lower for w in ("email", "gmail", "send mail", "calendar", "meeting", "schedule")):
            keywords.extend(["google_workspace", "email", "calendar"])
        # Code patterns
        if any(w in goal_lower for w in ("code", "fix bug", "implement", "refactor", "write function")):
            keywords.extend(["code_generation", "code_edit"])
        # Shell/terminal patterns
        if any(w in goal_lower for w in ("run", "terminal", "command", "shell", "npm", "pip", "git")):
            keywords.extend(["bash", "shell_execution", "terminal"])
        # Vision patterns
        if any(w in goal_lower for w in ("screen", "screenshot", "what's on", "look at")):
            # (not "visual_monitor": that label means watching an app, ghost_watch)
            keywords.extend(["vision", "screen_capture"])
        # Memory patterns
        if any(w in goal_lower for w in ("remember", "recall", "what did", "history")):
            keywords.extend(["memory", "knowledge_retrieval"])
        # General — add the goal words themselves as capabilities
        for word in goal_lower.split():
            if len(word) > 3 and word.isalpha():
                keywords.append(word)
        return keywords

    @staticmethod
    def _is_code_change(goal: str) -> bool:
        """Detect if this is a code change request (route to Ouroboros)."""
        code_signals = [
            "fix bug", "implement", "refactor", "add feature", "update code",
            "write function", "create module", "modify file", "change the code",
            "add test", "fix the", "patch", "debug",
        ]
        goal_lower = goal.lower()
        return any(signal in goal_lower for signal in code_signals)

    @staticmethod
    def _named_capability(step: Dict[str, Any]) -> str:
        """The agent capability the Mind assigned to this request, if any."""
        return (step.get("capability") or "").strip().lower()

    async def _resolve_named_capability(
        self, step: Dict[str, Any], goal: str, start: float,
    ) -> Optional[StepResolution]:
        """Route to whatever serves the Mind's capability, or report the gap.

        Bindings first (what this orchestrator can instantiate), then the
        AgentRegistry, where synthesized and graduated agents register. When
        nothing serves it the gap goes to the GapSignalBus, whose consumers
        synthesize an agent for it, and the remaining routes still try.
        """
        capability = self._named_capability(step)
        if not capability:
            return None
        from backend.core.agent_bindings import agent_for_capability, route_for_capability

        route = route_for_capability(capability)
        if route in self._DESKTOP_ROUTES:
            # A route run by its own handler (close something, look and answer).
            return StepResolution(
                step_goal=goal,
                resolution=TaskResolution.DESKTOP_ACTION,
                agent_name=route,
                capability_used=capability,
                synthesized=False,
                elapsed_s=time.monotonic() - start,
            )
        if route:
            # JARVIS's own route (open something / look and act): open what
            # the goal starts with, then the eyes for whatever remains.
            return StepResolution(
                step_goal=goal,
                resolution=TaskResolution.VISION_ACTION,
                agent_name="vision_action_loop",
                capability_used=capability,
                synthesized=False,
                elapsed_s=time.monotonic() - start,
            )
        agent_name = agent_for_capability(capability)
        if agent_name is None and self._registry is not None:
            try:
                agents = await self._registry.find_by_capability(capability)
                if agents:
                    agent_name = min(agents, key=lambda a: getattr(a, "load", 0)).agent_name
            except Exception as exc:  # noqa: BLE001 -- registry absence is a gap, not a crash
                logger.debug("[RuntimeTask] registry lookup for %s failed: %s", capability, exc)
        if agent_name:
            return StepResolution(
                step_goal=goal,
                resolution=TaskResolution.EXISTING_AGENT,
                agent_name=agent_name,
                capability_used=capability,
                synthesized=False,
                elapsed_s=time.monotonic() - start,
            )
        try:
            from backend.neural_mesh.synthesis.gap_signal_bus import (
                CapabilityGapEvent, get_gap_signal_bus,
            )
            get_gap_signal_bus().emit(CapabilityGapEvent(
                goal=goal,
                task_type=capability,
                target_app=step.get("target_app") or "",
                source="runtime_task_orchestrator",
            ))
            logger.info("[RuntimeTask] capability gap reported for synthesis: %s", capability)
        except Exception as exc:  # noqa: BLE001
            logger.debug("[RuntimeTask] gap report failed for %s: %s", capability, exc)
        return None

    @staticmethod
    def _held_to_plan(step: Dict[str, Any], goal: str, start: float,
                      resolved: Optional[StepResolution], planned_for: str) -> StepResolution:
        """*resolved* when it is the agent the step was planned for, else an
        unresolvable step that says which one it would have reached."""
        from backend.core.agent_bindings import binding_for_capability

        capability = RuntimeTaskOrchestrator._named_capability(step)
        serving = binding_for_capability(capability)
        reached = (resolved.agent_name if resolved is not None
                   and resolved.resolution == TaskResolution.EXISTING_AGENT
                   else (serving.agent_id if serving is not None and resolved is not None else ""))
        if resolved is not None and reached == planned_for:
            return resolved
        why = (f"'{capability}' was planned for {planned_for} but would run on {reached}"
               if reached else f"nothing here runs '{capability}' for {planned_for}")
        return StepResolution(
            step_goal=goal, resolution=TaskResolution.UNRESOLVABLE, agent_name=None,
            capability_used=capability or None, synthesized=False, error=why,
            elapsed_s=time.monotonic() - start)

    @staticmethod
    def _is_browser_or_ui_task(goal: str, step: Dict[str, Any]) -> bool:
        """Detect if this step needs browser/UI interaction (route to VisionActionLoop).

        v306.0: Primary signal is `requires_vision` from the IntentClassifier's
        agentic output (J-Prime decides, not keywords). Structural fallback
        signals apply only when `requires_vision` was not set (sync heuristic
        degraded mode — Progressive Awakening §2).

        Detection is STRUCTURAL, not string-matching. We rely on the
        IntentClassifier's semantic output which are resolved agentically
        by J-Prime — no hardcoded provider lists.
        """
        # 0. PRIMARY: J-Prime explicitly said this needs vision (§5-aligned)
        if step.get("requires_vision"):
            return True

        # --- Below: structural fallback for degraded/sync classification ---
        target_app = (step.get("target_app") or "").lower()
        category = (step.get("category") or "").lower()
        action_category = (step.get("action_category") or "").lower()
        provider = (step.get("provider") or "").lower()
        search_query = step.get("search_query") or ""

        # 1. IntentClassifier tagged a specific app target (not terminal)
        if target_app and target_app != "terminal":
            return True

        # 2. IntentClassifier categorized it as web/search/navigation
        if category in ("web_search", "browser", "navigation", "website"):
            return True
        if action_category in ("web_search", "browser", "navigation"):
            return True

        # 3. IntentClassifier identified a web provider + search query
        if provider and search_query:
            return True

        # 4. URL detected in goal (structural, not provider-specific)
        if "http://" in goal or "https://" in goal or "www." in goal:
            return True

        return False

    def _find_topology_gap(self, goal: str) -> Optional[str]:
        """Check TopologyMap for known inactive capabilities matching the goal."""
        if self._topology is None:
            return None
        goal_lower = goal.lower()
        for name, node in self._topology.nodes.items():
            if not node.active:
                name_words = name.replace("_", " ")
                if name_words in goal_lower or node.domain in goal_lower:
                    return name
        return None

    def _classify_persistence(self, goal: str) -> str:
        """Classify whether a synthesized tool should be ephemeral or persistent."""
        if self._classifier is not None:
            try:
                result = self._classifier.classify(
                    description=goal,
                    target_files=[],
                )
                return result.persistence.value
            except Exception:
                pass
        return "ephemeral"  # safe default

    # -----------------------------------------------------------------------
    # Step 3: Execution
    # -----------------------------------------------------------------------

    async def _execute_steps(
        self,
        resolutions: List[StepResolution],
        plan_steps: List[Dict[str, Any]],
        ctx: Dict[str, Any],
    ) -> List[StepResolution]:
        """Execute all resolved steps using the DAG execution engine.

        Primary: DAGPlanner builds a dependency graph → DAGExecutor runs it
        with event-driven concurrency (independent nodes run in parallel).
        Fallback: MultiAgentOrchestrator or sequential execution.
        """
        # Primary: DAG execution engine (event-driven concurrency). What each
        # step does to the desktop orders it (plan_barriers): a look at the
        # screen after the changes planned before it, settled; changes one
        # at a time; pure steps beside anything. ``after`` stays the results
        # a step needs -- ordering on the desktop is the scheduler's.
        try:
            from backend.core import plan_barriers
            from backend.core.dag_execution_engine import DAGPlanner, DAGExecutor, NodeState
            desktop = plan_barriers.effects(plan_steps, [r.capability_used or "" for r in resolutions])
            dag_plan = DAGPlanner.build(plan_barriers.with_barriers(plan_steps, desktop),
                                        self._make_dag_node_executor(resolutions, hooks=ctx.get("step_hooks")))
            settles = plan_barriers.Settles(desktop)

            async def _barrier(node: Any, waited_for: List[Any]) -> None:
                # Stopped while it waited for the change before it: it never
                # started, and is reported as such.
                from backend.core.command_cancel import CommandInterrupted
                try:
                    await settles.after(node, waited_for)
                except CommandInterrupted:
                    raise CommandInterrupted(_NOT_STARTED) from None

            dag_executor = DAGExecutor(max_concurrency=8, before_run=_barrier)
            dag_result = await dag_executor.execute(dag_plan, workflow_context=ctx)

            # Map DAG results back to StepResolutions
            executed = []
            for i, (resolution, step) in enumerate(zip(resolutions, plan_steps)):
                node = dag_result.nodes.get(f"node-{i}")
                if node and node.state == NodeState.COMPLETED:
                    # Check if the result dict signals a logical failure
                    # (e.g. vision loop returned success=False without raising)
                    _node_error = self._result_failure(node.result)
                    if _node_error:
                        logger.warning(
                            "[RuntimeTask] DAG node %d completed but result.success=False: %s",
                            i, _node_error[:120] if _node_error else "unknown",
                        )
                    executed.append(StepResolution(
                        step_goal=step["goal"],
                        resolution=resolution.resolution,
                        agent_name=resolution.agent_name,
                        capability_used=resolution.capability_used,
                        synthesized=resolution.synthesized,
                        result=node.result,
                        error=_node_error,
                        elapsed_s=node.elapsed_s,
                    ))
                elif node and node.state in (NodeState.FAILED, NodeState.BLOCKED):
                    executed.append(StepResolution(
                        step_goal=step["goal"],
                        resolution=resolution.resolution,
                        agent_name=resolution.agent_name,
                        capability_used=resolution.capability_used,
                        synthesized=resolution.synthesized,
                        error=node.error,
                        elapsed_s=node.elapsed_s,
                    ))
                else:
                    executed.append(resolution)
            return executed

        except Exception as exc:
            logger.warning("[RuntimeTask] DAG execution failed: %s — falling back", exc)

        # Fallback 1: MultiAgentOrchestrator
        if self._orchestrator is not None and self._planner is not None:
            try:
                return await self._execute_via_orchestrator(resolutions, plan_steps)
            except Exception as exc:
                logger.warning("[RuntimeTask] Orchestrator fallback failed: %s", exc)

        # Fallback 2: sequential execution
        from backend.core.command_cancel import interrupted

        executed: List[StepResolution] = []
        for resolution, step in zip(resolutions, plan_steps):
            if interrupted():  # a safe point between steps
                executed.append(StepResolution(
                    step_goal=step["goal"], resolution=resolution.resolution,
                    agent_name=resolution.agent_name, capability_used=resolution.capability_used,
                    synthesized=resolution.synthesized, error=_NOT_STARTED,
                ))
                continue
            hooks = ctx.get("step_hooks")
            if hooks is not None:
                executed.append(await self._execute_single_hooked(
                    hooks, len(executed), resolution, step, ctx, plan_steps, executed))
                continue
            result = await self._execute_single(resolution, step, ctx)
            executed.append(result)

        return executed

    async def _execute_single_hooked(
        self, hooks: Any, index: int, resolution: StepResolution, step: Dict[str, Any],
        ctx: Dict[str, Any], plan_steps: List[Dict[str, Any]], done: List[StepResolution],
    ) -> StepResolution:
        """The sequential fallback's form of a hooked step: a step whose
        dependency did not complete is BLOCKED, as in the DAG."""
        parents: Dict[int, Any] = {}
        for dep in step.get("dependencies") or []:
            try:
                j = int(dep)
            except (TypeError, ValueError):
                continue
            if 0 <= j < len(done):
                if done[j].error is not None:
                    return StepResolution(
                        step_goal=step["goal"], resolution=resolution.resolution,
                        agent_name=resolution.agent_name,
                        capability_used=resolution.capability_used,
                        synthesized=resolution.synthesized,
                        error=f"Blocked: dependency node-{j} failed")
                parents[j] = done[j].result
        start = time.monotonic()
        try:
            result = await self._run_hooked(
                hooks, index, step, parents,
                lambda goal: self._dispatch_resolved(resolution, goal, {**step, "goal": goal}))
            error = None
        except Exception as exc:  # noqa: BLE001 -- reported as the step's error
            from backend.core.command_cancel import CommandInterrupted
            if isinstance(exc, CommandInterrupted):
                raise
            result, error = None, str(exc)
        return StepResolution(
            step_goal=step["goal"], resolution=resolution.resolution,
            agent_name=resolution.agent_name, capability_used=resolution.capability_used,
            synthesized=resolution.synthesized, result=result, error=error,
            elapsed_s=time.monotonic() - start)

    async def _acting(self, capability: str, step: Dict[str, Any], run: Any) -> Any:
        """*run* (the step's dispatch, awaited here) -- and how it ended, kept
        on the turn (``turn_trace.acted``): succeeded or not by the same rule
        that decides a step failed (``_result_failure`` /
        ``_postcondition_failure``), and whether, succeeding, it goes on for
        the user (its contract's ``continues``). What the reply SAYS JARVIS
        is still doing is checked against this (``promise_audit``). A step
        that was not run, or a command the user stopped, is no outcome."""
        from backend.core import turn_trace
        from backend.core.command_cancel import CommandInterrupted

        try:
            result = await run
        except (StepNotRun, CommandInterrupted, asyncio.CancelledError):
            raise
        except Exception:
            turn_trace.acted(action=capability, ok=False, app=self._app(capability, step))
            raise
        failed = self._result_failure(result) or self._postcondition_failure(step, result)
        turn_trace.acted(action=capability, ok=not failed, continues=self._continues(capability),
                         app=self._app(capability, step))
        return result

    @staticmethod
    def _contract(capability: str) -> Any:
        """The contract *capability*'s action declares; None when it cannot be resolved."""
        if not capability:
            return None
        try:
            from backend.core.agent_bindings import resolve_action
            return resolve_action(capability).contract
        except Exception:  # noqa: BLE001 -- an action that cannot be resolved declares nothing
            return None

    @classmethod
    def _continues(cls, capability: str) -> bool:
        """Whether *capability*'s action declares it goes on after it returns
        (``ActionContract.continues``); False when it declares nothing."""
        return bool(getattr(cls._contract(capability), "continues", False))

    @classmethod
    def _app(cls, capability: str, step: Mapping[str, Any]) -> str:
        """The application *step* acts on, by its action's own declaration: the
        value of the first argument its contract names as an ``app``
        (``ActionContract.names``). Never a window, a file or a person: those
        name what the user is doing, an app only where. "" when none."""
        names = getattr(cls._contract(capability), "names", None) or {}
        args = step.get("args") if isinstance(step.get("args"), Mapping) else {}
        return next((str(args[arg]).strip() for arg, kind in names.items()
                     if kind == "app" and str(args.get(arg) or "").strip()), "")

    async def _run_hooked(self, hooks: Any, index: int, step: Dict[str, Any],
                          parents: Dict[int, Any], dispatch: Any) -> Any:
        """One step under its caller's hooks: ask before it runs (the goal to
        run, or StepNotRun), run it, report what it returned, and raise
        StepFailed when its own result says it failed -- so what depends on
        it never runs on a failure."""
        from backend.core.command_cancel import checkpoint

        goal = await hooks.before_step(index, step, parents)
        checkpoint()  # a safe point between the decision and the side effect
        try:
            result = await dispatch(goal or step["goal"])
        except StepNotRun:
            raise
        except Exception as exc:
            from backend.core.command_cancel import CommandInterrupted
            if not isinstance(exc, CommandInterrupted):
                await hooks.after_step(index, step, None, str(exc) or type(exc).__name__)
            raise
        failure = self._result_failure(result) or self._postcondition_failure(step, result)
        await hooks.after_step(index, step, result, failure)
        if failure:
            raise StepFailed(failure)
        return result

    async def _dispatch_resolved(self, resolution: StepResolution, goal: str,
                                 step: Dict[str, Any]) -> Any:
        """Carry out one resolved step (the node executor's dispatch table)."""
        if resolution.resolution == TaskResolution.DECLINED:
            # Never run; what depends on it is BLOCKED (StepNotRun in a node).
            raise StepNotRun("declined", resolution.error or "it was not approved")
        if resolution.resolution == TaskResolution.EXISTING_AGENT:
            return await self._dispatch_to_agent(resolution.agent_name or "", goal, step)
        if resolution.resolution == TaskResolution.VISION_ACTION:
            if resolution.result is not None:
                return resolution.result  # the facade already carried it out
            return await self._dispatch_to_vision(goal, step)
        if resolution.resolution == TaskResolution.DESKTOP_ACTION:
            return await self._dispatch_desktop_route(resolution.agent_name or "", goal, step)
        if resolution.resolution == TaskResolution.GOVERNANCE_OP:
            return await self._dispatch_to_governance(goal, step)
        if resolution.resolution in (TaskResolution.EPHEMERAL_TOOL,
                                     TaskResolution.PERSISTENT_PROPOSAL):
            return await self._synthesize_and_execute(
                goal, step, ephemeral=(resolution.resolution == TaskResolution.EPHEMERAL_TOOL))
        raise RuntimeError(f"Unresolvable: {goal}")

    def _make_dag_node_executor(
        self, resolutions: List[StepResolution], hooks: Any = None,
    ) -> Any:
        """Create a DAG node executor that routes to the right dispatch method.

        Returns an async callable(node, context) -> result that the DAGExecutor
        calls for each node. The executor captures `self` and `resolutions` in
        closure so each node is dispatched according to its resolution type.
        With *hooks* (``StepHooks``) each node is decided, run and reported
        through them (``_run_hooked``).
        """
        resolution_map = {f"node-{i}": r for i, r in enumerate(resolutions)}
        orchestrator = self

        async def _executor(node: Any, context: Dict[str, Any]) -> Any:
            resolution = resolution_map.get(node.node_id)
            if resolution is None:
                return {"error": f"No resolution for {node.node_id}"}
            # A safe point: a step that has not started does not start once
            # the user stopped the command (one already running finishes).
            from backend.core.command_cancel import CommandInterrupted, interrupted
            if interrupted():
                raise CommandInterrupted(_NOT_STARTED)

            step = context  # DAG passes metadata as context
            from backend.core import turn_trace
            turn_trace.milestone("first_action")

            capability = resolution.capability_used or resolution.agent_name or ""
            if hooks is None:
                async with turn_trace.span(f"step.{capability}", node=node.node_id):
                    if resolution.resolution == TaskResolution.VISION_ACTION:
                        return await orchestrator._acting(
                            capability, step, orchestrator._dispatch_to_vision(node.goal, step))
                    return await orchestrator._acting(
                        capability, step, orchestrator._dispatch_resolved(resolution, node.goal, step))
            parents = {int(k.split("-", 1)[1]): v
                       for k, v in (context.get("parent_results") or {}).items()
                       if str(k).startswith("node-")}
            index = int(node.node_id.split("-", 1)[1])
            async with turn_trace.span(f"step.{capability}", node=node.node_id):
                return await orchestrator._run_hooked(
                    hooks, index, step, parents,
                    lambda goal: orchestrator._acting(
                        capability, {**step, "goal": goal},
                        orchestrator._dispatch_resolved(resolution, goal, {**step, "goal": goal})))

        return _executor

    async def _execute_via_orchestrator(
        self,
        resolutions: List[StepResolution],
        plan_steps: List[Dict[str, Any]],
    ) -> List[StepResolution]:
        """Execute steps via MultiAgentOrchestrator for parallel scheduling."""
        try:
            from backend.neural_mesh.data_models import WorkflowTask, MessagePriority
        except ImportError:
            raise RuntimeError("Neural Mesh data_models not available")

        workflow_tasks = []
        for i, (resolution, step) in enumerate(zip(resolutions, plan_steps)):
            if resolution.resolution in (TaskResolution.UNRESOLVABLE, TaskResolution.DECLINED):
                continue
            task = WorkflowTask(
                task_id=f"step-{i}",
                name=step["goal"][:50],
                description=step["goal"],
                required_capability=resolution.capability_used or "general",
                input_data={"goal": step["goal"], **step},
                dependencies=[f"step-{j}" for j, dep in enumerate(step.get("dependencies", [])) if dep],
                timeout_seconds=120.0,
                priority=MessagePriority.HIGH,
                assigned_agent=resolution.agent_name,
            )
            workflow_tasks.append(task)

        if not workflow_tasks:
            return list(resolutions)

        from backend.neural_mesh.orchestration.multi_agent_orchestrator import ExecutionStrategy
        workflow_result = await self._orchestrator.execute_workflow(
            name=f"runtime_task_{int(time.time())}",
            tasks=workflow_tasks,
            strategy=ExecutionStrategy.HYBRID,
        )

        # Map results back to StepResolutions
        executed = []
        task_map = {t.task_id: t for t in workflow_result.tasks}
        for i, (resolution, step) in enumerate(zip(resolutions, plan_steps)):
            task = task_map.get(f"step-{i}")
            if task and task.status == "completed":
                _task_error = self._result_failure(task.result)
                executed.append(StepResolution(
                    step_goal=step["goal"],
                    resolution=resolution.resolution,
                    agent_name=task.assigned_agent or resolution.agent_name,
                    capability_used=resolution.capability_used,
                    synthesized=resolution.synthesized,
                    result=task.result,
                    error=_task_error,
                    elapsed_s=(task.completed_at - task.started_at).total_seconds() if task.completed_at and task.started_at else 0,
                ))
            elif task and task.error:
                executed.append(StepResolution(
                    step_goal=step["goal"],
                    resolution=resolution.resolution,
                    agent_name=resolution.agent_name,
                    capability_used=resolution.capability_used,
                    synthesized=resolution.synthesized,
                    error=task.error,
                ))
            else:
                executed.append(resolution)

        return executed

    async def _execute_single(
        self,
        resolution: StepResolution,
        step: Dict[str, Any],
        ctx: Dict[str, Any],
    ) -> StepResolution:
        """Execute a single step based on its resolution type."""
        start = time.monotonic()
        goal = step["goal"]

        try:
            if resolution.resolution == TaskResolution.EXISTING_AGENT:
                result = await self._dispatch_to_agent(resolution.agent_name, goal, step)
                return StepResolution(
                    step_goal=goal,
                    resolution=resolution.resolution,
                    agent_name=resolution.agent_name,
                    capability_used=resolution.capability_used,
                    synthesized=False,
                    result=result,
                    error=self._result_failure(result),
                    elapsed_s=time.monotonic() - start,
                )

            elif resolution.resolution == TaskResolution.GOVERNANCE_OP:
                result = await self._dispatch_to_governance(goal, step)
                return StepResolution(
                    step_goal=goal,
                    resolution=resolution.resolution,
                    agent_name="ouroboros_governance",
                    capability_used="code_generation",
                    synthesized=False,
                    result=result,
                    elapsed_s=time.monotonic() - start,
                )

            elif resolution.resolution == TaskResolution.EPHEMERAL_TOOL:
                result = await self._synthesize_and_execute(goal, step, ephemeral=True)
                return StepResolution(
                    step_goal=goal,
                    resolution=resolution.resolution,
                    agent_name="ephemeral_synthesized",
                    capability_used=resolution.capability_used,
                    synthesized=True,
                    result=result,
                    elapsed_s=time.monotonic() - start,
                )

            elif resolution.resolution == TaskResolution.PERSISTENT_PROPOSAL:
                result = await self._synthesize_and_execute(goal, step, ephemeral=False)
                return StepResolution(
                    step_goal=goal,
                    resolution=resolution.resolution,
                    agent_name="persistent_synthesized",
                    capability_used=resolution.capability_used,
                    synthesized=True,
                    result=result,
                    elapsed_s=time.monotonic() - start,
                )

            elif resolution.resolution == TaskResolution.DESKTOP_ACTION:
                result = await self._dispatch_desktop_route(resolution.agent_name or "", goal, step)
                return StepResolution(
                    step_goal=goal,
                    resolution=resolution.resolution,
                    agent_name=resolution.agent_name,
                    capability_used=resolution.capability_used,
                    synthesized=False,
                    result=result,
                    error=None if result.get("success") else result.get("result"),
                    elapsed_s=time.monotonic() - start,
                )

            elif resolution.resolution == TaskResolution.VISION_ACTION:
                # If the facade already executed (result is set), skip re-execution
                if resolution.result is not None:
                    return resolution

                result = await self._dispatch_to_vision(goal, step)
                # Check the success field — vision returns {success: bool, ...}
                vision_error = self._result_failure(result)
                return StepResolution(
                    step_goal=goal,
                    resolution=resolution.resolution,
                    agent_name="vision_action_loop",
                    capability_used="browser_navigation",
                    synthesized=False,
                    result=result,
                    error=vision_error,
                    elapsed_s=time.monotonic() - start,
                )

            else:
                return resolution  # UNRESOLVABLE — return as-is

        except Exception as exc:
            return StepResolution(
                step_goal=goal,
                resolution=resolution.resolution,
                agent_name=resolution.agent_name,
                capability_used=resolution.capability_used,
                synthesized=resolution.synthesized,
                error=str(exc),
                elapsed_s=time.monotonic() - start,
            )

    async def shutdown_agents(self) -> None:
        """Dispose of all live agent instances (called by supervisor on shutdown)."""
        for name, agent in self._live_agents.items():
            try:
                if hasattr(agent, "stop"):
                    await agent.stop()
                elif hasattr(agent, "close"):
                    await agent.close()
            except Exception as exc:
                logger.debug("[RuntimeTask] Agent %s cleanup failed: %s", name, exc)
        self._live_agents.clear()
        logger.info("[RuntimeTask] All live agents disposed (%d)", len(self._live_agents))

    async def _get_live_agent(self, agent_name: str) -> Any:
        """The agent, ready to work: the Neural Mesh's running instance when
        it has one, else one created from its binding AND initialised.

        An instance used to be created and dispatched to uninitialised: an
        agent builds what it works with in initialize() (the workspace agent
        its Google client and executor), so every request through here got
        "No execution method available".
        """
        if agent_name in self._live_agents:
            return self._live_agents[agent_name]

        try:
            from backend.neural_mesh.integration import get_neural_mesh_coordinator
            coordinator = get_neural_mesh_coordinator()
            running = coordinator.get_agent(agent_name) if coordinator is not None else None
        except Exception:  # noqa: BLE001 -- no mesh: the binding serves
            running = None
        if running is not None and getattr(running, "_initialized", True):
            self._live_agents[agent_name] = running
            return running

        from backend.core.agent_bindings import get_agent_bindings
        bindings = get_agent_bindings()
        binding = bindings.get(agent_name)
        if binding is None:
            return None

        try:
            instance = binding.instantiate()
            if callable(getattr(instance, "initialize", None)) and not getattr(instance, "_initialized", True):
                await instance.initialize()
            self._live_agents[agent_name] = instance
            logger.info("[RuntimeTask] Lazy-instantiated live agent: %s (%s.%s)",
                        agent_name, binding.module, binding.class_name)
            return instance
        except Exception as exc:
            logger.warning("[RuntimeTask] Failed to instantiate %s: %s", agent_name, exc)
            return None

    async def _dispatch_to_agent(
        self, agent_name: str, goal: str, step: Dict[str, Any],
    ) -> Any:
        """Dispatch a task to an existing Neural Mesh agent.

        Builds a TaskEnvelope from the structured step dict (populated by the
        intent classifier / planner).  Never scrapes goal strings for URLs.
        """
        from backend.core.agent_bindings import get_agent_bindings
        from backend.core.task_envelope import TaskEnvelope

        binding = get_agent_bindings().get(agent_name)
        if binding is not None:
            missing = binding.missing_requirements()
            if missing:
                # Not set up here: say what it needs (and list it among the
                # boot's missing extras) -- never a guess from elsewhere.
                from backend.core.optional_dependencies import note_missing
                for requirement in missing:
                    note_missing(requirement.split(".")[0], agent_name.replace("_", " "))
                return {"success": False,
                        "result": f"{agent_name.replace('_', ' ')} is not set up on this machine: "
                                  f"it needs {', '.join(missing)} installed"}

        payload, problems = self._agent_payload(agent_name, goal, step)
        if problems:
            # It does not fit what the agent declares it takes: nothing runs.
            return {"success": False, "error": "; ".join(
                p if isinstance(p, str) else str(p.get("problem", p)) for p in problems),
                "invalid_request": {"problems": problems}}

        # --- Primary: Get a live agent instance and call execute_task() ---
        live_agent = await self._get_live_agent(agent_name)
        if live_agent is not None and hasattr(live_agent, "execute_task"):
            logger.info("[RuntimeTask] Dispatching to live agent %s: %s", agent_name, goal[:80])
            return await live_agent.execute_task(payload)

        # --- Fallback: Registry entry with execute_task (live agent registered) ---
        if self._registry is not None:
            agent_info = await self._registry.get_agent(agent_name)
            if agent_info and hasattr(agent_info, "execute_task"):
                return await agent_info.execute_task(payload)

        # --- No fake success — propagate typed failure ---
        from backend.core.agent_bindings import get_agent_bindings
        has_binding = agent_name in get_agent_bindings()
        raise RuntimeError(
            f"Agent '{agent_name}' has no live instance and cannot be instantiated. "
            f"Binding exists: {has_binding}. Goal: {goal}"
        )

    def _agent_payload(self, agent_name: str, goal: str,
                       step: Dict[str, Any]) -> Tuple[Dict[str, Any], List[Any]]:
        """The payload *agent_name* gets for *step*, built from the contract of
        the action the step's capability names (``agent_bindings.resolve_action``),
        and why it cannot run ([] when it can).

        Agents switch on payload["action"], which the step never carried -- the
        Mind names a capability, often a label ("open_app") rather than an
        action -- so the action comes from the contract: the declared action of
        that name, the agent's entry (it takes the request in the user's
        words), or the only action it declares. The planner's ``args`` are the
        action's arguments. An agent that declares nothing gets its label as
        the action, as before contracts existed."""
        from backend.core.agent_bindings import get_agent_bindings, resolve_action
        from backend.core.task_envelope import TaskEnvelope

        payload = TaskEnvelope.from_step(step).to_dict()
        payload.pop("args", None)
        args = step.get("args") if isinstance(step.get("args"), dict) else None
        if args:
            payload.update(args)
        binding = get_agent_bindings().get(agent_name)
        if binding is None or payload.get("action"):
            return payload, []
        capability = self._named_capability(step)
        resolved = resolve_action(capability) if capability else None
        if resolved is None or resolved.binding is None or resolved.binding.agent_id != agent_name:
            if capability in {c.lower() for c in binding.capabilities}:
                payload["action"] = capability
            return payload, []
        if resolved.legacy:
            if capability in {c.lower() for c in binding.capabilities}:
                payload["action"] = capability
            return payload, []
        contract = resolved.contract
        if contract is None:
            return payload, [resolved.correction(capability)]
        payload["action"] = contract.name
        if getattr(contract, "entry", False):
            payload.setdefault("query", goal)
        return payload, contract.problems(payload, supplied=args)

    async def _dispatch_to_governance(self, goal: str, step: Dict[str, Any]) -> Any:
        """Route a code change request to Ouroboros governance pipeline."""
        if self._gls is None:
            return {"status": "error", "error": "Governance pipeline not available"}

        try:
            from backend.core.ouroboros.governance.op_context import OperationContext
            ctx = OperationContext.create(
                target_files=tuple(step.get("target_files", [])),
                description=goal,
                primary_repo="jarvis",
            )
            result = await self._gls.submit(ctx, trigger_source="runtime_task_orchestrator")
            return {"status": "submitted", "op_id": ctx.op_id, "result": str(result)}
        except Exception as exc:
            return {"status": "error", "error": str(exc)}

    async def _resolve_open_target(self, goal: str, step: Dict[str, Any]) -> Dict[str, Any]:
        """Ask J-Prime how this goal starts, and whether starting it finishes it.

        One agentic decision, no URL templates or app tables: what to open
        (a URL, an application, or a file/folder -- decided against the
        user's real folders, from the OS -- or nothing) and ``completes_goal`` -- e.g. a
        search is finished by opening its results page, while "play the first
        video" still needs the screen afterwards. Returns {} when the Mind is
        unavailable or answers unusably; the caller then opens nothing itself.
        """
        if self._prime is None:
            return {}
        from backend.core.desktop_open import (
            installed_browsers, looks_like_url, normalize_url, resolve_path,
        )
        from backend.core.host_platform import os_display_name, user_folders
        from backend.core.llm_json import parse_json_object

        fields = {k: step.get(k) for k in ("provider", "search_query", "target_app") if step.get(k)}
        folders = "\n".join(f"- {f}" for f in await asyncio.to_thread(user_folders))
        # Facts of this machine, so a request that names "a browser" or "my
        # documents" is decided against what really exists here.
        browsers = "\n".join(f"- {name}" + (" (the default)" if default else "")
                             for name, default in await installed_browsers())
        prompt = (
            f"Goal of a user at a {os_display_name()} computer: {goal}\n"
            f"Fields extracted from the request: {json.dumps(fields)}\n"
            f"The user's folders on this computer:\n{folders or '- (unknown)'}\n"
            f"The web browsers on this computer:\n{browsers or '- (unknown)'}\n\n"
            "The assistant opens URLs directly in the user's browser, opens files and "
            "folders, and launches installed applications. Decide what to open so the user "
            "LANDS ON THE RESULT, and whether opening it IS the whole goal. Respond ONLY with JSON:\n"
            '{"open": "url" | "path" | "app" | "none", "url": "https://...", '
            '"path": "absolute path of the file or folder", "app": "application name", '
            '"completes_goal": true | false, "remaining": "what the assistant itself must still do '
            'on screen after opening, as an instruction to itself; \\"\\" when nothing"}\n'
            "Decision rules:\n"
            "- A folder or a file of the user's (\"my documents\", \"the report on my desktop\"): "
            "open=path, built from the folders listed above -- never open a file manager app "
            "and navigate.\n"
            "- Web content (a search, a site, a video, a page): open=url with the most direct "
            "URL, e.g. the search-results page for the query. Never open a browser app and "
            "then type into it: the URL already does that.\n"
            "- open=app only when the goal is about an installed application itself "
            "(\"open Spotify\", \"launch Notepad\"), or names an app to use. When the "
            "application named is a web browser and the goal is web content, the content is "
            "still open=url: the URL opens in the browser named.\n"
            "- completes_goal=true when landing there is what the user asked for (a search "
            "shows its results). completes_goal=false only when something must still be "
            "clicked, typed or read on screen afterwards (\"play the first video\").\n"
            "- open=none when nothing needs to be opened.\n"
            "- remaining is work for the assistant, never a remark about what the user will do: "
            "it becomes the assistant's next goal on screen."
        )
        try:
            response = await asyncio.wait_for(
                self._prime.generate(
                    prompt=prompt,
                    system_prompt="You decide how a desktop assistant starts a task. Return only JSON.",
                    max_tokens=256,
                    temperature=0.0,
                ),
                timeout=float(os.getenv("JARVIS_OPEN_RESOLVE_TIMEOUT_S", "15")),
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("[RuntimeTask] open-target resolution failed: %s", exc)
            return {}

        decision = parse_json_object(getattr(response, "content", None)) or {}
        kind = str(decision.get("open") or "").lower()
        url = str(decision.get("url") or "").strip()
        app = str(decision.get("app") or "").strip()
        path = resolve_path(str(decision.get("path") or "")) if kind == "path" else None
        if kind == "url" and not looks_like_url(url):
            kind = "app" if app else "none"
        if kind == "path" and path is None:
            # Named a file or folder that is not there (nor anything like it).
            kind = "none"
        if kind == "app" and not app:
            kind = "none"
        resolved = {
            "open": kind if kind in ("url", "path", "app") else "none",
            "url": normalize_url(url) if kind == "url" else "",
            "path": str(path) if kind == "path" else "",
            "app": app if kind == "app" else "",
            "completes_goal": bool(decision.get("completes_goal")) and kind in ("url", "path", "app"),
            "remaining": str(decision.get("remaining") or "").strip(),
        }
        logger.info("[RuntimeTask] open decision for %r: %s", goal[:60], resolved)
        return resolved

    @staticmethod
    def _report_open(result: Any, opened: Any) -> Any:
        """Say what WAS done when the screen work after opening could not finish."""
        if opened is None or not getattr(opened, "ok", False) or not isinstance(result, dict):
            return result
        if result.get("success"):
            return result
        why = str(result.get("result") or result.get("error") or "").strip()
        result = dict(result)
        result["result"] = (
            f"{opened.describe()}, but I couldn't finish the rest on screen"
            + (f": {why}" if why else ".")
        )
        result["opened"] = opened.resolved
        return result

    # JARVIS's routes run by a handler of their own, by route name
    # (agent_bindings). "look" is here because a screen question can now be a
    # step of a chain; alone it is answered before the orchestrator.
    _DESKTOP_ROUTES = {
        "close": "_dispatch_to_close",
        "quit": "_dispatch_to_quit",
        "look": "_dispatch_to_look",
        "enroll_voice": "_dispatch_to_enroll_voice",
        "run_command": "_dispatch_to_run_command",
        "operate_app": "_dispatch_to_operate_app",
        "ghost_workspace": "_dispatch_to_ghost_workspace",
        "watch": "_dispatch_to_watch",
        "move_window": "_dispatch_to_move_window",
        "memory": "_dispatch_to_memory",
    }

    async def _dispatch_desktop_route(self, route: str, goal: str, step: Dict[str, Any]) -> Dict[str, Any]:
        handler = getattr(self, self._DESKTOP_ROUTES.get(route, ""), None)
        if handler is None:
            return {"success": False, "result": f"no desktop route {route!r}"}
        return await handler(goal, step)

    async def _resolve_close_target(
        self, goal: str, step: Dict[str, Any], windows: List[Tuple[str, str]],
    ) -> str:
        """Ask J-Prime which open program or window the goal means to close.

        Decided against what is actually open (program and window title, from
        the desktop), so "close the dogs search", "close that file" and
        "close firefox" each resolve to something real. "" when nothing open
        matches or the Mind is unavailable.
        """
        if self._prime is None or not windows:
            return ""
        from backend.core.llm_json import parse_json_object

        listing = "\n".join(f"- program: {program} | window: {title}" for program, title in windows)
        fields = {k: step.get(k) for k in ("target_app", "search_query") if step.get(k)}
        prompt = (
            f"Request: {goal}\nFields extracted from it: {json.dumps(fields)}\n\n"
            f"Open on the user's desktop right now, front-most first:\n{listing}\n\n"
            "What does the request ask to close? Respond ONLY with JSON:\n"
            '{"close": "a program name or a window title copied exactly from the list, or \"\""}\n'
            "- A program name closes all of that program's windows: use it when the request "
            "names an application.\n"
            "- A window title closes only that window: use it when the request names a "
            "document, file, folder, page or one particular window.\n"
            '- "" when nothing in the list is what the request names.'
        )
        try:
            response = await asyncio.wait_for(
                self._prime.generate(
                    prompt=prompt,
                    system_prompt="You decide what a desktop assistant closes. Return only JSON.",
                    max_tokens=128,
                    temperature=0.0,
                ),
                timeout=float(os.getenv("JARVIS_OPEN_RESOLVE_TIMEOUT_S", "15")),
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("[RuntimeTask] close-target resolution failed: %s", exc)
            return ""
        decision = parse_json_object(getattr(response, "content", None)) or {}
        target = str(decision.get("close") or "").strip()
        logger.info("[RuntimeTask] close decision for %r: %r", goal[:60], target)
        return target

    @agent_action(
        "look_at_screen",
        summary=("Look at the user's screen ONCE, now, and answer the question in the goal from what is "
                 "visible in that one look. It keeps nothing watching: it cannot tell the user later when "
                 "something appears, changes or finishes."),
        returns="success, result (the answer)",
        reflex=True,
    )
    async def _dispatch_to_look(self, goal: str, step: Dict[str, Any]) -> Dict[str, Any]:
        """Answer a question about the screen by looking at it."""
        from backend.vision.screen_question import answer_about_screen

        reply = await answer_about_screen(goal)
        return {"success": bool(reply.get("success")), "result": reply.get("response", "")}

    @agent_action(
        "run_command",
        summary=("Run a shell command on this Mac in the background and report its output -- facts "
                 "about this computer (hardware, GPU, macOS version, disks, battery, processes, network, "
                 "files) and anything a terminal command can look up. The user sees it run on the "
                 "JARVIS page; a read-only command runs at once, a destructive one waits for the "
                 "user's approval."),
        requires={"command": ("the command, as typed in a terminal (pipes, &&, ; and redirections "
                              "allowed; ~ and wildcards are expanded). Not allowed: $variables, "
                              "$(...) or backquotes, a background &, here-documents -- write values "
                              "out. It must finish on its own and not ask for input.")},
        returns="success, result (the command's output, or why it did not run), exit_code, ended",
        # A reflex only for a command the classifier calls read-only
        # (voice_two_brain.reflex_command_problem): anything else is planned.
        reflex=True,
        # What it would refuse, the planner is told when it plans.
        preflight=lambda values: _command_preflight(values.get("command")),
    )
    async def _dispatch_to_run_command(self, goal: str, step: Dict[str, Any]) -> Dict[str, Any]:
        """Run the step's command headless; the page shows it as it runs."""
        from backend.core.headless_command import publish_to_page, run_command

        args = step.get("args") if isinstance(step.get("args"), dict) else {}
        command = str(args.get("command") or step.get("command") or "").strip()
        if not command:
            return {"success": False, "error": "no command was given to run",
                    "result": "I wasn't given a command to run."}
        outcome = await run_command(command, goal=goal, on_event=publish_to_page)
        return outcome.as_result()

    @agent_action(
        "operate_app",
        summary=("Work INSIDE an installed macOS application through its own controls -- its "
                 "buttons, fields, lists and menus, read by name through Accessibility and acted on "
                 "directly: about a second a step, nothing guessed from a screenshot. For anything "
                 "done inside an app (write a note, fill a form, pick a menu item, press a button) -- "
                 "a page in Google Chrome too (its links, buttons and fields: play a video, click a "
                 "result). "
                 "Send a message here too: the plan is checked first, and a message to someone the user "
                 "did not name, or anything that deletes or buys, waits for their approval."),
        requires={"app_name": "the installed application to work in",
                  "goal": "what to do inside it, in plain words"},
        # Never a consent argument: whether a window of the user's may move is
        # the USER's to say (ghost_task: their own words, or their answer).
        optional={"background": {"type": "boolean",
                                 "description": "true to work on JARVIS's own display out of the user's sight"}},
        returns=("success, result (what was done, or why not), app, ended (done | failed | refused | "
                 "declined | no_controls | needs_sight | needs_plan | asked | limit), steps; ended=no_controls "
                 "means the app shows no readable controls, and ended=needs_sight that what is needed is not "
                 "among them: interact_with_app works in it by sight; ended=needs_plan: the goal needs "
                 "another app or capability -- plan that, what was done here is kept; ended=asked: the "
                 "result is a question for the user"),
        confirms={"app_name": "app"},
        names={"app_name": "app"},
        # The instruction is the user's: a number in it is theirs, or asked about.
        quantities=("goal",),
    )
    async def _dispatch_to_operate_app(self, goal: str, step: Dict[str, Any]) -> Dict[str, Any]:
        """Carry out the goal inside the app through its controls (backend.core.app_hands)."""
        from backend.core.app_hands import operate

        args = step.get("args") if isinstance(step.get("args"), dict) else {}
        app = str(args.get("app_name") or step.get("target_app") or "").strip()
        wanted = str(args.get("goal") or goal or "").strip()
        if args.get("background"):
            from backend.core import ghost_task
            # The step's own id: its consent record, if it asks, is for THIS step.
            # (the deep brain's plan entries carry it as step_id; a resume re-runs the same id)
            sid = str(step.get("step_id") or step.get("id") or "") or None
            outcome = await ghost_task.run_in_background(app, wanted, step_id=sid)
            return outcome.as_result()
        outcome = await operate(app, wanted)
        return outcome.as_result()

    @agent_action(
        "show_me",
        summary=("Bring a window JARVIS worked in on its OWN display (in the background) back to the user's "
                 "screen: resized in proportion to their screen, focused, with its dialogs, and no longer "
                 "JARVIS's. For \"show me\", \"bring it back\", \"let me see it\" after background work -- "
                 "never a Space switch, which leaves the window JARVIS's. Without an app it brings back what "
                 "JARVIS finished last."),
        optional={"app_name": "the app whose window to bring back (omit: the one JARVIS finished last)"},
        returns="success, result (what came back, and what JARVIS did in it), app, ended (shown | failed)",
        confirms={"app_name": "app"},
        names={"app_name": "app"},
    )
    async def _dispatch_to_ghost_workspace(self, goal: str, step: Dict[str, Any]) -> Dict[str, Any]:
        """JARVIS's own display toward the user (backend.core.ghost_task)."""
        from backend.core import ghost_task

        args = step.get("args") if isinstance(step.get("args"), dict) else {}
        app = str(args.get("app_name") or step.get("target_app") or "").strip() or None
        outcome = await ghost_task.show_me(app)
        return outcome.as_result()

    @agent_action(
        "watch_and_alert",
        summary=("Watch an app's window on JARVIS's OWN display until it shows what the user asked to be "
                 "told about, then tell them. The window is moved to JARVIS's display to be watched -- naming "
                 "the app is the consent -- and is never watched on the user's screens. It starts at once; "
                 "the watch reports what it saw, or that the time ran out."),
        requires={"app_name": "the app whose window to watch",
                  "watch_for": "what to watch for in it: the text, or the change, to see"},
        optional={"all_windows": {"type": "boolean", "description": "true: watch every window of the app"},
                  "max_seconds": {"type": "number",
                                  "description": "how long to watch, in seconds (omit: the watch policy's limit, "
                                                 "which is also the most any watch runs)"}},
        returns=("success, result (that the watch began and for how long, or why it did not), app, "
                 f"ended ({' | '.join(ghost_watch.BEGUN)}), max_seconds"),
        names={"app_name": "app"},
        continues=True,
    )
    async def _dispatch_to_watch(self, goal: str, step: Dict[str, Any]) -> Dict[str, Any]:
        """A watch on JARVIS's own display (``ghost_watch.begin``: it owns the
        limit, the display and the outcome; this only reads the step)."""
        args = step.get("args") if isinstance(step.get("args"), dict) else {}
        app = str(args.get("app_name") or step.get("target_app") or "").strip()
        begun = await ghost_watch.begin(app, str(args.get("watch_for") or "").strip(),
                                        all_windows=args.get("all_windows") is True,
                                        max_s=args.get("max_seconds"))
        return {"success": begun.ok, "result": begun.said, "app": app, "ended": begun.ended,
                "max_seconds": begun.max_s}

    @agent_action(
        "move_window",
        summary=("Move an app's window to another display: one of the user's screens (by the display's name "
                 "as their displays are listed), or JARVIS's OWN display, out of the user's sight, where JARVIS "
                 "works without taking their screen (it comes back with show_me). Resized in proportion to the "
                 "display it goes to, its dialogs with it, and confirmed where it ends. Moving, placing or "
                 "sending a window to a screen or display is this, never a shell command or a script."),
        requires={"app_name": "the app whose window to move"},
        optional={"display": "the user's display to move it to, by its name as their displays are listed",
                  "jarvis_display": {"type": "boolean",
                                     "description": "true: move it to JARVIS's own display, out of the user's sight"},
                  "window": "which of the app's windows, by its title (omit: the one the app works in)"},
        one_of=("display", "jarvis_display"),
        returns="success, result (where the window is now), app, ended (placed | already | refused | failed)",
        confirms={"app_name": "app"},
        names={"app_name": "app", "window": "window"},
    )
    async def _dispatch_to_move_window(self, goal: str, step: Dict[str, Any]) -> Dict[str, Any]:
        """A window to another display (backend.core.ghost_placement.to_display)."""
        from backend.core import ghost_placement

        args = step.get("args") if isinstance(step.get("args"), dict) else {}
        app = str(args.get("app_name") or step.get("target_app") or "").strip()
        if not app:
            return {"success": False, "result": "say which app's window to move", "ended": ghost_placement.REFUSED}
        placed = await ghost_placement.to_display(app, display=str(args.get("display") or "").strip() or None,
                                                  jarvis=args.get("jarvis_display") is True,
                                                  window=str(args.get("window") or "").strip() or None)
        return {"success": placed.ok, "result": placed.summary, "app": placed.app, "ended": placed.ended,
                **({"window_id": placed.window_id} if placed.window_id is not None else {})}

    @agent_action(
        "remember_fact",
        summary=("Remember something the user wants JARVIS to keep -- about them, their people, their "
                 "preferences, anything -- across sessions, on this Mac only, until they ask to forget "
                 "it. When it corrects or updates something remembered earlier, name that in replaces."),
        requires={"fact": "what to remember, as a self-contained statement in the user's terms"},
        optional={"replaces": "an earlier fact this one corrects or updates, in its words"},
        returns="success, result, remembered, replaced (the earlier fact it superseded, if any)",
        reflex=True,
    )
    @agent_action(
        "recall_memory",
        summary=("Look up what JARVIS remembers: facts the user asked it to keep, earlier "
                 "conversations (what was asked, done and said), and what the user was doing on "
                 "this Mac (which app and window, when), by meaning and by words -- optionally "
                 "within a time span (\"what was I working on at 3\": that hour as since/until)."),
        requires={"query": "what to look for, in plain words"},
        optional={"since": "ISO date or date-time: only from then on (local time)",
                  "until": "ISO date or date-time: only before then (local time)"},
        returns=("success, result (what was found, newest first), memories [{kind (fact | turn | "
                 "activity), when, text}]"),
        reflex=True,
    )
    @agent_action(
        "forget_fact",
        summary="Forget a fact the user had asked JARVIS to remember.",
        requires={"fact": "the fact to forget, in plain words"},
        returns="success, result, forgotten (the fact's words as they were kept)",
        reflex=True,
    )
    async def _dispatch_to_memory(self, goal: str, step: Dict[str, Any]) -> Dict[str, Any]:
        """Remember, recall or forget (backend.core.voice_memory) -- by the
        step's action."""
        from backend.core.voice_memory import get_voice_memory, parse_when

        memory = get_voice_memory()
        action = self._named_capability(step)
        args = step.get("args") if isinstance(step.get("args"), dict) else {}
        if action == "remember_fact":
            kept = await memory.remember(str(args.get("fact") or ""), replaces=str(args.get("replaces") or ""))
            if kept.get("refused") == "secret":
                return {"success": False, "refused": "secret",
                        "result": "I don't keep passwords, codes or card numbers, so I have not remembered that."}
            if not kept.get("remembered"):
                return {"success": False, "result": "There was nothing I could keep in that."}
            said = f"I'll remember that {kept['remembered']}"
            if kept.get("replaced"):
                said += f" (instead of: {kept['replaced']})"
            return {"success": True, "result": said, **kept}
        if action == "forget_fact":
            gone = await memory.forget(str(args.get("fact") or ""))
            if not gone:
                return {"success": False, "result": "I don't have anything like that to forget.",
                        "forgotten": ""}
            return {"success": True, "result": f"Forgotten: {gone}", "forgotten": gone}
        if action == "recall_memory":
            from backend.core.voice_memory import ACTIVITY, FACT, TURN
            found = await memory.recall(str(args.get("query") or goal or ""), kinds=(FACT, TURN, ACTIVITY),
                                        since=parse_when(args.get("since")), until=parse_when(args.get("until")))
            if not found:
                return {"success": True, "result": "I don't remember anything about that.", "memories": []}
            ordered = sorted(found, key=lambda m: -m.at)
            return {"success": True, "result": "\n".join(f"{m.when()}: {m.text}" for m in ordered),
                    "memories": [m.as_dict() for m in ordered]}
        return {"success": False, "result": f"no memory action {action!r}"}

    @agent_action(
        "power_status",
        summary=("Whether JARVIS is keeping this Mac awake right now, and why: the power it runs on (mains "
                 "or battery and its charge, Low Power Mode, heat), what holds it awake, and whether JARVIS "
                 "stopped for safety -- read from the live state, never from memory. For \"are you keeping "
                 "my Mac awake?\" and the like."),
        returns=("success, result (the answer, in words), awake, display_awake, yielded (why JARVIS let go "
                 "for safety, or empty), holders, power"),
        reflex=True,
    )
    async def _dispatch_to_power_status(self, goal: str, step: Dict[str, Any]) -> Dict[str, Any]:
        """The power registry's own answer (backend.core.power_leases)."""
        from backend.core import power_leases

        registry = power_leases.get()
        answer = await asyncio.to_thread(registry.answer)        # it reads the other processes' state files
        state = registry.state()
        if state is None:
            return {"success": True, "result": answer, "awake": False}
        return {"success": True, "result": answer, "awake": state.system_awake,
                "display_awake": state.display_awake, "yielded": state.yielded, "holders": list(state.holders),
                "power": state.reading.said()}

    async def _dispatch_to_enroll_voice(self, goal: str, step: Dict[str, Any]) -> Dict[str, Any]:
        """Start learning the voice of the user who asked (backend.voice.voiceprint_enrollment)."""
        from backend.core.command_identity import command_utterance
        from backend.voice.voiceprint_enrollment import get_enrollment_desk

        utterance = command_utterance.get()
        reply = await get_enrollment_desk().begin(utterance.client if utterance else None)
        return {"success": not reply.done, "result": reply.text, "addressed_to_user": True}

    @agent_action(
        "close_for_user",
        summary=("Close the window the goal names, or every window of the app it names (decided against "
                 "what is open). On a Mac the app keeps running: to end an app, use quit_for_user."),
        returns=("success, result (what was done, as verified), closed (windows that went), still_open, "
                 "asking (windows asking whether to save, left for the user), running (apps still running)"),
    )
    async def _dispatch_to_close(self, goal: str, step: Dict[str, Any]) -> Dict[str, Any]:
        """Close what the goal names, gracefully (backend.core.desktop_close)."""
        from backend.core.desktop_close import close_target

        return await self._close_or_quit(goal, step, close_target, programs_only=False)

    @agent_action(
        "quit_for_user",
        summary=("Quit the application the goal names -- only when the user asks to QUIT it (or to close "
                 "the application itself, not a window of it)."),
        returns="success, result (what was done, as verified), quit (the apps that are no longer running), "
                "still_open",
    )
    async def _dispatch_to_quit(self, goal: str, step: Dict[str, Any]) -> Dict[str, Any]:
        """Quit the app the goal names, gracefully (backend.core.desktop_close)."""
        from backend.core.desktop_close import quit_target

        return await self._close_or_quit(goal, step, quit_target, programs_only=True)

    async def _close_or_quit(self, goal: str, step: Dict[str, Any], act: Any, *,
                             programs_only: bool) -> Dict[str, Any]:
        """Resolve what is open that the goal names, then close or quit it;
        the result is the verified receipt (``CloseOutcome``), never the goal."""
        from backend.core.desktop_close import open_windows

        windows = await open_windows()
        if programs_only:
            # A quit names an app: its windows are not choices.
            windows = list(dict.fromkeys((program, "") for program, _title in windows if program))
        target = await self._resolve_close_target(goal, step, windows)
        if not target and not windows:
            # Platforms without a window listing: the request's own words.
            target = step.get("target_app") or ""
        if not target:
            return {"success": False,
                    "result": f"nothing open matches what you asked me to {'quit' if programs_only else 'close'}"}
        # The resolver chose what is open; the user's words must have named
        # it, or chosen it by meaning ("that file"): one that only sounds like
        # what they said ("sporty fly" -> Spotify) is asked about, not closed
        # (backend.core.spoken_names).
        from backend.core import spoken_names
        asked = spoken_names.unsaid(target)
        if asked:
            return {"success": False, "result": asked, "addressed_to_user": True, "closed": [],
                    "still_open": [target]}
        outcome = await act(target)
        logger.info("[RuntimeTask] %s (method=%s)", outcome.describe(), outcome.method)
        result = {
            "success": outcome.ok,
            "result": outcome.describe(),
            "closed": list(outcome.closed),
            "still_open": list(outcome.still_open),
            "asking": list(outcome.asking),
            "running": list(outcome.running),
        }
        if outcome.quit:
            result["quit"] = list(outcome.closed)
        return result

    @agent_action(
        "open_for_user",
        summary=("Open something on the user's screen, at once: an installed application, a "
                 "web page (in the browser named, else the preferred one), or a file or folder. "
                 "A web search is ONE open: its results page (the search engine's results "
                 "address with the query in it) as url, in the browser named."),
        optional={
            "target_app": "the application to open -- or, with url, the browser to show it in",
            "url": ("the web page to open, a full https:// address -- for a search, the "
                    "results page's address with the query in it"),
            "path": "the file or folder to open (~ for the user's home)",
        },
        one_of=("target_app", "url", "path"),
        returns=("success, result, opened_kind (app | url | path), opened_app (the application "
                 "now showing it), opened_url, opened_path"),
        confirms={"target_app": "opened_app", "url": "opened_url", "path": "opened_path"},
        names={"target_app": "app", "path": "file"},
        reflex=True,
    )
    async def _dispatch_to_vision(self, goal: str, step: Dict[str, Any]) -> Any:
        """Route a browser/UI task: open what it starts with, then the vision loop.
        Every result carries what was opened (``_open_evidence``): the facts its
        postcondition is judged on."""
        opened_box: List[Any] = []
        result = await self._open_then_see(goal, step, opened_box)
        result = self._with_open_evidence(result, opened_box[0] if opened_box else None)
        if (isinstance(result, dict) and result.get("success") is True and opened_box
                and getattr(opened_box[0], "ok", False) and self._planned_open(step).get("completes_goal")
                and isinstance(result.get("result"), str)):
            # One native step that was the whole of what was asked (open this,
            # bring that forward): its own words are for the user as they are
            # (step_speech decides whether they are SAFE to say).
            from backend.core import step_speech
            step_speech.attach(result, result["result"], is_user_ready=True)
        return result

    @staticmethod
    def _with_open_evidence(result: Any, opened: Any) -> Any:
        """*result* with which kind of thing was opened and which application
        shows it -- "Opened https://www.apple.com/safari/ in Google Chrome" is
        opened_kind=url, opened_app="Google Chrome", never the app Safari."""
        if opened is None or not getattr(opened, "ok", False) or not isinstance(result, dict):
            return result
        kind = getattr(opened, "kind", "")
        shown_in = getattr(opened, "app", "") or (
            (getattr(opened, "resolved", "") or getattr(opened, "target", "")) if kind == "app" else "")
        evidence = {"opened_kind": kind, "opened_app": shown_in}
        if kind == "url":
            evidence["opened_url"] = getattr(opened, "target", "")
        elif kind == "path":
            evidence["opened_path"] = getattr(opened, "resolved", "") or getattr(opened, "target", "")
        return {**evidence, **result}

    @staticmethod
    def _planned_open(step: Dict[str, Any]) -> Dict[str, Any]:
        """The open a planner's contract arguments name (``step["args"]``):
        exactly that, and nothing more on screen -- further work is a step of
        its own. {} when the step carries no such arguments."""
        args = step.get("args")
        if not isinstance(args, dict):
            return {}
        if str(args.get("url") or "").strip():
            # With a url, target_app is the browser to show it in (the
            # contract's own words) -- carried with the decision. Read only
            # from the step's top level, it was never there: "open Safari and
            # search for dogs" opened in Google Chrome, twice (2026-11-13).
            return {"open": "url", "url": str(args["url"]).strip(), "completes_goal": True,
                    "browser": str(args.get("target_app") or "").strip()}
        if str(args.get("path") or "").strip():
            return {"open": "path", "path": str(args["path"]).strip(), "completes_goal": True}
        if str(args.get("target_app") or "").strip():
            return {"open": "app", "app": str(args["target_app"]).strip(), "completes_goal": True}
        return {}

    async def _open_then_see(self, goal: str, step: Dict[str, Any], opened_box: List[Any]) -> Any:
        """Route a browser/UI task: open what it starts with, then the vision loop.

        Phase 0 opens through backend.core.desktop_open (every OS) whatever
        J-Prime decided the goal starts with. When opening IS the goal (a
        search answered by its results page) the task ends there, with no
        screen work. Otherwise the vision loop continues from the opened
        state; if it cannot, the reply still says what was opened.
        """
        from backend.core.desktop_open import (
            open_app, open_path, open_url, preferred_browser, resolve_path,
        )

        planned = self._planned_open(step)
        if planned:
            decision: Dict[str, Any] = planned
            if planned["open"] == "path":
                found = resolve_path(planned["path"])
                decision = {**planned, "path": str(found) if found else planned["path"]}
        elif step.get("url"):
            decision = {"open": "url", "url": step["url"], "completes_goal": False}
        else:
            decision = await self._resolve_open_target(goal, step)
        if not decision and step.get("target_app"):
            # The Mind is unreachable: the classifier's own extraction still names the app.
            decision = {"open": "app", "app": step["target_app"], "completes_goal": False}

        opened = None
        if decision.get("open") == "url":
            # In the browser the user named ("... on firefox"), else the
            # preferred one. open_url resolves the name against the browsers
            # the OS has registered and falls back to the default when the
            # named app is not a browser. The named app used to be dropped:
            # every URL opened in the default browser.
            opened = await open_url(
                decision["url"],
                browser=decision.get("browser") or step.get("target_app") or preferred_browser(),
            )
        elif decision.get("open") == "path":
            opened = await open_path(decision["path"])
        elif decision.get("open") == "app":
            opened = await open_app(decision["app"])
        if opened is not None:
            opened_box.append(opened)
            logger.info("[RuntimeTask] %s (method=%s)", opened.describe(), opened.method)
        if opened is not None and not opened.ok:
            # The launch itself failed: the opener's own answer is the outcome,
            # at once. Screen work from here starts on a screen without the
            # thing the task starts with -- 2026-11-13 10:27, a failed open of
            # WhatsApp became JARVIS-CU then the Lean Vision Loop, clicking for
            # 120 s. Work inside an app that IS open is interact_with_app, a
            # step the planner chooses.
            return {
                "success": False,
                "error": opened.error or "it could not be opened",
                "result": opened.describe(),
                "stop_reason": StopReason.OPEN_FAILED.value,
            }

        if opened is not None and opened.ok and decision.get("completes_goal"):
            # Satisfied only on evidence: a launch that returned 0 with no
            # window to show for it was reported "Firefox is now open and
            # ready" (2026-10-14 12:24, the window never came).
            return {
                "success": opened.evidenced,
                "result": opened.describe(),
                "stop_reason": (StopReason.GOAL_SATISFIED if opened.evidenced
                                else StopReason.ERROR).value,
                "opened": opened.resolved,
                # What it is ready for, as typed fields: the step that comes
                # next is decided on these, not on the sentence above.
                **opened.handoff(),
            }
        if opened is not None and opened.ok:
            if opened.in_front is False:
                # Everything below clicks and types into the foreground window;
                # with the opened one not in front that is whatever the user
                # had there (once, the terminal received a typed search).
                return self._report_open({
                    "success": False,
                    "result": "it did not come to the front, so I did not act on the screen",
                    "stop_reason": StopReason.ERROR.value,
                }, opened)
            if opened.in_front is None:
                # Not observable on this platform: let the window paint.
                await asyncio.sleep(float(os.getenv("JARVIS_OPEN_SETTLE_S", "2.0")))
            # The eyes continue from where opening left off, told what is in front.
            remaining = str(decision.get("remaining") or "").strip()
            goal = remaining or goal
            if opened.window:
                goal = f'{goal} (the window in front is "{opened.window}", opened for this)'

        # Phase 1: the vision loop -- the ONE loop that acts on the screen for a
        # task (backend/vision/lean_loop.py). JARVIS-CU ran first here and, when
        # it fell short, the whole goal was started again in this loop, which
        # could do what JARVIS-CU had already done a second time.
        # Try BOTH import paths — unified_supervisor may use either root
        lean_enabled = os.getenv("VISION_LEAN_ENABLED", "true").lower() in ("true", "1", "yes")
        if lean_enabled:
            # The screen's frames, in process: the capture pipeline the loop
            # reads first (ScreenCaptureKit into shared memory, with this
            # process's Screen Recording grant). Started on the first task,
            # and only when the loop will run; idempotent.
            try:
                from backend.vision.vision_activator import VisionActivator
                if not await VisionActivator.get_instance().ensure_vision():
                    logger.warning("[RuntimeTask] the capture pipeline did not start: the loop captures its own way")
            except Exception as vis_exc:  # noqa: BLE001 -- the loop has other capture tiers
                logger.warning("[RuntimeTask] the capture pipeline could not start: %s", vis_exc)
            _LeanVisionLoop = None
            for _import_path in ("backend.vision.lean_loop", "vision.lean_loop"):
                try:
                    import importlib
                    _mod = importlib.import_module(_import_path)
                    _LeanVisionLoop = _mod.LeanVisionLoop
                    logger.info("[RuntimeTask] Lean loop imported from: %s", _import_path)
                    break
                except ImportError:
                    continue

            if _LeanVisionLoop is not None:
                try:
                    lean = _LeanVisionLoop.get_instance()
                    logger.info("[RuntimeTask] === LEAN VISION LOOP START === goal: %s", goal[:80])
                    result = await lean.run(goal)
                    logger.info("[RuntimeTask] === LEAN VISION LOOP END === success=%s turns=%s",
                               result.get("success"), result.get("turns"))
                    return self._report_open(result, opened)
                except Exception as lean_exc:
                    logger.error("[RuntimeTask] LEAN VISION LOOP CRASHED: %s", lean_exc, exc_info=True)
            else:
                logger.error(
                    "[RuntimeTask] LEAN VISION LOOP IMPORT FAILED — tried both "
                    "'backend.vision.lean_loop' and 'vision.lean_loop'. "
                    "File missing or dependency error."
                )

        # No false success: if the lean loop could not run, vision is broken,
        # and that is what is said. (A "legacy" realtime VisionActionLoop was
        # asked for here; nothing ever started it, so this branch only ever
        # reached the refusal below -- and the loop is gone.)
        logger.error(
            "[RuntimeTask] VISION UNAVAILABLE — %s, but cannot perform screen "
            "actions: the lean vision loop failed.",
            opened.describe() if opened is not None else "nothing was opened",
        )
        return self._report_open({
            "success": False,
            "result": "my vision system isn't working, so I can't see or interact with the screen right now",
            "stop_reason": StopReason.ERROR.value,
        }, opened)

    async def _synthesize_and_execute(
        self, goal: str, step: Dict[str, Any], ephemeral: bool,
    ) -> Any:
        """Synthesize a new tool via J-Prime and execute it.

        If ephemeral=True, the tool is discarded after execution.
        If ephemeral=False, an ArchitecturalProposal is created.
        """
        if self._prime is None:
            return {"status": "error", "error": "PrimeClient not available for synthesis"}

        # Ask J-Prime to generate a one-shot tool
        # v305.0: Strengthened prompt to prefer browser/app automation over HTTP fetch.
        # J-Prime was generating aiohttp.get() for "search X on youtube/wikipedia"
        # instead of opening the browser — the user expects to SEE the page, not
        # receive raw HTML in a dict.
        from backend.core.host_platform import os_display_name

        prompt = (
            f"Generate a Python async function that accomplishes this goal:\n"
            f"Goal: {goal}\n\n"
            f"CRITICAL RULES:\n"
            f"- Single async function: async def execute(context: dict) -> dict\n"
            f"- The function MUST accept exactly one argument: context (a dict)\n"
            f"- Returns a dict with 'success' (bool) and 'result' (str) keys\n"
            f"- This runs on {os_display_name()} for a DESKTOP AI assistant with a screen\n"
            f"- For ANY task involving websites, search, or browsing:\n"
            f"  USE webbrowser.open(url) to open the URL in the user's browser\n"
            f"  The user wants to SEE the page, NOT receive raw HTML\n"
            f"  NEVER use aiohttp/requests/urllib to fetch web pages — open them in the browser\n"
            f"- For app tasks: launch the application the way {os_display_name()} does\n"
            f"- For web search: build the site's search-results URL and open it\n"
            f"- Available imports: subprocess, webbrowser, os, json, re, urllib, asyncio\n"
            f"- Output ONLY the function code, no markdown, no explanation\n"
        )

        try:
            response = await self._prime.generate(
                prompt=prompt,
                system_prompt=(
                    f"You are a code generator for a {os_display_name()} desktop AI assistant. "
                    "Generate ONLY a single Python async function. No markdown fences. "
                    "No explanation. Just the raw Python code starting with 'async def execute(context: dict) -> dict:'"
                ),
                max_tokens=2048,
                temperature=0.3,
                model_name=None,
                task_profile=None,
            )
            logger.info(
                "[RuntimeTask] J-Prime synthesized %s tool for: %s (%d tokens)",
                "ephemeral" if ephemeral else "persistent",
                goal[:50],
                response.tokens_used,
            )

            # Pillar 7: Full observability — persist and display synthesized code
            _code = response.content
            _code_hash = hashlib.sha256(_code.encode()).hexdigest()[:16]
            try:
                # Persist to disk so the developer can inspect what the AI wrote
                _synth_dir = Path(str(_state_dirs().data_dir / 'ouroboros/synthesized_tools'))
                _synth_dir.mkdir(parents=True, exist_ok=True)
                _synth_file = _synth_dir / f"{_code_hash}_{goal.replace(' ', '_')[:30]}.py"
                _synth_file.write_text(
                    f"# Synthesized by J-Prime for: {goal}\n"
                    f"# Hash: {_code_hash}\n"
                    f"# Ephemeral: {ephemeral}\n"
                    f"# Timestamp: {time.strftime('%Y-%m-%d %H:%M:%S')}\n\n"
                    f"{_code}\n"
                )
                logger.warning(
                    "\n"
                    "╔══════════════════════════════════════════════════════╗\n"
                    "║  🧬 EPHEMERAL TOOL SYNTHESIZED                     ║\n"
                    "╠══════════════════════════════════════════════════════╣\n"
                    "║  Goal: %-45s ║\n"
                    "║  Hash: %-45s ║\n"
                    "║  File: %-45s ║\n"
                    "╠══════════════════════════════════════════════════════╣\n"
                    "%s\n"
                    "╚══════════════════════════════════════════════════════╝",
                    goal[:45], _code_hash,
                    str(_synth_file.name)[:45],
                    _code[:500],
                )
            except Exception as _persist_exc:
                logger.debug("[RuntimeTask] Failed to persist synthesized code: %s", _persist_exc)

            # Execute the synthesized code in the SandboxedExecutor blast chamber
            from backend.core.topology.sandboxed_executor import SandboxedExecutor
            executor = SandboxedExecutor(
                reactor_client=None,  # ReactorCoreClient injected when available
                telemetry_bus=self._bus,
            )
            exec_result = await executor.execute(
                code=response.content,
                goal=goal,
                context=step,
                ephemeral=ephemeral,
            )

            logger.info(
                "[RuntimeTask] Execution result: %s (mode=%s, %.1fs)",
                exec_result.outcome.value,
                exec_result.mode.value,
                exec_result.elapsed_seconds,
            )

            return {
                "status": exec_result.outcome.value,
                "ephemeral": ephemeral,
                "goal": goal,
                "return_value": exec_result.return_value,
                "stdout": exec_result.stdout[:500] if exec_result.stdout else "",
                "code_hash": exec_result.code_hash,
                "execution_mode": exec_result.mode.value,
                "error": exec_result.error_message,
            }
        except Exception as exc:
            return {"status": "error", "error": f"Synthesis failed: {exc}"}

    @staticmethod
    def _extract_url(goal: str) -> str:
        """Extract a URL from a goal string, or construct a search URL."""
        import re
        from urllib.parse import quote_plus

        url_match = re.search(r'https?://\S+', goal)
        if url_match:
            return url_match.group(0)

        goal_lower = goal.lower()

        # YouTube search — extract the search term from the goal
        if "youtube" in goal_lower:
            # Remove common command prefixes to isolate the search query
            search_term = re.sub(
                r"^(search|find|look up|browse|go to|open|play)\s+",
                "", goal_lower,
            )
            search_term = re.sub(
                r"\b(on|for|in|at|from)\s+(youtube|yt)\b",
                "", search_term,
            )
            search_term = re.sub(r"\byoutube\b", "", search_term).strip()
            if search_term:
                return f"https://www.youtube.com/results?search_query={quote_plus(search_term)}"
            return "https://www.youtube.com"

        if "google" in goal_lower:
            search_term = re.sub(
                r"^(search|find|look up|browse)\s+",
                "", goal_lower,
            )
            search_term = re.sub(
                r"\b(on|for|in|at|from)\s+google\b",
                "", search_term,
            )
            search_term = re.sub(r"\bgoogle\b", "", search_term).strip()
            if search_term:
                return f"https://www.google.com/search?q={quote_plus(search_term)}"
            return "https://www.google.com"

        return ""

    # -----------------------------------------------------------------------
    # Step 4: Memory & Summary
    # -----------------------------------------------------------------------

    async def _record_outcome(
        self, task_id: str, query: str, steps: List[StepResolution],
    ) -> None:
        """Record the task outcome in consciousness memory."""
        if self._consciousness is None:
            return
        try:
            success = all(s.error is None for s in steps)
            agents_used = [s.agent_name for s in steps if s.agent_name]
            await self._consciousness.record_operation_outcome(
                op_id=task_id,
                files_changed=agents_used,
                success=success,
                failure_reason=next((s.error for s in steps if s.error), None),
            )
        except Exception:
            pass

    @staticmethod
    def _result_failure(result: Any) -> Optional[str]:
        """What went wrong, when a step's result says it did not work; None
        when it worked.

        A result dict fails by ``success: False`` or -- the agents' own
        convention -- by carrying an ``error`` without a ``success: True``.
        The latter read as success: the workspace agent's "Google Workspace
        email is not connected" became "Done." The message keeps what the
        agent says the user can do about it (``action_required``).
        """
        if not isinstance(result, dict):
            return None
        failed = result.get("success") is False or (
            bool(result.get("error")) and result.get("success") is not True)
        if not failed:
            return None
        message = str(result.get("error") or result.get("result") or "").strip() or "Action failed"
        action = str(result.get("action_required") or "").strip()
        return f"{message} ({action})" if action else message

    @staticmethod
    def _postcondition_failure(step: Dict[str, Any], result: Any) -> str:
        """Why *result* did not do what *step* asked, by its action's declared
        postcondition (``ActionContract.unmet``); "" when it did, or when the
        action declares nothing to confirm. ``success: true`` from a handler
        that opened something else is not done."""
        from backend.core.agent_bindings import resolve_action

        capability = RuntimeTaskOrchestrator._named_capability(step)
        contract = resolve_action(capability).contract if capability else None
        if contract is None:
            return ""
        values = dict(step)
        values.update(step.get("args") or {})
        return contract.unmet(values, result)

    @staticmethod
    def _user_reason(step: StepResolution) -> str:
        """What to tell the user about a failed step.

        The agent's own report when its result said what went wrong (it is
        written for the user: "I could not see the screen ..."). Otherwise
        what kind of failure it was, in plain words -- never the text meant
        for something else: a planner's correction ("'web_search_agent' is a
        label of web_search_agent, not one of its actions" was SPOKEN,
        2026-11-11) or an exception's message. Those are logged."""
        named = (step.agent_name or step.capability_used or "").replace("_", " ").strip()
        who = f"the {named}" if named else "that step"
        result = step.result if isinstance(step.result, dict) else None
        error = step.error or ""
        if result is not None and result.get("invalid_request"):
            logger.info("[RuntimeTask] %s: request did not fit (%s)", who, error[:300])
            return f"I couldn't work out how to ask {who} for that"
        if result is not None:
            return error or "it didn't work"
        logger.info("[RuntimeTask] %s failed: %s", who, error[:300])
        if error.startswith("Timeout after"):
            return f"{who} ran out of time"
        if error.startswith("Blocked: dependency"):
            return "a step it depended on didn't work"
        if error == _NOT_STARTED:
            return "it was stopped before it started"
        return f"something went wrong in {who}"

    @staticmethod
    def _step_message(step: StepResolution) -> str:
        """The human-readable outcome a step's own result reported, if any."""
        result = step.result
        if isinstance(result, dict):
            for key in ("result", "response", "answer", "message", "final_message"):
                value = result.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
        return ""

    async def _authorize(self, plan_steps: List[Dict[str, Any]], query: str) -> "_Authorized":
        """The plan's steps that change something, judged by what they DO
        (the action gate: ``core.intent_audit``), before any of it runs.

        * Steps whose capability only reads, gates itself when it runs
          (``agent_bindings.gates_itself``: a command), or can at most do
          what would not ask (``agent_bindings.ceiling``: opening an app)
          are left as planned -- no judgement, no model call.
        * The kill switch blocks the plan.
        * Steps that need the user's approval are asked about ONCE, together,
          with exactly what they would do (the message, its recipient, its
          app); not approved, they are declined -- never run -- and the rest
          of the plan goes on.
        * A step that sends a message has its goal rewritten to send it
          signed (``outbound_message.signed_goal``); with no signature
          configured it is declined: nothing goes out unsigned.

        Never raises: a gate that cannot judge asks (fail closed)."""
        from backend.core import agent_bindings, direct_dispatch, outbound_message
        from backend.core.headless_command import action_gate

        from backend.core.intent_audit import confirm_effects

        steps = [dict(step) for step in plan_steps]
        asking = confirm_effects()

        def held_to(capability: str) -> str:
            """The effect this step is held to in code while it runs (a task
            the conversational brain dispatched directly, core.direct_dispatch):
            only one that would not ask; "" otherwise -- then it is judged."""
            ceiling = direct_dispatch.ceiling_for(capability)
            return ceiling if ceiling and ceiling not in asking else ""

        def needs_judging(capability: str) -> bool:
            if agent_bindings.effect_of(capability) != agent_bindings.EFFECT_ACTS:
                return False                       # it only reads
            if agent_bindings.gates_itself(capability):
                return False                       # judged where it runs (a command)
            ceiling = agent_bindings.ceiling_of(capability)
            return not ceiling or ceiling in asking  # the most it can do would not ask: no judgement

        from backend.core.intent_audit import READS, UNKNOWN

        def unjudged_class(capability: str) -> str:
            """What a step left as planned can do (``effect_class``): it only
            reads, or the most its capability can do (its declared ceiling;
            none -- one that gates itself where it runs -- is UNKNOWN)."""
            if agent_bindings.effect_of(capability) != agent_bindings.EFFECT_ACTS:
                return READS
            return agent_bindings.ceiling_of(capability) or UNKNOWN

        judged = [i for i, step in enumerate(steps) if needs_judging(str(step.get("capability") or ""))]
        # What each step can do, in the plan audit's vocabulary -- for what
        # asks about a step later (a doubtful hearing's confirm-back,
        # ``hearing_confirm``): judged below, or what it was left as.
        for i, step in enumerate(steps):
            if i not in judged:
                step["effect_class"] = unjudged_class(str(step.get("capability") or ""))
        if not judged:
            return _Authorized(steps)
        gate = action_gate()
        # With its capability and arguments: the names it would act on are
        # checked against the user's words (agentic_safety_gate._resolve_named).
        # A step held to an effect in code is not judged by the model (no
        # call), and is prepared like every other: its names are checked.
        held = {position: held_to(str(steps[i].get("capability") or "")) for position, i in enumerate(judged)
                if held_to(str(steps[i].get("capability") or ""))}
        audit = await gate.audit_plan([{"description": steps[i]["goal"],
                                        "capability": str(steps[i].get("capability") or ""),
                                        "args": steps[i].get("args") if isinstance(steps[i].get("args"), dict)
                                        else {}} for i in judged], query, **({"bound": held} if held else {}))
        # The gate's per-step verdicts, when it gives them (a gate that does
        # not is a gate that cannot say what a step does: UNKNOWN, it asks).
        by_position = {getattr(s, "index", None): s for s in (getattr(audit, "steps", None) or ())}
        for position, i in enumerate(judged):
            judgement = by_position.get(position)
            steps[i]["effect_class"] = getattr(judgement, "effect", "") or UNKNOWN
            # What it costs the user, beside what it does (``intent_audit.asks``:
            # the confirm-back weighs both); not recorded when not judged.
            impact = getattr(judgement, "data_impact", "")
            if impact:
                steps[i]["data_impact"] = impact
        if audit.is_blocked:
            return _Authorized(steps, blocked="; ".join(audit.blocking_reasons))
        from backend.core.refusal import NOT_APPROVED, POLICY, QUESTION, Refusal

        declined: Dict[int, str] = {}
        refusals: Dict[int, Any] = {}

        def refuse(index: int, kind: str, said: str) -> None:
            declined[index] = said
            refusals[index] = Refusal(kind, said)

        # A message whose recipient is not clearly one person the user named,
        # or a step that acts on a name read from a mishearing, is not even
        # asked about: the step is declined with the question -- answered, a
        # new plan names it (recipient_resolution, spoken_names).
        for position, question in audit.unresolved.items():
            refuse(judged[position], QUESTION, question)
        # Signed BEFORE anyone is asked: what an answer grants is each step
        # exactly as it will run (``consent_lattice``: by its content).
        signed: List[Tuple[int, Any]] = []
        for position, message in audit.messages:
            index = judged[position]
            if index in declined:
                continue
            try:
                steps[index]["goal"] = outbound_message.signed_goal(steps[index]["goal"], message)
                signed.append((index, message))
            except outbound_message.UnsignedMessage as exc:
                refuse(index, POLICY, f"not sent -- {exc}")
        if audit.risky_steps:
            # JARVIS asks now: nothing it said ahead of the plan may claim it
            # runs -- not even once a step that only reads clears the turn.
            from backend.core import action_speech
            action_speech.withhold("asking for approval")
            # ONE question for every reason to ask before these steps: the
            # risk approval, and -- on a doubtful hearing -- what the user said
            # (``consent_lattice``: disclosures joined, constraints the strictest).
            from backend.core import consent_lattice
            consent = consent_lattice.for_plan(steps, [(judged[r.index], r) for r in audit.risky_steps
                                                       if judged[r.index] not in declined],
                                               declined=set(declined), gate=gate)
            approved = await gate.confirm(audit, query, **({"consent": consent} if consent is not None else {}))
            if not approved:
                for risky in audit.risky_steps:
                    refuse(judged[risky.index], NOT_APPROVED,
                           f"not done -- it needed your approval ({risky.text}), and it was not approved")
            elif consent is not None:
                consent.grant(steps)
        messages: List[Any] = [message for index, message in signed if index not in declined]
        if declined or messages:
            logger.info("[RuntimeTask] plan audit: %d message(s) to send signed, %d step(s) declined",
                        len(messages), len(declined))
        return _Authorized(steps, declined=declined, messages=messages, refusals=refusals)

    @staticmethod
    def _interruption_notes(steps: List[StepResolution]) -> List[str]:
        """What a stopped task had done, and what it never started -- the
        report that replaces aborting a side effect half-way."""
        done, failed, never = [], [], []
        for step in steps:
            error = step.error or ""
            if error == _NOT_STARTED or error.startswith("Blocked: dependency"):
                never.append(step.step_goal)
            elif error:
                failed.append(f"{step.step_goal} ({error})")
            elif step.result is not None:
                done.append(step.step_goal)
            else:
                never.append(step.step_goal)
        notes = ["Stopped as you asked."]
        if done:
            notes.append("Already done before you interrupted: " + "; ".join(done) + ".")
        if failed:
            notes.append("Did not work: " + "; ".join(failed) + ".")
        if never:
            notes.append("Not started: " + "; ".join(never) + ".")
        return notes

    @staticmethod
    def _build_summary(query: str, steps: List[StepResolution]) -> str:
        """Build a natural, speakable summary of what happened.

        v305.0: Rewritten to produce human-readable text that sounds good
        via TTS, not robot metrics like "1/1 steps completed | 0 failed".
        This text goes to the frontend via WebSocket and gets spoken aloud.
        """
        total = len(steps)
        succeeded = sum(1 for s in steps if s.error is None)
        failed = total - succeeded
        synthesized = sum(1 for s in steps if s.synthesized)

        if failed == 0:
            # All good — say what each step reported doing (what it opened,
            # the answer it found); internal agent names are not news to a user.
            reported = [m for m in (RuntimeTaskOrchestrator._step_message(s) for s in steps) if m]
            if reported:
                summary = "\n\n".join(reported)
            elif total == 1:
                summary = "Done."
            else:
                summary = f"Done. All {total} steps completed."

            if synthesized > 0:
                summary += f" {synthesized} tool{'s' if synthesized > 1 else ''} synthesized on the fly."
        else:
            # Partial or complete failure -- what went wrong, in words for the
            # user (_user_reason): never a planner's correction or an exception.
            errors = [RuntimeTaskOrchestrator._user_reason(s) for s in steps if s.error]
            if succeeded > 0:
                # What the steps that worked found or did, then what did not.
                # The counts alone ("Partially done. 1 of 2 steps succeeded.")
                # threw away an answer the screen step had already given.
                reported = [m for m in (RuntimeTaskOrchestrator._step_message(s)
                                        for s in steps if s.error is None) if m]
                summary = "\n\n".join(reported) if reported else \
                    f"Partially done. {succeeded} of {total} steps succeeded."
                if errors:
                    summary += f"\n\nI couldn't do all of it: {errors[0]}"
            else:
                if errors:
                    # Make it conversational — trim long error messages
                    err_msg = errors[0][:150] if errors[0] else "Unknown error"
                    summary = f"That didn't work. {err_msg}"
                else:
                    summary = "That didn't work."

        return summary

    # -----------------------------------------------------------------------
    # Step 5.5: Voice completion feedback
    # -----------------------------------------------------------------------

    @staticmethod
    def _worked_on_desktop(executed: List[StepResolution]) -> bool:
        """Whether the task acted on the desktop (opened, closed, looked) rather
        than answering -- an answer is already words for the user."""
        return any(s.resolution in (TaskResolution.VISION_ACTION, TaskResolution.DESKTOP_ACTION)
                   for s in executed)

    @staticmethod
    def _addressed_to_user(executed: List[StepResolution]) -> bool:
        """Whether a step's handler wrote its result for the user to hear
        (``"addressed_to_user": True``) -- words to pass on unchanged.

        Phrasing turns an outcome into "what I did"; a result that asks
        something OF the user is not an outcome. Rephrased, voice
        enrollment's "just talk to me naturally ..." came back as "I
        listened to your voice for about 4 seconds" (2026-10-15).
        """
        return any(isinstance(s.result, dict) and s.result.get("addressed_to_user")
                   for s in executed)

    async def _phrase_for_user(self, query: str, outcome: str) -> str:
        """The outcome of a desktop task as JARVIS would say it to the user.

        One short sentence from the Mind, told only the request and the facts
        of what happened (successes and failures alike), bounded by
        JARVIS_REPLY_PHRASE_TIMEOUT_S. The factual outcome stands when the
        Mind is unavailable or slow: a plain true sentence beats a late one.
        """
        if self._prime is None or not outcome.strip():
            return outcome
        try:
            from backend.core.owner import owner_name
            name = owner_name()
        except Exception:  # noqa: BLE001 -- unnamed: speak without a name
            name = ""
        prompt = (
            f"The user{f' ({name})' if name else ''} asked: {query}\n"
            f"What you did, as it happened:\n{outcome}\n\n"
            "Tell them what you did in one short spoken sentence, the way a capable assistant "
            "talks to the person it works for. Say plainly if something did not work or is not "
            "confirmed. State only what the lines above say happened: do not predict or describe "
            "what is on their screen, and add no detail the lines do not contain -- what is "
            "\"still open\" was not closed. No URLs, file paths or technical detail. Reply with "
            "the sentence only."
        )
        try:
            response = await asyncio.wait_for(
                self._prime.generate(
                    prompt=prompt,
                    system_prompt="You are JARVIS, a personal AI assistant, speaking to its user.",
                    max_tokens=80,
                    temperature=0.3,
                ),
                timeout=float(os.getenv("JARVIS_REPLY_PHRASE_TIMEOUT_S", "4")),
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 -- the factual outcome stands
            logger.debug("[RuntimeTask] reply phrasing unavailable: %s", exc)
            return outcome
        from backend.core.prime_router import generation_ok
        if not generation_ok(response):
            return outcome
        said = str(getattr(response, "content", "") or "").strip().strip('"').strip()
        return said or outcome

    async def _speak_completion(self, result: TaskResult) -> None:
        """Speak a brief completion message so the user gets audible feedback.

        v305.0: Fire-and-forget — never blocks task return. Uses safe_say
        which routes through say -o tempfile → afplay (no GIL, no device contention).
        """
        # Inside a user's command the command's reply is what is said: "Done."
        # before the answer was a second voice (2026-10-15). A task run
        # outside one (proactive, background) still announces its outcome.
        from backend.core.command_identity import in_command
        if in_command():
            return
        try:
            from backend.core.supervisor.unified_voice_orchestrator import safe_say, spoken_form

            await safe_say(
                spoken_form(result.summary or "Done."),
                source="runtime_task_completion",
                skip_dedup=False,  # v307: dedup enabled — prevents "Done" repeating 3-4x
            )
        except Exception as exc:
            logger.debug("[RuntimeTask] Voice completion failed (non-fatal): %s", exc)

    # -----------------------------------------------------------------------
    # Step 5: Telemetry — Trinity-wide observability
    # -----------------------------------------------------------------------

    @staticmethod
    def _is_stagnant_static(
        action_log: list,
        proposed_action,
        stagnation_window: int = 3,
        frame_stagnation: int = 3,
    ) -> bool:
        """Detect stuck vision loops: same successful action repeated, or frozen frames."""
        # Check 1: identical SUCCESSFUL action proposed N times
        recent = action_log[-stagnation_window:] if len(action_log) >= stagnation_window else action_log
        matches = sum(
            1 for e in recent
            if e.get("action_type") == proposed_action.action_type
            and e.get("target") == proposed_action.target
            and e.get("text") == getattr(proposed_action, "text", None)
            and e.get("result") == "success"
        )
        if matches >= stagnation_window:
            return True

        # Check 2: frame unchanged for N turns
        if len(action_log) >= frame_stagnation:
            recent_hashes = [e.get("frame_hash") for e in action_log[-frame_stagnation:]]
            if len(set(h for h in recent_hashes if h)) == 1:
                return True

        return False

    def _emit_task_telemetry(self, result: TaskResult) -> None:
        """Emit a TelemetryEnvelope so all Trinity systems see action outcomes.

        Feeds: EliteDashboard ticker, LifecycleVoiceNarrator, ConsciousnessBridge,
        MacOSHostObserver, and any TelemetryBus subscriber.
        """
        if self._bus is None:
            return
        try:
            from backend.core.telemetry_contract import TelemetryEnvelope
            agents_used = [s.agent_name for s in result.steps if s.agent_name]
            # v305.0: Emit task.completed schema so LifecycleVoiceNarrator can
            # pick up the summary for narration (it now filters to this event).
            task_envelope = TelemetryEnvelope.create(
                event_schema="task.completed@1.0.0",
                source="runtime_task_orchestrator",
                trace_id=result.task_id,
                span_id="task_completed",
                partition_key="reasoning",
                payload={
                    "summary": result.summary,
                    "success": result.success,
                    "query": result.original_query[:200],
                },
            )
            self._bus.emit(task_envelope)

            envelope = TelemetryEnvelope.create(
                event_schema="reasoning.decision@1.0.0",
                source="runtime_task_orchestrator",
                trace_id=result.task_id,
                span_id="execution_complete",
                partition_key="reasoning",
                payload={
                    "command": result.original_query[:200],
                    "success": result.success,
                    "steps_total": len(result.steps),
                    "steps_succeeded": sum(1 for s in result.steps if s.error is None),
                    "agents_used": agents_used,
                    "synthesized_count": sum(1 for s in result.steps if s.synthesized),
                    "elapsed_s": round(result.total_elapsed_s, 2),
                    "plan_reasoning": result.plan_reasoning[:200],
                },
            )
            self._bus.emit(envelope)
        except Exception as exc:
            logger.debug("[RuntimeTask] Telemetry emit failed: %s", exc)


# ---------------------------------------------------------------------------
# Module-level singleton
# ---------------------------------------------------------------------------

_rto_instance: Optional[RuntimeTaskOrchestrator] = None


def get_runtime_task_orchestrator() -> Optional[RuntimeTaskOrchestrator]:
    """Get the singleton RuntimeTaskOrchestrator (set by Zone 6.12 at boot).

    Returns None if the supervisor hasn't initialized it yet.
    Use ``set_runtime_task_orchestrator()`` to register the instance.
    """
    return _rto_instance


async def ensure_runtime_task_orchestrator() -> RuntimeTaskOrchestrator:
    """The registered orchestrator, or a minimal one created (with the Prime
    client for synthesis) and registered when boot has not set one yet."""
    rto = get_runtime_task_orchestrator()
    if rto is None:
        from backend.core.prime_client import get_prime_client
        rto = RuntimeTaskOrchestrator(prime_client=await get_prime_client())
        set_runtime_task_orchestrator(rto)
    return rto


def set_runtime_task_orchestrator(instance: RuntimeTaskOrchestrator) -> None:
    """Register the singleton RuntimeTaskOrchestrator (called by Zone 6.12)."""
    global _rto_instance
    _rto_instance = instance
    logger.info("[RuntimeTask] Singleton registered")

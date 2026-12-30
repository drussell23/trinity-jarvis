"""
voice_deep_brain - the DEEP brain carries out what a spoken turn delegated:
a chain of steps from one instruction, each using what earlier steps found.

"Check my calendar for tomorrow, and if I'm free at 3 email Sam that I can
meet, then add it to my to-do list" is three steps, the second conditional
on the first's result and the third on the second. Nothing here is a new
planner, executor or tool loop -- each part is the one that already exists:

    the loop          ``backend.hud.tool_use_orchestrator.run_tool_loop`` -- the
                      model decides, a tool runs, its result goes back, until
                      the model is done, a bound is reached, or a step waits on
                      the user. Here the model is the deep brain over native
                      tool calls (:class:`DeepTask` is its TurnSource) and the
                      one tool is ``run_steps``.
    the steps         ``RuntimeTaskOrchestrator`` with the plan the deep brain
                      wrote (``context["plan"]``): each step resolved to the
                      agent capability it names, run by its DAG executor --
                      independent steps concurrently, a step only after what it
                      depends on, a failed step's dependents BLOCKED, never run.
    around each step  ``StepHooks`` (:class:`_ChainHooks`): the deep brain
                      decides a conditional step from its parents' results and
                      writes those results into the goal (data flow); the voice
                      gate is asked at THAT step's own effect level
                      (``voice_gate.requirement_for_capability``) -- a chain
                      that reads and then acts passes the acting level before
                      the acting step; "say it again" PAUSES the chain (the
                      steps not yet started are held, the turn says so, and the
                      user's next words can resume it), a refusal fails that
                      step aloud.
    contracts         each step names an action and its ``args`` as the agent
                      declares them (``backend.core.action_contract``, read
                      through ``agent_bindings``): the catalogue shows the exact
                      schema, a step that does not fit is returned to the planner
                      unrun with a structured correction, and a result is judged
                      against the action's postcondition, not a bare success flag.
    bounds            steps, rounds, wall time and tokens, from config
                      (``JARVIS_VOICE_DEEP_*``); a capability with the same args
                      that failed the same way ``JARVIS_VOICE_DEEP_REPEAT_LIMIT``
                      times is not planned that way again, and as many plans in a
                      row made only of such repeats end the task; a bound reached
                      is reported as such, never hidden behind a summary.
    a stop            barge-in (``command_cancel``) stops the chain at its next
                      safe point -- between rounds, before each step, between a
                      step's decision and its side effect; a step already
                      running finishes; :class:`ChainReport` says what ran.

Nothing already done is undone, and nothing is reported that did not happen:
the report is built from what the steps returned, and the summary the fast
brain speaks is made from the report alone.

Privacy: results go to DoubleWord only as text, through :func:`sanitize_result`
(no audio, embeddings, voiceprints or images).
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from backend.core.module_identity import unify as _unify_module_identity
from backend.core import action_speech
from backend.core import prompt_layout
from backend.core import voice_brain_lane as lane

_unify_module_identity(__name__)

logger = logging.getLogger(__name__)

RUN_STEPS = "run_steps"
DECIDE_STEP = "decide_step"

# ---------------------------------------------------------------------------
# Bounds (config; adaptive where evidence exists)
# ---------------------------------------------------------------------------

#: Defaults when the operator sets none.
_MAX_STEPS = 12
_MAX_TOKENS = 24000
_RESULT_CHARS = 1500


def max_rounds() -> int:
    """``JARVIS_VOICE_DEEP_MAX_ROUNDS``; unset, the tool loop's own bound
    (``JARVIS_TOOLUSE_MAX_ITERATIONS``)."""
    from backend.hud.tool_use_orchestrator import _DEFAULT_MAX_ITER
    return lane.setting_int("JARVIS_VOICE_DEEP_MAX_ROUNDS", _DEFAULT_MAX_ITER)


def budget_s() -> float:
    """``JARVIS_VOICE_DEEP_BUDGET_S``: wall time for one delegated task;
    unset, the tool loop's own bound (``JARVIS_TOOLUSE_TIMEOUT_S``)."""
    from backend.hud.tool_use_orchestrator import _DEFAULT_TIMEOUT
    return lane.setting_float("JARVIS_VOICE_DEEP_BUDGET_S", _DEFAULT_TIMEOUT, 1.0)


def max_steps() -> int:
    """``JARVIS_VOICE_DEEP_MAX_STEPS``: steps run for one delegated task."""
    return lane.setting_int("JARVIS_VOICE_DEEP_MAX_STEPS", _MAX_STEPS)


def max_tokens_total() -> int:
    """``JARVIS_VOICE_DEEP_MAX_TOKENS``: completion tokens one task may use."""
    return lane.setting_int("JARVIS_VOICE_DEEP_MAX_TOKENS", _MAX_TOKENS)


def result_chars() -> int:
    """``JARVIS_VOICE_DEEP_RESULT_CHARS``: a step's result, as the brains see it."""
    return lane.setting_int("JARVIS_VOICE_DEEP_RESULT_CHARS", _RESULT_CHARS, 80)


#: Defaults when the operator sets none: a step that went wrong the same way
#: this many times is not planned that way again.
_REPEAT_LIMIT = 2


def repeat_limit() -> int:
    """``JARVIS_VOICE_DEEP_REPEAT_LIMIT``: how many times one capability with
    the same arguments may fail with the same error before the planner may
    no longer plan it that way (and how many all-repeat plans end the task)."""
    return lane.setting_int("JARVIS_VOICE_DEEP_REPEAT_LIMIT", _REPEAT_LIMIT)


# ---------------------------------------------------------------------------
# What may go to DoubleWord
# ---------------------------------------------------------------------------

#: Keys whose values are never sent: audio, the voiceprint, images.
_PRIVATE_KEY = re.compile(r"(audio|pcm|wav|waveform|embedding|voiceprint|mfcc|ecapa|"
                          r"screenshot|image|frame_b64|b64|base64)", re.IGNORECASE)
#: A list this long made only of numbers is a vector (an embedding), not data.
_VECTOR_MIN = 32


def _scrub(value: Any, depth: int = 0) -> Any:
    if depth > 6:
        return "[…]"
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "[binary omitted]"
    if isinstance(value, dict):
        return {str(k): ("[omitted]" if _PRIVATE_KEY.search(str(k)) else _scrub(v, depth + 1))
                for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        if len(value) >= _VECTOR_MIN and all(isinstance(v, (int, float)) for v in value):
            return "[vector omitted]"
        return [_scrub(v, depth + 1) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def sanitize_result(value: Any, limit: Optional[int] = None) -> str:
    """A step result as text for the brains: binary, audio, embeddings,
    voiceprint and image fields removed, cut at *limit* characters."""
    limit = limit or result_chars()
    try:
        text = value if isinstance(value, str) else json.dumps(_scrub(value), default=str,
                                                               ensure_ascii=False)
    except Exception:  # noqa: BLE001
        text = str(_scrub(value))
    return text if len(text) <= limit else text[:limit] + "…"


# ---------------------------------------------------------------------------
# The capabilities the deep brain may plan with
# ---------------------------------------------------------------------------

def plannable_capabilities() -> Dict[str, str]:
    """Each name the deep brain may give a step, mapped to the agent or route
    running it on this host (``agent_bindings.plannable_actions``: declared
    actions, never labels that name none). Imports the agents: call it from
    a thread."""
    from backend.core import agent_bindings as ab
    return ab.plannable_actions()


async def capability_catalogue_text(allowed: Dict[str, str], *, with_args: bool = True) -> str:
    """The planner's catalogue (``agent_bindings.planning_catalogue``): each
    agent's own description, then each action it may be planned with -- its
    exact name, what it returns, and (*with_args*) the JSON schema of its
    ``args`` -- read from the same contracts dispatch builds the payload from."""
    from backend.core.agent_bindings import planning_catalogue
    return await asyncio.to_thread(lambda: planning_catalogue(allowed, with_args=with_args))


async def capability_arg_schemas(allowed: Dict[str, str]) -> Dict[str, Optional[Dict[str, Any]]]:
    """Each plannable action's ``args`` schema (``agent_bindings.action_arg_schemas``:
    the declared contracts dispatch and validation read)."""
    from backend.core.agent_bindings import action_arg_schemas
    return await asyncio.to_thread(action_arg_schemas, allowed)


#: The fields every step carries, whatever its capability -- described here
#: for the one untyped step schema; the typed schema (one per capability)
#: carries their types alone (``_STEP_FIELD_TYPES``) and the tool says what
#: they mean once (``_STEP_FIELDS_SAID``). Described in each of ~20 typed
#: step schemas, they were most of the planner's tokens (2026-11-13).
_STEP_FIELDS: Dict[str, Any] = {
    "id": {"type": "string", "description": "Short unique id, e.g. s1."},
    "goal": {"type": "string", "description": "The request, in plain words."},
    "retry_of": {"type": "string",
                 "description": "When this step tries again, another way, what an "
                                "earlier step did not do: that step's id."},
    "after": {"type": "array", "items": {"type": "string"},
              "description": "Ids of steps whose results this step needs."},
    "only_if": {"type": "string",
                "description": "A condition on those results; the step is "
                               "skipped when it does not hold."},
}


_STEP_FIELD_TYPES: Dict[str, Any] = {
    name: {k: v for k, v in spec.items() if k != "description"} for name, spec in _STEP_FIELDS.items()}

_STEP_FIELDS_SAID = " ".join(f"'{name}': {spec['description']}" for name, spec in _STEP_FIELDS.items())


def _step_schema(capability: str, args: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """One step for *capability*: its own ``args`` contract when declared (its
    required fields required), free-form when the capability declares none."""
    props = dict(_STEP_FIELD_TYPES)
    props["capability"] = {"type": "string", "enum": [capability]}
    required = ["id", "goal", "capability"]
    if args is None:
        props["args"] = {"type": "object", "description": "This capability declares no arguments; "
                                                          "the goal is sent as it is."}
    else:
        props["args"] = args
        if args.get("required") or args.get("anyOf"):
            required.append("args")
    return {"type": "object", "properties": props, "required": required}


#: Deep-brain models whose endpoint refused the typed step schema (learned by
#: observation, per process): planned with the untyped schema, and the plan
#: admission's contract check (``_fits_contracts``) catches what it lets by.
_UNTYPED_MODELS: Set[str] = set()


def typed_steps_for(model: str) -> bool:
    """May *model* be given the typed step schema? (Until its endpoint refused it.)"""
    return bool(model) and model not in _UNTYPED_MODELS


def run_steps_tool(capabilities: List[str],
                   arg_schemas: Optional[Dict[str, Optional[Dict[str, Any]]]] = None) -> Dict[str, Any]:
    """The planner's one tool. With *arg_schemas* (``capability_arg_schemas``)
    every step is typed by its capability: the schema the model is decoded
    against carries each action's declared arguments, so a step that leaves
    out a required one does not fit the call -- not only the check after it."""
    if arg_schemas is None:
        item: Dict[str, Any] = {"type": "object", "properties": {
            **_STEP_FIELDS,
            "capability": {"type": "string", "enum": capabilities},
            "args": {"type": "object",
                     "description": "The arguments of that capability, exactly as its 'args' "
                                    "schema in the catalogue lists them; {} when it lists "
                                    "none. The goal is always passed as 'goal'."}},
            "required": ["id", "goal", "capability"]}
    else:
        item = {"anyOf": [_step_schema(c, arg_schemas.get(c)) for c in capabilities]}
    return {"type": "function", "function": {
        "name": RUN_STEPS,
        "description": (
            "Carry out one or more steps on the user's computer and accounts. Each step is one "
            "request to one capability. A step may depend on earlier steps (it then runs after "
            "them and sees their results) and may carry a condition that is checked against "
            "those results before it runs. Steps that do not depend on each other run at the "
            "same time. You get every step's outcome back."
            + (f" Each step's fields: {_STEP_FIELDS_SAID}" if arg_schemas is not None else "")),
        "parameters": {"type": "object", "properties": {"steps": {
            "type": "array", "minItems": 1, "items": item}},
            "required": ["steps"]},
    }}


def decide_step_tool() -> Dict[str, Any]:
    return {"type": "function", "function": {
        "name": DECIDE_STEP,
        "description": "Decide whether this step runs now, and with what exact request.",
        "parameters": {"type": "object", "properties": {
            "run": {"type": "boolean"},
            "goal": {"type": "string", "description": "The request to run, with the concrete "
                                                       "details earlier results supplied."},
            "reason": {"type": "string", "description": "Why, in a few words."},
        }, "required": ["run", "reason"]},
    }}


_PLANNER_SYSTEM = (
    "You are JARVIS's planning brain. You carry out the user's request by calling run_steps "
    "with the steps it needs, using only the capabilities listed. Plan only what the user "
    "asked: never add an app, a recipient or a message the user did not say -- a request "
    "that leaves out who or what is answered with a question, not a guess; a message's "
    "recipient and its exact words are the user's. Split a request with "
    "several parts into one step per part; give a step the ids of the steps whose results "
    "it needs in 'after', and put any condition ('if I'm free at 3') in 'only_if'. Give each "
    "step the 'args' its capability's schema lists -- exact field names, every required one; "
    "a step that does not fit is returned to you unrun with what was wrong. A step that "
    "tries again what an earlier one did not do names it in 'retry_of'. Do not plan "
    "something the same way after it failed the same way twice. You get "
    "each step's outcome back; you may then run further steps. When the request is done, "
    "or cannot be done, reply in plain text with what happened -- only what the outcomes "
    "show. Never invent a result, never claim a step ran that did not. That reply is SAID "
    "ALOUD to the user as JARVIS, word for word: two or three short, natural sentences, no "
    "markdown, no lists, no step ids -- and not what they were already told.\n\n"
    "Capabilities:\n")

_DECIDER_SYSTEM = (
    "You decide whether one step of a task runs now, from the results of the steps it "
    "depends on. Call decide_step. run=false when its condition does not hold, or the "
    "results show it cannot or should not run. When it runs, 'goal' is its request with "
    "the concrete details the results supplied (times, names, addresses). Use only what "
    "the results say.")


# ---------------------------------------------------------------------------
# What happened, step by step
# ---------------------------------------------------------------------------

DONE, FAILED, SKIPPED, HELD, REFUSED, BLOCKED, NOT_STARTED, PENDING, RUNNING = (
    "done", "failed", "skipped", "held", "refused", "blocked", "not_started", "pending",
    "running")


#: How a parent's status reads in a blocked step's reason.
_WAS = {FAILED: "did not work", SKIPPED: "was skipped", HELD: "is waiting on you",
        REFUSED: "was not allowed", BLOCKED: "could not run", NOT_STARTED: "never started"}


@dataclass(frozen=True)
class Goal:
    """What the user asks of a task AS IT NOW STANDS: their first words and
    every change they have made to it since, in order.

    Never edited: a change makes a new Goal (:meth:`changed`), so a reader
    holds either the goal before the change or the one after, whole -- and
    ``revision`` (how many changes it carries) only ever goes up. Steps are
    run and judged under ``text``: a step planned for the user's NEW words
    was judged against their first ones ("the recorded plan says exit full
    screen, the opposite"), came back ``unknown``, and a spoken approval was
    asked for a thing they had just asked for -- 27 s (2026-12-27)."""
    request: str
    changes: Tuple[str, ...] = ()

    @property
    def revision(self) -> int:
        return len(self.changes)

    @property
    def text(self) -> str:
        return self.request + "".join(f" -- changed by the user to: {change}" for change in self.changes)

    def changed(self, change: Any) -> "Goal":
        """The goal with *change* (the user's new words) added; itself when they changed nothing."""
        said = " ".join(str(change or "").split())
        return Goal(self.request, self.changes + (said,)) if said else self


@dataclass
class StepRecord:
    sid: str
    goal: str
    capability: str
    after: List[str] = field(default_factory=list)
    only_if: str = ""
    status: str = PENDING
    detail: str = ""
    ran_goal: str = ""
    result_text: str = ""
    args: Dict[str, Any] = field(default_factory=dict)
    retry_of: str = ""
    #: What the result itself said it did, in words (for speaking it).
    result_message: str = ""
    #: The step's own words as they may be said with NO model in between
    #: (``step_speech.line``: its typed contract, scrubbed and checked); "".
    spoken_line: str = ""
    #: Why the step ended asking to be planned (``app_hands.NEEDS_PLAN``:
    #: more than its one app can do, or something judged first); "".
    needs_plan: str = ""
    #: What it had done by then, in its own words.
    did: List[str] = field(default_factory=list)

    @property
    def signature(self) -> str:
        """The way it was tried: its capability with its arguments. Two steps
        with the same signature are the same attempt, however their goals
        are worded."""
        from backend.core.action_contract import canonical_args
        return f"{self.capability}|{canonical_args(self.args)}"

    @property
    def executed(self) -> bool:
        """It reached its side effect (whatever came of it)."""
        return self.status in (DONE, FAILED) and bool(self.ran_goal)


class ChainReport:
    """Every step of a delegated task and what became of it, in plan order."""

    def __init__(self) -> None:
        self.steps: Dict[str, StepRecord] = {}
        self.bound: str = ""
        #: step id -> the status its line was given with at a turn's end (``turn_facts``).
        self._told: Dict[str, str] = {}

    def add(self, record: StepRecord) -> None:
        self.steps[record.sid] = record

    def get(self, sid: str) -> Optional[StepRecord]:
        return self.steps.get(sid)

    @property
    def any_executed(self) -> bool:
        return any(s.executed for s in self.steps.values())

    @property
    def any_failed(self) -> bool:
        return any(s.status in (FAILED, REFUSED) for s in self.steps.values())

    def said_by_its_one_step(self) -> str:
        """The words to say with no model asked: only when ONE step was all
        that was attempted, it is done, and its own words passed
        ``step_speech`` -- nothing failed, nothing was skipped, nothing else
        is there to work in. "" otherwise (a model says how it went)."""
        records = list(self.steps.values())
        if len(records) != 1 or records[0].status != DONE:
            return ""
        return records[0].spoken_line

    def asked_to_be_planned(self) -> Optional["StepRecord"]:
        """The step that ended asking for the planner, if one did."""
        return next((s for s in self.steps.values() if s.needs_plan), None)

    def root_status(self, sid: str, seen: Optional[Set[str]] = None) -> str:
        """The status that decided *sid*: its own, or for a blocked step the
        status of the step that blocked it."""
        seen = seen or set()
        rec = self.steps.get(sid)
        if rec is None or sid in seen:
            return ""
        seen.add(sid)
        if rec.status != BLOCKED:
            return rec.status
        for parent in rec.after:
            parent_rec = self.steps.get(parent)
            if parent_rec is not None and parent_rec.status not in (DONE,):
                return self.root_status(parent, seen)
        return rec.status

    def root(self, sid: str) -> str:
        """The step *sid* ultimately retries (its own id when it retries none)."""
        seen: Set[str] = set()
        while sid not in seen:
            seen.add(sid)
            rec = self.steps.get(sid)
            parent = rec.retry_of if rec is not None else ""
            if not parent or parent not in self.steps:
                return sid
            sid = parent
        return sid

    def _groups(self) -> List[List[StepRecord]]:
        """The steps grouped by what they were for (a retry joins the step it
        retries), in plan order."""
        groups: Dict[str, List[StepRecord]] = {}
        for rec in self.steps.values():
            groups.setdefault(self.root(rec.sid), []).append(rec)
        return list(groups.values())

    def outcome(self, *, spoken: bool = False) -> List[str]:
        """What became of the request, ONCE each: per thing attempted, either
        what was done or what did not work and why (each distinct reason once,
        however many attempts hit it); then a bound. *spoken*: results in the
        words the step itself reported, never its raw record."""
        lines: List[str] = []
        for group in self._groups():
            done = [r for r in group if r.status == DONE]
            if done:
                rec = done[-1]
                what = rec.ran_goal or rec.goal
                said = rec.result_message if spoken else rec.result_text
                lines.append(f"Done: {what}." + (f" {'' if spoken else 'Result: '}{said}" if said else ""))
                continue
            failed = [r for r in group if r.status == FAILED]
            if failed:
                reasons = list(dict.fromkeys(r.detail for r in failed if r.detail))
                what = group[0].goal
                tries = f" -- tried {len(failed)} times" if len(failed) > 1 else ""
                lines.append(f"Did not work: {what} ({'; '.join(reasons) or 'no reason given'}){tries}.")
                continue
            lines.extend(self._fact(group[-1]))
        if self.bound:
            lines.append(f"Stopped early: {self.bound}.")
        return lines

    @staticmethod
    def _fact(rec: StepRecord) -> List[str]:
        if rec.status == SKIPPED:
            return [f"Skipped: {rec.goal} ({rec.detail})."]
        if rec.status == REFUSED:
            return [f"Not done: {rec.goal} ({rec.detail})."]
        if rec.status == HELD:
            return [f"Waiting: {rec.goal} ({rec.detail})."]
        if rec.status == BLOCKED:
            return [f"Not run: {rec.goal} ({rec.detail})."]
        if rec.status in (NOT_STARTED, PENDING, RUNNING):
            return [f"Not started: {rec.goal}" + (f" ({rec.detail})." if rec.detail else ".")]
        return []

    def _line(self, rec: StepRecord) -> List[str]:
        what = rec.ran_goal or rec.goal
        if rec.status == DONE:
            return [f"Done: {what}." + (f" Result: {rec.result_text}" if rec.result_text else "")]
        if rec.status == FAILED:
            return [f"Did not work: {what} ({rec.detail})."]
        return self._fact(rec)

    def facts(self) -> List[str]:
        """What a person would be told: one line per step, then a bound."""
        lines = [line for rec in self.steps.values() for line in self._line(rec)]
        return lines + ([f"Stopped early: {self.bound}."] if self.bound else [])

    def turn_facts(self) -> List[str]:
        """What THIS turn's end reports: :meth:`facts` without the steps an
        earlier turn of the same task already reported, by step id. A step
        whose status changed since is reported again, as it now stands.

        A task that goes on over several turns (the user interrupted it,
        answered a question) reported every earlier step again at each turn's
        end: one failed step was printed twice, 38 s apart (2026-12-27)."""
        lines: List[str] = []
        for sid, rec in self.steps.items():
            if self._told.get(sid) != rec.status:
                lines.extend(self._line(rec))
                self._told[sid] = rec.status
        return lines + ([f"Stopped early: {self.bound}."] if self.bound else [])

    def for_model(self, sids: List[str]) -> str:
        """The outcome of the steps *sids*, for the deep brain."""
        out = []
        for sid in sids:
            rec = self.steps.get(sid)
            if rec is None:
                continue
            entry = {"id": sid, "status": rec.status, "goal": rec.ran_goal or rec.goal}
            if rec.detail:
                entry["why"] = rec.detail
            if rec.result_text:
                entry["result"] = rec.result_text
            if rec.status == FAILED:
                same = [r for r in self.steps.values()
                        if r.status == FAILED and r.signature == rec.signature]
                entry["failed_this_way"] = {
                    "capability": rec.capability, "args": rec.args, "times": len(same),
                    "errors": list(dict.fromkeys(r.detail for r in same if r.detail))}
            out.append(entry)
        return json.dumps({"steps": out}, ensure_ascii=False)


# ---------------------------------------------------------------------------
# The plan's result for the loop
# ---------------------------------------------------------------------------

@dataclass
class _PlanResult:
    call_id: str
    name: str
    success: bool
    output: str
    error: Optional[str] = None
    #: A step waits on the user ("say it again"): the loop ends here.
    pending: bool = False


@dataclass
class DeepOutcome:
    """How a delegated task ended."""

    status: str              # done | failed | paused | refused | bound | fault | rejected (did not fit; nothing ran)
    answer: str = ""         # the deep brain's own closing words
    detail: str = ""         # the bound reached, or the fault
    spoken: str = ""         # what the user must be told (the gate's "say it again")
    fault: Optional[lane.BrainFault] = None


class _Bound(Exception):
    """A configured bound was reached (reported, never hidden)."""


# ---------------------------------------------------------------------------
# Around each step
# ---------------------------------------------------------------------------

class _ChainHooks:
    """``RuntimeTaskOrchestrator.StepHooks`` for one ``run_steps`` call."""

    def __init__(self, task: "DeepTask", sids: List[str], given: Dict[int, str]) -> None:
        self._task = task
        self._sids = sids
        #: Results of steps finished in an earlier round, by local index.
        self._given = given
        self._gate_lock = asyncio.Lock()
        #: The plan as the orchestrator authorized it (``plan_authorized``):
        #: each step's goal and arguments as they will run, and what it can do.
        self._plan: List[Dict[str, Any]] = []

    def plan_authorized(self, steps: List[Dict[str, Any]]) -> None:
        """The orchestrator's plan after its audit, before any step runs
        (``RuntimeTaskOrchestrator``: an optional hook). A combined question's
        receipts are the task's too: a stop revokes them (``hearing_confirm.revoke``)."""
        self._plan = [dict(step) for step in steps]
        held = getattr(self._task, "consent_receipts", None)
        if held is None:
            held = []
            setattr(self._task, "consent_receipts", held)
        for step in self._plan:
            receipt = step.get("consent_receipt")
            if receipt is not None and all(receipt is not r for r in held):
                held.append(receipt)

    def _hearing_step(self, index: int, step: Optional[Dict[str, Any]] = None) -> Any:
        """Step *index* as the confirm-back weighs it: as authorized when the
        plan was (its goal may since have been signed or filled in), else as
        planned."""
        from backend.voice.hearing_confirm import Step
        rec = self._rec(index)
        authorized = step if step is not None else (self._plan[index] if index < len(self._plan) else {})
        return Step.planned(rec.sid, {**authorized, "capability": rec.capability}, args=rec.args, goal=rec.goal)

    def _rec(self, index: int) -> StepRecord:
        return self._task.report.steps[self._sids[index]]

    async def before_step(self, index: int, step: Dict[str, Any], parents: Dict[int, Any]) -> str:
        from backend.core.runtime_task_orchestrator import StepFailed, StepNotRun

        task = self._task
        rec = self._rec(index)
        if task.paused is not None:
            rec.status, rec.detail = HELD, "waiting for you to repeat your request"
            raise StepNotRun("held", rec.detail)
        if task.refused is not None:
            rec.status, rec.detail = NOT_STARTED, "another step of this request was refused first"
            raise StepNotRun("held", rec.detail)
        reason = task.bound_reason()
        if reason:
            task.report.bound = task.report.bound or reason
            rec.status, rec.detail = NOT_STARTED, reason
            raise StepNotRun("held", reason)
        goal = rec.goal
        if (rec.after or rec.only_if) and not self._ready_by_contract(rec, parents):
            try:
                by_sid = {self._sids[i]: v for i, v in parents.items() if 0 <= i < len(self._sids)}
                run, goal, why = await task.decide(rec, by_sid, self._given)
            except Exception as exc:  # noqa: BLE001 -- the step cannot be decided: it fails
                from backend.core.command_cancel import CommandInterrupted
                if isinstance(exc, CommandInterrupted):
                    raise
                rec.status, rec.detail = FAILED, f"could not decide whether to run it: {exc}"
                raise StepFailed(rec.detail)
            if not run:
                rec.status, rec.detail = SKIPPED, why or "its condition did not hold"
                task.emit("step_skipped", f"{rec.goal}: {rec.detail}", key=task.report.root(rec.sid))
                raise StepNotRun("skipped", rec.detail)
        await self._admit(rec, step, goal)
        from backend.core.command_cancel import checkpoint
        checkpoint()  # stopped while deciding: the step never starts
        task.steps_run += 1
        rec.status, rec.ran_goal = RUNNING, goal
        if _acts(rec.capability):
            # Its own checks may yet ask or refuse: nothing is said of it until
            # its first act is accepted (``action_speech.acting``, called
            # where acts leave from -- the same for every step that acts).
            action_speech.arm()
        else:
            await action_speech.cleared()
        # Reading or acting, a step that leaves JARVIS silent says so once.
        action_speech.watch()
        task.emit("step_started", goal, key=task.report.root(rec.sid))
        return goal

    def _ready_by_contract(self, rec: StepRecord, parents: Dict[int, Any]) -> bool:
        """Is this step's run already decided by TYPED results -- no model
        asked? A step with no condition, whose capability opens its app
        itself (``agent_bindings.opens_its_app``: the hands), following only
        steps whose results say ``hands_can_proceed`` (an open's typed
        readiness, ``app_readiness.handoff``), runs: an Open dialog or no
        window is where its work starts, and it needs no detail from the
        open. 2026-11-23: a model read "its Open dialog, no document window
        yet" as a reason to skip the typing, and the task was planned again
        -- one model call to decide, then four more to recover."""
        if rec.only_if or not rec.after or not parents:
            return False
        try:
            from backend.core import agent_bindings
            if not agent_bindings.opens_its_app(rec.capability):
                return False
        except Exception:  # noqa: BLE001 -- not told: the model decides, as before
            return False
        results = list(parents.values())
        if len(results) < len(rec.after):
            return False                                 # a parent from an earlier round: not typed here
        ready = all(isinstance(r, dict) and r.get("hands_can_proceed") is True and r.get("success") is not False
                    for r in results)
        if ready:
            logger.info("[DeepBrain] %s runs on its parents' typed readiness (%s): no decision asked", rec.sid,
                        ", ".join(str(r.get("readiness_state")) for r in results))
        return ready

    async def _admit(self, rec: StepRecord, step: Dict[str, Any], goal: Optional[str] = None) -> None:
        """The voice gate at this step's own effect level."""
        from backend.core.runtime_task_orchestrator import StepNotRun
        from backend.core.voice_gate import OUTCOME_CONFIRM, get_voice_gate, requirement_for_capability

        task = self._task
        async with self._gate_lock:  # one verification at a time; later ones reuse it
            await task.identity_settled()           # begun while the plan was made
            requirement = requirement_for_capability(
                rec.capability, requires_vision=bool(step.get("requires_vision")))
            decision = await get_voice_gate().admit(requirement, prior=task.prior_decision())
            task.remember_decision(decision)
        if decision.proceed:
            await self._hearing_confirmed(rec, step, decision, goal)
            return
        if decision.outcome == OUTCOME_CONFIRM:
            task.pause(rec.sid, decision.spoken)
            rec.status, rec.detail = HELD, "I need you to repeat the request so I can check it's you"
            raise StepNotRun("held", rec.detail)
        rec.status, rec.detail = REFUSED, decision.spoken or decision.reason
        action_speech.withhold("refused")
        task.emit("step_refused", f"{rec.goal}: {rec.detail}", key=task.report.root(rec.sid))
        raise StepNotRun("refused", rec.detail)

    async def _hearing_confirmed(self, rec: StepRecord, step: Dict[str, Any], decision: Any,
                                 goal: Optional[str] = None) -> None:
        """A step that acts, planned from a doubtful hearing, runs only once
        the user has confirmed it back (``hearing_confirm``): here, behind
        the same barrier as the voice check -- nothing of it has run."""
        from backend.core.runtime_task_orchestrator import StepNotRun
        from backend.voice import hearing_confirm

        task = self._task
        index = self._sids.index(rec.sid)
        # The plan's steps still to run: asked about in the same question.
        later = [self._hearing_step(j) for j in range(len(self._sids))
                 if j != index and self._rec(j).status == PENDING]
        # The step as the orchestrator authorized it (``plan_authorized``):
        # what was asked about, and what an answer granted it -- the node's own
        # context carries only what the executor needs.
        authorized = self._plan[index] if index < len(self._plan) else step
        asked = self._hearing_step(index, authorized)
        # As it will run: an earlier step's result written into its goal is
        # content nobody was asked about (asked again, or -- approved for its
        # risk -- refused).
        runs = asked if goal is None or goal == rec.goal else dataclasses.replace(asked, goal=goal)
        verdict = await hearing_confirm.barrier(task, runs, decision, plan=later,
                                                receipt=authorized.get("consent_receipt"), asked_as=asked.digest)
        if verdict.kind == hearing_confirm.PROCEED:
            return
        if verdict.kind == hearing_confirm.ASK:
            task.pause(rec.sid, verdict.question)
            rec.status, rec.detail = HELD, verdict.question
            raise StepNotRun("held", rec.detail)
        from backend.core.refusal import Refusal
        rec.status, rec.detail = REFUSED, verdict.said
        action_speech.withhold("refused")
        task.refuse(rec.sid, Refusal(verdict.refusal, verdict.said))
        raise StepNotRun("refused", rec.detail)

    async def after_step(self, index: int, step: Dict[str, Any], result: Any, failure: str) -> None:
        action_speech.unwatch()          # it ended, however: no "still working" after the fact
        rec = self._rec(index)
        rec.result_text = sanitize_result(result) if result is not None else ""
        rec.result_message = _said_by(result)
        from backend.core import step_speech
        rec.spoken_line = step_speech.line(result)
        if isinstance(result, dict) and result.get("needs_plan"):
            rec.needs_plan = str(result.get("error") or result.get("result") or "it must be planned")
            rec.did = [str(s) for s in result.get("steps") or () if isinstance(s, str)]
        key = self._task.report.root(rec.sid)
        if isinstance(result, dict) and result.get("needs_consent") and result.get("question"):
            # Paused on the user's answer. Nothing about consent is written into
            # the step: its record (ghost_task) is granted only by the user's
            # own reply, judged; a resume without one runs nothing of theirs.
            question = str(result["question"])
            self._task.pause(rec.sid, question)
            rec.status, rec.detail = HELD, question
            return
        from backend.core import refusal as refusals
        asked = refusals.of_result(result)
        if asked is not None:
            # The step's own handler answered with a question for the user
            # ("did you mean ...?"): a decision, not a failure to plan around.
            rec.status, rec.detail = REFUSED, asked.said
            action_speech.withhold("asking the user")
            self._task.refuse(rec.sid, asked)
            self._task.emit("step_refused", f"{rec.goal}: {asked.said}", key=key)
            return
        if failure:
            rec.status, rec.detail = FAILED, failure
            action_speech.withhold("it did not work")
            self._task.emit("step_failed", f"{rec.ran_goal or rec.goal}: {failure}", key=key)
        else:
            rec.status = DONE
            if _acts(rec.capability):
                action_speech.happened()
            # What was done, never what it found: a step's result is evidence
            # for the planner, which may read it otherwise or run another step
            # to check it -- the findings are said once, in its final reply.
            # 2026-11-13 10:25 a progress line said the first listing's files
            # ("a 2025 W2 and a resume PDF") before the planner corrected them.
            self._task.emit("step_done", rec.ran_goal or rec.goal, key=key)


def _acts(capability: str) -> bool:
    """Does *capability* change the user's world (``agent_bindings``)? What
    only reads has no gate that could stop it."""
    from backend.core import agent_bindings
    return agent_bindings.effect_of(capability) == agent_bindings.EFFECT_ACTS


def _said_by(result: Any) -> str:
    """What a step's result says, for the user: its own words when it has
    them; else what it carries (the record, sanitised and bounded) -- a
    calendar's events, a lookup's report -- so what is said is what came
    back, never only that something did. "" when it carries nothing."""
    if isinstance(result, dict):
        for key in ("result", "response", "answer", "message", "final_message"):
            value = result.get(key)
            if isinstance(value, str) and value.strip():
                return sanitize_result(value.strip())
        content = {k: v for k, v in result.items() if k not in ("status", "success", "action")}
        return sanitize_result(content) if content else ""
    return sanitize_result(result) if isinstance(result, str) else ""


# ---------------------------------------------------------------------------
# One delegated task
# ---------------------------------------------------------------------------

class DeepTask:
    """The deep brain working on one delegated task (resumable when a step
    waits on the user). It is the loop's TurnSource and Toolbox."""

    def __init__(self, task: str, *, decision: lane.LaneDecision, notes: str = "",
                 on_event: Optional[Callable[[str, str], None]] = None,
                 told: Optional[Callable[[], str]] = None) -> None:
        self.task = task
        #: The request as it now stands (:class:`Goal`): replaced whole when the user changes it.
        self.goal = Goal(task)
        self.notes = notes
        #: What the user has heard this turn, read when asked (the fast
        #: brain's line, then each progress line said while the plan runs):
        #: the final reply does not say it again.
        self.told: Callable[[], str] = told or (lambda: "")
        self._told_seen = ""
        #: Who spoke, being checked while the plan is made (prefetch_identity).
        self._identity: Optional["asyncio.Future[None]"] = None
        self.decision = decision
        self.on_event = on_event
        self.report = ChainReport()
        self.steps_run = 0
        self.tokens_used = 0
        self.paused: Optional[Tuple[str, str]] = None   # (step id, what to say)
        #: A step was refused by decision (``backend.core.refusal.Refusal``):
        #: (step id, the refusal). The task is over: no step runs after it, and
        #: there is no further planning round (:meth:`refuse`).
        self.refused: Optional[Tuple[str, Any]] = None
        self.fault: Optional[lane.BrainFault] = None
        self.finished = False
        self.answer = ""
        self._messages: List[Dict[str, Any]] = []
        self._allowed: Dict[str, str] = {}
        #: Each allowed capability's declared args schema (None: undeclared);
        #: None until planning starts -- the untyped step schema then applies.
        self._arg_schemas: Optional[Dict[str, Optional[Dict[str, Any]]]] = None
        #: Does the system message's catalogue carry each action's args schema?
        self._catalogue_has_args = True
        self._deadline = 0.0
        self._resume_call: Any = None
        self._decisions: Dict[int, Any] = {}
        #: Each way a step was tried (``StepRecord.signature``) -> the errors
        #: it met, in order -- run failures and pre-dispatch rejections alike.
        self.tried: Dict[str, List[str]] = {}
        #: Plans made only of steps already refused as repeats, in a row.
        self._stalls = 0
        #: What of the request's own hearing was not sure (``hearing_confirm``),
        #: read now, in the request's turn: a resume on a later, clear turn
        #: does not make it sure.
        from backend.core.command_identity import command_utterance
        from backend.voice.hearing_confirm import doubt_of
        self.hearing_doubt = doubt_of(command_utterance.get())

    # -- events / bounds ------------------------------------------------------
    def emit(self, kind: str, text: str, *, key: str = "") -> None:
        """An event for the narrator; *key* is what the step was for (its
        root step id), so a retry is recognised as the same thing again."""
        if self.on_event is not None:
            try:
                self.on_event(kind, text, key=key) if key else self.on_event(kind, text)
            except Exception:  # noqa: BLE001 -- narration never fails the task
                logger.debug("[DeepBrain] event sink failed", exc_info=True)

    def note_tried(self, signature: str, error: str) -> None:
        self.tried.setdefault(signature, []).append(" ".join(str(error or "").split()).lower())

    def repeated(self, signature: str) -> List[str]:
        """The errors *signature* met, when it met the same one at least
        ``repeat_limit()`` times running ([] otherwise)."""
        errors = self.tried.get(signature, [])
        limit = repeat_limit()
        if len(errors) >= limit and len(set(errors[-limit:])) == 1:
            return errors
        return []

    def bound_reason(self) -> str:
        if self._stalls >= repeat_limit():
            return (f"the same steps kept failing the same way ({self._stalls} plans in a row "
                    "repeated what had already failed)")
        if time.monotonic() > self._deadline:
            return f"the time limit of {budget_s():.0f} seconds was reached"
        if self.steps_run >= max_steps():
            return f"the limit of {max_steps()} steps was reached"
        if self.tokens_used >= max_tokens_total():
            return f"the limit of {max_tokens_total()} tokens was reached"
        return ""

    def remaining_s(self) -> float:
        return max(0.0, self._deadline - time.monotonic())

    def _newly_told(self) -> str:
        """What the user heard since the brain was last told. NEVER raises."""
        try:
            now = " ".join(str(self.told() or "").split())
        except Exception:  # noqa: BLE001
            return ""
        seen, self._told_seen = self._told_seen, now
        return now[len(seen):].strip() if now.startswith(seen) else now

    # -- the voice gate's memory of this utterance ---------------------------
    def prefetch_identity(self) -> None:
        """Start checking who spoke now, while the plan is made: a step's own
        check (at its own effect level) then reuses the identification
        (``voice_gate``: ``prior``) instead of computing it while the user
        waits -- 0.3-0.6 s of every action (2026-11-12 trace). Only for a
        spoken command; a gate that is off identifies nobody. NEVER raises."""
        from backend.core.command_identity import command_utterance

        utterance = command_utterance.get()
        if self._identity is not None or utterance is None or not getattr(utterance, "spoken", False):
            return
        from backend.core.voice_gate import Assurance, Requirement, get_voice_gate

        async def identify() -> None:
            try:
                decision = await get_voice_gate().admit(
                    Requirement(Assurance.SPEAKER, "who spoke, checked while the plan is made"),
                    utterance=utterance)
                self.remember_decision(decision)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 -- the step checks for itself
                logger.debug("[DeepBrain] early voice check failed", exc_info=True)

        self._identity = asyncio.ensure_future(identify())

    async def identity_settled(self) -> None:
        """Wait for :meth:`prefetch_identity`'s check, if one is running (its
        answer is what the step reuses). NEVER raises; a cancellation of the
        caller passes through."""
        pending = self._identity
        if pending is None or pending.done():
            return
        try:
            await asyncio.shield(pending)
        except asyncio.CancelledError:
            if not pending.done():
                raise
        except Exception:  # noqa: BLE001
            pass

    def prior_decision(self) -> Any:
        from backend.core.command_identity import command_utterance
        return self._decisions.get(id(command_utterance.get()))

    def remember_decision(self, decision: Any) -> None:
        from backend.core.command_identity import command_utterance
        if getattr(decision, "identification", None) is not None:
            self._decisions = {id(command_utterance.get()): decision}

    def pause(self, sid: str, spoken: str) -> None:
        if self.paused is None:
            self.paused = (sid, spoken)
            self.emit("paused", spoken)

    def refuse(self, sid: str, refusal: Any) -> None:
        """Step *sid* will not run, by decision (a question for the user, an
        approval not given, a rule): the task ends. The first refusal is the
        one said; from here every step is held and the planning loop returns
        (``_run_plan``: pending) -- so the goal cannot be planned again, by
        another step or through another tool, in this turn. 2026-11-23: a
        declined step was planned three more times, then done by a shell
        command instead."""
        if self.refused is None:
            self.refused = (sid, refusal)
            logger.info("[DeepBrain] task ended on a refusal of %s (%s): no replanning", sid,
                        getattr(refusal, "kind", "refused"))
            self.emit("refused", getattr(refusal, "said", ""))

    # -- running ---------------------------------------------------------------
    async def run(self) -> DeepOutcome:
        """Work on the task until it is done, fails, pauses or hits a bound."""
        from backend.hud.tool_use_orchestrator import run_tool_loop

        self._deadline = time.monotonic() + budget_s()
        if not self._messages:
            self._allowed = await asyncio.to_thread(plannable_capabilities)
            self._arg_schemas = await capability_arg_schemas(self._allowed)
            # The typed step schema carries each action's args: the catalogue
            # says them only for a planner given the untyped one.
            self._catalogue_has_args = not self._plans_typed()
            catalogue = await capability_catalogue_text(self._allowed, with_args=self._catalogue_has_args)
            user = f"Request: {self.task}"
            if self.notes:
                user = f"{self.notes}\n\n{user}"
            # Per turn, in the user message: the system prompt (and its long
            # catalogue) stays the same from turn to turn.
            from backend.core.own_hardware import own_hardware_notes
            context = [f"About JARVIS itself: {note}" for note in own_hardware_notes()]
            said = self._newly_told()
            if said:
                context.append(f"Already said to the user this turn: \"{said}\"")
            if context:
                user = "\n".join(context) + f"\n\n{user}"
            from backend.core.host_platform import now_display

            # Two tiers (core.prompt_layout): what the planner is and can
            # call, then the clock -- after everything a cache can hold.
            self._messages = [{"role": "system",
                               "content": prompt_layout.compose(f"{_PLANNER_SYSTEM}{catalogue}",
                                                                tail=f"It is now {now_display()}.")},
                              {"role": "user", "content": user}]
        return self._outcome(await run_tool_loop(
            self, _PlanToolbox(self), max_iterations=max_rounds(), timeout_s=budget_s(),
            category="voice_deep"))

    async def run_single(self, capability: str, args: Dict[str, Any]) -> DeepOutcome:
        """Carry out ONE action the conversational brain chose itself (a
        reflex, ``ActionContract.reflex``), as a one-step plan through
        exactly what a planned step passes: the plannable check and its
        contract (``admit_plan``), the voice check at its own effect level,
        the orchestrator, its postcondition, the report. No planning call.
        ``rejected`` (with why) when it did not fit -- nothing ran."""
        from backend.hud.tool_definitions import ToolCall

        self._deadline = time.monotonic() + budget_s()
        if not self._allowed:
            self._allowed = await asyncio.to_thread(plannable_capabilities)
            self._arg_schemas = await capability_arg_schemas(self._allowed)
        call = ToolCall(name=RUN_STEPS, call_id="reflex", args={"steps": [
            {"id": "s1", "goal": self.task, "capability": capability, "args": dict(args or {})}]})
        ok, why = await self.admit_plan(call)
        if not ok:
            return DeepOutcome("rejected", detail=why)
        result = await self._run_plan(call)
        self.finished = True
        return self._outcome(result)

    async def resume(self) -> DeepOutcome:
        """Go on after a pause: the held steps (and what waited on them) run
        again -- each passing the voice check with the user's new words."""
        if self.paused is None:
            return DeepOutcome("done", answer=self.answer)
        held_sid, _ = self.paused
        self.paused = None
        self.report.bound = ""
        remaining = [rec for rec in self.report.steps.values()
                     if rec.status in (HELD, NOT_STARTED, PENDING)
                     or (rec.status == BLOCKED and self.report.root_status(rec.sid) in (HELD, NOT_STARTED))]
        if not remaining:
            return DeepOutcome("done", answer=self.answer)
        steps = [{"id": r.sid, "goal": r.goal, "capability": r.capability,
                  "after": list(r.after), "only_if": r.only_if, "args": dict(r.args),
                  "retry_of": r.retry_of} for r in remaining]
        from backend.hud.tool_definitions import ToolCall
        self._resume_call = ToolCall(name=RUN_STEPS, args={"steps": steps},
                                     call_id=self._pending_call_id or f"resume-{held_sid}")
        return await self.run()

    _pending_call_id = ""

    # -- going on after the user interrupted -----------------------------------
    @property
    def begun(self) -> bool:
        """Has planning begun (is there a plan to go on with)?"""
        return bool(self._messages)

    def redirect(self, change: str, *, heard: str = "", unsaid: str = "",
                 told: Optional[Callable[[], str]] = None) -> None:
        """The user interrupted this task and it is to go on -- changed as
        they now say (*change*), or just as it was (no *change*: they only
        acknowledged). Nothing is planned again from the start: the planner's
        own conversation stands -- every step it ran and what each returned
        -- and the interruption is added to it as what happened next: what
        the user had heard of the reply (*heard*), what was not yet said to
        them (*unsaid*), the state of every step, and their words. The next
        ``run()`` continues from there, so the planner changes only what the
        new words change. A step never runs twice because of this: what is
        done stays done.

        *told*: what the user hears in the turn that goes on (the new turn's
        voice). Bounds on steps and tokens stay the task's own; the wall-time
        budget starts again with the new turn (``run``)."""
        self._close_open_calls()
        self.finished, self.answer, self.fault, self.paused = False, "", None, None
        self.refused = None                          # the user's new words answer it: planning is theirs again
        self.report.bound = ""
        self._stalls = 0
        self._resume_call = None
        self._identity = None                        # the new words are a new utterance: checked afresh
        if told is not None:
            self.told, self._told_seen = told, ""
        lines = ["The user interrupted."]
        if heard.strip():
            lines.append(f"Of your reply they had heard: \"{' '.join(heard.split())}\"")
        if unsaid.strip():
            lines.append(f"Not yet said to them: \"{' '.join(unsaid.split())}\"")
        state = self.report.for_model(list(self.report.steps)) if self.report.steps else ""
        if state:
            lines.append("Where every step stands:\n" + state)
        change = " ".join(str(change or "").split())
        self.goal = self.goal.changed(change)        # what the steps that follow are run and judged under
        if change:
            lines.append(f"They now say: \"{change}\"\nGo on with the same request, changed as they say: "
                         "run only the steps that are still needed. Nothing already done is done again, "
                         "and nothing is undone unless they ask.")
        else:
            lines.append("They only acknowledged -- they asked for no change. Go on with the request from "
                         "where it stopped: run the steps that have not run, then reply as you would have.")
        self._messages.append({"role": "user", "content": "\n".join(lines)})

    def _close_open_calls(self) -> None:
        """A planning call's ``run_steps`` that was cut off before its result
        was written leaves the conversation with a call nobody answered -- a
        provider refuses that. Each is answered now with what its steps
        actually did (the report), so the record is whole and true."""
        answered = {m.get("tool_call_id") for m in self._messages if m.get("role") == "tool"}
        for message in list(self._messages):
            for call in message.get("tool_calls") or () if message.get("role") == "assistant" else ():
                call_id = call.get("id")
                if not call_id or call_id in answered:
                    continue
                try:
                    steps = json.loads(call.get("function", {}).get("arguments") or "{}").get("steps") or []
                    sids = [str(s.get("id")) for s in steps if isinstance(s, dict) and self.report.get(str(s.get("id")))]
                except ValueError:
                    sids = []
                state = self.report.for_model(sids) if sids else "No step of this call ran."
                self._messages.append({"role": "tool", "tool_call_id": call_id,
                                       "content": f"{state}\nINTERRUPTED: the user spoke before this finished."})
                answered.add(call_id)
        self._pending_call_id = ""

    def _outcome(self, result: Any) -> DeepOutcome:
        if self.refused is not None:
            refusal = self.refused[1]
            if getattr(refusal, "halts_plan", True):
                # A question: nothing ran, and its own words are what is said.
                return DeepOutcome("refused", detail=str(getattr(refusal, "kind", "refused")),
                                   spoken=refusal.spoken())
            # An approval not given, a rule: the plan's other steps ran, so
            # what was done and what was not is told from the report -- by a
            # brain that phrases facts and has no tool to plan with.
            return DeepOutcome("failed", answer="", detail=str(getattr(refusal, "kind", "refused")))
        if self.paused is not None:
            return DeepOutcome("paused", detail="waiting on the voice check", spoken=self.paused[1])
        if self.fault is not None:
            return DeepOutcome("fault", detail=self.fault.detail, fault=self.fault)
        if self.report.bound:
            return DeepOutcome("bound", answer=self.answer, detail=self.report.bound)
        if self.finished:
            return DeepOutcome("failed" if self.report.any_failed else "done", answer=self.answer)
        error = str(getattr(result, "error", "") or "")
        if error.startswith("Timeout"):
            self.report.bound = f"the time limit of {budget_s():.0f} seconds was reached"
        else:
            self.report.bound = f"the limit of {max_rounds()} planning rounds was reached"
        return DeepOutcome("bound", answer=self.answer, detail=self.report.bound)

    # -- TurnSource ----------------------------------------------------------
    async def next_turn(self, iteration: int) -> Any:
        from backend.hud.tool_use_orchestrator import LoopTurn

        if self._resume_call is not None:
            call, self._resume_call = self._resume_call, None
            return LoopTurn(tool_calls=[call])
        reason = self.bound_reason()
        if reason:
            self.report.bound = reason
            raise _Bound(reason)
        said = self._newly_told()
        if said and iteration > 0:
            # Progress lines said while the steps ran: the next reply may be
            # the one said aloud, and must not say them again.
            self._messages.append({"role": "user", "content": f"Said to the user meanwhile: \"{said}\""})
        try:
            content, final = await self._plan_call(iteration)
        except lane.BrainFault as fault:
            self.fault = fault
            raise
        calls = list(getattr(final, "tool_calls", ()) or ())
        if not calls:
            self.finished = True
            self.answer = content.strip()
            return LoopTurn(done=True, summary=self.answer)
        from backend.hud.tool_definitions import ToolCall
        parsed = []
        for call in calls:
            try:
                args = call.parsed_arguments()
            except ValueError as exc:
                self.fault = lane.BrainFault("invalid_tool_args", str(exc))
                raise self.fault
            call_id = call.call_id or f"call-{uuid.uuid4().hex[:8]}"
            parsed.append(ToolCall(name=call.name, args=args, call_id=call_id))
        self._messages.append({"role": "assistant", "content": content or None, "tool_calls": [
            {"id": c.call_id, "type": "function",
             "function": {"name": c.name, "arguments": json.dumps(c.args)}} for c in parsed]})
        return LoopTurn(tool_calls=parsed)

    def note_blocked(self, call: Any, reason: str) -> None:
        self._messages.append({"role": "tool", "tool_call_id": call.call_id,
                               "content": f"NOT RUN: {reason}"})

    def note_result(self, call: Any, result: Any) -> None:
        if getattr(result, "pending", False) is True:
            self._pending_call_id = call.call_id  # answered when the task resumes
            return
        self._messages.append({"role": "tool", "tool_call_id": call.call_id,
                               "content": result.output})

    def nudge(self) -> None:  # native tool calls: text with no call IS the answer
        return None

    async def _plan_call(self, iteration: int) -> Tuple[str, Any]:
        """One planning call, with each step typed by its capability's contract
        -- unless this model's endpoint refused that schema, which is learned
        the first time (a 4xx refusing the request itself) and the same call
        made once more with the untyped one. Any other fault is the turn's."""
        model = self._deep_model()
        typed = self._plans_typed()
        if not typed:
            await self._say_args_in_catalogue()
        tool = run_steps_tool(sorted(self._allowed), self._arg_schemas if typed else None)
        try:
            return await self._stream(self._messages, [tool], f"deep-{iteration}", emit_thinking=True)
        except lane.BrainFault as fault:
            if not (typed and fault.request_refused):
                raise
            _UNTYPED_MODELS.add(model)
            logger.warning("[DeepBrain] %s refused the typed step schema (%s %s): planning untyped",
                           model, fault.status, fault.detail)
            await self._say_args_in_catalogue()
            return await self._stream(self._messages, [run_steps_tool(sorted(self._allowed))],
                                      f"deep-{iteration}-untyped", emit_thinking=True)

    @staticmethod
    def _deep_model() -> str:
        cfg = lane.brain_config(lane.DEEP)
        return cfg.model if cfg else ""

    def _plans_typed(self) -> bool:
        """Is the planner given the typed step schema (each action's args in
        the tool itself)? Not once its endpoint refused it."""
        return self._arg_schemas is not None and typed_steps_for(self._deep_model())

    async def _say_args_in_catalogue(self) -> None:
        """Planning untyped, the args schemas are in the catalogue: the system
        message is rebuilt with them, once (the untyped tool names no args)."""
        if self._catalogue_has_args or not self._messages:
            return
        full = await capability_catalogue_text(self._allowed, with_args=True)
        system = self._messages[0]["content"]
        start = system.index(_PLANNER_SYSTEM) + len(_PLANNER_SYSTEM)
        end = system.rindex(prompt_layout.SEPARATOR + "It is now ")
        self._messages[0] = {**self._messages[0],
                             "content": prompt_layout.compose(system[:start] + full,
                                                              tail=system[end + len(prompt_layout.SEPARATOR):])}
        self._catalogue_has_args = True

    async def _stream(self, messages: List[Dict[str, Any]], tools: List[Dict[str, Any]],
                      caller: str, *, emit_thinking: bool) -> Tuple[str, Any]:
        """One deep-brain call: its text, and the final event (tool calls)."""
        from backend.core.command_cancel import race_iter
        from backend.core.prime_client import closing_stream

        content: List[str] = []
        final = None
        async with closing_stream(lane.stream(
                lane.DEEP, messages, decision=self.decision, caller_id=caller, tools=tools)) as events:
            async for event in race_iter(events):
                if event.reasoning and emit_thinking:
                    self.emit("thinking", event.reasoning)
                if event.content:
                    content.append(event.content)
                if event.final:
                    final = event
        if final is None:
            raise lane.BrainFault("malformed", "the stream ended without its end")
        usage = final.usage or {}
        self.tokens_used += int(usage.get("completion_tokens", 0) or 0)
        return "".join(content), final

    # -- Toolbox (through _PlanToolbox) ---------------------------------------
    async def admit_plan(self, call: Any) -> Tuple[bool, str]:
        if call.name != RUN_STEPS:
            return False, f"unknown tool {call.name!r}; the only tool is {RUN_STEPS}"
        steps = call.args.get("steps")
        if not isinstance(steps, list) or not steps:
            return False, "steps must be a non-empty list"
        seen: Set[str] = set()
        known = set(self.report.steps)
        resumed = all(isinstance(s, dict) and s.get("id") in known for s in steps)
        for step in steps:
            if not isinstance(step, dict):
                return False, "each step must be an object"
            sid, goal, cap = str(step.get("id") or ""), str(step.get("goal") or ""), \
                str(step.get("capability") or "").strip().lower()
            if not sid or not goal.strip():
                return False, "each step needs an id and a goal"
            if sid in seen or (sid in known and not resumed):
                return False, f"step id {sid!r} is used twice"
            if cap not in self._allowed:
                return False, self._not_plannable(sid, cap, step.get("args"))
            for parent in step.get("after") or []:
                if str(parent) not in seen and str(parent) not in known:
                    return False, f"step {sid!r} depends on {parent!r}, which comes later or does not exist"
            seen.add(sid)
        left = max_steps() - self.steps_run
        if not resumed and len(steps) > left:
            return False, f"the plan has {len(steps)} steps; at most {left} more may run"
        if resumed:
            return True, ""
        return self._fits_contracts(steps)

    def _not_plannable(self, sid: str, cap: str, args: Any) -> str:
        """The correction for a capability that is not one of the plannable
        names: when it is a label of an agent ("open_app"), that agent's
        actions; otherwise that it is not available here."""
        from backend.core import agent_bindings as ab
        from backend.core.action_contract import canonical_args

        resolved = ab.resolve_action(cap)
        entry = {"id": sid, **resolved.correction(cap)}
        if resolved.binding is None or not resolved.declared:
            entry["problem"] = f"capability {cap!r} is not available; use one listed"
        entry["problems"] = [entry.pop("problem")]
        self.note_tried(f"{cap}|{canonical_args(args)}", entry["problems"][0])
        return json.dumps({"not_run": "no step ran: use one of the capabilities listed, with "
                                      "the args its schema lists",
                           "steps": [entry]}, ensure_ascii=False)

    def _fits_contracts(self, steps: List[Dict[str, Any]]) -> Tuple[bool, str]:
        """Each step against the contract of the action its capability names
        (``agent_bindings.resolve_action``), BEFORE anything runs. A step that
        does not fit -- or that would repeat what already failed the same way
        ``repeat_limit()`` times -- sends the whole plan back unrun, with a
        structured correction: what was wrong, and what the action takes. It
        is never dispatched, so it is never narrated as an attempt."""
        from backend.core import agent_bindings as ab
        from backend.core.action_contract import GOAL, canonical_args

        wrong: List[Dict[str, Any]] = []
        repeats = 0
        for step in steps:
            sid = str(step.get("id") or "")
            cap = str(step.get("capability") or "").strip().lower()
            args = step.get("args")
            if args is None:
                args = {}
            signature = f"{cap}|{canonical_args(args)}"
            if not isinstance(args, dict):
                wrong.append({"id": sid, "capability": cap, "problems": ["'args' must be an object"]})
                continue
            history = self.repeated(signature)
            if history:
                repeats += 1
                wrong.append({"id": sid, "capability": cap, "args": args, "problems": [
                    f"{cap} with these args already failed {len(history)} times the same way "
                    f"({history[-1]}); it will not be run that way again -- use another capability "
                    "or other arguments, or report that it cannot be done"]})
                continue
            resolved = ab.resolve_action(cap)
            if resolved.legacy:
                continue  # its agent declares no arguments: nothing to check
            contract = resolved.contract
            if contract is None:
                problem = resolved.correction(cap)
                wrong.append({"id": sid, **problem, "problems": [problem["problem"]]})
                self.note_tried(signature, problem["problem"])
                continue
            problems = contract.problems({**args, GOAL: step.get("goal")}, supplied=args)
            if problems:
                wrong.append({"id": sid, "capability": cap, "args": args, "problems": problems,
                              "takes": contract.describe()})
                self.note_tried(signature, "; ".join(problems))
                continue
            primary = ab.fallback_of(cap)
            if primary and not self._fallback_warranted(primary, args):
                app = str(args.get("app_name") or args.get("app") or "the app")
                problem = (f"{cap} is {primary}'s fallback -- it works by sight, a vision-model call "
                           f"for every step -- and {primary} has not been tried in {app}: use {primary}. "
                           f"{cap} is for an app {primary} found no readable controls in, or could not "
                           "do the work in")
                wrong.append({"id": sid, "capability": cap, "args": args, "problems": [problem]})
                self.note_tried(signature, problem)
        if not wrong:
            self._stalls = 0
            return True, ""
        self._stalls = self._stalls + 1 if repeats == len(steps) else 0
        if self._stalls >= repeat_limit():
            self.report.bound = self.report.bound or self.bound_reason()
        return False, json.dumps({"not_run": "no step ran: these steps do not fit what their "
                                             "capability takes; fix them and call run_steps again",
                                  "steps": wrong}, ensure_ascii=False)

    def _fallback_warranted(self, primary: str, args: Dict[str, Any]) -> bool:
        """May a fallback of *primary* run for the app in *args*? Only on
        evidence that *primary* could not do it there: the hands found the
        app unreadable (``core.app_readability``), or a *primary* step for
        that app already failed in this task."""
        from backend.core import app_readability
        from backend.ghost_hands.running_apps import plain

        app = str(args.get("app_name") or args.get("app") or "")
        if app and app_readability.readable(app) is False:
            return True
        for record in self.report.steps.values():
            if record.capability != primary or record.status != FAILED:
                continue
            ran_in = str(record.args.get("app_name") or record.args.get("app") or "")
            if not app or plain(ran_in) == plain(app):
                return True
        return False

    async def _run_plan(self, call: Any) -> _PlanResult:
        """Carry out one ``run_steps`` call through the RuntimeTaskOrchestrator."""
        from backend.core.runtime_task_orchestrator import ensure_runtime_task_orchestrator

        steps = call.args["steps"]
        sids = [str(s["id"]) for s in steps]
        index_of = {sid: i for i, sid in enumerate(sids)}
        given: Dict[int, str] = {}
        plan: List[Dict[str, Any]] = []
        for i, step in enumerate(steps):
            sid = sids[i]
            after = [str(a) for a in step.get("after") or []]
            rec = self.report.get(sid)
            if rec is None:
                args = step.get("args") if isinstance(step.get("args"), dict) else {}
                rec = StepRecord(sid=sid, goal=str(step["goal"]),
                                 capability=str(step["capability"]).strip().lower(),
                                 after=after, only_if=str(step.get("only_if") or ""),
                                 args=dict(args), retry_of=str(step.get("retry_of") or ""))
                self.report.add(rec)
            else:  # resumed: it runs again from the start
                rec.status, rec.detail, rec.ran_goal, rec.result_text = PENDING, "", "", ""
                rec.result_message = ""
            deps = []
            for parent in after:
                if parent in index_of:
                    deps.append(str(index_of[parent]))
                else:  # finished in an earlier round: its result is given
                    done = self.report.get(parent)
                    given[len(given)] = f"{parent}: {done.status if done else 'unknown'}" + (
                        f" -- {done.result_text}" if done and done.result_text else "")
            # No per-step timeout from the task's budget: a step carrying out a
            # side effect is never cut off; the budget is kept between steps.
            # The agent it was planned for: it runs there or not at all.
            plan.append({"goal": rec.goal, "capability": rec.capability, "dependencies": deps,
                         "step_id": sid, "condition": rec.only_if, "args": dict(rec.args),
                         "agent": self._allowed.get(rec.capability, "")})
        self.emit("plan", "; ".join(f"{s['step_id']}: {s['goal']}" for s in plan))
        rto = await ensure_runtime_task_orchestrator()
        hooks = _ChainHooks(self, sids, given)
        task_result = await rto.execute(self.goal.text, context={
            "plan": plan, "step_hooks": hooks, "source": "voice_deep_brain", "goal_revision": self.goal.revision})
        self._reconcile(sids, task_result)
        for sid in sids:
            rec = self.report.steps[sid]
            if rec.status == FAILED:
                self.note_tried(rec.signature, rec.detail)
        pending = self.paused is not None or self.refused is not None
        output = self.report.for_model(sids)
        ok = all(self.report.steps[s].status == DONE for s in sids)
        return _PlanResult(call_id=call.call_id, name=call.name, success=ok, output=output,
                           pending=pending)

    def _reconcile(self, sids: List[str], task_result: Any) -> None:
        """Steps the hooks never saw (blocked by a dependency, never started
        after a stop, unresolvable) get their status from the orchestrator."""
        from backend.core import runtime_task_orchestrator as rto_mod

        steps = list(getattr(task_result, "steps", []) or [])
        for i, sid in enumerate(sids):
            rec = self.report.steps[sid]
            refusal = getattr(steps[i], "refusal", None) if i < len(steps) else None
            if refusal is not None:
                # Refused by decision before it ran: typed, terminal, never a
                # failure the next planning round may try again.
                rec.status, rec.detail = REFUSED, refusal.said
                self.refuse(sid, refusal)
                continue
            if rec.status not in (PENDING, RUNNING):
                continue
            error = str(steps[i].error or "") if i < len(steps) else ""
            if error == rto_mod._HALTED:
                rec.status, rec.detail = NOT_STARTED, "another step of this request was refused first"
                continue
            if rec.status == RUNNING:
                # Decided and admitted, but its side effect never began.
                from backend.core.command_cancel import interrupted
                rec.ran_goal = ""
                self.steps_run = max(0, self.steps_run - 1)
                rec.status, rec.detail = (NOT_STARTED, "you interrupted") if interrupted() \
                    else (FAILED, error or "no result was reported")
                continue
            match = re.match(r"Blocked: dependency node-(\d+)", error)
            if match and int(match.group(1)) < len(sids):
                parent = self.report.steps[sids[int(match.group(1))]]
                rec.status = BLOCKED
                rec.detail = f"it needed '{parent.goal}', which {_WAS.get(parent.status, parent.status)}"
            elif error == rto_mod._NOT_STARTED:
                rec.status, rec.detail = NOT_STARTED, "you interrupted"
            elif error:
                rec.status, rec.detail = FAILED, error
            else:
                rec.status, rec.detail = NOT_STARTED, ""


    # -- deciding a step from its parents ----------------------------------
    async def decide(self, rec: StepRecord, parents: Dict[str, Any],
                     given: Dict[int, str]) -> Tuple[bool, str, str]:
        """Run *rec* now? The deep brain decides from the results of the
        steps it depends on (by step id), and writes them into its goal."""
        results = [f"{sid}: {sanitize_result(v)}" for sid, v in parents.items()]
        # Typed readiness is a FACT, stated as one beside the result's words:
        # an opened app that says the hands can proceed is not blocked by
        # whatever it is showing (app_readiness.handoff).
        for sid, v in parents.items():
            if isinstance(v, dict) and v.get("hands_can_proceed") is True:
                results.append(f"{sid}: FACT -- the app is ready to be worked in (state {v.get('readiness_state')}; "
                               f"possible next: {', '.join(v.get('available_local_actions') or []) or 'work in it'}). "
                               "This is not a reason to skip a step that works in the app.")
        results.extend(given.values())
        for parent in rec.after:
            prec = self.report.get(parent)
            if prec is not None and prec.status != DONE and all(parent not in r for r in results):
                results.append(f"{parent}: {prec.status} ({prec.detail})")
        user = (f"Task: {self.goal.text}\nStep: {rec.goal}\n"
                + (f"Condition: {rec.only_if}\n" if rec.only_if else "")
                + "Results of the steps it depends on:\n" + ("\n".join(results) or "(none)"))
        _, final = await self._stream(
            [{"role": "system", "content": _DECIDER_SYSTEM}, {"role": "user", "content": user}],
            [decide_step_tool()], f"decide-{rec.sid}", emit_thinking=False)
        calls = [c for c in (final.tool_calls or ()) if c.name == DECIDE_STEP]
        if not calls:
            raise lane.BrainFault("invalid_tool_args", "no decision was returned")
        try:
            args = calls[0].parsed_arguments()
        except ValueError as exc:
            raise lane.BrainFault("invalid_tool_args", str(exc))
        run = args.get("run")
        if not isinstance(run, bool):
            raise lane.BrainFault("invalid_tool_args", "'run' is not true or false")
        goal = str(args.get("goal") or "").strip() or rec.goal
        return run, goal, str(args.get("reason") or "").strip()



class _PlanToolbox:
    """The loop's Toolbox: the one tool, ``run_steps``."""

    def __init__(self, task: DeepTask) -> None:
        self._task = task

    async def admit(self, call: Any) -> Tuple[bool, str]:
        return await self._task.admit_plan(call)

    async def run(self, call: Any) -> _PlanResult:
        return await self._task._run_plan(call)

    async def after(self, call: Any, result: Any) -> None:
        self._task.emit("plan_done", "")


__all__ = ["ChainReport", "DeepOutcome", "DeepTask", "StepRecord", "budget_s", "max_rounds",
           "max_steps", "max_tokens_total", "plannable_capabilities", "repeat_limit",
           "sanitize_result"]

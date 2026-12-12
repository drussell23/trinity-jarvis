"""One task inside one app, dispatched by the conversational brain's own
decision call -- with no planning call and no judging call -- and held, in
code, to what such a dispatch may do.

WHY
---
"Type hello in TextEdit" cost a planner call (about a second) to write a
one-step plan, a judging call (``intent_audit``, about a second) to say the
step changes only this computer, and a planner call after the step to say it
was done. The conversational brain had already decided all of it in its one
call. It may now say so, typed (:class:`DirectAppDispatch`), and the step
runs through the planner's own step pipeline (``DeepTask.run_single``: its
contract, the check of the app's name against the user's words, the lock
gate, the voice check, the task's spending hold, the orchestrator, the
postcondition).

WHAT IS NEVER TRUSTED
---------------------
The dispatch CLAIMS an effect; nothing is done on the claim alone.

* Admission (:meth:`DirectAppDispatch.problem`): the claimed effect AND the
  claimed data impact must be ones that never ask (``intent_audit.asks``:
  not in ``confirm_effects()`` / ``confirm_impacts()``, not unknown). A task
  claimed to send, delete, spend or change an account, to replace or remove
  anything the user already has -- or claimed to be anything else -- is
  PLANNED: judged and asked about as ever.
* The ceiling (:func:`scope`): while a dispatched task runs, the hands
  refuse -- BEFORE doing it -- any operation the causal ledger's policy
  classes as side-effecting (a control or menu item that sends, deletes,
  submits or buys; Return; text with a line break), and end ``needs_plan``.
  With no ledger to class it, every operation is so classed. So a task that
  was claimed local and is not cannot reach anyone, delete or buy anything:
  the code stops at the first such operation, whatever the model said.
* The hand-over (:meth:`Bound.lift`): ``needs_plan`` -- from the ceiling, or
  from the hands themselves when the goal needs a second app or something
  outside this one (``escalate_planner``) -- gives the WHOLE request to the
  planner, where it is judged and asked about. The causal ledger of what the
  hands already did goes with it (:func:`ledger_for`): what is done for good
  is not done again.

Nothing here knows an app by name.
"""
from __future__ import annotations

import contextlib
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Mapping, Optional

#: The capability a dispatch runs (``runtime_task_orchestrator``: the hands).
CAPABILITY = "operate_app"
#: The conversational brain's tool.
TOOL = "app_task"
#: How a hands run ends when the task must be planned (``app_hands.NEEDS_PLAN``).
NEEDS_PLAN = "needs_plan"


def enabled() -> bool:
    """Whether the conversational brain is offered the dispatch at all
    (policy ``direct_app_dispatch.enabled``; ``JARVIS_DIRECT_APP_DISPATCH_ENABLED``
    overrides). A policy that cannot be read: not offered (everything is planned)."""
    import os

    try:
        from backend.core import policy_file
        declared = bool((policy_file.section("direct_app_dispatch") or {}).get("enabled", False))
        return policy_file.switch(os.environ.get("JARVIS_DIRECT_APP_DISPATCH_ENABLED"), declared)
    except Exception:  # noqa: BLE001 -- unread: off
        return False


def names_a_side_effect(text: str) -> str:
    """The first word of *text* that the causal ledger's policy says names
    something sent away or changed for good (``vision_loop.effects.
    side_effect_words``: the vocabulary the hands' ceiling enforces
    operation by operation), or "". A policy that cannot be read: "?" --
    everything is then planned. Never a shortcut: it only ever sends a task
    to the judged path."""
    try:
        from backend.vision.causal_ledger import _words, effects_policy

        words = set(effects_policy()["side_effect_words"])
        return next((w for w in _words(text) if w in words), "")
    except Exception:  # noqa: BLE001 -- unread: planned
        return "?"


def admitted_effects() -> List[str]:
    """The effects a dispatch may claim and still run without a judgement:
    the plan audit's own vocabulary (``intent_audit.EFFECTS``), less every
    effect the user is asked about and less "unknown" -- so a change to what
    asks (``JARVIS_CONFIRM_EFFECTS``) changes this with it."""
    from backend.core.intent_audit import EFFECTS, UNKNOWN, confirm_effects

    asking = confirm_effects()
    return [effect for effect in EFFECTS if effect not in asking and effect != UNKNOWN]


#: The dispatch's typed fields, in the order the brain fills them ("say" first:
#: what the user hears is spoken as it is written).
_FIELDS = ("say", "app_name", "goal", "effect", "data_impact")


@dataclass(frozen=True)
class DirectAppDispatch:
    """The conversational brain's typed decision: this task, in this one app,
    doing only this."""

    app_name: str
    goal: str
    #: What the task does, as the brain claims it (``intent_audit.EFFECTS``).
    effect: str
    #: What to tell the user now, a few words.
    say: str = ""
    #: What it does to content the user already has, as the brain claims it
    #: (``intent_audit.DATA_IMPACTS``); "" when not claimed (it is planned).
    data_impact: str = ""

    @classmethod
    def parse(cls, args: Any) -> "DirectAppDispatch":
        """From the tool call's arguments. Raises ``ValueError`` (naming the
        field) on anything that is not exactly the typed shape."""
        if not isinstance(args, Mapping):
            raise ValueError("arguments are not an object")
        unknown = sorted(set(args) - set(_FIELDS))
        if unknown:
            raise ValueError(f"unknown field {unknown[0]!r}")
        values: Dict[str, str] = {}
        for name in _FIELDS:
            value = args.get(name, "")
            if not isinstance(value, str):
                raise ValueError(f"{name} is not text")
            values[name] = " ".join(value.split())
        return cls(**values)

    def problem(self, words: str = "") -> str:
        """Why this dispatch must be PLANNED instead ("" when it may run):
        decided here, in code, before anything runs. *words*: what the user
        said, read with the goal for anything the policy says is sent away
        or changed for good."""
        if not self.app_name:
            return "it names no app"
        if not self.goal:
            return "it says nothing to do"
        try:
            admitted = admitted_effects()
        except Exception as exc:  # noqa: BLE001 -- what asks cannot be read: everything is planned
            return f"what needs the user's approval could not be read ({type(exc).__name__})"
        if self.effect not in admitted:
            return f"its effect ({self.effect or 'not given'}) is one that is judged and asked about first"
        from backend.core.intent_audit import impact_asks
        if impact_asks(self.data_impact):
            return (f"what it does to what is already there ({self.data_impact or 'not given'}) is judged "
                    "and asked about first")
        named = names_a_side_effect(f"{self.goal} {words}")
        if named:
            return f"it names something that is judged first ({named})"
        return ""


def tool() -> Dict[str, Any]:
    """The dispatch as the conversational brain's tool. Static: it names no
    app and carries nothing of the turn. "say" first -- what the user hears
    is spoken as it is written."""
    from backend.core.intent_audit import DATA_IMPACTS, EFFECTS

    return {"type": "function", "function": {
        "name": TOOL,
        "description": (
            "Do ONE task inside ONE installed application, now, through its own controls -- when "
            "the WHOLE request is work in that single app. In 'effect' say what the task does: "
            "reads (only looks), changes_local (writes, edits, fills in, chooses or navigates -- "
            "on this computer only), communicates (sends or posts anything to anyone), deletes, "
            "spends, account_security, or unknown. In 'data_impact' say what it does to content the "
            "user ALREADY has: none (leaves it as it was, or only adds something new), "
            "replaces_existing (overwrites or clears it and writes other content), removes_existing, "
            "or unknown. Only a task that reads or changes_local, with data_impact none, is done at "
            "once; any other is checked and asked about first. When the request needs a second "
            "app, the web, the user's mail, calendar or files, or several things, call 'delegate' "
            "with the whole request instead."),
        "parameters": {"type": "object", "properties": {
            "say": {"type": "string", "description": "What to tell the user now, a few words."},
            "app_name": {"type": "string", "description": "The installed application, as the user named it."},
            "goal": {"type": "string", "description": "What to do inside it: every detail the user gave."},
            "effect": {"type": "string", "enum": list(EFFECTS)},
            "data_impact": {"type": "string", "enum": list(DATA_IMPACTS)},
        }, "required": list(_FIELDS)}}}


# ---------------------------------------------------------------------------
# What a dispatched task is held to, for as long as it runs
# ---------------------------------------------------------------------------

@dataclass
class Bound:
    """One dispatched task's ceiling, and what its hands have done."""

    #: The most the task may do (``intent_audit.EFFECTS``); "" once lifted:
    #: the task is then the planner's, judged and asked about.
    ceiling: str
    #: app (casefolded) -> the causal ledger of the hands' work in it.
    ledgers: Dict[str, Any] = field(default_factory=dict)
    #: What the hands did before the task was handed to the planner, in words.
    done: List[str] = field(default_factory=list)
    #: Why the task was handed to the planner ("" while it has not been).
    escalated: str = ""

    @property
    def held(self) -> bool:
        return bool(self.ceiling)

    def lift(self, why: str, done: Optional[List[str]] = None) -> None:
        """The task goes to the planner: no ceiling any more (the planner's
        steps are judged and asked about), the ledgers kept."""
        self.ceiling = ""
        self.escalated = str(why or "it must be planned")
        self.done = list(done or [])


_bound: ContextVar[Optional[Bound]] = ContextVar("jarvis_direct_dispatch", default=None)


@contextlib.contextmanager
def scope(ceiling: str) -> Iterator[Bound]:
    """Hold the enclosed task to *ceiling*. Everything the task runs -- its
    authorization, its hands -- finds the bound through the context."""
    bound = Bound(str(ceiling or ""))
    token = _bound.set(bound)
    try:
        yield bound
    finally:
        _bound.reset(token)


def current() -> Optional[Bound]:
    return _bound.get()


def ceiling_for(capability: str) -> str:
    """The ceiling the running task holds *capability* to ("" when none: it
    was not dispatched directly, or it has gone to the planner)."""
    bound = _bound.get()
    return bound.ceiling if bound is not None and bound.held and capability == CAPABILITY else ""


def keeps_ledgers() -> bool:
    """Is there a task (or a dispatched one) whose ledgers outlive one run?"""
    from backend.core import task_budget

    return isinstance(getattr(task_budget.current(), "ledgers", None), dict) or _bound.get() is not None


def ledger_for(app: str, make: Any) -> Any:
    """The causal ledger of the work in *app* for the task in this context --
    the SAME one for every run of the task's hands (and its agent by sight),
    so a run knows what earlier ones did for good and what failed. The task
    is the command (``task_budget.task_scope``): a planner that starts the
    hands twice for one command starts them on one ledger. Outside any task:
    a directly dispatched one's (``scope``); outside both, a new one
    (``make()``), kept by no one."""
    from backend.core import task_budget

    task = task_budget.current()
    bound = _bound.get()
    if isinstance(getattr(task, "ledgers", None), dict):
        store = task.ledgers                    # (the task's own: they end with it)
    elif bound is not None:
        store = bound.ledgers
    else:
        return make()
    key = str(app or "").casefold()
    if key not in store:
        store[key] = make()
    return store[key]


__all__ = ["Bound", "CAPABILITY", "DirectAppDispatch", "NEEDS_PLAN", "TOOL", "admitted_effects", "ceiling_for",
           "current", "enabled", "keeps_ledgers", "ledger_for", "names_a_side_effect", "scope", "tool"]

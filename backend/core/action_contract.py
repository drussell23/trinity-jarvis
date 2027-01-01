"""action_contract - what an agent's action takes and gives, declared ONCE, at
the handler that carries it out.

The planning brain used to plan from one description of the agents (their
binding's capability labels and a docstring line) while each agent executed
another (an ``if action == ...`` chain reading payload keys of its own). The
two disagreed, and every disagreement cost a round trip to the planner and a
spoken "trying again": ``native_app_control`` / ``open_app`` / ``app_control``
were offered while the agent only knew ``interact_with_app``, and nothing said
``app_name`` was required until the agent refused (live session, 2026-11-08).

So the handler declares its action where it is written::

    @agent_action("interact_with_app",
                  requires={"app_name": "the application, as installed", "goal": "..."},
                  returns="success, app, steps_taken, final_message",
                  confirms={"app_name": "app"})
    async def _interact_with_app(self, payload): ...

and everything else is DERIVED from that one declaration:

* the agent's own ``execute_task`` routes through :func:`dispatch_action`
  (an action it does not declare does not exist);
* ``backend.core.agent_bindings`` reads :func:`declared_actions` for the
  planning catalogue (exact action names, argument fields as JSON schema,
  what each returns), for building the dispatch payload, and for validating a
  planned step BEFORE anything runs (:meth:`ActionContract.problems`);
* a step's result is judged against the action's postcondition
  (:meth:`ActionContract.unmet`): ``success: true`` from a handler that did
  something other than what was asked is not "done".

A leaf module (stdlib only), outside the neural mesh package -- whose own
import costs seconds -- so the task orchestrator and the bindings can read
contracts cheaply; readers duck-type the declaration (``__agent_actions__``) rather than
isinstance-check it, so the two roots cannot disagree about a class.
"""
from __future__ import annotations

import json
import logging
import re
import unicodedata
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

from backend.core.module_identity import unify as _unify_module_identity

_unify_module_identity(__name__)

#: The attribute a declared handler carries (one function may carry several
#: actions -- an alias is a second declaration on the same handler).
ATTR = "__agent_actions__"

#: Every step carries its request in the user's words as ``goal``; an action
#: that needs it lists it, but a planner never has to repeat it as an argument.
GOAL = "goal"

#: Payload keys the dispatcher itself owns; an action may not declare them as
#: arguments (they would collide with the step's own fields).
RESERVED = frozenset({"action", "capability", "dependencies", "waits_for", "after", "only_if",
                      "condition", "step_id", "id", "args", "agent", "retry_of"})

#: What an argument can name (``ActionContract.names``): a value of one is a
#: name the user said, or chose by meaning -- never one read from a
#: mishearing (``backend.core.spoken_names``).
NAMED_KINDS = ("app", "window", "file", "person")


def _spec(value: Any) -> Dict[str, Any]:
    """An argument spec: a description string (a string argument) or a JSON
    schema fragment with a description."""
    if isinstance(value, dict):
        out = dict(value)
        out.setdefault("type", "string")
        out.setdefault("description", "")
        return out
    return {"type": "string", "description": str(value or "")}


def _first_line(doc: Optional[str]) -> str:
    return next((ln.strip() for ln in (doc or "").splitlines() if ln.strip()), "")


_TOKEN = re.compile(r"[^\W_]+", re.UNICODE)


def _tokens(value: Any) -> Tuple[str, ...]:
    """*value*'s words: invisible format marks dropped ("\u200eWhatsApp"),
    case folded, without a ``.app`` suffix. Words a name's writing runs
    together ("TextEdit") are compared joined (:func:`name_key`), never split
    by case -- which would make "Edit" a word of TextEdit."""
    text = "".join(c for c in str(value or "") if unicodedata.category(c) != "Cf").strip()
    text = re.sub(r"\.app\b", "", text, flags=re.IGNORECASE)
    return tuple(t.casefold() for t in _TOKEN.findall(text))


def name_key(value: Any) -> str:
    """One form for every way a name is written or heard: its words run
    together -- "TextEdit", "Text Edit", "text edit" and "textedit" are one
    name (speech recognition hears "TextEdit" as two words)."""
    return "".join(_tokens(value))


def _runs(words: Sequence[str], longest: int) -> Iterable[str]:
    """Every run of consecutive *words*, joined, up to *longest* characters."""
    for i in range(len(words)):
        joined = ""
        for word in words[i:]:
            joined += word
            if len(joined) > longest:
                break
            yield joined


def mentions(text: Any, name: Any) -> bool:
    """Whether *text* (what someone said) names *name*: some run of its
    consecutive words IS the name, however it was split ("move the text edit
    window" names TextEdit; "footnotes" never names Notes -- a word must be
    the name, not hold it)."""
    key = name_key(name)
    if not key:
        return False
    return any(run == key for run in _runs(_tokens(text), len(key)))


def _shape(value: Any) -> str:
    if isinstance(value, (str, bytes, list, tuple, dict, set, frozenset)):
        return f"{type(value).__name__}[{len(value)}]"
    return "None" if value is None else type(value).__name__


def shapes(values: Any) -> str:
    """What was given, for a log: each argument's name, type and size, in
    name order -- never a value. A url carries tokens, a path a person's
    name; what a failure needs to be understood is WHICH arguments came and
    of what kind (2026-12-27: a browser's name given as ``path`` was only
    ever deduced, because nothing said which arguments the planner gave)."""
    if not isinstance(values, dict):
        return _shape(values)
    return " ".join(f"{name}={_shape(values[name])}" for name in sorted(map(str, values)) if name in values)


def names_match(asked: Any, got: Any) -> bool:
    """Whether *got* names what *asked* asked for: every word of the shorter
    is a word of the longer ("Chrome" / "Google Chrome", "Safari" /
    "Safari.app"), or one is the other however its words were split
    ("text edit" / "TextEdit"), so a different thing that merely mentions it
    in passing -- the page apple.com/safari shown in Chrome -- is never a
    match for the app Safari: the postcondition compares the field that says
    WHICH app, not a sentence. A list matches when any of its items does."""
    if isinstance(got, (list, tuple, set)):
        return any(names_match(asked, item) for item in got)
    a, g = _tokens(asked), _tokens(got)
    if not a or not g:
        return False
    small, large = (a, g) if len(a) <= len(g) else (g, a)
    if set(small) <= set(large):
        return True
    # The fewer words, run together, are consecutive words of the other
    # ("TextEdit" / "text edit", "WhatsApp" / "whats app").
    joined = "".join(small)
    return any(run == joined for run in _runs(large, len(joined)))


@dataclass(frozen=True)
class ActionContract:
    """One action an agent (or JARVIS route) carries out."""

    name: str
    summary: str = ""
    #: argument -> spec (description, or a JSON-schema fragment)
    requires: Dict[str, Any] = field(default_factory=dict)
    optional: Dict[str, Any] = field(default_factory=dict)
    #: At least one of these arguments must be given (each is in ``optional``).
    one_of: Tuple[str, ...] = ()
    #: Groups of arguments of which AT MOST one may be given: each says the
    #: same thing another way (what to open: a url, or a path), the handler
    #: follows one and drops the rest, and the postcondition then looks for
    #: the dropped one in the result -- a done thing reported as failed.
    exclusive: Tuple[Tuple[str, ...], ...] = ()
    #: What the result carries, in words (for the planner).
    returns: str = ""
    #: The postcondition: argument -> result field that must NAME what the
    #: argument asked for, whenever that argument was given.
    confirms: Dict[str, str] = field(default_factory=dict)
    #: The attribute of the class (or module) that carries it out.
    handler: str = ""
    #: Takes the request in the user's own words and works it out itself.
    entry: bool = False
    #: One step that answers or does a request whole, safely, at once (open,
    #: look, read, look up): the conversational brain may run it itself, in
    #: its one small call, instead of handing the request to the planner
    #: (``voice_two_brain``). Never something that needs a plan or an
    #: approval; each run still passes every check a planned step passes.
    reflex: bool = False
    #: When it SUCCEEDS, it leaves something working for the user after it
    #: returns -- a watch that will report what it sees, something that will
    #: tell them later. Nothing else JARVIS does goes on after its turn: a
    #: turn whose reply says JARVIS is still doing something, or will do or
    #: tell something later, is backed only by an action declaring this that
    #: succeeded in that turn (``promise_audit``). Not part of the planner's
    #: schema; told to it (:meth:`describe`).
    continues: bool = False
    #: argument -> what it names (one of :data:`NAMED_KINDS`): the app, window,
    #: file or person the action acts on. Before a step that changes anything
    #: runs, each such value is checked against the user's own words
    #: (``spoken_names``): one read from a word that only sounds like it is
    #: asked about, never acted on. Not part of the planner's schema.
    names: Dict[str, str] = field(default_factory=dict)
    #: The arguments whose numbers are the USER's quantities -- what the step
    #: computes, counts or enters for them (:data:`GOAL`: the step's goal, the
    #: instruction it carries out). Before a step runs, each number in them is
    #: checked against what the user said (``spoken_numbers``): one made up is
    #: asked about. An argument not declared carries the action's own numbers
    #: (a command's options, a computed time), never checked. Not part of the
    #: planner's schema.
    quantities: Tuple[str, ...] = ()
    #: The action's own refusal, read ahead: (the payload) -> why it would
    #: be refused before anything runs ("" when it would not). PURE and cheap
    #: (no process, no file, nothing shown): the planner learns it when it
    #: plans, not one round later from the run (live 2026-11-27: a refused
    #: osascript command was planned six times). The handler still refuses
    #: by the same rule when it runs. Not part of the planner's schema.
    preflight: Optional[Callable[[Dict[str, Any]], str]] = field(default=None, compare=False)

    # -- shape ----------------------------------------------------------------
    @property
    def arguments(self) -> Dict[str, Dict[str, Any]]:
        out = {k: _spec(v) for k, v in self.optional.items()}
        out.update({k: _spec(v) for k, v in self.requires.items()})
        return out

    def schema(self) -> Dict[str, Any]:
        """The JSON schema of the arguments a planner gives (``args``); the
        step's goal is passed as ``goal`` and is not repeated here."""
        props = {k: v for k, v in self.arguments.items() if k != GOAL}
        schema: Dict[str, Any] = {"type": "object", "properties": props,
                                  "additionalProperties": False}
        required = sorted(k for k in self.requires if k != GOAL)
        if required:
            schema["required"] = required
        if self.one_of:
            schema["minProperties"] = 1
            schema["anyOf"] = [{"required": [k]} for k in self.one_of]
        return schema

    def describe(self) -> Dict[str, Any]:
        """What it takes, for a planner told its step did not fit."""
        out: Dict[str, Any] = {"action": self.name,
                               "args": self.schema()["properties"],
                               "required": sorted(k for k in self.requires if k != GOAL)}
        if self.one_of:
            out["at_least_one_of"] = list(self.one_of)
        if self.exclusive:
            out["only_one_of"] = [list(group) for group in self.exclusive]
        if self.returns:
            out["returns"] = self.returns
        if self.continues:
            out["continues"] = "it goes on working for the user after it returns"
        return out

    # -- before it runs -------------------------------------------------------
    def problems(self, values: Dict[str, Any], supplied: Optional[Dict[str, Any]] = None) -> List[str]:
        """Why *values* (the payload it would run with) cannot run this action;
        [] when it can. *supplied* are the arguments the planner gave: any it
        named that this action does not take is a problem too (a guessed field
        is a guessed meaning)."""
        found: List[str] = []
        known = set(self.arguments)
        for name in sorted((supplied or {}).keys()):
            if name not in known:
                found.append(f"'{name}' is not an argument of {self.name}")
        for name, spec in sorted(self.arguments.items()):
            value = values.get(name)
            if value is None or (isinstance(value, str) and not value.strip()):
                if name in self.requires:
                    found.append(f"'{name}' is required and was not given")
                continue
            want = spec.get("type", "string")
            if want == "string" and not isinstance(value, str):
                found.append(f"'{name}' must be a string")
            elif want == "array" and not isinstance(value, (list, tuple)):
                found.append(f"'{name}' must be a list")
            elif want == "boolean" and not isinstance(value, bool):
                found.append(f"'{name}' must be true or false")
        if self.one_of and not any(
                str(values.get(k) or "").strip() for k in self.one_of):
            found.append(f"one of {', '.join(repr(k) for k in self.one_of)} must be given")
        found += self._conflicts(values)
        if not found:
            found += self._preflight_refusal(values)
        if found:
            logger.info("[ActionContract] %s not admitted (%s): %s", self.name,
                        shapes(supplied if supplied is not None else values), "; ".join(found))
        return found

    def _conflicts(self, values: Dict[str, Any]) -> List[str]:
        """One problem for each ``exclusive`` group with more than one argument given."""
        found = []
        for group in self.exclusive:
            given = [k for k in group if str(values.get(k) if values.get(k) is not None else "").strip()]
            if len(given) > 1:
                found.append(f"{' and '.join(repr(k) for k in given)} cannot both be given: they are two ways "
                             "to say what to act on, and only one would be followed")
        return found

    def _preflight_refusal(self, values: Dict[str, Any]) -> List[str]:
        """The action's own refusal, read ahead ([] when it would run or declares none)."""
        if self.preflight is None:
            return []
        try:
            refused = str(self.preflight(values) or "")
        except Exception as exc:  # noqa: BLE001 -- what cannot be checked is not run
            refused = f"{self.name} could not be checked ({type(exc).__name__})"
        return [refused] if refused else []

    # -- after it ran ---------------------------------------------------------
    def unmet(self, values: Dict[str, Any], result: Any) -> str:
        """Why *result* does not meet this action's postcondition for the
        request *values*; "" when it does (or nothing was asked to confirm).
        An unmet one is logged with the shapes of what was asked and of what
        came back (:func:`shapes`: never a value)."""
        why = self._unmet(values, result)
        if why:
            asked = {arg: values.get(arg) for arg in self.arguments if values.get(arg) is not None}
            logger.info("[ActionContract] %s postcondition unmet; asked (%s), came back (%s)",
                        self.name, shapes(asked), shapes(result))
        return why

    def _unmet(self, values: Dict[str, Any], result: Any) -> str:
        for arg, key in self.confirms.items():
            asked = values.get(arg)
            if asked is None or (isinstance(asked, str) and not asked.strip()):
                continue
            got = result.get(key) if isinstance(result, dict) else None
            if got is None or got == "" or got == []:
                return (f"asked for {arg} {asked!r}, but the result does not show it "
                        f"(no {key} in what came back)")
            if not names_match(asked, got):
                return f"asked for {arg} {asked!r}, but the result shows {key} {got!r}"
        return ""


def agent_action(name: str, *, summary: str = "", requires: Optional[Dict[str, Any]] = None,
                 optional: Optional[Dict[str, Any]] = None, one_of: Any = (),
                 returns: str = "", confirms: Optional[Dict[str, str]] = None,
                 reflex: bool = False, continues: bool = False, names: Optional[Dict[str, str]] = None,
                 quantities: Any = (), preflight: Optional[Callable[[Dict[str, Any]], str]] = None,
                 exclusive: Any = ()) -> Callable:
    """Declare that the decorated handler carries out action *name*."""
    def wrap(fn: Callable) -> Callable:
        contract = ActionContract(
            name=str(name).strip().lower(),
            summary=summary or _first_line(getattr(fn, "__doc__", "")),
            requires=dict(requires or {}), optional=dict(optional or {}),
            one_of=tuple(one_of or ()), exclusive=tuple(tuple(group) for group in exclusive or ()),
            returns=returns, confirms=dict(confirms or {}),
            reflex=bool(reflex), continues=bool(continues), names=dict(names or {}),
            quantities=tuple(quantities or ()), preflight=preflight)
        clash = RESERVED & set(contract.arguments)
        if clash:
            raise ValueError(f"{contract.name}: {sorted(clash)} are the dispatcher's own fields")
        for argument, kind in contract.names.items():
            if argument not in contract.arguments:
                raise ValueError(f"{contract.name}: names {argument!r}, which is not an argument")
            if kind not in NAMED_KINDS:
                raise ValueError(f"{contract.name}: {argument!r} names {kind!r}, not one of {NAMED_KINDS}")
        for argument in contract.quantities:
            if argument not in contract.arguments:
                raise ValueError(f"{contract.name}: quantities {argument!r}, which is not an argument")
        missing = [k for k in contract.one_of if k not in contract.optional]
        if missing:
            raise ValueError(f"{contract.name}: one_of {missing} must be optional arguments")
        stray = sorted({k for group in contract.exclusive for k in group} - set(contract.optional))
        if stray:
            raise ValueError(f"{contract.name}: exclusive {stray} must be optional arguments")
        setattr(fn, ATTR, tuple(getattr(fn, ATTR, ())) + (contract,))
        return fn
    return wrap


def declared_actions(target: Any) -> Dict[str, ActionContract]:
    """The actions *target* (a class, an instance, or a module) declares, by
    name, each bound to its handler's attribute name. {} when none."""
    import types as _types

    if target is None:
        return {}
    if isinstance(target, _types.ModuleType):
        owners: List[Any] = [target]
    else:
        cls = target if isinstance(target, type) else type(target)
        owners = list(reversed(cls.__mro__))
    out: Dict[str, ActionContract] = {}
    for owner in owners:
        for attr, value in list(vars(owner).items()):
            fn = getattr(value, "__func__", value)
            for contract in getattr(fn, ATTR, ()) or ():
                name = str(getattr(contract, "name", "") or "")
                if not name:
                    continue
                if not isinstance(contract, ActionContract):
                    # declared under the other import root: same fields, read by name
                    contract = ActionContract(**{f: getattr(contract, f) for f in (
                        "name", "summary", "requires", "optional", "one_of", "returns",
                        "confirms", "entry")}, reflex=bool(getattr(contract, "reflex", False)),
                        continues=bool(getattr(contract, "continues", False)),
                        names=dict(getattr(contract, "names", None) or {}),
                        quantities=tuple(getattr(contract, "quantities", None) or ()))
                out[name] = replace(contract, handler=attr)
    return out


def entry_contract(name: str, summary: str = "") -> ActionContract:
    """The contract of an agent's ENTRY (``agent_bindings`` ``entry``): it
    takes the request in the user's own words and works out the rest."""
    return ActionContract(name=name, summary=summary or "takes the request in the user's own words",
                          requires={GOAL: "the request, in the user's own words"},
                          returns="the agent's answer, or what it did", entry=True)


def supported_text(contracts: Dict[str, ActionContract]) -> str:
    return ", ".join(repr(n) for n in sorted(contracts))


async def dispatch_action(owner: Any, payload: Dict[str, Any]) -> Any:
    """Run the declared action *payload* names: *owner* is a module of tools
    (functions taking the payload) or an agent (its ``execute_task``).

    The action must be one the owner declares (else ValueError naming the
    ones it does). Its arguments are checked against the same contract
    BEFORE dispatch, by the caller that built the payload
    (``RuntimeTaskOrchestrator._agent_payload``, the deep brain's plan
    admission); the handler keeps its own checks and the result shape its
    callers rely on."""
    contracts = declared_actions(owner)
    action = str((payload or {}).get("action", "")).strip().lower()
    if not action:
        raise ValueError("a task requires an 'action' key in the payload. "
                         f"Supported: {supported_text(contracts)}.")
    contract = contracts.get(action)
    if contract is None:
        raise ValueError(f"Unknown action '{action}'. Supported: {supported_text(contracts)}.")
    return await getattr(owner, contract.handler)(payload)


def canonical_args(args: Any) -> str:
    """A stable text of a step's arguments (what makes two attempts 'the same way')."""
    try:
        return json.dumps(args or {}, sort_keys=True, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001
        return str(args)


__all__ = ["ATTR", "ActionContract", "GOAL", "RESERVED", "agent_action", "canonical_args",
           "declared_actions", "dispatch_action", "entry_contract", "mentions", "name_key", "names_match",
           "supported_text"]

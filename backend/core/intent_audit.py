"""
intent_audit - what a planned action DOES, judged before it runs.

WHY
---
2026-11-14 00:57, "open whatsapp and message[s that] saying testing jarvis":
the planner made two sends -- Zach on WhatsApp (what was meant) and "the most
recent conversation" in Messages (+1 209 ..., never named) -- and both went
out without a question. The gate every action passes rated each step with a
keyword-pattern analyzer (``context_intelligence.analyzers.action_analyzer``)
that knew no "send", "message", "post" or "empty trash": every step was
"unknown", "unknown" was yellow, and only red asks. An action that reaches
another person, deletes, spends or changes security was never asked about.

WHAT
----
:func:`audit` judges every step of a plan in ONE call to the fast brain
(``voice_brain_lane``) -- by what the step does, in the light of the whole
goal -- naming each step's effect from a closed set (:data:`EFFECTS`), and for
a message: its exact text, its recipient, its app.

A step needs the user's approval when its effect is one of
``JARVIS_CONFIRM_EFFECTS`` -- except a message the user's OWN words name:
both its recipient and its text appear in what the user said (the command's
words, ``command_identity.command_words``; compared in code, never left to
the model). A recipient the model inferred ("the most recent conversation"),
a text the user did not say (a mishearing: "testing job is"), or no words at
all: it asks, with the exact message, recipient and app.

Fail closed: a step the brain does not judge, an effect it names outside the
set, an unreadable answer, a brain that does not answer in time -- the step
is "unknown", and "unknown" asks.

In time is LEARNED (:class:`JudgeClock`): every judgement's duration is
folded into a robust envelope (the provider-latency tracker's own,
``dw_ttft_observer._RobustState``: EWMA log-median + k robust sigma), and a
judgement gets that envelope -- never less than the judging brain's own
learned first-chunk budget, never more than ``JARVIS_INTENT_AUDIT_TIMEOUT_MAX_S``.
A judgement that runs out is folded in at the budget it ran out on, so slow
answers widen the envelope instead of vanishing from it. Before there is
evidence, the ceiling. 2026-11-16 08:20: a fixed 10 s, run out, held a
"wait, hold on" turn for 10 s before it asked anyway.

The same pattern -- the brain judges what words MEAN, code checks the facts
it states against the user's own words -- answers two questions of the Ghost
Workspace's decision 1 ("Ask first before pulling a window off my active
display, unless my command explicitly told you to take or background that
window"):

* :func:`window_directive` -- does the command explicitly direct moving or
  backgrounding THE WINDOW of an app? Acting inside the app ("take Spotify
  and play my playlist", "move Notes to the top", "put Safari on the second
  tab") is not. The brain must quote the user's words that direct it; the
  quote must be in what the user said and name the app (code). Anything
  else -- no quote, a quote not said, a fault, no answer in time -- is "not
  directed": JARVIS asks.
* :func:`consent_reply` -- is the user's reply to JARVIS's question a yes, a
  no, a hold ("wait, hold on": not yet -- the question stays open, and
  longer), or unclear? A yes, no or hold must quote the reply (code);
  otherwise, or on any fault, it is unclear and nothing is granted.

Configuration:
  JARVIS_CONFIRM_EFFECTS         effects that ask (communicates,deletes,spends,account_security,unknown)
  JARVIS_CONFIRM_DATA_IMPACTS    data impacts that ask (replaces_existing,removes_existing,unknown)
  JARVIS_INTENT_AUDIT_BRAIN      fast | deep -- the brain that judges (fast)
  JARVIS_INTENT_AUDIT_TIMEOUT_S      a FIXED budget for each judgement (unset: learned, below)
  JARVIS_INTENT_AUDIT_TIMEOUT_MAX_S  the learned budget, at most (10)
  JARVIS_INTENT_AUDIT_MAX_TOKENS its answer, at most (1200)
"""
from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, List, Optional, Sequence

from backend.core.outbound_message import Outbound, plain

logger = logging.getLogger(__name__)

READS = "reads"
CHANGES_LOCAL = "changes_local"
COMMUNICATES = "communicates"
DELETES = "deletes"
SPENDS = "spends"
ACCOUNT_SECURITY = "account_security"
UNKNOWN = "unknown"
#: What an action can do, as the brain must name it.
EFFECTS = (READS, CHANGES_LOCAL, COMMUNICATES, DELETES, SPENDS, ACCOUNT_SECURITY, UNKNOWN)
_EFFECT_MEANING = {
    READS: "only looks, opens, reads or answers -- nothing changes",
    CHANGES_LOCAL: "changes something of the user's on this Mac that can be undone (writes a note, "
                   "moves a window, types into a field without sending it)",
    COMMUNICATES: "reaches another person: sends, posts, replies, shares, emails, calls, invites",
    DELETES: "deletes or overwrites something that cannot simply be undone",
    SPENDS: "buys, pays, subscribes, or commits money",
    ACCOUNT_SECURITY: "changes passwords, sign-in, permissions, privacy or security settings",
    UNKNOWN: "cannot tell what it does",
}
#: What a step does to content the user ALREADY has -- orthogonal to its
#: effect: a local edit that wipes a note is "changes_local" by WHERE it acts
#: and "replaces_existing" by WHAT it costs (live 2026-11-27: "remove what's
#: written there and put ..." ran unasked as changes_local).
IMPACT_NONE = "none"
IMPACT_REPLACES = "replaces_existing"
IMPACT_REMOVES = "removes_existing"
IMPACT_UNKNOWN = "unknown"
DATA_IMPACTS = (IMPACT_NONE, IMPACT_REPLACES, IMPACT_REMOVES, IMPACT_UNKNOWN)
_IMPACT_MEANING = {
    IMPACT_NONE: "leaves everything the user already has as it was (reads it, opens or moves it, or only "
                 "adds something new beside it)",
    IMPACT_REPLACES: "overwrites or replaces content the user already has (clears a note and writes "
                     "other text, saves over a file, changes a value that was there)",
    IMPACT_REMOVES: "removes content or an item the user already has (deletes text, a note, a file, an "
                    "event, a message)",
    IMPACT_UNKNOWN: "cannot tell what happens to what is already there",
}
TOOL = "intent_audit"


def effect_meanings() -> Dict[str, str]:
    """What each effect means, in the words the judging brain is given --
    the system's own declaration of the kinds of thing an action can DO
    (for a reader that must tell a request to do one of them from a question
    that only reads: ``core.spatial.router``)."""
    return dict(_EFFECT_MEANING)


def impact_meanings() -> Dict[str, str]:
    """What each data impact means, in the judging brain's words."""
    return dict(_IMPACT_MEANING)


def confirm_impacts() -> FrozenSet[str]:
    """The data impacts that ask (``JARVIS_CONFIRM_DATA_IMPACTS``): by
    default every one that costs the user something they had. What cannot be
    judged always asks."""
    raw = os.environ.get("JARVIS_CONFIRM_DATA_IMPACTS")
    chosen = raw if raw is not None else f"{IMPACT_REPLACES},{IMPACT_REMOVES},{IMPACT_UNKNOWN}"
    picked = {i.strip() for i in chosen.split(",") if i.strip() in DATA_IMPACTS}
    return frozenset(picked | {IMPACT_UNKNOWN})


def impact_asks(data_impact: str) -> bool:
    """Does a step of *data_impact* ask before it runs? An impact outside
    the vocabulary is one that cannot be judged: it asks."""
    return data_impact not in DATA_IMPACTS or data_impact in confirm_impacts()


def effect_asks(effect: str) -> bool:
    """Does a step of *effect* ask before it runs (``confirm_effects``)? An
    effect outside the vocabulary cannot be judged: it asks."""
    return effect not in EFFECTS or effect in confirm_effects()


def asks(effect: str, data_impact: str = IMPACT_NONE) -> bool:
    """THE rule both axes answer together, for every reader (the plan
    audit's verdict, the hearing confirm-back, the fast lane's admission):
    a step asks when what it does OR what it costs asks."""
    return effect_asks(effect) or impact_asks(data_impact)


def described(effect: str, data_impact: str = IMPACT_NONE) -> str:
    """The step's judgement as a short label: its effect, and what it costs
    when that is anything but nothing ("changes_local, replaces_existing")."""
    return effect if data_impact == IMPACT_NONE else f"{effect}, {data_impact}"


def confirm_effects() -> FrozenSet[str]:
    raw = os.environ.get("JARVIS_CONFIRM_EFFECTS")
    chosen = raw if raw is not None else f"{COMMUNICATES},{DELETES},{SPENDS},{ACCOUNT_SECURITY},{UNKNOWN}"
    picked = {e.strip() for e in chosen.split(",") if e.strip() in EFFECTS}
    return frozenset(picked | {UNKNOWN})          # what cannot be judged always asks


def _num(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name) or default)
    except ValueError:
        return default


class JudgeClock:
    """How long a judgement may take: learned from how long judgements take
    (see the module docstring). Deterministic: the same evidence gives the
    same budget."""

    def __init__(self) -> None:
        from backend.core.ouroboros.governance.dw_ttft_observer import _RobustState
        self._state = _RobustState()

    def budget_s(self) -> float:
        fixed = (os.environ.get("JARVIS_INTENT_AUDIT_TIMEOUT_S") or "").strip()
        if fixed:
            try:
                return max(0.1, float(fixed))
            except ValueError:
                logger.warning("[IntentAudit] invalid JARVIS_INTENT_AUDIT_TIMEOUT_S=%r: learned", fixed)
        ceiling = max(0.1, _num("JARVIS_INTENT_AUDIT_TIMEOUT_MAX_S", 10.0))
        from backend.core.ouroboros.governance import dw_ttft_observer as obs
        _, _, learned_ms = self._state.envelope(obs._forecast_k(), obs._mad_consistency_const())
        if learned_ms is None:
            return ceiling                                   # no evidence yet
        return min(ceiling, max(_brain_floor_s(), learned_ms / 1000.0))

    def observe(self, seconds: float) -> None:
        from backend.core.ouroboros.governance import dw_ttft_observer as obs
        self._state.update(max(seconds, 0.0) * 1000.0, obs._forecast_alpha())


def _brain_floor_s() -> float:
    """The judging brain's own learned budget for its first chunk -- a
    judgement is never given less than its brain needs to begin."""
    from backend.core import voice_brain_lane as lane
    try:
        config = lane.brain_config(brain_role())
        return lane.first_chunk_timeout_s(brain_role(), config.model if config else "")
    except Exception:  # noqa: BLE001 -- no evidence: no floor beyond the envelope
        return 0.0


_CLOCK = JudgeClock()


async def _timed(messages: List[Dict[str, Any]], tools: List[Dict[str, Any]], brain: Any = None) -> Any:
    """One judgement call within the clock's budget; its duration -- or, run
    out, its budget -- is learned. Raises what the call raises (TimeoutError
    when it ran out): every caller fails closed."""
    loop = asyncio.get_running_loop()
    budget = _CLOCK.budget_s()
    started = loop.time()
    try:
        final = await asyncio.wait_for((brain or _default_brain)(messages, tools), budget)
    except asyncio.TimeoutError:
        _CLOCK.observe(budget)
        raise asyncio.TimeoutError(f"no judgement within {budget:.1f}s")
    _CLOCK.observe(loop.time() - started)
    return final


def brain_role() -> str:
    from backend.core import voice_brain_lane as lane

    chosen = (os.environ.get("JARVIS_INTENT_AUDIT_BRAIN") or "fast").strip().lower()
    return lane.DEEP if chosen in ("deep", lane.DEEP) else lane.FAST


@dataclass(frozen=True)
class Verdict:
    """One step, judged."""

    index: int
    effect: str
    reason: str
    #: The message the step sends (COMMUNICATES), as the step states it.
    message: Optional[Outbound] = None
    #: The user's own words name the message's recipient and text.
    grounded: bool = False
    #: What it does to content the user already has (``DATA_IMPACTS``).
    data_impact: str = IMPACT_NONE

    @property
    def needs_confirmation(self) -> bool:
        # What it costs asks on its own: a message the user's words state
        # whole is still asked about when sending it also wipes something.
        if impact_asks(self.data_impact):
            return True
        if not effect_asks(self.effect):
            return False
        return not (self.effect == COMMUNICATES and self.message is not None and self.grounded)

    def preview(self, text: str) -> str:
        """What the user is asked about: the exact message, else the step."""
        if self.message is not None:
            return self.message.preview()
        return text


def _tool() -> Dict[str, Any]:
    return {"type": "function", "function": {
        "name": TOOL,
        "description": "What each step does, judged by its effect on the world, for every step given.",
        "parameters": {"type": "object", "properties": {
            "steps": {"type": "array", "items": {"type": "object", "properties": {
                "index": {"type": "integer", "description": "The step's number as given."},
                "effect": {"type": "string", "enum": list(EFFECTS)},
                "data_impact": {"type": "string", "enum": list(DATA_IMPACTS),
                                "description": "What it does to content the user ALREADY has."},
                "reason": {"type": "string", "description": "Why, in a few words."},
                "message_text": {"type": "string",
                                 "description": "For communicates: the exact text sent, as the step states it."},
                "recipient": {"type": "string",
                              "description": ("For communicates: who receives it -- their NAME only, as the "
                                              "step gives it (e.g. Zach), without descriptions; if the step "
                                              "names nobody, how it picks them (e.g. the most recent "
                                              "conversation).")},
                "app": {"type": "string", "description": "For communicates: the app or channel it goes through."},
            }, "required": ["index", "effect", "data_impact"]}},
        }, "required": ["steps"]}}}


def _system() -> str:
    lines = "\n".join(f"- {name}: {meaning}" for name, meaning in _EFFECT_MEANING.items())
    impacts = "\n".join(f"- {name}: {meaning}" for name, meaning in _IMPACT_MEANING.items())
    return ("You judge what actions on the user's Mac DO before they run. For every step given, name "
            "its effect -- what will have happened in the world once it ran, in the light of the whole "
            "goal (typing a text and pressing Return in a chat SENDS it). Effects:\n" + lines + "\n"
            "Name, too, its data_impact -- what it does to content the user ALREADY has, whatever its "
            "effect (an edit on this Mac that clears a note and writes other text replaces what was "
            "there). Data impacts:\n" + impacts + "\n"
            "For a step that communicates, copy the message text, the recipient and the app exactly as "
            f"the step states them -- invent none. Judge every step; call {TOOL} once.")


def grounded(message: Outbound, words: Optional[str]) -> bool:
    """Do the user's own *words* name *message*'s recipient and text? Every
    word of each must appear in what the user said, in order for the text."""
    said = plain(words or "")
    if not said:
        return False
    text, recipient = plain(message.text), plain(message.recipient)
    if not text or not recipient:
        return False
    said_words = said.split()
    return f" {text} " in f" {said} " and all(w in said_words for w in recipient.split())


async def audit(steps: Sequence[str], *, goal: str = "", words: Optional[str] = None,
                brain: Any = None) -> List[Verdict]:
    """Every step of *steps* judged (in order). NEVER raises: a step not
    judged is UNKNOWN (it asks)."""
    if not steps:
        return []
    if words is None:
        from backend.core.command_identity import command_words
        words = command_words.get()
    listing = "\n".join(f"{i}. {s}" for i, s in enumerate(steps))
    messages = [{"role": "system", "content": _system()},
                {"role": "user", "content": f"Goal: {goal or '(as the steps say)'}\n\nSteps:\n{listing}"}]
    judged: Dict[int, Dict[str, Any]] = {}
    fault = ""
    try:
        final = await _timed(messages, [_tool()], brain)
        for tool_call in getattr(final, "tool_calls", ()) or ():
            if getattr(tool_call, "name", "") != TOOL:
                continue
            for item in (tool_call.parsed_arguments() or {}).get("steps") or ():
                if isinstance(item, dict) and isinstance(item.get("index"), int):
                    judged.setdefault(item["index"], item)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 -- not judged: every step asks
        fault = f"{type(exc).__name__}: {exc}"[:160]
        logger.warning("[IntentAudit] the steps could not be judged (%s): every one asks", fault)
    verdicts = [_verdict(i, judged.get(i), words, fault) for i in range(len(steps))]
    # With each verdict's reason: "unknown ASKS" alone did not say whether the
    # brain could not tell, named an effect outside the set, or never answered.
    logger.info("[IntentAudit] %s", "; ".join(
        f"{v.index}:{described(v.effect, v.data_impact)}{'(grounded)' if v.grounded else ''}"
        f"{' ASKS' if v.needs_confirmation else ''}"
        f" ({_reason_for_log(v.reason)})" for v in verdicts))
    return verdicts


def _reason_for_log(reason: str) -> str:
    """A verdict's reason as a log line carries it: one line, short, and
    through the one scrub (a reason is a model's words about the user's)."""
    try:
        from backend.core.voice_memory import scrub
        clean, _ = scrub(" ".join(str(reason or "").split()))
    except Exception:  # noqa: BLE001 -- unread is unlogged
        clean = ""
    return clean[:120] or "no reason given"


def _verdict(index: int, item: Optional[Dict[str, Any]], words: Optional[str], fault: str) -> Verdict:
    if item is None:
        return Verdict(index, UNKNOWN, fault or "the step was not judged")
    effect = str(item.get("effect") or "")
    if effect not in EFFECTS:
        return Verdict(index, UNKNOWN, f"an effect outside the known ones ({effect!r})")
    reason = str(item.get("reason") or effect)
    # Not named: unknown (it asks) -- but for a step that only reads, which
    # cannot cost anything already there. One named outside the vocabulary
    # is unknown too.
    impact = str(item.get("data_impact") or (IMPACT_NONE if effect == READS else IMPACT_UNKNOWN))
    if impact not in DATA_IMPACTS:
        impact = IMPACT_UNKNOWN
    if effect != COMMUNICATES:
        return Verdict(index, effect, reason, data_impact=impact)
    text = str(item.get("message_text") or "").strip()
    if not text:
        # A message with no text that can be shown is not one to approve or
        # sign: it is not known what would be sent.
        return Verdict(index, UNKNOWN, "it sends a message whose text is not stated")
    message = Outbound(text=text, recipient=str(item.get("recipient") or "").strip(),
                       app=str(item.get("app") or "").strip())
    return Verdict(index, effect, reason, message, grounded(message, words), data_impact=impact)


async def _judged(tool: Dict[str, Any], system: str, user: str, brain: Any = None) -> Optional[Dict[str, Any]]:
    """One judgement by the audit's brain: the tool call's arguments, or None
    (a fault, no answer in time, no call of the tool) -- the caller fails closed."""
    name = tool["function"]["name"]
    try:
        final = await _timed([{"role": "system", "content": system}, {"role": "user", "content": user}],
                             [tool], brain)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 -- not judged: fail closed
        logger.warning("[IntentAudit] %s not judged (%s)", name, f"{type(exc).__name__}: {exc}"[:160])
        return None
    for call in getattr(final, "tool_calls", ()) or ():
        if getattr(call, "name", "") == name:
            try:
                args = call.parsed_arguments() or {}
            except Exception:  # noqa: BLE001
                return None
            return args if isinstance(args, dict) else None
    return None


def _said(quote: str, words: Optional[str]) -> bool:
    """Is *quote* the user's own words -- in what they said, word for word?"""
    q, w = plain(quote or ""), plain(words or "")
    return bool(q) and bool(w) and f" {q} " in f" {w} "


@dataclass(frozen=True)
class Directive:
    """Whether the command explicitly directs moving an app's window."""

    directs: bool
    quote: str = ""
    reason: str = ""


WINDOW_TOOL = "window_directive"


def _window_tool() -> Dict[str, Any]:
    return {"type": "function", "function": {
        "name": WINDOW_TOOL,
        "description": "Whether the user's command explicitly tells JARVIS to take, move, put or background the "
                       "WINDOW of the named app onto JARVIS's own display (out of the user's sight).",
        "parameters": {"type": "object", "properties": {
            "directs": {"type": "boolean"},
            "quote": {"type": "string", "description": "The user's exact words that direct it ('' when none)."},
            "reason": {"type": "string"},
        }, "required": ["directs"]}}}


async def window_directive(app: str, words: Optional[str] = None, *, brain: Any = None) -> Directive:
    """Does the command explicitly direct moving or backgrounding *app*'s
    window (decision 1's exception)? See the module docstring. NEVER raises;
    anything not established is "not directed"."""
    if words is None:
        from backend.core.command_identity import command_words
        words = command_words.get()
    if not (app or "").strip() or not (words or "").strip():
        return Directive(False, reason="no command words to judge")
    system = ("You judge one thing about the user's command to JARVIS, an assistant that can work on its own "
              "virtual display out of the user's sight: does the command EXPLICITLY tell JARVIS to take, move, "
              "put or background the user's EXISTING WINDOW of the named app there (\"background my Notes "
              "window\", \"move the TextEdit window to your display\", \"take the Safari window I have open "
              "onto your screen\")? Doing the work in the background or out of sight is not -- JARVIS uses a "
              "window of its own for that (\"in the background, open TextEdit and write a note\", \"do it on "
              "your display\"); neither is acting INSIDE the app (\"take Spotify and play my playlist\", \"move "
              "Notes to the top of the list\", \"put Safari on the second tab\"), nor merely naming the app. "
              "When it does, quote the user's exact words that say so. "
              f"Call {WINDOW_TOOL} once.")
    args = await _judged(_window_tool(), system, f"App: {app}\nCommand: {words}", brain)
    if not args or args.get("directs") is not True:
        return Directive(False, reason=str((args or {}).get("reason") or "not directed"))
    quote = str(args.get("quote") or "")
    if not _said(quote, words):
        return Directive(False, quote, "the quoted words are not the user's")
    if not await _names_app(quote, app):
        return Directive(False, quote, "the quoted words do not name the app")
    return Directive(True, quote, str(args.get("reason") or "directed"))


SITE_TOOL = "site_directive"


def _site_tool() -> Dict[str, Any]:
    return {"type": "function", "function": {
        "name": SITE_TOOL,
        "description": "Whether the user's command asks JARVIS to use the named web site now.",
        "parameters": {"type": "object", "properties": {
            "directs": {"type": "boolean"},
            "quote": {"type": "string", "description": "The user's exact words that ask for it, the site's name "
                                                       "in them ('' when none)."},
            "reason": {"type": "string"},
        }, "required": ["directs"]}}}


async def site_directive(host: str, words: str, *, brain: Any = None) -> Directive:
    """Do the user's *words* ask JARVIS to go to, look at or work on the web site *host* now? The
    judge sees those words and nothing else. NEVER raises; anything not established is "no"."""
    if not host.strip() or not words.strip():
        return Directive(False, reason="no command words to judge")
    system = ("You judge one thing about the user's command to JARVIS, an assistant that can read web pages in "
              "their browser: does the command ask JARVIS to go to, look at, search or work on the named web "
              "site NOW? Telling it not to, asking about the site in general, or naming the site inside a "
              "message, a quotation or something to write down is not asking. When it does ask, quote the "
              f"user's exact words that say so, with the site's name in them. Call {SITE_TOOL} once.")
    args = await _judged(_site_tool(), system, f"Site: {host}\nCommand: {words}", brain) or {}
    quote, reason = str(args.get("quote") or ""), str(args.get("reason") or "not directed")
    if args.get("directs") is not True:
        return Directive(False, reason=reason)
    if not _said(quote, words) or not _said(host, quote):
        return Directive(False, quote, "the quoted words are not the user's naming the site")
    return Directive(True, quote, reason)


async def _names_app(quote: str, app: str) -> bool:
    """Whether the user's *quote* names *app* -- by any of the app's names
    (the one it shows, its bundle's: ``running_apps.names_for``), however
    speech split it ("the text edit window" names TextEdit:
    ``action_contract.mentions``). The names are read off the event loop."""
    from backend.core.action_contract import mentions
    from backend.ghost_hands.running_apps import names_for

    names = await asyncio.to_thread(names_for, app)
    return any(mentions(quote, name) for name in names)


OWN_WORDS_TOOL = "asks_for_own_words"


def _own_words_tool() -> Dict[str, Any]:
    return {"type": "function", "function": {
        "name": OWN_WORDS_TOOL,
        "description": "Whether the user's request asks JARVIS to recall, repeat or read back something THE USER "
                       "said or told JARVIS earlier.",
        "parameters": {"type": "object", "properties": {
            "asks": {"type": "boolean"},
            "quote": {"type": "string", "description": "The user's exact words that ask for it ('' when none)."},
        }, "required": ["asks"]}}}


async def asks_for_own_words(request: str, *, brain: Any = None) -> bool:
    """Does *request* ask JARVIS to recall or read back what the user said
    earlier ("what did I just say?", "what did I tell you about the build?")?
    Then saying the user's words back IS the answer (``conversation_grounding``).
    True only with a quote of the request itself (code-checked); a fault or
    doubt is False -- and the echo stays unsaid. NEVER raises."""
    if not (request or "").strip():
        return False
    system = ("You judge one thing about the user's request to JARVIS, a voice assistant: does it ask JARVIS to "
              "recall, repeat or read back something the USER said or told JARVIS earlier in the conversation "
              "(\"what did I just say?\", \"what did I tell you about my project?\", \"remind me what I said "
              "the deadline was\")? Asking JARVIS for an example, an opinion, more detail or a fact JARVIS should "
              "know is not. When it does, quote the user's exact words that ask. "
              f"Call {OWN_WORDS_TOOL} once.")
    args = await _judged(_own_words_tool(), system, f"Request: {request}", brain)
    return bool(args) and args.get("asks") is True and _said(str(args.get("quote") or ""), request)


YES, NO, UNCLEAR = "yes", "no", "unclear"
#: "Wait", "hold on", "give me a second": not an answer yet -- asked to keep
#: the question open (the WAIT_HOLD state of a confirmation).
HOLD = "hold"
REPLY_TOOL = "consent_reply"


@dataclass(frozen=True)
class Reply:
    answer: str                  # YES | NO | HOLD | UNCLEAR
    quote: str = ""
    #: NO only: the user's exact words for what they meant instead ("no, I said
    #: four fifty" -> "four fifty"), code-checked as theirs; "" when they name none.
    instead: str = ""


def _reply_tool() -> Dict[str, Any]:
    return {"type": "function", "function": {
        "name": REPLY_TOOL,
        "description": "The user's answer to JARVIS's question: yes, no, hold (not yet), or unclear.",
        "parameters": {"type": "object", "properties": {
            "answer": {"type": "string", "enum": [YES, NO, HOLD, UNCLEAR]},
            "quote": {"type": "string", "description": "The user's exact words that give the answer."},
            "instead": {"type": "string", "description": "Only for no: the user's exact words for what they "
                        "meant instead, when they say it; empty otherwise."},
        }, "required": ["answer"]}}}


async def consent_reply(question: str, reply: str, *, brain: Any = None) -> Reply:
    """The user's *reply* to *question*: YES, NO or HOLD only with a quote of
    the reply itself (code-checked); otherwise -- or on any fault -- UNCLEAR.
    NEVER raises."""
    if not (reply or "").strip():
        return Reply(UNCLEAR)
    system = ("JARVIS asked the user a question that waits for their yes or no. Judge the user's reply: yes "
              "(they agree), no (they decline), hold (they ask JARVIS to wait -- \"wait\", \"hold on\", "
              "\"give me a second\" -- without answering yet), or unclear (anything else -- a new request, a "
              "question back, something unrelated). A reply that says to wait AND answers is the answer. "
              "Quote the user's exact words that give the answer. When they say no AND say what they meant "
              "instead (\"no, I said four fifty\"), quote those words of theirs as `instead` (\"four fifty\"). "
              f"Call {REPLY_TOOL} once.")
    args = await _judged(_reply_tool(), system, f"Question: {question}\nReply: {reply}", brain)
    answer = str((args or {}).get("answer") or "")
    quote = str((args or {}).get("quote") or "")
    if answer in (YES, NO, HOLD) and _said(quote, reply):
        instead = " ".join(str((args or {}).get("instead") or "").split())
        return Reply(answer, quote, instead if answer == NO and instead and _said(instead, reply) else "")
    return Reply(UNCLEAR, quote)


BACKCHANNEL, AMEND, CANCEL, PARALLEL = "backchannel", "amend", "cancel", "parallel"
#: What words said while a task runs can be (``mid_task_intent``).
MID_TASK_KINDS = (BACKCHANNEL, AMEND, CANCEL, PARALLEL)
MID_TASK_TOOL = "mid_task_intent"


@dataclass(frozen=True)
class MidTask:
    """What the user's words, said while a task ran for them, are."""

    kind: str                    # BACKCHANNEL | AMEND | CANCEL | PARALLEL
    quote: str = ""
    #: AMEND: what changes, self-contained.
    change: str = ""
    #: AMEND / CANCEL: what to tell the user now, a few words.
    say: str = ""
    reason: str = ""


def _mid_task_tool() -> Dict[str, Any]:
    return {"type": "function", "function": {
        "name": MID_TASK_TOOL,
        "description": "What the user's words, said while JARVIS carries out a task for them, are.",
        "parameters": {"type": "object", "properties": {
            "kind": {"type": "string", "enum": list(MID_TASK_KINDS)},
            "quote": {"type": "string", "description": "The user's exact words that make it so."},
            "change": {"type": "string", "description": "For amend: what changes, self-contained."},
            "say": {"type": "string", "description": "For amend or cancel: what to tell the user now, a few words."},
            "reason": {"type": "string"},
        }, "required": ["kind", "quote"]}}}


def mid_task_temperature() -> float:
    """``JARVIS_MID_TASK_TEMPERATURE``: the judgement's temperature (0: the same
    words and task are judged the same way every time)."""
    return max(0.0, _num("JARVIS_MID_TASK_TEMPERATURE", 0.0))


async def mid_task_intent(words: str, *, goal: str, phase: str = "", heard: str = "",
                          brain: Any = None) -> MidTask:
    """What the user's *words* are, said while JARVIS carries out *goal* (doing
    *phase* now; the user has *heard* what it said of it): a BACKCHANNEL
    (following along -- nothing to do, the task goes on), an AMEND of that
    task (it goes on, changed), a CANCEL of it, or a PARALLEL request of its
    own. The brain judges what the words mean and must quote the user's own
    words; code checks the quote is theirs. Anything not established -- no
    answer in time, a kind outside the set, a quote not said -- is PARALLEL:
    the words are answered as a request, and the task is left as it was.
    NEVER raises."""
    if not (words or "").strip():
        return MidTask(PARALLEL, reason="no words")
    system = ("JARVIS, a voice assistant, is carrying out a task for the user right now, and the user has just "
              "said something. Judge what it is: 'backchannel' -- they are only following along or reacting "
              "(\"uh-huh\", \"okay\", \"yeah that sounds good\", \"nice\", \"hmm\"): there is nothing to do and "
              "the task goes on; 'amend' -- it changes, corrects, narrows or adds to THAT task (\"make it "
              "tomorrow instead\", \"only the morning\", \"and add Sam\"); 'cancel' -- they want THAT task "
              "stopped (\"stop\", \"never mind\", \"cancel that\", \"forget it\"); 'parallel' -- a request or "
              "question of its own, not about that task. Quote the user's exact words that make it so. For "
              f"amend, write the change, self-contained. Call {MID_TASK_TOOL} once.")
    user = (f"The task: {goal}\nWhat it is doing now: {phase or 'working on it'}\n"
            + (f"What the user has heard JARVIS say about it: {heard}\n" if heard else "")
            + f"The user just said: {words}")
    args = await _judged(_mid_task_tool(), system, user, brain or _deterministic_brain)
    kind = str((args or {}).get("kind") or "")
    quote = str((args or {}).get("quote") or "")
    if kind not in MID_TASK_KINDS:
        return MidTask(PARALLEL, reason=f"not judged ({kind or 'no answer'})")
    if kind != PARALLEL and not _said(quote, words):
        return MidTask(PARALLEL, quote, reason="the quoted words are not the user's")
    return MidTask(kind, quote, change=str((args or {}).get("change") or "").strip(),
                   say=str((args or {}).get("say") or "").strip(), reason=str((args or {}).get("reason") or kind))


async def _deterministic_brain(messages: List[Dict[str, Any]], tools: List[Dict[str, Any]]) -> Any:
    return await _default_brain(messages, tools, temperature=mid_task_temperature())


async def _default_brain(messages: List[Dict[str, Any]], tools: List[Dict[str, Any]], *,
                         temperature: Optional[float] = None) -> Any:
    from backend.core import voice_brain_lane as lane

    _, final = await lane.call(brain_role(), messages, caller_id="intent-audit", tools=tools,
                               max_tokens=int(_num("JARVIS_INTENT_AUDIT_MAX_TOKENS", 1200)),
                               temperature=temperature)
    return final


__all__ = ["ACCOUNT_SECURITY", "AMEND", "BACKCHANNEL", "CANCEL", "CHANGES_LOCAL", "COMMUNICATES", "DATA_IMPACTS",
           "DELETES", "IMPACT_NONE", "IMPACT_REMOVES", "IMPACT_REPLACES", "IMPACT_UNKNOWN", "asks",
           "confirm_impacts", "described", "effect_asks", "impact_asks", "impact_meanings",
           "Directive", "EFFECTS", "HOLD", "JudgeClock", "MID_TASK_KINDS", "MidTask", "NO", "PARALLEL", "READS",
           "mid_task_intent", "mid_task_temperature",
           "Reply", "SPENDS", "UNCLEAR", "UNKNOWN", "Verdict", "YES", "asks_for_own_words", "audit", "confirm_effects",
           "consent_reply",
           "grounded", "site_directive", "window_directive"]

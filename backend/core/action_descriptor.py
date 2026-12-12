"""
action_descriptor - what a planned step would DO, told from its structure.

WHY
---
2026-11-23 09:55, a misheard "jarvis is my test code is four hundred and a
one thousand five hundred and ninety nine tip": the fast brain chose
``remember_fact`` and the step's description was the sentence itself. Three
things then read that sentence where they should have read the action:

* the plan audit (``intent_audit``) judged the SENTENCE -- no "remember" in
  it, so "unknown", so JARVIS asked for approval;
* the approval prompt (``voice_approval``) SAID the sentence back, candidate
  secret and all: "I need your approval to jarvis is my test code is ...";
* the refusal ("not done -- it needed your approval (<the sentence>)") wrote
  it into the task log, the console and the turn's memory record.

A step is its capability and its arguments. What the user said is context
for judging it; it is never the description of what will run.

WHAT
----
:func:`describe` reads one plan step (``{"description", "capability",
"args"}``, as the orchestrator hands them to the action gate) into an
:class:`ActionDescriptor`:

* :meth:`ActionDescriptor.judged` -- for the plan audit: the capability, what
  its contract says it does (``agent_bindings.resolve_action``), its
  arguments, and the planner's description when the planner wrote one. Sent
  as it is: what leaves the Mac is redacted at the one egress seam
  (``voice_brain_lane.paid_call``), not here.
* :meth:`ActionDescriptor.said` -- for the user and for anything kept: the
  approval prompt, the refusal, the logs. Built from the capability and its
  arguments, each value through the one scrub (``voice_memory.scrub``).

A description that is only the user's own words again (the conversational
brain's one-step "reflex": the step's goal IS what was heard) is not a
description: where a capability says what runs, it is left out of both.

Pure apart from the contract lookup; NEVER raises.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional, Tuple

logger = logging.getLogger(__name__)

#: The most of one value that is said or logged.
_VALUE_CHARS = 200
#: What stands for a value that could not be read for secrets.
UNREADABLE = "something I could not check for secrets"

_WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)


def _words(text: Any) -> Tuple[str, ...]:
    return tuple(w.lower() for w in _WORD_RE.findall(str(text or "")))


def same_words(description: str, said: Optional[str]) -> bool:
    """Is *description* nothing but the user's own words again? The words
    of one, in order, are all of the other -- or the description is a run of
    words inside what was said (the wake word dropped from it)."""
    a, b = _words(description), _words(said)
    if not a or not b:
        return False
    if a == b:
        return True
    if len(a) > len(b):
        return False
    return any(b[i:i + len(a)] == a for i in range(len(b) - len(a) + 1))


def scrubbed(text: str, *, beside: Tuple[Any, ...] = ()) -> str:
    """*text* as it may be said, logged or kept: one line, through the one
    scrub (``voice_memory.scrub``), bounded. What cannot be read is not said.

    A secret is a secret wherever it is said again: what the user's own words
    of this command named as one (``command_identity.command_words``), and
    what the texts *beside* this one name (the same step's other values, its
    reason), go from this text too -- a reason that repeats the digits
    without calling them a code does not say them."""
    text = " ".join(str(text or "").split())
    if not text:
        return ""
    try:
        from backend.core.command_identity import command_words
        from backend.core.voice_memory import scrub, secret_values
        clean, _ = scrub(text, secret_values(text, command_words.get() or "", *beside))
    except Exception:  # noqa: BLE001 -- unread is unsaid
        logger.warning("[ActionDescriptor] a value could not be checked for secrets; not said", exc_info=True)
        clean = ""
    clean = " ".join(clean.split())
    if not clean:
        return UNREADABLE
    return clean if len(clean) <= _VALUE_CHARS else clean[:_VALUE_CHARS].rstrip() + "..."


def _plain(value: Any) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    except (TypeError, ValueError):
        return str(value)


def _summary_of(capability: str) -> str:
    """What the action's own contract says it does ("" when it has none)."""
    if not capability:
        return ""
    try:
        from backend.core import agent_bindings
        contract = getattr(agent_bindings.resolve_action(capability), "contract", None)
        return " ".join(str(getattr(contract, "summary", "") or "").split())
    except Exception:  # noqa: BLE001 -- an action nobody declared has no summary
        logger.debug("[ActionDescriptor] no contract for %s", capability, exc_info=True)
        return ""


@dataclass(frozen=True)
class ActionDescriptor:
    """One planned step, as what it would do."""

    #: The capability that would run ("" for a step no capability was named for).
    capability: str = ""
    #: The capability's own summary of what it does.
    summary: str = ""
    #: Its arguments, in the order given: (name, value as text).
    args: Tuple[Tuple[str, str], ...] = ()
    #: The planner's description of the step ("" when it had none, or when it
    #: was only the user's own words again).
    description: str = ""

    @property
    def label(self) -> str:
        """The capability as it is said: ``remember_fact`` -> "remember fact"."""
        return " ".join(self.capability.replace("_", " ").split())

    def judged(self) -> str:
        """The step as the plan audit reads it: what would run, then how the
        planner put it."""
        if not self.capability:
            return self.description
        parts = [f"{self.capability}: {self.summary}" if self.summary else self.capability]
        if self.args:
            parts.append("arguments: " + json.dumps(dict(self.args), ensure_ascii=False))
        if self.description:
            parts.append(f"planned as: {self.description}")
        return " | ".join(parts)

    def said(self) -> str:
        """The step as the user is asked about it, and as it is logged and
        kept: from the capability and its arguments, every value scrubbed."""
        beside = tuple(value for _, value in self.args) + (self.description,)
        values = [(name.replace("_", " "), scrubbed(value, beside=beside))
                  for name, value in self.args if str(value).strip()]
        if self.capability and values:
            if len(values) == 1:
                return f"{self.label}: {values[0][1]}"
            return f"{self.label} -- " + "; ".join(f"{name}: {value}" for name, value in values)
        if self.description:
            return scrubbed(self.description, beside=beside)
        return self.label or "do something I can't describe"


def describe(item: Any, *, description: Optional[str] = None, words: Optional[str] = None) -> ActionDescriptor:
    """*item* (one plan step: a dict with ``capability`` and ``args``, or a
    bare string) as its descriptor. *description*: how the planner put the
    step, when the caller has already read it out of the item (the action
    gate has, whatever planner wrote it); else the item's own
    ``description``/``goal``. *words*: what the user said (default: this
    command's, ``command_identity.command_words``). NEVER raises."""
    try:
        if words is None:
            from backend.core.command_identity import command_words
            words = command_words.get()
    except Exception:  # noqa: BLE001
        words = None
    try:
        if not isinstance(item, Mapping):
            # No capability to stand for it: the words are all there is of the step.
            return ActionDescriptor(description=" ".join(str(description if description is not None
                                                             else (item or "")).split()))
        capability = str(item.get("capability") or "").strip()
        raw_args = item.get("args")
        args: Dict[str, Any] = dict(raw_args) if isinstance(raw_args, Mapping) else {}
        if description is None:
            description = next((str(item[k]) for k in ("description", "goal", "action", "step")
                                if isinstance(item.get(k), str) and str(item[k]).strip()), "")
        description = " ".join(str(description or "").split())
        if capability and same_words(description, words):
            description = ""                # the capability says what runs; the sentence only says what was heard
        # Arguments are kept whatever they hold: they are what the capability
        # is given, and each is scrubbed where it is said (:meth:`said`).
        kept = tuple((str(k), _plain(v)) for k, v in args.items() if v not in (None, "", [], {}))
        return ActionDescriptor(capability=capability, summary=_summary_of(capability), args=kept,
                                description=description)
    except Exception:  # noqa: BLE001 -- an unreadable step is described as nothing, and asked about
        logger.warning("[ActionDescriptor] a step could not be described", exc_info=True)
        return ActionDescriptor()

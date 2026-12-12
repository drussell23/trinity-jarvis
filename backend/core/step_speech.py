"""What a finished step says for itself -- and when that may be said to the
user as it is, with no model asked to say it again.

After a single step that did the whole request, a model was asked to put the
outcome into words: one to two seconds, to restate a sentence the step had
already written (the hands' own verified summary; "TextEdit is open."). A
step now returns a typed contract with its result::

    result["speech"] = {"spoken_summary": ..., "is_user_ready": ..., "requires_synthesis": ...}

and the turn says ``spoken_summary`` itself (:func:`line`) only when ALL of
this holds, decided here in code:

* the step says its words are FOR the user (``is_user_ready``) and that
  nothing else has to be worked into them (``requires_synthesis`` false);
* the step succeeded, and it is the only thing that was attempted (the
  caller's part: no failure, no skipped step, nothing else to merge);
* the words pass :func:`sayable` -- the one scrub (``voice_memory.scrub``)
  takes nothing out of them, they carry no secret placeholder and no
  redaction mark, and they are a sentence: no JSON, no markup, no line
  breaks, within the bound a spoken line has.

Anything else is put into words by the model, as before. A contract is a
claim by the step; whether its words are safe to say is never the step's to
decide.
"""
from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional

logger = logging.getLogger(__name__)

#: The key of a step's result that carries its contract.
KEY = "speech"

#: Characters that are structure, not speech: a line carrying one is data
#: (JSON, a list, markup, a placeholder), and data is put into words by a model.
_STRUCTURE = re.compile(r"[{}\[\]<>`|\\\r\n\t]")


def max_chars() -> int:
    """How long a line said as it is may be (``JARVIS_STEP_SPEECH_MAX_CHARS``):
    a spoken sentence or two; anything longer is a report to be summarised."""
    try:
        return max(16, int(os.environ.get("JARVIS_STEP_SPEECH_MAX_CHARS", "240")))
    except (TypeError, ValueError):
        return 240


@dataclass(frozen=True)
class StepSpeechContract:
    """What a step says of its own outcome."""

    #: The outcome in words, as the step wrote them.
    spoken_summary: str
    #: Written to be said to the user as it is (not a record, not a log line).
    is_user_ready: bool = False
    #: Other results or failures must be worked into it before it is said.
    requires_synthesis: bool = True

    def as_dict(self) -> Dict[str, Any]:
        return {"spoken_summary": self.spoken_summary, "is_user_ready": bool(self.is_user_ready),
                "requires_synthesis": bool(self.requires_synthesis)}


def attach(result: Dict[str, Any], spoken_summary: str, *, is_user_ready: bool,
           requires_synthesis: bool = False) -> Dict[str, Any]:
    """*result* with its contract (the same dict, for a handler's one line).
    The words are kept AS WRITTEN: whether they are a sentence (no line
    breaks, no structure) is :func:`sayable`'s to read, not to be tidied away here."""
    result[KEY] = StepSpeechContract(str(spoken_summary or "").strip(), bool(is_user_ready),
                                     bool(requires_synthesis)).as_dict()
    return result


def of_result(result: Any) -> Optional[StepSpeechContract]:
    """The contract a step's result carries; None when it carries none, or
    one that is not exactly its three typed fields (a contract half-given
    claims nothing)."""
    said = result.get(KEY) if isinstance(result, Mapping) else None
    if not isinstance(said, Mapping):
        return None
    text, ready, synthesis = said.get("spoken_summary"), said.get("is_user_ready"), said.get("requires_synthesis")
    if not isinstance(text, str) or not isinstance(ready, bool) or not isinstance(synthesis, bool):
        return None
    return StepSpeechContract(text, ready, synthesis)


def sayable(text: Any) -> str:
    """*text* as it may be said with no model in between, or "" when it may
    not: the one scrub removes nothing from it, and it is a spoken sentence.
    NEVER raises (a text that cannot be checked is not said)."""
    if not isinstance(text, str):
        return ""
    line = " ".join(text.split())
    if not line or len(line) > max_chars() or _STRUCTURE.search(text.strip()) or not any(c.isalpha() for c in line):
        return ""
    # (A vault placeholder ``[[secret:...]]`` and a redaction mark ``[REDACTED]``
    # are structure by their brackets: never said.)
    try:
        from backend.core.voice_memory import scrub

        kept, removed = scrub(line)
    except Exception as exc:  # noqa: BLE001 -- unchecked: not said
        logger.debug("[StepSpeech] a line could not be scrubbed (%r): a model says it", exc)
        return ""
    return line if not removed and kept == line else ""


def line(result: Any) -> str:
    """What to say for a step that returned *result*, with no model: its
    contract's words when the contract and the words allow it (see the
    module's rules); "" when a model must say it. The caller answers for the
    rest of the turn: that this step is all that was attempted."""
    contract = of_result(result)
    if contract is None or not contract.is_user_ready or contract.requires_synthesis:
        return ""
    if not (isinstance(result, Mapping) and result.get("success") is True):
        return ""
    return sayable(contract.spoken_summary)


__all__ = ["KEY", "StepSpeechContract", "attach", "line", "max_chars", "of_result", "sayable"]

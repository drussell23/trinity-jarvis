"""
backchannel - is what the user just said a request, or only a sign they are listening?

WHY
---
People say "yeah", "uh-huh", "right" WHILE someone is talking to them. To the
Mac's ears that is an onset over JARVIS's voice like any other: the daemon
may stop him for it, and its words then arrive as a turn -- so JARVIS broke
off mid-sentence and answered "uh-huh" as if it were a command. Nothing
between the recogniser and the command pipeline asked what the words WERE.

WHAT
----
:func:`read` reads an utterance's words -- a partial transcript while the
user is still speaking, or the final one -- and says whether they are only
an acknowledgement: every word of it belongs to a phrase people use to show
they are following (:func:`phrases`), it is short, and JARVIS had not just
asked something (after a question, "yeah" is the answer, and an answer is a
turn). It is a table lookup over a handful of words: it costs microseconds,
so it can be asked again on every partial.

What is done about an acknowledgement is the voice loop's
(``backend.audio.mac_voice_loop``):

* an onset the daemon is HOLDING for a verdict whose words so far only
  acknowledge is answered ``resume`` -- JARVIS's voice never stops;
* a turn that only acknowledges and interrupted nothing is not a command;
* a turn that only acknowledges but DID stop JARVIS (the daemon decides a
  stop from the signal, before any word exists) goes on with what was cut:
  the rest of the reply is said, an interrupted task carries on
  (``backend.core.voice_two_brain``).

Anything else -- "stop", "no", "wait", a name, a sentence -- is a request,
and barge-in works as it always has. When in doubt it is a request: wrongly
going on over someone who asked for something is worse than wrongly stopping.

Configuration:
  JARVIS_VOICE_BACKCHANNEL_ENABLED     false: every utterance is a request (true)
  JARVIS_VOICE_BACKCHANNEL_PHRASES     the acknowledging phrases, comma-separated (replaces the built-in list)
  JARVIS_VOICE_BACKCHANNEL_MAX_WORDS   more words than this is a request (5)
  JARVIS_VOICE_BACKCHANNEL_MAX_MS      speech longer than this is a request (1500)

Python 3.9+. Nothing here raises.
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, Optional, Tuple

logger = logging.getLogger(__name__)

ENABLED_ENV = "JARVIS_VOICE_BACKCHANNEL_ENABLED"
PHRASES_ENV = "JARVIS_VOICE_BACKCHANNEL_PHRASES"
MAX_WORDS_ENV = "JARVIS_VOICE_BACKCHANNEL_MAX_WORDS"
MAX_MS_ENV = "JARVIS_VOICE_BACKCHANNEL_MAX_MS"

ACKNOWLEDGEMENT = "acknowledgement"
REQUEST = "request"

#: What English speakers say to show they are following (the list an operator
#: who speaks otherwise replaces: ``JARVIS_VOICE_BACKCHANNEL_PHRASES``). None
#: of them asks for anything, objects, or names anyone.
_DEFAULT_PHRASES = (
    "yeah", "yep", "yup", "yes", "uh huh", "mm hmm", "mhm", "mm", "hmm", "hm", "right", "okay", "ok",
    "sure", "got it", "i see", "alright", "all right", "cool", "nice", "wow", "oh", "ah", "exactly",
    "true", "gotcha", "makes sense", "of course", "interesting", "really", "great", "good",
)
_DEFAULT_MAX_WORDS = 5
_DEFAULT_MAX_MS = 1500.0

#: The parsed phrase table, kept while the setting it was read from stands.
_TABLE: Tuple[Optional[str], FrozenSet[Tuple[str, ...]], int] = (None, frozenset(), 0)


@dataclass(frozen=True)
class Reading:
    """What an utterance's words are."""
    kind: str               # ACKNOWLEDGEMENT | REQUEST
    reason: str             # why, in a few words (for the log and the turn's record)
    words: int = 0

    @property
    def acknowledges(self) -> bool:
        return self.kind == ACKNOWLEDGEMENT


def enabled() -> bool:
    return (os.environ.get(ENABLED_ENV) or "true").strip().lower() not in ("0", "false", "no", "off")


def _number(name: str, default: float, least: float) -> float:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        return max(least, float(raw))
    except ValueError:
        logger.warning("[Backchannel] invalid %s=%r; using %s", name, raw, default)
        return default


def _words(text: Any) -> Tuple[str, ...]:
    """*text* as the recogniser spells it (the ASR context's own
    normalisation: lower-case words, punctuation dropped)."""
    from backend.voice.asr_context import normalize_phrase
    return tuple(normalize_phrase(text).split())


def phrases() -> FrozenSet[Tuple[str, ...]]:
    """The acknowledging phrases, each as its words. Parsed once per value of
    the setting."""
    global _TABLE
    raw = os.environ.get(PHRASES_ENV)
    if _TABLE[0] != (raw or "") or not _TABLE[1]:
        listed = [p for p in (raw or "").split(",") if p.strip()] or list(_DEFAULT_PHRASES)
        table = frozenset(w for w in (_words(p) for p in listed) if w)
        _TABLE = (raw or "", table, max((len(p) for p in table), default=0))
    return _TABLE[1]


def _covered(words: Tuple[str, ...]) -> bool:
    """Is *words* made only of acknowledging phrases, end to end? (Longest
    phrase first at each word: "all right" before "all".)"""
    table, longest = phrases(), _TABLE[2]
    at = 0
    while at < len(words):
        for size in range(min(longest, len(words) - at), 0, -1):
            if words[at:at + size] in table:
                at += size
                break
        else:
            return False
    return bool(words)


def read(text: Any, *, speech_ms: Optional[float] = None, asked: bool = False) -> Reading:
    """What *text* is. *speech_ms*: how long the user spoke, when known.
    *asked*: JARVIS had just asked the user something -- then even "yeah" is
    an answer. NEVER raises: what cannot be read is a request."""
    try:
        if not enabled():
            return Reading(REQUEST, "the acknowledgement filter is off")
        words = _words(text)
        if not words:
            return Reading(REQUEST, "no words")
        if asked:
            return Reading(REQUEST, "JARVIS had asked a question: this answers it", len(words))
        if len(words) > max_words():
            return Reading(REQUEST, "too many words to be only an acknowledgement", len(words))
        if isinstance(speech_ms, (int, float)) and not isinstance(speech_ms, bool) \
                and speech_ms > _number(MAX_MS_ENV, _DEFAULT_MAX_MS, 1.0):
            return Reading(REQUEST, "spoken for too long to be only an acknowledgement", len(words))
        if not _covered(words):
            return Reading(REQUEST, "it says more than that it is listening", len(words))
        return Reading(ACKNOWLEDGEMENT, "every word of it only acknowledges", len(words))
    except Exception:  # noqa: BLE001 -- unread, it is a request
        logger.debug("[Backchannel] could not read %r", text, exc_info=True)
        return Reading(REQUEST, "could not be read")


def max_words() -> int:
    """How many words a reply that only follows along can have
    (``JARVIS_VOICE_BACKCHANNEL_MAX_WORDS``): also how long an answer to a
    question is (``voice.addressee``)."""
    return int(_number(MAX_WORDS_ENV, _DEFAULT_MAX_WORDS, 1))


def asks(line: Any) -> bool:
    """Does *line* -- the last thing JARVIS said -- ask the user something?"""
    return str(line or "").rstrip().rstrip("\"'”’)").endswith("?")


def status() -> Dict[str, Any]:
    return {"enabled": enabled(), "phrases": len(phrases()),
            "max_words": int(_number(MAX_WORDS_ENV, _DEFAULT_MAX_WORDS, 1)),
            "max_ms": _number(MAX_MS_ENV, _DEFAULT_MAX_MS, 1.0)}


__all__ = ["ACKNOWLEDGEMENT", "ENABLED_ENV", "MAX_MS_ENV", "MAX_WORDS_ENV", "PHRASES_ENV", "REQUEST", "Reading",
           "asks", "enabled", "phrases", "read", "status"]

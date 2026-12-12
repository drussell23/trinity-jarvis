"""
conversation_grounding - JARVIS never hands the user's own words back to them as an answer.

WHY
---
A voice assistant asked for "an example" or "more detail" after the user has
explained something reaches for the nearest text that fits -- and the nearest
text is often what the user said a turn or two before. Spoken back, it sounds
like an answer and carries nothing: the user's claim, returned as JARVIS's
example (the operator's conversational spec, 2026-11-17, rule 3, from graded
voice-to-voice transcripts).

WHAT
----
Two parts, both built on the conversation the turn already carries
(``command_identity.command_conversation``: the recent turns the brains are
shown):

* **Tagged** -- :func:`user_claims` picks the user's own earlier statements
  (not the request being answered now: restating that is how a confirmation
  works), and :func:`grounding_note` puts them in the turn's notes, marked as
  THEIRS, with the rule: an elaboration answers with what they have not said
  -- a new example, a distinct fact from memory or a lookup -- or says plainly
  there is nothing to add.
* **Enforced where it is spoken** -- :func:`echo_of` judges each sentence the
  fast brain writes, before it is voiced (``speech_segments.voice_while_writing``):
  a sentence most of whose word pairs are an earlier statement of the user's
  is withheld, and the turn's trace records it. Word PAIRS, not words: "the",
  "a", "to" are shared by any two sentences; "consciousness systems" is not.

Settings (read at call time):
  JARVIS_GROUNDING_CLAIMS           earlier user statements tagged (6: the conversation the brains are shown)
  JARVIS_GROUNDING_MIN_WORDS        words a statement needs to be a claim worth tagging (5)
  JARVIS_GROUNDING_ECHO_MIN_PAIRS   word pairs a sentence needs before it can be an echo (4)
  JARVIS_GROUNDING_ECHO_SHARE       share of its word pairs found in one claim that makes it an echo (0.6)
  JARVIS_GROUNDING_REFERENCE_MIN_PAIRS  word pairs the request shares with a claim to point at it (2)
  JARVIS_DISCOURSE_OPENERS_PATH     the openers' data file (backend/config/discourse_openers.json)

Exemptions -- the user's words said back ARE the answer when the request
asks for them: a claim the request itself points at (shares word pairs with:
"what is my test project called?") is not guarded that turn; and when an
echo is found, the request is judged once (``intent_audit.asks_for_own_words``:
"what did I just say?", quoted, code-checked) -- asked, the sentence is said.

After a withheld sentence, the next one may lean on it: an opening CONNECTIVE
("So, ...") is dropped and the rest said; an opening REFERENCE to it
("That's why ...") makes it withheld too -- what it refers to was never said
(``backend/config/discourse_openers.json``).

Python 3.9+. NEVER raises.
"""
from __future__ import annotations

import json
import logging
import os
import re
import unicodedata
from pathlib import Path
from typing import Any, Iterable, List, Optional, Sequence, Set, Tuple

logger = logging.getLogger(__name__)


def _num(name: str, default: float, lo: float, hi: float) -> float:
    try:
        return min(hi, max(lo, float((os.environ.get(name) or "").strip() or default)))
    except ValueError:
        return default


def claims_kept() -> int:
    return int(_num("JARVIS_GROUNDING_CLAIMS", 6, 0, 50))


def claim_min_words() -> int:
    return int(_num("JARVIS_GROUNDING_MIN_WORDS", 5, 1, 100))


def echo_min_pairs() -> int:
    return int(_num("JARVIS_GROUNDING_ECHO_MIN_PAIRS", 4, 1, 100))


def echo_share() -> float:
    return _num("JARVIS_GROUNDING_ECHO_SHARE", 0.6, 0.0, 1.0)


def _words(text: Any) -> List[str]:
    return re.findall(r"[a-z0-9']+", unicodedata.normalize("NFKC", str(text or "")).lower())


def _pairs(words: Sequence[str]) -> Set[Tuple[str, str]]:
    return {(a, b) for a, b in zip(words, words[1:])}


def user_claims(conversation: Iterable[Any], current: str = "") -> List[str]:
    """The user's own earlier statements in *conversation* (turn dicts with
    ``role`` / ``content``), newest first, at most :func:`claims_kept` -- not
    *current* (the request being answered), and not a turn too short to
    carry a claim ("yes", "go on")."""
    now = " ".join(_words(current))
    out: List[str] = []
    for turn in reversed(list(conversation or ())):
        if not isinstance(turn, dict) or turn.get("role") != "user":
            continue
        text = str(turn.get("content") or "").strip()
        words = _words(text)
        if len(words) < claim_min_words() or " ".join(words) == now or text in out:
            continue
        out.append(text)
        if len(out) >= claims_kept():
            break
    return out


def grounding_note(claims: Sequence[str]) -> str:
    """The turn's note tagging *claims* as the user's (empty: none)."""
    if not claims:
        return ""
    listed = "\n".join(f"- \"{c}\"" for c in claims)
    return ("Said by the user earlier in this conversation -- THEIR words, not facts you found:\n"
            f"{listed}\n"
            "When they ask for an example, more detail, or what you think, answer with what they have NOT "
            "already said: a new example, a distinct fact from memory or a lookup, or say plainly that you have "
            "nothing to add. Never give their own words back to them as your answer.")


def echo_of(sentence: str, claims: Sequence[str]) -> Optional[str]:
    """The earlier statement of the user's that *sentence* only repeats, or
    None. A sentence is an echo when it has at least
    :func:`echo_min_pairs` word pairs and at least :func:`echo_share` of
    them are in one claim. Pure."""
    mine = _pairs(_words(sentence))
    if len(mine) < echo_min_pairs():
        return None
    for claim in claims:
        theirs = _pairs(_words(claim))
        if theirs and len(mine & theirs) / len(mine) >= echo_share():
            return claim
    return None


def reference_min_pairs() -> int:
    return int(_num("JARVIS_GROUNDING_REFERENCE_MIN_PAIRS", 2, 1, 100))


def _openers_path() -> Path:
    raw = (os.environ.get("JARVIS_DISCOURSE_OPENERS_PATH") or "").strip()
    return Path(raw).expanduser() if raw else Path(__file__).resolve().parents[1] / "config" / "discourse_openers.json"


def discourse_openers() -> Tuple[List[List[str]], List[List[str]]]:
    """(connectives, references) as word lists, longest first, from the data
    file (``backend/config/discourse_openers.json``); ([], []) when it cannot
    be read -- then a sentence after a withheld one is judged on its own."""
    try:
        raw = json.loads(_openers_path().read_text(encoding="utf-8"))
        if raw.get("schema") != "discourse_openers.1":
            raise ValueError(f"not discourse_openers.1: {raw.get('schema')!r}")
    except (OSError, ValueError, AttributeError) as exc:
        logger.warning("[Grounding] discourse openers not read (%s)", exc)
        return [], []

    def phrases(key: str) -> List[List[str]]:
        found = [_words(p) for p in raw.get(key) or () if _words(p)]
        return sorted(found, key=len, reverse=True)
    return phrases("connectives"), phrases("references")


def _opens_with(words: List[str], phrases: List[List[str]]) -> int:
    """How many of *words* the longest of *phrases* it opens with takes (0: none)."""
    return next((len(p) for p in phrases if words[:len(p)] == p), 0)


def referenced(request: str, claims: Sequence[str]) -> List[str]:
    """The claims *request* itself points at -- it shares at least
    :func:`reference_min_pairs` word pairs with them ("what is my test project
    called?" and "my test project is called Ghost Five"). Saying such a claim
    back answers the request; it is not parroting."""
    asked = _pairs(_words(request))
    return [c for c in claims if len(asked & _pairs(_words(c))) >= reference_min_pairs()]


class EchoGuard:
    """One turn's guard, handed to the voice (``voice_while_writing``): for
    each sentence, :meth:`revise` answers what to say -- the sentence, the
    sentence without an opener that leaned on a withheld one, or None (not
    said). See the module notes. :attr:`withheld` is what it kept back, and why."""

    def __init__(self, claims: Sequence[str], request: str = "", *, judge: Any = None) -> None:
        exempt = set(referenced(request, claims))
        self.claims = [c for c in claims if c not in exempt]
        self.request = request
        self.withheld: List[Tuple[str, str]] = []
        self._judge = judge
        self._own_words: Optional[bool] = None
        self._after_withheld = False
        self._connectives, self._references = discourse_openers() if self.claims else ([], [])

    def __bool__(self) -> bool:
        return bool(self.claims)

    async def _asked_for_own_words(self) -> bool:
        """Did the request ask for the user's own earlier words? Judged once
        per turn, and only when an echo was found (``intent_audit``)."""
        if self._own_words is None:
            try:
                from backend.core.intent_audit import asks_for_own_words

                self._own_words = await asks_for_own_words(self.request, brain=self._judge)
            except Exception:  # noqa: BLE001 -- not established: the echo stays unsaid
                logger.debug("[Grounding] recall not judged", exc_info=True)
                self._own_words = False
        return self._own_words

    def _withhold(self, sentence: str, why: str) -> None:
        self.withheld.append((sentence, why))
        self._after_withheld = True
        logger.info("[Grounding] withheld %r (%s)", sentence[:80], why[:80])
        try:
            from backend.core import turn_trace

            with turn_trace.span("echo_withheld", sentence=sentence[:120], why=why[:120]):
                pass
        except Exception:  # noqa: BLE001 -- the trace is never a reason to speak or not
            logger.debug("[Grounding] trace not recorded", exc_info=True)

    async def revise(self, sentence: str) -> Optional[str]:
        """What to say of *sentence* (None: nothing). NEVER raises: a
        sentence that cannot be judged is said as written."""
        try:
            if self._after_withheld:
                words = _words(sentence)
                taken = _opens_with(words, self._connectives)
                # A reference to the sentence not said -- at its start, or
                # right after a connective ("And also it helps") -- leaves it
                # nothing to stand on.
                if _opens_with(words[taken:], self._references):
                    self._withhold(sentence, "it refers to a sentence that was not said")
                    return None
                if taken:
                    sentence = _without_opening_words(sentence, taken)
            claim = echo_of(sentence, self.claims)
            if claim is not None and not await self._asked_for_own_words():
                self._withhold(sentence, f"only repeats the user: {claim}")
                return None
            self._after_withheld = False
            return sentence
        except Exception:  # noqa: BLE001 -- an unjudged sentence is said
            logger.debug("[Grounding] sentence not judged", exc_info=True)
            self._after_withheld = False
            return sentence


def _without_opening_words(sentence: str, count: int) -> str:
    """*sentence* without its first *count* words (and the comma after them),
    its new first letter capitalised: "So, a canary agent..." -> "A canary agent..."."""
    rest = sentence.lstrip()
    for _ in range(count):
        m = re.match(r"[^\W_]+(?:'[^\W_]+)?[\s,;:\-]*", rest, flags=re.UNICODE)
        if m is None:
            return sentence
        rest = rest[m.end():]
    return rest[:1].upper() + rest[1:] if rest else sentence


__all__ = ["EchoGuard", "claim_min_words", "claims_kept", "discourse_openers", "echo_min_pairs", "echo_of",
           "echo_share", "grounding_note", "reference_min_pairs", "referenced", "user_claims"]

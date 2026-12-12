"""addressee - was what the user just said said TO JARVIS? Decided before the drop.

WHY
---
"uh no jars that's okay", said in reply to JARVIS's own question, was dropped
as "heard, not for JARVIS" (2026-12-02). The voice loop drops a turn that does
not name JARVIS unless a conversation is "engaged" -- a command running or
speaking, or 8 s after JARVIS's voice ended -- and the name is matched as text.
Two things the loop already knew were never asked at that point: that JARVIS
had just asked the user something (``mac_voice_loop._jarvis_asked``, consulted
only after the drop), and that the recogniser had nearly heard the name (its
own word confidences and alternatives, ``voice.recognition``; its decoder's
wake readings, ``voice.wake_evidence``).

WHAT
----
:func:`judge` gives one :class:`AddresseeVerdict`, from the turn's words and
what the loop knows, in microseconds, locally, from nothing it keeps:

* ``exact_wake`` -- the name was heard: as today.
* ``open_question`` -- JARVIS is waiting on an answer. The chance that the
  turn answers it decays with the question's age (a half-life, ``question.
  half_life_s``, bounded by the confirm-back lifetime ``asr_confirm.
  lifetime_s`` -- one ceiling for both), and with the turn's length beyond a
  reply's (the backchannel's own reply length): a late, long phone sentence
  is not an answer. Only the owner's voice may answer (``needs_owner``).
* ``vocative_phonetic`` -- a word where a name is said to someone (the leading
  span after discourse markers, or the trailing slot) that the recogniser was
  UNSURE of (below the owner's own learned unsure line, ``second_hearing``)
  and that sounds like a wake name (``spoken_names.alike``, its alternatives
  included; a half-heard wake reading from the decoder counts too), and is
  not the head of a noun phrase ("in the jars": a function word -- the
  stopwords corpus, never a list written here -- binds it). Only the owner's
  voice may make it; one with little margin carries doubt, so an
  irreversible act is confirmed back (``hearing_confirm.doubt_of``).
* anything else -- not directed: dropped as today.

The verdict holds no word of what was said: its path, margin, the question's
age and why. Where something it needs cannot be read (no recognition, no
stopwords corpus, no policy) the path that needs it is closed -- never opened.

Python 3.9+, ``from __future__ import annotations``. Nothing here raises.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, Iterable, List, Mapping, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

EXACT_WAKE, OPEN_QUESTION, VOCATIVE_PHONETIC = "exact_wake", "open_question", "vocative_phonetic"
#: The paths on which a turn is taken WITHOUT its name being heard: only the
#: owner's voice may make them, and they never teach anything (``rescued``).
RESCUED = frozenset({OPEN_QUESTION, VOCATIVE_PHONETIC})


@dataclass(frozen=True)
class AddresseeVerdict:
    """Was the turn said to JARVIS, and on what evidence (no words kept)."""

    directed: bool
    #: ``exact_wake`` / ``open_question`` / ``vocative_phonetic``; "" when not directed.
    path: str = ""
    #: How far past its bar the deciding evidence was (0..1); 0 when not directed.
    margin: float = 0.0
    #: Seconds since JARVIS asked, when a question was open; None otherwise.
    prompt_age_s: Optional[float] = None
    #: Why, in words that hold none of the user's.
    why: str = ""

    @property
    def needs_owner(self) -> bool:
        """Taken without its name: only the owner's voice may make it."""
        return self.path in RESCUED


NOT_DIRECTED = AddresseeVerdict(False, why="no name, no open question, no unsure wake-like word")

_said: set = set()


def _say_once(key: str, message: str, *args: Any) -> None:
    if key not in _said:
        _said.add(key)
        logger.warning(message, *args)


def _number(found: Mapping[str, Any], key: str, *, low: float, high: Optional[float] = None,
            whole: bool = False) -> float:
    value = found[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or (whole and not isinstance(value, int)):
        raise ValueError(f"addressee.{key} is a {'whole ' if whole else ''}number")
    if value < low or (high is not None and value > high):
        raise ValueError(f"addressee.{key} is from {low}" + (f" to {high}" if high is not None else ""))
    return value


def policy() -> Optional[Dict[str, Any]]:
    """``addressee`` in the brain-selection policy, with the confirm-back
    lifetime (``asr_confirm.lifetime_s``) as the question's ceiling. None
    when it does not hold -- only the name then directs a turn, said once."""
    try:
        from backend.core import policy_file
        found = policy_file.section("addressee")
        question, span = found["question"], found["wake_span"]
        out: Dict[str, Any] = {
            "half_life_s": float(_number(question, "half_life_s", low=1e-6)),
            "min_answer_score": float(_number(question, "min_answer_score", low=0.0, high=1.0)),
            "max_leading_markers": int(_number(span, "max_leading_markers", low=0, whole=True)),
            "leading_words": int(_number(span, "leading_words", low=1, whole=True)),
            "trailing_words": int(_number(span, "trailing_words", low=0, whole=True)),
            "min_wake_alike": float(_number(found, "min_wake_alike", low=0.0, high=1.0)),
            "max_alternative_delta": float(_number(found, "max_alternative_delta", low=0.0)),
            "min_partial_progress": float(_number(found, "min_partial_progress", low=0.0, high=1.0)),
            "confirm_below_margin": float(_number(found, "confirm_below_margin", low=0.0, high=1.0)),
        }
        markers = found["discourse_markers"]
        if not isinstance(markers, list) or not all(isinstance(m, str) and m.strip() for m in markers):
            raise ValueError("addressee.discourse_markers is a list of words")
        out["discourse_markers"] = frozenset(m.strip().lower() for m in markers)
        lifetime = policy_file.section("asr_confirm")["lifetime_s"]
        if isinstance(lifetime, bool) or not isinstance(lifetime, (int, float)) or lifetime <= 0:
            raise ValueError("asr_confirm.lifetime_s (the question's ceiling) is a number above 0")
        out["question_ceiling_s"] = float(lifetime)
        return out
    except Exception as exc:  # noqa: BLE001
        _say_once("policy", "[Addressee] the addressee policy does not hold (%s): only JARVIS's name directs "
                            "a turn", exc)
        return None


def _function_words() -> Optional[FrozenSet[str]]:
    """English function words (the NLTK stopwords corpus, plain text): what
    binds a noun into a phrase. None when the corpus cannot be read -- the
    vocative path is then closed, said once."""
    global _FUNCTION_WORDS
    if _FUNCTION_WORDS is None:
        try:
            from nltk.corpus import stopwords
            _FUNCTION_WORDS = frozenset(w.lower() for w in stopwords.words("english"))
        except Exception as exc:  # noqa: BLE001
            _say_once("stopwords", "[Addressee] the stopwords corpus cannot be read (%s): an unsure wake-like "
                                   "word never directs a turn", exc)
            return None
    return _FUNCTION_WORDS


_FUNCTION_WORDS: Optional[FrozenSet[str]] = None


def _norm(word: str) -> str:
    from backend.voice.asr_context import normalize_phrase
    return normalize_phrase(word) or ""


def _markers(found: Mapping[str, Any]) -> FrozenSet[str]:
    """Discourse markers: the policy's, and every one-word acknowledging
    phrase the backchannel reads (one list for both, never copied)."""
    from backend.voice import backchannel
    acknowledging = {p[0] for p in backchannel.phrases() if len(p) == 1}
    return frozenset(found["discourse_markers"]) | frozenset(acknowledging)


def slot_positions(words: Sequence[str], found: Mapping[str, Any]) -> List[int]:
    """Where a name said to someone can sit: after up to
    ``max_leading_markers`` discourse markers, the next ``leading_words``;
    and the last ``trailing_words``. Never the middle of a sentence."""
    markers = _markers(found)
    i = 0
    while i < len(words) and i < found["max_leading_markers"] and _norm(words[i]) in markers:
        i += 1
    leading = list(range(i, min(len(words), i + found["leading_words"])))
    trailing = list(range(max(0, len(words) - found["trailing_words"]), len(words)))
    return sorted(set(leading) | set(trailing))


def _bound_as_noun(words: Sequence[str], at: int, found: Mapping[str, Any],
                   function_words: FrozenSet[str]) -> bool:
    """Is the word at *at* the head of a phrase ("in the jars", "the jars
    are")? Its neighbour before it is a function word that is not a
    discourse marker ("no jars", "uh jars" are said TO someone)."""
    if at == 0:
        return False
    before = _norm(words[at - 1])
    return before in function_words and before not in _markers(found)


def _wake_likeness(word: Any, wake_names: Iterable[str], found: Mapping[str, Any]) -> float:
    """How much the word, or any alternative the recogniser nearly heard
    for it, sounds like a wake name (0..1)."""
    from backend.core.spoken_names import alike
    heard = [str(getattr(word, "text", "") or "")]
    heard += [a.text for a in getattr(word, "alternatives", ()) or ()
              if -float(a.delta_log_prob) <= found["max_alternative_delta"]]
    best = 0.0
    for name in wake_names:
        for text in heard:
            if _norm(text):
                best = max(best, alike(_norm(text), name))
    return best


def _half_heard(readings: Iterable[Mapping[str, Any]]) -> float:
    """The decoder's own sign that it began the wake phrase and left it
    (a partial reading's largest share of the phrase), 0 when none. Its bar,
    ``min_partial_progress``, is the margin's zero (:func:`_vocative`)."""
    best = 0.0
    for r in readings or ():
        if r.get("kind") == "partial":
            try:
                best = max(best, float(r.get("progress") or 0.0))
            except (TypeError, ValueError):
                continue
    return best


def _reply_length() -> int:
    """How long a reply is, in words: the backchannel's own bound."""
    from backend.voice import backchannel
    return backchannel.max_words()


def judge(text: str, *, exact_wake: bool, recognition: Any = None, wake_readings: Sequence[Mapping[str, Any]] = (),
          question_age_s: Optional[float] = None, wake_names: Iterable[str] = (),
          unsure_below: Optional[float] = None, found: Optional[Mapping[str, Any]] = None) -> AddresseeVerdict:
    """Was *text* said to JARVIS (module docstring)? *question_age_s*: how
    long ago JARVIS asked what is still waiting for an answer; None when
    nothing is. *unsure_below*: the owner's learned unsure line for a word's
    confidence. NEVER raises: a fault is "not directed"."""
    try:
        if exact_wake:
            return AddresseeVerdict(True, EXACT_WAKE, 1.0, why="the name was heard")
        found = policy() if found is None else found
        if found is None:
            return NOT_DIRECTED
        words = [w for w in str(text or "").split() if _norm(w)]
        if not words:
            return NOT_DIRECTED
        if question_age_s is not None and 0.0 <= question_age_s <= found["question_ceiling_s"]:
            prior = 0.5 ** (question_age_s / found["half_life_s"])
            relevance = min(1.0, _reply_length() / len(words))
            score = prior * relevance
            if score >= found["min_answer_score"]:
                return AddresseeVerdict(True, OPEN_QUESTION, round(score - found["min_answer_score"], 4),
                                        round(question_age_s, 2),
                                        why=f"an answer to JARVIS's question {question_age_s:.1f} s on "
                                            f"(score {score:.2f} >= {found['min_answer_score']:.2f})")
        return _vocative(words, recognition, wake_readings, question_age_s, wake_names, unsure_below, found)
    except Exception:  # noqa: BLE001
        logger.debug("[Addressee] not judged", exc_info=True)
        return NOT_DIRECTED


def _vocative(words: Sequence[str], recognition: Any, wake_readings: Sequence[Mapping[str, Any]],
              question_age_s: Optional[float], wake_names: Iterable[str], unsure_below: Optional[float],
              found: Mapping[str, Any]) -> AddresseeVerdict:
    names = [n for n in (_norm(x) for x in wake_names) if n]
    heard = tuple(getattr(recognition, "words", ()) or ())
    if not names or unsure_below is None or len(heard) != len(words):
        return NOT_DIRECTED            # no word-by-word confidence for these words: nothing is unsure
    function_words = _function_words()
    if function_words is None:
        return NOT_DIRECTED
    half = _half_heard(wake_readings)
    # Two kinds of evidence, each past its OWN bar: the word (or an alternative
    # the recogniser nearly heard) sounding like the name, and the decoder's
    # own reading that it began the name. The verdict keeps the larger margin.
    best: Tuple[float, str] = (-1.0, "")
    for at in slot_positions(words, found):
        word = heard[at]
        if float(word.confidence) >= unsure_below or _bound_as_noun(words, at, found, function_words):
            continue
        likeness = _wake_likeness(word, names, found)
        if likeness >= found["min_wake_alike"] and likeness - found["min_wake_alike"] > best[0]:
            best = (likeness - found["min_wake_alike"],
                    f"an unsure word where a name is said sounded like JARVIS's "
                    f"({likeness:.2f} >= {found['min_wake_alike']:.2f})")
        if half and half - found["min_partial_progress"] > best[0]:
            best = (half - found["min_partial_progress"],
                    f"the recogniser began JARVIS's name ({half:.0%} of it) where an unsure word was heard")
    if best[0] < 0:
        return NOT_DIRECTED
    return AddresseeVerdict(True, VOCATIVE_PHONETIC, round(best[0], 4), question_age_s, why=best[1])


def doubtful(verdict: Any, found: Optional[Mapping[str, Any]] = None) -> bool:
    """Was the turn taken on a wake-like word with little margin? Then what
    it does that cannot be undone is confirmed back (``hearing_confirm``)."""
    if getattr(verdict, "path", "") != VOCATIVE_PHONETIC:
        return False
    found = policy() if found is None else found
    return found is None or float(getattr(verdict, "margin", 0.0)) < found["confirm_below_margin"]


def reset_for_tests() -> None:
    global _FUNCTION_WORDS
    _FUNCTION_WORDS = None
    _said.clear()


__all__ = ["AddresseeVerdict", "EXACT_WAKE", "NOT_DIRECTED", "OPEN_QUESTION", "RESCUED", "VOCATIVE_PHONETIC",
           "doubtful", "judge", "policy", "reset_for_tests", "slot_positions"]

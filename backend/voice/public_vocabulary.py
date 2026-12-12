"""
public_vocabulary - the words JARVIS's own declarations use: what may leave the user's machine as test data.

A regression test built from a real mishearing keeps the hearing's exact
structure (each word's confidence, lock state, junction, how many
alternatives) -- so its WORDS must be ones that say nothing about the person
who spoke them. A word is public here when JARVIS's own declarations already
say it -- never because a list someone wrote says so:

* the words that hold a sentence together (``spoken_names.function_words``,
  from the turn lexicon);
* the words of counting (``spoken_secrets.number_words``);
* the agents' names and wake words (``agent_registry``);
* the words of the capabilities JARVIS declares (``agent_bindings``:
  ``create_event`` says "create" and "event");
* the host's own dictionary (the policy's ``public_vocabulary.lexicon_path``),
  read so that it can name no one: a word counts only when the dictionary
  holds it in lower case AND never capitalised -- "transfer" and "reminder"
  do; "sam" / "Sam", "bob" / "Bob", "hunter" / "Hunter" are also names, and
  do not. No dictionary: only the declared words count (fewer fixtures).

Inflections count as the word (``spoken_names.same_word``: "reminders" is
"reminder"). Anything else -- a name, a place, a word JARVIS never
declared -- is not public, and a hearing that holds one makes no fixture.
Read again when a source changes (agents, bindings, lexicon). NEVER raises:
a source that cannot be read adds nothing (fewer fixtures, never a leak).
"""
from __future__ import annotations

import logging
import re
from functools import lru_cache
from pathlib import Path
from typing import FrozenSet, Iterable

logger = logging.getLogger(__name__)

_WORD = re.compile(r"[a-z]+")


def _words(texts: Iterable[str]) -> FrozenSet[str]:
    return frozenset(w for t in texts for w in _WORD.findall(str(t or "").lower()))


def words() -> FrozenSet[str]:
    """The public vocabulary now (lowercase)."""
    out = set()
    for name, read in (("function words", _function_words), ("number words", _number_words),
                       ("agents", _agent_words), ("capabilities", _capability_words),
                       ("the host dictionary", _dictionary_words)):
        try:
            out |= read()
        except Exception as exc:  # noqa: BLE001 -- a source not read adds nothing
            logger.debug("[PublicVocabulary] %s not read: %s", name, exc)
    return frozenset(out)


def _function_words() -> FrozenSet[str]:
    from backend.core.spoken_names import function_words
    return _words(function_words())


def _number_words() -> FrozenSet[str]:
    from backend.core.redaction.spoken_secrets import number_words
    return _words(number_words())


def _agent_words() -> FrozenSet[str]:
    from backend.voice.agent_registry import all_agents
    return _words(t for spec in all_agents() for t in (spec.display_name, *spec.wake_words))


def _capability_words() -> FrozenSet[str]:
    from backend.core.agent_bindings import get_agent_bindings
    return _words(c.replace("_", " ") for b in get_agent_bindings().values() for c in b.capabilities)


@lru_cache(maxsize=2)
def _dictionary_of(path: str, mtime: float) -> FrozenSet[str]:
    entries = set(Path(path).read_text(encoding="utf-8", errors="replace").split())
    lower = {e for e in entries if _WORD.fullmatch(e)}
    named = {e.lower() for e in entries if e[:1].isupper()}
    return frozenset(lower - named)


def _dictionary_words() -> FrozenSet[str]:
    from backend.core import policy_file
    path = Path(str(policy_file.section("public_vocabulary")["lexicon_path"])).expanduser()
    return _dictionary_of(str(path), path.stat().st_mtime)


def is_public(word: str, vocabulary: FrozenSet[str]) -> bool:
    """Whether *word* is in *vocabulary* (:func:`words`), however inflected."""
    from backend.core.spoken_names import endings, same_word
    w = str(word or "").strip().lower()
    if not w or not _WORD.fullmatch(w):
        return False                               # a digit, a symbol, a fused code: never public
    if w in vocabulary:
        return True
    ends = endings()
    return any(same_word(w, v, ends=ends) for v in vocabulary if v[:1] == w[:1])


def all_public(texts: Iterable[str], vocabulary: FrozenSet[str]) -> bool:
    """Whether every word of *texts* is public (an empty text has none to fail)."""
    return all(is_public(w, vocabulary) for t in texts for w in str(t or "").split())


__all__ = ["all_public", "is_public", "words"]

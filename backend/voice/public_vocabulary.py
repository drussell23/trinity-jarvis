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

ONE DICTIONARY
--------------
2026-12-28 (measured): :func:`words` built a new 209,284-word set on every
call, and the recogniser's list is rebuilt every turn -- 8 MB a turn, kept
for good by a cache keyed on which object it was (``asr_bias_tiers``). So:

* the host dictionary is read ONCE per process (:func:`_dictionary`: one
  lock, so callers that arrive together wait for the one read), and again
  only when the file itself changes; the old one is then let go;
* :func:`words` returns a :class:`Vocabulary` -- a read-only view over that
  one shared set and the few declared words it does not hold. Neither is
  copied; a rebuild allocates the few declared words, never the dictionary;
* a vocabulary says which it is by its ``key`` (:func:`key_of`) -- a digest
  of what it HOLDS: which dictionary file (as it was when read) and the
  declared words beside it, the same in any order and in any object.
"""
from __future__ import annotations

import hashlib
import logging
import re
import threading
from collections.abc import Set as AbstractSet
from pathlib import Path
from typing import Any, FrozenSet, Iterable, Iterator, NamedTuple, Optional, Set, Tuple

logger = logging.getLogger(__name__)

_WORD = re.compile(r"[a-z]+")


def _words(texts: Iterable[str]) -> FrozenSet[str]:
    return frozenset(w for t in texts for w in _WORD.findall(str(t or "").lower()))


def _digest(words: Iterable[str], under: str = "") -> str:
    """What *words* hold, whatever order they come in (*under*: what they are added to)."""
    told = hashlib.sha256(under.encode("utf-8"))
    for word in sorted(words):
        told.update(b"\n" + word.encode("utf-8"))
    return told.hexdigest()


class Vocabulary(AbstractSet):
    """The public vocabulary: the host dictionary (``base``, the ONE set every vocabulary of this
    process shares) and the declared words it does not hold (``delta``), read as one set and
    never copied into one. Read-only. ``key`` says what it holds; it has no hash of its own."""

    __slots__ = ("base", "delta", "key")

    def __init__(self, base: FrozenSet[str], delta: FrozenSet[str], key: str) -> None:
        for name, value in (("base", base), ("delta", delta), ("key", key)):
            object.__setattr__(self, name, value)

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("a vocabulary is read-only")

    def __contains__(self, word: object) -> bool:
        return word in self.base or word in self.delta

    def __iter__(self) -> Iterator[str]:
        yield from self.base
        yield from self.delta

    def __len__(self) -> int:
        return len(self.base) + len(self.delta)

    @classmethod
    def _from_iterable(cls, found: Iterable[str]) -> FrozenSet[str]:
        return frozenset(found)                    # what "&" and "|" give: a plain set of the few words asked for


def key_of(words: Iterable[str]) -> str:
    """Which vocabulary *words* is, by what it HOLDS -- never by which object it is. A
    :class:`Vocabulary` knows its own; a plain set is read through each time (pass a
    :class:`Vocabulary` for anything large)."""
    return words.key if isinstance(words, Vocabulary) else _digest(words)


class _Held(NamedTuple):
    stamp: Tuple[Any, ...]                         # which file, as it was when read: what says the words are these
    words: FrozenSet[str]


_NOTHING = _Held((), frozenset())
_lock = threading.Lock()
_held: Optional[_Held] = None                      # the one dictionary of this process
_view: Optional[Vocabulary] = None                 # the vocabulary last made


def words() -> Vocabulary:
    """The public vocabulary now (lowercase): the one shared dictionary and the declared words it
    does not hold. The same object as last time while neither has changed."""
    global _view
    held = _dictionary()
    delta = frozenset(word for word in _declared() if word not in held.words)
    with _lock:
        if _view is None or _view.base is not held.words or _view.delta != delta:
            _view = Vocabulary(held.words, delta, _digest(delta, repr(held.stamp)))
        return _view


def _declared() -> Set[str]:
    """The words JARVIS's own declarations say (a few hundred): read every time, they can change."""
    out: Set[str] = set()
    for name, read in (("function words", _function_words), ("number words", _number_words),
                       ("agents", _agent_words), ("capabilities", _capability_words)):
        try:
            out |= read()
        except Exception as exc:  # noqa: BLE001 -- a source not read adds nothing
            logger.debug("[PublicVocabulary] %s not read: %s", name, exc)
    return out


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


def _read_dictionary(path: str) -> FrozenSet[str]:
    entries = set(Path(path).read_text(encoding="utf-8", errors="replace").split())
    lower = {e for e in entries if _WORD.fullmatch(e)}
    named = {e.lower() for e in entries if e[:1].isupper()}
    return frozenset(lower - named)


def _dictionary() -> _Held:
    """The host dictionary, read once per process and again only when the file changes (the lock
    is held through the read: callers that arrive together wait for the one read). No dictionary
    that can be read: none. NEVER raises."""
    global _held
    try:
        from backend.core import policy_file
        path = Path(str(policy_file.section("public_vocabulary")["lexicon_path"])).expanduser()
        seen = path.stat()
        stamp = (str(path), seen.st_mtime_ns, seen.st_size)
        with _lock:
            if _held is None or _held.stamp != stamp:
                _held = _Held(stamp, _read_dictionary(str(path)))
            return _held
    except Exception as exc:  # noqa: BLE001 -- a source not read adds nothing
        logger.debug("[PublicVocabulary] the host dictionary not read: %s", exc)
        return _NOTHING


def is_public(word: str, vocabulary: AbstractSet) -> bool:
    """Whether *word* is in *vocabulary* (:func:`words`), however inflected."""
    from backend.core.spoken_names import endings, same_word
    w = str(word or "").strip().lower()
    if not _WORD.fullmatch(w):
        return False                               # nothing, a digit, a symbol, a fused code: never public
    if w in vocabulary:
        return True
    ends = endings()
    return any(same_word(w, v, ends=ends) for v in vocabulary if v[:1] == w[:1])


def all_public(texts: Iterable[str], vocabulary: AbstractSet) -> bool:
    """Whether every word of *texts* is public (an empty text has none to fail)."""
    return all(is_public(w, vocabulary) for t in texts for w in str(t or "").split())


__all__ = ["Vocabulary", "all_public", "is_public", "key_of", "words"]

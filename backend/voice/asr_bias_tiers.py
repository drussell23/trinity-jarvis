"""
asr_bias_tiers - which phrases the recogniser is biased with, by what the voice loop is doing.

WHY
---
2026-11-30 (live): "now's" was heard as "notes". The recogniser was biased
with ONE flat list of 256 phrases -- the assistants' names, every running
and installed app -- at ONE weight, and that weight (9) had been measured
on 2026-11-20 against the 7 wake phrases alone. Measured against the list
actually in use, it put app names into ordinary sentences ("next light" ->
"next slack", "pretty soon" -> "preview soon"). One scalar cannot serve a
name that must be heard in a noisy room and a common word that must never
be heard where it was not said.

WHAT
----
The list depends on the STATE of the voice loop, and a phrase on how easily
ordinary speech is mistaken for it. Everything is declared in the policy
(``asr_bias.tiers`` / ``asr_bias.collision``); no word is named in code.

* ``wake_only_idle`` -- nobody is talking with JARVIS: only the sources the
  policy lists for it (the assistants' names and wake phrases). The name
  keeps a strong weight, and no app name can be put into the room's speech.
* ``active_command_apps`` -- a conversation is under way (a command runs or
  speaks, or the follow-up window is open): its sources (assistants, running
  apps, remembered names, resolved and installed apps) -- LESS the damped.
* ``common_word_damped`` -- a phrase ordinary speech collides with is left
  out of every list UNLESS its app is, right now, what the policy's
  ``unless`` names (focused, or on JARVIS's own display). Said after a
  command word it is still recovered, after the fact, by
  ``backend.voice.app_rescoring``.

COLLISION
---------
:func:`collision` scores a phrase 0..1 from the host's own dictionary
(``public_vocabulary``), with no list of words:

* a word that is not an ordinary word (nor an inflection of one, by the
  policy's ``inflections``) has nothing in ordinary speech to collide with: 0;
* an ordinary word scores by its NEIGHBOURHOOD -- how many dictionary words
  are one letter away (a letter changed, dropped or added), over the
  policy's ``dense_neighbours``; a word of ``short_letters`` or fewer is
  dense by its length alone;
* a phrase scores as its LEAST colliding word (every word of it must be
  mistaken at once).

The rule is a PRIOR, and it is wrong about some words ("preview" has one
neighbour and was inserted all the same). So what a calibration MEASURED
counts beside it: a phrase the bench saw put into a sentence that did not
contain it (``asr_bias_calibration``: a record's ``inserted``) is damped
whatever its score.

Pure, blocking in its first reading of the dictionary (callers build the
list off the loop); NEVER raises from :func:`damped` / :func:`collision`.
"""
from __future__ import annotations

import hashlib
import logging
from functools import lru_cache
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger("JARVIS.AsrBiasTiers")

STATE_IDLE = "wake_only_idle"
STATE_ACTIVE = "active_command_apps"
DAMPED = "common_word_damped"
STATES = (STATE_IDLE, STATE_ACTIVE)
#: What a state's list may be built from (``AsrContextRegistry``'s inputs).
SOURCES = ("assistants", "running", "remembered", "resolved", "installed")
#: When a damped phrase is biased all the same.
CONDITIONS = ("focused", "on_ghost_display")

_said: set = set()


def _positive(found: Dict[str, Any], key: str, *, top: Optional[float] = None, whole: bool = False) -> float:
    value = found[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not value > 0:
        raise ValueError(f"{key} must be a number above 0")
    if top is not None and value > top:
        raise ValueError(f"{key} must be at most {top:g}")
    if whole and int(value) != value:
        raise ValueError(f"{key} must be a whole number")
    return float(value)


def policy() -> Dict[str, Any]:
    """``asr_bias.tiers`` and ``asr_bias.collision``, validated. Raises
    ``ValueError`` / ``KeyError`` when they do not hold: then there are no
    tiers, and the caller says so."""
    from backend.core import policy_file

    section = policy_file.section("asr_bias") or {}
    tiers, coll = dict(section["tiers"]), dict(section["collision"])
    states: Dict[str, List[str]] = {}
    for state in STATES:
        sources = [str(s) for s in dict(tiers[state])["sources"]]
        if not sources or set(sources) - set(SOURCES):
            raise ValueError(f"tiers.{state}.sources must name some of {list(SOURCES)}")
        states[state] = sources
    unless = [str(c) for c in dict(tiers[DAMPED])["unless"]]
    if set(unless) - set(CONDITIONS):
        raise ValueError(f"tiers.{DAMPED}.unless names only {list(CONDITIONS)}")
    inflections = [str(s) for s in coll["inflections"]]
    if any(not s.isalpha() for s in inflections):
        raise ValueError("collision.inflections are letter suffixes")
    return {"states": states, "unless": frozenset(unless),
            "inflections": tuple(sorted(set(inflections), key=lambda s: (-len(s), s))),
            "short_letters": int(_positive(coll, "short_letters", whole=True)),
            "dense_neighbours": int(_positive(coll, "dense_neighbours", whole=True)),
            "damp_at": _positive(coll, "damp_at", top=1.0)}


def policy_or_none() -> Optional[Dict[str, Any]]:
    """:func:`policy`, or None -- said once per reason -- when it does not
    hold: the caller then builds no tiers."""
    try:
        return policy()
    except Exception as exc:  # noqa: BLE001
        why = f"{type(exc).__name__}: {exc}"
        if why not in _said:
            _said.add(why)
            logger.warning("[AsrBiasTiers] asr_bias.tiers / collision do not hold (%s): no tiers", why)
        return None


def lexicon() -> FrozenSet[str]:
    """The host's ordinary words (``public_vocabulary.words``). Blocking the
    first time it is read."""
    from backend.voice import public_vocabulary
    return public_vocabulary.words()


@lru_cache(maxsize=8)
def _alphabet(lexicon_id: int) -> Tuple[str, ...]:
    """The letters the dictionary's own words are written with."""
    return tuple(sorted({letter for word in _LEXICONS[lexicon_id] for letter in word if letter.isalpha()}))


@lru_cache(maxsize=4096)
def _variants(word: str, lexicon_id: int) -> FrozenSet[str]:
    """The dictionary's words one letter away from *word*."""
    words = _LEXICONS[lexicon_id]
    seen = set()
    for i in range(len(word) + 1):
        for letter in _alphabet(lexicon_id):
            seen.add(word[:i] + letter + word[i:])                       # a letter added
            if i < len(word):
                seen.add(word[:i] + letter + word[i + 1:])               # a letter changed
        if i < len(word):
            seen.add(word[:i] + word[i + 1:])                            # a letter dropped
    seen.discard(word)
    return frozenset(candidate for candidate in seen if candidate in words)


#: The lexicons neighbours were counted in, by identity (a frozenset is not
#: hashed for every cache lookup).
_LEXICONS: Dict[int, FrozenSet[str]] = {}


def neighbour_words(word: str, words: FrozenSet[str]) -> FrozenSet[str]:
    """The words of *words* one letter away from *word* (a letter changed,
    dropped or added)."""
    _LEXICONS.setdefault(id(words), words)
    return _variants(str(word), id(words))


def neighbours(word: str, words: FrozenSet[str]) -> int:
    """How many of *words* are one letter away from *word*."""
    return len(neighbour_words(word, words))


def base_form(word: str, words: FrozenSet[str], inflections: Sequence[str]) -> str:
    """*word* as the dictionary holds it: itself, or itself less one of
    *inflections* (longest first); '' when it is not an ordinary word."""
    if word in words:
        return word
    for suffix in inflections:
        stem = word[: -len(suffix)]
        if word.endswith(suffix) and stem in words:
            return stem
    return ""


def collision(phrase: str, words: FrozenSet[str], found: Dict[str, Any]) -> float:
    """How easily ordinary speech is mistaken for *phrase*, 0..1 (module
    docstring). An empty phrase collides with nothing."""
    scores: List[float] = []
    for word in str(phrase or "").split():
        base = base_form(word, words, found["inflections"])
        if not base:
            return 0.0
        if len(base) <= found["short_letters"]:
            scores.append(1.0)
        else:
            scores.append(min(1.0, neighbours(base, words) / found["dense_neighbours"]))
    return min(scores) if scores else 0.0


def damped(phrase: str, words: FrozenSet[str], found: Dict[str, Any],
           measured: Iterable[str] = ()) -> bool:
    """Is *phrase* left out unless its app is focused or on JARVIS's display?
    Measured (a calibration saw it inserted), or scored at ``damp_at`` or above."""
    return phrase in set(measured) or collision(phrase, words, found) >= found["damp_at"]


@lru_cache(maxsize=4)
def _spelling(lexicon_id: int) -> Tuple[Tuple[str, ...], Dict[str, Tuple[str, ...]]]:
    """How the dictionary's words are spelled: the pairs of letters a word
    begins with, and after each pair of letters, the letters (or the word's
    end, '') that follow it somewhere."""
    starts, after = set(), {}
    for word in _LEXICONS[lexicon_id]:
        if len(word) < 3 or not word.isalpha():
            continue
        starts.add(word[:2])
        for i in range(2, len(word) + 1):
            after.setdefault(word[i - 2:i], set()).add(word[i] if i < len(word) else "")
    return tuple(sorted(starts)), {k: tuple(sorted(v)) for k, v in after.items()}


def _made_up_word(seed: str, lexicon_id: int, least: int, most: int) -> str:
    """One word spelled the way the dictionary's words are, letter by letter,
    each choice drawn from a hash of *seed*."""
    starts, after = _spelling(lexicon_id)
    if not starts:
        return ""
    stream = hashlib.sha256(seed.encode("utf-8")).digest()
    word = starts[stream[0] % len(starts)]
    step = 1
    while len(word) < most:
        options = after.get(word[-2:], ("",))
        if len(word) < least:
            options = tuple(o for o in options if o) or options
        choice = options[stream[step % len(stream)] % len(options)]
        step += 1
        if not choice:
            break
        word += choice
    return word


def synthetic_names(count: int, words: Optional[FrozenSet[str]] = None) -> List[str]:
    """*count* made-up names, the same every time for the same dictionary:
    what a bench puts where the user's remembered names would be, so the
    list is measured at its real size without the memory being opened. Each
    is spelled the way the dictionary's own words are (the letters that
    follow each pair of letters in it), drawn from a hash -- no name is
    anybody's, and none is a word of the dictionary. Their lengths span the
    dictionary's shortest and longest quartile of word lengths."""
    words = words if words is not None else lexicon()
    _LEXICONS.setdefault(id(words), words)
    lengths = sorted(len(w) for w in words if w.isalpha())
    if not lengths:
        return []
    least, most = lengths[len(lengths) // 4], lengths[(3 * len(lengths)) // 4]
    out: List[str] = []
    seen = set()
    i = 0
    while len(out) < max(int(count), 0) and i < 64 * (int(count) + 1):
        name = _made_up_word(f"asr-bias-memory-slot-{i}", id(words), least, most)
        i += 1
        if len(name) < least or name in seen or name in words:
            continue
        seen.add(name)
        out.append(name)
    return out


__all__ = ["CONDITIONS", "DAMPED", "SOURCES", "STATES", "STATE_ACTIVE", "STATE_IDLE", "base_form", "collision",
           "damped", "lexicon", "neighbour_words", "neighbours", "policy", "policy_or_none", "synthetic_names"]

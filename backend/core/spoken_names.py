"""
spoken_names - whether the name an action acts on is one the user SAID.

WHY
---
Speech recognition mishears names. 2026-11-17, 08:25: "Brenden" was heard as
"branded", the planner wrote "Brandon", and a message went to Brandon Chavira.
``recipient_resolution`` (PR 1) stopped that for messages: a person the user
did not name is never taken for one they did. The same coercion reaches every
other thing an action can act on -- "close sporty fly" read as Spotify, a
file, a window -- and nothing checked those against the user's words.

WHAT
----
:func:`heard_as` compares a name an action would act on with what the user
said:

* ``SAID`` -- the user said it: the whole name however speech split it
  ("text edit" is TextEdit: ``action_contract.name_key``), or one of its words
  ("word" for Microsoft Word, "dogs" for the window "dogs - Google Search").
  A word that only holds a sentence together -- "the", "my", "for", "um" --
  never names anything: those are the turn lexicon's dangling-head and
  leading words (``backend/config/turn_lexicon.json``, the language data the
  endpointer already reads), not a list kept here.
* ``ALIKE`` -- the user did not say it, but something they said sounds like
  it or is spelled like it (Double Metaphone, rapidfuzz: :func:`alike`):
  "sporty fly" for Spotify. The name was read from a mishearing.
* ``UNSPOKEN`` -- nothing the user said is like it: the name was chosen from
  what the request MEANS ("a browser" -> Safari, "that file" -> the report in
  front), not from a word that was misheard.

Two things are never a mishearing of a name:

* **What the user DICTATED.** The words a step carries as content -- the
  text to type, the message to send, quoted in its other arguments -- were
  said to be written down, not to name anything. 2026-11-23 12:33: "keep
  live test one and add under that text i love dogs" -- the step's app was
  TextEdit, and "text i love" (two of its three words dictation) was taken
  for a mishearing of it. A run of words that touches the dictated content
  is not a candidate (:class:`Spoken` ``content``).
* **What is already in front of the user.** A name that only sounds like
  what was said, and names the app in front right now, was heard right
  enough: the user is looking at it (:func:`in_front`). 2026-11-23 12:32:
  "in texas edit write i love dogs", with TextEdit in front.

Who decides what to do with ``ALIKE`` is the action's risk tier, judged once
by the plan audit (``intent_audit``): a step that only reads may act on what
was plausibly meant; a step that changes anything asks first
(:func:`question`) -- ``agentic_safety_gate`` before a plan runs, and an
executor that resolves its own target (the close route) before it acts.

Python 3.9+. NEVER raises.
"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, FrozenSet, Iterable, List, Optional, Sequence, Tuple

from backend.core.action_contract import NAMED_KINDS as KINDS

logger = logging.getLogger(__name__)

SAID = "said"
ALIKE = "alike"
UNSPOKEN = "unspoken"

#: The kinds of thing an action argument can name (``ActionContract.names``).
APP, WINDOW, FILE, PERSON = KINDS
#: How a question names what the action was for.
_KIND_WORDS = {APP: "the app", WINDOW: "the window", FILE: "the file", PERSON: ""}


def _number(name: str, default: float, low: float, high: float) -> float:
    try:
        return min(high, max(low, float((os.environ.get(name) or "").strip() or default)))
    except ValueError:
        return default


def similarity_floor() -> float:
    """How alike in spelling (0..1) a word the user said must be to a name for
    the name to have been read from it (``JARVIS_SPOKEN_NAME_SIMILARITY_MIN``);
    a word that SOUNDS the same is alike whatever its spelling."""
    return _number("JARVIS_SPOKEN_NAME_SIMILARITY_MIN", 0.7, 0.0, 1.0)


def phonetic_min_chars() -> int:
    """The shortest word compared by sound (``JARVIS_SPOKEN_NAME_PHONETIC_MIN_CHARS``):
    shorter ones share codes by chance."""
    return int(_number("JARVIS_SPOKEN_NAME_PHONETIC_MIN_CHARS", 3, 1, 12))


@dataclass(frozen=True)
class Heard:
    state: str                 # SAID | ALIKE | UNSPOKEN
    name: str
    #: The user's words the name sounds like (ALIKE), or that named it (SAID).
    heard: str = ""


@lru_cache(maxsize=8192)
def _phonetic(word: str) -> Tuple[str, str]:
    """A word's Double Metaphone codes -- a pure function of the word, kept."""
    from backend.voice_unlock.jarvis_command_handler import PhoneticEncoder

    return PhoneticEncoder.encode(word)


def alike(a: str, b: str, *, phonetic_min: Optional[int] = None) -> float:
    """How alike two words (or names run together) are: 1.0 when they sound
    the same (a shared Double Metaphone code), else their spelling similarity.
    *phonetic_min*: :func:`phonetic_min_chars`, when the caller read it already."""
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if min(len(a), len(b)) >= (phonetic_min if phonetic_min is not None else phonetic_min_chars()):
        pa, pb = _phonetic(a), _phonetic(b)
        if {c for c in pa if c} & {c for c in pb if c}:
            return 1.0
    return _ratio()(a, b) / 100.0


def _words_of(text: str) -> List[str]:
    return [w for w in (t.strip(".,;:!?\"'()").lower() for t in (text or "").split()) if w]


def words_alike(a: str, b: str) -> float:
    """How alike two PHRASES sound, word by word (0..1): the share of their
    words that line up in order -- twice the longest run of word pairs each
    :func:`alike` at the :func:`similarity_floor`, over both lengths -- so a
    phrase that only BEGINS the same way scores by how little else of it is
    the same. 1.0 for the same words, however they are spaced ("note pad",
    "notepad"). :func:`alike` reads a whole phrase by its first sounds only
    (Double Metaphone keeps a few): "transfer" and "transfer all my money to
    Bob" share a code, and are not alike as phrases."""
    wa, wb = _words_of(a), _words_of(b)
    if not wa or not wb:
        return 0.0
    if "".join(wa) == "".join(wb):
        return 1.0
    floor, pm = similarity_floor(), phonetic_min_chars()
    run = [[0] * (len(wb) + 1) for _ in range(len(wa) + 1)]
    for i, x in enumerate(wa, 1):
        for j, y in enumerate(wb, 1):
            run[i][j] = (run[i - 1][j - 1] + 1 if alike(x, y, phonetic_min=pm) >= floor
                         else max(run[i - 1][j], run[i][j - 1]))
    return 2.0 * run[len(wa)][len(wb)] / (len(wa) + len(wb))


@lru_cache(maxsize=1)
def _ratio() -> Any:
    from rapidfuzz import fuzz

    return fuzz.ratio


@lru_cache(maxsize=4)
def _function_words_of(path: str, mtime: float) -> FrozenSet[str]:
    from backend.voice import turn_lexicon

    lexicon = turn_lexicon.build() or {}
    words = set()
    for head in lexicon.get("dangling_heads") or ():
        words.update(w for w in head.get("words") or () if " " not in w)
    words.update(w for w in lexicon.get("leading") or () if " " not in w)
    return frozenset(words)


_DATA = Path(__file__).resolve().parents[1] / "config" / "spoken_names.json"


def data_path() -> Path:
    raw = (os.environ.get("JARVIS_SPOKEN_NAMES_PATH") or "").strip()
    return Path(raw).expanduser() if raw else _DATA


@lru_cache(maxsize=4)
def _endings_of(path: str, mtime: float) -> Tuple[str, ...]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or raw.get("schema") != "spoken_names.1":
        raise ValueError(f"{path} is not spoken_names.1")
    from backend.core.action_contract import _tokens

    out = []
    for ending in raw.get("endings") or ():
        joined = "".join(_tokens(ending))           # as a word's tokens spell it ("'s" -> "s")
        if joined and joined not in out:
            out.append(joined)
    return tuple(out)


def endings() -> Tuple[str, ...]:
    """Endings that leave a word the same word (``backend/config/spoken_names.json``,
    or ``JARVIS_SPOKEN_NAMES_PATH``) -- read again when the file changes."""
    try:
        path = data_path()
        return _endings_of(str(path), path.stat().st_mtime)
    except Exception as exc:  # noqa: BLE001 -- no data: a word is only itself
        logger.debug("[SpokenNames] endings not read: %s", exc)
        return ()


def same_word(a: str, b: str, *, ends: Optional[Sequence[str]] = None) -> bool:
    """Whether *a* and *b* are one word, however inflected (:func:`endings`;
    *ends*: those, when the caller read them already)."""
    if a == b:
        return True
    short, long_ = sorted((a, b), key=len)
    return any(long_ == short + e for e in (ends if ends is not None else endings()))


def function_words() -> FrozenSet[str]:
    """Words that hold a sentence together and name nothing (see the module
    notes) -- read from the turn lexicon, again when its file changes."""
    try:
        from backend.voice import turn_lexicon

        path = turn_lexicon.lexicon_path()
        return _function_words_of(str(path), path.stat().st_mtime)
    except Exception:  # noqa: BLE001 -- no lexicon: every word may name
        return frozenset()


def _runs(words: Sequence[str], longest: int) -> Iterable[Tuple[str, str]]:
    """(joined, as said) for every run of consecutive *words* up to *longest*
    characters joined."""
    for i in range(len(words)):
        joined = ""
        for j in range(i, len(words)):
            joined += words[j]
            if len(joined) > longest:
                break
            yield joined, " ".join(words[i:j + 1])


class Spoken:
    """What the user said, prepared once to be compared with many names: its
    words that can name something, and their runs (``heard_in``)."""

    def __init__(self, words: Any, content: Iterable[str] = ()) -> None:
        from backend.core.action_contract import _tokens

        self.words = str(words or "")
        self.quiet = function_words()
        self.said = list(_tokens(self.words))
        self.naming = [w for w in self.said if w not in self.quiet]
        #: Words the user dictated (the step's own content): a run touching
        #: one of them is not a candidate for a misheard name.
        self.content: FrozenSet[str] = frozenset(
            w for text in content for w in _tokens(str(text or "")) if w not in self.quiet)
        # The settings, read once for every name compared with these words.
        self.floor = similarity_floor()
        self.phonetic_min = phonetic_min_chars()
        self.ends = endings()
        self._runs: dict = {}
        self._whole: dict = {}

    def runs(self, longest: int) -> dict:
        """Joined run -> as said, for every run of the naming words up to
        *longest* characters joined (computed once per length)."""
        if longest not in self._runs:
            self._runs[longest] = {joined: plain for joined, plain in _runs(self.naming, longest)}
        return self._runs[longest]

    def sounds(self, longest: int) -> dict:
        """Double Metaphone code -> what was said with it (runs of the naming
        words, up to *longest* characters, and the words themselves) -- an
        index, so a name's codes are looked up, not compared with each."""
        cache_key = ("sounds", longest)
        if cache_key not in self._runs:
            index: dict = {}
            for joined, plain in list(self.runs(longest).items()) + [(w, w) for w in self.naming]:
                if len(joined) < self.phonetic_min:
                    continue
                for code in _phonetic(joined):
                    if code:
                        index.setdefault(code, []).append(plain)
            self._runs[cache_key] = index
        return self._runs[cache_key]

    def dictated(self, plain: str) -> bool:
        """Does *plain* (words as said) touch what the user dictated?"""
        return bool(self.content) and any(w in self.content for w in plain.split())

    def mentions(self, key: str) -> bool:
        """Whether some run of ALL the words said is the name *key*
        (``action_contract.mentions``, the words tokenized once)."""
        if key not in self._whole:
            self._whole[key] = any(joined == key for joined, _ in _runs(self.said, len(key)))
        return self._whole[key]


def heard_as(name: Any, words: Any, content: Iterable[str] = ()) -> Heard:
    """Whether *name* is one the user's *words* said, sound like, or neither
    (see the module notes). *content*: what of those words was dictated (the
    step's own text). Pure."""
    return heard_in(name, Spoken(words, content))


def heard_in(name: Any, spoken: Spoken) -> Heard:
    """:func:`heard_as` against words already prepared (:class:`Spoken`)."""
    from backend.core.action_contract import _tokens, name_key

    name = str(name or "").strip()
    key = name_key(name)
    if not name or not key or not spoken.said:
        return Heard(UNSPOKEN, name)
    if spoken.mentions(key):
        return Heard(SAID, name, name)
    quiet, naming, floor = spoken.quiet, spoken.naming, spoken.floor
    # A run longer than this cannot reach the floor against the name (the
    # spelling ratio is 2*matches / both lengths).
    longest = int(len(key) / max(floor, 0.01)) + 1
    spoken_keys = spoken.runs(longest)
    tokens = [t for t in _tokens(name) if t not in quiet]
    for token in tokens:
        if token in spoken_keys:
            return Heard(SAID, name, spoken_keys[token])
        said_as = next((w for w in naming if same_word(w, token, ends=spoken.ends)), None)
        if said_as is not None:
            return Heard(SAID, name, said_as)       # "a note" names Notes
    # The whole name against every run of the user's words (a name speech
    # split: "sporty fly" for Spotify), and each of its words against each
    # word they said ("branded" for Brandon in "Brandon Chavira") -- as
    # :func:`alike` judges: by sound (a shared code, looked up in the index of
    # what was said), else by spelling (rapidfuzz, the floor as its cutoff).
    # Of the ones alike enough, the longest is what was heard ("sporty fly",
    # not "sporty"), then the most alike.
    candidates: List[Tuple[int, float, str]] = []
    sounds = spoken.sounds(longest)
    for part in [key] + tokens:
        if len(part) >= spoken.phonetic_min:
            for code in _phonetic(part):
                candidates += [(len(plain), 1.0, plain) for plain in sounds.get(code, ()) if code]
    from rapidfuzz import process

    cutoff = floor * 100.0
    for query, choices in [(key, spoken_keys)] + [(token, {w: w for w in naming}) for token in tokens]:
        if not choices:
            continue
        for choice, score, _ in process.extract(query, list(choices), scorer=_ratio(), score_cutoff=cutoff,
                                                limit=None):
            candidates.append((len(choices[choice]), score / 100.0, choices[choice]))
    # Never from what was dictated: those words were said to be written down.
    heard = max((c for c in candidates if not spoken.dictated(c[2])), default=None)
    if heard is not None:
        return Heard(ALIKE, name, heard[2])
    return Heard(UNSPOKEN, name)


def question(heard: Heard, kind: str = "") -> str:
    """What the user is asked when *heard* is ALIKE: the action was not done."""
    what = " ".join(p for p in (_KIND_WORDS.get(kind, ""), heard.name) if p)
    return (f'I didn\'t do that: I heard "{heard.heard}", and that isn\'t clearly {what}. '
            f"Did you mean {heard.name}? Say it again and I'll do it.")


def in_front() -> str:
    """The app in front of the user right now, as the desktop watch last
    said ("" when it is not watching): a read of what is already known --
    nothing is started to find out. NEVER raises."""
    try:
        from backend.core import desktop_watch
        state = desktop_watch.get_desktop_watch().state
        return str(getattr(state, "app", "") or "")
    except Exception:  # noqa: BLE001 -- not told
        return ""


_QUOTED = (('"', '"'), ("\u201c", "\u201d"), ("\u2018", "\u2019"))


def dictated_in(args: Any, names: Iterable[str] = ()) -> List[str]:
    """What a step's arguments carry as CONTENT: every quoted passage in the
    values of the arguments that do not name anything (``'...'`` counts only
    as a whole quotation, never an apostrophe)."""
    import re

    skip = set(names)
    found: List[str] = []
    for key, value in (args.items() if isinstance(args, dict) else ()):
        if key in skip or not isinstance(value, str):
            continue
        for opening, closing in _QUOTED:
            found += re.findall(re.escape(opening) + r"([^" + re.escape(opening + closing) + r"]{1,400})"
                                + re.escape(closing), value)
        found += re.findall(r"(?<![A-Za-z0-9])'([^']{2,400})'(?![A-Za-z0-9])", value)
    return found


def unsaid(name: Any, kind: str = "", words: Optional[str] = None, content: Iterable[str] = (),
           front: Optional[str] = None) -> str:
    """The question to ask before acting on *name* (an action's target of
    *kind*), or "" when it may be acted on: the user said it, chose it by
    meaning, or it only sounds like what they said and is the app in FRONT
    of them (*front*; asked of the desktop watch by default). *words*: the
    user's (the command's, by default). *content*: what of them was
    dictated. NEVER raises."""
    try:
        if words is None:
            from backend.core.command_identity import command_words
            words = command_words.get() or ""
        heard = heard_as(name, words, content)
        if heard.state != ALIKE:
            return ""
        if kind in (APP, ""):
            from backend.core.action_contract import names_match
            shown = in_front() if front is None else front
            if shown and names_match(str(name), shown):
                logger.info("[SpokenNames] %r was heard as %r and is the app in front: acted on", heard.name,
                            heard.heard)
                return ""
        logger.info("[SpokenNames] %r is not what the user said (%r sounds like it): asking", heard.name, heard.heard)
        return question(heard, kind)
    except Exception as exc:  # noqa: BLE001 -- a check that cannot run does not stand in for the user
        logger.warning("[SpokenNames] %r not checked (%s): asking", name, exc)
        return f"I didn't do that: I couldn't check that {name} is what you said. Say it again and I'll do it."


def _as_said(value: str, kind: str) -> List[str]:
    """What of *value* a person names when they speak of it: a file by its
    name, not its folders ("the Q3 report", not /Users/...); people one by
    one ("Sam, Lee")."""
    if kind == FILE and ("/" in value or "\\" in value):
        from pathlib import PurePath

        stem = PurePath(value.replace("\\", "/")).stem
        return [stem] if stem else []
    if kind == PERSON:
        return [part.strip() for part in value.split(",") if part.strip()]
    return [value]


def values_named(contract: Any, args: Any) -> List[Tuple[str, str]]:
    """(value, kind) for every argument of *args* that *contract* declares
    names something (``ActionContract.names``), as a person would say it
    (``_as_said``); a list argument gives each item."""
    out: List[Tuple[str, str]] = []
    names = getattr(contract, "names", None) or {}
    if not isinstance(args, dict):
        return out
    for argument, kind in names.items():
        value = args.get(argument)
        items = value if isinstance(value, (list, tuple)) else [value]
        for item in items:
            if isinstance(item, str) and item.strip():
                out += [(said, kind) for said in _as_said(item.strip(), kind)]
    return out


def unsaid_in_step(capability: str, args: Any, words: Optional[str] = None) -> str:
    """The question to ask before a planned step of *capability* acts on the
    names its *args* give, or "" (none is a mishearing). NEVER raises."""
    try:
        from backend.core.agent_bindings import resolve_action

        contract = resolve_action(capability).contract
    except Exception as exc:  # noqa: BLE001 -- no contract: no declared names to check
        logger.debug("[SpokenNames] no contract for %r: %s", capability, exc)
        return ""
    # What the step was told to WRITE is not where a name is looked for.
    content = dictated_in(args, getattr(contract, "names", None) or ())
    for value, kind in values_named(contract, args):
        asked = unsaid(value, kind, words, content)
        if asked:
            return asked
    return ""


# -- recovering what was meant, where nothing is acted on --------------------------------------

def recovery_phrases_max() -> int:
    """How many of the user's own phrases a turn is shown to recover from
    (``JARVIS_HEARD_VOCABULARY_MAX``)."""
    return int(_number("JARVIS_HEARD_VOCABULARY_MAX", 12, 0, 64))


def vocabulary_near(words: Any, phrases: Sequence[str]) -> List[str]:
    """Of *phrases* (the user's vocabulary, ranked: ``asr_context``), the ones
    a word of *words* may have been misheard for -- they share a word with it,
    or sound or are spelled like some of it (:func:`heard_as`) -- and that the
    user did not say whole; in the vocabulary's own order. Pure."""
    from backend.core.action_contract import name_key

    limit = recovery_phrases_max()
    spoken = Spoken(words)
    out: List[str] = []
    for phrase in phrases or ():
        if len(out) >= limit:
            break
        if not phrase or phrase in out or spoken.mentions(name_key(phrase)):
            continue
        if heard_in(phrase, spoken).state != UNSPOKEN:
            out.append(phrase)
    return out


def recovery_note(words: Any, phrases: Sequence[str]) -> str:
    """The conversational brain's note for a turn whose words may hold a
    misheard name or term: the user's own phrases near them, and what to do
    -- answer what was meant, silently; an action on such a name is still
    checked against the user's words and asked about (``unsaid``). "" when
    none is near."""
    near = vocabulary_near(words, phrases)
    if not near:
        return ""
    listed = "\n".join(f'- "{p}"' for p in near)
    return ("The user's words reached you through speech recognition, which can hear a name or a term as a "
            "similar-sounding one. Names and terms this user uses that are like words of this request:\n"
            f"{listed}\n"
            "Where a word of the request does not fit what the user is saying, read it as what they most "
            "plausibly meant -- one of these, or a term from the conversation -- and answer that, without "
            "remarking on it. When you would act on something (an app, a window, a file, a person), name it "
            "as you understood it: JARVIS checks it against the user's own words and asks them first when it "
            "was only heard alike.")


__all__ = ["ALIKE", "APP", "FILE", "Heard", "KINDS", "PERSON", "SAID", "Spoken", "UNSPOKEN", "WINDOW", "alike",
           "heard_in", "recovery_note", "recovery_phrases_max", "vocabulary_near",
           "data_path", "endings", "function_words", "heard_as", "phonetic_min_chars", "question", "same_word",
           "similarity_floor", "unsaid", "unsaid_in_step", "values_named"]

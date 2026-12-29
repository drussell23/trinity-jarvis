"""
asr_context - what the Mac's speech recogniser should expect to hear.

The audio daemon's Parakeet decode is biased toward a list of phrases
(``JARVIS-Apple/JARVISKit/Sources/JARVISAudio/ContextBias.swift``: shallow
fusion in a two-hypothesis greedy decode -- a phrase wins only when the audio
is close to it, and is never forced onto speech that is not it). This module
is the ONE place that list is assembled, ranked and kept current. It retypes
nothing: every phrase comes from an existing authority.

Sources
-------
* **The assistants** -- ``backend.voice.agent_registry``: each agent's display
  name and wake words, plus the configured wake PHRASES that contain one
  (``backend.voice.config.VoiceConfig.wake_words``, e.g. "hey jarvis").
* **Applications** -- running apps come from the daemon (NSWorkspace launch /
  activate / terminate events, ``app_event`` / ``apps_running`` frames), ranked
  by how recently each was activated. Installed apps come from the inventory
  authority, ``backend.system.app_library.AppLibrary`` (Spotlight-backed); an
  ``inventory_changed`` event (an application directory changed) refreshes it.
  Bundles nested inside another bundle (helpers) are not names anyone says.
* **System aliases** -- the existing alias tables, read where they live:
  ``IntelligentCommandHandler._APP_ALIASES``, ``MacOSController.app_aliases``
  and ``AppLibrary``'s learned aliases. An alias is offered only when the app
  it names is running or installed.

* **What the user said or confirmed** -- ``backend.core.voice_memory``
  (``VoiceMemory.bias_sources``), compiled in four stages:

  1. *Provenance.* Only facts that stand (at ``asr_bias.min_fact_confidence``)
     and the USER's own words of turns that were answered and not
     interrupted. Never JARVIS's replies, what an action returned, a window's
     title or a transcript that was not said to JARVIS: JARVIS's answers to
     misheard turns taught the recogniser "the dock", and each answer made
     more (2026-11-24/25).
  2. *Decoding.* Escaped whitespace (``\\n``, ``\\r``, ``\\t``) is decoded before
     any word is read, so ``\\nThe`` is a sentence beginning "The", never "nthe".
  3. *The speakability and private-data gate.* The text passes the one
     scrubber (``voice_memory.scrub``); an email address or a URL is taken
     out whole, and so is an identifier joined by underscores; a run is
     rejected when a word is shaped like code (letters and digits fused --
     a UUID's parts, a handle --, a dotted name, a lower-to-upper case change
     past a name's short prefix) or has no vowel to be said with. Shapes,
     not word lists.
  4. *Quarantine and the cap* (``backend.voice.asr_bias_ledger``). A phrase
     heard far more in what was not said to JARVIS than in what was is left
     out for a while, longer each relapse; the remembered names are capped at
     ``asr_bias.memory_phrases``, the whole list at ``asr_bias.max_phrases``.

  A name is picked out by how it is WRITTEN (capitalised away from a
  sentence's start, or carrying a digit or an inner capital), and a word
  written in lower case anywhere in the recent turns is ordinary, not a name.
  A fact counts once (the user confirmed it); a name in the user's words
  counts once written the same way in two separate turns. The memory says
  when it kept something new (``VoiceMemory.subscribe``), so the list is
  current before the next turn without being polled.

Ranking and bounds
------------------
Assistants first (never evicted), then running apps (most recently activated
first), then remembered names (most recent first, at most
``asr_bias.memory_phrases``), then recently resolved apps, then installed
apps (top-level bundles before nested locations, then by name); each app is
followed by its aliases.
Phrases are normalised the way the decoder spells them (lower-case words,
NFKC, no ``.app``, punctuation to spaces) and deduplicated, and a quarantined
phrase is left out. The list is cut at the lower of the policy's
``asr_bias.max_phrases`` and the daemon's own bound (``asr_context.max_phrases``
in its status, from ``JARVIS_AUDIOD_STT_BIAS_MAX_PHRASES``).

Event-driven and cached: nothing polls. The list is rebuilt when an event
changes an input, sent only when its digest differs from what the daemon
reports holding (a daemon restart or a new connection resends it), and
rebuilds are single-flight. The daemon applies it from the next utterance's
onset.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import ast
import asyncio
import hashlib
import json
import logging
import os
import re
import sys
import threading
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from backend.core.async_offload import call_off_loop

logger = logging.getLogger("JARVIS.AsrContext")

_REPO = Path(__file__).resolve().parents[2]
_NON_WORD = re.compile(r"[^\w']+", re.UNICODE)


def normalize_phrase(text: Any) -> str:
    """The phrase as the decoder spells it: NFKC, lower-case, a trailing
    ``.app`` dropped, every run of non-word characters a single space (so
    ``zoom.us`` is "zoom us" and ``o+v`` is "o v"). Empty when nothing is left."""
    s = unicodedata.normalize("NFKC", str(text or "")).strip().lower()
    if s.endswith(".app"):
        s = s[: -len(".app")]
    s = _NON_WORD.sub(" ", s.replace("_", " "))
    return " ".join(w.strip("'") for w in s.split() if w.strip("'"))


# ---------------------------------------------------------------------------
# Sources (each NEVER raises; a missing authority contributes nothing)
# ---------------------------------------------------------------------------


def agent_phrases() -> List[str]:
    """Display names and wake words from the agent registry, then the
    configured wake phrases that contain one of those wake words."""
    out: List[str] = []
    words: List[str] = []
    try:
        from backend.voice.agent_registry import all_agents
        for spec in all_agents():
            out.append(spec.display_name)
            out.extend(spec.wake_words)
            words.extend(normalize_phrase(w) for w in spec.wake_words)
    except Exception:  # noqa: BLE001
        logger.debug("[AsrContext] agent registry unavailable", exc_info=True)
    try:
        from backend.voice.config import VoiceConfig
        for p in VoiceConfig().wake_words:
            n = normalize_phrase(p).split()
            if any(w and w in n for w in words):
                out.append(p)
    except Exception:  # noqa: BLE001
        logger.debug("[AsrContext] voice config unavailable", exc_info=True)
    return out


#: (path, owner, name) -> ((mtime_ns, size) of the file read, the literal).
_SOURCE_LITERALS: Dict[Tuple[str, str, str], Tuple[Tuple[int, int], Any]] = {}


def _literal_from_source(path: Path, owner: str, name: str) -> Any:
    """A dict literal assigned to *name* inside class *owner* (``X = {...}``
    or ``self.X = {...}``), read from source without importing the module --
    the module that owns it imports half the backend. Parsed once per version
    of the file: every rebuild re-parsed a several-thousand-line module."""
    try:
        st = path.stat()
    except OSError:
        return None
    key, version = (str(path), owner, name), (st.st_mtime_ns, st.st_size)
    held = _SOURCE_LITERALS.get(key)
    if held is not None and held[0] == version:
        return held[1]
    value = _parse_literal(path, owner, name)
    _SOURCE_LITERALS[key] = (version, value)
    return value


def _parse_literal(path: Path, owner: str, name: str) -> Any:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, SyntaxError, ValueError):
        return None
    for cls in ast.walk(tree):
        if not (isinstance(cls, ast.ClassDef) and cls.name == owner):
            continue
        for node in ast.walk(cls):
            targets: List[ast.expr] = []
            value: Optional[ast.expr] = None
            if isinstance(node, ast.Assign):
                targets, value = list(node.targets), node.value
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                targets, value = [node.target], node.value
            for t in targets:
                tname = t.id if isinstance(t, ast.Name) else t.attr if isinstance(t, ast.Attribute) else None
                if tname == name and isinstance(value, ast.Dict):
                    try:
                        return ast.literal_eval(value)
                    except ValueError:
                        return None
    return None


#: The alias tables: (module, class, attribute, how to read its entries).
#: ``groups``: canonical -> [spoken forms]; ``pairs``: spoken -> app name.
ALIAS_TABLES: Tuple[Tuple[str, str, str, str], ...] = (
    ("backend.voice.intelligent_command_handler", "IntelligentCommandHandler", "_APP_ALIASES", "groups"),
    ("backend.system_control.macos_controller", "MacOSController", "app_aliases", "pairs"),
)


def _alias_groups_from(table: Any, kind: str) -> List[List[str]]:
    groups: List[List[str]] = []
    if not isinstance(table, dict):
        return groups
    for k, v in table.items():
        if kind == "groups" and isinstance(v, (list, tuple)):
            groups.append([str(k)] + [str(x) for x in v])
        elif kind == "pairs" and isinstance(v, str):
            groups.append([str(k), v])
    return groups


def alias_groups() -> List[List[str]]:
    """Every alias table as groups of interchangeable names. A table is read
    from its live object when its module is already loaded, else from source."""
    groups: List[List[str]] = []
    for module, owner, attr, kind in ALIAS_TABLES:
        table: Any = None
        mod = sys.modules.get(module)
        cls = getattr(mod, owner, None) if mod is not None else None
        if cls is not None:
            table = getattr(cls, attr, None)
        if table is None:
            table = _literal_from_source(_REPO.joinpath(*module.split(".")).with_suffix(".py"), owner, attr)
        groups.extend(_alias_groups_from(table, kind))
    lib = _app_library_if_loaded()
    learned = getattr(lib, "_learned_aliases", None) if lib is not None else None
    groups.extend(_alias_groups_from(dict(learned) if isinstance(learned, dict) else None, "pairs"))
    return groups


def _app_library_if_loaded() -> Any:
    mod = sys.modules.get("backend.system.app_library")
    return getattr(getattr(mod, "AppLibrary", None), "_instance", None) if mod is not None else None


@dataclass(frozen=True)
class InstalledApp:
    name: str
    path: str = ""

    @property
    def nesting(self) -> int:
        """Bundles this one sits inside (0: a top-level application)."""
        return max(0, self.path.count(".app/"))

    @property
    def depth(self) -> int:
        return self.path.count("/")


async def app_library_inventory() -> Tuple[List[InstalledApp], List[str]]:
    """(installed apps, recently resolved app names newest first) from the
    inventory authority. Its catalog refresh is the authority's own
    (``mdfind``, asynchronous)."""
    try:
        from backend.core.async_offload import import_off_loop
        get_app_library = await import_off_loop("backend.system.app_library", "get_app_library")
        lib = get_app_library()
        await lib.refresh_async()
        catalog = dict(getattr(lib, "_app_catalog", {}) or {})
        resolved = sorted((getattr(lib, "_resolution_cache", {}) or {}).values(),
                          key=lambda e: getattr(e, "created_at", 0), reverse=True)
        apps = [InstalledApp(str(e.app_name), str(getattr(e, "path", "") or "")) for e in catalog.values()]
        return apps, [str(e.app_name) for e in resolved]
    except Exception:  # noqa: BLE001
        logger.debug("[AsrContext] app inventory unavailable", exc_info=True)
        return [], []


# ---------------------------------------------------------------------------
# What JARVIS remembers (backend.core.voice_memory)
# ---------------------------------------------------------------------------

#: A name is at most this many words (a longer capitalised run is a title's worth of words, not a name).
_NAME_WORDS = 4

_SENTENCE_BREAK = re.compile(r"(?<=[.!?;:])\s+|\n+")
_WORD = re.compile(r"[^\W_]+(?:['\u2019\-.][^\W_]+)*", re.UNICODE)
#: A turn's lines as ``voice_memory._turn_text`` writes them.
_SPOKEN_LINE = re.compile(r"^(user|JARVIS):\s*", re.IGNORECASE)
_USER_LINE = re.compile(r"^user:\s*", re.IGNORECASE)
_ACTION_LINE = re.compile(r"^did:\s*\S+\s*->\s*", re.IGNORECASE)
#: Stage 2: escaped whitespace, as text copied out of a structure carries it.
_ESCAPED_BREAK = re.compile(r"\\[nr]")
_ESCAPED_SPACE = re.compile(r"\\t")
#: Stage 3: taken out whole before any word is read (the address is private,
#: and its parts are not names anyone says to an assistant).
_ADDRESS = re.compile(r"\S+@\S+|\b[a-z][a-z0-9+.-]*://\S+", re.IGNORECASE)
#: An identifier joined by underscores ("unified_supervisor"): taken out whole
#: (a word is read without its underscores, so it could not be seen later).
_JOINED = re.compile(r"\S*[^\W_]_[^\W_]\S*|\S*__\S*", re.UNICODE)
_VOWEL = re.compile(r"[aeiouy]", re.IGNORECASE)


def bias_policy() -> Dict[str, Any]:
    """``asr_bias`` from the policy file. Raises when a setting is missing:
    the caller then learns no names (a list without its bounds is not a
    default to fall back on)."""
    from backend.core import policy_file

    found = policy_file.section("asr_bias")
    out: Dict[str, Any] = {}
    for key, kind in (("memory_phrases", int), ("memory_rows", int), ("max_phrases", int),
                      ("min_fact_confidence", float)):
        value = found.get(key)
        if not isinstance(value, (int, float)) or isinstance(value, bool) or value < 0:
            raise ValueError(f"asr_bias.{key} is not in the policy (a number, 0 or more)")
        out[key] = kind(value)
    return out


_SAID: Dict[str, bool] = {}


def _policy_or_none() -> Optional[Dict[str, Any]]:
    try:
        return bias_policy()
    except Exception as exc:  # noqa: BLE001
        if not _SAID.get("policy"):
            _SAID["policy"] = True
            logger.warning("[AsrContext] %s: the recogniser learns no names from memory", exc)
        return None


def memory_phrase_limit() -> int:
    """How many remembered names the list may carry (``asr_bias.memory_phrases``; 0: none)."""
    found = _policy_or_none()
    return found["memory_phrases"] if found is not None else 0


def decoded(text: str) -> str:
    """Stage 2: escaped whitespace decoded -- ``\\n`` and ``\\r`` are line
    breaks (new sentences), ``\\t`` a space -- BEFORE any word is read:
    "\\nThe" begins a sentence with "The"; it never becomes "nthe"."""
    return _ESCAPED_SPACE.sub(" ", _ESCAPED_BREAK.sub("\n", text or ""))


def _code_like(word: str) -> bool:
    """Stage 3: a word shaped like code or an identifier, not something said:
    letters and digits fused in one part ("djexample99", a UUID's "46c4" or
    "c56bad7c"), a dotted name ("os.path"), or a lower-to-upper case
    change inside it ("kCGWindowBounds", "AttributeError") -- except one
    change after a prefix of at most two letters, as names are written
    ("iPhone", "eBay", "McDonald", "LeBron"). An app's own fused name
    ("TextEdit") reaches the list as the app, never from memory. (Underscored
    identifiers are taken out before words are read: ``_JOINED``.)"""
    for part in re.split(r"[-']", word):
        if any(c.isdigit() for c in part) and any(c.isalpha() for c in part):
            return True
        if "." in part and all(piece and piece[0].isalpha() for piece in part.split(".")):
            return True
        changes = [i for i, (x, y) in enumerate(zip(part, part[1:])) if x.islower() and y.isupper()]
        if len(changes) >= 2 or (changes and changes[0] > 1):
            return True
    return False


def _speakable(word: str) -> bool:
    """Stage 3: a word that can be said as a word: a vowel among its letters,
    or a number."""
    letters = [c for c in word if c.isalpha()]
    if not letters:
        return any(c.isdigit() for c in word)
    return bool(_VOWEL.search(word)) or any(not c.isascii() for c in letters)


def _marked(word: str) -> bool:
    """Written as only a name is: a digit among its letters ("GLM-5"), or a
    capital after its first letter ("TextEdit", "iPhone")."""
    return any(c.isalpha() for c in word) and (any(c.isdigit() for c in word) or word[1:] != word[1:].lower())


def _namelike(word: str) -> bool:
    return len(word) > 1 and any(c.isalpha() for c in word) and (word[0].isupper() or _marked(word))


def _name_runs(sentence: str) -> List[Tuple[Tuple[str, ...], bool]]:
    """The runs of name-like words in *sentence*: (the words, whether the run
    begins the sentence -- where a capital says nothing)."""
    runs: List[Tuple[Tuple[str, ...], bool]] = []
    current: List[str] = []
    first = True
    began_sentence = False
    for word in _WORD.findall(sentence):
        if _namelike(word):
            if not current:
                began_sentence = first
            current.append(word)
        elif current:
            runs.append((tuple(current), began_sentence))
            current = []
        first = False
    if current:
        runs.append((tuple(current), began_sentence))
    return [(run, initial) for run, initial in runs if len(run) <= _NAME_WORDS]


def names_in(sentence: str) -> List[str]:
    """Every word of *sentence* written as only a name is (the compiler's
    own rule, :func:`_namelike`): capitalised away from the sentence's start,
    or marked (a digit among letters, an inner capital) anywhere -- however
    long the run. The first word's capital alone says nothing."""
    return [w for i, w in enumerate(_WORD.findall(sentence or ""))
            if _namelike(w) and (i > 0 or _marked(w))]


def _gate(run: Tuple[str, ...]) -> bool:
    """Stage 3 for one run: every word speakable, none shaped like code."""
    return all(_speakable(w) and not _code_like(w) for w in run)


def _source_lines(memory: Any) -> List[str]:
    """Stage 1: the lines of *memory* names may come from -- a fact's words,
    the USER's line of a turn (a turn given as its whole text keeps only
    that); nothing of an activity, a reply or what an action returned."""
    from backend.core.voice_memory import FACT, TURN

    kind = getattr(memory, "kind", "")
    text = str(getattr(memory, "text", "") or "")
    if kind == FACT:
        return text.splitlines()
    if kind != TURN:
        return []
    lines = text.splitlines()
    if any(_SPOKEN_LINE.match(line) or _ACTION_LINE.match(line) for line in lines):
        return [_USER_LINE.sub("", line) for line in lines if _USER_LINE.match(line)]
    return lines                                           # the request alone (bias_sources)


def _clean(text: str) -> str:
    """Stages 2 and 3 on a text: decoded, then scrubbed (``voice_memory.scrub``,
    the one seam for secrets), then its addresses taken out whole."""
    from backend.core.redaction.egress_redactor import REDACTION_MARKER
    from backend.core.voice_memory import scrub

    clean, _found = scrub(decoded(text))
    # A secret's placeholder ("[REDACTED]") is a break, never a word: read as
    # one, it was a capitalised name -- "redacted" -- in the list.
    return _JOINED.sub(" . ", _ADDRESS.sub(" . ", REDACTION_MARKER.sub(" . ", clean)))


#: What :func:`_clean` made of each line of the LAST build, and the egress
#: policy it was made under (:func:`_cleaned_lines`).
_CLEANED: List[Any] = []
_CLEANED_LOCK = threading.Lock()


def _cleaned_lines() -> Tuple[Callable[[str], str], Callable[[], None]]:
    """``(clean, keep)``: :func:`_clean`, remembering what the last build made
    of a line, and the call that keeps this build's lines for the next.

    Cleaning a line is a pure function of the line and the egress policy,
    and a build reads the same remembered lines as the one before it plus the
    newest turn's. Each was scrubbed again on every build -- after every turn
    -- in pure Python on a worker thread, which holds the interpreter lock:
    0.3 s of 0.44 s per build on an idle machine, and a 2.0 s stall of the
    event loop live (2026-11-28 12:33:38). What is kept is exactly the last
    build's lines (its bound is the build's own, ``asr_bias.memory_rows``),
    dropped whole when the policy that made them changes, and never a line
    that came back empty (a text that could not be read is not remembered as
    read)."""
    try:
        from backend.core import policy_file
        under = policy_file.section("egress")
    except Exception:  # noqa: BLE001 -- no policy to hold them under: nothing is remembered
        return _clean, lambda: None
    with _CLEANED_LOCK:
        before: Dict[str, str] = dict(_CLEANED[1]) if _CLEANED and _CLEANED[0] == under else {}
    now: Dict[str, str] = {}

    def clean(line: str) -> str:
        made = now.get(line)
        if made is None:
            made = before.get(line)
            if made is None:
                made = _clean(line)
            if made or not line.strip():
                now[line] = made
        return made

    def keep() -> None:
        with _CLEANED_LOCK:
            _CLEANED[:] = [under, now]
    return clean, keep


def memory_phrases(memories: Sequence[Any], limit: Optional[int] = None, *,
                   corpus: Sequence[str] = ()) -> List[str]:
    """The names in *memories* (``voice_memory.Memory`` rows: facts and the
    user's words), most recently seen first, at most *limit*. *corpus*: other
    recent text (JARVIS's replies, what actions returned), read ONLY to learn
    which words are ordinary -- written in lower case somewhere -- never as a
    source of names. See the module docstring for the four stages."""
    from backend.core.voice_memory import FACT

    limit = memory_phrase_limit() if limit is None else limit
    if limit <= 0:
        return []
    ordinary: set = set()
    for text in corpus:
        for line in decoded(str(text or "")).splitlines():
            ordinary.update(w for w in _WORD.findall(_SPOKEN_LINE.sub("", _ACTION_LINE.sub("", line)))
                            if w == w.lower())
    # (the run, begins its sentence, a fact, the row, when)
    seen: List[Tuple[Tuple[str, ...], bool, bool, int, float]] = []
    clean, keep = _cleaned_lines()
    for row, memory in enumerate(memories):
        fact = getattr(memory, "kind", "") == FACT
        at = float(getattr(memory, "at", 0.0) or 0.0)
        for line in _source_lines(memory):
            for piece in _SENTENCE_BREAK.split(clean(line)):
                ordinary.update(w for w in _WORD.findall(piece) if w == w.lower())
                seen.extend((run, initial, fact, row, at) for run, initial in _name_runs(piece) if _gate(run))
    keep()
    away_from_start = {run for run, initial, _fact, _row, _at in seen if not initial}
    found: Dict[Tuple[str, ...], Dict[str, Any]] = {}
    for run, initial, fact, row, at in seen:
        if initial and run not in away_from_start:
            # A capital that begins a sentence is evidence of nothing: the run
            # counts without that word when THAT is a name seen elsewhere, or
            # whole when its first word is written as only a name is.
            if run[1:] and run[1:] in away_from_start:
                run = run[1:]
            elif not _marked(run[0]):
                continue
        if len(run) == 1 and run[0].lower() in ordinary and not _marked(run[0]):
            continue                           # "None" in one line, "none" everywhere else
        entry = found.setdefault(run, {"fact": False, "rows": set(), "at": 0.0})
        entry["fact"] = entry["fact"] or fact
        entry["rows"].add(row)
        entry["at"] = max(entry["at"], at)
    # A fact counts once (the user confirmed it); the user's words, once
    # written the same way in two separate turns (one misheard name must not
    # teach the recogniser to mishear it again).
    kept = [(run, e) for run, e in found.items() if e["fact"] or len(e["rows"]) >= 2]
    kept.sort(key=lambda pair: (-pair[1]["at"], -len(pair[1]["rows"]), pair[0]))
    out: List[str] = []
    for run, _entry in kept:
        phrase = normalize_phrase(" ".join(run))
        if phrase and phrase not in out:
            out.append(phrase)
        if len(out) >= limit:
            break
    return out


async def remembered_phrases() -> List[str]:
    """The names the user said or confirmed (``VoiceMemory.bias_sources``),
    read on the memory's own worker thread and compiled off the event loop,
    then the words they CORRECTED a hearing to (:func:`corrected_phrases`,
    after them: a remembered name outranks a correction of it). [] when
    memory is off, the policy says none, or it cannot be read."""
    found = _policy_or_none()
    remembered: List[str] = []
    if found is not None and found["memory_phrases"] > 0:
        try:
            from backend.core.voice_memory import get_voice_memory
            sources, corpus = await get_voice_memory().bias_sources(
                rows=max(1, found["memory_rows"]), min_fact_confidence=found["min_fact_confidence"])
            remembered = await call_off_loop(lambda: memory_phrases(sources, found["memory_phrases"],
                                                                    corpus=corpus))
        except Exception:  # noqa: BLE001 -- recognition goes on with the apps and the assistants
            logger.debug("[AsrContext] memory unavailable", exc_info=True)
    try:
        corrected = await call_off_loop(corrected_phrases)
    except Exception:  # noqa: BLE001
        logger.debug("[AsrContext] corrections unavailable", exc_info=True)
        corrected = []
    return remembered + [p for p in corrected if p not in remembered]


def corrections_policy() -> Optional[Dict[str, Any]]:
    """``asr_corrections``, validated; None when it does not hold (no correction biases)."""
    try:
        from backend.core import policy_file
        found = policy_file.section("asr_corrections")
        out = {"max_phrases": int(found["max_phrases"]), "min_sessions": int(found["min_sessions"]),
               "min_token_chars": int(found["min_token_chars"]),
               "implicit_min_confidence": float(found["implicit_min_confidence"]),
               "implicit_min_snr_db": float(found["implicit_min_snr_db"])}
        if (out["max_phrases"] < 0 or out["min_sessions"] < 1 or out["min_token_chars"] < 1
                or not 0.0 <= out["implicit_min_confidence"] <= 1.0):
            raise ValueError("max_phrases 0+, min_sessions and min_token_chars 1+, a confidence in [0, 1]")
        return out
    except Exception as exc:  # noqa: BLE001
        if not _SAID.get("corrections"):
            _SAID["corrections"] = True
            logger.warning("[AsrContext] asr_corrections is not in the policy (%s): no correction is learned", exc)
        return None


def _band_floor(band: Any) -> Optional[float]:
    """The least SNR (dB) a ``hearing_outcomes.snr_band`` holds; None when
    it is below every edge or not measured."""
    text = str(band or "")
    if text.startswith(">="):
        text = text[2:]
    try:
        return float(text.split("-", 1)[0])              # "<10" is no number: below every edge
    except ValueError:
        return None


def verified(record: Dict[str, Any], found: Dict[str, Any]) -> bool:
    """Evidence for what was MEANT: the user's own answer to a confirm-back,
    or an implicit correction heard clearly (its re-utterance's least word
    confidence and SNR at the policy's floors). A redacted record never."""
    from backend.voice import hearing_outcomes as ho
    if record.get("redacted"):
        return False
    outcome = record.get("outcome")
    if outcome in (ho.CONFIRMED_YES, ho.REJECTED_WITH_CORRECTION):
        return True
    if outcome != ho.IMPLICIT_CORRECTION:
        return False
    confidence, floor = record.get("meant_confidence"), _band_floor(record.get("meant_snr_band"))
    return (isinstance(confidence, (int, float)) and not isinstance(confidence, bool)
            and confidence >= found["implicit_min_confidence"]
            and floor is not None and floor >= found["implicit_min_snr_db"])


def oov_span(meant: str, vocabulary: Any, found: Dict[str, Any]) -> str:
    """The part of a corrected span the recogniser may LACK, as the decoder
    spells it -- or "" when there is none: the leading and trailing
    sentence-joining words stripped ("the", "a", "my": the turn lexicon's),
    then at least one word that is not public (``public_vocabulary``: not a
    function, number, capability or dictionary word) and at least
    ``min_token_chars`` long, and every word speakable and not shaped like
    code (stage 3). "set" or "four fifty" never is one."""
    from backend.core.spoken_names import function_words
    from backend.voice.public_vocabulary import is_public

    # Shapes are read as the words were WRITTEN (stage 3): normalising first
    # would make "os.path" two plain words and "kCGWindow" one.
    written = [w.strip(".,;:!?\"'()") for w in decoded(str(meant or "")).split()]
    if any(w and _code_like(w) for w in written):
        return ""
    words = normalize_phrase(meant).split()
    joining = {w.lower() for w in function_words()}
    while words and words[0] in joining:
        words.pop(0)
    while words and words[-1] in joining:
        words.pop()
    if not words or not all(_speakable(w) and not _code_like(w) for w in words):
        return ""
    if not any(len(w) >= found["min_token_chars"] and not is_public(w, vocabulary) for w in words):
        return ""
    return " ".join(words)


def corrected_phrases(records: Optional[Sequence[Dict[str, Any]]] = None) -> List[str]:
    """What the user corrected a hearing TO that the recogniser lacks, most
    recent first, at most ``asr_corrections.max_phrases``: each an
    out-of-vocabulary span (:func:`oov_span`) of a verified outcome
    (:func:`verified`), in at least ``min_sessions`` separate runs, passing
    the scrub (stage 3: nothing a secret was read in), and -- once
    quarantined -- only on evidence newer than its release
    (``asr_bias_ledger.released``: no promote, quarantine, re-promote cycle).
    Read off the loop. NEVER raises."""
    try:
        found = corrections_policy()
        if found is None:
            return []
        from backend.core.voice_memory import scrub
        from backend.voice import asr_bias_ledger, hearing_outcomes, public_vocabulary
        rows = hearing_outcomes.records() if records is None else list(records)
        vocabulary = public_vocabulary.words()
        released = asr_bias_ledger.released()
        held = asr_bias_ledger.quarantined()
        runs: Dict[str, set] = {}
        latest: Dict[str, float] = {}
        for record in rows:
            if not isinstance(record, dict) or not verified(record, found):
                continue
            at = float(record.get("at") or 0.0)
            for pair in record.get("pairs") or ():
                span = oov_span(str(pair.get("meant") or "") if isinstance(pair, dict) else "", vocabulary, found)
                if not span or span in held or at <= released.get(span, float("-inf")):
                    continue
                _clean, secrets = scrub(span)
                if secrets:
                    continue
                runs.setdefault(span, set()).add(str(record.get("session") or ""))
                latest[span] = max(latest.get(span, 0.0), at)
        kept = [p for p, sessions in runs.items() if len(sessions) >= found["min_sessions"]]
        kept.sort(key=lambda p: (-latest[p], p))
        return kept[: found["max_phrases"]]
    except Exception:  # noqa: BLE001
        logger.debug("[AsrContext] corrections not read", exc_info=True)
        return []


def note_outcomes_changed() -> None:
    """The hearing-outcome ledger kept a record: the current list is rebuilt
    with what the user corrected, before the next turn. NEVER raises."""
    try:
        if _CURRENT is not None:
            _CURRENT.note_memory_changed("outcomes")
    except Exception:  # noqa: BLE001
        logger.debug("[AsrContext] outcomes not followed", exc_info=True)


# ---------------------------------------------------------------------------
# The registry
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class _Inputs:
    """What one build ranks: running apps (most recently activated first),
    installed and recently resolved apps, the daemon's bound."""
    running: Tuple[str, ...]
    installed: Tuple[InstalledApp, ...]
    resolved: Tuple[str, ...]
    max_phrases: Optional[int]
    #: Names from JARVIS's memory, most recent first (``memory_phrases``).
    remembered: Tuple[str, ...] = ()
    #: What the voice loop is doing (``asr_bias_tiers.STATES``).
    state: str = ""
    #: The app in front, and the apps on JARVIS's own display: what a damped
    #: phrase's "unless" asks about (``asr_bias.tiers.common_word_damped``).
    front: Tuple[str, ...] = ()
    on_ghost: Tuple[str, ...] = ()
    #: The microphone profile the daemon reports (a calibration's key).
    profile: str = ""


Send = Callable[[List[str], str], Awaitable[bool]]
#: The daemon's setting for the bias weight (AudioDaemonConfig.sttBiasWeight).
WEIGHT_KEY = "JARVIS_AUDIOD_STT_BIAS_WEIGHT"
#: Tells the daemon the weight to apply (its ``configure`` seam). True when taken.
SetWeight = Callable[[float], Awaitable[bool]]
#: The voice loop's engagement: (a conversation is under way, the seconds
#: until that lapses by time alone -- None while a command runs or speaks).
Engagement = Callable[[], Tuple[bool, Optional[float]]]
GhostApps = Callable[[], Awaitable[List[str]]]


@dataclass(frozen=True)
class Built:
    """One build: the list for the state, its digest, and the weight it may
    be given (``asr_bias_calibration.choose``; None: tiers do not apply)."""
    phrases: List[str]
    digest: str
    state: str = ""
    chosen: Any = None


async def ghost_display_apps() -> List[str]:
    """The apps with a window on JARVIS's own display (its leases)."""
    from backend.vision.ghost_persistence_manager import get_persistence_manager
    found = await get_persistence_manager().get_all_window_states()
    return sorted({str(rec.app_name) for rec in found.values() if getattr(rec, "app_name", "")})
Inventory = Callable[[], Awaitable[Tuple[List[InstalledApp], List[str]]]]
Remembered = Callable[[], Awaitable[List[str]]]


def digest_of(phrases: Sequence[str]) -> str:
    return hashlib.sha256(json.dumps(list(phrases), separators=(",", ":")).encode("utf-8")).hexdigest()[:16]


class AsrContextRegistry:
    """Ranked, bounded, event-driven phrase list for the daemon's decoder."""

    def __init__(self, send: Send, *, inventory: Optional[Inventory] = None,
                 agents: Optional[Callable[[], Iterable[str]]] = None,
                 aliases: Optional[Callable[[], List[List[str]]]] = None,
                 memory: Optional[Remembered] = None, set_weight: Optional[SetWeight] = None,
                 engagement: Optional[Engagement] = None, ghost_apps: Optional[GhostApps] = None) -> None:
        self._send = send
        #: The tiers (``asr_bias_tiers``) apply only to a registry that can
        #: tell the daemon a weight: without one it sends the whole
        #: vocabulary, as before.
        self._set_weight = set_weight
        self._engagement = engagement
        self._ghost_fn = ghost_apps
        self._ghost: List[str] = []
        self.profile = ""
        self._daemon_weight: Optional[float] = None
        self.sent_weight: Optional[float] = None
        self.sent_state = ""
        self.weight_basis = ""
        self._sent_phrases: Optional[List[str]] = None
        self._lapse: Any = None
        #: Where remembered names come from (None: this registry has no memory).
        self._memory_fn = memory
        self._remembered: List[str] = []
        self._memory_stale = memory is not None
        self._inventory_fn = inventory or app_library_inventory
        self._agents_fn = agents or agent_phrases
        self._aliases_fn = aliases or alias_groups
        #: normalised name -> (display name, recency sequence)
        self._running: Dict[str, Tuple[str, int]] = {}
        self._seq = 0
        self._installed: List[InstalledApp] = []
        self._resolved: List[str] = []
        self._inventory_stale = True
        self.max_phrases: Optional[int] = None
        self._daemon_digest: Optional[str] = None
        self.sent_digest: Optional[str] = None
        self.sends = 0
        self._dirty = False
        self._task: Optional["asyncio.Future[None]"] = None

    # -- events ---------------------------------------------------------

    async def handle(self, kind: str, payload: Dict[str, Any]) -> None:
        """One daemon frame. NEVER raises."""
        try:
            if kind == "status":
                ctx = payload.get("asr_context")
                if not isinstance(ctx, dict):
                    return
                m = ctx.get("max_phrases")
                if isinstance(m, int) and not isinstance(m, bool) and m >= 0:
                    self.max_phrases = m
                d = ctx.get("digest")
                self._daemon_digest = d if isinstance(d, str) else None
                w = ctx.get("weight_per_token")
                self._daemon_weight = (float(w) if isinstance(w, (int, float)) and not isinstance(w, bool) else None)
                profile = ctx.get("profile")
                profile = profile if isinstance(profile, str) else ""
                moved = profile != self.profile            # another microphone: another calibration
                self.profile = profile
                if (self._daemon_digest != self.sent_digest or self.sent_digest is None or moved
                        or self._weight_differs()):
                    self.request()
            elif kind == "apps_running":
                self._running.clear()
                apps = [a for a in (payload.get("apps") or []) if isinstance(a, dict)]
                # The active app is the most recent; the rest keep the daemon's order.
                for a in sorted(apps, key=lambda a: bool(a.get("active"))):
                    self._note(a)
                self.request()
            elif kind == "app_event":
                ev = str(payload.get("event") or "")
                app = payload.get("app") if isinstance(payload.get("app"), dict) else {}
                if ev in ("launched", "activated"):
                    self._note(app)
                elif ev == "terminated":
                    self._running.pop(normalize_phrase(app.get("name")), None)
                elif ev == "inventory_changed":
                    self._inventory_stale = True
                else:
                    return
                self.request()
        except Exception:  # noqa: BLE001 -- a malformed frame never breaks the link
            logger.debug("[AsrContext] bad %s frame", kind, exc_info=True)

    def _note(self, app: Dict[str, Any]) -> None:
        name = str(app.get("name") or "").strip()
        key = normalize_phrase(name)
        if key:
            self._seq += 1
            self._running[key] = (name, self._seq)

    # -- build ------------------------------------------------------------

    def running_apps(self) -> Tuple[str, ...]:
        """The apps running now, most recently launched or focused first."""
        return tuple(name for name, _seq in sorted(self._running.values(), key=lambda v: -v[1]))

    def _snapshot(self) -> "_Inputs":
        """The inputs as they are now -- taken on the loop, where the events
        that change them are handled, so the build can run anywhere."""
        running = self.running_apps()
        return _Inputs(running, tuple(self._installed), tuple(self._resolved), self.max_phrases,
                       tuple(self._remembered), state=self.state(), front=running[:1],
                       on_ghost=tuple(self._ghost), profile=self.profile)

    # -- state --------------------------------------------------------------

    def tiered(self) -> bool:
        """Does this registry choose the list by state and tell the daemon
        its weight? Not when it has no way to (:attr:`_set_weight`), nor when
        the operator set the weight themselves (``JARVIS_AUDIOD_STT_BIAS_WEIGHT``)."""
        return self._set_weight is not None and not (os.environ.get(WEIGHT_KEY) or "").strip()

    def state(self) -> str:
        """What the voice loop is doing, as the tiers name it; without a
        voice loop to ask, a conversation is taken to be under way."""
        from backend.voice import asr_bias_tiers as tiers
        if self._engagement is None:
            return tiers.STATE_ACTIVE
        try:
            engaged, _lapses = self._engagement()
        except Exception:  # noqa: BLE001 -- not knowing: nobody is taken to be talking with JARVIS
            logger.debug("[AsrContext] engagement not read", exc_info=True)
            return tiers.STATE_IDLE
        return tiers.STATE_ACTIVE if engaged else tiers.STATE_IDLE

    def note_activity(self) -> None:
        """Something happened on the voice link: when it changed what the
        voice loop is doing, the list is rebuilt for it. Cheap; NEVER raises."""
        try:
            if self.tiered() and self.sent_state and self.state() != self.sent_state:
                self.request()
        except Exception:  # noqa: BLE001
            logger.debug("[AsrContext] activity not read", exc_info=True)

    def _arm_lapse(self) -> None:
        """A conversation that ends by time alone (the follow-up window)
        sends no event when it does: one timer, set for that moment."""
        if self._lapse is not None:
            self._lapse.cancel()
            self._lapse = None
        if self._engagement is None:
            return
        try:
            engaged, lapses_in = self._engagement()
        except Exception:  # noqa: BLE001
            return
        if engaged and lapses_in is not None:
            self._lapse = asyncio.get_running_loop().call_later(max(float(lapses_in), 0.0) + 0.05, self.note_activity)

    def _weight_differs(self) -> bool:
        return (self.tiered() and self.sent_weight is not None and self._daemon_weight is not None
                and abs(self._daemon_weight - self.sent_weight) > 1e-9)

    def note_memory_changed(self, _kind: str = "") -> None:
        """JARVIS's memory kept something new: its names are read again, and
        the list rebuilt, before the next utterance."""
        if self._memory_fn is not None:
            self._memory_stale = True
            self.request()

    def phrases(self) -> List[str]:
        """The ranked, deduplicated, bounded list (see the module docstring)."""
        return self._rank(self._snapshot())

    def _built(self, inputs: "_Inputs") -> "Built":
        """The list to send for *inputs*, and the weight it may be given.
        Blocking (the dictionary, the calibration ledger): run off the loop."""
        if not self.tiered():
            phrases = self._rank(inputs)
            return Built(phrases, digest_of(phrases))
        from backend.voice import asr_bias_calibration as cal
        from backend.voice import asr_bias_tiers as tiers
        found = cal.records()
        phrases = self._tiered(inputs, cal.measured_insertions(found, inputs.profile))
        try:
            guard = cal.drift_policy()
        except Exception as exc:  # noqa: BLE001 -- no bounds to judge a calibration by: the wake phrases, unbiased
            logger.warning("[AsrContext] asr_bias.drift_guard does not hold (%s): the list is sent with no weight", exc)
            return Built(phrases, digest_of(phrases), inputs.state, cal.Chosen(0.0, cal.FALLBACK, "no drift guard"))
        memory = {normalize_phrase(n) for n in inputs.remembered}
        chosen = cal.choose(phrases, profile=inputs.profile, memory=memory, model=cal.model_id(),
                            known=cal.calibrations(found), found=guard)
        cal.note_drift(inputs.profile, inputs.state, chosen)
        return Built(phrases, digest_of(phrases), inputs.state, chosen)

    def _tiered(self, inputs: "_Inputs", measured: Iterable[str] = ()) -> List[str]:
        """The list for *inputs*' state (``asr_bias_tiers``): the state's
        sources, in rank order, less every damped phrase whose app is neither
        in front nor on JARVIS's display. With no tiers in the policy: the
        assistants' phrases alone."""
        from backend.voice import asr_bias_tiers as tiers
        found = tiers.policy_or_none()
        agents: List[str] = []
        for p in self._agents_fn():
            n = normalize_phrase(p)
            if n and n not in agents:
                agents.append(n)
        if found is None:
            return self._bounded(agents, inputs)
        sources = found["states"].get(inputs.state) or found["states"][tiers.STATE_IDLE]
        words = tiers.lexicon()
        groups = [[n for n in (normalize_phrase(x) for x in g) if n] for g in self._aliases_fn()]
        aliases: Dict[str, List[str]] = {}
        for g in groups:
            for member in g:
                aliases.setdefault(member, []).extend(x for x in g if x != member)
        # The apps a damped phrase is biased for all the same (the policy's "unless").
        excused = ((inputs.front if "focused" in found["unless"] else ())
                   + (inputs.on_ghost if "on_ghost_display" in found["unless"] else ()))
        allowed = set()
        for name in excused:
            key = normalize_phrase(name)
            allowed.add(key)
            allowed.update(aliases.get(key, ()))
        out: List[str] = list(agents) if "assistants" in sources else []
        seen = set(out)

        def add(p: Any) -> None:
            n = normalize_phrase(p)
            if not n or n in seen:
                return
            if n not in allowed and tiers.damped(n, words, found, measured):
                return
            seen.add(n)
            out.append(n)

        def add_app(name: str) -> None:
            add(name)
            for a in aliases.get(normalize_phrase(name), ()):
                add(a)

        if "running" in sources:
            for name in inputs.running + inputs.on_ghost:      # on JARVIS's display is running, reported or not
                add_app(name)
        if "remembered" in sources:
            for name in inputs.remembered:
                add(name)
        installed = {normalize_phrase(a.name) for a in inputs.installed}
        if "resolved" in sources:
            for name in inputs.resolved:
                if normalize_phrase(name) in installed:
                    add_app(name)
        if "installed" in sources:
            for a in sorted(inputs.installed, key=lambda a: (a.nesting, a.depth, normalize_phrase(a.name))):
                if a.nesting == 0:
                    add_app(a.name)
        return self._bounded(out, inputs)

    @staticmethod
    def _bounded(out: List[str], inputs: "_Inputs") -> List[str]:
        """Stage 4, for any list: less the quarantined, cut at the lower of
        the policy's ceiling and the daemon's own bound."""
        from backend.voice import asr_bias_ledger
        held = asr_bias_ledger.quarantined()
        out = [p for p in out if p not in held]
        found = _policy_or_none()
        bounds = [b for b in (inputs.max_phrases, found["max_phrases"] if found else None) if b is not None]
        return out[: min(bounds)] if bounds else out

    def _rank(self, inputs: "_Inputs") -> List[str]:
        groups = [[n for n in (normalize_phrase(x) for x in g) if n] for g in self._aliases_fn()]
        aliases: Dict[str, List[str]] = {}
        for g in groups:
            for member in g:
                aliases.setdefault(member, []).extend(x for x in g if x != member)
        out: List[str] = []
        seen = set()

        def add(p: Any) -> None:
            n = normalize_phrase(p)
            if n and n not in seen:
                seen.add(n)
                out.append(n)

        def add_app(name: str) -> None:
            add(name)
            for a in aliases.get(normalize_phrase(name), ()):
                add(a)

        for p in self._agents_fn():
            add(p)
        for name in inputs.running:
            add_app(name)
        for name in inputs.remembered:
            add(name)
        installed = {normalize_phrase(a.name) for a in inputs.installed}
        for name in inputs.resolved:
            if normalize_phrase(name) in installed:
                add_app(name)
        for a in sorted(inputs.installed, key=lambda a: (a.nesting, a.depth, normalize_phrase(a.name))):
            if a.nesting == 0:
                add_app(a.name)
        # Stage 4: a phrase heard in the room rather than from the user is
        # left out while quarantined (asr_bias_ledger); the list is cut at the
        # lower of the policy's ceiling and the daemon's own bound.
        return self._bounded(out, inputs)

    # -- push ---------------------------------------------------------------

    def request(self) -> None:
        """Rebuild and send, single-flight: a request while one runs is
        folded into one more pass."""
        self._dirty = True
        if self._task is None or self._task.done():
            self._task = asyncio.ensure_future(self._drain())

    async def _drain(self) -> None:
        while self._dirty:
            self._dirty = False
            if self.max_phrases is None:
                return                      # the daemon has not told us its bound yet
            if self._inventory_stale:
                self._inventory_stale = False
                self._installed, self._resolved = await self._inventory_fn()
            if self._memory_stale and self._memory_fn is not None:
                self._memory_stale = False
                try:
                    self._remembered = list(await self._memory_fn())
                except Exception:  # noqa: BLE001 -- the list is built without them
                    logger.debug("[AsrContext] remembered names unavailable", exc_info=True)
            if self._ghost_fn is not None:
                try:
                    self._ghost = list(await self._ghost_fn())
                except Exception:  # noqa: BLE001 -- nothing is known to be on JARVIS's display
                    self._ghost = []
            try:
                # Ranking every installed app with its aliases and digesting
                # the result is CPU work: on the loop it held it for 0.64 s
                # (stall dump 2026-11-16 08:13:11, in digest_of).
                built = await call_off_loop(self._built, self._snapshot())
            except Exception:  # noqa: BLE001
                logger.warning("[AsrContext] could not build the phrase list", exc_info=True)
                return
            await self._push(built)
            self._arm_lapse()

    async def _push(self, built: "Built") -> None:
        """Send what changed: the list, and -- with tiers -- its weight. The
        two are separate frames, so between them the daemon holds one of each
        generation: the LOWER weight always goes with whichever list is there
        (a weight that falls is sent before its longer list; one that rises,
        after its shorter one)."""
        weight = built.chosen.weight if built.chosen is not None else None
        current = self.sent_weight if self.sent_weight is not None else self._daemon_weight
        falls = weight is not None and (current is None or weight < current)
        if falls:
            await self._push_weight(built)
        d = built.digest
        if not (d == self.sent_digest and d == self._daemon_digest):
            try:
                ok = await self._send(built.phrases, d)
            except Exception:  # noqa: BLE001
                logger.debug("[AsrContext] send failed", exc_info=True)
                ok = False
            if not ok:
                return                                  # the weight that rises waits for its list
            self.sent_digest = d
            self._sent_phrases = list(built.phrases)
            self.sends += 1
            logger.info("[AsrContext] %d phrases sent to the daemon (%s)%s", len(built.phrases), d,
                        f" for {built.state}" if built.state else "")
        self.sent_state = built.state
        if weight is not None and not falls:
            await self._push_weight(built)

    async def _push_weight(self, built: "Built") -> None:
        weight = built.chosen.weight
        known = self.sent_weight if self._daemon_weight is None else self._daemon_weight
        if self._set_weight is None or (known is not None and abs(known - weight) <= 1e-9
                                         and self.sent_weight is not None):
            self.weight_basis = built.chosen.basis
            return
        try:
            ok = await self._set_weight(weight)
        except Exception:  # noqa: BLE001
            logger.debug("[AsrContext] weight not sent", exc_info=True)
            ok = False
        if ok:
            self.sent_weight, self._daemon_weight, self.weight_basis = weight, weight, built.chosen.basis
            logger.info("[AsrContext] bias weight %g for %s (%s: %s)", weight, built.state or "the list",
                        built.chosen.basis, built.chosen.why)

    async def wait_idle(self) -> None:
        """For tests and shutdown: the in-flight rebuild, if any, finishes."""
        while self._task is not None and not self._task.done():
            await self._task

    def note_transcript(self, text: str, *, addressed: bool) -> None:
        """One finished transcript, said to JARVIS or not: a sighting of each
        phrase the recogniser holds that it contains (asr_bias_ledger). A
        phrase quarantined by it is left out from the next build; the ledger
        is written off the loop. NEVER raises."""
        try:
            from backend.voice import asr_bias_ledger
            # What the recogniser is biased with NOW (a tiered list, once one was sent).
            held = self._sent_phrases if self._sent_phrases is not None else self.phrases()
            if asr_bias_ledger.note(text, addressed=addressed, phrases=held):
                self.request()
            loop = asyncio.get_running_loop()
            loop.run_in_executor(None, asr_bias_ledger.save)
        except RuntimeError:
            pass                                   # no loop: counted, written with the next one
        except Exception:  # noqa: BLE001
            logger.debug("[AsrContext] sighting not counted", exc_info=True)

    def status(self) -> Dict[str, Any]:
        return {"sent_digest": self.sent_digest, "daemon_digest": self._daemon_digest,
                "max_phrases": self.max_phrases, "running_apps": len(self._running),
                "installed_apps": len(self._installed), "remembered": len(self._remembered),
                "sends": self.sends, "tiered": self.tiered(), "state": self.sent_state,
                "weight_per_token": self.sent_weight, "weight_basis": self.weight_basis, "profile": self.profile}


#: The registry this process's voice loop installed (None: no voice loop here).
_CURRENT: Optional[AsrContextRegistry] = None


def note_transcript(text: str, *, addressed: bool) -> None:
    """A finished transcript for the process's registry (see
    :meth:`AsrContextRegistry.note_transcript`). NEVER raises."""
    if _CURRENT is not None:
        _CURRENT.note_transcript(text, addressed=addressed)


def current_running_apps() -> Tuple[str, ...]:
    """The apps running now as the recogniser's vocabulary follows them, most
    recent first; () where no voice loop runs. NEVER raises."""
    try:
        return _CURRENT.running_apps() if _CURRENT is not None else ()
    except Exception:  # noqa: BLE001
        logger.debug("[AsrContext] running apps not read", exc_info=True)
        return ()


def current_phrases() -> List[str]:
    """The phrases the recogniser is biased toward now -- the user's own
    vocabulary (assistants, apps, remembered names), ranked as the daemon
    holds them; [] where no voice loop runs. Read by the conversational brain
    to recover a phrase the recogniser still misheard (``spoken_names``).
    NEVER raises."""
    try:
        return _CURRENT.phrases() if _CURRENT is not None else []
    except Exception:  # noqa: BLE001 -- no vocabulary is no recovery, never a fault
        logger.debug("[AsrContext] phrases not read", exc_info=True)
        return []


def install(link: Any, *, engagement: Optional[Engagement] = None) -> AsrContextRegistry:
    """Keep *link*'s daemon fed with the context: rebuilt on its status,
    app events and app snapshots, and -- with the voice loop's *engagement*
    -- when what it is doing changes (``asr_bias_tiers``). The registry is
    the process's current one (:func:`current_phrases`)."""
    global _CURRENT

    async def send(phrases: List[str], digest: str) -> bool:
        return bool(await link.set_asr_context(phrases, digest))

    # The weight rides in the link's ONE configuration: the daemon rebuilds
    # its whole config from each "configure" (AudioDaemonConfig.applying), so
    # a frame carrying the weight alone would reset every other setting the
    # voice loop sent -- and a reconnect sends this same composition, so a
    # restarted daemon gets the weight with the rest.
    weight_now: Dict[str, str] = {}
    base = getattr(link, "_config", None) or (lambda: {})
    link._config = lambda: {**base(), **weight_now}

    async def set_weight(weight: float) -> bool:
        # The daemon applies it to the list it holds at once
        # (AudioDaemon.swift, "configure" -> applyAsrContext).
        weight_now[WEIGHT_KEY] = f"{weight:g}"
        return bool(await link._send({"type": "configure", "config": link._config()}))

    reg = AsrContextRegistry(send, memory=remembered_phrases, set_weight=set_weight, engagement=engagement,
                             ghost_apps=ghost_display_apps)
    _CURRENT = reg

    async def on_frame(f: Any) -> None:
        await reg.handle(f.type, f.payload)

    async def on_any(_f: Any) -> None:
        reg.note_activity()

    for kind in ("status", "app_event", "apps_running"):
        link.on(kind, on_frame)
    link.on("*", on_any)
    try:
        # The memory says when it kept a turn, an activity or a fact: the
        # names in it reach the recogniser before the next turn.
        from backend.core.voice_memory import get_voice_memory
        get_voice_memory().subscribe(reg.note_memory_changed)
    except Exception:  # noqa: BLE001 -- the list is still built, from apps and assistants
        logger.debug("[AsrContext] memory not followed", exc_info=True)
    return reg


__all__ = ["ALIAS_TABLES", "AsrContextRegistry", "InstalledApp",
           "agent_phrases", "alias_groups", "app_library_inventory", "bias_policy", "current_phrases", "decoded",
           "digest_of", "install", "memory_phrase_limit", "memory_phrases", "normalize_phrase", "note_transcript",
           "remembered_phrases", "corrected_phrases", "corrections_policy", "names_in", "note_outcomes_changed",
           "oov_span", "verified"]

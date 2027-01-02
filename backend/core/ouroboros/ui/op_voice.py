"""O+V's first-person voice: the sentences the cockpit says about an op.

The operator's complaint (2026-10-20) was that O+V "doesn't feel alive": the
transcript reported states (``✓ TestFailure · <goal> · 41s``, ``⎿ held for
review · self modification unsanctioned source``) where Claude Code talks
(``Done. The tests pass.``). This module is that voice.

Truthful by construction. Every sentence is composed from an event the
pipeline actually emitted -- the op's goal, its files, its outcome, its
reason code, its commit -- arranged by templates in ``voice_phrasebook.json``.
A template can only place what the event carried; nothing here can state a
fact the event did not. Where the model said something itself (a no-op's
reason, a tool preamble), that is the model's line and is rendered as such,
by the caller, beside these.

The words are DATA (``voice_phrasebook.json``, overridable whole with
``JARVIS_OV_VOICE_PHRASEBOOK``, re-read when the file changes): a new reason
code, a new kind of goal or a better sentence is an edit to a table, never a
code change. An unknown code still produces a sentence -- its words -- so a
table that lags the pipeline degrades to plain English, not to silence.

Stdlib only; no rendering, no markup. NEVER raises.
"""
from __future__ import annotations

import json
import os
import re
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, Iterable, Mapping, Optional, Tuple

PHRASEBOOK_ENV = "JARVIS_OV_VOICE_PHRASEBOOK"
#: Longest sentence the voice composes before it clips its free text.
SENTENCE_CHARS_ENV = "JARVIS_OV_VOICE_SENTENCE_CHARS"
_DEFAULT_SENTENCE_CHARS = 160
_MIN_SENTENCE_CHARS = 40
#: Bound on the (reason, files) holds :class:`Repeats` remembers.
REPEAT_MEMORY_ENV = "JARVIS_OV_VOICE_REPEAT_MEMORY"
_DEFAULT_REPEAT_MEMORY = 256

_PACKAGED = Path(__file__).with_name("voice_phrasebook.json")

#: Fields that hold the goal's free text and give way, longest first, when a
#: sentence is over budget. Everything else is exact: a clipped file list or
#: reason ("and 2 other…") loses the one thing the sentence is for.
_ELASTIC = ("finding", "instruction", "title", "note")

_TAG = re.compile(r"^\[(?P<source>[\w.-]+)/(?P<tag>[\w.-]+)\]\s*(?P<rest>.*)$")
_SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\[])")


# ---------------------------------------------------------------------------
# The phrasebook
# ---------------------------------------------------------------------------


_cache_lock = threading.Lock()
_cache: Dict[str, Any] = {"key": None, "book": {}}


def _phrasebook_path() -> Path:
    raw = os.environ.get(PHRASEBOOK_ENV, "").strip()
    return Path(raw).expanduser() if raw else _PACKAGED


def _load(path: Path) -> Dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def phrasebook() -> Dict[str, Any]:
    """The current phrasebook. Re-read when its file changes; an override
    that is missing or unreadable falls back to the packaged book, and a
    broken packaged book to an empty one (every sentence then degrades to
    its fields' plain words). NEVER raises."""
    path = _phrasebook_path()
    try:
        stat = path.stat()
        key = (str(path), stat.st_mtime_ns, stat.st_size)
    except OSError:
        key = (str(path), None, None)
    with _cache_lock:
        if _cache["key"] == key:
            return _cache["book"]
    book: Dict[str, Any] = {}
    for candidate in (path, _PACKAGED) if path != _PACKAGED else (_PACKAGED,):
        try:
            book = _load(candidate)
            break
        except Exception:  # noqa: BLE001 -- try the next source
            continue
    with _cache_lock:
        _cache["key"], _cache["book"] = key, book
    return book


def _table(name: str) -> Mapping[str, Any]:
    value = phrasebook().get(name)
    return value if isinstance(value, Mapping) else {}


def _list(name: str) -> Tuple[Any, ...]:
    value = phrasebook().get(name)
    return tuple(value) if isinstance(value, (list, tuple)) else ()


def _int_env(name: str, default: int, floor: int) -> int:
    try:
        return max(floor, int(os.environ.get(name, "") or default))
    except ValueError:
        return default


def sentence_chars() -> int:
    """``JARVIS_OV_VOICE_SENTENCE_CHARS``: the longest sentence composed."""
    return _int_env(SENTENCE_CHARS_ENV, _DEFAULT_SENTENCE_CHARS, _MIN_SENTENCE_CHARS)


# ---------------------------------------------------------------------------
# Words
# ---------------------------------------------------------------------------


def _clip(text: str, limit: int) -> str:
    from backend.core.ouroboros.ui.text_bounds import clip_words
    return clip_words(text, limit)


def words(code: object) -> str:
    """A code as words: ``review_expired`` -> ``review expired``."""
    return " ".join(str(code or "").replace("_", " ").split())


def plain(text: object) -> str:
    """Goal text as prose: markdown code marks removed, whitespace collapsed."""
    return " ".join(str(text or "").replace("`", "").split())


def name_path(path: object, budget: int = 0) -> str:
    """A path as the voice says it: whole when it fits ``budget``, else its
    last two parts (a sentence names a file; it does not need the tree)."""
    p = plain(path).replace("\\", "/").rstrip("/")
    if not p or budget <= 0 or len(p) <= budget:
        return p
    parts = [x for x in p.split("/") if x]
    return "/".join(parts[-2:]) if len(parts) > 2 else p


def name_files(paths: Iterable[object], budget: int = 0) -> str:
    """``a``, ``a and b``, ``a and 3 other files``. Empty when there are none."""
    seen, names = set(), []
    for raw in paths or ():
        name = name_path(raw, budget)
        if name and name not in seen:
            seen.add(name)
            names.append(name)
    if not names:
        return ""
    if len(names) == 1:
        return names[0]
    if len(names) == 2:
        return f"{names[0]} and {names[1]}"
    return f"{names[0]} and {len(names) - 1} other files"


def reason(code: object) -> str:
    """A reason code as the clause a sentence ends with.

    Matched by any ``:``-separated segment of the code, first segment first,
    so ``background_accepted:background_dw_blocked_by_topology:<prose>``
    finds the segment that means something. ``{detail}`` in an entry is the
    rest of the code in words. An unknown code is its own words."""
    found = _by_segment("reasons", code)
    if found is None:
        return words(str(code or "").split(":")[0])
    entry, detail = found
    if "{detail}" in entry and not detail:
        entry = entry.replace(" {detail}", "").replace("{detail}", "")
    return entry.replace("{detail}", detail).strip()


def source(code: object) -> str:
    """The kind of signal that started a job, as why it was started; a kind
    the table does not name is its own words, and none is ""."""
    key = str(code or "").strip()
    return str(_table("sources").get(key.lower()) or words(key))


def _by_segment(table_name: str, code: object) -> Optional[Tuple[str, str]]:
    """``(entry, detail)`` for the first ``:``-separated segment of ``code``
    the table names, with the rest of the code in words; None when no
    segment is named. The one matching rule for reasons and kinds."""
    raw = str(code or "").strip()
    if not raw:
        return None
    table = _table(table_name)
    segments = [s.strip() for s in raw.split(":")]
    for i, seg in enumerate(segments):
        entry = table.get(seg.lower())
        if isinstance(entry, str):
            return entry, words(" ".join(s for s in segments[i + 1:] if s))
    return None


def kind(code: object) -> str:
    """A reason code as the KIND of change it names, a noun phrase: what a
    standing approval says it covers ("don't ask again for <kind>").
    ``core_path_modification`` -> ``changes to core code``; an unknown code
    uses the table's ``_default`` with its words. "" for an empty code."""
    raw = str(code or "").strip()
    if not raw:
        return ""
    found = _by_segment("kinds", raw)
    if found is not None:
        return found[0]
    default = _table("kinds").get("_default")
    head = words(raw.split(":")[0])
    return default.replace("{words}", head) if isinstance(default, str) else head


def unspecified() -> str:
    """What the voice says when an outcome carried no reason at all."""
    return str(_table("reasons").get("_unspecified") or "")


def because(clause: str) -> str:
    return f", because {clause}" if clause else ""


# ---------------------------------------------------------------------------
# Composing a sentence
# ---------------------------------------------------------------------------


class _Fields(dict):
    def __missing__(self, key: str) -> str:   # a template naming an absent field
        return ""


def _finish(sentence: str) -> str:
    """Capital first letter -- unless the sentence opens with a name (a path,
    an identifier), which keeps its spelling -- and a full stop."""
    s = " ".join(sentence.split())
    if not s:
        return ""
    first = s.split(" ", 1)[0]
    if first.isalpha():
        s = s[0].upper() + s[1:]
    if s[-1] not in ".!?" and not s.endswith(("…", "...")):
        s += "."
    return s


def _fit(template: str, fields: Dict[str, str], limit: int) -> str:
    """Format ``template``; over ``limit``, clip the longest elastic field
    first (at a word) until it fits or nothing elastic is left to give."""
    fields = {k: str(v or "") for k, v in fields.items()}
    for _ in range(len(_ELASTIC) * 2):
        out = template.format_map(_Fields(fields))
        over = len(out) - limit
        if over <= 0:
            return out
        elastic = [k for k in _ELASTIC if len(fields.get(k, "")) > 12]
        if not elastic:
            return out
        longest = max(elastic, key=lambda k: len(fields[k]))
        fields[longest] = _clip(fields[longest], max(12, len(fields[longest]) - over))
    return template.format_map(_Fields(fields))


def say(name: str, *, limit: Optional[int] = None, **fields: Any) -> str:
    """The phrasebook's ``say[name]`` with ``fields``, finished as a sentence.

    When ``what`` is passed empty and a ``<name>_nothing_named`` twin exists,
    the twin is used -- "Done (4s)." rather than "Done. I changed  (4s).".
    Returns "" for an unknown template. NEVER raises."""
    try:
        table = _table("say")
        if "what" in fields and not fields.get("what"):
            name = f"{name}_nothing_named" if f"{name}_nothing_named" in table else name
        template = table.get(name)
        if not isinstance(template, str):
            return ""
        return _finish(_fit(template, dict(fields), limit or sentence_chars()))
    except Exception:  # noqa: BLE001
        return ""


def phrase(name: str, **fields: Any) -> str:
    """``say[name]`` formatted but NOT finished as a sentence -- a label, a
    hint, a fragment ("Yes", "press 1, 2 or 3"). "" for an unknown template.
    NEVER raises."""
    try:
        template = _table("say").get(name)
        if not isinstance(template, str):
            return ""
        return " ".join(template.format_map(_Fields({k: str(v) for k, v in fields.items()})).split())
    except Exception:  # noqa: BLE001
        return ""


def gate_choices(*, standing_word: str = "", kind_words: str = "") -> Tuple[Tuple[str, str], ...]:
    """The answers an approval gate offers, as ``(answer, label)`` in order.

    From the phrasebook's ``gate_choices`` table: each names the answer word
    a key sends and the template that labels it. A choice marked
    ``standing`` (yes, and don't ask again for this kind) is offered only
    when ``standing_word`` is given -- the gate's kind is grantable -- and its
    ``{standing}`` answer is that word. NEVER raises."""
    out = []
    for row in _list("gate_choices"):
        try:
            answer = str(row.get("answer", "") or "")
            if row.get("standing"):
                if not standing_word:
                    continue
                answer = answer.replace("{standing}", standing_word)
            label = phrase(str(row.get("say", "")), kind=kind_words)
            if answer and label:
                out.append((answer, label))
        except AttributeError:
            continue
    return tuple(out)


def count(n: int, name: str, key: str = "count") -> str:
    """``say[name]`` for a count, with its ``_one`` twin at 1."""
    table = _table("say")
    template = table.get(f"{name}_one") if n == 1 else None
    template = template if isinstance(template, str) else table.get(name)
    if not isinstance(template, str):
        return str(n)
    return template.format_map(_Fields({key: str(n), "steps": str(n)}))


# ---------------------------------------------------------------------------
# The opening: what O+V noticed, and what it is doing about it
# ---------------------------------------------------------------------------


def _sentences(text: str) -> Tuple[str, ...]:
    drops = []
    for pattern in _list("drop_sentences"):
        try:
            drops.append(re.compile(str(pattern), re.I))
        except re.error:
            continue
    out = []
    for s in _SENTENCE_BREAK.split(text):
        s = s.strip()
        if s and not any(d.search(s) for d in drops):
            out.append(s)
    return tuple(out)


def _instruction(sentence: str) -> str:
    """``sentence`` as what O+V will do, or "" when it is not an instruction:
    its first word is one of the phrasebook's verbs. The verb is lowered
    (``CREATE`` / ``Make`` -> ``create`` / ``make``); the rest is untouched."""
    first, _, rest = sentence.partition(" ")
    verbs = {str(v).lower() for v in _list("instruction_verbs")}
    if first.lower() not in verbs:
        return ""
    return f"{first.lower()} {rest}".strip().rstrip(".")


def opening(goal: object, *, source: object = "", targets: Iterable[object] = (),
            limit: Optional[int] = None) -> str:
    """The first thing O+V says about an op, from its goal.

    In order: a ``[source/tag] finding`` goal ("I found a latent defect in
    x.py: ..."); a goal one of the phrasebook's ``findings`` recognises; a
    goal that IS an instruction ("I'll make ..."); a finding followed by an
    instruction ("x has no tests, so I'll create ..."); a bare finding, with
    what O+V does about that kind of signal ("..., so I'm fixing it").
    "" for an empty goal. NEVER raises."""
    try:
        text = plain(goal)
        if not text:
            return ""
        limit = limit or sentence_chars()
        target = name_files(list(targets)[:1], budget=limit // 3)
        tagged = _TAG.match(text)
        if tagged:
            tag = _table("tags").get(tagged.group("tag").lower()) or words(tagged.group("tag"))
            return say("opening_tagged", limit=limit, tag=tag, what=target,
                       target=target, finding=tagged.group("rest").rstrip("."))
        for rule in _list("findings"):
            try:
                found = re.search(str(rule.get("match", "")), text, re.I)
            except (re.error, AttributeError):
                continue
            if found and isinstance(rule.get("say"), str):
                return _finish(_fit(rule["say"], dict(found.groupdict()), limit))
        parts = _sentences(text) or (text,)
        doing = _instruction(parts[0])
        if doing:
            return say("opening_instruction", limit=limit, instruction=doing)
        finding = parts[0].rstrip(".")
        for later in parts[1:]:
            doing = _instruction(later)
            if doing:
                return say("opening_finding_instruction", limit=limit,
                           finding=finding, instruction=doing)
        acts = _table("doing")
        doing = acts.get(str(source or "").lower()) or acts.get("_default") or ""
        return say("opening_finding", limit=limit, finding=finding, doing=doing)
    except Exception:  # noqa: BLE001
        return _finish(plain(goal))


# ---------------------------------------------------------------------------
# Not saying the same thing twice
# ---------------------------------------------------------------------------


class Repeats:
    """Has this already been said? A bounded memory of keys.

    For the governance lines: an op the gate holds again for the same reason
    on the same files is the same news, and announcing it each time buried
    the one hold that was new under a hundred that were not (157 identical
    holds in one session, measured 2026-10-20). Bounded by
    ``JARVIS_OV_VOICE_REPEAT_MEMORY``; the oldest key is forgotten first, so
    news that recurs after a long quiet is said again. Thread-safe."""

    def __init__(self, capacity: Optional[int] = None) -> None:
        self._capacity = capacity or _int_env(REPEAT_MEMORY_ENV, _DEFAULT_REPEAT_MEMORY, 8)
        self._seen: "OrderedDict[Any, None]" = OrderedDict()
        self._lock = threading.Lock()

    def first(self, key: Any) -> bool:
        """True the first time ``key`` is seen (and remembers it); False for
        a repeat, which also refreshes it."""
        with self._lock:
            if key in self._seen:
                self._seen.move_to_end(key)
                return False
            self._seen[key] = None
            while len(self._seen) > self._capacity:
                self._seen.popitem(last=False)
            return True


__all__ = [
    "PHRASEBOOK_ENV", "REPEAT_MEMORY_ENV", "SENTENCE_CHARS_ENV", "Repeats",
    "because", "count", "gate_choices", "kind", "name_files", "name_path", "opening", "phrase", "phrasebook",
    "plain", "reason", "say", "sentence_chars", "source", "unspecified", "words",
]

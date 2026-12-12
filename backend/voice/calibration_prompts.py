"""
calibration_prompts - what the operator reads aloud to calibrate the recogniser, written by nobody.

WHY
---
The calibration's lines were a hand-written file: twenty sentences with the
assistant's name (two of them naming apps), twenty without. A line somebody
typed measures the Mac they imagined. The apps whose names collide with
ordinary speech are THIS Mac's; the commands are the actions JARVIS declares
NOW; the words that sound like an app's name are in the dictionary.

WHAT
----
:func:`build` composes every line from a live authority; the policy
(``asr_bias.calibration_prompts``) says how many of each, and nothing here
is a sentence:

* **wake** (positives) -- the assistant's wake phrases
  (``wake_evidence.wake_phrases``), each at the START, in the MIDDLE and at
  the END of an ordinary sentence.
* **app_command** (positives) -- the assistant's name, a command, one of
  this Mac's apps. A command is the name of a declared action that takes an
  app (``app_rescoring.declared_actions``) and ends with the word its
  argument is called by (``open_app`` -> "open", ``switch_to_app`` ->
  "switch to"). The apps are picked from those installed
  (:func:`pick_apps`): so many whose names ordinary speech collides with,
  so many it does not.
* **adversarial** (negatives) -- for each picked app that collides: the
  dictionary's words one letter from its name that sound most like it
  (``asr_bias_tiers.neighbour_words``, ``spoken_names.alike``) and that
  people still write (the system's own spelling checker: the dictionary
  also holds words nobody has said in a century), each after a command --
  the hardest sentence for a bias toward that app to leave alone.
* **ordinary** (negatives) -- the summaries of JARVIS's own declared
  actions, cut at their first clause: sentences about what a person asks of
  it, with no assistant and no picked app named.

A line's id is a digest of its text: a recording made of it is found again
whatever else changes, and a line that changed is a new one. Clips recorded
before 2026-11-30 (from the hand-written file) stay valid: a clip is
measured against the text it was recorded with.

Blocking (the dictionary, the contracts): callers run it off the loop. Pure
given its inputs (:func:`compose`).
"""
from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Sequence, Tuple

logger = logging.getLogger("JARVIS.CalibrationPrompts")

POSITIVE, NEGATIVE = "positive", "negative"
#: What a line measures.
STRATUM_WAKE, STRATUM_APP, STRATUM_ADVERSARIAL, STRATUM_ORDINARY = "wake", "app_command", "adversarial", "ordinary"
#: Where in a sentence a wake phrase is said.
START, MIDDLE, END = "start", "middle", "end"
POSITIONS = (START, MIDDLE, END)

_CLAUSE_END = re.compile(r"[.:;(—]| -- ")
_WORD = re.compile(r"[^\W\d_]+(?:'[^\W\d_]+)?", re.UNICODE)


@dataclass(frozen=True)
class Prompt:
    id: str
    role: str
    text: str
    stratum: str = ""
    #: The apps it names, as the recogniser spells them (an app command).
    apps: Tuple[str, ...] = ()


def policy() -> Dict[str, Any]:
    """``asr_bias.calibration_prompts``, validated; raises when it does not hold."""
    from backend.core import policy_file
    found = dict((policy_file.section("asr_bias") or {})["calibration_prompts"])

    def whole(value: Any, name: str, least: int = 0) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value < least:
            raise ValueError(f"calibration_prompts.{name} must be a whole number of at least {least}")
        return value
    positions = [str(p) for p in found["wake_positions"]]
    if not positions or set(positions) - set(POSITIONS):
        raise ValueError(f"calibration_prompts.wake_positions names some of {list(POSITIONS)}")
    words, apps = dict(found["sentence_words"]), dict(found["apps"])
    least, most = whole(words["min"], "sentence_words.min", 1), whole(words["max"], "sentence_words.max", 1)
    if most < least:
        raise ValueError("calibration_prompts.sentence_words.max is below its min")
    alike = found["min_neighbour_alike"]
    if isinstance(alike, bool) or not isinstance(alike, (int, float)) or not 0.0 <= alike <= 1.0:
        raise ValueError("calibration_prompts.min_neighbour_alike must be between 0 and 1")
    return {"wake_positions": tuple(positions),
            "carriers_per_position": whole(found["carriers_per_position"], "carriers_per_position", 1),
            "commands_per_app": whole(found["commands_per_app"], "commands_per_app"),
            "neighbours_per_app": whole(found["neighbours_per_app"], "neighbours_per_app"),
            "min_neighbour_alike": float(alike),
            "ordinary_sentences": whole(found["ordinary_sentences"], "ordinary_sentences", 1),
            "sentence_words": (least, most),
            "apps": {"damped": whole(apps["damped"], "apps.damped"), "distinct": whole(apps["distinct"], "apps.distinct")}}


def _key(text: Any) -> str:
    from backend.voice.asr_context import normalize_phrase
    return normalize_phrase(text)


def _id(prefix: str, text: str) -> str:
    return f"{prefix}-{hashlib.sha256(_key(text).encode('utf-8')).hexdigest()[:10]}"


def _names(text: str, phrases: Sequence[str]) -> bool:
    said = f" {_key(text)} "
    return any(f" {p} " in said for p in phrases if p)


def slot_words(arguments: FrozenSet[str]) -> FrozenSet[str]:
    """The word an app argument is called by: the first word of each of
    *arguments* (``app_name`` -> "app")."""
    return frozenset(a.split("_")[0] for a in arguments if a)


def command_phrases(declared: Sequence[Tuple[str, Tuple[str, ...], str]], arguments: FrozenSet[str]) -> List[str]:
    """The commands an app is named after: the name of every action that
    takes one of *arguments* and ends with the argument's own word, less
    that word (``switch_to_app`` -> "switch to"). Shortest first."""
    slots = slot_words(arguments)
    out: List[str] = []
    for name, takes, _summary in declared:
        words = name.lower().split("_")
        if len(words) > 1 and words[-1] in slots and arguments & set(takes):
            phrase = " ".join(words[:-1])
            if phrase not in out:
                out.append(phrase)
    return sorted(out, key=lambda p: (len(p.split()), p))


def ordinary_sentences(declared: Sequence[Tuple[str, Tuple[str, ...], str]], *, least: int, most: int,
                       avoid: Sequence[str]) -> List[str]:
    """Sentences nobody wrote for this: each declared action's summary, cut
    at its first clause, of *least* to *most* plain words, naming none of
    *avoid*. One per distinct sentence, in the actions' own order."""
    out: List[str] = []
    seen = set()
    for _name, _takes, summary in declared:
        clause = " ".join(_CLAUSE_END.split(str(summary or ""), 1)[0].split())
        words = _WORD.findall(clause)
        if not least <= len(words) <= most or len(words) != len(clause.split()):
            continue                                  # too short, too long, or not plain words throughout
        key = _key(clause)
        if key in seen or _names(clause, avoid):
            continue
        seen.add(key)
        out.append(clause.lower())
    return out


def system_speller() -> Optional[Callable[[str], bool]]:
    """Whether the system's spelling checker takes a word as one written
    today (macOS: ``NSSpellChecker``); None where there is none."""
    try:
        from AppKit import NSSpellChecker
        checker = NSSpellChecker.sharedSpellChecker()
    except Exception:  # noqa: BLE001 -- not macOS, or no AppKit: every dictionary word is taken
        return None

    def written_today(word: str) -> bool:
        return checker.checkSpellingOfString_startingAt_(word, 0).length == 0
    return written_today


def neighbours_of(app: str, words: FrozenSet[str], found: Dict[str, Any], *, count: int, least_alike: float,
                  avoid: Sequence[str], familiar: Optional[Callable[[str], bool]] = None) -> List[str]:
    """The dictionary's words that sound most like *app*'s name: one letter
    from it (or from the ordinary word it is an inflection of -- and that
    word itself), at least *least_alike* (``spoken_names.alike``), naming
    none of *avoid*, and *familiar* (:func:`system_speller`) where that can
    be asked. The most alike first."""
    from backend.core.spoken_names import alike
    from backend.voice import asr_bias_tiers as tiers

    key = _key(app)
    base = tiers.base_form(key, words, found["inflections"])
    if not base:
        return []                                          # not an ordinary word (a name of several is not one)
    candidates = {base, *tiers.neighbour_words(base, words), *tiers.neighbour_words(key, words)}
    scored = sorted(((alike(key, c), c) for c in candidates
                     if c != key and len(c) > found["short_letters"] and not _names(c, avoid)
                     and (familiar is None or familiar(c))),
                    key=lambda s: (-s[0], s[1]))
    return [c for score, c in scored if score >= least_alike][: max(int(count), 0)]


def pick_apps(installed: Sequence[Any], in_use: Sequence[str], want: Dict[str, int], words: FrozenSet[str],
              found: Dict[str, Any], measured: Sequence[str] = ()) -> List[str]:
    """This Mac's apps the lines name: so many whose names ordinary speech
    collides with (``asr_bias_tiers.damped``) and so many it does not -- of
    one word each. The apps *in_use* come first, in their order (those open
    now, then those the user asked for lately): what is calibrated is what
    is used. Then, among the colliding, the most colliding; then as the
    recogniser's own list ranks them. Display names."""
    from backend.voice import asr_bias_tiers as tiers
    used = {}
    for n in in_use:
        used.setdefault(_key(n), len(used))
    names = {_key(a.name): a for a in installed if a.nesting == 0}
    for n in in_use:                                     # in use, though the inventory does not list it
        names.setdefault(_key(n), type("Used", (), {"name": str(n), "depth": 0, "nesting": 0})())
    damped: List[Tuple[Tuple[Any, ...], str]] = []
    distinct: List[Tuple[Tuple[Any, ...], str]] = []
    for key, a in names.items():
        if not key or " " in key:
            continue
        rank = (used.get(key, len(used)),)
        if tiers.damped(key, words, found, measured):
            damped.append(((*rank, -tiers.collision(key, words, found), a.depth, key), a.name))
        else:
            distinct.append(((*rank, a.depth, key), a.name))
    return ([n for _rank, n in sorted(damped)[: want["damped"]]]
            + [n for _rank, n in sorted(distinct)[: want["distinct"]]])


def _pause(words: Sequence[str]) -> Optional[int]:
    """The index of the first word a sentence pauses after (it ends with a
    comma), not its last; None when it does not pause."""
    return next((i for i, w in enumerate(words[:-1]) if w.endswith(",")), None)


def compose(*, name: str, wake: Sequence[str], apps: Sequence[str], damped_apps: Sequence[str],
            commands: Sequence[str], sentences: Sequence[str], neighbours: Dict[str, Sequence[str]],
            found: Dict[str, Any]) -> List[Prompt]:
    """The lines, positives and negatives interleaved (neither is read in
    one tired run). *name*: the assistant as it is shown; *wake*: its wake
    phrases, as the recogniser spells them; *neighbours*: app -> the words
    that sound like it. Pure."""
    shown = {w: " ".join(name if part == _key(name) else part for part in w.split()) for w in wake}
    positives: List[Prompt] = []
    negatives: List[Prompt] = []
    carriers = list(sentences)
    # The name is said in the middle only where a sentence pauses -- after a
    # clause ("open something on the user's screen, JARVIS, at once") --
    # never split into a phrase ("in a JARVIS span": unsayable, 2026-12-01).
    paused = [s for s in carriers if _pause(s.split()) is not None]
    for p, position in enumerate(found["wake_positions"]):
        pool = paused if position == MIDDLE else carriers
        for w_index, w in enumerate(wake):
            for k in range(found["carriers_per_position"]):
                if not pool:
                    break
                words = pool[(p * len(wake) + w_index + k * len(found["wake_positions"]) * len(wake)) % len(pool)].split()
                if position == START:
                    text = [f"{shown[w]},", *words]
                elif position == END:
                    text = [*words[:-1], f"{words[-1]},", shown[w]] if words else [shown[w]]
                else:
                    cut = _pause(words) + 1
                    text = [*words[:cut], f"{shown[w]},", *words[cut:]]
                positives.append(Prompt(_id("w", " ".join(text)), POSITIVE, " ".join(text), STRATUM_WAKE))
    for a_index, app in enumerate(apps):
        for k in range(min(found["commands_per_app"], len(commands))):
            text = f"{name} {commands[(a_index + k) % len(commands)]} {app}"
            positives.append(Prompt(_id("a", text), POSITIVE, text, STRATUM_APP, (_key(app),)))
    for a_index, app in enumerate(damped_apps):
        for k, word in enumerate(neighbours.get(app) or ()):
            text = f"{commands[(a_index + k) % len(commands)]} {word}" if commands else word
            negatives.append(Prompt(_id("h", text), NEGATIVE, text, STRATUM_ADVERSARIAL))
    for text in list(sentences)[: found["ordinary_sentences"]]:
        negatives.append(Prompt(_id("n", text), NEGATIVE, text, STRATUM_ORDINARY))
    out: List[Prompt] = []
    seen = set()
    for i in range(max(len(positives), len(negatives))):
        for row in (positives, negatives):
            if i < len(row) and row[i].id not in seen:
                seen.add(row[i].id)
                out.append(row[i])
    return out


def build(*, name: str, wake: Sequence[str], installed: Sequence[Any], in_use: Sequence[str],
          measured: Sequence[str] = (), familiar: Optional[Callable[[str], bool]] = None) -> List[Prompt]:
    """The lines for this Mac now (module docstring). Raises when the policy
    does not hold or there is nothing to say (no wake phrase names *name*,
    no ordinary sentence)."""
    from backend.voice import app_rescoring
    from backend.voice import asr_bias_tiers as tiers

    found, tier_policy = policy(), tiers.policy()
    rescoring = app_rescoring.policy()
    words = tiers.lexicon()
    mine = [w for w in (_key(w) for w in wake) if _key(name) in w.split()]
    if not mine:
        raise ValueError(f"no wake phrase names {name}")
    apps = pick_apps(installed, in_use, found["apps"], words, tier_policy, measured)
    damped_apps = [a for a in apps if tiers.damped(_key(a), words, tier_policy, measured)]
    declared = app_rescoring.declared_actions()
    avoid = [*(_key(w) for w in wake), *(_key(a) for a in apps)]
    least, most = found["sentence_words"]
    sentences = ordinary_sentences(declared, least=least, most=most, avoid=avoid)
    if not sentences:
        raise ValueError("no declared action's summary is an ordinary sentence")
    commands = command_phrases(declared, rescoring["arguments"])
    neighbours = {a: neighbours_of(a, words, tier_policy, count=found["neighbours_per_app"],
                                   least_alike=found["min_neighbour_alike"], avoid=avoid, familiar=familiar)
                  for a in damped_apps}
    return compose(name=name, wake=sorted(set(mine), key=lambda w: (len(w.split()), w)), apps=apps,
                   damped_apps=damped_apps, commands=commands, sentences=sentences, neighbours=neighbours,
                   found=found)


__all__ = ["END", "MIDDLE", "NEGATIVE", "POSITIONS", "POSITIVE", "Prompt", "START", "STRATUM_ADVERSARIAL",
           "STRATUM_APP", "STRATUM_ORDINARY", "STRATUM_WAKE", "build", "command_phrases", "compose",
           "neighbours_of", "ordinary_sentences", "pick_apps", "policy", "slot_words", "system_speller"]

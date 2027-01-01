"""
hearing_repair - may a reading whose words are split differently stand? Judged by its sounds, in two parts.

2027-01-01 02:01: "Hey JARVIS, can you hear me?" was heard as "hey jar
biscayami". The arbiter may only put back what was plausibly SAID, and it
compared word by word: no reading that moves a word boundary could pass, the
right one included. Here the changed words are compared as runs of sounds
(``phonemes``), and a repair stands only when BOTH of its parts do:

* **the wake name**: the sounds the alignment gives to it must be it
  ("jar bis", not "jar of olives", not "garbage");
* **what is left beside it**, each side on its own: a name that was heard
  never carries words that were not.

Loose sounds are for what is no word. The sounds of a word the dictionary
holds ("set a timer") are rewritten only by a near match (``sure_score``, or
``near_cost`` at most) -- else a name heard badly let "send the passwords"
stand for them; what the recogniser could not place ("biscayami") may be
further off (``min_command_phonetic_score``).

The words both hearings share are set aside first, and every run of words
that differs is judged alone, so a long sentence heard right cannot hide one
word that was made up. A change is judged here only when it brings back a
wake name, or stands in a turn that already holds one: ordinary talk is never
rewritten by its sound. A far repair (``repair.sure_score``) needs the owner's
verified voice and clean sound (:class:`Sound`). A repair that stands is still
a CHANGE to the hearing: what it does that cannot be undone is asked first
(``hearing_confirm.doubt_of``).

Everything is in the policy's ``repair``. NEVER raises: a fault repairs nothing.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache
from typing import Any, List, Mapping, Optional, Sequence, Tuple

from backend.voice import phonemes

logger = logging.getLogger(__name__)

_SCORES = ("min_wake_phonetic_score", "min_command_phonetic_score", "sure_score")


@dataclass(frozen=True)
class Policy:
    enabled: bool
    min_wake_phonetic_score: float
    min_command_phonetic_score: float
    sure_score: float
    max_phoneme_length_ratio: float
    length_slack: int
    near_cost: float
    far_min_snr_db: float
    max_phonemes: int
    costs: phonemes.Costs


@dataclass(frozen=True)
class Sound:
    """What is known of the turn's sound: was it the owner's verified voice,
    and how far over the room. Not known is not verified, and not clean."""

    verified: bool = False
    snr_db: Optional[float] = None


@dataclass(frozen=True)
class Verdict:
    """Whether a repair stands, why not, and its least scores (None: no such part)."""

    stands: bool
    why: str = ""
    wake: Optional[float] = None
    command: Optional[float] = None


def _read(found: Mapping[str, Any]) -> Policy:
    scores = {k: float(found[k]) for k in _SCORES}
    out = Policy(enabled=bool(found["enabled"]), max_phoneme_length_ratio=float(found["max_phoneme_length_ratio"]),
                 far_min_snr_db=float(found["far_min_snr_db"]), max_phonemes=int(found["max_phonemes"]),
                 length_slack=int(found["length_slack"]), near_cost=float(found["near_cost"]),
                 costs=phonemes.Costs(found["sounds"]), **scores)
    if (any(not 0.0 < s <= 1.0 for s in scores.values()) or out.max_phoneme_length_ratio < 1 or out.max_phonemes < 1
            or min(out.length_slack, out.near_cost) < 0):
        raise ValueError("scores in (0, 1], a length ratio of 1 or more, and room for at least one sound")
    return out


@lru_cache(maxsize=4)
def _kept(said: str) -> Policy:
    import json
    return _read(json.loads(said))


def policy() -> Optional[Policy]:
    """``repair``, validated (read again when it changes); None when it does
    not hold: nothing is repaired by sound. NEVER raises."""
    try:
        import json

        from backend.core import policy_file
        return _kept(json.dumps(policy_file.section("repair"), sort_keys=True))
    except Exception as exc:  # noqa: BLE001
        logger.warning("[HearingRepair] repair is not in the policy (%s): nothing is repaired by its sound", exc)
        return None


def _wake_at(words: Sequence[str]) -> Optional[Tuple[int, int]]:
    """The words [from, to) that are a wake name, or None."""
    from backend.voice.agent_registry import wake_span
    text = " ".join(words)
    span = wake_span(text)
    if span is None:
        return None
    return len(text[:span[0]].split()), len(text[:span[1]].split())


def _near(steps: Sequence[phonemes.Step], placed: Sequence[bool], found: Policy) -> bool:
    """Words heard as words are rewritten only by a near match: what their
    sounds cost. *placed*: for each sound heard, whether its word is one."""
    def of_a_word(s: phonemes.Step) -> bool:
        beside = (s.first,) if s.first is not None else (s.at[0] - 1, s.at[0])
        return all(placed[i] for i in beside if 0 <= i < len(placed))
    sure = [s for s in steps if of_a_word(s)]
    cost = sum(s.cost for s in sure)
    heard = sum(s.first is not None for s in sure)
    return cost <= found.near_cost or (heard > 0 and 1.0 - cost / heard >= found.sure_score)


def _command(steps: Sequence[phonemes.Step], placed: Sequence[bool], found: Policy) -> Tuple[float, str]:
    """A part that is not the wake name: its score, and why it does not hold ("" when it does)."""
    heard, said = sum(s.first is not None for s in steps), sum(s.second is not None for s in steps)
    most, least = max(heard, said), min(heard, said)
    score = max(0.0, 1.0 - sum(s.cost for s in steps) / most)
    if most - least > found.length_slack and most > found.max_phoneme_length_ratio * least:
        return score, "length"
    if not _near(steps, placed, found):
        return score, "known_words"
    return score, "" if score >= found.min_command_phonetic_score else "command"


def _commands(parts: Sequence[Sequence[phonemes.Step]], placed: Sequence[bool], wake: Optional[float],
              found: Policy) -> Verdict:
    """Every part beside the wake name, each on its own: the least of them decides."""
    scored = [_command(p, placed, found) for p in parts if p]
    score = _least([s for s, _why in scored])
    why = next((w for _s, w in scored if w), "")
    return Verdict(not why, why, wake, score)


def _run(heard: Sequence[str], said: Sequence[str], found: Policy) -> Verdict:
    """One run of changed words, by its sounds."""
    first, second = phonemes.phrase(heard), phonemes.phrase(said)
    if max(len(first), len(second)) > found.max_phonemes:
        return Verdict(False, "too_long")
    aligned, n = phonemes.align(first, second, found.costs), len(second)
    placed = [phonemes.known(w) for w in heard for _sound in phonemes.sounds(w)]
    at = _wake_at(said)
    if at is None:
        return _commands([aligned.steps], placed, None, found)
    start = len(phonemes.phrase(said[:at[0]]))
    end = start + len(phonemes.phrase(said[at[0]:at[1]]))
    wake = max(0.0, 1.0 - sum(s.cost for s in aligned.part(start, end, edges=False)) / (end - start))
    if wake < found.min_wake_phonetic_score:
        return Verdict(False, "wake", wake)
    beside = [aligned.part(0, start, edges=True), aligned.part(end, n, edges=True)]
    return _commands(beside, placed, wake, found)


def _least(scores: Sequence[Optional[float]]) -> Optional[float]:
    return min((s for s in scores if s is not None), default=None)


def _judge(heard: str, said: str, in_turn: bool, sound: Sound, found: Policy) -> Verdict:
    a, b = phonemes.words_of(heard), phonemes.words_of(said)
    if not in_turn and _wake_at(b) is None:
        return Verdict(False, "no_name")
    runs: List[Verdict] = []
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag != "equal":
            runs.append(_run(a[i1:i2], b[j1:j2], found))
    wake, command = _least([r.wake for r in runs]), _least([r.command for r in runs])
    why = next((r.why for r in runs if r.why), "")
    least = _least([wake, command])
    far = least is not None and least < found.sure_score
    if not why and far and not (sound.verified and sound.snr_db is not None and sound.snr_db >= found.far_min_snr_db):
        why = "far_unverified"
    return Verdict(not why, why, wake, command)


def judge(heard: str, said: str, *, in_turn: bool, sound: Sound = Sound(), found: Optional[Policy] = None) -> Verdict:
    """May the words *heard* be read as *said*? *in_turn*: the turn holds a
    wake name already, outside these words. NEVER raises."""
    try:
        found = found if found is not None else policy()
        if found is None or not found.enabled:
            return Verdict(False, "off")
        verdict = _judge(heard, said, in_turn, sound, found)
        logger.info("[HearingRepair] %s (wake %s, command %s)", "stands" if verdict.stands else verdict.why,
                    *("-" if s is None else f"{s:.2f}" for s in (verdict.wake, verdict.command)))
        return verdict
    except Exception:  # noqa: BLE001 -- a fault repairs nothing
        logger.warning("[HearingRepair] not judged", exc_info=True)
        return Verdict(False, "fault")


__all__ = ["Policy", "Sound", "Verdict", "judge", "policy"]

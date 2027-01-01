"""
phonemes - the sounds of a phrase, and how alike two phrases sound, whatever their words.

2027-01-01 02:01: "Hey JARVIS, can you hear me?" was heard as "hey jar
biscayami". The sounds are nearly right and no word boundary is: compared
word by word (``spoken_names.words_alike``) the right sentence scores 0.22.
Here a phrase is one run of sounds, its word boundaries dropped, and two runs
are aligned.

* :func:`sounds` -- a word's sounds (ARPAbet) from the CMU Pronouncing
  Dictionary (``backend/config/cmudict``: a sorted file searched where it
  lies, never loaded), else read letter by letter by the spelling rules of
  ``backend/config/letter_sounds.json``. Nothing leaves the machine.
* :class:`Costs` -- what it costs to take one sound for another, from the
  policy's ``repair.sounds``: how far apart they are made (place, manner,
  voicing; a vowel's height, backness, rounding, r-colour), the pairs named
  as close (b/v), and how easily each kind of sound is lost.
* :func:`align` -- Needleman-Wunsch over the two runs, O(M*N), and what each
  sound of the SECOND run cost, so a span of it can be judged on its own.

Pure, local, no model. :func:`sounds` and :func:`phrase` read two files the
first time (call them off the loop).
"""
from __future__ import annotations

import json
import mmap
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

_CONFIG = Path(__file__).resolve().parents[1] / "config"
_DICTIONARY = _CONFIG / "cmudict" / "pronunciations.txt"
_RULES = _CONFIG / "letter_sounds.json"
_WORD = re.compile(r"[a-z]+(?:'[a-z]+)*")
#: A reduced vowel (the dictionary's stress 0 on AH / IH): the one sound fast speech drops first.
REDUCED = "AX"


def words_of(text: str) -> List[str]:
    return _WORD.findall(str(text or "").lower().replace("’", "'"))


def _plain(phones: str) -> Tuple[str, ...]:
    return tuple(REDUCED if p in ("AH0", "IH0") else p.rstrip("012") for p in phones.split())


@lru_cache(maxsize=1)
def _dictionary() -> mmap.mmap:
    with open(_DICTIONARY, "rb") as f:
        return mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)


@lru_cache(maxsize=1)
def _rules() -> Dict[str, Tuple[str, ...]]:
    return {k: _plain(v) for k, v in json.loads(_RULES.read_text(encoding="utf-8"))["rules"].items()}


def _looked_up(word: str) -> Optional[Tuple[str, ...]]:
    """*word*'s line in the sorted dictionary, by halving."""
    data, key = _dictionary(), word.encode("ascii")
    low, high = 0, len(data)
    while low < high:
        start = data.rfind(b"\n", low, (low + high) // 2) + 1 or low
        end = data.find(b"\n", start)
        found, _, phones = data[start:end].partition(b" ")
        if found == key:
            return _plain(phones.decode("ascii"))
        if found < key:
            low = end + 1
        else:
            high = start
    return None


def _spelled(word: str) -> Tuple[str, ...]:
    """*word* read by its spelling: the longest rule that fits, left to right."""
    rules, text = _rules(), f"^{word.replace(chr(39), '')}$"
    longest = max(map(len, rules))
    out: List[str] = []
    at = 0
    while at < len(text):
        for size in range(min(longest, len(text) - at), 0, -1):
            found = rules.get(text[at:at + size])
            if found is not None:
                out.extend(found)
                at += size
                break
        else:
            at += 1                                        # ^, $ or a letter no rule reads
    return tuple(out)


@lru_cache(maxsize=4096)
def sounds(word: str) -> Tuple[str, ...]:
    """The sounds of one lower-case word."""
    return _looked_up(word) or _spelled(word)


@lru_cache(maxsize=4096)
def known(word: str) -> bool:
    """Is *word* in the pronouncing dictionary? One that is not is the
    recogniser spelling sounds it could not place ("biscayami")."""
    return _looked_up(word) is not None


def phrase(words: Sequence[str]) -> Tuple[str, ...]:
    """The sounds of *words* as one run: where a word ends is not kept."""
    return tuple(p for w in words for p in sounds(w))


class Costs:
    """What taking one sound for another costs, 0..1 (``repair.sounds``). A
    table that does not hold together raises (the caller repairs nothing)."""

    def __init__(self, found: Mapping[str, Any]) -> None:
        self._vowels = {k: tuple(map(float, v)) for k, v in found["vowels"].items()}
        self._consonants = {k: (str(v[0]), float(v[1]), float(v[2])) for k, v in found["consonants"].items()}
        self._manner = {k: float(v) for k, v in found["manner"].items()}
        self._sonorant = frozenset(found["sonorant"])
        self._weights = {k: float(v) for k, v in found["weights"].items()}
        #: The second of two alike ("jarvis stop": one S is said for both).
        self.twin = float(found["lost"]["twin"])
        phones = [*self._vowels, *self._consonants]
        self.lost = {p: self._lost(p, found["lost"]) for p in phones}
        self.swap = {(a, b): self._swap(a, b) for a in phones for b in phones}
        for pair, cost in found["close"].items():
            a, b = pair.split("-")
            self.swap[(a, b)] = self.swap[(b, a)] = float(cost)
        if any(not 0.0 <= c <= 1.0 for c in (self.twin, *self.lost.values(), *self.swap.values())):
            raise ValueError("a sound's cost is between 0 and 1")

    def _lost(self, phone: str, lost: Mapping[str, Any]) -> float:
        if phone in lost:
            return float(lost[phone])
        return float(lost["vowel"] if phone in self._vowels else lost[self._consonants[phone][0]])

    def _swap(self, a: str, b: str) -> float:
        if a == b:
            return 0.0
        w = self._weights
        if a in self._vowels and b in self._vowels:
            if REDUCED in (a, b):
                return w["reduced_vowel"]
            parts = zip(("height", "backness", "rounding", "r_colour"), self._vowels[a], self._vowels[b])
            return min(1.0, sum(w[k] * abs(x - y) for k, x, y in parts))
        if a in self._vowels or b in self._vowels:
            return 1.0
        (ma, pa, va), (mb, pb, vb) = self._consonants[a], self._consonants[b]
        cost = w["place"] * abs(pa - pb) + w["manner"] * abs(self._manner[ma] - self._manner[mb]) + w["voicing"] * abs(va - vb)
        return min(1.0, cost + (w["sonority"] if (ma in self._sonorant) != (mb in self._sonorant) else 0.0))


@dataclass(frozen=True)
class Step:
    """One step from the first run to the second: a sound taken for another,
    or one of either run that answers to none of the other (None)."""

    first: Optional[int]
    second: Optional[int]
    #: How many sounds of the first, and of the second, lie before this step.
    at: Tuple[int, int]
    cost: float


@dataclass(frozen=True)
class Alignment:
    """How the second run was reached from the first."""

    steps: Tuple[Step, ...]

    def part(self, start: int, end: int, *, edges: bool) -> Tuple[Step, ...]:
        """The steps of the second run's [start, end). *edges*: with the first
        run's sounds that fell exactly before it or exactly after it."""
        return tuple(s for s in self.steps if (
            start <= s.second < end if s.second is not None
            else (start <= s.at[1] <= end if edges else start < s.at[1] < end)))


def _unheard(second: Sequence[str], costs: Costs) -> List[float]:
    """What each sound of the second run costs when nothing was heard for it."""
    return [costs.twin if j and second[j - 1] == p else costs.lost[p] for j, p in enumerate(second)]


def _table(first: Sequence[str], second: Sequence[str], costs: Costs) -> List[List[float]]:
    lost, swap, unheard = costs.lost, costs.swap, _unheard(second, costs)
    row = [0.0]
    for cost in unheard:
        row.append(row[-1] + cost)
    table = [row]
    for a in first:
        gone, above, left = lost[a], row, row[0] + lost[a]
        row = [left]
        for j, b in enumerate(second):
            left = min(above[j] + swap[a, b], above[j + 1] + gone, left + unheard[j])
            row.append(left)
        table.append(row)
    return table


def align(first: Sequence[str], second: Sequence[str], costs: Costs) -> Alignment:
    """The cheapest way from *first* to *second*, walked back."""
    table = _table(first, second, costs)
    unheard, i, j = _unheard(second, costs), len(first), len(second)
    steps: List[Step] = []
    while i or j:
        here = table[i][j]
        if i and j and here == table[i - 1][j - 1] + costs.swap[first[i - 1], second[j - 1]]:
            i, j = i - 1, j - 1
            steps.append(Step(i, j, (i, j), costs.swap[first[i], second[j]]))
        elif i and here == table[i - 1][j] + costs.lost[first[i - 1]]:
            i -= 1
            steps.append(Step(i, None, (i, j), costs.lost[first[i]]))
        else:
            j -= 1
            steps.append(Step(None, j, (i, j), unheard[j]))
    return Alignment(tuple(reversed(steps)))


__all__ = ["Alignment", "Costs", "REDUCED", "Step", "align", "known", "phrase", "sounds", "words_of"]

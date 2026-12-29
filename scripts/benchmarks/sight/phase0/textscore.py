"""textscore -- how wrong a reading is, and how long readings took. Pure arithmetic.

Word error rate and character error rate are the edit distance between what
was expected and what was read (substitutions, insertions and deletions
each count one), over the length of what was expected. A rate can pass 1: a
reading with more wrong in it than the text has words.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Sequence


def edit_distance(expected: Sequence[Any], read: Sequence[Any]) -> int:
    """The fewest substitutions, insertions and deletions that turn *expected* into *read*."""
    row = list(range(len(read) + 1))
    for i, want in enumerate(expected, 1):
        before, row[0] = row[0], i
        for j, got in enumerate(read, 1):
            before, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, before + (want != got))
    return row[-1]


def squeezed(text: str) -> str:
    """*text* with every run of white space one space, and none at its ends."""
    return " ".join(text.split())


def rates(expected: str, read: str) -> Dict[str, Any]:
    """Word and character error rate of *read* against *expected*, and the counts behind them."""
    want_words, got_words = expected.split(), read.split()
    want_chars, got_chars = squeezed(expected), squeezed(read)
    out: Dict[str, Any] = {"words_expected": len(want_words), "words_read": len(got_words),
                           "chars_expected": len(want_chars), "chars_read": len(got_chars)}
    if want_words:
        out["wer"] = round(edit_distance(want_words, got_words) / len(want_words), 4)
    if want_chars:
        out["cer"] = round(edit_distance(want_chars, got_chars) / len(want_chars), 4)
    return out


def quantile(values: Sequence[float], q: float) -> float:
    """The smallest of *values* that at least a fraction *q* of them do not exceed (nearest rank)."""
    if not values:
        raise ValueError("no values: there is no quantile to give")
    ordered = sorted(values)
    return ordered[max(0, min(len(ordered) - 1, math.ceil(q * len(ordered)) - 1))]


def spread(values: Sequence[float], quantiles: Sequence[float]) -> Dict[str, Any]:
    """``n``, ``max`` and each of *quantiles* (0.95 -> ``p95``) of *values*; only ``n`` when there are none."""
    out: Dict[str, Any] = {"n": len(values)}
    if values:
        out.update({f"p{round(q * 100):g}": round(quantile(values, q), 3) for q in quantiles})
        out["max"] = round(max(values), 3)
    return out


def named(prefix: str, found: Dict[str, Any]) -> Dict[str, Any]:
    return {f"{prefix}.{key}": value for key, value in found.items()}


def within(value: float, bar: float) -> str:
    return "within" if value <= bar else "over"


__all__: List[str] = ["edit_distance", "named", "quantile", "rates", "spread", "squeezed", "within"]

"""sense_baseline - what is usual for a sense, learned from its own history, and when a reading is a surprise.

WHY
---
A sense that judges "slow" against a fixed budget is wrong on every machine
but the one the budget was measured on. The body sense and the hands sense
each judged against their OWN recent history instead -- a median per stage,
per operation in an app -- with the same rule, written twice. A third sense
(cockpit spec section 18.1: a learned baseline every sense shares) would have
written it a third time.

WHAT
----
One service, by key. A sense says what a reading is OF -- a key: the stage of
a turn, the operation in an app on a display -- and its value; this module
learns, per key, the usual (:class:`Usual`: the median, a robust spread, the
count) from the readings it is given, and answers whether a new reading is
a surprise against it under the sense's own :class:`Rule` (its policy's
``slow_factor`` / ``slow_excess_s`` / ``baseline_min_samples``):

* :func:`learn` -- the usual of every key seen at least ``min_samples`` times
  (fewer: no baseline, so nothing is judged against one);
* :func:`excess_s` -- the seconds a reading lies over its usual when it is
  slow: above ``slow_factor`` times the median AND at least ``slow_excess_s``
  over it; None when it is not (or there is no usual);
* :class:`P2Quantile` -- one tail quantile of a stream of readings, kept
  online in five numbers (Jain and Chlamtac's P-squared estimator): a slow
  reading is judged against the stream's own p95 without keeping its
  history (sight's hedge: a look slower than its own tail is asked again
  elsewhere);
* :func:`deviation` -- how far a reading lies from the usual in robust
  spreads (median absolute deviation, scaled to a standard deviation for a
  normal spread: ``MAD_TO_SIGMA``, a constant of arithmetic, not a tunable);
  None when the history does not vary.

The window is what the sense reads: its ledger's own bounds (the policy's).
Values are milliseconds, as every sense ledger keeps a duration; the rule's
excess is in seconds, as the policy writes it. Pure: no I/O, no state.
Python 3.9+.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass
from typing import Any, Dict, Hashable, Iterable, List, Mapping, Optional, Tuple

from backend.core.streaming_quantile import P2Quantile  # the engine's sight hedge reads it too: kept in core

#: The median absolute deviation of a normal distribution, times this, is
#: its standard deviation (1 / the 0.75 quantile of the standard normal).
MAD_TO_SIGMA = 1.0 / statistics.NormalDist().inv_cdf(0.75)


@dataclass(frozen=True)
class Rule:
    """When a reading is slow against its own usual (a sense's policy)."""
    slow_factor: float
    slow_excess_s: float
    min_samples: int

    @classmethod
    def of(cls, found: Mapping[str, Any]) -> "Rule":
        """The rule a sense's validated policy states (its ``slow_factor``,
        ``slow_excess_s`` and ``baseline_min_samples``)."""
        return cls(float(found["slow_factor"]), float(found["slow_excess_s"]), int(found["baseline_min_samples"]))


@dataclass(frozen=True)
class Usual:
    """What is usual for one key: the median, the median absolute deviation
    from it, and how many readings it was learned from."""
    median: float
    mad: float
    n: int


def _usual(values: List[float]) -> Usual:
    median = statistics.median(values)
    return Usual(median, statistics.median(abs(v - median) for v in values), len(values))


def learn(readings: Iterable[Tuple[Hashable, Any]], min_samples: int) -> Dict[Hashable, Usual]:
    """The usual of every key among *readings* (``(key, value)``) seen at
    least *min_samples* times. A value that is not a finite number is no
    reading."""
    seen: Dict[Hashable, List[float]] = {}
    for key, value in readings:
        if isinstance(value, bool):
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if number == number and abs(number) != float("inf"):
            seen.setdefault(key, []).append(number)
    return {key: _usual(values) for key, values in seen.items() if len(values) >= min_samples}


def excess_s(value_ms: float, usual: Optional[Usual], rule: Rule) -> Optional[float]:
    """The seconds *value_ms* lies over its *usual* when it is slow by
    *rule* (above ``slow_factor`` times the median and at least
    ``slow_excess_s`` over it); None when it is not, or there is no usual."""
    if usual is None or not value_ms > usual.median * rule.slow_factor:
        return None
    excess = (value_ms - usual.median) / 1000.0
    return excess if excess >= rule.slow_excess_s else None


def deviation(value: float, usual: Optional[Usual]) -> Optional[float]:
    """How many robust spreads *value* lies from its *usual* (signed: above
    is positive); None with no usual or one that does not vary."""
    if usual is None or usual.mad <= 0:
        return None
    return (value - usual.median) / (usual.mad * MAD_TO_SIGMA)


def medians(usual: Mapping[Hashable, Usual]) -> Dict[Hashable, float]:
    """Each key's median: the baseline as a reader shows it."""
    return {key: u.median for key, u in usual.items()}


__all__ = ["MAD_TO_SIGMA", "P2Quantile", "Rule", "Usual", "deviation", "excess_s", "learn", "medians"]

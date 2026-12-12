"""Exercise 5.4 — posture inference and the hysteresis gate that pins it (§37.5).

The strategic-direction block that CONTEXT_EXPANSION injects (§37.5, row 1 of its table) starts
with the *current* posture: the reading that ``PostureObserver`` has promoted into
``PostureStore``. Reimplement the two halves of how that reading is chosen:

* ``DirectionInferrer``'s pure inference: clip the twelve signals, take a weighted sum per
  posture, pick the winner with a fixed tie-break, compute a confidence from the gap between the
  top two scores, and fall back to MAINTAIN below the confidence floor;
* ``PostureObserver._process_bundle``'s hysteresis gate: a new reading replaces ``current`` only
  on a cold start, under an operator override, for the same posture, at or above the
  high-confidence bypass, or once the window has elapsed since the last *change*.

Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-v -k ex_5_4
Use only the standard library. Left out: the bounded arc-context nudge (pass no arc context),
the env weight override, history and audit files, and the stale-epoch write guard.
"""
from __future__ import annotations

from typing import Dict, NamedTuple, Optional, Tuple

# posture_observer.py:110-123 and direction_inferrer.py:122-130 defaults.
OBSERVER_INTERVAL_S = 300.0
HYSTERESIS_WINDOW_S = 900.0
HIGH_CONFIDENCE_BYPASS = 0.75
CONFIDENCE_FLOOR = 0.35
EPS = 1e-6

# _TIE_BREAK_ORDER (direction_inferrer.py:211-216): on equal scores the earlier posture wins.
TIE_BREAK_ORDER = ("CONSOLIDATE", "EXPLORE", "HARDEN", "MAINTAIN")
POSTURES = ("EXPLORE", "CONSOLIDATE", "HARDEN", "MAINTAIN")

# DEFAULT_WEIGHTS[signal][posture] (direction_inferrer.py:156-206), signals in _SIGNAL_NAMES order.
DEFAULT_WEIGHTS: Dict[str, Dict[str, float]] = {
    "feat_ratio":                     {"EXPLORE": +1.0, "CONSOLIDATE": -0.3, "HARDEN": -0.2, "MAINTAIN": 0.0},
    "fix_ratio":                      {"EXPLORE": -0.4, "CONSOLIDATE": 0.0, "HARDEN": +1.0, "MAINTAIN": 0.0},
    "refactor_ratio":                 {"EXPLORE": -0.2, "CONSOLIDATE": +0.8, "HARDEN": 0.0, "MAINTAIN": 0.0},
    "test_docs_ratio":                {"EXPLORE": -0.2, "CONSOLIDATE": +0.4, "HARDEN": +0.2, "MAINTAIN": +0.3},
    "postmortem_failure_rate":        {"EXPLORE": -0.8, "CONSOLIDATE": 0.0, "HARDEN": +1.2, "MAINTAIN": 0.0},
    "iron_gate_reject_rate":          {"EXPLORE": -0.5, "CONSOLIDATE": +0.2, "HARDEN": +0.9, "MAINTAIN": 0.0},
    "l2_repair_rate":                 {"EXPLORE": -0.3, "CONSOLIDATE": +0.3, "HARDEN": +0.6, "MAINTAIN": 0.0},
    "open_ops_normalized":            {"EXPLORE": +0.4, "CONSOLIDATE": -0.2, "HARDEN": 0.0, "MAINTAIN": 0.0},
    "session_lessons_infra_ratio":    {"EXPLORE": -0.2, "CONSOLIDATE": +0.2, "HARDEN": +0.7, "MAINTAIN": 0.0},
    "time_since_last_graduation_inv": {"EXPLORE": +0.3, "CONSOLIDATE": -0.4, "HARDEN": 0.0, "MAINTAIN": 0.0},
    "cost_burn_normalized":           {"EXPLORE": +0.2, "CONSOLIDATE": -0.3, "HARDEN": -0.2, "MAINTAIN": 0.0},
    "worktree_orphan_count":          {"EXPLORE": -0.2, "CONSOLIDATE": +0.5, "HARDEN": +0.2, "MAINTAIN": 0.0},
}
ORPHAN_SCALE = 10.0


def normalize(raw: Dict[str, float]) -> Dict[str, float]:
    """``_normalize``: every signal clipped to [0, 1], except ``worktree_orphan_count``, which is
    divided by 10 first. ``raw`` has all twelve keys."""
    raise NotImplementedError


def scores(raw: Dict[str, float], weights: Dict[str, Dict[str, float]] = DEFAULT_WEIGHTS) -> Dict[str, float]:
    """``_score`` over the normalized signals: score[p] = sum over signals of value * weight[p]."""
    raise NotImplementedError


def pick_winner(s: Dict[str, float]) -> Tuple[str, float, float]:
    """``_pick_winner``: (winner, top score, second score), sorting by descending score and then by
    TIE_BREAK_ORDER. O(P log P) for P postures."""
    raise NotImplementedError


def confidence(top: float, second: float) -> float:
    """``_confidence``: (top - second) / max(|top|, EPS), clamped to [0, 1]."""
    raise NotImplementedError


def infer(raw: Dict[str, float], floor: float = CONFIDENCE_FLOOR) -> Tuple[str, float]:
    """(posture, confidence). Below ``floor`` the posture is MAINTAIN, but the confidence returned is
    still the computed (low) one."""
    raise NotImplementedError


class Reading(NamedTuple):
    posture: str
    confidence: float
    inferred_at: float


class Decision(NamedTuple):
    promoted: bool    # did the reading become current?
    changed: bool     # ...and was it a different posture from the previous current (or a cold start)?


class PostureGate:
    """``current`` plus ``_last_change_at`` of a PostureObserver, and the gate between them."""

    def __init__(self, window: float = HYSTERESIS_WINDOW_S, bypass: float = HIGH_CONFIDENCE_BYPASS,
                 current: Optional[Reading] = None, last_change_at: Optional[float] = None) -> None:
        """``current`` and ``last_change_at`` model what a restarted observer hydrates from disk
        (``last_change_at`` is None when the durable change marker is missing)."""
        raise NotImplementedError

    def offer(self, reading: Reading, now: float, override_active: bool = False) -> Decision:
        """One cycle's gate (posture_observer.py:1534-1595). With ``prev`` the current reading:

        promote if prev is None; else if an override is active; else if reading.posture equals
        prev.posture (a refresh: it carries the new confidence and inferred_at); else if
        reading.confidence >= bypass; else if last_change_at is None and now - prev.inferred_at
        >= window; else if last_change_at is not None and now - last_change_at >= window.

        On promotion the reading becomes current; if it is a change (prev is None or a different
        posture) set last_change_at = now. A refresh leaves last_change_at alone. Without promotion
        nothing changes (the reading only goes to history, which is not modelled).
        """
        raise NotImplementedError

    @property
    def current(self) -> Optional[Reading]:
        raise NotImplementedError

    @property
    def last_change_at(self) -> Optional[float]:
        raise NotImplementedError

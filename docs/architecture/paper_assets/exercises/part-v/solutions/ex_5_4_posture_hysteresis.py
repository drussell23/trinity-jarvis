"""Reference solution for Exercise 5.4."""
from __future__ import annotations

from typing import Dict, NamedTuple, Optional, Tuple

OBSERVER_INTERVAL_S = 300.0
HYSTERESIS_WINDOW_S = 900.0
HIGH_CONFIDENCE_BYPASS = 0.75
CONFIDENCE_FLOOR = 0.35
EPS = 1e-6

TIE_BREAK_ORDER = ("CONSOLIDATE", "EXPLORE", "HARDEN", "MAINTAIN")
POSTURES = ("EXPLORE", "CONSOLIDATE", "HARDEN", "MAINTAIN")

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


def _clip(v: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return lo if v < lo else hi if v > hi else v


def normalize(raw: Dict[str, float]) -> Dict[str, float]:
    out = {k: _clip(float(raw[k])) for k in DEFAULT_WEIGHTS if k != "worktree_orphan_count"}
    out["worktree_orphan_count"] = _clip(raw["worktree_orphan_count"] / ORPHAN_SCALE)
    return out


def scores(raw: Dict[str, float], weights: Dict[str, Dict[str, float]] = DEFAULT_WEIGHTS) -> Dict[str, float]:
    s = {p: 0.0 for p in POSTURES}
    # Iterate signals in the fixed table order so float sums are reproducible.
    norm = normalize(raw)
    for signal in DEFAULT_WEIGHTS:
        row = weights.get(signal)
        if row is None:
            continue
        for p, w in row.items():
            s[p] += norm[signal] * w
    return s


def pick_winner(s: Dict[str, float]) -> Tuple[str, float, float]:
    tie = {p: i for i, p in enumerate(TIE_BREAK_ORDER)}
    ordered = sorted(s.items(), key=lambda kv: (-kv[1], tie[kv[0]]))
    second = ordered[1][1] if len(ordered) > 1 else 0.0
    return ordered[0][0], ordered[0][1], second


def confidence(top: float, second: float) -> float:
    return _clip((top - second) / max(abs(top), EPS))


def infer(raw: Dict[str, float], floor: float = CONFIDENCE_FLOOR) -> Tuple[str, float]:
    winner, top, second = pick_winner(scores(raw))
    conf = confidence(top, second)
    return ("MAINTAIN" if conf < floor else winner), conf


class Reading(NamedTuple):
    posture: str
    confidence: float
    inferred_at: float


class Decision(NamedTuple):
    promoted: bool
    changed: bool


class PostureGate:
    def __init__(self, window: float = HYSTERESIS_WINDOW_S, bypass: float = HIGH_CONFIDENCE_BYPASS,
                 current: Optional[Reading] = None, last_change_at: Optional[float] = None) -> None:
        self._window = window
        self._bypass = bypass
        self._current = current
        self._last_change_at = last_change_at

    def offer(self, reading: Reading, now: float, override_active: bool = False) -> Decision:
        prev = self._current
        if prev is None or override_active or reading.posture == prev.posture:
            promote = True
        elif reading.confidence >= self._bypass:
            promote = True
        elif self._last_change_at is None:
            # No durable change marker: the last *refresh* of current stands in for the last change.
            promote = now - prev.inferred_at >= self._window
        else:
            promote = now - self._last_change_at >= self._window
        if not promote:
            return Decision(False, False)
        changed = prev is None or prev.posture != reading.posture
        if changed:
            self._last_change_at = now
        self._current = reading
        return Decision(True, changed)

    @property
    def current(self) -> Optional[Reading]:
        return self._current

    @property
    def last_change_at(self) -> Optional[float]:
        return self._last_change_at

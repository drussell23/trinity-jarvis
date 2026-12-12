"""Reference solution for Exercise 11.1."""
from __future__ import annotations

from typing import Optional, Tuple

DEFAULT_POLL_S = 1.0
DEFAULT_SUSPEND_THRESHOLD_S = 5.0
DEFAULT_MARGIN_S = 90.0
DEFAULT_STALE_S = 120.0
KNOB_FLOOR_S = 30.0

PARENT_EXITED = "parent_exited"
WALL_BUDGET_EXCEEDED = "wall_budget_exceeded"
HEARTBEAT_STALE = "heartbeat_stale"


def suspend_detected(mono_delta: float, wall_delta: float, threshold: float) -> bool:
    # During a host suspend the wall clock jumps while the monotonic clock pauses.
    return (wall_delta - mono_delta) > threshold


def evaluate_kill(*, now_wall: float, armed_wall: float, last_beat_wall: float,
                  budget_s: float, stale_window_s: float, suspended: bool) -> Tuple[bool, str]:
    # The budget is checked first and is wall-authoritative: it fires across a suspend.
    if (now_wall - armed_wall) >= budget_s:
        return True, WALL_BUDGET_EXCEEDED
    if not suspended and (now_wall - last_beat_wall) >= stale_window_s:
        return True, HEARTBEAT_STALE
    return False, ""


def _knob(raw: Optional[str], default: float) -> float:
    text = (raw or "").strip()
    try:
        return float(text) if text else default
    except (TypeError, ValueError):
        return default


def sentinel_knobs(cap_s: float, margin_raw: Optional[str] = None,
                   stale_raw: Optional[str] = None) -> Tuple[float, float]:
    margin = max(KNOB_FLOOR_S, _knob(margin_raw, DEFAULT_MARGIN_S))
    stale = max(KNOB_FLOOR_S, _knob(stale_raw, DEFAULT_STALE_S))
    return float(cap_s) + margin, stale


class Sentinel:
    def __init__(self, *, armed_wall: float, armed_mono: float, budget_s: float,
                 stale_window_s: float, poll_s: float = DEFAULT_POLL_S,
                 suspend_threshold_s: float = DEFAULT_SUSPEND_THRESHOLD_S) -> None:
        self.armed_wall = armed_wall
        self.budget_s = budget_s
        self.stale_window_s = stale_window_s
        self.poll_s = poll_s
        self.suspend_threshold_s = suspend_threshold_s
        self._prev_wall = armed_wall
        self._prev_mono = armed_mono
        self.last_known_good_beat: Optional[float] = None
        self.read_failures = 0
        self.suppressed_polls = 0
        self.max_poll_drift_s = 0.0
        self.last_suspended = False

    def poll(self, now_wall: float, now_mono: float, beat: Optional[float],
             parent_alive: bool = True) -> Optional[str]:
        # 1. Clock deltas over this poll interval, then advance the reference.
        wall_delta = now_wall - self._prev_wall
        mono_delta = now_mono - self._prev_mono
        suspended = suspend_detected(mono_delta, wall_delta, self.suspend_threshold_s)
        self.last_suspended = suspended
        self._prev_wall, self._prev_mono = now_wall, now_mono
        self.max_poll_drift_s = max(self.max_poll_drift_s, wall_delta - self.poll_s)
        # 2. Nothing to guard once the parent is gone; checked before any kill decision.
        if not parent_alive:
            return PARENT_EXITED
        # 3. A failed read does not erase liveness that was already proven.
        if beat is not None:
            self.last_known_good_beat = beat
            self.read_failures = 0
            effective = beat
        else:
            self.read_failures += 1
            effective = (self.last_known_good_beat if self.last_known_good_beat is not None
                         else self.armed_wall)
        kill, reason = evaluate_kill(
            now_wall=now_wall, armed_wall=self.armed_wall, last_beat_wall=effective,
            budget_s=self.budget_s, stale_window_s=self.stale_window_s, suspended=suspended,
        )
        if (now_wall - effective) >= self.stale_window_s and suspended and not kill:
            self.suppressed_polls += 1
        return reason if kill else None

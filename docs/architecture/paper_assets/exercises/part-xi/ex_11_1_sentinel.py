"""Exercise 11.1 — the out-of-process sentinel: a wall budget, a heartbeat and a suspend test (§61).

The battle-test harness arms a separate OS process (``governance/external_watchdog.py``) that
SIGKILLs the organism when the session's wall budget runs out or its heartbeat goes stale. Rebuild
its decision logic as pure functions and a poll-by-poll state machine with injected clocks.

Fill in the functions and ``Sentinel.poll``. Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-xi -k ex_11_1
Use only the standard library.
"""
from __future__ import annotations

from typing import Optional, Tuple

# external_watchdog.run_watchdog defaults (external_watchdog.py:159-160).
DEFAULT_POLL_S = 1.0
DEFAULT_SUSPEND_THRESHOLD_S = 5.0
# harness._arm_external_watchdog (harness.py:9710-9716): margin and stale window, both floored at 30 s.
DEFAULT_MARGIN_S = 90.0
DEFAULT_STALE_S = 120.0
KNOB_FLOOR_S = 30.0

PARENT_EXITED = "parent_exited"
WALL_BUDGET_EXCEEDED = "wall_budget_exceeded"
HEARTBEAT_STALE = "heartbeat_stale"


def suspend_detected(mono_delta: float, wall_delta: float, threshold: float) -> bool:
    """True iff this poll interval looks like a host suspend: ``wall_delta - mono_delta > threshold``.

    Strictly greater: a gap exactly equal to the threshold is not a suspend. O(1).
    """
    raise NotImplementedError


def evaluate_kill(*, now_wall: float, armed_wall: float, last_beat_wall: float,
                  budget_s: float, stale_window_s: float, suspended: bool) -> Tuple[bool, str]:
    """One poll's kill decision, as ``(kill, reason)``.

    * ``now_wall - armed_wall >= budget_s``  ->  ``(True, WALL_BUDGET_EXCEEDED)``, even when suspended.
    * otherwise, if not suspended and ``now_wall - last_beat_wall >= stale_window_s``
      ->  ``(True, HEARTBEAT_STALE)``.
    * otherwise ``(False, "")``.
    The budget is checked first, so it wins when both hold. O(1).
    """
    raise NotImplementedError


def sentinel_knobs(cap_s: float, margin_raw: Optional[str] = None,
                   stale_raw: Optional[str] = None) -> Tuple[float, float]:
    """``(budget_s, stale_window_s)`` as the harness arms them for a wall cap of ``cap_s`` seconds.

    ``margin_raw`` and ``stale_raw`` are the raw env strings (``JARVIS_EXTERNAL_WATCHDOG_MARGIN_S``,
    ``JARVIS_EXTERNAL_WATCHDOG_STALE_S``) or None. Each is stripped; None, empty or unparsable means
    the default (90 and 120). Each value is then floored with ``max(30.0, value)``.
    The budget is ``cap_s + margin``.
    """
    raise NotImplementedError


class Sentinel:
    """The child's loop body (``run_watchdog``, external_watchdog.py:154-318), one ``poll`` per wake-up.

    The constructor receives the arm-time clocks. Keep these public attributes up to date:
    ``last_known_good_beat`` (None until a beat is read), ``read_failures`` (consecutive failed reads),
    ``suppressed_polls`` (polls whose staleness held but was suppressed by a suspend and did not kill),
    ``max_poll_drift_s`` (largest ``wall_delta - poll_s`` seen, starting at 0.0) and ``last_suspended``.
    """

    def __init__(self, *, armed_wall: float, armed_mono: float, budget_s: float,
                 stale_window_s: float, poll_s: float = DEFAULT_POLL_S,
                 suspend_threshold_s: float = DEFAULT_SUSPEND_THRESHOLD_S) -> None:
        raise NotImplementedError

    def poll(self, now_wall: float, now_mono: float, beat: Optional[float],
             parent_alive: bool = True) -> Optional[str]:
        """Process one wake-up. Returns a kill reason (the loop then ends) or None.

        In this order, as the real loop does:
          1. ``wall_delta`` and ``mono_delta`` are measured from the previous poll (from the arm time
             for the first poll); ``suspended`` is ``suspend_detected(mono_delta, wall_delta, ...)``;
             the previous-poll clocks are then advanced, and ``max_poll_drift_s`` updated.
          2. ``parent_alive`` False  ->  return ``PARENT_EXITED`` (before any kill decision).
          3. ``beat`` is the heartbeat file's value, or None when the read failed. A read beat becomes
             ``last_known_good_beat`` and resets ``read_failures``; a failed read increments it.
             The beat the decision uses is the read beat, else the last known good beat, else the
             arm wall time (a parent that never beat is still governed by the budget).
          4. Decide with ``evaluate_kill``; count a suppressed poll as described above.
        O(1) per poll.
        """
        raise NotImplementedError

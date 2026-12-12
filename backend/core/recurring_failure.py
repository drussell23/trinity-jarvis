"""recurring_failure -- a failure on a recurring path is always visible (kernel audit K6).

The kernel's periodic loops handled an error by logging it at ``debug`` -- a
no-op unless the kernel runs verbose -- and trying again next tick. A broken
monitor repeated its failure forever, at full rate, unseen. Every such
handler now makes one call::

    except Exception as exc:
        await recurring_failure.after(exc)

which:

* names the loop from the caller's own frame (``path in Qualified.name``),
  so no handler has to spell its name;
* says the failure at WARNING -- once per ``say_every_s`` for the same loop and
  error type, so a failing loop cannot flood the log, and a NEW error type
  is said at once (the limiter keys on the site and the type);
* counts the streak and backs off: the first failure retries at the loop's
  own pace, each further one waits twice as long, up to ``max_backoff_s``;
* forgets a streak when the loop has gone ``streak_gap_s`` without failing,
  so a loop needs no "it worked" call;
* reports a loop failing ``degraded_after`` times in a row in
  :func:`degraded`.

A hook on a per-turn path (not a loop) calls :func:`on_turn` instead: the
failure is a failed stage on that turn's trace, and said the same way.

Bounds live in ``brain_selection_policy.yaml`` (``recurring_failure``). When
the policy does not give them, every failure is still said, without backoff:
a missing setting never silences anything. Cancellation is never a failure.
"""
from __future__ import annotations

import asyncio
import logging
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

logger = logging.getLogger("jarvis.recurring_failure")

SECTION = "recurring_failure"
_KEYS = ("first_backoff_s", "max_backoff_s", "streak_gap_s", "say_every_s", "degraded_after")
_ERROR_CHARS = 300


@dataclass(frozen=True)
class Bounds:
    """The policy's bounds (``recurring_failure``), validated."""
    first_backoff_s: float
    max_backoff_s: float
    streak_gap_s: float
    say_every_s: float
    degraded_after: int


def parse(section: Dict[str, Any]) -> Optional[Bounds]:
    """*section* as bounds; None when one is missing, not a positive number,
    or the first backoff exceeds the most."""
    try:
        values = [float(section[key]) for key in _KEYS]
    except (KeyError, TypeError, ValueError):
        return None
    if any(value <= 0 or isinstance(section[key], bool) for key, value in zip(_KEYS, values)):
        return None
    if values[0] > values[1]:
        return None
    return Bounds(*values[:4], degraded_after=int(values[4]))


def bounds() -> Optional[Bounds]:
    try:
        from backend.core import policy_file
        return parse(policy_file.section(SECTION))
    except Exception:  # noqa: BLE001 -- unreadable: every failure is said, no backoff
        return None


@dataclass
class Streak:
    """One loop's failures in a row."""
    count: int = 0
    first_at: float = 0.0
    last_at: float = 0.0
    last_error: str = ""
    said_at: Dict[str, float] = field(default_factory=dict)


_STREAKS: Dict[str, Streak] = {}
_LOCK = threading.Lock()


def _record(site: str, kind: str, error: str, now: float, b: Optional[Bounds]) -> "tuple[Streak, bool]":
    """Count the failure; whether it is due to be said."""
    with _LOCK:
        streak = _STREAKS.get(site)
        if streak is None or (b is not None and now - streak.last_at > b.streak_gap_s):
            streak = _STREAKS[site] = Streak(first_at=now)
        streak.count, streak.last_at, streak.last_error = streak.count + 1, now, error
        said = streak.said_at.get(kind)
        due = b is None or said is None or now - said >= b.say_every_s
        if due:
            streak.said_at[kind] = now
        return streak, due


def backoff_s(count: int, b: Optional[Bounds]) -> float:
    """The wait after the *count*-th failure in a row: none after the first."""
    if b is None or count < 2:
        return 0.0
    return min(b.max_backoff_s, b.first_backoff_s * 2.0 ** (count - 2))


def note(exc: BaseException, *, site: str, now: Optional[float] = None) -> float:
    """Count and (rate-limited) say a failure of the loop at *site*; the
    seconds it should wait before its next tick. Cancellation: 0, unsaid."""
    if isinstance(exc, asyncio.CancelledError):
        return 0.0
    b = bounds()
    kind = type(exc).__name__
    error = f"{kind}: {exc}"[:_ERROR_CHARS]
    streak, due = _record(site, kind, error, time.monotonic() if now is None else now, b)
    delay = backoff_s(streak.count, b)
    if due:
        degraded = b is not None and streak.count >= b.degraded_after
        logger.warning("[RecurringFailure] %s failed (%d in a row): %s%s", site, streak.count, error,
                       f"; degraded, next try in {delay:.0f}s" if degraded else "")
    return delay


def site_of(frame: Any) -> str:
    """``path in Qualified.name`` of *frame*'s code (``turn_trace.place``): two
    loops with one bare name (``_health_monitor_loop``) are two sites."""
    try:
        from backend.core import turn_trace
        code = frame.f_code
        return turn_trace.place(code.co_filename, getattr(code, "co_qualname", code.co_name))
    except Exception:  # noqa: BLE001
        return getattr(getattr(frame, "f_code", None), "co_name", "unknown")


async def after(exc: BaseException, *, site: Optional[str] = None) -> None:
    """For a recurring task's ``except``: count, say, and wait out the backoff."""
    delay = note(exc, site=site or site_of(sys._getframe(1)))
    if delay > 0:
        await asyncio.sleep(delay)


def on_turn(exc: BaseException, stage: str) -> None:
    """A per-turn path failed (a hook a heard turn passes through): a failed
    stage *stage* on the current turn's trace, and said as a failure of the
    site ``turn: <stage>``. NEVER raises."""
    try:
        from backend.core import turn_trace
        turn_trace.finish(turn_trace.start(stage), exc)
    except Exception:  # noqa: BLE001 -- the trace is best effort; the saying is not
        pass
    note(exc, site=f"turn: {stage}")


def degraded(now: Optional[float] = None) -> Dict[str, Dict[str, Any]]:
    """Loops failing ``degraded_after`` times in a row within ``streak_gap_s``."""
    b = bounds()
    if b is None:
        return {}
    now = time.monotonic() if now is None else now
    with _LOCK:
        return {site: {"count": s.count, "since_s": now - s.first_at, "last_error": s.last_error}
                for site, s in _STREAKS.items()
                if s.count >= b.degraded_after and now - s.last_at <= b.streak_gap_s}


def reset_for_tests() -> None:
    with _LOCK:
        _STREAKS.clear()

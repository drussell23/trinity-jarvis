"""host_power - was this machine asleep? One answer, for every watchdog.

JARVIS watches itself: the event loop for stalls, the microphone tap for
silence, a spawn for how long it kept the loop, the voice model for a slow
touch. Every one of those watchdogs measures time, and every one of them
read a sleeping Mac as its own fault.

2026-11-30, 09:09-10:04: the operator stepped away and the Mac slept on
battery, waking briefly every few minutes for maintenance (``pmset -g log``:
DarkWake at 09:49:12, 09:55:06, 10:00:46; FullWake at 10:04:51). The log of
that hour reads as a system falling apart -- "EVENT LOOP STALLED 3.60s at
09:55:08 -- JARVIS could not respond to anything", stalls #103 to #110, "raw
tap stalled ... trails 602854 ms", "a spawn kept the loop waiting", "a touch
took 210 ms" -- and every one of those lines is within seconds of a wake.
Nothing was wrong. Each watchdog had no way to know, and each would have
needed its own guess.

THE FACT, NOT A GUESS
---------------------
The operating system keeps two clocks that agree except for one thing: one
stops while the machine is suspended and one does not (macOS:
``CLOCK_UPTIME_RAW`` and ``CLOCK_MONOTONIC_RAW``; Linux: ``CLOCK_MONOTONIC``
and ``CLOCK_BOOTTIME``). Their difference is exactly the time this machine
has been suspended since it booted (:func:`suspended_s`) -- read in two
system calls, with nothing to subscribe to and nothing to poll. When it
grows between two readings, the machine slept in between, by that much.

:class:`Watch` remembers the last time it grew (:meth:`Watch.observe`), so a
watchdog asks one question: :func:`waking` -- did this machine wake so
recently (``host_power.wake_settle_s``) that being slow now is the waking
itself (pages come back from disk, devices restart, the display re-attaches)?

:func:`wake_state` is the same fact for a watchdog that keeps state of its
own (a silence timer, a "usually within" baseline): a count of wakes that
only ever grows (``epoch``), so it can reset itself exactly once per wake by
comparing the epoch it last saw -- with no window of its own to tune. The
one warm-up bound stays ``wake_settle_s`` (``WakeState.waking``).

Where the two clocks cannot be read, the answer is "it never slept": a
watchdog then reports as before, which is the honest fallback.

The bounds are the policy's (``host_power``); nothing is assumed when it
cannot be read (no sleep is recognised, said once). Thread-safe (the loop,
the stall sampler's thread and spawning threads all ask). NEVER raises.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

#: (the clock that runs through a suspension, the clock that stops), by platform availability.
_PAIRS: Tuple[Tuple[str, str], ...] = (("CLOCK_MONOTONIC_RAW", "CLOCK_UPTIME_RAW"),      # macOS
                                       ("CLOCK_BOOTTIME", "CLOCK_MONOTONIC"))            # Linux


def _pair() -> Optional[Tuple[int, int]]:
    for through, stops in _PAIRS:
        if hasattr(time, through) and hasattr(time, stops):
            return getattr(time, through), getattr(time, stops)
    return None


def suspended_s() -> Optional[float]:
    """Seconds this machine has been suspended since it booted, or None
    where it cannot be told. Only its GROWTH means anything. NEVER raises."""
    try:
        pair = _pair()
        if pair is None:
            return None
        return max(0.0, time.clock_gettime(pair[0]) - time.clock_gettime(pair[1]))
    except Exception:  # noqa: BLE001
        return None


_said: Dict[str, bool] = {}


def policy() -> Optional[Dict[str, float]]:
    """``host_power`` from the policy file, checked whole; None when it is
    absent or does not hold (said once): no sleep is recognised."""
    try:
        from backend.core import policy_file
        found = policy_file.section("host_power") or {}
        out = {"min_sleep_s": float(found["min_sleep_s"]), "wake_settle_s": float(found["wake_settle_s"])}
        if out["min_sleep_s"] <= 0 or out["wake_settle_s"] <= 0:
            raise ValueError("min_sleep_s and wake_settle_s are above zero")
        return out
    except Exception as exc:  # noqa: BLE001
        if not _said.get("policy"):
            _said["policy"] = True
            logger.warning("[HostPower] host_power in the policy does not hold (%s: %s): a sleeping machine is "
                           "not recognised", type(exc).__name__, exc)
        return None


@dataclass(frozen=True)
class Wake:
    """One time the machine came back from being suspended."""

    slept_s: float          # how long it was suspended, that time
    at: float               # time.monotonic() when it was noticed (at most one observation after the wake)
    at_wall: float          # time.time() then

    def said(self) -> str:
        return (f"the Mac was asleep for {self.slept_s:.0f} s until "
                f"{time.strftime('%H:%M:%S', time.localtime(self.at_wall))}")


@dataclass(frozen=True)
class WakeState:
    """What a watchdog with state of its own compares against (module docstring)."""

    epoch: int                                 # how many times the machine has woken while this process watched
    last_wake_monotonic_s: Optional[float]     # time.monotonic() when the last wake was noticed; None: it never slept
    slept_duration_s: float                    # how long it was suspended that last time (0.0: it never slept)
    waking: bool                               # still within ``host_power.wake_settle_s`` of that wake


class Watch:
    """Notices each time the machine was suspended (module docstring)."""

    def __init__(self, *, suspended: Callable[[], Optional[float]] = suspended_s,
                 monotonic: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time) -> None:
        self._suspended, self._monotonic, self._wall = suspended, monotonic, wall
        self._lock = threading.Lock()
        self._seen: Optional[float] = suspended()
        self.last: Optional[Wake] = None
        #: How long the machine has been suspended while this watch existed.
        self.slept_s = 0.0
        self.wakes = 0

    def observe(self, *, min_sleep_s: float) -> Optional[Wake]:
        """Read the clocks. The wake, when the machine was suspended for at
        least *min_sleep_s* since the last reading; else None."""
        now = self._suspended()
        with self._lock:
            if now is None or self._seen is None:
                self._seen = now
                return None
            grew = now - self._seen
            if grew < min_sleep_s:
                return None                      # (kept: several short suspensions add up to one that counts)
            self._seen = now
            self.last = Wake(grew, self._monotonic(), self._wall())
            self.slept_s += grew
            self.wakes += 1
            return self.last

    def waking(self, *, min_sleep_s: float, wake_settle_s: float) -> Optional[Wake]:
        """The last wake, when it was noticed within *wake_settle_s* of now
        (after reading the clocks once more); else None."""
        self.observe(min_sleep_s=min_sleep_s)
        with self._lock:
            last = self.last
        if last is None or self._monotonic() - last.at > wake_settle_s:
            return None
        return last


_WATCH: Optional[Watch] = None
_GUARD = threading.Lock()


def get() -> Watch:
    """This process's watch."""
    global _WATCH
    with _GUARD:
        if _WATCH is None:
            _WATCH = Watch()
        return _WATCH


def waking() -> Optional[Wake]:
    """Did this machine wake so recently that slowness now is its waking?
    The wake, or None (also when the policy cannot be read). NEVER raises."""
    try:
        found = policy()
        if found is None:
            return None
        return get().waking(min_sleep_s=found["min_sleep_s"], wake_settle_s=found["wake_settle_s"])
    except Exception:  # noqa: BLE001
        return None


def wake_state() -> WakeState:
    """The wake epoch and the last wake, after reading the clocks once.
    "It never slept" (epoch 0) when the policy or the clocks cannot be read.
    NEVER raises."""
    try:
        found = policy()
        if found is None:
            return WakeState(0, None, 0.0, False)
        watch = get()
        recent = watch.waking(min_sleep_s=found["min_sleep_s"], wake_settle_s=found["wake_settle_s"])
        last = watch.last
        return WakeState(watch.wakes, last.at if last is not None else None,
                         last.slept_s if last is not None else 0.0, recent is not None)
    except Exception:  # noqa: BLE001
        return WakeState(0, None, 0.0, False)


def status() -> Dict[str, Any]:
    """What the watch has seen (for health reports). NEVER raises."""
    try:
        watch = get()
        return {"wakes": watch.wakes, "slept_s": round(watch.slept_s, 1),
                "last": watch.last.said() if watch.last is not None else ""}
    except Exception:  # noqa: BLE001
        return {"wakes": 0, "slept_s": 0.0, "last": ""}


def reset_for_tests() -> None:
    global _WATCH
    with _GUARD:
        _WATCH = None
    _said.clear()


__all__ = ["Wake", "WakeState", "Watch", "get", "policy", "reset_for_tests", "status", "suspended_s", "wake_state",
           "waking"]

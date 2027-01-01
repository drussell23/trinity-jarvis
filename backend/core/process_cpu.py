"""process_cpu -- what one process spent on the CPU between two looks, with nobody sleeping for it.

``proc.cpu_percent(interval)`` sleeps for the interval in whoever asks, and handed to a worker
thread it sleeps there. The same answer comes from the process's own CPU clock, which is read at
once: look before the work that takes time anyway, look again after it, divide what was spent by
the time between.

A figure is given only when both looks are of the same process (pid AND start time: a pid is
reused, and a ``psutil.Process`` remembers its start time, so every look builds a new one) over a
window the policy accepts. Anything else -- no first look, access denied, a clock that went
backwards, a window too short for the clock's tick or too long to mean anything -- is UNKNOWN and
never idle: a busy process must not be called hung because it could not be measured.

The three numbers are ``kernel_health`` in the policy. Without them nothing is measured.
"""
from __future__ import annotations

import asyncio
import logging
import time
from enum import Enum
from typing import NamedTuple, Optional

logger = logging.getLogger(__name__)

SECTION = "kernel_health"
_KEYS = ("min_sample_window_s", "max_sample_window_s", "min_active_cpu_percent")


class Look(NamedTuple):
    """One reading of a process's CPU clock."""
    pid: int
    born: float       # its start time: with the pid, WHICH process this is
    spent: float      # user + system CPU seconds so far
    at: float         # time.monotonic() when read


class Rule(NamedTuple):
    """``kernel_health``: the window two looks must span, and the share of one core that is work."""
    shortest_s: float
    longest_s: float
    active_percent: float


class Seen(Enum):
    """What a process was doing between two looks."""
    ACTIVE = "active"
    IDLE = "idle"
    UNKNOWN = "unknown"       # could not be measured: says nothing, least of all "idle"
    ZOMBIE = "zombie"
    GONE = "gone"


def rule() -> Optional[Rule]:
    """``kernel_health``, validated; None (nothing is measured) when it does not hold. NEVER raises."""
    try:
        from . import policy_file              # beside this module, under either of its import names
        found = policy_file.section(SECTION)
        held = Rule(*(float(found[key]) for key in _KEYS))
        if not 0 < held.shortest_s <= held.longest_s or held.active_percent <= 0:
            raise ValueError("a window above nothing, shortest first, and a share of a core above nothing")
        return held
    except Exception as exc:  # noqa: BLE001 -- no rule: unknown, which is never "idle"
        logger.warning("[ProcessCpu] %s is not in the policy (%s): no process is measured", SECTION, exc)
        return None


def _read(pid: int) -> Look:
    """*pid*'s CPU clock now. Raises what psutil raises: gone, a zombie, or not ours to read."""
    import psutil
    proc = psutil.Process(pid)                 # a new one each look: see the module doc
    if proc.status() == psutil.STATUS_ZOMBIE:
        raise psutil.ZombieProcess(pid)
    times = proc.cpu_times()
    return Look(pid, proc.create_time(), times.user + times.system, time.monotonic())


def look(pid: int) -> Optional[Look]:
    """The first look at *pid*; None when it cannot be had (the second look says why)."""
    import psutil
    try:
        return _read(pid)
    except psutil.Error:
        return None


def percent(first: Optional[Look], second: Look, held: Rule) -> Optional[float]:
    """Percent of one core spent between the looks; None when that cannot be known."""
    if first is None:
        return None
    if (first.pid, first.born) != (second.pid, second.born):
        return None                            # the pid went to another process
    window, spent = second.at - first.at, second.spent - first.spent
    if spent < 0 or not held.shortest_s <= window <= held.longest_s:
        return None
    return 100.0 * spent / window


async def _settle(first: Optional[Look], held: Optional[Rule]) -> None:
    """Wait out what is left of the shortest window, on the loop and never in a thread."""
    if first is None or held is None:
        return
    short = held.shortest_s - (time.monotonic() - first.at)
    if short > 0:
        await asyncio.sleep(short)


async def since(pid: int, first: Optional[Look], held: Optional[Rule]) -> Seen:
    """What *pid* has been doing since *first*, by the rule *held*."""
    import psutil
    try:
        await _settle(first, held)
        second = _read(pid)
    except psutil.ZombieProcess:               # before NoSuchProcess: it is one
        return Seen.ZOMBIE
    except psutil.NoSuchProcess:
        return Seen.GONE
    except psutil.AccessDenied:
        return Seen.UNKNOWN
    if held is None:
        return Seen.UNKNOWN
    used = percent(first, second, held)
    if used is None:
        return Seen.UNKNOWN
    return Seen.ACTIVE if used >= held.active_percent else Seen.IDLE

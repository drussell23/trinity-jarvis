"""guards -- what a benchmark run refuses to run beside, and what it may look at.

A comparison engine or a live JARVIS beside a run changes every number it
takes (and a benchmark beside a live session slows the session). The policy
names them (``sight_bench.refuse_beside``); one found running is named, with
its pid, and the run does not start.

A locked session or a sleeping display gives the capture source nothing to
deliver: the stream beats and carries no picture (2026-12-11: a run started
with the display asleep recorded 0 frames in every case). A run does not
start, and does not go on to its next case, unless the screen is showing.

The whole display is looked at only for the levels the policy allows
(``sight_bench.full_display.levels``) and only when the operator asked
(``--allow-full-display``). A level whose pictures leave the machine is never
among them: only the test window's pictures ever do.
"""
from __future__ import annotations

import os
from typing import Any, List, Mapping, Optional, Tuple

from . import host, settings
from .settings import Refused


def running_beside(backend: Any, me: Optional[int] = None,
                   patterns: Optional[Mapping[str, str]] = None) -> List[Tuple[str, int]]:
    """(name, pid) of every process the policy says a run must not be beside
    (``sight_bench.refuse_beside``, or another benchmark's own *patterns*).
    This process and its parents are never among them (a shell that started
    the run may quote anything)."""
    from backend.core.sovereign_observer.processes import Roles

    roles = Roles(patterns if patterns is not None else settings.patterns("refuse_beside"))
    mine = _lineage(backend, me if me is not None else os.getpid())
    found: List[Tuple[str, int]] = []
    for pid in backend.all_pids():
        if pid in mine:
            continue
        name = roles.root(" ".join(backend.argv(pid) or []))
        if name:
            found.append((name, pid))
    return sorted(found)


def _lineage(backend: Any, pid: int) -> set:
    """*pid* and each process above it."""
    seen: set = set()
    while pid > 0 and pid not in seen:
        seen.add(pid)
        info = backend.info(pid)
        pid = info.ppid if info is not None else 0
    return seen


def check_alone(backend: Any) -> None:
    """Raise :class:`Refused`, naming what is running, unless the run is alone."""
    if backend is None:
        raise Refused("this OS has no process reader yet: whether the run is alone cannot be told")
    found = running_beside(backend)
    if found:
        said = ", ".join(f"{name} (pid {pid})" for name, pid in found)
        raise Refused(f"not beside {said}: its numbers and the run's would both be wrong. Run it when they are done")


def check_showing(screen: Mapping[str, Optional[bool]]) -> None:
    """Raise :class:`Refused` unless *screen* (``host.screen``) is showing: neither locked nor asleep."""
    unknown = [name for name in ("locked", "asleep") if screen.get(name) is None]
    if unknown:
        raise Refused(f"whether the screen is {' or '.join(unknown)} cannot be told: a run of sight needs it showing")
    off = [name for name in ("locked", "asleep") if screen[name]]
    if off:
        raise Refused(f"the screen is {' and '.join(off)}: nothing is displayed, so nothing can be captured. "
                      f"Run it with the screen on and unlocked")


def check_ready(backend: Any) -> None:
    """What a run asks before it starts and before each of its cases: that it
    is alone (:func:`check_alone`) and that the screen is showing
    (:func:`check_showing`). Raises :class:`Refused` saying which is not so."""
    check_alone(backend)
    check_showing(host.screen())


def check_target(level: int, allow_full_display: bool) -> str:
    """What a run of *level* looks at: ``window`` (its own test window) or
    ``display``. Raises :class:`Refused` for a full display the policy does
    not allow at that level."""
    if not allow_full_display:
        return "window"
    allowed = set(settings.whole_numbers("full_display", "levels"))
    if int(level) not in allowed:
        raise Refused(f"--allow-full-display is for levels {sorted(allowed)} only: a level {level} run's pictures "
                      f"leave the machine, and only the test window's ever do")
    return "display"

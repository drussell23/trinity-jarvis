"""
ov_stop - ending the O+V this kernel started: asked alone, waited for as long as it needs, proven gone.

``core.ov_sibling`` stops its O+V for memory, for power, and at ``ov
restart``. Until 2026-12-29 that was one tree kill with a typed-in 20 s, and
three things were wrong with it (O+V standby spec, F1 and F3):

* **The deadline was shorter than the work.** O+V composes its own teardown
  budget (summary, trajectory flush, training handoff). Here the deadline is
  that budget, which O+V publishes once it is up
  (``ov_work_state.publish_teardown``), plus the policy's ``ipc_slack_s``.
  Until it is published ``teardown_fallback_s`` is used, and said.
* **The real limit was shorter still.** O+V runs under ``tethered_run``.
  Signalled, that ends the whole group and kills it after its own few
  seconds. So O+V itself is asked, never the tether: the tether ends with
  its program.
* **Its helpers died first.** A tree kill signals the deepest process first,
  so a running test ended before O+V had saved its place, and could be
  recorded as a failure. Now O+V alone is told; what it leaves is ended after.

Then the proof: every process it had started when it was asked, and every
member of the group it led, is gone -- each known by pid AND start time. One
that cannot be ended is named, and what it holds stays counted.

Windows: the tether's kill-on-close job ends every descendant when the
tether ends, so there is no group to look through.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger("JARVIS.OvSibling")


@dataclass(frozen=True)
class Asked:
    """What O+V was when it was asked to stop."""

    pid: Optional[int]                    # O+V itself, not its tether
    group: Optional[int]                  # the process group it leads, where there are groups
    since: float                          # when its root process started
    recorded: Dict[int, float]            # pid -> start time: everything it had started


def deadline_s(found: Optional[Dict[str, Any]], published: Optional[Dict[str, Any]]) -> Tuple[float, str]:
    """How long O+V may take to end, and what that rests on."""
    slack = float(found["ipc_slack_s"]) if found else 0.0
    if published is not None:
        return float(published["budget_s"]) + slack, "its own teardown budget"
    fallback = float(found["teardown_fallback_s"]) if found else 0.0
    return fallback + slack, "the policy's fallback, it had published no budget"


def published_by(proc: Any, started_wall: float) -> Optional[Dict[str, Any]]:
    """The teardown budget the O+V under *proc* published, or None: one left
    by an earlier run, or by another process, says nothing about this one."""
    from backend.core import ov_work_state
    from backend.core.process_identity import descends_from
    said = ov_work_state.read_teardown()
    if said is None or said["at"] < started_wall or not descends_from(said["pid"], proc.pid):
        return None
    return said


def look(proc: Any, published: Optional[Dict[str, Any]], *, tethered: bool) -> Asked:
    """Who O+V is and what it has started, now. Blocking."""
    from backend.core import process_identity as pi
    since = pi.process_started_at(proc.pid) or 0.0
    group = pi.group_led_by(proc.pid)
    if published is not None:
        pid: Optional[int] = published["pid"]
    elif tethered:
        pid = pi.only_child(proc.pid)     # the tether starts one program
    else:
        pid = proc.pid
    return Asked(pid, group, since, pi.recorded_tree(proc.pid))


def ask(pid: Optional[int]) -> bool:
    """Tell O+V, and nothing else, to stop. False when it could not be told."""
    if pid is None:
        return False
    try:
        os.kill(pid, signal.CTRL_BREAK_EVENT if sys.platform == "win32" else signal.SIGTERM)  # type: ignore[attr-defined]
        return True
    except (OSError, AttributeError) as exc:
        logger.debug("[OvSibling] O+V (PID %s) could not be asked to stop: %s", pid, exc)
        return False


def end_what_is_left(proc: Any, asked: Asked, grace_s: float) -> Dict[int, float]:
    """End what outlived O+V, or O+V itself past its deadline. Returns what
    could not be ended (pid -> start time). Blocking."""
    from backend.core import process_identity as pi
    left = dict(asked.recorded)
    left.update(pi.recorded_tree(proc.pid))                          # started since it was asked
    left.update(pi.group_members(asked.group, asked.since))
    left = pi.still_running(left)
    if not left:
        return {}
    logger.info("[OvSibling] ending what is left of O+V: PID %s", ", ".join(map(str, sorted(left))))
    return pi.end_recorded(left, grace_s)


async def stop(proc: Any, found: Optional[Dict[str, Any]], *, started_wall: float,
               tethered: bool) -> Dict[int, float]:
    """End the O+V under *proc*. Returns what would not end: {} is the proof
    that nothing is left."""
    from backend.core import process_exit
    published = await asyncio.to_thread(published_by, proc, started_wall)
    limit, basis = deadline_s(found, published)
    asked = await asyncio.to_thread(look, proc, published, tethered=tethered)
    if ask(asked.pid):
        logger.info("[OvSibling] O+V (PID %s) asked to stop; it has %.0f s (%s)", asked.pid, limit, basis)
        if not await process_exit.exited(proc.pid, timeout_s=limit):
            logger.warning("[OvSibling] O+V did not end in %.0f s (%s): it is ended", limit, basis)
    left = await asyncio.to_thread(end_what_is_left, proc, asked, float(found["ipc_slack_s"]) if found else 0.0)
    await asyncio.to_thread(proc.poll)                               # reaped: it is this process's child
    return left


__all__ = ["Asked", "ask", "deadline_s", "end_what_is_left", "look", "published_by", "stop"]

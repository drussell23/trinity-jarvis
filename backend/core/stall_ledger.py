"""
stall_ledger - where the event loop was blocked, as structure only, for the body's sense in another process.

The Senses -> O+V directive (2026-11-28, Item 3: "BodySense stall feeds"):
``LoopSentinel`` measures that the loop was gone, and ``StallSampler`` --
a thread, so it is not the victim -- dumps every stack WHILE it is gone, to
``loop-stalls.log``. Nothing read those dumps but a person: the live
session of 2026-11-30 left 23 of them, ranked by hand to find
``frame_pipeline._dhash`` on the loop (#71203's sibling, the offload PR).

The sampler now also keeps ONE record per stall it catches, here: where the
loop thread was at that instant -- the innermost frame of THIS repository's
code on that thread (``path in function``, ``turn_trace.place``: a call into
the standard library or a package is charged to the repository code that
made it) -- and how long the loop had been gone when it was caught. The
body's sense (``intake/sensors/body_sense``) reads them beside the turn
trace and proposes against the place that keeps blocking the loop across
separate runs.

Item 3's second feed is the spawn seam (``core.spawn_seam``): a child
process whose creation kept the loop waiting past the stall bound is kept
here too, with ``cause`` ``spawn``, the program's file name, and the code
that ASKED for the child as its place -- for an asyncio caller, captured on
the loop thread before the child is made off it (the worker that makes it
has no caller on its stack).

A record holds NOTHING but ``at``, ``session`` (``run_id.RUN``), ``lag_s``,
``stalled_in``, ``cause`` (:data:`CAUSES`) and ``program`` (a file name, for
a spawn); a value not of its shape is kept as none, never as given. ``lag_s`` is how long the loop had been gone when the sampler
looked: a LOWER bound of the stall (the sampler looks early on purpose, to
catch the cause rather than the recovery).

The file is the runtime's own ledger shape (``bounded_ledger.BoundedLedger``:
written whole and atomically, owner-only 0600 and synced, one writer --
the sampler's thread -- bounded by the policy's ``stall_ledger``). Not
declared, or malformed: nothing is kept, said once.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

try:
    from backend.core import state_dirs as _sd
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs as _sd  # type: ignore[no-redef]

import asyncio
import logging
import math
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Set, Tuple

from backend.core.bounded_ledger import BoundedLedger
from backend.core.turn_trace import PLACE, in_repository, place

logger = logging.getLogger(__name__)

SCHEMA = "loop_stalls.2"
SECTION = "stall_ledger"
NAME = "loop_stalls.json"

LOOP, SPAWN = "loop", "spawn"
#: Why the loop waited: a call on its thread (caught by the stall sampler), or a child's creation (the spawn seam).
CAUSES = (LOOP, SPAWN)

#: The code that WATCHES the loop, or only passes work through to a child, is never where it was blocked.
_WATCHERS = tuple(os.path.abspath(p) for p in (__file__,)) + ("loop_sentinel.py", "stall_sampler.py",
                                                              "spawn_seam.py", "loop_timeline.py", "import_ledger.py")
#: A program as a spawn names it: its file name, never its arguments.
_PROGRAM = re.compile(r"[A-Za-z0-9._+-]{1,64}\Z")

_SAID: Set[str] = set()


def _say_once(key: str, message: str, *args: Any) -> None:
    if key not in _SAID:
        _SAID.add(key)
        logger.warning(message, *args)


def bounds() -> Optional[Dict[str, Any]]:
    """``stall_ledger``, validated: ``{"max_records", "max_age_s"}``; None
    when it does not hold (nothing is kept, said once)."""
    try:
        from backend.core import policy_file
        return BoundedLedger.bounds_of(policy_file.section(SECTION))
    except Exception as exc:  # noqa: BLE001
        _say_once("bounds", "[StallLedger] %s does not hold (%s): no stall is kept", SECTION, exc)
        return None


def ledger_path() -> Path:
    """The user's own state (StateDirs ``data``), beside the hands' ledger."""
    return _sd.get().data_dir / "body" / NAME


_LEDGER = BoundedLedger(SCHEMA, lambda: ledger_path(), bounds)


def _watcher(path: str) -> bool:
    absolute = os.path.abspath(path)
    return absolute in _WATCHERS or os.path.basename(absolute) in _WATCHERS


def own_frame(frame: Any) -> Optional[Tuple[Any, str]]:
    """The innermost frame of this repository's code from *frame* (a thread's
    current frame) outwards, and its place (``path in function``); None when
    the thread is in no code of the repository (or in the watchers' own). A
    frame with no name a fix could go in (a lambda, a comprehension) is
    charged to the named code that holds it, further out."""
    while frame is not None:
        path = frame.f_code.co_filename
        if in_repository(path) and not _watcher(path):
            found = place(path, frame.f_code.co_name)
            if PLACE.match(found):
                return frame, found
        frame = frame.f_back
    return None


def where(frame: Any) -> Optional[str]:
    """:func:`own_frame`'s place alone, as the ledger keeps it. NEVER raises."""
    try:
        found = own_frame(frame)
        return found[1] if found is not None else None
    except Exception:  # noqa: BLE001
        return None


def called_from() -> Optional[str]:
    """Where the code that called the caller of this is (:func:`where` from
    there outwards): the code asking for a child, as the spawn seam is
    asked. NEVER raises."""
    try:
        return where(sys._getframe(2))
    except Exception:  # noqa: BLE001
        return None


def loop_place(thread_id: Any) -> Optional[str]:
    """Where the thread *thread_id* (the event loop's) is NOW (:func:`where`).
    Called from another thread, while the loop is blocked. NEVER raises."""
    try:
        # An id that is no running thread's (None, a word) finds no frame; an unhashable one raises.
        return where(sys._current_frames().get(thread_id))
    except Exception:  # noqa: BLE001
        return None


def _shaped(value: Any, shape: "re.Pattern[str]") -> Optional[str]:
    return value if isinstance(value, str) and shape.match(value) else None


def entry_of(*, lag_s: Any, stalled_in: Any = None, cause: Any = LOOP, program: Any = None,
             at: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """One stall as the ledger keeps it (module docstring). None when
    *lag_s* is not a positive, finite number of seconds or *cause* is not
    one of :data:`CAUSES`. A program is kept for a spawn only."""
    from backend.core.run_id import RUN
    if isinstance(lag_s, bool) or not isinstance(lag_s, (int, float)) or not 0 < lag_s < math.inf:
        return None
    if cause not in CAUSES:
        return None
    return {"at": time.time() if at is None else float(at), "session": RUN, "lag_s": round(float(lag_s), 3),
            "stalled_in": _shaped(stalled_in, PLACE), "cause": cause,
            "program": _shaped(program, _PROGRAM) if cause == SPAWN else None}


def keep_now(**stall: Any) -> bool:
    """Keep one stall (:func:`entry_of`'s arguments). BLOCKS (the file is
    written): the sampler's thread calls it, never the loop. NEVER raises."""
    try:
        return _LEDGER.keep(entry_of(**stall))
    except Exception:  # noqa: BLE001
        logger.debug("[StallLedger] a stall was not kept", exc_info=True)
        return False


def keep_off_loop(**stall: Any) -> None:
    """Keep one stall from wherever this is called without the loop waiting
    on the write: on a worker of the running loop, or here when no loop runs
    on this thread. NEVER raises; nothing waits on it."""
    try:
        stall.setdefault("at", time.time())
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            keep_now(**stall)
            return
        loop.run_in_executor(None, lambda: keep_now(**stall))
    except Exception:  # noqa: BLE001 -- the loop is closing
        logger.debug("[StallLedger] a stall was not kept", exc_info=True)


def records(now: Optional[float] = None) -> List[Dict[str, Any]]:
    """The kept stalls inside the policy's bounds, oldest first; read again
    whenever the file changed (``bounded_ledger``)."""
    return _LEDGER.records(now)


def fields() -> Tuple[str, ...]:
    """The names a record carries -- all of them (the privacy tests pin this)."""
    return ("at", "session", "lag_s", "stalled_in", "cause", "program")


def structural(record: Any) -> bool:
    """Is *record* one this module could have written? A reader counts nothing else."""
    if not isinstance(record, Mapping) or set(record) != set(fields()):
        return False
    lag, session, cause, program = record["lag_s"], record["session"], record["cause"], record["program"]
    return (not isinstance(lag, bool) and isinstance(lag, (int, float)) and 0 < lag < math.inf
            and (record["stalled_in"] is None or _shaped(record["stalled_in"], PLACE) is not None)
            and cause in CAUSES and (program is None or (cause == SPAWN and _shaped(program, _PROGRAM) is not None))
            and isinstance(session, str) and re.fullmatch(r"[0-9a-f]{1,64}", session) is not None)


def reset_for_tests() -> None:
    _LEDGER.reset()
    _SAID.clear()


__all__ = ["CAUSES", "LOOP", "NAME", "SCHEMA", "SECTION", "SPAWN", "bounds", "called_from", "entry_of", "fields",
           "keep_now", "keep_off_loop", "ledger_path", "loop_place", "records", "reset_for_tests", "structural",
           "where"]

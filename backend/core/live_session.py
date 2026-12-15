"""live_session - whether the user is being served right now, told across processes.

O+V's spending and work yield to the user: an operation does not start, and
its paid calls in flight stop, while a live session is under way
(``spend_pools.live_now``, ``governance.live_preemption``). What says a
session is under way is the voice surface -- and it lives in the KERNEL's
process. An O+V brought up beside JARVIS (``ov_sibling``) is another process:
there the question had no one to answer it, so it always answered "no", and
O+V worked straight through a conversation. (The spend ledger does cross
processes, but it records paid calls: a turn answered by the local model
leaves nothing there.)

So the fact crosses the way every runtime fact crosses to O+V -- a private
file the runtime writes and O+V reads, never a channel from one to the other:

* the kernel (:func:`publish`) writes the voice surface's STATE to
  :func:`path` each time it changes, and again while it lasts (a state that
  nothing confirms goes stale, as in ``voice_activity``). The state only --
  ``idle | hearing | thinking | speaking`` -- never a word that was said;
* O+V (:func:`follow`) waits on that file (``core.file_watch``; nothing is
  polled) and repeats each state into ITS OWN ``voice_activity``. Everything
  that already listens there works unchanged: the background pool stops what
  it is spending on the moment the state leaves idle, and
  :func:`why_live` -- registered as a ``spend_pools.live_signal`` -- holds
  new work back.

WHAT A RECORD MEANS (:func:`why_live`), asked each time work would start:

* no record at all -- no kernel has published here: nobody is being served;
* its writer is gone -- nobody's session (a dead kernel serves no one);
* idle, from a living writer -- nobody is being served;
* hearing / thinking / speaking, confirmed in time -- the user is live;
* anything else is UNKNOWN, and unknown waits (``spend_pools``: what cannot
  be ruled out is taken to be live): a state a living writer has stopped
  confirming, a record that cannot be parsed, a version or a state this
  reader does not know. The record is versioned (``VERSION``) and its
  vocabulary closed, so a writer that learns new states is never misread
  as idle by an older reader.

Python 3.9+, ``from __future__ import annotations``. NEVER raises but for a
cancellation.
"""
from __future__ import annotations

try:
    from backend.core import state_dirs as _sd
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs as _sd  # type: ignore[no-redef]

import asyncio
import json
import logging
import os
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, List, Optional

logger = logging.getLogger(__name__)

NAME = "live_session.json"
#: The record's schema. A reader refuses any other (unknown: it waits).
VERSION = 1


def path() -> Path:
    return _sd.get().runtime_dir / NAME


@dataclass(frozen=True)
class Reading:
    state: str
    pid: int
    at: float            # time.time() when it was written (the state confirmed)
    since: float = 0.0   # time.time() when the state began


#: What this process last read (O+V's side), or why it could not be understood.
_held: Optional[Reading] = None
_unreadable = ""


# -- the kernel's side ---------------------------------------------------------------------------------

def write(state: str, target: Optional[Any] = None) -> bool:
    """Record that the voice surface of THIS process is in *state* (private,
    replaced atomically). Blocking and small. True when written. NEVER raises."""
    try:
        from backend.core import voice_activity
        where = Path(target) if target is not None else path()
        where.parent.mkdir(parents=True, exist_ok=True)
        said = state if state in voice_activity.STATES else voice_activity.IDLE
        handle, temporary = tempfile.mkstemp(dir=str(where.parent), prefix=where.name + ".")
        try:
            with os.fdopen(handle, "w") as out:
                now = time.time()
                began = now - voice_activity.current().age_s() if said != voice_activity.IDLE else now
                json.dump({"v": VERSION, "state": said, "since": began, "at": now, "pid": os.getpid()}, out)
            os.chmod(temporary, 0o600)
            os.replace(temporary, where)
        except BaseException:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise
        return True
    except Exception:  # noqa: BLE001 -- the voice surface never fails on who reads it
        logger.debug("[LiveSession] not written", exc_info=True)
        return False


def publish(target: Optional[Any] = None) -> Callable[[], None]:
    """From now on, write this process's voice state to the record each time
    it changes and each time it is confirmed (``voice_activity.on_change`` /
    ``on_confirm``), starting with what it is now. Returns the call that
    stops it (and records idle: a stopped publisher serves nobody)."""
    from backend.core import voice_activity

    def said(state: str) -> None:
        write(state, target)
    stops: List[Callable[[], None]] = [voice_activity.on_change(said), voice_activity.on_confirm(said)]
    write(voice_activity.current().state, target)

    def stop() -> None:
        for each in stops:
            each()
        write(voice_activity.IDLE, target)
    return stop


# -- O+V's side ------------------------------------------------------------------------------------------

def read(target: Optional[Any] = None) -> Optional[Reading]:
    """The record, or None when there is none. Raises ``ValueError`` when
    there is one and it cannot be understood: not this version, a state
    outside the vocabulary, or not a record at all."""
    from backend.core import voice_activity
    where = Path(target) if target is not None else path()
    try:
        raw = where.read_text()
    except FileNotFoundError:
        return None
    try:
        found = json.loads(raw)
        version, state = found["v"], found["state"]
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"the live-session record cannot be understood ({type(exc).__name__})") from exc
    if version != VERSION or isinstance(version, bool):
        raise ValueError(f"the live-session record is version {version!r}; this reader knows {VERSION}")
    if state not in voice_activity.STATES:
        raise ValueError(f"the live-session record names a state this reader does not know ({state!r})")
    try:
        return Reading(state, int(found["pid"]), float(found["at"]), float(found["since"]))
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"the live-session record cannot be understood ({type(exc).__name__})") from exc


def meaning(reading: Optional[Reading], *, now: Optional[float] = None) -> str:
    """Why *reading* says the user is being served, or "" (module docstring,
    WHAT A RECORD MEANS)."""
    from backend.core import voice_activity
    from backend.core.process_identity import pid_alive
    if reading is None or not pid_alive(reading.pid) or reading.state == voice_activity.IDLE:
        return ""
    age = (time.time() if now is None else now) - reading.at
    if age > voice_activity.stale_after_s():
        return (f"JARVIS said {reading.state} {age:.0f}s ago and has not confirmed it since: "
                "a live session cannot be ruled out")
    return f"the user is live with JARVIS ({reading.state})"


def why_live() -> str:
    """For ``spend_pools.live_signal`` in a process that follows the record:
    why the user is being served now (by the kernel), or "". Judged afresh
    each time from what was last read, so a writer that dies or goes silent
    is noticed without any new record."""
    return _unreadable or meaning(_held)


def _repeat(target: Optional[Any]) -> str:
    """Read the record, hold it for :func:`why_live`, and repeat its state
    into this process's own ``voice_activity`` so whoever listens there is
    told the moment it changes (a record that cannot be understood is
    repeated as ``thinking``: listeners stop for it too). Blocking. Returns
    the state repeated."""
    global _held, _unreadable
    from backend.core import voice_activity
    try:
        _held, _unreadable = read(target), ""
    except ValueError as exc:
        _held, _unreadable = None, str(exc)
    if _unreadable:
        state = voice_activity.THINKING
    else:
        state = _held.state if _held is not None and meaning(_held) else voice_activity.IDLE
    voice_activity.note(state)
    return state


def reset_for_tests() -> None:
    global _held, _unreadable
    _held, _unreadable = None, ""


async def follow(target: Optional[Any] = None) -> None:
    """Repeat the kernel's voice state into this process for as long as it
    runs: once now, then each time the record changes (``core.file_watch``),
    and register :func:`why_live` with ``spend_pools``. Without a way to
    watch files, nothing is followed (said). Ends when cancelled."""
    from backend.core import file_watch, spend_pools
    watch: Any = None
    loop = asyncio.get_running_loop()
    where = Path(target) if target is not None else path()
    try:
        if not file_watch.available():
            logger.warning("[LiveSession] files cannot be watched here: O+V does not know when the user is live")
            return
        spend_pools.live_signal(why_live)
        watch = await loop.run_in_executor(None, file_watch.FileWatch, (where,))
        changed = asyncio.Event()
        loop.add_reader(watch.fileno(), changed.set)
        await loop.run_in_executor(None, _repeat, where)
        while True:
            await changed.wait()
            changed.clear()                         # before the events are taken: a later one wakes again
            await loop.run_in_executor(None, watch.drain)
            await loop.run_in_executor(None, _repeat, where)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001
        logger.warning("[LiveSession] no longer followed: O+V does not know when the user is live", exc_info=True)
    finally:
        if watch is not None:
            try:
                loop.remove_reader(watch.fileno())
            except Exception:  # noqa: BLE001
                pass
            watch.close()


__all__ = ["NAME", "Reading", "VERSION", "follow", "meaning", "path", "publish", "read", "reset_for_tests",
           "why_live", "write"]

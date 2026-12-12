"""
turn_epoch - a turn the user has moved on from says no more about how it is going.

2026-11-30 (live, video 1, 0:12-0:58): the user asked to move a full-screen
Finder window to JARVIS's display, then -- that task still trying -- asked
for it back. The newer turn was answered ("Finder is back on your screen"),
and then the older task went on narrating for twenty-five seconds: "Trying
again. Full screen off. Then over to my display." -- "Still working on
that." -- "...now confirmed out of full screen mode." The user, over it:
"Okay. Sorry. I got it."

Every spoken turn that is let through begins a new EPOCH (:func:`begin`,
called by the voice surface once the turn's speaker is admitted). A command
begun in an earlier epoch is :func:`stale`:

* its STATUS lines -- how it is going: the progress narrator, the "One
  second." hedge, the lines held about an action ahead and the watchdog's
  "Still working on that." (:data:`STATUS_SOURCES`) -- are not said once
  stale (each producer asks), and those already handed to the voice but not
  yet begun are withdrawn when the newer turn begins (the voice surface);
* its ANSWER -- what it found, what it did, its final summary -- is never
  fenced: what was done to the user's things is said.

A command no voice surface began (a typed command, a client's) is never
stale. Thread-safe; every function NEVER raises.
"""
from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from typing import Dict

logger = logging.getLogger(__name__)

#: The source of a line about an action ahead, or the watchdog's cue
#: (``action_speech``, through ``voice_two_brain``).
STATUS = "voice_status"
#: Sources whose lines tell how a command is GOING, not what it found or did.
STATUS_SOURCES = frozenset({STATUS, "voice_progress", "voice_feedback"})

_LIMIT = 256

_lock = threading.Lock()
_epoch = 0
_of: "OrderedDict[str, int]" = OrderedDict()


def begin(command_id: str) -> int:
    """A turn let through: *command_id* begins the newest epoch (once; its
    epoch is kept). Its epoch."""
    global _epoch
    key = str(command_id or "")
    with _lock:
        if not key:
            return _epoch
        if key in _of:
            return _of[key]
        _epoch += 1
        _of[key] = _epoch
        while len(_of) > _LIMIT:
            _of.popitem(last=False)
        return _epoch


def stale(command_id: str) -> bool:
    """Was *command_id* begun before the newest turn? (Unknown: no.)"""
    with _lock:
        mine = _of.get(str(command_id or ""))
        return mine is not None and mine < _epoch


def is_status(source: str) -> bool:
    """Does a line from *source* tell how a command is going?"""
    return str(source or "") in STATUS_SOURCES


def snapshot() -> Dict[str, int]:
    with _lock:
        return {"epoch": _epoch, "known": len(_of)}


def reset() -> None:
    """Testing seam."""
    global _epoch
    with _lock:
        _epoch = 0
        _of.clear()


__all__ = ["STATUS", "STATUS_SOURCES", "begin", "is_status", "reset", "snapshot", "stale"]

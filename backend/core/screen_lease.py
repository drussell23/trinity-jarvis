"""
screen_lease - one actor at a time on the user's screen.

WHY
---
2026-11-14 07:43: "play the second video" arrived while the vision agent was
still working in Chrome for the request before it; a second agent started on
the same window, and for seven seconds two of them pressed keys, clicked and
typed into one Chrome -- each acting on a screen the other was changing.
The screen, the keyboard focus and the front app are ONE thing; actions on
them interleaved are actions on nobody's plan.

WHAT
----
:func:`acting` -- held while an actor works on the screen: the app hands
(``core.app_hands``, from bringing the app forward to its last operation)
and the vision agent (``interact_with_app``). Another actor waits its turn,
in arrival order, and says whom it waits for. The wait is cancellable -- a
step's timeout or the user's "stop" ends it -- and a released lease is free
at once. One per event loop (the kernel's).
"""
from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import AsyncIterator, Dict, Optional

logger = logging.getLogger(__name__)

_LOCKS: Dict[int, asyncio.Lock] = {}
_HOLDER: Dict[int, str] = {}
#: Set inside :func:`acting` -- and so in everything it awaits: the code that
#: holds the lease, as opposed to code that merely sees someone holds it.
_HELD_HERE: ContextVar[Optional[str]] = ContextVar("jarvis_screen_lease_held", default=None)


def _key() -> int:
    return id(asyncio.get_running_loop())


def _lock() -> asyncio.Lock:
    key = _key()
    if key not in _LOCKS:
        _LOCKS[key] = asyncio.Lock()
    return _LOCKS[key]


def held_here() -> bool:
    """Does the code running now hold the screen lease (inside :func:`acting`)?
    What a cursor action requires: the real cursor is the user's, and only
    the actor holding the lease may borrow it."""
    return _HELD_HERE.get() is not None


def holder() -> Optional[str]:
    """Who is acting on the screen now (None: nobody)."""
    try:
        return _HOLDER.get(_key())
    except RuntimeError:          # no running loop
        return None


@asynccontextmanager
async def acting(who: str) -> AsyncIterator[None]:
    """Act on the screen as *who*, alone; wait for whoever is acting first."""
    lock = _lock()
    key = _key()
    if lock.locked():
        logger.info("[ScreenLease] %s waits: %s is acting on the screen", who, _HOLDER.get(key, "someone"))
    asked = time.monotonic()
    async with lock:
        waited = time.monotonic() - asked
        if waited >= 0.05:
            logger.info("[ScreenLease] %s acts after waiting %.1fs", who, waited)
        _HOLDER[key] = who
        token = _HELD_HERE.set(who)
        try:
            yield
        finally:
            _HELD_HERE.reset(token)
            _HOLDER.pop(key, None)


def reset_for_tests() -> None:
    _LOCKS.clear()
    _HOLDER.clear()


__all__ = ["acting", "held_here", "holder", "reset_for_tests"]

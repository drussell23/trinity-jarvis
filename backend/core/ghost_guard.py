"""
ghost_guard - JARVIS's own virtual display holds only what JARVIS put there.

WHY
---
The ghost display ("JARVIS GHOST", ``system.phantom_hardware_manager``) is
JARVIS's place to work out of the user's sight. macOS remembers which display
each app's windows were on and sends them back when that display reconnects:
a window that was once on it returns there every time BetterDisplay restores
the ghost at boot. 2026-11-13 22:05, after a fix that places windows JARVIS
OPENS (#70846): "make a new note" found Notes' window on the ghost again --
macOS had put it there after the open was checked -- and the user, the eyes
and the hands looked for it on the user's screen.

WHAT
----
Following the desktop watch (``backend.core.desktop_watch``): whenever a
window comes to the front -- an app activates, its focused window changes, a
display is added -- and it is on JARVIS's display, and it is not one JARVIS
moved there itself (``vision.ghost_persistence_manager`` records every
window teleported to the ghost), it is moved to the user's display: the one
they were working on, else their main one, through the window manager that
owns it (``desktop_open.place_window``: yabai for a window it tiles, else
Accessibility; the same placement an open uses).

A window returned that goes straight back within ``JARVIS_GHOST_GUARD_RESPECT_S``
was put there by someone on purpose: it is left alone, said once.

Configuration:
  JARVIS_GHOST_GUARD_ENABLED    false: windows on the ghost are left where they are (true)
  JARVIS_GHOST_GUARD_RESPECT_S  a window returned and back within this is left (600)
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any, Dict, Optional, Set

logger = logging.getLogger(__name__)


def enabled() -> bool:
    return (os.environ.get("JARVIS_GHOST_GUARD_ENABLED") or "true").strip().lower() not in ("0", "false", "no", "off")


def respect_s() -> float:
    try:
        return max(float(os.environ.get("JARVIS_GHOST_GUARD_RESPECT_S") or 600), 0.0)
    except ValueError:
        return 600.0


async def _teleported_ids() -> Set[int]:
    """The windows JARVIS moved to its display itself (they belong there)."""
    try:
        from backend.vision.ghost_persistence_manager import get_persistence_manager
        return set((await get_persistence_manager().get_all_window_states()).keys())
    except Exception:  # noqa: BLE001 -- unknown: nothing counts as JARVIS's, nothing is moved wrongly
        logger.debug("[GhostGuard] teleported windows unknown", exc_info=True)
        return set()


class GhostGuard:
    """Moves strays off JARVIS's display as they come to the front."""

    def __init__(self, *, teleported: Any = None, place: Any = None) -> None:
        self._teleported = teleported or _teleported_ids
        self._place = place
        self._unsubscribe: Any = None
        self._lock = asyncio.Lock()
        #: window key -> when it was last returned (to tell a deliberate move)
        self._returned: Dict[Any, float] = {}
        self._left: Set[Any] = set()
        self.moved = 0

    def start(self) -> bool:
        """Follow the desktop watch (once). False where it cannot run."""
        if not enabled():
            return False
        if self._unsubscribe is not None:
            return True
        from backend.core.desktop_watch import get_desktop_watch

        watch = get_desktop_watch()
        if not watch.start():
            return False
        self._unsubscribe = watch.subscribe(self.observe)
        if watch.state is not None:
            # What is in front NOW: a window already stranded when the guard
            # starts would otherwise wait for its app's next activation.
            from backend.core import desktop_watch as dw
            asyncio.ensure_future(self.observe(dw.DesktopEvent(dw.STATE, watch.state, None)))
        return True

    def stop(self) -> None:
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None

    async def observe(self, event: Any) -> None:
        from backend.core import desktop_watch as dw

        if event.kind not in (dw.STATE, dw.APP_ACTIVATED, dw.WINDOW_CHANGED, dw.DISPLAYS_CHANGED):
            return
        state = event.state
        if not state.frame or state.window_id is None:
            return
        # Entirely on JARVIS's display -- a window spanning displays (the
        # desktop) is no stray.
        if not state.is_jarviss(state.within(state.frame)) or not state.user_displays():
            return
        async with self._lock:
            await self._return(state, event.previous)

    async def _return(self, state: Any, previous: Any) -> None:
        key = (state.pid, state.window_id)
        if key in self._left:
            return
        if int(state.window_id) in await self._teleported():
            return                                         # JARVIS's own work: it belongs there
        returned_at = self._returned.get(key)
        if returned_at is not None and time.monotonic() - returned_at < respect_s():
            self._left.add(key)
            logger.info("[GhostGuard] %s's window went back to JARVIS's display after being returned: "
                        "left there (moved on purpose)", state.app)
            return
        from backend.core import desktop_open

        placed = await (self._place or desktop_open.place_window)(state, previous)
        if placed is None:
            logger.info("[GhostGuard] %s's window is on JARVIS's display and could not be moved", state.app)
            return
        self._returned[key] = time.monotonic()
        self.moved += 1
        logger.info("[GhostGuard] returned %s's window from JARVIS's display to the user's (%s -> %s)",
                    state.app, list(state.frame), placed)


_GUARD: Optional[GhostGuard] = None


def get_ghost_guard() -> GhostGuard:
    global _GUARD
    if _GUARD is None:
        _GUARD = GhostGuard()
    return _GUARD


def reset_for_tests() -> None:
    global _GUARD
    if _GUARD is not None:
        _GUARD.stop()
    _GUARD = None


__all__ = ["GhostGuard", "enabled", "get_ghost_guard", "reset_for_tests", "respect_s"]

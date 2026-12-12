"""
native_display - what displays this host has, from the OS itself.

PyAutoGUI was removed from the requirements ("compatibility issues ... using
native macOS APIs instead", backend/requirements.txt) and its imports stayed.
Where one of them sat on a start-up path the subsystem could not start: the
situational awareness engine asked ``pyautogui.size()`` for the screen's
resolution, got ``ModuleNotFoundError``, and took the unified awareness
engine's initialisation down with it (2026-11-10), while the same file
reported "Display detection failed" and carried on as if one 1920x1080
display were attached.

The display server answers these questions directly (Quartz Display
Services, through pyobjc -- which IS a requirement): how many displays,
which is the main one, where each sits and how large it is in points. No
screenshot library is involved in knowing a screen's size.

Read-only, cheap (no capture, no permission prompt), and honest: on a host
with no display server it returns nothing rather than a made-up 1920x1080.

Cheap is not free on the event loop: the display server's calls wait out a
display reconfiguration, so a read on the loop blocked it exactly while the
displays were changing (2026-11-25 22:21:16, 0.66 s, the ghost display
reconnecting). A coroutine asks :func:`displays_off_loop`, or takes the
displays the desktop watch already reported (:func:`displays_from_watch`).
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

from backend.core.module_identity import unify as _unify_module_identity

_unify_module_identity(__name__)

logger = logging.getLogger(__name__)


def displays() -> List[Dict[str, Any]]:
    """Every active display, main first: ``display_id``, ``width`` /
    ``height`` (points), ``position`` (its origin in the global space) and
    ``is_primary``. Empty when the display server cannot be asked."""
    try:
        import Quartz

        err, ids, count = Quartz.CGGetActiveDisplayList(32, None, None)
        if err != 0:
            return []
        main = Quartz.CGMainDisplayID()
        out = []
        for display_id in list(ids)[: int(count)]:
            bounds = Quartz.CGDisplayBounds(display_id)
            out.append({"display_id": int(display_id), "width": int(bounds.size.width),
                        "height": int(bounds.size.height),
                        "position": (int(bounds.origin.x), int(bounds.origin.y)),
                        "is_primary": display_id == main})
        out.sort(key=lambda d: not d["is_primary"])
        return out
    except Exception as exc:  # noqa: BLE001 -- not macOS, no pyobjc, no display server
        logger.debug("[NativeDisplay] displays unavailable: %s: %s", type(exc).__name__, exc)
        return []


def main_display_size() -> Optional[Tuple[int, int]]:
    """``(width, height)`` of the main display in points -- what
    ``pyautogui.size()`` returned -- or None when there is no display to ask."""
    for d in displays():
        if d["is_primary"]:
            return d["width"], d["height"]
    return None


async def displays_off_loop() -> List[Dict[str, Any]]:
    """:func:`displays`, asked on an offload thread (``async_offload``) so
    the event loop never waits on the display server."""
    from backend.core.async_offload import call_off_loop
    return await call_off_loop(displays)


def displays_from_watch(watched: Any) -> List[Dict[str, Any]]:
    """The desktop watch's displays (``desktop_watch.DesktopState.displays``:
    ``id``, ``main``, ``frame`` as x, y, width, height in global points) in
    :func:`displays`' shape, main first -- what the display server would
    answer, without asking it again. Empty when any display lacks an id or a
    frame (the caller then asks :func:`displays_off_loop`)."""
    out: List[Dict[str, Any]] = []
    for d in watched or ():
        frame = d.get("frame") if isinstance(d, dict) else None
        display_id = d.get("id") if isinstance(d, dict) else None
        if not isinstance(display_id, int) or isinstance(display_id, bool) \
                or not isinstance(frame, (list, tuple)) or len(frame) != 4:
            return []
        x, y, width, height = (int(v) for v in frame)
        out.append({"display_id": display_id, "width": width, "height": height,
                    "position": (x, y), "is_primary": bool(d.get("main"))})
    out.sort(key=lambda d: not d["is_primary"])
    return out


__all__ = ["displays", "displays_from_watch", "displays_off_loop", "main_display_size"]

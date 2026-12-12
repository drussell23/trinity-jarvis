"""
window_presence - is a window still there to be watched: shown, minimised, hidden, on another Space, or gone?

A watch reads one window's pixels from JARVIS's display. When those pixels
stop meaning anything -- the window was minimised, its app hidden, the window
moved to another Space (macOS renders nothing of a window on a Space that is
not showing, and the capture of it is blank or stale: measured), or closed --
the watch must say so and wait, or end, never judge a picture that is not the
window's.

The verdict is FACTS, never guessed from pixels: the app's own answer
(``ax_windows.app_state`` through the CGEvent worker: running, hidden, each
window on this Space with its minimised flag and the window server's id) and
the window server's record of the window by its id (``CGWindowListCopyWindowInfo``
for that one window: does it exist, is it on screen). Pixels only ever
PROMPT a check (a blank crop, a window not where it was); they decide nothing.

Without facts (the worker could not say, an older worker) the verdict is
UNKNOWN, which a watch treats as "keep watching": no evidence is never taken
for an absence.
"""
from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

PRESENT = "present"
MINIMIZED = "minimized"
HIDDEN = "hidden"
OFF_SPACE = "off_space"
CLOSED = "closed"
UNKNOWN = "unknown"

#: States in which the window is there but cannot be seen: a watch pauses.
PAUSED = frozenset({MINIMIZED, HIDDEN, OFF_SPACE})


@dataclass(frozen=True)
class Presence:
    state: str
    why: str = ""
    frame: Optional[Tuple[int, int, int, int]] = None      # where it is, when PRESENT
    window_id: Optional[int] = None


def _tolerance() -> int:
    try:
        return int(float(os.environ.get("JARVIS_DESKTOP_FRAME_TOLERANCE_PX", "") or 2))
    except ValueError:
        return 2


def _same_frame(a: Any, b: Any) -> bool:
    if not (isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)) and len(a) == 4 and len(b) == 4):
        return False
    tolerance = _tolerance()
    return all(abs(int(x) - int(y)) <= tolerance for x, y in zip(a, b))


def _frame(value: Any) -> Optional[Tuple[int, int, int, int]]:
    if isinstance(value, (list, tuple)) and len(value) == 4:
        return tuple(int(v) for v in value)  # type: ignore[return-value]
    return None


def judge(app_state: Dict[str, Any], *, window_id: Optional[int], title: str = "",
          frame: Optional[Sequence[int]] = None,
          server: Callable[[int], Optional[Dict[str, Any]]] = lambda _wid: None) -> Presence:
    """The window's presence from the app's answer (*app_state*) and the
    window server's record of it (*server*: window id -> its CGWindowList
    entry, or None when the server has no such window). Pure."""
    if not isinstance(app_state, dict) or not app_state.get("ok", True) or "running" not in app_state:
        return Presence(UNKNOWN, "the app's state could not be read")
    if not app_state.get("running"):
        return Presence(CLOSED, "the app quit")
    windows = [w for w in app_state.get("windows") or () if isinstance(w, dict)]
    # Shown on this Space, by the window server's id (the one identity).
    if window_id is not None:
        shown = next((w for w in windows if w.get("window_id") == window_id and not w.get("minimized")), None)
        if shown is not None:
            return Presence(PRESENT, frame=_frame(shown.get("frame")), window_id=window_id)
    # Minimised: AX keeps a minimised window's frame and title (it has no
    # on-screen id) -- the window the watch was given, by those.
    minimized = [w for w in windows if w.get("minimized")]
    match = next((w for w in minimized if frame is not None and _same_frame(w.get("frame"), frame)
                  and (not title or w.get("window") == title)), None)
    if match is None and title:
        titled = [w for w in minimized if w.get("window") == title]
        match = titled[0] if len(titled) == 1 else None
    if match is not None:
        return Presence(MINIMIZED, "the window was minimised", window_id=window_id)
    if app_state.get("hidden"):
        return Presence(HIDDEN, "the app was hidden", window_id=window_id)
    if window_id is not None:
        record = server(window_id)
        if record is None:
            return Presence(CLOSED, "the window was closed", window_id=window_id)
        if record.get("kCGWindowIsOnscreen"):
            bounds = record.get("kCGWindowBounds") or {}
            box = tuple(int(bounds.get(k, 0)) for k in ("X", "Y", "Width", "Height"))
            return Presence(PRESENT, frame=box, window_id=window_id)  # type: ignore[arg-type]
        if app_state.get("ax") != "ok":
            # Not on screen, and without Accessibility minimised cannot be told
            # from another Space: either way it cannot be seen -- paused.
            return Presence(OFF_SPACE, "the window is not on screen (minimised or on another Space)",
                            window_id=window_id)
        return Presence(OFF_SPACE, "the window is on another Space", window_id=window_id)
    # No id to ask the window server by: what the app says of its windows.
    if title and any(w.get("window") == title for w in windows):
        shown = next(w for w in windows if w.get("window") == title)
        return Presence(PRESENT, frame=_frame(shown.get("frame")), window_id=shown.get("window_id"))
    if int(app_state.get("elsewhere") or 0) > 0:
        return Presence(OFF_SPACE, "its window is on another Space")
    if not windows:
        return Presence(CLOSED, "the app has no window left")
    return Presence(UNKNOWN, "the window cannot be told apart from the app's others")


def server_record(window_id: int) -> Optional[Dict[str, Any]]:
    """The window server's entry for one window (in-process, a read), or None
    when it has no such window."""
    import Quartz

    listed = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionIncludingWindow, int(window_id)) or []
    for info in listed:
        if int(info.get("kCGWindowNumber", -1)) == int(window_id):
            return dict(info)
    return None


async def of(actuator: Any, *, pid: Optional[int], app: str, window_id: Optional[int], title: str = "",
             frame: Optional[Sequence[int]] = None,
             server: Optional[Callable[[int], Optional[Dict[str, Any]]]] = None) -> Presence:
    """The presence of one window of *app* now: the app's answer through the
    worker (*actuator*), and the window server's record (off the loop)."""
    try:
        reply = await actuator.request({"cmd": "app_state", **({"pid": int(pid)} if pid else {"app": app})})
    except Exception as exc:  # noqa: BLE001 -- the worker could not be asked: no evidence
        logger.debug("[WindowPresence] %s: app_state failed: %s", app, exc)
        return Presence(UNKNOWN, f"the app's state could not be read ({exc})")
    lookup = server or server_record
    records: Dict[int, Optional[Dict[str, Any]]] = {}
    if window_id is not None:
        try:
            records[int(window_id)] = await asyncio.to_thread(lookup, int(window_id))
        except Exception as exc:  # noqa: BLE001 -- the server could not be asked: no evidence
            logger.debug("[WindowPresence] window %s: the window server could not be asked: %s", window_id, exc)
            return Presence(UNKNOWN, "the window server could not be asked")
    return judge(reply if isinstance(reply, dict) else {}, window_id=window_id, title=title, frame=frame,
                 server=lambda wid: records.get(int(wid)))


class DeskEvents:
    """The desktop's word on the watched app, for the duration of a watch: an
    event that may change whether its windows can be seen (one of its windows
    minimised, restored, closed, moved, created; the app quit; the Space,
    the displays or the screens' sleep changed) sets :attr:`changed`. The
    watcher is asked to observe the app (counted per caller, released).
    :meth:`take` hands over the kinds of event since it was last taken."""

    def __init__(self, pids: List[int]) -> None:
        self.pids = sorted({int(p) for p in pids if p})
        self.changed = asyncio.Event()
        self._kinds: List[str] = []
        self._unsubscribe: Any = None
        self._watched: List[int] = []

    async def __aenter__(self) -> "DeskEvents":
        try:
            from backend.core import desktop_watch as dw
        except Exception:  # noqa: BLE001 -- no desktop watch here: no events, frames still prompt checks
            return self
        own = dw.WINDOW_EVENTS | {dw.APP_TERMINATED}
        everyone = {dw.SPACE_CHANGED, dw.DISPLAYS_CHANGED, dw.SCREENS_WOKE, dw.SCREENS_SLEPT}

        def told(event: Any) -> None:
            kind = getattr(event, "kind", None)
            pid = (getattr(event, "detail", None) or {}).get("pid")
            if kind in everyone or (kind in own and (pid is None or pid in self.pids)):
                self._kinds.append(str(kind))
                self.changed.set()
        watch = dw.get_desktop_watch()
        self._unsubscribe = watch.subscribe(told)
        for pid in self.pids:
            try:
                await watch.watch_app(pid)
                self._watched.append(pid)
            except Exception as exc:  # noqa: BLE001 -- not observed: blank frames and a lost window still prompt
                logger.debug("[WindowPresence] pid %s not observed: %s", pid, exc)
        return self

    def take(self) -> List[str]:
        """The kinds of event since the last take (and :attr:`changed` cleared)."""
        kinds, self._kinds = self._kinds, []
        self.changed.clear()
        return kinds

    async def __aexit__(self, *_exc: Any) -> None:
        if self._unsubscribe is not None:
            self._unsubscribe()
        if self._watched:
            from backend.core import desktop_watch as dw
            for pid in self._watched:
                try:
                    await dw.get_desktop_watch().unwatch_app(pid)
                except Exception as exc:  # noqa: BLE001
                    logger.debug("[WindowPresence] pid %s not released: %s", pid, exc)


def blank(pixels: Any) -> bool:
    """Is this crop one flat colour -- no picture at all? Read on a sparse
    grid (``JARVIS_WINDOW_BLANK_SAMPLES`` points a side). Only a PROMPT to
    check presence: a window may truly be empty."""
    import numpy as np

    if pixels is None or getattr(pixels, "size", 0) == 0:
        return True
    try:
        per_side = max(2, int(float(os.environ.get("JARVIS_WINDOW_BLANK_SAMPLES", "") or 32)))
    except ValueError:
        per_side = 32
    h, w = pixels.shape[:2]
    grid = pixels[::max(1, h // per_side), ::max(1, w // per_side)]
    return bool(np.all(grid == grid.reshape(-1, *grid.shape[2:])[0]))


__all__ = ["CLOSED", "DeskEvents", "HIDDEN", "MINIMIZED", "OFF_SPACE", "PAUSED", "PRESENT", "Presence", "UNKNOWN", "blank",
           "judge", "of", "server_record"]

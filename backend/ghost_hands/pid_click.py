"""
pid_click - a click, scroll or drag posted to one app's window, with the user's cursor never touched.

The operator's rule: JARVIS never moves, warps, hides or borrows the user's
cursor, and never posts into the hardware event stream. A click is made the
way keystrokes already are -- to the app's own process -- and ADDRESSED to one
of its windows, so the app handles it as a click at that point in that
window while the cursor stays where the user left it and the user's app
stays in front.

Measured on macOS 26.6.2 (2026-11-20, a throwaway window the probe owned):
mouse events posted to a process reach the app, but with only the public
window fields no window takes them; with the private window-number field
and its "addressed" flag set, the button's action fired and the view got
its down and up at the exact window-local point. The cursor did not move,
the front app did not change, the clicked app was not activated. That held
for the public post (``CGEventPostToPid``) and for SkyLight's
(``SLEventPostToPid`` with the event's window-local location set); the
worker uses SkyLight's when its symbols resolve -- the route reported for
apps that filter public posts -- and the public one otherwise, and says
which it used.

A click is never retried here: it is not idempotent (a second one toggles a
checkbox back), so whether it did anything is the caller's next look.

What an app in the BACKGROUND does with a posted click is the app's own
choice (measured 2026-11-21, the front app read from the system each time):
it reaches a view only when that view accepts a "first mouse" click.
AppKit's buttons and Chrome's pages do; Electron's pages (its default),
Safari's pages and plain AppKit views do not, and no hover, primer click or
making the window main changes that -- the click is dropped in silence.
Right clicks and scrolls are taken either way; a pointer move is never
delivered. So the worker presses the control through Accessibility first
when the app is in the background and the control offers it (that reached
Electron's and Safari's buttons), and a posted click to a background app is
reported with ``may_be_ignored`` so its caller reads the next look as the
evidence. Positions are global points: the same on a Retina display and on
JARVIS's 1x display (both measured, to the point).

This module is HOW, inside the CGEvent worker:

1. The window: the one given (a control's own window -- it is addressed, so
   a window in front of it does not matter), which must hold the point; or,
   for a point read off a picture, the front-most window there -- which must
   be the app's: an ordinary window of another app there means the picture
   showed THAT app at the point, so nothing is clicked.
2. Down, hold, up, addressed to that window at its window-local point --
   once the button is down it is always released. A double or triple click
   is that pair again with the click count raised; a drag is a down at the
   start, moves along the way and an up at the end; a scroll is one wheel
   event at the point.

A POINT READ OFF A PICTURE GOES STALE
------------------------------------
Sight answers with a position in a picture; by the time it is acted on the
window may have moved, changed size, gone to another Space, closed, or been
covered -- and the same point is then something else. So whoever takes the
picture also takes the window list (``seen``), and hands it back with the
action. :func:`stale` compares what the picture showed at the point -- every
window holding it, front to back, down to the first ordinary one -- with
what is there at dispatch, and anything else is a refusal that names what
happened (``refusal``: ``window_drifted``, ``window_off_space``,
``window_gone``, ``window_covered``), never a click at stale coordinates.
Nothing is clamped or followed: where the control went is the next look's
to find.

*io* is the window list and the event post (the worker's Quartz one; a
scripted one in tests).

Configuration:
  JARVIS_GHOST_CLICK_HOLD_S        the button held down (0.02)
  JARVIS_POINTER_DRAG_STEPS        moves between a drag's down and up (8)
  JARVIS_POINTER_DRAG_STEP_S       the pause between them (0.02)

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

from backend.core.module_identity import unify as _unify_module_identity

# One module under both of its names (``backend.ghost_hands.x`` and, with
# backend/ on sys.path, ``ghost_hands.x``): loaded twice, the narration engine
# started twice, each with a voice of its own (2026-11-17 08:14).
_unify_module_identity(__name__)

import os
from typing import Any, Callable, Dict, List, Optional, Protocol, Sequence, Tuple

Point = Tuple[float, float]

BUTTONS = ("left", "right", "middle")

#: Why a point read off a picture is not acted on (:func:`stale`; a
#: refusal's ``refusal``): the window there moved or changed size; it is no
#: longer on the screen (another Space, minimised, hidden); it closed;
#: something else is in front of the point now.
DRIFTED, OFF_SPACE, GONE, COVERED = "window_drifted", "window_off_space", "window_gone", "window_covered"


class PidClickIO(Protocol):
    def windows(self) -> List[Dict[str, Any]]:
        """On-screen windows, front to back: ``{"pid", "window_id", "layer", "alpha", "frame"}``
        (frame ``[x, y, w, h]``, global points, top-left origin)."""
        ...
    def post(self, kind: str, point: Point, *, pid: int, window_id: int, local: Point, button: str = "left",
             count: int = 1, modifiers: Sequence[str] = (), delta: Tuple[int, int] = (0, 0)) -> str:
        """Post a "down", "up", "drag" or "scroll" to *pid*, addressed to
        *window_id* at *local*; the route used. Given only when it is not a
        plain single left click: *button*, *count* (the click count),
        *modifiers* (held keys), *delta* (a scroll's ``(dx, dy)`` in lines)."""
        ...
    def sleep(self, seconds: float) -> None: ...


def _num(name: str, default: float, lo: float, hi: float) -> float:
    try:
        return min(hi, max(lo, float((os.environ.get(name) or "").strip() or default)))
    except ValueError:
        return default


def _hold_s() -> float:
    return _num("JARVIS_GHOST_CLICK_HOLD_S", 0.02, 0.0, 1.0)


def _holds(frame: Sequence[float], point: Point) -> bool:
    x, y, w, h = (float(v) for v in frame)
    return x <= point[0] < x + w and y <= point[1] < y + h


def owner_at(windows: List[Dict[str, Any]], point: Point) -> Optional[int]:
    """The app whose ordinary window is front-most at *point* -- for a caller
    that could not ask Accessibility what is there. None: no window is."""
    for info in windows:
        if float(info.get("alpha", 1)) > 0 and int(info.get("layer", 0)) == 0 and _holds(info["frame"], point):
            return int(info["pid"])
    return None


def _stack(windows: Sequence[Dict[str, Any]], point: Point) -> List[Dict[str, Any]]:
    """What a picture shows at *point*: every visible window holding it,
    front to back, down to the first ordinary one (what is behind that is
    not in the picture)."""
    shown = []
    for info in windows:
        if float(info.get("alpha", 1)) <= 0 or not _holds(info["frame"], point):
            continue
        shown.append(info)
        if int(info.get("layer", 0)) == 0:
            break
    return shown


def _box(frame: Sequence[float]) -> List[int]:
    return [int(round(float(v))) for v in frame]


def stale(seen: Any, now: Sequence[Dict[str, Any]], point: Point, *,
          elsewhere: Optional[Callable[[int], bool]] = None, undone: str = "clicked") -> Optional[Dict[str, Any]]:
    """Is *point* still what the picture showed there? *seen*: the window
    list taken WITH the picture; *now*: the list at dispatch; *elsewhere*:
    whether a window that is not on the screen still exists (another Space,
    minimised, hidden). None: it is -- every window the picture showed at
    the point is there, where it was, with nothing new in front. Else the
    refusal: ``{"ok": False, "refusal", "error", "window_id", "pid", "was",
    "now"}`` (frames ``[x, y, w, h]``). A *seen* that cannot be read is a
    refusal too: unknown is never "unchanged". NEVER raises."""
    def refusal(kind: str, what: str, window: Optional[Dict[str, Any]] = None,
                current: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        out: Dict[str, Any] = {"ok": False, "refusal": kind,
                               "error": f"{what} since it was looked at, so nothing was {undone}: look again"}
        if window is not None:
            out.update(window_id=int(window["window_id"]), pid=int(window["pid"]), was=_box(window["frame"]),
                       now=_box(current["frame"]) if current is not None else None)
        return out

    try:
        was, at = _stack(list(seen), point), _stack(now, point)
        on_screen = {int(info["window_id"]): info for info in now}
        for window in was:
            current = on_screen.get(int(window["window_id"]))
            if current is None:
                if elsewhere is not None and elsewhere(int(window["window_id"])):
                    return refusal(OFF_SPACE, "the window at that point is no longer on the screen (it is on "
                                              "another Space, minimised or hidden)", window)
                return refusal(GONE, "the window at that point has closed", window)
            if _box(current["frame"]) != _box(window["frame"]):
                return refusal(DRIFTED, f"the window at that point has moved or changed size (it was at "
                                        f"{_box(window['frame'])} and is at {_box(current['frame'])})",
                               window, current)
        if [int(w["window_id"]) for w in was] != [int(w["window_id"]) for w in at]:
            front = at[0] if at else None
            return refusal(COVERED, "something else has come in front of that point", front, front)
        return None
    except Exception as exc:  # noqa: BLE001 -- a list that cannot be read is not "unchanged"
        return {"ok": False, "refusal": "window_unknown",
                "error": f"whether the window at that point moved since it was looked at could not be told "
                         f"({type(exc).__name__}: {exc}), so nothing was {undone}: look again"}


def window_for(windows: List[Dict[str, Any]], pid: int, point: Point,
               window_id: Optional[int] = None) -> Tuple[Optional[Dict[str, Any]], str]:
    """The window of *pid* a click at *point* is addressed to, or why there is none
    (see the module docstring, step 1)."""
    if window_id is not None:
        for info in windows:
            if int(info["window_id"]) == int(window_id):
                if int(info["pid"]) != int(pid):
                    return None, "that window is not the app's"
                if not _holds(info["frame"], point):
                    return None, "that point is not inside the app's window"
                return info, ""
        return None, "the app's window is no longer on the screen"
    for info in windows:
        if float(info.get("alpha", 1)) <= 0 or not _holds(info["frame"], point):
            continue
        if int(info["pid"]) == int(pid):
            return info, ""                           # its window -- or its own menu or popover
        if int(info.get("layer", 0)) == 0:
            return None, "another app's window is in front of that point"
        # Another process's overlay above the windows (a status item, a
        # badge): it is not what the picture showed there.
    return None, "no window of the app is at that point"


def _addressed(io: PidClickIO, pid: int, point: Point, window_id: Optional[int], undone: str,
               seen: Any = None) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """``(window, None)`` -- or ``(None, the refusal)`` said as nothing
    *undone*. With *seen* (the windows as they were when the point was read
    off a picture), a point that is no longer what the picture showed is
    refused first (:func:`stale`) -- judged on the same reading of the
    windows the event is then addressed from."""
    try:
        windows = io.windows()
    except Exception as exc:  # noqa: BLE001 -- said back
        return None, {"ok": False, "error": f"the app's windows could not be read, so nothing was {undone}: {exc}"}
    if seen is not None:
        moved = stale(seen, windows, point, elsewhere=getattr(io, "exists", None), undone=undone)
        if moved is not None:
            return None, moved
    try:
        window, why = window_for(windows, pid, point, window_id)
    except Exception as exc:  # noqa: BLE001 -- said back
        return None, {"ok": False, "error": f"the app's windows could not be read, so nothing was {undone}: {exc}"}
    if window is None:
        return None, {"ok": False, "error": f"{why}, so nothing was {undone}"}
    return window, None


def _local(window: Dict[str, Any], point: Point) -> Point:
    return (point[0] - float(window["frame"][0]), point[1] - float(window["frame"][1]))


def _done(window: Dict[str, Any], point: Point, route: str, pid: int) -> Dict[str, Any]:
    return {"ok": True, "how": "posted", "point": [round(point[0]), round(point[1])],
            "window_id": int(window["window_id"]), "pid": int(pid), "route": route}


def click(io: PidClickIO, pid: int, point: Point, *, window_id: Optional[int] = None, button: str = "left",
          count: int = 1, modifiers: Sequence[str] = (), phases: Sequence[str] = ("down", "up"),
          seen: Any = None) -> Dict[str, Any]:
    """Click *point* (global points) in a window of app *pid*, addressed to it:
    *button* ("left", "right", "middle"), *count* times in one gesture (2: a
    double click), with *modifiers* held. *phases* is the whole click, or one
    half of it (("down",) or ("up",): a button a caller holds across steps).
    *seen*: the windows as they were when *point* was read off a picture --
    a window that has since moved, left or been covered is refused
    (:func:`stale`). ``{"ok", "how", "point", "window_id", "pid", "route"}``
    or ``{"ok": False, "error"}``. NEVER raises."""
    if button not in BUTTONS:
        return {"ok": False, "error": f"there is no {button!r} button, so nothing was clicked"}
    window, refusal = _addressed(io, pid, point, window_id, "clicked", seen)
    if window is None:
        return refusal or {"ok": False, "error": "nothing was clicked"}
    wid, local = int(window["window_id"]), _local(window, point)
    count = max(1, min(3, int(count)))
    route, held_down = "", False

    def post(kind: str, nth: int) -> str:
        detail: Dict[str, Any] = {}
        if button != "left":
            detail["button"] = button
        if nth != 1:
            detail["count"] = nth
        if modifiers:
            detail["modifiers"] = list(modifiers)
        return io.post(kind, point, pid=pid, window_id=wid, local=local, **detail)

    nth = 1
    try:
        for nth in range(1, count + 1):
            if "down" in phases:
                route = post("down", nth)
                held_down = "up" in phases
                if held_down:
                    io.sleep(_hold_s())
            if "up" in phases:
                route = post("up", nth) or route
                held_down = False
    except Exception as exc:  # noqa: BLE001 -- said, after the button is released
        if held_down:
            try:
                post("up", nth)
            except Exception:  # noqa: BLE001
                pass
        return {"ok": False, "error": f"the click failed: {exc}"}
    return _done(window, point, route, pid)


def scroll(io: PidClickIO, pid: int, point: Point, *, dx: int = 0, dy: int = 0,
           window_id: Optional[int] = None, seen: Any = None) -> Dict[str, Any]:
    """Scroll the window of app *pid* at *point* by *dy* lines and *dx*
    columns -- positive toward the start (up, left), negative toward the end
    (down, right), as a wheel counts -- in one wheel event addressed to it.
    NEVER raises."""
    if not dx and not dy:
        return {"ok": False, "error": "no direction was given, so nothing was scrolled"}
    window, refusal = _addressed(io, pid, point, window_id, "scrolled", seen)
    if window is None:
        return refusal or {"ok": False, "error": "nothing was scrolled"}
    try:
        route = io.post("scroll", point, pid=pid, window_id=int(window["window_id"]), local=_local(window, point),
                        delta=(int(dx), int(dy)))
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"the scroll failed: {exc}"}
    return _done(window, point, route, pid)


def drag(io: PidClickIO, pid: int, start: Point, end: Point, *, window_id: Optional[int] = None,
         seen: Any = None) -> Dict[str, Any]:
    """Drag from *start* to *end* in the window of app *pid* at *start*: a
    down there, moves along the way, an up at *end* -- the button always
    released. NEVER raises."""
    window, refusal = _addressed(io, pid, start, window_id, "dragged", seen)
    if window is None:
        return refusal or {"ok": False, "error": "nothing was dragged"}
    wid = int(window["window_id"])
    steps = int(_num("JARVIS_POINTER_DRAG_STEPS", 8, 1, 200))
    pause = _num("JARVIS_POINTER_DRAG_STEP_S", 0.02, 0.0, 1.0)

    def post(kind: str, at: Point) -> str:
        return io.post(kind, at, pid=pid, window_id=wid, local=_local(window, at))

    held_down, route = False, ""
    try:
        route = post("down", start)
        held_down = True
        for step in range(1, steps + 1):
            io.sleep(pause)
            part = step / steps
            post("drag", (start[0] + (end[0] - start[0]) * part, start[1] + (end[1] - start[1]) * part))
        io.sleep(pause)
        post("up", end)
        held_down = False
    except Exception as exc:  # noqa: BLE001 -- said, after the button is released
        if held_down:
            try:
                post("up", end)
            except Exception:  # noqa: BLE001
                pass
        return {"ok": False, "error": f"the drag failed: {exc}"}
    return {**_done(window, start, route, pid), "to": [round(end[0]), round(end[1])]}


__all__ = ["BUTTONS", "COVERED", "DRIFTED", "GONE", "OFF_SPACE", "PidClickIO", "click", "drag", "owner_at",
           "scroll", "stale", "window_for"]

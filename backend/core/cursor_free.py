"""
cursor_free - the one way JARVIS clicks, scrolls or drags at a point on a screen, presses a control or a key, or enters text: without the user's cursor.

The operator's rule (2026-11-18): JARVIS never moves, warps, hides or
borrows the user's cursor, and never posts a mouse event into the hardware
event stream. Every part of JARVIS that acts at a screen position -- the
vision loops, the step executor, the background actuator -- asks here, and
here asks the one process that touches the desktop (the CGEvent worker,
through ``SilentActuator``): the event is posted to the app whose window is
at the point, addressed to that window (``backend.ghost_hands.pid_click``).
On JARVIS's own display the gated form is ``ghost_mode.gated_click``; this
is the form for any screen.

What comes back is the worker's own answer, so a caller can say what
happened and never more than that:

* ``{"ok": True, "how": "press"}`` -- the control at the point, pressed
  through Accessibility (an app in the background may drop a posted click;
  it takes a press);
* ``{"ok": True, "how": "posted", "route": ...}`` -- posted to the app.
  With ``may_be_ignored`` the app was in the background, where taking a
  first click is the app's own choice: the caller's next look is the
  evidence, and the click is never repeated blind (it is not idempotent);
* ``{"ok": False, "error": ...}`` -- nothing was done, and why.

A hover is refused: a pointer move posted to an app is never delivered
(measured), and moving the real pointer is the user's alone.

A POINT READ OFF A PICTURE GOES STALE. Between the picture and the action
the window may move, change size, go to another Space, close, or be covered
-- and the same point is then something else. Whoever takes a picture takes
:func:`look` with it (the windows on the screen at that moment) and hands it
back as ``seen=`` with every action at a point read off that picture. The
worker compares it with the windows at dispatch, and anything else is a
refusal naming what happened -- ``"refusal"``: ``window_drifted``,
``window_off_space``, ``window_gone``, ``window_covered`` -- with the
window's frame then and now. Nothing is clicked at stale coordinates, and
nothing is followed: where the control went is the next look's to find. A
caller with no picture (a position worked out some other way) passes none
and is judged as before, by what is at the point when the event is sent.

Outside macOS there is no worker and no cursor-free post: every action is
refused, saying so, never done with the cursor instead.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

Point = Tuple[float, float]

#: The scroll directions a caller may name, as the wheel counts them
#: (positive toward the start).
_DIRECTIONS = {"up": (0, 1), "down": (0, -1), "left": (1, 0), "right": (-1, 0)}


def _unavailable(undone: str) -> Optional[Dict[str, Any]]:
    if sys.platform == "darwin":
        return None
    return {"ok": False, "error": f"acting without your cursor is built for macOS only, so nothing was {undone}"}


def _default_worker() -> Any:
    """The one process that touches the desktop (a test's stand-in refuses:
    ``tests/conftest.py``)."""
    from backend.ghost_hands.silent_actuator import SilentActuator
    return SilentActuator.get_instance()


def _worker(actuator: Any) -> Any:
    return actuator if actuator is not None else _default_worker()


def worker() -> Any:
    """The hands' worker process, for a reader that asks it something of its own."""
    return _worker(None)


async def look(*, actuator: Any = None) -> Optional[List[Dict[str, Any]]]:
    """The windows on the screen NOW, front to back -- taken with a picture
    and handed back (``seen=``) with each action at a point read off it, so a
    window that has since moved, left or been covered is refused (module
    docstring). None when it cannot be read (no worker, not macOS): an
    action then carries no ``seen`` and is judged at dispatch alone.
    Read-only. NEVER raises."""
    if _unavailable("seen") is not None:
        return None
    try:
        answer = await _worker(actuator).request({"cmd": "window_layout"})
    except Exception:  # noqa: BLE001 -- a look that failed is no look
        return None
    windows = answer.get("windows") if isinstance(answer, dict) and answer.get("ok") else None
    return list(windows) if isinstance(windows, list) else None


def _xy(point: Sequence[Any]) -> list:
    return [float(point[0]), float(point[1])]


async def click(point: Sequence[Any], *, button: str = "left", count: int = 1, modifiers: Sequence[str] = (),
                phase: Optional[str] = None, pid: Optional[int] = None, seen: Optional[Sequence[Any]] = None,
                actuator: Any = None) -> Dict[str, Any]:
    """Click *point* (global points) on whatever screen it is on: *button*
    ("left", "right", "middle"), *count* times in one gesture, *modifiers*
    held ("cmd", "shift", "option", "control"); *phase* "down" or "up" for
    one half of a click. *pid*: the app meant (refused when another app is
    in front of the point); unnamed, the app whose window is there. *seen*:
    the :func:`look` taken with the picture *point* was read off."""
    refused = _unavailable("clicked")
    if refused:
        return refused
    cmd: Dict[str, Any] = {"cmd": "point_click", "point": _xy(point)}
    if button != "left":
        cmd["button"] = button
    if count != 1:
        cmd["count"] = int(count)
    if modifiers:
        cmd["modifiers"] = [str(m) for m in modifiers]
    if phase:
        cmd["phase"] = phase
    if pid is not None:
        cmd["pid"] = int(pid)
    if seen is not None:
        cmd["seen"] = list(seen)
    return await _worker(actuator).request(cmd)


async def scroll(point: Optional[Sequence[Any]], *, direction: str = "", amount: int = 0, dx: int = 0, dy: int = 0,
                 pid: Optional[int] = None, seen: Optional[Sequence[Any]] = None,
                 actuator: Any = None) -> Dict[str, Any]:
    """Scroll at *point* -- or, with none, in the window in front: *amount*
    lines *direction* ("up", "down", "left", "right"), or *dx* / *dy* as the
    wheel counts them (positive toward the start). The cursor is not moved."""
    refused = _unavailable("scrolled")
    if refused:
        return refused
    if direction:
        unit = _DIRECTIONS.get(direction.strip().lower())
        if unit is None:
            return {"ok": False, "error": f"{direction!r} is not a direction, so nothing was scrolled"}
        dx, dy = unit[0] * abs(int(amount)), unit[1] * abs(int(amount))
    cmd: Dict[str, Any] = {"cmd": "point_scroll", "dx": int(dx), "dy": int(dy)}
    if point is not None:
        cmd["point"] = _xy(point)
        if seen is not None:
            cmd["seen"] = list(seen)
    if pid is not None:
        cmd["pid"] = int(pid)
    return await _worker(actuator).request(cmd)


async def drag(start: Sequence[Any], end: Sequence[Any], *, pid: Optional[int] = None,
               seen: Optional[Sequence[Any]] = None, actuator: Any = None) -> Dict[str, Any]:
    """Drag from *start* to *end* (global points), in the window at *start*."""
    refused = _unavailable("dragged")
    if refused:
        return refused
    cmd: Dict[str, Any] = {"cmd": "point_drag", "from": _xy(start), "to": _xy(end)}
    if pid is not None:
        cmd["pid"] = int(pid)
    if seen is not None:
        cmd["seen"] = list(seen)
    return await _worker(actuator).request(cmd)


#: Control Center: the app whose menu-bar extras the clock, Wi-Fi and
#: Control Center itself are.
CONTROL_CENTER = "com.apple.controlcenter"
#: The menu-bar clock (pressing it opens Notification Center).
CLOCK = "com.apple.menuextra.clock"
#: The app that draws Notification Center's panel.
NOTIFICATION_CENTER = "com.apple.notificationcenterui"


async def menu_extra(identifier: str, *, bundle: str = CONTROL_CENTER, panel: Optional[str] = None,
                     want: Optional[str] = None, actuator: Any = None) -> Dict[str, Any]:
    """Press a menu-bar extra -- the clock, Control Center, Wi-Fi -- found
    by its Accessibility identifier in the app *bundle* names, not by where
    it is drawn: no position is read off the screen (so none can be wrong
    on another display, in another language, or after the bar is
    rearranged), and the pointer has no part in it.

    *want* ("open" / "closed"): what is wanted is the STATE of the panel
    the item opens (drawn by *panel*, default *bundle*), and a press is
    made only if that changes it -- confirmed by the panel itself.
    ``{"ok": True, "how": "press" | "already", "open"}`` or the refusal."""
    refused = _unavailable("pressed")
    if refused:
        return refused
    cmd: Dict[str, Any] = {"cmd": "ax_extra", "bundle": str(bundle), "identifier": str(identifier)}
    if want is not None:
        cmd.update(want=str(want), panel=str(panel or bundle))
    return await _worker(actuator).request(cmd)


async def panel_open(panel: str, *, actuator: Any = None) -> Optional[bool]:
    """Is the system panel *panel* draws (Notification Center, Control
    Center) showing now? None when it cannot be told -- the screen is
    locked, or not macOS. Read-only."""
    if _unavailable("read") is not None:
        return None
    try:
        said = await _worker(actuator).request({"cmd": "ax_extra", "panel": str(panel), "state": True})
    except Exception:  # noqa: BLE001
        return None
    return bool(said["open"]) if isinstance(said, dict) and said.get("ok") else None


#: How text is written (the worker's own names: ``cgevent_worker.TEXT_MODES``).
INSERT_AT_CURSOR, APPEND, REPLACE_ALL = "insert_at_cursor", "append", "replace_all"
TEXT_MODES = (INSERT_AT_CURSOR, APPEND, REPLACE_ALL)


async def enter_text(text: str, *, pid: Optional[int] = None, actuator: Any = None,
                     mode: str = INSERT_AT_CURSOR) -> Dict[str, Any]:
    """Write *text* into the control with the cursor -- of *pid*'s app when
    given, else of the front app -- by *mode*: ``insert_at_cursor`` (the
    default: at the caret, the rest kept), ``append`` (after all it holds) or
    ``replace_all`` (in place of all it holds). Through Accessibility where
    the control allows it; as keyboard events carrying the characters only
    where they mean the SAME as the mode asked for -- an ``append`` or a
    ``replace_all`` that cannot be done exactly is refused, never typed
    wherever the cursor happens to be. Never through the clipboard, never
    moving the pointer; refused while the screen is locked, and into a
    password field. The ONE way text is entered without a field id
    (``app_hands`` writes a field by id, with the same modes).
    ``{"ok": ...}`` with ``how`` ("ax" / "keys"); NEVER raises."""
    if mode not in TEXT_MODES:
        return {"ok": False, "error": f"unknown way to write text {mode!r}: one of {', '.join(TEXT_MODES)}"}
    refused = _unavailable("typed")
    if refused:
        return refused
    cmd: Dict[str, Any] = {"cmd": "enter_text", "text": str(text or ""), "mode": mode}
    if pid is not None:
        cmd["pid"] = int(pid)
    try:
        return await _worker(actuator).request(cmd)
    except Exception as exc:  # noqa: BLE001 -- not typed, said
        return {"ok": False, "error": f"the text could not be entered: {type(exc).__name__}"}


#: Key names as a model or a person writes them, in the worker's spelling
#: (``cgevent_worker._KEYCODES`` / ``_MODIFIER_FLAGS``). Anthropic's
#: computer tool uses xdotool's names ("Return", "BackSpace", "Page_Up").
_KEY_NAMES = {"super": "cmd", "meta": "cmd", "win": "cmd", "windows": "cmd", "command": "cmd",
              "control": "ctrl", "option": "alt", "kp_enter": "enter", "esc": "escape",
              "page_up": "pageup", "prior": "pageup", "page_down": "pagedown", "next": "pagedown",
              "backspace": "backspace", "back_space": "backspace", "arrowup": "up", "arrowdown": "down",
              "arrowleft": "left", "arrowright": "right"}


def key_parts(combo: str) -> Tuple[str, List[str]]:
    """"cmd+shift+n" / "Super+Return" -> ``(key, modifiers)`` in the worker's names."""
    parts = [_KEY_NAMES.get(p.strip().lower(), p.strip().lower())
             for p in str(combo or "").replace(" ", "").split("+") if p.strip()]
    return (parts[-1], parts[:-1]) if parts else ("", [])


async def key(combo: str, *, pid: Optional[int] = None, actuator: Any = None) -> Dict[str, Any]:
    """Press the key combination *combo* ("Return", "cmd+shift+n") for
    *pid*'s app alone when given (posted to its process, which need not be in
    front), else for the app in front. Keyboard events only, never the
    pointer; refused while the screen is locked (by the worker). The ONE way
    JARVIS presses a key outside the hands' field-bound keystrokes.
    ``{"ok": ...}``; NEVER raises."""
    refused = _unavailable("pressed")
    if refused:
        return refused
    name, modifiers = key_parts(combo)
    if not name:
        return {"ok": False, "error": "no key was named, so nothing was pressed"}
    cmd: Dict[str, Any] = {"cmd": "key", "name": name}
    if modifiers:
        cmd["modifiers"] = modifiers
    if pid is not None:
        cmd["pid"] = int(pid)
    try:
        return await _worker(actuator).request(cmd)
    except Exception as exc:  # noqa: BLE001 -- not pressed, said
        return {"ok": False, "error": f"the key could not be pressed: {type(exc).__name__}"}


async def view(*, pid: Optional[int] = None, app: str = "", actuator: Any = None) -> Optional[Dict[str, Any]]:
    """The controls of *pid*'s (or *app*'s) front window through
    Accessibility, each with an id for :func:`press`: the worker's
    ``ax_view`` answer. Read-only. None when it cannot be read; NEVER raises."""
    if _unavailable("read") is not None or (pid is None and not app):
        return None
    cmd: Dict[str, Any] = {"cmd": "ax_view"}
    if pid is not None:
        cmd["pid"] = int(pid)
    if app:
        cmd["app"] = str(app)
    try:
        answer = await _worker(actuator).request(cmd)
    except Exception:  # noqa: BLE001 -- a view that failed is no view
        return None
    return answer if isinstance(answer, dict) and answer.get("ok") else None


async def press(seen_view: Dict[str, Any], element_id: str, *, actuator: Any = None) -> Dict[str, Any]:
    """Press control *element_id* of *seen_view* (a :func:`view` answer)
    through Accessibility -- the control's own action, no pointer at all;
    refused when the view is out of date or the screen is locked (by the
    worker). ``{"ok": ...}``; NEVER raises."""
    refused = _unavailable("pressed")
    if refused:
        return refused
    try:
        return await _worker(actuator).request({"cmd": "ax_act", "view": seen_view.get("view"),
                                                "id": str(element_id), "op": "press"})
    except Exception as exc:  # noqa: BLE001 -- not pressed, said
        return {"ok": False, "error": f"the control could not be pressed: {type(exc).__name__}"}


async def pinned(pin: str, *, actuator: Any = None) -> Dict[str, Any]:
    """Where a field kept by the worker (``ax_pin``) is now: ``{"ok": True,
    "frame": [x, y, w, h], "window_id": ...}`` (global points), ``{"gone":
    True}`` when it is no longer there, else ``{"ok": False}`` -- unknown.
    Read-only; NEVER raises."""
    if _unavailable("read") is not None:
        return {"ok": False, "error": "no field can be read here"}
    try:
        answer = await _worker(actuator).request({"cmd": "ax_pinned", "pin": str(pin)})
    except Exception as exc:  # noqa: BLE001 -- unknown, said
        return {"ok": False, "error": f"the field could not be read: {type(exc).__name__}"}
    return answer if isinstance(answer, dict) else {"ok": False, "error": "no answer"}


def hover_refusal() -> Dict[str, Any]:
    """Why nothing hovers: said, never done with the real pointer."""
    return {"ok": False, "error": "moving the pointer is yours alone, and an app does not take a posted "
                                  "pointer move, so nothing was hovered"}


def outcome(done: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
    """*done* as ``(it was done, what to say)``: the refusal when it was not;
    for a click an app in the background may have ignored, that it may have
    been -- so a caller's log or next prompt never claims more than is known."""
    if not done.get("ok"):
        return False, str(done.get("error") or "it was not done")
    if done.get("may_be_ignored"):
        return True, "posted to an app in the background, which may ignore it: look again before relying on it"
    return True, None


__all__ = ["CLOCK", "CONTROL_CENTER", "NOTIFICATION_CENTER", "click", "drag", "enter_text", "hover_refusal", "key",
           "key_parts", "look", "menu_extra", "outcome", "panel_open", "pinned", "press", "scroll", "view"]

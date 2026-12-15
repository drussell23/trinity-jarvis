"""ax_windows - which of an app's windows is THE window, and where it is (Accessibility).

Shared by the two native-UI processes -- the desktop watcher (what is in
front) and the CGEvent worker (acting on an app) -- so both mean the same
window. Imported only there: it imports ApplicationServices / Quartz, which
the kernel never does (``macos_helper.lock_state_listener``).

An app's "focused window" is not always a window anyone can see: Notes keeps
hidden helper windows (2026-11-13: the hands read one, pressed its "Continue"
three times, and nothing visible changed). A window qualifies when it is
SHOWN -- a standard window or a dialog, not minimised, with a real size --
tried in order: the focused window, the main window, then each window.
"""
from __future__ import annotations

from backend.core.module_identity import unify as _unify_module_identity

# One module under both of its names (``backend.ghost_hands.x`` and, with
# backend/ on sys.path, ``ghost_hands.x``): loaded twice, the narration engine
# started twice, each with a voice of its own (2026-11-17 08:14).
_unify_module_identity(__name__)

import os
import time
from typing import Any, Container, Dict, List, Optional

#: Window kinds a person works in (AXSubrole).
_SHOWN_SUBROLES = ("AXStandardWindow", "AXDialog", "AXSystemDialog", "AXFloatingWindow")


def _min_side() -> float:
    try:
        return float(os.environ.get("JARVIS_AX_WINDOW_MIN_SIDE", "") or 40)
    except ValueError:
        return 40.0


def _attr(element: Any, name: str) -> Any:
    import ApplicationServices as AS
    err, value = AS.AXUIElementCopyAttributeValue(element, name, None)
    return None if err else value


def frame(window: Any) -> Optional[List[int]]:
    """``[x, y, width, height]`` in global points (top-left origin), or None."""
    import ApplicationServices as AS

    position, size = _attr(window, "AXPosition"), _attr(window, "AXSize")
    if position is None or size is None:
        return None
    ok, point = AS.AXValueGetValue(position, AS.kAXValueCGPointType, None)
    ok2, extent = AS.AXValueGetValue(size, AS.kAXValueCGSizeType, None)
    if not ok or not ok2:
        return None
    return [int(point.x), int(point.y), int(extent.width), int(extent.height)]


def bounds_of(info: Dict[str, Any]) -> List[int]:
    """A window server entry's ``kCGWindowBounds`` as ``[x, y, width, height]``."""
    b = info.get("kCGWindowBounds") or {}
    return [int(b.get(k, 0)) for k in ("X", "Y", "Width", "Height")]


def server_windows(pid: int) -> Dict[int, Dict[str, Any]]:
    """The window server's ordinary (layer 0) windows of *pid*, on any Space,
    by id: one read of ``CGWindowListCopyWindowInfo``."""
    import Quartz

    return {int(info["kCGWindowNumber"]): info for info in Quartz.CGWindowListCopyWindowInfo(
                Quartz.kCGWindowListOptionAll | Quartz.kCGWindowListExcludeDesktopElements,
                Quartz.kCGNullWindowID) or []
            if int(info.get("kCGWindowOwnerPID", -1)) == int(pid) and int(info.get("kCGWindowLayer", 1)) == 0}


#: HIServices' ``_AXUIElementGetWindow`` (the window server's id of an
#: Accessibility window), loaded on first use; False when this system has none.
_GET_WINDOW: Any = None


def _get_window() -> Any:
    global _GET_WINDOW
    if _GET_WINDOW is None:
        import ctypes
        import ctypes.util
        try:
            fn = ctypes.cdll.LoadLibrary(ctypes.util.find_library("ApplicationServices") or "")._AXUIElementGetWindow
            fn.argtypes, fn.restype = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)], ctypes.c_int32
            _GET_WINDOW = fn
        except (OSError, AttributeError):
            _GET_WINDOW = False
    return _GET_WINDOW or None


def exact_window_id(pid: int, window: Any, listed: Optional[Container[int]] = None) -> Optional[int]:
    """The window server's id of Accessibility *window*, verified: the server
    lists it as *pid*'s ordinary window (*listed*: the ids to accept, as
    :func:`server_windows` gives them -- read here when not given). None when it cannot be had or verified -- never
    guessed from the frame: two stacked windows share one (2026-12-14, live: a
    new Incognito window opened on a normal Chrome window was given the normal
    window's id by frame)."""
    wid = _raw_window_id(window)
    if wid is None:
        return None
    return wid if wid in (server_windows(pid) if listed is None else listed) else None


def _raw_window_id(window: Any) -> Optional[int]:
    """What ``_AXUIElementGetWindow`` says of *window*, unverified; None
    when it has no answer (or this system has no such call)."""
    import ctypes

    fn = _get_window()
    if fn is None or window is None:
        return None
    out = ctypes.c_uint32(0)
    try:
        err = fn(ctypes.c_void_p(window.__c_void_p__().value), ctypes.byref(out))
    except (AttributeError, TypeError, ctypes.ArgumentError):
        return None
    return int(out.value) if err == 0 and int(out.value) > 0 else None


def shown(window: Any) -> bool:
    """A window a person can work in (see the module docstring)."""
    if window is None or _attr(window, "AXMinimized") is True:
        return False
    subrole = _attr(window, "AXSubrole")
    if subrole is not None and str(subrole) not in _SHOWN_SUBROLES:
        return False
    box = frame(window)
    return box is None or (box[2] >= _min_side() and box[3] >= _min_side())


def window_of(app_element: Any) -> Any:
    """The app's window: the first SHOWN one of focused, main, then each."""
    candidates = [_attr(app_element, "AXFocusedWindow"), _attr(app_element, "AXMainWindow")]
    candidates.extend(list(_attr(app_element, "AXWindows") or ()))
    for window in candidates:
        if window is not None and shown(window):
            return window
    return None


def describe(pid: Optional[int], trusted: bool = True, window_id: Optional[int] = None) -> Dict[str, Any]:
    """The app *pid*'s window a person works in (:func:`window_of`), or a
    particular *window_id* among its windows (:func:`windows_of`): its title,
    frame (Accessibility) and the window server's id for it -- the app's
    window with that frame, among ALL its windows (one on a Space not showing,
    behind a full-screen app, is not "on screen", and was given no id). An
    app's first window is often not its content (Chrome's was a 41-pixel
    strip). Without Accessibility: the app's largest window."""
    import ApplicationServices as AS

    if pid is None:
        return {"window": "", "window_id": None, "frame": None}
    if window_id is not None:
        want = int(window_id)
        for info in windows_of(pid, trusted):
            if info.get("window_id") == want:
                return info
        return {"window": "", "window_id": None, "frame": None}
    return describe_window(pid, window_of(AS.AXUIElementCreateApplication(pid)) if trusted else None)


def windows_of(pid: Optional[int], trusted: bool = True) -> List[Dict[str, Any]]:
    """Every shown window of *pid* (each ``{"window", "window_id", "frame"}``):
    Accessibility windows first, then any remaining layer-0 CGWindow entries
    at least ``_min_side()`` large, deduplicated by ``window_id`` (or frame)."""
    import ApplicationServices as AS
    import Quartz

    if pid is None:
        return []
    out: List[Dict[str, Any]] = []
    seen_ids: set = set()
    seen_frames: set = set()

    def _add(entry: Dict[str, Any]) -> None:
        wid = entry.get("window_id")
        box = entry.get("frame")
        if wid is not None:
            if wid in seen_ids:
                return
            seen_ids.add(wid)
        elif box is not None:
            key = tuple(box)
            if key in seen_frames:
                return
            seen_frames.add(key)
        else:
            return
        out.append(entry)

    if trusted:
        app_element = AS.AXUIElementCreateApplication(pid)
        for w in list(_attr(app_element, "AXWindows") or ()):
            # An unverified window is left to the server's own list below,
            # which names it by its id (never a frame guess).
            if w is not None and shown(w) and (info := describe_window(pid, w))["window_id"] is not None:
                _add(info)

    min_side = _min_side()
    for info in Quartz.CGWindowListCopyWindowInfo(
            Quartz.kCGWindowListOptionAll | Quartz.kCGWindowListExcludeDesktopElements,
            Quartz.kCGNullWindowID) or []:
        if int(info.get("kCGWindowOwnerPID", -1)) != pid or int(info.get("kCGWindowLayer", 1)) != 0:
            continue
        b = info.get("kCGWindowBounds") or {}
        box = [int(b.get(k, 0)) for k in ("X", "Y", "Width", "Height")]
        if box[2] < min_side or box[3] < min_side:
            continue
        wid = int(info.get("kCGWindowNumber"))
        title = str(info.get("kCGWindowName") or "")
        _add({"window": title, "window_id": wid, "frame": box})
    return out


def window_by_id(pid: int, window_id: Optional[int] = None, *, strict: bool = False) -> Any:
    """The Accessibility window of *pid* whose verified window-server id is
    *window_id*, else :func:`window_of` -- or, *strict*, None: a caller bound
    to ONE window (JARVIS's own, in a background task) must never be handed
    another of the app's windows (the user's) in its place.

    A window NAMED by its exact id is that window whatever its kind: the
    :func:`shown` rule (a standard window or a dialog, of a real size) is for
    choosing a window when none is named. A borderless window -- the sight
    benchmark's own test window, ``AXSubrole`` ``AXUnknown`` -- was never
    found by its id, so the screen gate refused every crop of it (2026-12-14,
    live). Only a minimised window is not given: nothing of it is shown."""
    import ApplicationServices as AS

    app_element = AS.AXUIElementCreateApplication(pid)
    if window_id is None:
        return None if strict else window_of(app_element)
    want, listed = int(window_id), server_windows(pid)
    candidates = [_attr(app_element, "AXFocusedWindow"), _attr(app_element, "AXMainWindow")]
    candidates.extend(list(_attr(app_element, "AXWindows") or ()))
    for window in candidates:
        if window is not None and _attr(window, "AXMinimized") is not True \
                and exact_window_id(pid, window, listed) == want:
            return window
    return None if strict else window_of(app_element)


def keyboard_window_is(pid: int, window_id: int) -> Optional[bool]:
    """Whether *window_id* is the window of *pid* its keystrokes reach (the
    app's ``AXFocusedWindow``): keystrokes posted to a process go to its key
    window, not to the window a caller read. None when it cannot be told."""
    import ApplicationServices as AS

    focused = _attr(AS.AXUIElementCreateApplication(pid), "AXFocusedWindow")
    if focused is None:
        return None
    exact = describe_window(pid, focused).get("window_id")
    return None if exact is None else exact == int(window_id)


def _keyboard_policy() -> Dict[str, Any]:
    """``app_hands.keyboard`` from the policy: what holds an app's keyboard
    modally. Raises when it is missing."""
    from backend.core import policy_file

    found = dict(policy_file.section("app_hands").get("keyboard") or {})
    for key in ("modal_roles", "modal_subroles"):
        if not isinstance(found.get(key), list):
            raise ValueError(f"app_hands.keyboard.{key} is not in the policy")
    return found


def _holder(reason: str, element: Any, pid: int) -> Dict[str, Any]:
    """What holds the keyboard, as a refusal says it: its role, subrole and
    title, and the window server's id for it when it has one."""
    role, subrole, title = (_attr(element, name) for name in ("AXRole", "AXSubrole", "AXTitle"))
    held: Dict[str, Any] = {"reason": reason, "role": str(role or ""), "subrole": str(subrole or ""),
                            "title": str(title or "")}
    if str(role or "") == "AXWindow":
        held["window_id"] = describe_window(pid, element).get("window_id")
    return held


def _menu_policy() -> Dict[str, Any]:
    """What an open menu is, from ``app_hands.keyboard``: its roles, its
    items' roles, how many items are named, how long a close is watched.
    Raises when any is missing."""
    found = _keyboard_policy()
    for key in ("menu_roles", "menu_item_roles"):
        if not isinstance(found.get(key), list):
            raise ValueError(f"app_hands.keyboard.{key} is not in the policy")
    for key in ("menu_items_shown", "menu_close_s"):
        if not isinstance(found.get(key), (int, float)) or isinstance(found.get(key), bool):
            raise ValueError(f"app_hands.keyboard.{key} is not in the policy")
    return found


def _open_menu_element(pid: int) -> Any:
    """The menu open in app *pid* -- a context menu, a pop-up's menu, a
    menu-bar menu -- or None. An open menu is a child of the application
    itself (not of any window), or holds the app's focus: the menu, or one
    of its items, inside it."""
    import ApplicationServices as AS

    found = _menu_policy()
    menus, items = set(found["menu_roles"]), set(found["menu_item_roles"])
    app = AS.AXUIElementCreateApplication(pid)
    for child in list(_attr(app, "AXChildren") or ()):
        if str(_attr(child, "AXRole") or "") in menus:
            return child
    focused = _attr(app, "AXFocusedUIElement")
    for _ in range(8):                    # an item, its menu, a submenu's item: a few levels at most
        if focused is None:
            return None
        role = str(_attr(focused, "AXRole") or "")
        if role in menus:
            return focused
        if role not in items:
            return None
        focused = _attr(focused, "AXParent")
    return None


def open_menu(pid: int) -> Optional[Dict[str, Any]]:
    """The menu open in app *pid*, as the hands are told it: ``{"role",
    "title", "items": [the first titles]}``; None when no menu is open.
    Read only."""
    menu = _open_menu_element(pid)
    if menu is None:
        return None
    found = _menu_policy()
    item_roles = set(found["menu_item_roles"])
    titles = [str(_attr(item, "AXTitle") or "") for item in list(_attr(menu, "AXChildren") or ())
              if str(_attr(item, "AXRole") or "") in item_roles]
    return {"role": str(_attr(menu, "AXRole") or ""), "title": str(_attr(menu, "AXTitle") or ""),
            "items": [t for t in titles if t][:int(found["menu_items_shown"])]}


def close_menu(pid: int) -> Dict[str, Any]:
    """Close the menu open in app *pid* through Accessibility (its own
    ``AXCancel``: no key is posted, the pointer is not used, nothing in the
    menu is chosen), and watch it go. ``{"closed": bool, "reason": ...}``,
    *reason* (when not closed) one of ``no_menu``, ``cancel_refused``,
    ``still_open``."""
    import ApplicationServices as AS

    menu = _open_menu_element(pid)
    if menu is None:
        return {"closed": False, "reason": "no_menu"}
    if AS.AXUIElementPerformAction(menu, "AXCancel"):
        return {"closed": False, "reason": "cancel_refused"}
    poll = 0.02
    end = time.monotonic() + float(_menu_policy()["menu_close_s"])
    while True:
        if _open_menu_element(pid) is None:
            return {"closed": True, "reason": ""}
        if time.monotonic() >= end:
            return {"closed": False, "reason": "still_open"}
        time.sleep(poll)
        poll = min(poll * 2, 0.2)


def keyboard_blocker(pid: int, window_id: int) -> Optional[Dict[str, Any]]:
    """What keeps keystrokes for *window_id* (of app *pid*) from reaching it,
    or None when they would: posted to a process, keystrokes go to its key
    window and, in it, to the control with the focus -- so that must be
    *window_id*, with no sheet over it, and the focused control (when the
    app names one) inside it. ``{"reason", "role", "subrole", "title"[,
    "window_id"]}``, *reason* one of:

    * ``window_gone`` -- *window_id* is not open;
    * ``blocked_by_modal_sheet`` -- a sheet over it, or a modal window or
      panel (a launch Open panel, a dialog: ``app_hands.keyboard`` in the
      policy) holding the app's keyboard;
    * ``keyboard_in_another_window`` -- another ordinary window of the app
      holds it;
    * ``blocked_by_open_menu`` -- a menu is open in the app (a context
      menu, a pop-up's menu, a menu-bar menu): every key would go to it.
      Its first item titles are named (``items``).

    Read only: nothing is focused, raised or activated."""
    import ApplicationServices as AS

    found = _keyboard_policy()
    modal_roles, modal_subroles = set(found["modal_roles"]), set(found["modal_subroles"])
    target = window_by_id(pid, window_id, strict=True)
    if target is None:
        return {"reason": "window_gone", "role": "", "subrole": "", "title": ""}
    menu = open_menu(pid)
    if menu is not None:
        return {"reason": "blocked_by_open_menu", "role": menu["role"], "subrole": "", "title": menu["title"],
                "items": menu["items"]}

    def modal(element: Any) -> bool:
        return (str(_attr(element, "AXRole") or "") in modal_roles
                or str(_attr(element, "AXSubrole") or "") in modal_subroles or _attr(element, "AXModal") is True)

    for child in list(_attr(target, "AXChildren") or ()):
        if str(_attr(child, "AXRole") or "") in modal_roles:
            return _holder("blocked_by_modal_sheet", child, pid)
    app = AS.AXUIElementCreateApplication(pid)
    focused_window = _attr(app, "AXFocusedWindow")
    if focused_window is not None and describe_window(pid, focused_window).get("window_id") != int(window_id):
        return _holder("blocked_by_modal_sheet" if modal(focused_window) else "keyboard_in_another_window",
                       focused_window, pid)
    focused = _attr(app, "AXFocusedUIElement")
    holder = _attr(focused, "AXWindow") if focused is not None else None
    if holder is not None:
        if str(_attr(holder, "AXRole") or "") in modal_roles:
            return _holder("blocked_by_modal_sheet", holder, pid)
        if describe_window(pid, holder).get("window_id") != int(window_id):
            return _holder("blocked_by_modal_sheet" if modal(holder) else "keyboard_in_another_window",
                           holder, pid)
    return None


def _surfaces_policy() -> Dict[str, Any]:
    """``app_hands.surfaces`` from the policy: how a window's tabs are told.
    Raises when it is missing."""
    from backend.core import policy_file

    found = dict(policy_file.section("app_hands").get("surfaces") or {})
    for key in ("tab_group_roles", "tab_roles"):
        if not isinstance(found.get(key), list):
            raise ValueError(f"app_hands.surfaces.{key} is not in the policy")
    return found


def surfaces(pid: int) -> Dict[str, Any]:
    """App *pid*'s surfaces, as the hands compare them before and after a
    menu command or shortcut: ``{"windows": [...], "front": window_id or
    None}``, each window ``{"window_id", "title", "role", "subrole",
    "modal", "frame", "sheets": [titles], "tabs": count, "document"}``.

    A command may open a window, a tab inside the window (macOS's "Prefer
    tabs", a browser), a sheet or panel, or close a window: each shows here
    and nowhere in the window the hands were reading. Read only."""
    import ApplicationServices as AS

    keyboard, kept = _keyboard_policy(), _surfaces_policy()
    modal_roles, modal_subroles = set(keyboard["modal_roles"]), set(keyboard["modal_subroles"])
    group_roles, tab_roles = set(kept["tab_group_roles"]), set(kept["tab_roles"])
    app = AS.AXUIElementCreateApplication(pid)
    windows: List[Dict[str, Any]] = []
    for window in list(_attr(app, "AXWindows") or ()):
        if window is None:
            continue
        described = describe_window(pid, window)
        children = list(_attr(window, "AXChildren") or ())
        role, subrole = str(_attr(window, "AXRole") or ""), str(_attr(window, "AXSubrole") or "")
        tabs = 0
        for child in children:
            if str(_attr(child, "AXRole") or "") in group_roles:
                tabs += sum(1 for tab in list(_attr(child, "AXTabs") or _attr(child, "AXChildren") or ())
                            if str(_attr(tab, "AXRole") or "") in tab_roles)
        windows.append({
            "window_id": described.get("window_id"), "title": str(_attr(window, "AXTitle") or ""),
            "role": role, "subrole": subrole,
            "modal": subrole in modal_subroles or _attr(window, "AXModal") is True,
            "frame": described.get("frame"),
            "sheets": [str(_attr(c, "AXTitle") or "") for c in children
                       if str(_attr(c, "AXRole") or "") in modal_roles],
            "tabs": tabs, "document": str(_attr(window, "AXDocument") or ""),
        })
    front = _attr(app, "AXFocusedWindow")
    return {"windows": windows, "front": describe_window(pid, front).get("window_id") if front is not None else None}


def make_keyboard_window(pid: int, window_id: int) -> Optional[bool]:
    """Make *window_id* the app's main (and so key) window WITHOUT activating
    the app (``AXMain``: the user's front app is untouched), then confirm it
    from the app. True when confirmed; False when the app refused; None when
    the window is gone."""
    import ApplicationServices as AS

    window = window_by_id(pid, window_id, strict=True)
    if window is None:
        return None
    if keyboard_window_is(pid, window_id):
        return True
    AS.AXUIElementSetAttributeValue(window, "AXMain", True)
    return bool(keyboard_window_is(pid, window_id))


def describe_window(pid: int, window: Any) -> Dict[str, Any]:
    """*window* (an Accessibility window of app *pid*, or None) as the
    desktop knows it: its title, frame and the window server's id for it
    (:func:`exact_window_id`). ``identity`` says whether that id is
    ``"exact"`` or ``"unverified"``: an unverified window has no id, and is
    never matched to one by its frame -- a caller bound to a window treats
    it as not that window (the hands act on nothing, sight shows nothing).
    Without a window: the app's largest one, by the server's own entry. The
    ONE rule for a window's identity: the CGEvent worker, the desktop
    watcher and a window just created all use it."""
    out: Dict[str, Any] = {"window": "", "window_id": None, "frame": None, "identity": "unverified"}
    listed = server_windows(pid)
    if window is not None:
        title = _attr(window, "AXTitle")
        out["window"] = str(title) if title else ""
        out["frame"] = frame(window)
        wid = exact_window_id(pid, window, listed)
        if wid is not None:
            out.update(window_id=wid, identity="exact")
    elif listed:
        wid = max(listed, key=lambda n: bounds_of(listed[n])[2] * bounds_of(listed[n])[3])
        out.update(window_id=wid, frame=bounds_of(listed[wid]), identity="exact")
    return out


def topmost_window(frames: List[List[int]], exclude_window: Optional[int] = None) -> Optional[Dict[str, int]]:
    """The frontmost ordinary window (layer 0) whose centre is in one of
    *frames* (the user's displays), other than *exclude_window* -- the window
    server's front-to-back order: ``{"pid", "window_id"}``, or None."""
    import Quartz

    for info in Quartz.CGWindowListCopyWindowInfo(
            Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
            Quartz.kCGNullWindowID) or []:
        pid, wid = int(info.get("kCGWindowOwnerPID", -1)), int(info.get("kCGWindowNumber", -1))
        if wid == exclude_window or int(info.get("kCGWindowLayer", 1)) != 0 or float(info.get("kCGWindowAlpha", 1)) <= 0:
            continue
        b = info.get("kCGWindowBounds") or {}
        cx, cy = float(b.get("X", 0)) + float(b.get("Width", 0)) / 2, float(b.get("Y", 0)) + float(b.get("Height", 0)) / 2
        if float(b.get("Width", 0)) >= _min_side() and any(
                f[0] <= cx < f[0] + f[2] and f[1] <= cy < f[1] + f[3] for f in frames):
            return {"pid": pid, "window_id": wid}
    return None


def settled_frame(window: Any) -> Optional[List[int]]:
    """The window's frame once it stops changing -- read until it holds still
    for ``JARVIS_AX_SETTLE_QUIET_S``, at most ``JARVIS_AX_SETTLE_MAX_S``.
    macOS can undo a move after accepting it (a tiled window is pinned to its
    tile): the frame read at once said it moved, and it had not."""
    import time

    def num(name: str, default: float) -> float:
        try:
            return float(os.environ.get(name, "") or default)
        except ValueError:
            return default
    quiet, budget, poll = num("JARVIS_AX_SETTLE_QUIET_S", 0.3), num("JARVIS_AX_SETTLE_MAX_S", 2.0), \
        num("JARVIS_AX_SETTLE_POLL_S", 0.05)
    end = time.monotonic() + budget
    last, since = frame(window), time.monotonic()
    while time.monotonic() < end:
        time.sleep(poll)
        now = frame(window)
        if now != last:
            last, since = now, time.monotonic()
        elif time.monotonic() - since >= quiet:
            break
    return last


def place(window: Any, box: List[int]) -> Optional[List[int]]:
    """Move and size *window* to *box* ``[x, y, w, h]``; its frame after, or
    None when the app refused."""
    import ApplicationServices as AS
    import Quartz

    x, y, w, h = (float(v) for v in box)
    point = AS.AXValueCreate(AS.kAXValueCGPointType, Quartz.CGPoint(x, y))
    size = AS.AXValueCreate(AS.kAXValueCGSizeType, Quartz.CGSize(w, h))
    # Position, size, position: the system clamps a size to the display the
    # window is on NOW, and a position to the size it has NOW -- moved to a
    # display first, sized there, then placed exactly. (Size before moving
    # left a window shrunk to fit where it had been.)
    err = AS.AXUIElementSetAttributeValue(window, "AXPosition", point)
    AS.AXUIElementSetAttributeValue(window, "AXSize", size)
    err = AS.AXUIElementSetAttributeValue(window, "AXPosition", point) if not err else err
    if err:
        return None
    return settled_frame(window)


#: Why a write to AXFullScreen was not made (``set_fullscreen``).
READONLY = "ax_attribute_readonly"          # the window does not let it be written
NO_ATTRIBUTE = "no_fullscreen_attribute"    # the window has no AXFullScreen at all (it cannot be in full screen)


def fullscreen_state(window: Any) -> Dict[str, Any]:
    """Whether *window* is in macOS full screen (its ``AXFullScreen``; None
    when it has no such attribute) and whether that may be written."""
    import ApplicationServices as AS

    err, value = AS.AXUIElementCopyAttributeValue(window, "AXFullScreen", None)
    present = not err and value is not None
    try:
        err_settable, settable = AS.AXUIElementIsAttributeSettable(window, "AXFullScreen", None)
    except Exception:  # noqa: BLE001 -- not answerable: not writable
        err_settable, settable = 1, False
    return {"fullscreen": bool(value) if present else None, "settable": bool(settable) and not err_settable}


def set_fullscreen(window: Any, want: bool) -> Dict[str, Any]:
    """*window* in or out of full screen by writing ``AXFullScreen`` -- the
    only way (never its green button) -- and ONLY when it is not so already:
    asked twice, the second asking writes nothing (it can never toggle back).
    ``changed``: whether it was written; ``reason`` when it could not be."""
    import ApplicationServices as AS

    now = fullscreen_state(window)
    if now["fullscreen"] is None:
        return {**now, "changed": False, **({"reason": NO_ATTRIBUTE} if want else {})}
    if now["fullscreen"] == bool(want):
        return {**now, "changed": False}
    if not now["settable"]:
        return {**now, "changed": False, "reason": READONLY}
    if AS.AXUIElementSetAttributeValue(window, "AXFullScreen", bool(want)):
        return {**now, "changed": False, "reason": READONLY}
    return {**now, "changed": True}


__all__ = ["NO_ATTRIBUTE", "READONLY",
            "fullscreen_state", "set_fullscreen",
            "asks", "describe",
            "frame", "place",
            "press_close", "settled_frame",
            "shown", "window_by_id",
            "window_of", "windows_of"]


# ---------------------------------------------------------------------------
# What an app is showing, as facts (``backend.core.app_readiness`` reads them)
# ---------------------------------------------------------------------------

#: The accessibility identifier AppKit gives its own Open dialog (NSOpenPanel),
#: as a window of its own or as a sheet on one.
_OPEN_PANEL_IDENTIFIERS = ("open-panel",)
#: Children of a window looked at for a sheet (a sheet is one of the first).
_SHEET_SCAN = 24


def _open_panel_identifiers() -> tuple:
    extra = tuple(p.strip() for p in (os.environ.get("JARVIS_AX_OPEN_PANEL_IDS") or "").split(",") if p.strip())
    return _OPEN_PANEL_IDENTIFIERS + extra


def panel_of(window: Any) -> str:
    """What *window* is asking: ``"open"`` when it is, or carries as a
    sheet, the system's Open dialog; ``"sheet"`` for any other sheet on it;
    ``""`` for neither."""
    wanted = _open_panel_identifiers()
    if str(_attr(window, "AXIdentifier") or "") in wanted:
        return "open"
    found = ""
    for child in list(_attr(window, "AXChildren") or ())[:_SHEET_SCAN]:
        if str(_attr(child, "AXRole") or "") == "AXSheet":
            if str(_attr(child, "AXIdentifier") or "") in wanted:
                return "open"
            found = "sheet"
    return found


def app_state(pid: Optional[int], trusted: bool = True) -> Dict[str, Any]:
    """What app *pid* is showing NOW, as facts -- nothing is waited for and
    nothing is changed:

    * ``running``, ``finished_launching``, ``hidden``, ``active``: the
      system's own word (a fresh ``NSRunningApplication``: this process runs
      no event loop, so a kept one would not change);
    * ``ax``: ``"ok"`` when the app answered an Accessibility request (it is
      serving its event loop), ``"no_answer"`` when it did not (still
      launching, or hung), ``"untrusted"`` without the permission;
    * ``windows``: each of its windows a person could work in on THIS Space,
      minimised ones included: title, frame, subrole, ``minimized``,
      ``panel`` (:func:`panel_of`), the window server's id;
    * ``elsewhere``: how many more TITLED windows of a real size the window
      server lists for it that are neither on screen nor one of those
      minimised ones -- windows on another Space, as far as can be told from
      here (titles need the Screen Recording permission: without it, 0).
    """
    import ApplicationServices as AS
    from AppKit import NSRunningApplication

    out: Dict[str, Any] = {"pid": pid, "running": False, "finished_launching": False, "hidden": False,
                           "active": False, "ax": "untrusted" if not trusted else "no_answer", "windows": [],
                           "elsewhere": 0}
    if pid is None:
        return out
    app = NSRunningApplication.runningApplicationWithProcessIdentifier_(int(pid))
    if app is None or app.isTerminated():
        return out
    out.update(running=True, finished_launching=bool(app.isFinishedLaunching()), hidden=bool(app.isHidden()),
               active=bool(app.isActive()))
    min_side = _min_side()
    offscreen: List[List[int]] = []
    onscreen: List[tuple] = []
    server = server_windows(int(pid))
    for info in server.values():
        box = bounds_of(info)
        if box[2] < min_side or box[3] < min_side or float(info.get("kCGWindowAlpha", 1.0) or 0.0) <= 0.0:
            continue
        title = str(info.get("kCGWindowName") or "")
        if info.get("kCGWindowIsOnscreen"):
            onscreen.append((int(info.get("kCGWindowNumber")), box, title))
        elif title:
            # A window with a title that is not on screen: a document on
            # another Space, or in the Dock. Untitled ones are the app's own
            # helpers (TextEdit keeps a 500x500 one; measured 2026-11-23).
            offscreen.append(box)
    minimized = 0
    main_elsewhere = 0
    if trusted:
        err, listed = AS.AXUIElementCopyAttributeValue(AS.AXUIElementCreateApplication(int(pid)), "AXWindows", None)
        if not err:
            out["ax"] = "ok"
            shown_ids = {n for n, _box, _t in onscreen}
            for window in list(listed or ()):
                if window is None:
                    continue
                # A window, not whatever else an app lists as one: Finder's
                # desktop is an AXScrollArea in its AXWindows (measured 2026-11-23).
                if str(_attr(window, "AXRole") or "") != "AXWindow":
                    continue
                subrole = str(_attr(window, "AXSubrole") or "")
                is_minimized = _attr(window, "AXMinimized") is True
                if subrole and subrole not in _SHOWN_SUBROLES:
                    continue
                box = frame(window)
                if box is not None and (box[2] < min_side or box[3] < min_side):
                    continue
                minimized += 1 if is_minimized else 0
                wid = exact_window_id(int(pid), window, shown_ids)     # its on-screen id, exactly
                out["windows"].append({"window": str(_attr(window, "AXTitle") or ""), "frame": box,
                                       "subrole": subrole, "minimized": is_minimized,
                                       "panel": "" if is_minimized else panel_of(window), "window_id": wid})
            # The app's main window is its main window on whatever Space it
            # is: AXWindows lists only this Space's (measured 2026-11-23: a
            # full-screen Terminal on another Space -- AXWindows empty,
            # AXMainWindow its window). One that is not listed here, and not
            # in the Dock, is elsewhere -- told without needing a title.
            for name in ("AXMainWindow", "AXFocusedWindow"):
                main = _attr(AS.AXUIElementCreateApplication(int(pid)), name)
                if main is None or str(_attr(main, "AXRole") or "") != "AXWindow" or _attr(main, "AXMinimized") is True:
                    continue
                # By its exact id, never its frame and title (a stacked twin
                # shares both); one whose id cannot be had is not counted.
                main_id = exact_window_id(int(pid), main, server)
                if main_id is not None and not any(w["window_id"] == main_id for w in out["windows"]):
                    main_elsewhere = 1
                break
    else:
        # Without Accessibility only the window server can be asked: what is on screen.
        out["windows"] = [{"window": title, "frame": box, "subrole": "", "minimized": False, "panel": "",
                           "window_id": wid} for wid, box, title in onscreen]
    out["elsewhere"] = max(main_elsewhere, len(offscreen) - minimized, 0)
    return out


def bring_forward(pid: int, window_id: Optional[int] = None) -> Dict[str, Any]:
    """Put app *pid* where the user can work in it, by the system's own
    means and nothing else: unhide it, take its window (*window_id*, else
    the one a person works in, else its first minimised one) out of the
    Dock, raise that window, and activate the app. What was done:
    ``{"unhidden", "unminimized", "raised", "activated"}``. Which app ends
    up in front is for the caller to confirm."""
    import ApplicationServices as AS
    from AppKit import NSApplicationActivateIgnoringOtherApps, NSRunningApplication

    done = {"unhidden": False, "unminimized": False, "raised": False, "activated": False}
    app = NSRunningApplication.runningApplicationWithProcessIdentifier_(int(pid))
    if app is None or app.isTerminated():
        return done
    if app.isHidden():
        done["unhidden"] = bool(app.unhide())
    if AS.AXIsProcessTrusted():
        app_element = AS.AXUIElementCreateApplication(int(pid))
        target = window_by_id(int(pid), window_id, strict=True) if window_id is not None else window_of(app_element)
        if target is None:
            # Nothing shown: its first minimised window comes out of the Dock.
            for window in list(_attr(app_element, "AXWindows") or ()):
                if window is not None and _attr(window, "AXMinimized") is True:
                    target = window
                    break
        if target is not None:
            if _attr(target, "AXMinimized") is True:
                done["unminimized"] = not AS.AXUIElementSetAttributeValue(target, "AXMinimized", False)
            done["raised"] = not AS.AXUIElementPerformAction(target, "AXRaise")
    done["activated"] = bool(app.activateWithOptions_(NSApplicationActivateIgnoringOtherApps))
    return done


# ---------------------------------------------------------------------------
# Closing ONE window (``backend.core.desktop_close``), never the app
# ---------------------------------------------------------------------------

def press_close(pid: int, window_id: int) -> Dict[str, Any]:
    """Press window *window_id*'s own close button (``AXCloseButton``) --
    what the user's click on its red button does, and nothing else: no
    keystroke, nothing focused, raised or activated, the app never quit.
    The app may close the window, or put a "save changes?" sheet on it
    (:func:`asks`): a sheet is reported by the caller, never answered here.
    ``{"pressed": bool, "reason": ...}``, *reason* (when not pressed) one of
    ``window_gone``, ``no_close_button``, ``close_button_disabled``,
    ``press_failed``."""
    import ApplicationServices as AS

    window = window_by_id(int(pid), int(window_id), strict=True)
    if window is None:
        return {"pressed": False, "reason": "window_gone"}
    button = _attr(window, "AXCloseButton")
    if button is None:
        return {"pressed": False, "reason": "no_close_button"}
    if _attr(button, "AXEnabled") is False:
        return {"pressed": False, "reason": "close_button_disabled"}
    if AS.AXUIElementPerformAction(button, "AXPress"):
        return {"pressed": False, "reason": "press_failed"}
    return {"pressed": True, "reason": ""}


def asks(pid: int, window_id: int) -> Dict[str, Any]:
    """Is window *window_id* of *pid* still open, and asking something --
    a sheet on it ("save changes?"): ``{"gone": bool, "asks": "sheet" |
    "open" | ""}`` (:func:`panel_of`). A read: nothing is pressed."""
    window = window_by_id(int(pid), int(window_id), strict=True)
    if window is None:
        return {"gone": True, "asks": ""}
    return {"gone": False, "asks": panel_of(window)}

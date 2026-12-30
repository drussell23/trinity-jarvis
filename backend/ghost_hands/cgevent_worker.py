#!/usr/bin/env python3
"""
CGEvent Worker -- persistent subprocess for silent UI automation.

Reads JSON-line commands from stdin, executes via CoreGraphics CGEvent,
writes JSON-line results to stdout.  Imports Quartz ONCE at startup
(safe in a dedicated subprocess, unsafe in the main JARVIS process).

Protocol (one JSON object per line):

  stdin:  {"cmd":"key","name":"return"}
  stdout: {"ok":true}

  stdin:  {"cmd":"type","text":"hello world"}
  stdout: {"ok":true}

  stdin:  {"cmd":"ping"}
  stdout: {"ok":true,"pid":12345}

  stdin:  {"cmd":"key","name":"n","modifiers":["cmd"]}      (a combination)
  stdin:  {"cmd":"type_unicode","text":"hello"}              (typed, clipboard untouched)
  stdin:  {"cmd":"enter_text","text":"hello","pid":812}      (at the caret: AX insertion, else keys;
                                                             never the clipboard; "type" is its old name)
  stdin:  {"cmd":"key","name":"return","pid":812}            (to that app's process only: no focus)
  stdin:  {"cmd":"window_close","pid":812,"window_id":4711}   (its own close button: the app is not quit)
  stdout: {"ok":true,"pressed":true,"reason":""}
  stdin:  {"cmd":"window_asks","pid":812,"window_id":4711}    (still open? a "save changes?" sheet on it?)
  stdout: {"ok":true,"gone":false,"asks":"sheet"}
  stdin:  {"cmd":"input_state"}
  stdout: {"ok":true,"secure_input":false,"secure_holder":null,"screen_locked":false,
           "typing_is_safe":true,"why_not":"","idle_s":4.2,"front_pid":501,"cursor":[512,300]}

The application's own controls, through the Accessibility API (``ax_*``):

  stdin:  {"cmd":"ax_view","app":"Notes"}
  stdout: {"ok":true,"view":3,"pid":812,"app":"Notes","window":"Notes",
           "elements":[{"id":"e1","kind":"button","label":"New Note",
                        "can":["press"],"enabled":true}, ...],"truncated":false}
  stdin:  {"cmd":"ax_act","view":3,"id":"e1","op":"press"}    (press | set | select | focus)
  stdin:  {"cmd":"ax_pin","view":3,"id":"e2"}   stdout: {"ok":true,"pin":"p1"}   (keep that field)
  stdin:  {"cmd":"ax_pinned","pin":"p1"}  stdout: {"ok":true,"frame":[x,y,w,h],"window_id":..,"pid":..}
                                          or {"ok":false,"gone":true}      (where it is NOW)
  stdin:  {"cmd":"ax_unpin","pin":"p1"}
  stdin:  {"cmd":"ax_act","view":3,"id":"e2","op":"set","text":"hi","quiet":true}
                                                    (quiet: nothing focused -- JARVIS's own display)
  stdin:  {"cmd":"pid_click","view":3,"id":"e4","within":{...ghost geometry...}}
                         (a click posted to the app's window, the cursor untouched: backend.ghost_hands.pid_click)
  stdout: {"ok":true,"point":[2100,400],"window_id":3021,"route":"skylight"}
  stdin:  {"cmd":"pid_click","point":[2100,400],"pid":812,"within":{...}}   (at a point: sight's answer)
  stdin:  {"cmd":"point_click","point":[640,400]}        (any screen: to the app whose window is there)
  stdin:  {"cmd":"point_click","point":[640,400],"button":"right","count":1,"modifiers":["cmd"]}
  stdout: {"ok":true,"how":"press"}   (a background app's control, pressed through Accessibility)
  stdout: {"ok":true,"how":"posted","route":"skylight","may_be_ignored":true}   (posted to a background app)
  stdin:  {"cmd":"point_scroll","point":[640,400],"dy":-3}   (lines; negative: toward the end;
                                                              no point: the window in front)
  stdin:  {"cmd":"point_drag","from":[100,200],"to":[300,200]}
  stdin:  {"cmd":"window_layout"}   (the windows on the screen, front to back: taken WITH a picture)
  stdout: {"ok":true,"windows":[{"pid":812,"window_id":4411,"layer":0,"alpha":1.0,"frame":[x,y,w,h]},...]}
  stdin:  {"cmd":"window_privacy","windows":[{"pid":812,"window_id":4411,"browser":true},...],
           "max_elements":2000,"app_budget_s":0.5,"side_by_side":4}
  stdout: {"ok":true,"windows":[{"window_id":4411,"pages":["https://..."],
           "fields":{"state":"unknown","reason":"page_kept_back"}},...]}   (egress_verdict)
  stdin:  {"cmd":"page_read","pid":812,"window_id":4411,"limits":{"max_elements":5000,"budget_s":2.0,
           "settle_ms":250,"max_chars":20000}}   (no window_id: the one a person works in)
  stdout: {"ok":true,"before":{...},"after":{...},"elapsed_ms":640,"fields":{...},
           "pages":[{"address":"https://...","text":["..."]},...]}   (page_reader)
  stdin:  {"cmd":"point_click","point":[640,400],"seen":[...those windows...]}
  stdout: {"ok":false,"refusal":"window_drifted","error":"...","window_id":4411,"pid":812,"was":[...],"now":[...]}
          (the window at the point moved since the picture: also window_off_space, window_gone, window_covered)
  stdin:  {"cmd":"ax_extra","bundle":"com.apple.controlcenter","identifier":"com.apple.menuextra.clock"}
          (a menu-bar extra pressed by its Accessibility identifier: no point, no pointer)
  stdin:  {"cmd":"ax_extra","bundle":"com.apple.controlcenter","list":true}   stdout: {"ok":true,"items":[...]}
  stdin:  {"cmd":"ax_extra","bundle":"com.apple.controlcenter","identifier":"com.apple.menuextra.clock",
           "panel":"com.apple.notificationcenterui","want":"open"}
  stdout: {"ok":true,"how":"already","open":true}   (or "how":"press" once the panel is seen to change;
          a press that changed nothing: {"ok":false,"refusal":"panel_unchanged",...})
  stdin:  {"cmd":"ax_extra","bundle":"com.apple.controlcenter","panel":"com.apple.notificationcenterui","state":true}
  stdin:  {"cmd":"ax_menu","app":"Notes","path":["File","New Note"]}
  stdin:  {"cmd":"ax_menu","app":"Notes","path":["File"],"list":true}
  stdin:  {"cmd":"ax_menu_close","pid":812}   stdout: {"ok":true,"closed":true}
          (the menu open in the app -- ax_view's "menu" -- closed by its own AXCancel)
  stdin:  {"cmd":"ax_front","app":"Notes"}                   (is it in front? bring it)
  stdin:  {"cmd":"ax_place","app":"Notes","frame":[x,y,w,h]} (move its window there)
  stdin:  {"cmd":"ax_surfaces","app":"Notes"}  stdout: {"ok":true,"pid":..,"windows":[..],"front":..}
  stdin:  {"cmd":"ax_window","app":"Notes"}   stdout: {"ok":true,"pid":..,"window":..,"frame":..,"window_id":..}
  stdin:  {"cmd":"cursor"}   stdout: {"ok":true,"x":512,"y":300}
  stdin:  {"cmd":"topmost_window","frames":[[x,y,w,h],...],"exclude_window":4711}
  stdout: {"ok":true,"pid":501,"window_id":3021}   (the frontmost window left on those displays)

A view's ids name its elements until the next view: an act on an older view
is refused, never applied to whatever element now has that id. Every AX call
is bounded (``AXUIElementSetMessagingTimeout`` on this process's system-wide
element) and a view's walk by a time and element budget -- an app that
stops answering costs a bounded wait, and only this process ever waits.

A command may carry "_rid" (the client's request id); its response carries
the same "_rid", so a client whose earlier command timed out never reads
that late answer as this one's. Its own key: "id" is an element's id in
``ax_act`` -- shared, the request number overwrote the element, and every
press the hands sent named an element that was not there (2026-11-13).

Run:  python3 backend/ghost_hands/cgevent_worker.py
"""
from __future__ import annotations

import json
import os
import sys
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

# The repository root, for the shared lookups this process reuses
# (backend.ghost_hands.running_apps, via accessibility_resolver.pid_for_app).
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

# ------------------------------------------------------------------
# Key name → macOS virtual keycode mapping
# ------------------------------------------------------------------
_KEYCODES = {
    "return": 36, "enter": 36,
    "tab": 48,
    "space": 49,
    "delete": 51, "backspace": 51,
    "escape": 53, "esc": 53,
    "command": 55, "cmd": 55,
    "shift": 56,
    "capslock": 57,
    "option": 58, "alt": 58,
    "control": 59, "ctrl": 59,
    "right_shift": 60,
    "right_option": 61,
    "right_control": 62,
    "fn": 63,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118,
    "f5": 96, "f6": 97, "f7": 98, "f8": 100,
    "f9": 101, "f10": 109, "f11": 103, "f12": 111,
    "up": 126, "down": 125, "left": 123, "right": 124,
    "home": 115, "end": 119,
    "pageup": 116, "pagedown": 121,
    "a": 0, "b": 11, "c": 8, "d": 2, "e": 14, "f": 3,
    "g": 5, "h": 4, "i": 34, "j": 38, "k": 40, "l": 37,
    "m": 46, "n": 45, "o": 31, "p": 35, "q": 12, "r": 15,
    "s": 1, "t": 17, "u": 32, "v": 9, "w": 13, "x": 7,
    "y": 16, "z": 6,
    "0": 29, "1": 18, "2": 19, "3": 20, "4": 21,
    "5": 23, "6": 22, "7": 26, "8": 28, "9": 25,
}


#: The key a command's request id travels under (see the module docstring).
REQUEST_ID = "_rid"


def _post(event: Any, pid: Optional[int] = None) -> None:
    """Post *event*: to process *pid* alone (``CGEventPostToPid`` -- the app
    receives it without being activated, and nothing else does), or, with no
    pid, into the HID stream (whatever is in front receives it)."""
    import Quartz
    if pid:
        Quartz.CGEventPostToPid(int(pid), event)
    else:
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)


def _respond(obj: dict) -> None:
    """Write a JSON-line response to stdout and flush."""
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


_MODIFIER_FLAGS = {
    "cmd": "kCGEventFlagMaskCommand", "command": "kCGEventFlagMaskCommand",
    "shift": "kCGEventFlagMaskShift",
    "option": "kCGEventFlagMaskAlternate", "alt": "kCGEventFlagMaskAlternate",
    "control": "kCGEventFlagMaskControl", "ctrl": "kCGEventFlagMaskControl",
    "fn": "kCGEventFlagMaskSecondaryFn",
}


def _do_key(name: str, modifiers: Optional[List[str]] = None, pid: Optional[int] = None) -> dict:
    """Press and release a key by name, with *modifiers* held ("cmd", "shift",
    "option", "control", "fn") -- to process *pid* alone when given."""
    import Quartz

    keycode = _KEYCODES.get(name.lower())
    if keycode is None:
        return {"ok": False, "error": f"Unknown key: {name}"}
    flags = 0
    for mod in modifiers or ():
        attr = _MODIFIER_FLAGS.get(str(mod).strip().lower())
        if attr is None:
            return {"ok": False, "error": f"Unknown modifier: {mod}"}
        flags |= getattr(Quartz, attr)

    for pressed in (True, False):
        event = Quartz.CGEventCreateKeyboardEvent(None, keycode, pressed)
        if flags:
            Quartz.CGEventSetFlags(event, flags)
        _post(event, pid)
        if pressed:
            time.sleep(_num_env("JARVIS_KEY_HOLD_S", 0.02))

    return {"ok": True}


def _keystrokes_to(cmd: Dict[str, Any]) -> Optional[dict]:
    """Keystrokes for ONE window (``window_id`` with ``pid``): they are posted
    to the process and reach its key window -- and in it the control with the
    focus -- so that window is made the app's key window first (through
    Accessibility, the app not activated) and confirmed to hold the keyboard
    (``ax_windows.keyboard_blocker``: no sheet over it, no modal panel or
    other window of the app holding it, the focused control inside it).
    None when they may be sent; else why not, with what holds the keyboard
    (``blocked_by``: its reason, role, subrole and title) -- nothing sent.
    The hands send every keystroke this way, on either screen: keys meant
    for the window they read never land in another (a launch Open panel, a
    second document, the user's own window of the same app)."""
    wid, pid = cmd.get("window_id"), cmd.get("pid")
    if wid is None:
        return None
    if pid is None:
        return {"ok": False, "error": "keystrokes for one window need its process"}
    from backend.ghost_hands.ax_windows import keyboard_blocker, make_keyboard_window

    _bound_ax_calls()
    made = make_keyboard_window(int(pid), int(wid))
    if made is None:
        return {"ok": False, "gone": True, "error": f"window {wid} is no longer open, so nothing was sent"}
    blocker = keyboard_blocker(int(pid), int(wid))
    if blocker is not None and blocker.get("reason") == "window_gone":
        return {"ok": False, "gone": True, "error": f"window {wid} is no longer open, so nothing was sent"}
    if blocker is not None:
        return {"ok": False, "reason": blocker["reason"], "blocked_by": blocker, "error": _blocked_says(blocker)}
    if not made:
        return {"ok": False, "reason": "keyboard_in_another_window",
                "error": "the app kept its keyboard in another of its windows, so nothing was sent"}
    return None


def _blocked_says(blocker: Dict[str, Any]) -> str:
    """A keyboard blocker in words the planner can act on."""
    kind = "/".join(p for p in (blocker.get("role"), blocker.get("subrole")) if p) or "window"
    title = f' "{blocker["title"]}"' if blocker.get("title") else ""
    if blocker.get("reason") == "blocked_by_open_menu":
        items = ", ".join(blocker.get("items") or ()) or "its items unnamed"
        return (f"blocked_by_open_menu: a menu is open in the app ({items}), so every key would go to it and "
                "nothing was sent. Close it first (ax_menu_close), or choose one of its items on purpose.")
    if blocker.get("reason") == "blocked_by_modal_sheet":
        return (f"blocked_by_modal_sheet: a {kind}{title} holds the app's keyboard, so nothing was sent. "
                "Deal with it through its own controls (or close it) first.")
    return (f"keyboard_in_another_window: the app's keyboard is in another of its windows ({kind}{title}), "
            "so nothing was sent")


def _do_type_unicode(text: str, pid: Optional[int] = None) -> dict:
    """Type *text* as keyboard events carrying the characters themselves
    (CGEventKeyboardSetUnicodeString), in chunks -- the user's clipboard is
    never touched; to process *pid* alone when given."""
    import Quartz

    chunk = int(os.environ.get("JARVIS_TYPE_CHUNK_CHARS", "20") or 20)
    for start in range(0, len(text), max(chunk, 1)):
        part = text[start:start + max(chunk, 1)]
        for pressed in (True, False):
            event = Quartz.CGEventCreateKeyboardEvent(None, 0, pressed)
            Quartz.CGEventKeyboardSetUnicodeString(event, len(part), part)
            _post(event, pid)
        time.sleep(_num_env("JARVIS_TYPE_CHUNK_PAUSE_S", 0.01))
    return {"ok": True}


#: How text is written into a control. The SAME three meanings wherever text
#: is written -- a field by its id (``ax_act`` set) or the control with the
#: cursor (``enter_text``), through Accessibility or as keystrokes:
#: ``insert_at_cursor`` -- at the caret, over whatever is selected, the rest
#: kept; ``append`` -- after everything the control holds; ``replace_all`` --
#: in place of everything it holds.
INSERT, APPEND, REPLACE_ALL = "insert_at_cursor", "append", "replace_all"
TEXT_MODES = (INSERT, APPEND, REPLACE_ALL)


def _select(AS: Any, node: Any, location: int, length: int) -> bool:
    """Put *node*'s selection at ``(location, length)`` and CONFIRM it by
    reading it back: True only when the control says it is there."""
    try:
        wanted = AS.AXValueCreate(AS.kAXValueCFRangeType, (int(location), int(length)))
        if wanted is None or AS.AXUIElementSetAttributeValue(node, "AXSelectedTextRange", wanted) != 0:
            return False
        now = _text_cursor(AS, node)
        return now is not None and (now[0], now[1]) == (int(location), int(length))
    except Exception:  # noqa: BLE001 -- not confirmed is not done
        return False


def _write_text(AS: Any, node: Any, text: str, mode: str) -> dict:
    """Write *text* into *node* by *mode* through Accessibility alone.
    ``{"ok": True, "how": ...}``; ``{"ok": False, "needs_keys": True}`` when
    the control cannot be written that way here but its selection HAS been
    put where keystrokes would do exactly the same (the caller may type);
    ``{"ok": False, "error": ...}`` when it cannot be done as asked -- never
    done some other way instead."""
    if mode not in TEXT_MODES:
        return {"ok": False, "error": f"unknown way to write text {mode!r}: one of {', '.join(TEXT_MODES)}"}
    try:
        held = AS.AXUIElementCopyAttributeValue(node, "AXValue", None)
        whole = str(held[1]) if not held[0] and isinstance(held[1], str) else None
        err, at_cursor = AS.AXUIElementIsAttributeSettable(node, "AXSelectedText", None)
        at_cursor = bool(not err and at_cursor)
        if mode == REPLACE_ALL:
            if AS.AXUIElementSetAttributeValue(node, "AXValue", text) == 0:
                return {"ok": True, "how": "ax"}
            if whole is not None and _select(AS, node, 0, len(whole)):
                return {"ok": False, "needs_keys": True}           # all of it is selected: typing replaces it
            return {"ok": False, "error": "its text cannot be replaced as a whole here"}
        if mode == APPEND:
            if whole is not None and _select(AS, node, len(whole), 0):
                if at_cursor and AS.AXUIElementSetAttributeValue(node, "AXSelectedText", text) == 0:
                    return {"ok": True, "how": "ax"}
                return {"ok": False, "needs_keys": True}           # the caret is at the end: typing appends
            if whole is not None and AS.AXUIElementSetAttributeValue(node, "AXValue", whole + text) == 0:
                return {"ok": True, "how": "ax"}                   # all it held, read here in full, and the text
            return {"ok": False, "error": "the cursor could not be put at the end of its text, so nothing "
                                          "was added"}
        if at_cursor and AS.AXUIElementSetAttributeValue(node, "AXSelectedText", text) == 0:
            return {"ok": True, "how": "ax"}
        return {"ok": False, "needs_keys": True}                   # at the caret: that is where keystrokes go
    except Exception as exc:  # noqa: BLE001 -- not written, said
        return {"ok": False, "error": f"its text could not be written ({type(exc).__name__})"}


def _do_enter_text(cmd: Dict[str, Any]) -> dict:
    """Enter text into the control with the cursor -- THE way text is written
    for anyone who has no field id (``app_hands`` writes a field by its id
    with ax_act set). Never through the clipboard: the user's clipboard is
    theirs. ``mode`` (default ``insert_at_cursor``): see :data:`TEXT_MODES`.

    1. Refused while the screen is locked (or that cannot be told), as every
       posted action is: an event reaches an app behind the lock screen.
    2. The focused control (of *pid* when given, else of the front app)
       through Accessibility (:func:`_write_text`); refused when it is a
       password field.
    3. Keyboard events carrying the characters themselves
       (``_do_type_unicode``), to *pid* alone when given -- ONLY where they
       mean the same as the mode asked for: at the caret, or once the
       control's own selection was put (and read back) at the end or over
       everything. ``append`` and ``replace_all`` are refused rather than
       typed wherever the cursor happens to be."""
    text = str(cmd.get("text") or "")
    mode = str(cmd.get("mode") or INSERT)
    if mode not in TEXT_MODES:
        return {"ok": False, "error": f"unknown way to write text {mode!r}: one of {', '.join(TEXT_MODES)}"}
    if not text and mode != REPLACE_ALL:
        return {"ok": True, "how": "nothing"}              # nothing to add; replace_all with nothing empties it
    refused = _locked_refusal("typed")
    if refused:
        return refused
    pid = cmd.get("pid")
    typed_here = mode == INSERT
    try:
        AS = _ax()
        _bound_ax_calls()
        owner = AS.AXUIElementCreateApplication(int(pid)) if pid else AS.AXUIElementCreateSystemWide()
        err, focused = AS.AXUIElementCopyAttributeValue(owner, "AXFocusedUIElement", None)
        if not err and focused is not None:
            info = _attrs(focused, ("AXRole", "AXSubrole"))
            if info.get("AXSubrole") == _SECURE_SUBROLE:
                return {"ok": False, "error": "that is a password field: JARVIS never types into one"}
            wrote = _write_text(AS, focused, text, mode)
            if wrote.get("ok"):
                return wrote
            if not wrote.get("needs_keys"):
                return wrote
            typed_here = True
    except Exception:  # noqa: BLE001 -- no Accessibility answer: the keyboard path below, for an insertion
        pass
    if not typed_here:
        return {"ok": False, "error": f"no control with the cursor could be read, so the text was not "
                                      f"written ({mode} cannot be typed blind)"}
    if not text:
        return {"ok": False, "error": "its text could not be emptied through Accessibility"}
    return {**_do_type_unicode(text, int(pid) if pid else None), "how": "keys"}


# ------------------------------------------------------------------
# The application's own controls (Accessibility)
# ------------------------------------------------------------------

#: Actions that ARE a press of an element (what the model is told "press" does).
#: Never AXShowMenu: that opens the element's context menu, a different act
#: -- live 2026-11-27 (L7), "press" on a Notes list row (which offers
#: AXShowMenu and no AXPress) opened its menu, and the keys after it landed
#: in the menu, one item from Delete. A row is chosen by selecting it.
_PRESS_ACTIONS = ("AXPress", "AXConfirm", "AXPick")
_ATTRS = ("AXRole", "AXSubrole", "AXRoleDescription", "AXTitle", "AXDescription", "AXValue",
          "AXPlaceholderValue", "AXHelp", "AXEnabled", "AXFocused", "AXChildren",
          "AXVisibleRows", "AXVisibleChildren")
#: Roles that mean the window is still at work.
_BUSY_ROLES = ("AXBusyIndicator", "AXProgressIndicator")
#: Roles whose value is text worth showing even though nothing can be done to it.
_TEXT_ROLES = ("AXStaticText", "AXHeading")
#: Roles whose text can be written (each settable check is a round trip to the
#: app: asked only where an answer can be yes).
_EDITABLE_ROLES = ("AXTextField", "AXTextArea", "AXComboBox", "AXSearchField")
#: Roles that CONTAIN controls: a named one is the context of what is inside
#: it (the same "Delete" in a sidebar and in a toolbar are two controls).
_CONTAINER_ROLES = ("AXGroup", "AXToolbar", "AXScrollArea", "AXSplitGroup", "AXTabGroup", "AXOutline",
                    "AXTable", "AXList", "AXSheet", "AXDrawer", "AXPopover", "AXMenu", "AXBrowser")
#: A password field (its value is never shown, and nothing is ever written into it).
_SECURE_SUBROLE = "AXSecureTextField"
#: Roles that are chosen by selecting them.
_SELECTABLE_ROLES = ("AXRow", "AXOutlineRow", "AXCell", "AXTab", "AXRadioButton")

_LIST_ATTRS = ("AXChildren", "AXVisibleRows", "AXVisibleChildren")

_VIEW: Dict[str, Any] = {"view": 0, "pid": None, "refs": {}}
#: Fields kept across views (``ax_pin``): a field JARVIS typed a secret into is
#: found again wherever it has moved, to be masked in what is sent away.
_PINS: Dict[str, Any] = {}

def _num_env(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


def _ax():
    import ApplicationServices as AS
    return AS


def _bound_ax_calls() -> None:
    """Every AX request THIS process makes waits at most
    ``JARVIS_AX_MESSAGING_TIMEOUT_S`` for the app to answer."""
    AS = _ax()
    AS.AXUIElementSetMessagingTimeout(AS.AXUIElementCreateSystemWide(),
                                      _num_env("JARVIS_AX_MESSAGING_TIMEOUT_S", 1.5))


def _plain(value: Any) -> Any:
    """An attribute value as JSON-able data; an AX error value is None."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        return str(value)
    return None


def _attrs(element: Any, names: Sequence[str]) -> Dict[str, Any]:
    """*names* of *element* in ONE request (missing ones: None)."""
    AS = _ax()
    err, values = AS.AXUIElementCopyMultipleAttributeValues(element, list(names), 0, None)
    if err or values is None:
        return {}
    out = {}
    for name, value in zip(names, values):
        out[name] = list(value) if name in _LIST_ATTRS and value is not None and not _plain(value) \
            and hasattr(value, "__iter__") else _plain(value)
    return out


def _frame_of(AS: Any, node: Any) -> Optional[List[int]]:
    """``[x, y, width, height]`` of *node* in global points, or None when it cannot be read."""
    try:
        err, position = AS.AXUIElementCopyAttributeValue(node, "AXPosition", None)
        err2, size = AS.AXUIElementCopyAttributeValue(node, "AXSize", None)
        if err or err2 or position is None or size is None:
            return None
        ok, point = AS.AXValueGetValue(position, AS.kAXValueCGPointType, None)
        ok2, extent = AS.AXValueGetValue(size, AS.kAXValueCGSizeType, None)
        if not ok or not ok2:
            return None
        return [int(point.x), int(point.y), int(extent.width), int(extent.height)]
    except Exception:  # noqa: BLE001 -- unreadable: no frame
        return None


def _resolve_pid(cmd: Dict[str, Any]) -> Optional[int]:
    if cmd.get("pid"):
        return int(cmd["pid"])
    from backend.neural_mesh.agents.accessibility_resolver import pid_for_app
    return pid_for_app(str(cmd.get("app") or ""))


def _window(app_element: Any) -> Any:
    """The app's window a person works in (``ax_windows.window_of``: never a
    hidden helper window the app calls focused) -- the one the desktop
    watcher reports, too."""
    from backend.ghost_hands.ax_windows import window_of
    return window_of(app_element)


def _text_cursor(AS: Any, node: Any) -> Optional[Tuple[int, int, Optional[int]]]:
    """Where the cursor is in a text control: ``(position, selected, characters)``
    -- or None when the control does not say. Read for the control with the
    focus only: it is what a key press moves and what typing lengthens,
    wherever in a long text that happens (the control's value, as the view
    shows it, is its first 200 characters)."""
    try:
        err, held = AS.AXUIElementCopyAttributeValue(node, "AXSelectedTextRange", None)
        if err or held is None:
            return None
        ok, span = AS.AXValueGetValue(held, AS.kAXValueCFRangeType, None)
        if not ok:
            return None
        err, count = AS.AXUIElementCopyAttributeValue(node, "AXNumberOfCharacters", None)
        return int(span.location), int(span.length), (int(count) if not err and count is not None else None)
    except Exception:  # noqa: BLE001 -- not said: nothing is added
        return None


#: A window the user is being asked something in.
_DIALOG_SUBROLES = ("AXDialog", "AXSystemDialog")


def _do_ax_view(cmd: Dict[str, Any]) -> dict:
    """The front window's controls: each with an id for ``ax_act``."""
    AS = _ax()
    if not AS.AXIsProcessTrusted():
        return {"ok": False, "error": "Accessibility permission is not granted to JARVIS"}
    pid = _resolve_pid(cmd)
    if pid is None:
        return {"ok": False, "error": f"{cmd.get('app') or 'that app'} is not running"}
    _bound_ax_calls()
    app_element = AS.AXUIElementCreateApplication(pid)
    if os.environ.get("JARVIS_AX_WEB_CONTENT", "true").strip().lower() not in ("0", "false", "no"):
        # Chromium and Electron apps build their pages' accessibility tree only
        # for a client that asks for it: without this, a Chrome window is its
        # tab strip and nothing of the page. An app that does not know the
        # attribute ignores it.
        AS.AXUIElementSetAttributeValue(app_element, "AXManualAccessibility", True)
    if cmd.get("window_id") is not None:
        # Bound to ONE window (JARVIS's own, in a background task): that one,
        # never another of the app's windows -- the user's -- in its place.
        from backend.ghost_hands.ax_windows import window_by_id
        window = window_by_id(pid, cmd.get("window_id"), strict=True)
        if window is None:
            return {"ok": False, "gone": True, "error": f"window {cmd.get('window_id')} is no longer open"}
    else:
        window = _window(app_element)
    if window is None:
        return {"ok": False, "error": "it has no window to work in"}
    limit = int(_num_env("JARVIS_AX_VIEW_MAX_ELEMENTS", 300))
    depth_limit = int(_num_env("JARVIS_AX_VIEW_MAX_DEPTH", 25))
    deadline = time.monotonic() + _num_env("JARVIS_AX_VIEW_BUDGET_S", 4.0)
    refs: Dict[str, Any] = {}
    elements: List[Dict[str, Any]] = []
    about = _attrs(window, ("AXTitle", "AXSubrole")) or {}
    title = about.get("AXTitle") or ""
    #: A dialog, or a window with a sheet on it: something is being asked.
    dialog = about.get("AXSubrole") in _DIALOG_SUBROLES
    truncated = False
    # Breadth first: a window's toolbar, fields and buttons sit near the top of
    # its tree, a long list's rows deep in it -- depth first, one Finder list
    # took the whole element budget before the toolbar was reached.
    from collections import deque
    queue = deque([(window, 0, "", False)])
    url = ""
    # Whether the window says it is still at work (a spinner, a progress bar,
    # a page loading): the vision loop waits once on it before calling a
    # screen that has not changed "stuck" (backend/vision/loop_state.py).
    busy = False
    while queue:
        if len(elements) >= limit or time.monotonic() > deadline:
            truncated = True
            break
        node, depth, context, in_page = queue.popleft()
        info = _attrs(node, _ATTRS)
        if not info:
            continue
        role = info.get("AXRole") or ""
        if role == "AXSheet":
            dialog = True
        if role in _BUSY_ROLES:
            busy = True
        if role == "AXWebArea" and not busy:
            busy = bool((_attrs(node, ("AXElementBusy",)) or {}).get("AXElementBusy"))
        if not url and role == "AXWebArea":
            # The page's address, where the app exposes it (an NSURL: read on its own).
            try:
                err, page = AS.AXUIElementCopyAttributeValue(node, "AXURL", None)
                url = str(page.absoluteString()) if not err and page is not None else ""
            except Exception:  # noqa: BLE001 -- unreadable: no address
                url = ""
        err, actions = AS.AXUIElementCopyActionNames(node, None)
        can = []
        if not err and actions and any(a in _PRESS_ACTIONS for a in actions):
            can.append("press")
        if role in _EDITABLE_ROLES:
            err, settable = AS.AXUIElementIsAttributeSettable(node, "AXValue", None)
            if not err and settable:
                can.append("set")
        if role in _SELECTABLE_ROLES:
            err, selectable = AS.AXUIElementIsAttributeSettable(node, "AXSelected", None)
            if not err and selectable:
                can.append("select")
        label = next((str(info[k]) for k in ("AXTitle", "AXDescription", "AXPlaceholderValue", "AXHelp")
                      if info.get(k)), "")
        value = info.get("AXValue")
        shown = can or (role in _TEXT_ROLES and value not in (None, ""))
        # Only what a reader can tell apart: a control with neither a name nor
        # a value is one nobody can ask for -- except a field text can be
        # written into, and whatever has the focus: an empty, unnamed editor
        # (a new note's body in Notes) is still THE place to write, told apart
        # by its kind. Dropped, the hands saw no field to type into and kept
        # pressing "New Note" (2026-11-13 23:08, "make a note saying call mom").
        named = bool(label) or value not in (None, "")
        if shown and (named or "set" in can or info.get("AXFocused")):
            eid = f"e{len(elements) + 1}"
            refs[eid] = node
            # ``role``: the system's constant (AXButton), beside the kind a
            # person reads (a role description is the app's own words). A type
            # into what has the cursor is checked against it, a field's exact
            # kind is told by it, and a structure-only record names a control
            # by it (core.hands_ledger).
            entry = {"id": eid, "kind": info.get("AXRoleDescription") or role.replace("AX", "").lower(),
                     "role": role, "label": label[:120], "can": can}
            if value not in (None, "") and not isinstance(value, bool):
                entry["value"] = str(value)[:200]
                if len(str(value)) > 200:
                    entry["clipped"] = True              # there is more of it than is shown
            if info.get("AXEnabled") is False:
                entry["enabled"] = False
            if info.get("AXFocused"):
                entry["focused"] = True
                cursor = _text_cursor(AS, node) if role in _EDITABLE_ROLES else None
                if cursor is not None:
                    entry["caret"], entry["selected"] = cursor[0], cursor[1]
                    if cursor[2] is not None:
                        entry["chars"] = cursor[2]
            if info.get("AXSubrole") == _SECURE_SUBROLE:
                entry["secure"] = True
                for said in ("value", "caret", "selected", "chars", "clipped"):     # not its text, nor how long it is
                    entry.pop(said, None)
            if "set" in can:
                # A field text is written into: its exact kind (a search field,
                # an address bar is a text field in a toolbar), where it is, and
                # whether it is part of the page shown (inside a web area) or of
                # the app around it -- a browser's address bar never is.
                if in_page:
                    entry["in_page"] = True
                if info.get("AXSubrole"):
                    entry["subrole"] = str(info.get("AXSubrole"))
                where = _frame_of(AS, node)
                if where is not None:
                    entry["frame"] = where
            if "set" in can and not info.get("AXFocused") and entry.get("value"):
                # Text that can be written but never take the cursor is shown,
                # not entered: Messages' sent and received bubbles
                # (CKBalloonTextView) are settable text areas whose AXFocused
                # cannot be set; its compose field's can (measured 2026-11-18).
                # Only text already there: an empty editor is a place to start
                # writing (Notes' new-note body, 2026-11-13).
                err, focusable = AS.AXUIElementIsAttributeSettable(node, "AXFocused", None)
                if not err and not focusable:
                    entry["no_cursor"] = True
            if context:
                entry["context"] = context
            elements.append(entry)
        if depth < depth_limit:
            # What is on screen: a list's visible rows, not its 1,233 items.
            children = info.get("AXVisibleRows") or info.get("AXVisibleChildren") or info.get("AXChildren") or []
            inner = label[:80] if label and role in _CONTAINER_ROLES else context
            below = in_page or role == "AXWebArea"
            queue.extend((child, depth + 1, inner, below) for child in children)
    _VIEW.update(view=_VIEW["view"] + 1, pid=pid, refs=refs)
    try:
        from backend.ghost_hands.ax_windows import describe_window
        window_id = describe_window(pid, window).get("window_id")
    except Exception:  # noqa: BLE001 -- unknown: a confirmation bound to it cannot match
        window_id = None
    try:
        from backend.ghost_hands.running_apps import frontmost
        ahead = frontmost()
        front: Optional[bool] = ahead is not None and int(ahead.processIdentifier()) == int(pid)
    except Exception:  # noqa: BLE001 -- not told
        front = None
    try:
        # A menu open in the app (not in the window: a context menu is the
        # application's own child) -- what the hands must know before keys.
        from backend.ghost_hands.ax_windows import open_menu
        menu = open_menu(pid)
    except Exception:  # noqa: BLE001 -- unreadable: not said to be open
        menu = None
    return {"ok": True, "view": _VIEW["view"], "pid": pid, "app": cmd.get("app") or "",
            "window": str(title), "window_id": window_id, "url": url, "elements": elements,
            "truncated": truncated, "busy": busy, "dialog": bool(dialog),
            **({"menu": menu} if menu is not None else {}),
            **({"front": front} if front is not None else {})}


def _do_ax_menu_close(cmd: Dict[str, Any]) -> dict:
    """Close the menu open in the app (``ax_windows.close_menu``: its own
    AXCancel, no key, no pointer, no item chosen), seen gone."""
    pid = _resolve_pid(cmd)
    if pid is None:
        return {"ok": False, "error": f"{cmd.get('app') or 'that app'} is not running"}
    _bound_ax_calls()
    from backend.ghost_hands.ax_windows import close_menu
    closed = close_menu(int(pid))
    if closed["closed"]:
        return {"ok": True, "closed": True}
    says = {"no_menu": "no menu is open in it", "cancel_refused": "the menu refused to close",
            "still_open": "the menu was still open after it was told to close"}
    return {"ok": closed["reason"] == "no_menu", "closed": False, "reason": closed["reason"],
            "error": says.get(closed["reason"], closed["reason"])}


def _do_ax_pin(cmd: Dict[str, Any]) -> dict:
    """Keep a field of the CURRENT view, to be found again later wherever it is."""
    if cmd.get("view") != _VIEW["view"] or cmd.get("id") not in _VIEW["refs"]:
        return {"ok": False, "error": "that control is not in the current view"}
    pin = f"p{len(_PINS) + 1}"
    _PINS[pin] = (_VIEW["refs"][cmd["id"]], _VIEW["pid"])
    return {"ok": True, "pin": pin}


def _do_ax_pinned(cmd: Dict[str, Any]) -> dict:
    """Where a kept field is now: its frame and its window, or gone."""
    from backend.ghost_hands.ax_windows import _attr, describe_window, frame
    held = _PINS.get(str(cmd.get("pin") or ""))
    if held is None:
        return {"ok": False, "gone": True, "error": "no such pin"}
    node, pid = held
    if _attr(node, "AXRole") is None:
        return {"ok": False, "gone": True, "error": "the field is no longer there"}
    where = frame(node)
    window = _attr(node, "AXWindow")
    if where is None or window is None:
        # Not gone: there, but where cannot be told -- a mask cannot be drawn for it.
        return {"ok": False, "error": "the field's place cannot be read"}
    described = describe_window(pid, window)
    # Whether it still holds anything (its length only, never what): an
    # emptied field shows no secret, and is released (tainted_fields).
    value = _attr(node, "AXValue")
    return {"ok": True, "frame": where, "pid": pid, "window_id": described.get("window_id"),
            "window_frame": described.get("frame"), "empty": isinstance(value, str) and len(value) == 0}


def _do_ax_unpin(cmd: Dict[str, Any]) -> dict:
    _PINS.pop(str(cmd.get("pin") or ""), None)
    return {"ok": True}


def _do_ax_act(cmd: Dict[str, Any]) -> dict:
    """Act on an element of the CURRENT view."""
    AS = _ax()
    if int(cmd.get("view") or -1) != _VIEW["view"]:
        return {"ok": False, "error": "that view is out of date: look again"}
    element = _VIEW["refs"].get(str(cmd.get("id") or ""))
    if element is None:
        return {"ok": False, "error": f"there is no element {cmd.get('id')!r} in this view"}
    _bound_ax_calls()
    op = cmd.get("op")
    quiet = bool(cmd.get("quiet"))
    if op in ("set", "focus") and (_attrs(element, ("AXSubrole",)) or {}).get("AXSubrole") == _SECURE_SUBROLE:
        return {"ok": False, "error": "that is a password field: JARVIS never writes into one"}
    if op == "press":
        err, actions = AS.AXUIElementCopyActionNames(element, None)
        action = next((a for a in _PRESS_ACTIONS if actions and a in actions), None)
        if action is None:
            return {"ok": False, "error": "it cannot be pressed"}
        err = AS.AXUIElementPerformAction(element, action)
    elif op == "set":
        if not quiet:
            AS.AXUIElementSetAttributeValue(element, "AXFocused", True)
        wrote = _write_text(AS, element, str(cmd.get("text") or ""), str(cmd.get("mode") or REPLACE_ALL))
        if wrote.get("ok") or not wrote.get("needs_keys"):
            return wrote
        # Its selection is where the text belongs and it has the cursor:
        # keystrokes now write exactly what was asked -- but only into a
        # control that really took the focus (never on JARVIS's own display,
        # where nothing is focused).
        if quiet or not (_attrs(element, ("AXFocused",)) or {}).get("AXFocused"):
            return {"ok": False, "error": "it could not be written through Accessibility, and it does not "
                                          "have the cursor to be typed into"}
        refused = _locked_refusal("typed")
        if refused:
            return refused
        return {**_do_type_unicode(str(cmd.get("text") or ""), None), "how": "keys"}
    elif op == "focus":
        if quiet:
            return {"ok": False, "error": "nothing is focused on JARVIS's own display"}
        err = AS.AXUIElementSetAttributeValue(element, "AXFocused", True)
    elif op == "select":
        err = AS.AXUIElementSetAttributeValue(element, "AXSelected", True)
    else:
        return {"ok": False, "error": f"unknown op {op!r}"}
    return {"ok": True} if not err else {"ok": False, "error": f"the app refused it (AX error {err})"}


#: A scroll area's own actions, by direction (what its scroll bar's page
#: arrows do): no pointer, no wheel event, nothing the user's cursor is part of.
_SCROLL_ACTIONS = {"down": "AXScrollDownByPage", "up": "AXScrollUpByPage"}


def _scroll_area(AS: Any, node: Any, limit: int = 40) -> Any:
    """The scroll area *node* is in (itself included), or None."""
    from backend.ghost_hands.ax_windows import _attr
    for _ in range(limit):
        if node is None:
            return None
        if _attr(node, "AXRole") == "AXScrollArea":
            return node
        node = _attr(node, "AXParent")
    return None


def _first_scroll_area(AS: Any, window: Any, limit: int = 400) -> Any:
    """The first scroll area in *window*, breadth first (its main content
    comes before what is nested in it), or None."""
    from collections import deque
    from backend.ghost_hands.ax_windows import _attr
    queue, seen = deque([window]), 0
    while queue and seen < limit:
        node = queue.popleft()
        seen += 1
        if _attr(node, "AXRole") == "AXScrollArea":
            return node
        queue.extend(_attr(node, "AXChildren") or ())
    return None


def _do_ax_scroll(cmd: Dict[str, Any]) -> dict:
    """Bring more of a list or page into the window: one page ``up`` or
    ``down`` of the scroll area the control ``id`` is in (of the CURRENT
    view), else of the window's first one -- by that area's own
    Accessibility action. ``{"ok": False}`` when nothing there scrolls that
    way: said, never done with the pointer instead."""
    AS = _ax()
    action = _SCROLL_ACTIONS.get(str(cmd.get("direction") or ""))
    if action is None:
        return {"ok": False, "error": f"scroll needs a direction: {' or '.join(_SCROLL_ACTIONS)}"}
    _bound_ax_calls()
    if cmd.get("id"):
        if int(cmd.get("view") or -1) != _VIEW["view"]:
            return {"ok": False, "error": "that view is out of date: look again"}
        node = _VIEW["refs"].get(str(cmd.get("id")))
        if node is None:
            return {"ok": False, "error": f"there is no element {cmd.get('id')!r} in this view"}
        area = _scroll_area(AS, node)
    else:
        pid = _resolve_pid(cmd)
        if pid is None:
            return {"ok": False, "error": f"{cmd.get('app') or 'that app'} is not running"}
        app_element = AS.AXUIElementCreateApplication(pid)
        if cmd.get("window_id") is not None:
            from backend.ghost_hands.ax_windows import window_by_id
            window = window_by_id(pid, cmd.get("window_id"), strict=True)
        else:
            window = _window(app_element)
        area = _first_scroll_area(AS, window) if window is not None else None
    if area is None:
        return {"ok": False, "error": "nothing there scrolls"}
    err, actions = AS.AXUIElementCopyActionNames(area, None)
    if err or not actions or action not in actions:
        return {"ok": False, "error": "it cannot be scrolled through Accessibility"}
    err = AS.AXUIElementPerformAction(area, action)
    return {"ok": True} if not err else {"ok": False, "error": f"the app refused it (AX error {err})"}


def _extras(bundle: str) -> List[tuple]:
    """The menu-bar extras of the running app(s) *bundle* names (Control
    Center has no window, only these): ``(identifier, description,
    element)`` for each item of its ``AXExtrasMenuBar``."""
    from AppKit import NSRunningApplication

    AS = _ax()
    found: List[tuple] = []
    for app in NSRunningApplication.runningApplicationsWithBundleIdentifier_(bundle) or []:
        root = AS.AXUIElementCreateApplication(int(app.processIdentifier()))
        err, bar = AS.AXUIElementCopyAttributeValue(root, "AXExtrasMenuBar", None)
        if err or bar is None:
            continue
        err, items = AS.AXUIElementCopyAttributeValue(bar, "AXChildren", None)
        for item in (items or []) if not err else []:
            said = _attrs(item, ("AXIdentifier", "AXDescription"))
            found.append((str(said.get("AXIdentifier") or ""), str(said.get("AXDescription") or ""), item))
    return found


def _bundle_pids(bundle: str) -> List[int]:
    from AppKit import NSRunningApplication

    return [int(app.processIdentifier())
            for app in NSRunningApplication.runningApplicationsWithBundleIdentifier_(bundle) or []]


def _box(value: Any) -> Optional[tuple]:
    """An AXValue rect / point / size as plain numbers, or None."""
    AS = _ax()
    for kind, fields in ((AS.kAXValueCGRectType, ("origin.x", "origin.y", "size.width", "size.height")),):
        try:
            ok, rect = AS.AXValueGetValue(value, kind, None)
        except Exception:  # noqa: BLE001
            return None
        if ok:
            return (round(rect.origin.x), round(rect.origin.y), round(rect.size.width), round(rect.size.height))
    return None


def _panels(bundle: str) -> List[Any]:
    """The system panels of the app *bundle* names that are SHOWING: its
    Accessibility windows with the subrole ``AXSystemDialog`` (Notification
    Center, Control Center -- measured 2026-11-21) that the window server
    also has on screen, at the same place. The app's process runs whether a
    panel shows or not, so the process is never the evidence; neither is an
    Accessibility window alone. Not localized: a subrole and a frame, never
    a title."""
    import Quartz

    AS = _ax()
    shown = set()
    pids = _bundle_pids(bundle)
    for info in Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID) or []:
        if int(info.get("kCGWindowOwnerPID", -1)) in pids and float(info.get("kCGWindowAlpha", 1)) > 0:
            b = info.get("kCGWindowBounds") or {}
            shown.add((int(info["kCGWindowOwnerPID"]),) + tuple(round(float(b.get(k, 0))) for k in ("X", "Y", "Width", "Height")))
    found = []
    for pid in pids:
        err, windows = AS.AXUIElementCopyAttributeValue(AS.AXUIElementCreateApplication(pid), "AXWindows", None)
        for window in (windows or []) if not err else []:
            said = _attrs(window, ("AXSubrole",))
            if said.get("AXSubrole") != "AXSystemDialog":
                continue
            err, frame = AS.AXUIElementCopyAttributeValue(window, "AXFrame", None)
            box = _box(frame) if not err and frame is not None else None
            if box is not None and (pid,) + box in shown:
                found.append(window)
    return found


def _panel_settles(bundle: str, want: bool) -> bool:
    """Waited on the evidence -- the panel shown, or gone -- for at most
    ``JARVIS_PANEL_SETTLE_S``: a panel animates in and out."""
    from backend.core.adaptive_poll import until_sync

    return bool(until_sync(lambda: bool(_panels(bundle)) == want, budget_s=_num_env("JARVIS_PANEL_SETTLE_S", 3.0),
                           first_pause_s=0.03, max_pause_s=0.25))


def _do_ax_extra(cmd: Dict[str, Any]) -> dict:
    """A menu-bar extra -- the clock, Control Center, Wi-Fi: items of an app
    with no window -- pressed through Accessibility, found by its
    ``AXIdentifier`` (measured 2026-11-21, macOS 26.6.2: Control Center's
    are ``com.apple.menuextra.clock``, ``.controlcenter``, ``.wifi`` ...,
    each offering ``AXPress``). The identifier is not a position and not a
    word in the user's language: nothing is read off the screen, so nothing
    can be stale, and the pointer has no part in it. With "list": the items
    there are (read-only). Refused while the screen is locked, as every act
    on the desktop is.

    With "want" ("open" / "closed"): the item opens a panel -- of *panel*,
    the app that draws it (Notification Center's is not Control Center's)
    -- and what is wanted is that panel's STATE, not a press. A press is a
    toggle whose outcome is not given (measured 2026-11-21: with
    Notification Center already open, one press left it open and the next
    closed it; from inside Control Center's Screen Mirroring list, a press
    goes back to the main panel and a second closes it). So the panel is
    read first and nothing is pressed when it is already so; after a press
    the panel is watched until it is as wanted, and a press it absorbed is
    followed by another, up to ``JARVIS_PANEL_PRESS_ATTEMPTS`` -- each one
    judged by the panel itself. With "state": the panel read, nothing
    pressed."""
    bundle, identifier = str(cmd.get("bundle") or "").strip(), str(cmd.get("identifier") or "").strip()
    listing, panel = bool(cmd.get("list")), str(cmd.get("panel") or cmd.get("bundle") or "").strip()
    want = {"open": True, "closed": False}.get(str(cmd.get("want") or "").strip().lower())
    if cmd.get("want") is not None and want is None:
        return {"ok": False, "error": f"{cmd.get('want')!r} is not open or closed, so nothing was pressed"}
    if cmd.get("state"):
        refused = _locked_refusal("read")
        if refused:
            return refused
        try:
            _bound_ax_calls()
            return {"ok": True, "open": bool(_panels(panel))}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"the panel could not be read ({exc})"}
    if not bundle or not (identifier or listing):
        return {"ok": False, "error": "which menu-bar item (bundle, identifier) was not given, so nothing was pressed"}
    if not listing:
        refused = _locked_refusal("pressed")
        if refused:
            return refused
    if want is not None:
        return _extra_to_state(bundle, identifier, panel, want)
    try:
        _bound_ax_calls()
        extras = _extras(bundle)
    except Exception as exc:  # noqa: BLE001 -- said back
        return {"ok": False, "error": f"the menu bar could not be read ({exc}), so nothing was pressed"}
    if listing:
        return {"ok": True, "items": [{"identifier": i, "description": d} for i, d, _ in extras]}
    for found, _described, element in extras:
        if found == identifier:
            if _pressed(element):
                return {"ok": True, "how": "press", "identifier": identifier}
            return {"ok": False, "error": f"the menu-bar item {identifier} does not take a press now, so nothing "
                                          f"was pressed"}
    return {"ok": False, "error": f"there is no menu-bar item {identifier} in {bundle} (it is not running, or "
                                  f"the item is not in the menu bar), so nothing was pressed"}


def _extra_to_state(bundle: str, identifier: str, panel: str, want: bool) -> dict:
    """The menu-bar item *identifier* pressed until *panel*'s panel is open
    (*want*) or closed -- or not at all, when it already is
    (``_do_ax_extra``). NEVER raises."""
    said = "open" if want else "closed"
    try:
        _bound_ax_calls()
        if bool(_panels(panel)) == want:
            return {"ok": True, "how": "already", "open": want}
        attempts = int(_num_env("JARVIS_PANEL_PRESS_ATTEMPTS", 2))
        for pressed in range(1, max(1, attempts) + 1):
            item = next((element for found, _d, element in _extras(bundle) if found == identifier), None)
            if item is None:
                return {"ok": False, "error": f"there is no menu-bar item {identifier} in {bundle}, so nothing was pressed"}
            if not _pressed(item):
                return {"ok": False, "error": f"the menu-bar item {identifier} does not take a press now"}
            if _panel_settles(panel, want):
                return {"ok": True, "how": "press", "open": want, "presses": pressed}
        return {"ok": False, "refusal": "panel_unchanged", "open": bool(_panels(panel)),
                "error": f"the panel is not {said} after {attempts} press{'es' if attempts != 1 else ''}, each "
                         f"watched for it"}
    except Exception as exc:  # noqa: BLE001 -- said back
        return {"ok": False, "error": f"the panel could not be read or pressed ({exc})"}


def _do_ax_surfaces(cmd: Dict[str, Any]) -> dict:
    """The app's windows, the one holding its keyboard, their tabs, documents
    and sheets (``ax_windows.surfaces``). Read only."""
    from backend.ghost_hands.ax_windows import surfaces

    AS = _ax()
    if not AS.AXIsProcessTrusted():
        return {"ok": False, "error": "Accessibility permission is not granted to JARVIS"}
    pid = _resolve_pid(cmd)
    if pid is None:
        return {"ok": False, "error": f"{cmd.get('app') or 'that app'} is not running"}
    _bound_ax_calls()
    return {"ok": True, "pid": pid, **surfaces(pid)}


def _do_ax_menu(cmd: Dict[str, Any]) -> dict:
    """Press the menu item at *path* ("File" > "New Note"), or with "list"
    say what the menu at *path* holds (the menu bar's menus for [])."""
    AS = _ax()
    pid = _resolve_pid(cmd)
    if pid is None:
        return {"ok": False, "error": f"{cmd.get('app') or 'that app'} is not running"}
    _bound_ax_calls()
    err, node = AS.AXUIElementCopyAttributeValue(AS.AXUIElementCreateApplication(pid), "AXMenuBar", None)
    if err or node is None:
        return {"ok": False, "error": "it has no menu bar"}
    path = [str(p).strip() for p in cmd.get("path") or [] if str(p).strip()]

    def items(menu_owner: Any) -> List[Any]:
        kids = (_attrs(menu_owner, ("AXChildren",)) or {}).get("AXChildren") or []
        # A menu bar item / menu item holds its items inside one AXMenu.
        if len(kids) == 1 and (_attrs(kids[0], ("AXRole",)) or {}).get("AXRole") == "AXMenu":
            kids = (_attrs(kids[0], ("AXChildren",)) or {}).get("AXChildren") or []
        return list(kids)

    def title(item: Any) -> str:
        return str((_attrs(item, ("AXTitle",)) or {}).get("AXTitle") or "")

    shortcut = cmd.get("shortcut")
    if isinstance(shortcut, dict):
        # The item the app itself binds to a keyboard shortcut (its own menu
        # bar's AXMenuItemCmdChar / AXMenuItemCmdModifiers) -- whatever the
        # app calls it ("New", "New Document", "New Window"), pressed through
        # Accessibility: no keystroke, the app not brought forward.
        key = str(shortcut.get("key") or "").strip().casefold()
        mods = int(shortcut.get("modifiers") or 0)
        budget = int(_num_env("JARVIS_AX_MENU_SEARCH_MAX_ITEMS", 600))
        from collections import deque
        queue, seen = deque(items(node)), 0
        while queue and seen < budget and key:
            item = queue.popleft()
            seen += 1
            info = _attrs(item, ("AXMenuItemCmdChar", "AXMenuItemCmdModifiers", "AXEnabled")) or {}
            if (str(info.get("AXMenuItemCmdChar") or "").strip().casefold() == key
                    and int(info.get("AXMenuItemCmdModifiers") or 0) == mods and info.get("AXEnabled") is not False):
                err = AS.AXUIElementPerformAction(item, "AXPress")
                return ({"ok": True, "pressed": title(item)} if not err else
                        {"ok": False, "error": f"the menu item refused it (AX error {err})"})
            queue.extend(items(item))
        return {"ok": False, "error": "no menu item has that shortcut", "searched": seen}

    for step in path:
        options = [(title(i), i) for i in items(node)]
        wanted = step.lower().rstrip(".…")
        match = next((i for t, i in options if t.lower().rstrip(".…") == wanted), None) or \
            next((i for t, i in options if t.lower().startswith(wanted)), None)
        if match is None:
            return {"ok": False, "error": f"no menu item {step!r}",
                    "items": [t for t, _ in options if t][:60]}
        node = match
    if cmd.get("list"):
        return {"ok": True, "items": [t for t in (title(i) for i in items(node)) if t][:80]}
    if not path:
        return {"ok": False, "error": "which menu item?"}
    err = AS.AXUIElementPerformAction(node, "AXPress")
    return {"ok": True} if not err else {"ok": False, "error": f"the menu item refused it (AX error {err})"}


def _do_ax_place(cmd: Dict[str, Any]) -> dict:
    """Move and size the app's window to ``frame`` [x, y, w, h] (global points)."""
    from backend.ghost_hands.ax_windows import place, window_by_id

    AS = _ax()
    pid = _resolve_pid(cmd)
    if pid is None:
        return {"ok": False, "error": f"{cmd.get('app') or 'that app'} is not running"}
    _bound_ax_calls()
    window = window_by_id(pid, cmd.get("window_id"))
    if window is None:
        return {"ok": False, "error": "it has no window to move"}
    box = cmd.get("frame") or []
    if len(box) != 4:
        return {"ok": False, "error": "a frame is [x, y, width, height]"}
    after = place(window, [int(v) for v in box])
    return {"ok": True, "frame": after} if after else {"ok": False, "error": "the app refused to move its window"}


def _do_ax_window(cmd: Dict[str, Any]) -> dict:
    """Where the app's window is, asked directly (``ax_windows.describe``):
    its pid, title, frame and window-server id -- whatever is in front.
    With ``all``: every shown window; with ``window_id``: that window."""
    from backend.ghost_hands.ax_windows import describe, windows_of

    AS = _ax()
    pid = _resolve_pid(cmd)
    if pid is None:
        return {"ok": False, "error": f"{cmd.get('app') or 'that app'} is not running"}
    _bound_ax_calls()
    trusted = bool(AS.AXIsProcessTrusted())
    if cmd.get("all"):
        return {"ok": True, "pid": pid, "windows": windows_of(pid, trusted)}
    wid = cmd.get("window_id")
    info = describe(pid, trusted, window_id=int(wid) if wid is not None else None)
    if wid is not None and info.get("frame") is None:
        return {"ok": False, "error": f"window {wid} not found"}
    return {"ok": True, "pid": pid, **info}


def _server_bounds(window_id: int) -> Optional[List[int]]:
    """The window server's own bounds for *window_id* (CGWindowList), or None:
    what is drawn, beside what the app says (``AXPosition``/``AXSize``)."""
    import Quartz

    listed = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionIncludingWindow, int(window_id)) or []
    for info in listed:
        if int(info.get("kCGWindowNumber", -1)) == int(window_id):
            b = info.get("kCGWindowBounds") or {}
            try:
                return [int(b["X"]), int(b["Y"]), int(b["Width"]), int(b["Height"])]
            except (KeyError, TypeError, ValueError):
                return None
    return None


def _do_ax_fullscreen(cmd: Dict[str, Any]) -> dict:
    """ONE window's full screen (``ax_windows.fullscreen_state``), its frame
    as the app says it and as the window server draws it. With ``set``:
    written to that -- only when it is not so already
    (``ax_windows.set_fullscreen``). Bound to the window named: never another."""
    from backend.ghost_hands.ax_windows import fullscreen_state, frame, set_fullscreen, window_by_id

    AS = _ax()
    pid = _resolve_pid(cmd)
    if pid is None:
        return {"ok": False, "error": f"{cmd.get('app') or 'that app'} is not running"}
    if cmd.get("window_id") is None:
        return {"ok": False, "error": "a full-screen command names its window"}
    _bound_ax_calls()
    window = window_by_id(pid, int(cmd["window_id"]), strict=True)
    if window is None:
        return {"ok": False, "error": f"window {cmd['window_id']} not found"}
    if "set" in cmd:
        state = set_fullscreen(window, bool(cmd["set"]))
        if state.get("reason"):
            return {"ok": False, "error": state["reason"], **state}
    else:
        state = fullscreen_state(window)
    return {"ok": True, "pid": pid, **state, "frame": frame(window),
            "server_frame": _server_bounds(int(cmd["window_id"]))}


def _do_app_state(cmd: Dict[str, Any]) -> dict:
    """What the app is showing now, as facts (``ax_windows.app_state``): is
    it running, has it finished launching, does it answer Accessibility,
    its windows here, how many elsewhere. A read: nothing is waited for."""
    from backend.ghost_hands.ax_windows import app_state

    AS = _ax()
    pid = _resolve_pid(cmd)
    if pid is None:
        return {"ok": True, "pid": None, "running": False, "finished_launching": False, "hidden": False,
                "active": False, "ax": "no_answer", "windows": [], "elsewhere": 0}
    _bound_ax_calls()
    return {"ok": True, **app_state(pid, bool(AS.AXIsProcessTrusted()))}


def _window_of_cmd(cmd: Dict[str, Any]) -> Optional[tuple]:
    """``(pid, window_id)`` a window command names, or None."""
    try:
        pid, window_id = int(cmd["pid"]), int(cmd["window_id"])
    except (KeyError, TypeError, ValueError):
        return None
    return (pid, window_id) if pid > 0 and window_id > 0 else None


def _do_window_close(cmd: Dict[str, Any]) -> dict:
    """Press ONE window's own close button (``ax_windows.press_close``): the
    window is asked to close as the user's click on it would ask; the app is
    never quit, and a "save changes?" sheet it puts up is left for the user
    (``window_asks`` reports it)."""
    from backend.ghost_hands.ax_windows import press_close

    named = _window_of_cmd(cmd)
    if named is None:
        return {"ok": False, "error": "window_close needs a pid and a window_id"}
    if not _ax().AXIsProcessTrusted():
        return {"ok": False, "error": "Accessibility permission is not granted to JARVIS"}
    _bound_ax_calls()
    done = press_close(*named)
    return {"ok": bool(done["pressed"]), **done}


def _do_window_asks(cmd: Dict[str, Any]) -> dict:
    """Is one window still open, and asking something (a sheet on it)?
    (``ax_windows.asks``.) A read."""
    from backend.ghost_hands.ax_windows import asks

    named = _window_of_cmd(cmd)
    if named is None:
        return {"ok": False, "error": "window_asks needs a pid and a window_id"}
    if not _ax().AXIsProcessTrusted():
        return {"ok": False, "error": "Accessibility permission is not granted to JARVIS"}
    _bound_ax_calls()
    return {"ok": True, **asks(*named)}


def _do_app_focus(cmd: Dict[str, Any]) -> dict:
    """Bring the app forward by the system's own means
    (``ax_windows.bring_forward``: unhide, a minimised window out of the
    Dock, raise, activate), then read until it IS in front -- at most
    ``JARVIS_AX_ACTIVATE_WAIT_S`` -- and say what was done. An app in front
    with no window anywhere is REOPENED (``_launch_bundle``, the opener's own
    launcher call: ``reopened`` says so).

    ``settle_s`` (the caller's budget for a window of it to be in view once
    it is in front): read on here, in this process, until it shows one --
    and the reply carries what the app is showing (``state``: one
    ``app_state`` answer) and how long each wait took. The caller then has
    its evidence in this ONE answer. It used to ask again and again from
    the kernel, a round trip and a doubling pause each time (2026-11-23:
    0.64 s to bring TextEdit forward by a call that takes a few
    milliseconds)."""
    from backend.core import app_readiness
    from backend.core.adaptive_poll import until_sync
    from backend.ghost_hands.ax_windows import app_state, bring_forward
    from backend.ghost_hands.running_apps import frontmost

    pid = _resolve_pid(cmd)
    if pid is None:
        return {"ok": False, "error": f"{cmd.get('app') or 'that app'} is not running"}
    _bound_ax_calls()
    trusted = bool(_ax().AXIsProcessTrusted())
    first_pause = _num_env("JARVIS_AX_ACTIVATE_POLL_S", 0.02)

    def in_front() -> bool:
        front = frontmost()
        return front is not None and int(front.processIdentifier()) == pid

    def facts() -> dict:
        return {"ok": True, **app_state(pid, trusted)}
    was_front = in_front()
    wid = cmd.get("window_id")
    began = time.monotonic()
    done = bring_forward(pid, int(wid) if wid is not None else None)
    front = until_sync(in_front, budget_s=_num_env("JARVIS_AX_ACTIVATE_WAIT_S", 2.0), first_pause_s=first_pause)
    fronted = time.monotonic()
    state = facts()
    done["reopened"] = False
    if front and app_readiness.classify(state).state == app_readiness.READY_WINDOWLESS:
        # Running, in front, and no window anywhere -- not hidden, none in
        # the Dock, none on another Space: what a click on its Dock icon
        # does, the system's reopen, which the opener does too (one way to
        # show an app). 2026-11-25: focus left such an app windowless while
        # "open" would have brought a window.
        from AppKit import NSRunningApplication
        running = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        url = running.bundleURL() if running is not None else None
        if url is not None:
            done["reopened"] = bool(_launch_bundle(str(url.path() or ""), activate=True).get("ok"))
            state = facts()
    settle = float(cmd.get("settle_s") or 0.0)
    if front and settle > 0 and app_readiness.classify(state).state not in app_readiness.SHOWING:
        def showing() -> Optional[dict]:
            seen = facts()
            return seen if app_readiness.classify(seen).state in app_readiness.SHOWING else None
        state = until_sync(showing, budget_s=settle, first_pause_s=first_pause) or facts()
    return {"ok": True, "pid": pid, "front": bool(front), "was_front": was_front, **done, "state": state,
            "front_ms": round((fronted - began) * 1000.0, 1),
            "shown_ms": round((time.monotonic() - fronted) * 1000.0, 1)}


def _do_app_launch(cmd: Dict[str, Any]) -> dict:
    """Start (or, when it is running, reopen) the application bundle at
    ``path`` through the system's launcher, in THIS process: the kernel
    forks nothing. ``activate`` false leaves the user's front app in front.
    Answers when the system has the app (its pid), at most ``wait_s`` (the
    caller's launch budget; else ``JARVIS_APP_LAUNCH_WAIT_S``); a bundle
    that is not one answers at once."""
    return _launch_bundle(str(cmd.get("path") or ""), activate=bool(cmd.get("activate", True)),
                          wait_s=cmd.get("wait_s"))


def _launch_bundle(path: str, *, activate: bool, wait_s: Any = None) -> dict:
    """THE system launcher call (``NSWorkspace.openApplicationAtURL``): starts
    the app at *path*, or -- running -- REOPENS and activates it, as a click
    on its Dock icon does (an app with no window then makes one). Used by
    ``app_launch`` (open) and by ``app_focus`` for a running app that shows
    no window, so showing an app is one thing however it is asked for."""
    import threading

    from AppKit import NSWorkspace, NSWorkspaceOpenConfiguration
    from Foundation import NSURL

    if not path or not os.path.isdir(path):
        return {"ok": False, "error": f"no application at {path or '(no path given)'}"}
    config = NSWorkspaceOpenConfiguration.configuration()
    config.setActivates_(bool(activate))
    told = threading.Event()
    result: Dict[str, Any] = {}

    from backend.core.objc_boundary import objc_void_callback

    def launched(app: Any, error: Any) -> None:
        try:
            result["pid"] = int(app.processIdentifier()) if app is not None else None
            result["error"] = str(error.localizedDescription()) if error is not None else ""
        finally:
            told.set()                 # a failure here still answers the waiter at once

    NSWorkspace.sharedWorkspace().openApplicationAtURL_configuration_completionHandler_(
        NSURL.fileURLWithPath_(path), config, objc_void_callback(launched, name="AppLaunch.completion"))
    try:
        limit = float(wait_s or 0) or _num_env("JARVIS_APP_LAUNCH_WAIT_S", 15.0)
    except (TypeError, ValueError):
        limit = _num_env("JARVIS_APP_LAUNCH_WAIT_S", 15.0)
    if not told.wait(limit):
        return {"ok": False, "error": f"the system did not say it had started {os.path.basename(path)} within {limit:.0f}s",
                "unanswered": True}
    if result.get("pid") is None:
        return {"ok": False, "error": result.get("error") or "the system would not start it"}
    return {"ok": True, "pid": result["pid"]}


def _do_ax_front(cmd: Dict[str, Any]) -> dict:
    """Is the app in front? With "bring", bring it there. Keystrokes go to
    whatever is in front, so they are only sent when this says it is. Which
    app is in front is asked of the system NOW (``running_apps.frontmost``:
    AppKit's own answer froze in this process, which runs no event loop --
    it named the app in front when the worker started)."""
    from AppKit import NSApplicationActivateIgnoringOtherApps, NSRunningApplication

    from backend.core.adaptive_poll import until_sync
    from backend.ghost_hands.running_apps import frontmost

    pid = _resolve_pid(cmd)
    if pid is None:
        return {"ok": False, "error": f"{cmd.get('app') or 'that app'} is not running"}

    def in_front() -> bool:
        front = frontmost()
        return front is not None and int(front.processIdentifier()) == pid
    if in_front():
        return {"ok": True, "front": True, "pid": pid}
    if cmd.get("bring"):
        app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        if app is not None:
            app.activateWithOptions_(NSApplicationActivateIgnoringOtherApps)
            # Read until it is in front -- at most JARVIS_AX_ACTIVATE_WAIT_S --
            # not for a fixed time.
            front = until_sync(in_front, budget_s=_num_env("JARVIS_AX_ACTIVATE_WAIT_S", 2.0),
                               first_pause_s=_num_env("JARVIS_AX_ACTIVATE_POLL_S", 0.02))
            return {"ok": True, "pid": pid, "front": bool(front)}
    return {"ok": True, "front": False, "pid": pid}


def _input_state() -> dict:
    """What the keyboard and the user are doing now: secure keyboard entry
    and the lock (``backend.core.secure_input``), seconds since the user's
    last input, the app in front, where the cursor is."""
    import Quartz

    from backend.core.secure_input import read
    from backend.ghost_hands.running_apps import frontmost

    state = read()
    front = frontmost()
    point = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
    return {"ok": True, "secure_input": state.enabled, "secure_holder": state.holder,
            "screen_locked": state.screen_locked, "typing_is_safe": state.typing_is_safe,
            "why_not": state.why_not(), "idle_s": _idle_s(),
            "front_pid": int(front.processIdentifier()) if front is not None else None,
            "cursor": [int(point.x), int(point.y)]}


def _idle_s(kind: Optional[int] = None) -> Optional[float]:
    """Seconds since the user's last input of *kind* (any input by default),
    as the HID system counts it."""
    import Quartz
    try:
        return float(Quartz.CGEventSourceSecondsSinceLastEventType(
            Quartz.kCGEventSourceStateHIDSystemState,
            Quartz.kCGAnyInputEventType if kind is None else kind))
    except Exception:  # noqa: BLE001
        return None


#: The private event fields that address a mouse event to ONE window
#: (measured 2026-11-20, macOS 26.6.2: without them a click posted to a
#: process reaches the app with no window, and no view takes it).
_FIELD_WINDOW_NUMBER = 51
_FIELD_WINDOW_ADDRESSED = 58
#: SkyLight, the window server's client library (a system framework).
_SKYLIGHT = "/System/Library/PrivateFrameworks/SkyLight.framework/SkyLight"
_SKY: Any = None


def _skylight() -> Any:
    """SkyLight's ``SLEventPostToPid`` and ``CGEventSetWindowLocation``, resolved
    once -- or None when either is missing (private symbols can vanish in an
    update): the click then takes the public post."""
    global _SKY
    if _SKY is None:
        import ctypes

        class _Point(ctypes.Structure):
            _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]
        try:
            lib = ctypes.CDLL(_SKYLIGHT)
            lib.SLEventPostToPid.argtypes, lib.SLEventPostToPid.restype = [ctypes.c_int, ctypes.c_void_p], None
            lib.CGEventSetWindowLocation.argtypes = [ctypes.c_void_p, _Point]
            lib.CGEventSetWindowLocation.restype = None
            _SKY = (lib, _Point)
        except (OSError, AttributeError):
            _SKY = False
    return _SKY or None


class _QuartzPidClickIO:
    """The window list and the addressed post, for ``pid_click``: never the
    cursor, never the hardware event stream."""

    def windows(self) -> List[Dict[str, Any]]:
        import Quartz
        out = []
        for info in Quartz.CGWindowListCopyWindowInfo(
                Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
                Quartz.kCGNullWindowID) or []:
            b = info.get("kCGWindowBounds") or {}
            out.append({"pid": int(info.get("kCGWindowOwnerPID", -1)), "window_id": int(info.get("kCGWindowNumber", -1)),
                        "layer": int(info.get("kCGWindowLayer", 0)), "alpha": float(info.get("kCGWindowAlpha", 1)),
                        "frame": [float(b.get(k, 0)) for k in ("X", "Y", "Width", "Height")]})
        return out

    def exists(self, window_id: int) -> bool:
        """Is the window still there at all -- on a Space that is not
        showing, minimised or hidden? (Every window the server knows, not
        only those on the screen. Asking for the one window by id answers
        nothing for some that exist -- measured 2026-11-21 -- so the whole
        list is read; this is the refusal's path, not every click's.)"""
        import Quartz
        return any(int(info.get("kCGWindowNumber", -1)) == int(window_id)
                   for info in Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionAll,
                                                                 Quartz.kCGNullWindowID) or [])

    def post(self, kind: str, point: Tuple[float, float], *, pid: int, window_id: int, local: Tuple[float, float],
             button: str = "left", count: int = 1, modifiers: Sequence[str] = (),
             delta: Tuple[int, int] = (0, 0)) -> str:
        import objc
        import Quartz
        where = Quartz.CGPointMake(float(point[0]), float(point[1]))
        if kind == "scroll":
            # Two axes, in lines: vertical first, then horizontal.
            event = Quartz.CGEventCreateScrollWheelEvent(None, Quartz.kCGScrollEventUnitLine, 2,
                                                         int(delta[1]), int(delta[0]))
            Quartz.CGEventSetLocation(event, where)
            fields: List[tuple] = []
        else:
            cg_button, down, up, dragged = {
                "left": (Quartz.kCGMouseButtonLeft, Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp,
                         Quartz.kCGEventLeftMouseDragged),
                "right": (Quartz.kCGMouseButtonRight, Quartz.kCGEventRightMouseDown, Quartz.kCGEventRightMouseUp,
                          Quartz.kCGEventRightMouseDragged),
                "middle": (Quartz.kCGMouseButtonCenter, Quartz.kCGEventOtherMouseDown, Quartz.kCGEventOtherMouseUp,
                           Quartz.kCGEventOtherMouseDragged),
            }[button]
            event = Quartz.CGEventCreateMouseEvent(None, {"down": down, "up": up, "drag": dragged}[kind], where, cg_button)
            fields = [(Quartz.kCGMouseEventClickState, count)]
        flags = 0
        for held in modifiers:
            attr = _MODIFIER_FLAGS.get(str(held).strip().lower())
            if attr is None:
                raise ValueError(f"unknown modifier: {held}")
            flags |= getattr(Quartz, attr)
        if flags:
            Quartz.CGEventSetFlags(event, flags)
        for field, value in (*fields,
                             (Quartz.kCGMouseEventWindowUnderMousePointer, window_id),
                             (Quartz.kCGMouseEventWindowUnderMousePointerThatCanHandleThisEvent, window_id),
                             (Quartz.kCGEventTargetUnixProcessID, pid),
                             (_FIELD_WINDOW_NUMBER, window_id), (_FIELD_WINDOW_ADDRESSED, 1)):
            Quartz.CGEventSetIntegerValueField(event, field, int(value))
        sky = _skylight()
        if sky is not None:
            lib, point_type = sky
            lib.CGEventSetWindowLocation(objc.pyobjc_id(event), point_type(*local))
            lib.SLEventPostToPid(int(pid), objc.pyobjc_id(event))
            return "skylight"
        _post(event, pid)
        return "public"

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


def _locked_refusal(undone: str) -> Optional[dict]:
    """Why no pointer action is posted now: the screen is locked, or that
    cannot be told (``backend.core.secure_input``). A posted event reaches an
    app BEHIND the lock screen (measured 2026-11-21), so this is asked here,
    in the one process that posts, whoever the caller is. None: it may be."""
    try:
        from backend.core.secure_input import read
        locked = read().screen_locked
    except Exception:  # noqa: BLE001 -- not told
        locked = None
    if locked is False:
        return None
    return {"ok": False, "error": f"the screen is locked (or that cannot be told), so nothing was {undone}"}


#: Commands that put input into an app other than at a point (those ask
#: :func:`_locked_refusal` themselves): what each would have done. Asked at
#: dispatch, so no handler can leave it out -- a key, a press or a menu item
#: reaches an app behind the lock screen as a posted click does.
_INPUT_COMMANDS = {"key": "pressed", "type_unicode": "typed", "ax_act": "done", "ax_menu": "pressed",
                   "ax_menu_close": "closed", "window_close": "closed"}


#: Commands that start, raise or close one of the operator's apps or windows.
_APP_COMMANDS = frozenset({"app_launch", "app_focus", "window_close"})


def _test_session_refusal(cmd: Dict[str, Any]) -> Optional[dict]:
    """A worker started from a test session never starts or raises the
    operator's apps: ``tests/desktop_guard.py`` watches the test
    interpreter's own process starts and cannot see into this child, where
    the launch is a call and not a process. (``PYTEST_CURRENT_TEST`` is
    inherited; a deliberate live run sets ``JARVIS_TESTS_MAY_USE_DESKTOP=1``.)"""
    if str(cmd.get("cmd") or "") not in _APP_COMMANDS or not os.environ.get("PYTEST_CURRENT_TEST"):
        return None
    if (os.environ.get("JARVIS_TESTS_MAY_USE_DESKTOP") or "").strip().lower() in ("1", "true", "yes", "on"):
        return None
    return {"ok": False, "refused": "test_session",
            "error": "a test session may not start or raise the operator's apps"}


def _input_refusal(cmd: Dict[str, Any]) -> Optional[dict]:
    """The lock refusal for a command that puts input into an app; None for
    one that only reads (``ax_menu`` with ``list``) or is not input at all."""
    undone = _INPUT_COMMANDS.get(str(cmd.get("cmd") or ""))
    if undone is None or (cmd.get("cmd") == "ax_menu" and cmd.get("list")):
        return None
    return _locked_refusal(undone)


def _within(cmd: Dict[str, Any], x: float, y: float, undone: str) -> Any:
    """``(x, y)`` required inside the ghost display *cmd* names (``within``):
    the point, or the refusal."""
    from backend.core.ghost_geometry import GhostGeometry, OutsideGhost

    within = cmd.get("within") or {}
    try:
        ghost = GhostGeometry(display_id=int(within["display_id"]), name=str(within.get("name") or ""),
                              frame=tuple(within["frame"]), visible=tuple(within.get("visible") or within["frame"]),
                              scale=within.get("scale"))
    except (KeyError, TypeError, ValueError):
        return {"ok": False, "error": f"where JARVIS's display is was not given, so nothing was {undone}"}
    try:
        point = ghost.require_inside(x, y)
    except OutsideGhost as exc:
        return {"ok": False, "error": f"not {undone}: {exc}"}
    return (float(point[0]), float(point[1]))


def _hit(point: tuple) -> tuple:
    """What a click at *point* would reach, asked of Accessibility (bounded):
    ``(the element, its app's pid)`` -- ``(None, None)`` when it cannot be told."""
    AS = _ax()
    try:
        _bound_ax_calls()
        err, element = AS.AXUIElementCopyElementAtPosition(AS.AXUIElementCreateSystemWide(),
                                                           float(point[0]), float(point[1]), None)
        if err or element is None:
            return None, None
        err, pid = AS.AXUIElementGetPid(element, None)
        return element, (int(pid) if not err and pid else None)
    except Exception:  # noqa: BLE001 -- not told
        return None, None


def _in_background(pid: int) -> Optional[bool]:
    """Is app *pid* behind another app now? None when it cannot be told."""
    from backend.ghost_hands.running_apps import frontmost
    try:
        front = frontmost()
    except Exception:  # noqa: BLE001
        return None
    return None if front is None else int(front.processIdentifier()) != int(pid)


def _pressed(element: Any) -> bool:
    """*element* pressed through Accessibility (``AXPress`` alone: the action a
    click on it is) -- when it offers that and is not disabled."""
    AS = _ax()
    err, actions = AS.AXUIElementCopyActionNames(element, None)
    if err or not actions or "AXPress" not in actions:
        return False
    if (_attrs(element, ("AXEnabled",)) or {}).get("AXEnabled") is False:
        return False
    return not AS.AXUIElementPerformAction(element, "AXPress")


def _point_target(cmd: Dict[str, Any], point: tuple, undone: str) -> Any:
    """Whose window a pointer action at *point* is for: ``(pid, the element
    there)``. The app *cmd* names (``pid``) -- the element only when it is
    that app's: whether another app's window is in the way is the window
    list's answer (``pid_click.window_for``) -- or, unnamed, whichever app
    Accessibility says is there (else the owner of the front-most ordinary
    window). Else the refusal."""
    element, there = _hit(point)
    pid = cmd.get("pid")
    if pid is not None:
        return int(pid), (element if there is not None and int(there) == int(pid) else None)
    if there is None:
        from backend.ghost_hands.pid_click import owner_at
        element, there = None, owner_at(_QuartzPidClickIO().windows(), point)
    if there is None:
        return {"ok": False, "error": f"no app's window is at that point, so nothing was {undone}"}
    return int(there), element


def _xy(value: Any) -> Optional[tuple]:
    try:
        return float(value[0]), float(value[1])
    except (TypeError, ValueError, IndexError):
        return None


def _do_window_layout(cmd: Dict[str, Any]) -> dict:
    """The windows on the screen now, front to back -- taken by whoever takes
    a picture, and handed back (``seen``) with each action at a point read
    off it. Read-only."""
    try:
        return {"ok": True, "windows": _QuartzPidClickIO().windows()}
    except Exception as exc:  # noqa: BLE001 -- said: an action then carries no ``seen``
        return {"ok": False, "error": f"the windows could not be read: {exc}"}


def _do_window_privacy(cmd: Dict[str, Any]) -> dict:
    """The pages windows show and a verdict on password fields: what decides if
    a picture of them may leave (``window_privacy``). Read-only, and nothing is
    set on any app."""
    from backend.ghost_hands import window_privacy
    if not _ax().AXIsProcessTrusted():
        return {"ok": False, "error": "Accessibility permission is not granted to JARVIS"}
    _bound_ax_calls()
    try:
        return {"ok": True, "windows": window_privacy.of(
            cmd["windows"], max_elements=int(cmd["max_elements"]), app_budget_s=float(cmd["app_budget_s"]),
            side_by_side=int(cmd["side_by_side"]))}
    except Exception as exc:  # noqa: BLE001 -- said: the windows are then not known, and stay home
        return {"ok": False, "error": f"the windows could not be read: {type(exc).__name__}"}


def _do_page_read(cmd: Dict[str, Any]) -> dict:
    """The text of the page a browser's window shows, with the marks that prove
    which page it was (``page_reader``). Read-only, and nothing is set on any app."""
    from backend.ghost_hands import page_reader
    if not _ax().AXIsProcessTrusted():
        return {"ok": False, "error": "Accessibility permission is not granted to JARVIS"}
    _bound_ax_calls()
    try:
        return page_reader.of(int(cmd["pid"]), cmd["limits"], cmd.get("window_id"))
    except Exception as exc:  # noqa: BLE001 -- said: nothing of the page is then known
        return {"ok": False, "error": f"the page could not be read: {type(exc).__name__}"}


#: The commands that only read windows, and set nothing on any app.
_WINDOW_READS = {"window_layout": _do_window_layout, "window_privacy": _do_window_privacy,
                 "page_read": _do_page_read}


def _stale(cmd: Dict[str, Any], point: tuple, undone: str) -> Optional[dict]:
    """The refusal when *point* is no longer what the picture *cmd* came from
    showed there (``pid_click.stale``: the window moved, left the screen,
    closed, or was covered) -- before anything is pressed or posted. None:
    no picture came with it, or nothing changed."""
    seen = cmd.get("seen")
    if seen is None:
        return None
    from backend.ghost_hands.pid_click import stale
    io = _QuartzPidClickIO()
    try:
        now = io.windows()
    except Exception as exc:  # noqa: BLE001 -- unknown is not "unchanged"
        return {"ok": False, "refusal": "window_unknown",
                "error": f"the windows could not be read ({exc}), so nothing was {undone}: look again"}
    return stale(seen, now, point, elsewhere=getattr(io, "exists", None), undone=undone)


def _do_pid_click(cmd: Dict[str, Any], *, anywhere: bool = False) -> dict:
    """A click on an element of the CURRENT view (addressed to its own window),
    or at a point (sight's answer) -- posted to the app's process, the cursor
    untouched (``backend.ghost_hands.pid_click``). ``pid_click`` is for
    JARVIS's own display (``within``: required, and the point inside it);
    ``point_click`` (*anywhere*) is for any screen.

    At a point, a plain left click on a control of an app in the BACKGROUND
    is made as that control's own press when it offers one: such an app may
    drop a posted click (see ``pid_click``), and a press is taken either way.
    A posted click to a background app says ``may_be_ignored``."""
    from backend.ghost_hands.ax_windows import _attr, describe_window, frame
    from backend.ghost_hands.pid_click import click

    refused = _locked_refusal("clicked")
    if refused:
        return refused
    button, count = str(cmd.get("button") or "left"), int(cmd.get("count") or 1)
    modifiers = [str(m) for m in cmd.get("modifiers") or ()]
    phase = cmd.get("phase")
    if phase not in (None, "down", "up"):
        return {"ok": False, "error": f"a click has no {phase!r} half, so nothing was clicked"}
    point_given, element, window_id = cmd.get("point"), None, cmd.get("window_id")
    if point_given is None:
        if int(cmd.get("view") or -1) != _VIEW["view"]:
            return {"ok": False, "error": "that view is out of date: look again"}
        element = _VIEW["refs"].get(str(cmd.get("id") or ""))
        if element is None:
            return {"ok": False, "error": f"there is no element {cmd.get('id')!r} in this view"}
        _bound_ax_calls()
        box = frame(element)
        if box is None or box[2] <= 0 or box[3] <= 0:
            return {"ok": False, "error": "that control has no place on the screen to click"}
        xy: tuple = (box[0] + box[2] / 2.0, box[1] + box[3] / 2.0)
    else:
        given = _xy(point_given)                          # global points (sight's answer, mapped)
        if given is None:
            return {"ok": False, "error": "a point is [x, y]"}
        xy = given
    if not anywhere:
        inside = _within(cmd, xy[0], xy[1], "clicked")
        if isinstance(inside, dict):
            return inside
        xy = inside
    press_first = None
    if element is not None:
        pid = _VIEW["pid"]
        if pid is None:
            return {"ok": False, "error": "which app to click in was not given, so nothing was clicked"}
        own = _attr(element, "AXWindow")                  # its own window: addressed, so nothing in front matters
        if own is not None:
            window_id = describe_window(int(pid), own).get("window_id")
    else:
        # Before a press, too: it has no window list of its own. Never for a
        # button's release: one that is down is always let up.
        moved = _stale(cmd, xy, "clicked") if phase != "up" else None
        if moved is not None:
            return moved
        target = _point_target(cmd, xy, "clicked")
        if isinstance(target, dict):
            return target
        pid, press_first = target
    background = _in_background(int(pid))
    plain = button == "left" and count == 1 and not modifiers and phase is None
    pressed = {"ok": True, "how": "press", "point": [round(xy[0]), round(xy[1])], "pid": int(pid)}
    if press_first is not None and plain and background and _pressed(press_first):
        return pressed
    done = click(_QuartzPidClickIO(), int(pid), xy, window_id=int(window_id) if window_id is not None else None,
                 button=button, count=count, modifiers=modifiers, phases=(phase,) if phase else ("down", "up"),
                 seen=cmd.get("seen") if element is None and phase != "up" else None)
    if not done.get("ok") and press_first is not None and plain and not background and _pressed(press_first):
        # Accessibility found the app's control there and no window of the
        # app holds the point (a menu-bar item: the bar is not its window).
        return pressed
    if done.get("ok") and background is not False and button == "left":
        done["may_be_ignored"] = True                     # the app's choice: the next look is the evidence
    return done


def _front_window_centre() -> Optional[tuple]:
    """The middle of the window the front app is working in, or None."""
    from backend.ghost_hands.ax_windows import describe
    from backend.ghost_hands.running_apps import frontmost
    try:
        front = frontmost()
        if front is None:
            return None
        _bound_ax_calls()
        box = describe(int(front.processIdentifier())).get("frame")
    except Exception:  # noqa: BLE001 -- not told
        return None
    if not box or box[2] <= 0 or box[3] <= 0:
        return None
    return (box[0] + box[2] / 2.0, box[1] + box[3] / 2.0)


def _do_point_scroll(cmd: Dict[str, Any]) -> dict:
    """A scroll at a point on any screen, posted to the app whose window is
    there -- the cursor is not moved to it."""
    from backend.ghost_hands.pid_click import scroll

    refused = _locked_refusal("scrolled")
    if refused:
        return refused
    if cmd.get("point") is None:
        xy = _front_window_centre()
        if xy is None:
            return {"ok": False, "error": "no window is in front to scroll, so nothing was scrolled"}
    else:
        xy = _xy(cmd.get("point"))
        if xy is None:
            return {"ok": False, "error": "a point is [x, y]"}
    target = _point_target(cmd, xy, "scrolled")
    if isinstance(target, dict):
        return target
    return scroll(_QuartzPidClickIO(), target[0], xy, dx=int(cmd.get("dx") or 0), dy=int(cmd.get("dy") or 0),
                  seen=cmd.get("seen") if cmd.get("point") is not None else None)


def _do_point_drag(cmd: Dict[str, Any]) -> dict:
    """A drag between two points on any screen, posted to the app whose window
    is at the first. To a background app it may be ignored, as a click may."""
    from backend.ghost_hands.pid_click import drag

    refused = _locked_refusal("dragged")
    if refused:
        return refused
    start, end = _xy(cmd.get("from")), _xy(cmd.get("to"))
    if start is None or end is None:
        return {"ok": False, "error": "a drag is from [x, y] to [x, y]"}
    target = _point_target(cmd, start, "dragged")
    if isinstance(target, dict):
        return target
    done = drag(_QuartzPidClickIO(), target[0], start, end, seen=cmd.get("seen"))
    if done.get("ok") and _in_background(target[0]) is not False:
        done["may_be_ignored"] = True
    return done


def main() -> None:
    """Main loop: read commands from stdin, execute, write results."""
    # Pre-import Quartz to pay the startup cost once
    try:
        import Quartz  # noqa: F401
        _respond({"ok": True, "status": "ready", "pid": os.getpid()})
    except ImportError as e:
        _respond({"ok": False, "status": "error", "error": f"Quartz import failed: {e}"})
        sys.exit(1)

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue

        try:
            cmd = json.loads(line)
        except json.JSONDecodeError as e:
            _respond({"ok": False, "error": f"Invalid JSON: {e}"})
            continue

        action = cmd.get("cmd", "")

        try:
            refused = _input_refusal(cmd) or _test_session_refusal(cmd)
            if refused is not None:
                result = refused
            elif action == "key":
                result = _keystrokes_to(cmd) or _do_key(cmd.get("name", ""), cmd.get("modifiers"), cmd.get("pid"))
            elif action == "type_unicode":
                result = _keystrokes_to(cmd) or _do_type_unicode(str(cmd.get("text", "")), cmd.get("pid"))
            elif action == "topmost_window":
                from backend.ghost_hands.ax_windows import topmost_window
                top = topmost_window([list(f) for f in cmd.get("frames") or []], cmd.get("exclude_window"))
                result = {"ok": True, **(top or {"pid": None, "window_id": None})}
            elif action == "input_state":
                result = _input_state()
            elif action == "pid_click":
                result = _do_pid_click(cmd)
            elif action == "point_click":
                result = _do_pid_click(cmd, anywhere=True)
            elif action == "point_scroll":
                result = _do_point_scroll(cmd)
            elif action == "point_drag":
                result = _do_point_drag(cmd)
            elif action in _WINDOW_READS:
                result = _WINDOW_READS[action](cmd)
            elif action == "ax_view":
                result = _do_ax_view(cmd)
            elif action == "ax_act":
                result = _do_ax_act(cmd)
            elif action == "ax_pin":
                result = _do_ax_pin(cmd)
            elif action == "ax_pinned":
                result = _do_ax_pinned(cmd)
            elif action == "ax_unpin":
                result = _do_ax_unpin(cmd)
            elif action == "ax_extra":
                result = _do_ax_extra(cmd)
            elif action == "ax_menu":
                result = _do_ax_menu(cmd)
            elif action == "ax_menu_close":
                result = _do_ax_menu_close(cmd)
            elif action == "ax_surfaces":
                result = _do_ax_surfaces(cmd)
            elif action == "window_close":
                result = _do_window_close(cmd)
            elif action == "window_asks":
                result = _do_window_asks(cmd)
            elif action == "app_state":
                result = _do_app_state(cmd)
            elif action == "app_focus":
                result = _do_app_focus(cmd)
            elif action == "app_launch":
                result = _do_app_launch(cmd)
            elif action == "ax_scroll":
                result = _do_ax_scroll(cmd)
            elif action == "ax_front":
                result = _do_ax_front(cmd)
            elif action == "ax_place":
                result = _do_ax_place(cmd)
            elif action == "ax_window":
                result = _do_ax_window(cmd)
            elif action == "ax_fullscreen":
                result = _do_ax_fullscreen(cmd)
            elif action == "cursor":
                point = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
                result = {"ok": True, "x": int(point.x), "y": int(point.y)}
            elif action in ("enter_text", "type"):
                # "type" is the old name: it pasted through the clipboard; it is enter_text now.
                result = _keystrokes_to(cmd) or _do_enter_text(cmd)
            elif action == "ping":
                result = {"ok": True, "pid": os.getpid()}
            else:
                result = {"ok": False, "error": f"Unknown command: {action}"}
        except Exception as e:
            result = {"ok": False, "error": str(e)}

        if REQUEST_ID in cmd:
            result = {**result, REQUEST_ID: cmd[REQUEST_ID]}
        _respond(result)


if __name__ == "__main__":
    main()

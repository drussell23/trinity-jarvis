"""Keystrokes go to the window the hands read, on either screen, and only
once nothing else holds the app's keyboard (live-session problem 1).

The 2026-11-24 live session: on the user's screen, keys were posted to
whatever window of TextEdit held its keyboard -- not the document the hands
were reading -- and none arrived. A probe the same evening (one Return into a
scratch document that DID hold the keyboard) landed, so delivery and
permissions were never the fault: the target was.

Nothing here drives an app: the Accessibility reads are stand-ins.
"""
from __future__ import annotations

import asyncio
import sys
import types

import pytest

from backend.core import ghost_mode
from backend.core import app_hands as h
from backend.ghost_hands import ax_windows as axw

TEXTEDIT, DOCUMENT, OTHER = 4242, 5100, 5200


# ---------------------------------------------------------------- the one target rule
def test_the_target_is_the_window_the_hands_read_on_either_screen():
    user = h._Run(ghost_mode.USER)
    assert h._keystroke_target(user, {"pid": TEXTEDIT, "window_id": DOCUMENT}) == {
        "pid": TEXTEDIT, "window_id": DOCUMENT}
    ghost_unbound = h._Run(ghost_mode.Workspace(True, pid=TEXTEDIT))
    assert h._keystroke_target(ghost_unbound, {"pid": 1, "window_id": DOCUMENT}) == {
        "pid": TEXTEDIT, "window_id": DOCUMENT}                         # the ghost app's own process
    bound = h._Run(ghost_mode.Workspace(True, pid=TEXTEDIT, own=ghost_mode.OwnWindows(OTHER)))
    assert h._keystroke_target(bound, {"pid": TEXTEDIT, "window_id": DOCUMENT}) == {
        "pid": TEXTEDIT, "window_id": OTHER}                            # bound: that window, whatever was read
    assert h._keystroke_target(user, {"pid": TEXTEDIT, "window_id": 0}) == {"pid": TEXTEDIT, "window_id": 0}
    for unknown in ({"pid": TEXTEDIT}, {"window_id": DOCUMENT}, {}):
        assert h._keystroke_target(user, unknown) == {}


class _Actuator:
    def __init__(self):
        self.sent = []

    async def request(self, cmd):
        self.sent.append(dict(cmd))
        if cmd["cmd"] == "ax_front":
            return {"ok": True, "front": True}
        return {"ok": True}


def _safe_input(monkeypatch):
    async def input_state(actuator):
        return {"ok": True, "typing_is_safe": True}
    monkeypatch.setattr(ghost_mode, "input_state", input_state)
    monkeypatch.setattr(ghost_mode, "typing_refusal", lambda state: "")


def test_keys_on_the_users_screen_are_sent_to_the_read_windows_process(monkeypatch):
    _safe_input(monkeypatch)
    actuator = _Actuator()
    view = {"ok": True, "view": 3, "pid": TEXTEDIT, "window_id": DOCUMENT, "elements": []}
    done = asyncio.run(h._act(actuator, "TextEdit", view, {"op": "keys", "keys": "return"}, None,
                              h._Run(ghost_mode.USER)))
    assert done["ok"]
    [key] = [c for c in actuator.sent if c["cmd"] == "key"]
    assert key["pid"] == TEXTEDIT and key["window_id"] == DOCUMENT and key["name"] == "return"


def test_text_typed_as_keys_on_the_users_screen_is_for_the_read_window(monkeypatch):
    _safe_input(monkeypatch)
    actuator = _Actuator()
    view = {"ok": True, "view": 3, "pid": TEXTEDIT, "window_id": DOCUMENT, "elements": []}
    refused = asyncio.run(h._keystrokes_refused(actuator, "TextEdit", view, None, h._Run(ghost_mode.USER), "typed"))
    assert refused == ""
    assert h._keystroke_target(h._Run(ghost_mode.USER), view) == {"pid": TEXTEDIT, "window_id": DOCUMENT}


def test_with_the_window_unknown_no_key_is_sent(monkeypatch):
    _safe_input(monkeypatch)
    actuator = _Actuator()
    view = {"ok": True, "view": 3, "pid": TEXTEDIT, "window_id": None, "elements": []}
    done = asyncio.run(h._act(actuator, "TextEdit", view, {"op": "keys", "keys": "return"}, None,
                              h._Run(ghost_mode.USER)))
    assert not done["ok"] and "cannot be told" in done["error"]
    assert not [c for c in actuator.sent if c["cmd"] == "key"]


# ---------------------------------------------------------------- what holds the keyboard
class _El:
    def __init__(self, **attrs):
        self.attrs = attrs


def _desktop(monkeypatch, *, focused_window, focused=None, children=(), present=True, ids=None):
    """Stand-ins for TextEdit's Accessibility tree: the document (DOCUMENT),
    what holds the app's keyboard, and the focused control."""
    document = _El(AXRole="AXWindow", AXSubrole="AXStandardWindow", AXTitle="Untitled",
                   AXChildren=list(children))
    window_ids = {id(document): DOCUMENT, **(ids or {})}
    app = _El(AXFocusedWindow=focused_window(document) if callable(focused_window) else focused_window,
              AXFocusedUIElement=focused(document) if callable(focused) else focused)
    monkeypatch.setitem(sys.modules, "ApplicationServices",
                        types.SimpleNamespace(AXUIElementCreateApplication=lambda pid: app))
    monkeypatch.setattr(axw, "_attr", lambda el, name: getattr(el, "attrs", {}).get(name) if el is not None else None)
    monkeypatch.setattr(axw, "window_by_id", lambda pid, wid, strict=False: document if present and wid == DOCUMENT
                        else None)
    monkeypatch.setattr(axw, "describe_window", lambda pid, w: {"window_id": window_ids.get(id(w))})
    return document


def test_the_document_holding_the_keyboard_with_its_control_focused_is_clear(monkeypatch):
    _desktop(monkeypatch, focused_window=lambda doc: doc,
             focused=lambda doc: _El(AXRole="AXTextArea", AXWindow=doc))
    assert axw.keyboard_blocker(TEXTEDIT, DOCUMENT) is None


def test_with_no_focused_control_named_the_key_window_is_enough(monkeypatch):
    _desktop(monkeypatch, focused_window=lambda doc: doc, focused=None)
    assert axw.keyboard_blocker(TEXTEDIT, DOCUMENT) is None


def test_a_sheet_over_the_window_blocks_it_and_is_named(monkeypatch):
    sheet = _El(AXRole="AXSheet", AXTitle="Save As")
    _desktop(monkeypatch, focused_window=lambda doc: doc, children=[_El(AXRole="AXTextArea"), sheet])
    held = axw.keyboard_blocker(TEXTEDIT, DOCUMENT)
    assert held == {"reason": "blocked_by_modal_sheet", "role": "AXSheet", "subrole": "", "title": "Save As"}


def test_a_launch_open_panel_holding_the_keyboard_is_named_with_its_title(monkeypatch):
    panel = _El(AXRole="AXWindow", AXSubrole="AXDialog", AXTitle="Open")
    _desktop(monkeypatch, focused_window=panel, ids={id(panel): OTHER})
    held = axw.keyboard_blocker(TEXTEDIT, DOCUMENT)
    assert held == {"reason": "blocked_by_modal_sheet", "role": "AXWindow", "subrole": "AXDialog",
                    "title": "Open", "window_id": OTHER}


def test_a_window_that_says_it_is_modal_blocks(monkeypatch):
    panel = _El(AXRole="AXWindow", AXSubrole="AXStandardWindow", AXTitle="Print", AXModal=True)
    _desktop(monkeypatch, focused_window=panel, ids={id(panel): OTHER})
    assert axw.keyboard_blocker(TEXTEDIT, DOCUMENT)["reason"] == "blocked_by_modal_sheet"


def test_another_ordinary_window_holding_the_keyboard_is_named(monkeypatch):
    second = _El(AXRole="AXWindow", AXSubrole="AXStandardWindow", AXTitle="Untitled 2")
    _desktop(monkeypatch, focused_window=second, ids={id(second): OTHER})
    held = axw.keyboard_blocker(TEXTEDIT, DOCUMENT)
    assert held["reason"] == "keyboard_in_another_window" and held["title"] == "Untitled 2"
    assert held["window_id"] == OTHER


def test_a_focused_control_inside_a_sheet_blocks(monkeypatch):
    sheet = _El(AXRole="AXSheet", AXTitle="Replace?")
    for sheet_id in (None, DOCUMENT):          # a sheet may be told by its parent window's id: still a sheet
        _desktop(monkeypatch, focused_window=lambda doc: doc, focused=_El(AXRole="AXButton", AXWindow=sheet),
                 ids={id(sheet): sheet_id})
        held = axw.keyboard_blocker(TEXTEDIT, DOCUMENT)
        assert held["reason"] == "blocked_by_modal_sheet" and held["title"] == "Replace?"


def test_a_focused_control_in_another_window_blocks(monkeypatch):
    elsewhere = _El(AXRole="AXWindow", AXSubrole="AXStandardWindow", AXTitle="Notes")
    _desktop(monkeypatch, focused_window=lambda doc: doc, focused=_El(AXRole="AXTextArea", AXWindow=elsewhere),
             ids={id(elsewhere): OTHER})
    assert axw.keyboard_blocker(TEXTEDIT, DOCUMENT)["reason"] == "keyboard_in_another_window"
    dialog = _El(AXRole="AXWindow", AXSubrole="AXSystemDialog", AXTitle="Allow?")
    _desktop(monkeypatch, focused_window=lambda doc: doc, focused=_El(AXRole="AXButton", AXWindow=dialog),
             ids={id(dialog): OTHER})
    assert axw.keyboard_blocker(TEXTEDIT, DOCUMENT)["reason"] == "blocked_by_modal_sheet"


def test_a_closed_window_is_gone(monkeypatch):
    _desktop(monkeypatch, focused_window=None, present=False)
    assert axw.keyboard_blocker(TEXTEDIT, DOCUMENT)["reason"] == "window_gone"


def test_the_modal_roles_come_from_the_policy_and_its_absence_is_refused(monkeypatch):
    from backend.core import policy_file
    found = axw._keyboard_policy()
    assert "AXSheet" in found["modal_roles"] and "AXDialog" in found["modal_subroles"]
    monkeypatch.setattr(policy_file, "section", lambda name: {})
    with pytest.raises(ValueError):
        axw._keyboard_policy()
    panel = _El(AXRole="AXWindow", AXSubrole="AXStandardWindow", AXTitle="Custom")
    monkeypatch.setattr(policy_file, "section", lambda name: {"keyboard": {
        "modal_roles": ["AXSheet"], "modal_subroles": ["AXStandardWindow"], "menu_roles": ["AXMenu"],
        "menu_item_roles": ["AXMenuItem"], "menu_items_shown": 12, "menu_close_s": 1.0}})
    _desktop(monkeypatch, focused_window=panel, ids={id(panel): OTHER})
    assert axw.keyboard_blocker(TEXTEDIT, DOCUMENT)["reason"] == "blocked_by_modal_sheet"   # read, not written in


# ---------------------------------------------------------------- the worker
def _worker(monkeypatch, *, made, blocker):
    from backend.ghost_hands import cgevent_worker as cw
    monkeypatch.setattr(cw, "_bound_ax_calls", lambda: None)
    monkeypatch.setattr(axw, "make_keyboard_window", lambda pid, wid: made)
    monkeypatch.setattr(axw, "keyboard_blocker", lambda pid, wid: blocker)
    return cw


def test_the_worker_sends_when_the_window_holds_the_keyboard(monkeypatch):
    cw = _worker(monkeypatch, made=True, blocker=None)
    assert cw._keystrokes_to({"cmd": "key", "pid": TEXTEDIT, "window_id": DOCUMENT}) is None


def test_the_worker_refuses_with_what_holds_the_keyboard(monkeypatch):
    held = {"reason": "blocked_by_modal_sheet", "role": "AXWindow", "subrole": "AXDialog", "title": "Open",
            "window_id": OTHER}
    for made in (True, False):
        cw = _worker(monkeypatch, made=made, blocker=held)
        refused = cw._keystrokes_to({"cmd": "key", "pid": TEXTEDIT, "window_id": DOCUMENT})
        assert refused["ok"] is False and refused["reason"] == "blocked_by_modal_sheet"
        assert refused["blocked_by"] == held
        assert refused["error"].startswith("blocked_by_modal_sheet") and '"Open"' in refused["error"]
        assert "AXWindow/AXDialog" in refused["error"]
    other = {"reason": "keyboard_in_another_window", "role": "AXWindow", "subrole": "AXStandardWindow",
             "title": "Untitled 2"}
    cw = _worker(monkeypatch, made=False, blocker=other)
    refused = cw._keystrokes_to({"cmd": "key", "pid": TEXTEDIT, "window_id": DOCUMENT})
    assert refused["reason"] == "keyboard_in_another_window" and '"Untitled 2"' in refused["error"]


def test_the_worker_refuses_when_the_app_will_not_take_the_window_even_with_nothing_named(monkeypatch):
    cw = _worker(monkeypatch, made=False, blocker=None)
    refused = cw._keystrokes_to({"cmd": "key", "pid": TEXTEDIT, "window_id": DOCUMENT})
    assert refused["ok"] is False and refused["reason"] == "keyboard_in_another_window"


def test_the_worker_says_a_closed_window_is_gone(monkeypatch):
    for made, blocker in ((None, None), (True, {"reason": "window_gone", "role": "", "subrole": "", "title": ""})):
        cw = _worker(monkeypatch, made=made, blocker=blocker)
        refused = cw._keystrokes_to({"cmd": "key", "pid": TEXTEDIT, "window_id": DOCUMENT})
        assert refused["gone"] is True and refused["ok"] is False


def test_a_key_the_worker_refuses_is_never_posted(monkeypatch):
    from backend.ghost_hands import cgevent_worker as cw
    posted = []
    monkeypatch.setattr(cw, "_keystrokes_to", lambda cmd: {"ok": False, "reason": "blocked_by_modal_sheet",
                                                           "error": "blocked"})
    monkeypatch.setattr(cw, "_do_key", lambda *a, **k: posted.append(a) or {"ok": True})
    import inspect
    src = inspect.getsource(cw)
    assert 'result = _keystrokes_to(cmd) or _do_key(' in src                # the refusal comes first
    assert (cw._keystrokes_to({}) or cw._do_key("return")) == {"ok": False, "reason": "blocked_by_modal_sheet",
                                                               "error": "blocked"}
    assert posted == []


# ---------------------------------------------------------------- an open menu holds the keyboard (L7)
# Live 2026-11-27: a press on a Notes list row opened its context menu
# (Open Note in New Window / Pin / Lock / ... / Delete), nothing closed it,
# and every key after it went into the menu.
NOTE_MENU = ["Open Note in New Window", "Pin Note", "Lock Note", "", "New Note", "Delete"]


def _menu(titles=NOTE_MENU, title=""):
    return _El(AXRole="AXMenu", AXTitle=title,
               AXChildren=[_El(AXRole="AXMenuItem", AXTitle=t) for t in titles] + [_El(AXRole="AXGroup",
                                                                                         AXTitle="not an item")])


def _app_with(monkeypatch, *, children=(), focused=None, cancel=None):
    """The application element of an app with *children* and *focused*;
    *cancel*: what AXCancel on a menu does (returns the AX error)."""
    app = _El(AXChildren=list(children), AXFocusedUIElement=focused)
    performed = []

    def perform(element, action):
        performed.append((element, action))
        return cancel(app, element, action) if cancel else 0
    monkeypatch.setitem(sys.modules, "ApplicationServices",
                        types.SimpleNamespace(AXUIElementCreateApplication=lambda pid: app,
                                              AXUIElementPerformAction=perform))
    monkeypatch.setattr(axw, "_attr", lambda el, name: getattr(el, "attrs", {}).get(name) if el is not None else None)
    return app, performed


def test_a_context_menu_open_in_the_app_is_read_with_its_items(monkeypatch):
    _app_with(monkeypatch, children=[_El(AXRole="AXMenuBar"), _menu()])
    assert axw.open_menu(TEXTEDIT) == {"role": "AXMenu", "title": "", "items": [
        "Open Note in New Window", "Pin Note", "Lock Note", "New Note", "Delete"]}   # separators and non-items left out


def test_a_menu_is_known_by_its_focused_item_too_and_its_items_named_up_to_the_policy(monkeypatch):
    from backend.core import policy_file
    menu = _menu([f"item {i}" for i in range(30)])
    item = _El(AXRole="AXMenuItem", AXTitle="item 0", AXParent=menu)
    _app_with(monkeypatch, focused=item)
    shown = axw._menu_policy()["menu_items_shown"]
    assert axw.open_menu(TEXTEDIT)["items"] == [f"item {i}" for i in range(shown)]
    keyboard = dict(policy_file.section("app_hands")["keyboard"], menu_items_shown=2)
    monkeypatch.setattr(policy_file, "section", lambda name: {"keyboard": keyboard})
    assert axw.open_menu(TEXTEDIT)["items"] == ["item 0", "item 1"]


def test_no_menu_is_open_when_the_focus_is_in_an_ordinary_control(monkeypatch):
    _app_with(monkeypatch, children=[_El(AXRole="AXMenuBar"), _El(AXRole="AXWindow")],
              focused=_El(AXRole="AXTextArea", AXParent=_menu()))
    assert axw.open_menu(TEXTEDIT) is None
    _app_with(monkeypatch, focused=_El(AXRole="AXMenuItem", AXParent=None))      # an item of no menu
    assert axw.open_menu(TEXTEDIT) is None


def test_the_menu_policy_must_say_what_a_menu_is(monkeypatch):
    from backend.core import policy_file
    keyboard = {k: v for k, v in policy_file.section("app_hands")["keyboard"].items()}
    for missing in ("menu_roles", "menu_item_roles", "menu_items_shown", "menu_close_s"):
        partial = {k: v for k, v in keyboard.items() if k != missing}
        monkeypatch.setattr(policy_file, "section", lambda name, partial=partial: {"keyboard": partial})
        with pytest.raises(ValueError, match=missing):
            axw._menu_policy()
    monkeypatch.setattr(policy_file, "section", lambda name: {"keyboard": dict(keyboard, menu_close_s=True)})
    with pytest.raises(ValueError):
        axw._menu_policy()


def test_an_open_menu_blocks_keys_before_anything_else_and_names_its_items(monkeypatch):
    document = _desktop(monkeypatch, focused_window=lambda doc: doc,
                        focused=lambda doc: _El(AXRole="AXTextArea", AXWindow=doc))
    monkeypatch.setattr(axw, "open_menu", lambda pid: {"role": "AXMenu", "title": "", "items": ["Pin Note", "Delete"]})
    assert axw.keyboard_blocker(TEXTEDIT, DOCUMENT) == {
        "reason": "blocked_by_open_menu", "role": "AXMenu", "subrole": "", "title": "", "items": ["Pin Note", "Delete"]}
    assert document is not None
    monkeypatch.setattr(axw, "window_by_id", lambda pid, wid, strict=False: None)
    assert axw.keyboard_blocker(TEXTEDIT, DOCUMENT)["reason"] == "window_gone"        # a gone window says so first


def test_closing_a_menu_cancels_it_and_watches_it_go(monkeypatch):
    menu = _menu()

    def cancel(app, element, action):
        app.attrs["AXChildren"] = []                       # the app takes the menu down
        return 0
    _, performed = _app_with(monkeypatch, children=[menu], cancel=cancel)
    assert axw.close_menu(TEXTEDIT) == {"closed": True, "reason": ""}
    assert performed == [(menu, "AXCancel")]               # its own cancel: no item chosen, no key


def test_a_menu_that_will_not_close_is_said(monkeypatch):
    from backend.core import policy_file
    keyboard = dict(policy_file.section("app_hands")["keyboard"], menu_close_s=0.05)
    _app_with(monkeypatch, children=[_menu()])
    monkeypatch.setattr(policy_file, "section", lambda name: {"keyboard": keyboard})
    assert axw.close_menu(TEXTEDIT) == {"closed": False, "reason": "still_open"}
    _app_with(monkeypatch, children=[_menu()], cancel=lambda app, element, action: -25205)
    assert axw.close_menu(TEXTEDIT) == {"closed": False, "reason": "cancel_refused"}
    _app_with(monkeypatch)
    assert axw.close_menu(TEXTEDIT) == {"closed": False, "reason": "no_menu"}


def test_the_worker_says_an_open_menu_as_the_reason_nothing_was_sent():
    from backend.ghost_hands import cgevent_worker as cw
    said = cw._blocked_says({"reason": "blocked_by_open_menu", "items": ["Pin Note", "Delete"]})
    assert said.startswith("blocked_by_open_menu: a menu is open in the app (Pin Note, Delete)")
    assert "ax_menu_close" in said and "nothing was sent" in said
    assert "its items unnamed" in cw._blocked_says({"reason": "blocked_by_open_menu", "items": []})


def test_the_worker_closes_the_menu_open_in_the_app(monkeypatch):
    from backend.ghost_hands import cgevent_worker as cw
    bounded = []
    monkeypatch.setattr(cw, "_bound_ax_calls", lambda: bounded.append(1))
    monkeypatch.setattr(cw, "_resolve_pid", lambda cmd: cmd.get("pid"))
    answers = iter([{"closed": True, "reason": ""}, {"closed": False, "reason": "no_menu"},
                    {"closed": False, "reason": "still_open"}, {"closed": False, "reason": "cancel_refused"}])
    monkeypatch.setattr(axw, "close_menu", lambda pid: next(answers))
    assert cw._do_ax_menu_close({"pid": TEXTEDIT}) == {"ok": True, "closed": True}
    assert cw._do_ax_menu_close({"pid": TEXTEDIT}) == {                          # none open: nothing to do
        "ok": True, "closed": False, "reason": "no_menu", "error": "no menu is open in it"}
    assert cw._do_ax_menu_close({"pid": TEXTEDIT}) == {
        "ok": False, "closed": False, "reason": "still_open",
        "error": "the menu was still open after it was told to close"}
    assert cw._do_ax_menu_close({"pid": TEXTEDIT}) == {
        "ok": False, "closed": False, "reason": "cancel_refused", "error": "the menu refused to close"}
    assert bounded == [1, 1, 1, 1]                                               # every Accessibility call bounded
    assert cw._do_ax_menu_close({"app": "Notes"}) == {"ok": False, "error": "Notes is not running"}
    assert cw._do_ax_menu_close({}) == {"ok": False, "error": "that app is not running"}
    assert cw._INPUT_COMMANDS["ax_menu_close"] == "closed"                       # behind the lock rule


def test_the_worker_dispatches_a_menu_close(monkeypatch, capsys):
    import io
    import json
    from backend.ghost_hands import cgevent_worker as cw
    monkeypatch.setattr(cw, "_bound_ax_calls", lambda: None)
    monkeypatch.setattr(cw, "_resolve_pid", lambda cmd: cmd.get("pid"))
    monkeypatch.setattr(axw, "close_menu", lambda pid: {"closed": True, "reason": ""})
    monkeypatch.setitem(sys.modules, "Quartz", types.ModuleType("Quartz"))
    monkeypatch.setattr(cw, "_input_refusal", lambda cmd: None)
    monkeypatch.setattr(cw, "_test_session_refusal", lambda cmd: None)
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"cmd":"ax_menu_close","pid":3}\n'))
    capsys.readouterr()
    cw.main()
    replies = [json.loads(line) for line in capsys.readouterr().out.splitlines()][1:]
    assert [{k: v for k, v in r.items() if k in ("ok", "closed")} for r in replies] == [{"ok": True, "closed": True}]


def test_a_menu_that_closes_a_moment_after_it_is_told_is_seen_closed(monkeypatch):
    """Cancelled, the app takes the menu down on its own time: watched, not
    called still open at the first look."""
    reads = []
    menu = _menu(title="Sam")
    app, _ = _app_with(monkeypatch, children=[menu])
    real = axw._open_menu_element

    def watched(pid):
        reads.append(1)
        if len(reads) > 3:                     # gone at the fourth look
            app.attrs["AXChildren"] = []
        return real(pid)
    monkeypatch.setattr(axw, "_open_menu_element", watched)
    assert axw.open_menu(TEXTEDIT)["title"] == "Sam"
    reads.clear()
    assert axw.close_menu(TEXTEDIT) == {"closed": True, "reason": ""} and len(reads) >= 4

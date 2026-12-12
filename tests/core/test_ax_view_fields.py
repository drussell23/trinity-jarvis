"""The hands' view of a window: what a reader can tell apart, and every place
text can be written -- an empty, unnamed editor included (2026-11-13 23:08:
Notes' new-note body was dropped from the view, and the hands, seeing nowhere
to type "call mom", kept pressing "New Note")."""
from __future__ import annotations

from typing import Any, Dict, List, Sequence

from backend.ghost_hands import cgevent_worker as worker


class _Node:
    def __init__(self, role: str, *, children: Sequence["_Node"] = (), actions=(), settable=(), **attrs: Any):
        self.attrs: Dict[str, Any] = {"AXRole": role, "AXChildren": list(children), **attrs}
        self.actions = list(actions)
        self.settable = set(settable)


class _FakeAX:
    """The few ApplicationServices calls ax_view makes, over _Node trees."""

    def __init__(self, window: _Node):
        self.window = window

    def AXIsProcessTrusted(self):
        return True

    def AXUIElementCreateApplication(self, pid):
        return "app"

    def AXUIElementCreateSystemWide(self):
        return "system"

    def AXUIElementSetMessagingTimeout(self, element, seconds):
        return 0

    def AXUIElementSetAttributeValue(self, element, name, value):
        return 0

    def AXUIElementCopyMultipleAttributeValues(self, node, names, options, _):
        return 0, [node.attrs.get(n) for n in names]

    def AXUIElementCopyActionNames(self, node, _):
        return 0, node.actions

    def AXUIElementIsAttributeSettable(self, node, name, _):
        return 0, name in node.settable


def _view(monkeypatch, window: _Node) -> List[Dict[str, Any]]:
    monkeypatch.setattr(worker, "_ax", lambda: _FakeAX(window))
    monkeypatch.setattr(worker, "_window", lambda app: window)
    out = worker._do_ax_view({"pid": 1, "app": "Notes"})
    assert out["ok"]
    return out["elements"]


def _notes_window() -> _Node:
    body = _Node("AXTextArea", AXRoleDescription="text entry area", AXFocused=True,
                 actions=["AXShowMenu"], settable={"AXValue"})
    new_note = _Node("AXButton", AXRoleDescription="button", AXDescription="New Note", actions=["AXPress"])
    blank_button = _Node("AXButton", AXRoleDescription="button", actions=["AXPress"])
    return _Node("AXWindow", AXTitle="Notes", children=[new_note, blank_button, _Node("AXGroup", children=[body])])


def test_an_empty_unnamed_editor_is_in_the_view_as_a_place_to_write(monkeypatch):
    elements = _view(monkeypatch, _notes_window())
    editors = [e for e in elements if e["kind"] == "text entry area"]
    assert len(editors) == 1
    assert "set" in editors[0]["can"] and editors[0].get("focused") is True


def test_a_control_nobody_can_name_or_write_into_is_still_left_out(monkeypatch):
    elements = _view(monkeypatch, _notes_window())
    assert [e["label"] for e in elements if e["kind"] == "button"] == ["New Note"]


def test_the_editor_reads_as_a_line_the_brain_can_pick():
    from backend.core.app_hands import describe_view

    line = describe_view({"window": "Notes", "elements": [
        {"id": "e3", "kind": "text entry area", "label": "", "can": ["press", "set"], "focused": True}]})
    assert "e3 text entry area [press, set] (focused)" in line


# ------------------------------------------------------------------ what a secret's destination is (0b-2a)
class _Point:
    def __init__(self, x, y):
        self.x, self.y = x, y


class _Size:
    def __init__(self, w, h):
        self.width, self.height = w, h


class _URL:
    def __init__(self, text):
        self.text = text

    def absoluteString(self):
        return self.text


class _PlacedAX(_FakeAX):
    kAXValueCGPointType, kAXValueCGSizeType = "point", "size"

    def AXUIElementCopyAttributeValue(self, node, name, _):
        value = node.attrs.get(name)
        return (0, value) if value is not None else (-25212, None)

    def AXValueGetValue(self, value, kind, _):
        return True, value


def _browser_window() -> _Node:
    page_field = _Node("AXTextField", AXRoleDescription="text field", AXTitle="Verification code",
                       settable={"AXValue"}, AXPosition=_Point(400, 320), AXSize=_Size(220, 28))
    search = _Node("AXTextField", AXRoleDescription="search text field", AXSubrole="AXSearchField",
                   AXPlaceholderValue="Search the site", settable={"AXValue"})
    page = _Node("AXWebArea", AXURL=_URL("https://bank.example/verify"), children=[page_field, search])
    address = _Node("AXTextField", AXRoleDescription="text field", AXDescription="Address and search bar",
                    settable={"AXValue"}, AXPosition=_Point(300, 60), AXSize=_Size(700, 30))
    toolbar = _Node("AXToolbar", children=[address])
    return _Node("AXWindow", AXTitle="Sign in", children=[toolbar, _Node("AXGroup", children=[page])])


def _browser_view(monkeypatch):
    window = _browser_window()
    monkeypatch.setattr(worker, "_ax", lambda: _PlacedAX(window))
    monkeypatch.setattr(worker, "_window", lambda app: window)
    from backend.ghost_hands import ax_windows
    monkeypatch.setattr(ax_windows, "describe_window", lambda pid, w: {"window_id": 3021})
    out = worker._do_ax_view({"pid": 812, "app": "Safari"})
    assert out["ok"]
    return out


def test_a_field_says_its_kind_where_it_is_and_whether_it_is_part_of_the_page(monkeypatch):
    out = _browser_view(monkeypatch)
    by_label = {e["label"]: e for e in out["elements"]}
    page_field = by_label["Verification code"]
    assert page_field["role"] == "AXTextField" and page_field["in_page"] is True
    assert page_field["frame"] == [400, 320, 220, 28]
    address = by_label["Address and search bar"]
    assert "in_page" not in address and address["frame"] == [300, 60, 700, 30]      # the browser's own, not the page's
    assert by_label["Search the site"]["subrole"] == "AXSearchField"
    assert out["url"] == "https://bank.example/verify" and out["window_id"] == 3021 and out["window"] == "Sign in"


def test_a_view_whose_frames_cannot_be_read_still_works(monkeypatch):
    elements = _view(monkeypatch, _notes_window())                                     # the stand-in has no frames
    assert all("frame" not in e for e in elements)


def test_a_pinned_field_is_found_again_until_it_is_gone(monkeypatch):
    out = _browser_view(monkeypatch)
    field = next(e for e in out["elements"] if e["label"] == "Verification code")
    pin = worker._do_ax_pin({"view": out["view"], "id": field["id"]})
    assert pin["ok"] and pin["pin"]
    stale = worker._do_ax_pin({"view": out["view"] - 1, "id": field["id"]})
    assert stale["ok"] is False                                                        # only the current view
    from backend.ghost_hands import ax_windows
    node = worker._PINS[pin["pin"]][0]
    monkeypatch.setattr(ax_windows, "_attr", lambda n, name: {"AXRole": "AXTextField", "AXWindow": "w"}.get(name)
                        if n is node else None)
    monkeypatch.setattr(ax_windows, "frame", lambda n: [410, 330, 220, 28] if n is node else None)  # it scrolled
    monkeypatch.setattr(ax_windows, "describe_window", lambda pid, w: {"window_id": 3021, "frame": [0, 0, 1440, 900]})
    now = worker._do_ax_pinned({"pin": pin["pin"]})
    assert now == {"ok": True, "frame": [410, 330, 220, 28], "pid": 812, "window_id": 3021,
                   "window_frame": [0, 0, 1440, 900], "empty": False}
    monkeypatch.setattr(ax_windows, "_attr", lambda n, name: "w" if name == "AXWindow" else None)
    assert worker._do_ax_pinned({"pin": pin["pin"]})["gone"] is True                  # the field itself is gone
    monkeypatch.setattr(ax_windows, "_attr", lambda n, name: None)                    # the page went away
    assert worker._do_ax_pinned({"pin": pin["pin"]})["gone"] is True
    assert worker._do_ax_unpin({"pin": pin["pin"]}) == {"ok": True}
    assert worker._do_ax_pinned({"pin": pin["pin"]})["gone"] is True


# ------------------------------------------------------------------ whether the window is still at work (0b-2b)
def _busy_out(monkeypatch, window: _Node):
    monkeypatch.setattr(worker, "_ax", lambda: _FakeAX(window))
    monkeypatch.setattr(worker, "_window", lambda app: window)
    out = worker._do_ax_view({"pid": 1, "app": "Safari"})
    assert out["ok"]
    return out


def test_a_spinner_or_a_loading_page_says_the_window_is_busy(monkeypatch):
    spinner = _Node("AXWindow", AXTitle="Loading", children=[_Node("AXGroup", children=[_Node("AXBusyIndicator")])])
    assert _busy_out(monkeypatch, spinner)["busy"] is True
    loading = _Node("AXWindow", AXTitle="Page", children=[_Node("AXWebArea", AXElementBusy=True)])
    assert _busy_out(monkeypatch, loading)["busy"] is True


def test_a_window_at_rest_is_not_busy(monkeypatch):
    assert _busy_out(monkeypatch, _notes_window())["busy"] is False
    loaded = _Node("AXWindow", AXTitle="Page", children=[_Node("AXWebArea", AXElementBusy=False)])
    assert _busy_out(monkeypatch, loaded)["busy"] is False


# ------------------------------------------------------------------ opening a menu is not a press (L7)
# Live 2026-11-27: "press" on a Notes list row -- which offers AXShowMenu and
# no AXPress -- performed AXShowMenu and opened the row's context menu.
class _ActingAX(_FakeAX):
    def __init__(self, window: _Node):
        super().__init__(window)
        self.performed: List[Any] = []

    def AXUIElementPerformAction(self, node, action):
        self.performed.append((node.attrs.get("AXRole"), action))
        return 0


def _notes_sidebar(monkeypatch, menu=None):
    from backend.ghost_hands import ax_windows
    row = _Node("AXRow", AXRoleDescription="row", AXTitle="Sam", actions=["AXShowMenu"], settable={"AXSelected"})
    button = _Node("AXButton", AXRoleDescription="button", AXDescription="New Note",
                   actions=["AXShowMenu", "AXPress"])
    window = _Node("AXWindow", AXTitle="Notes", children=[_Node("AXOutline", AXDescription="Notes",
                                                                children=[row]), button])
    ax = _ActingAX(window)
    monkeypatch.setattr(worker, "_ax", lambda: ax)
    monkeypatch.setattr(worker, "_window", lambda app: window)
    monkeypatch.setattr(ax_windows, "open_menu", lambda pid: menu)
    out = worker._do_ax_view({"pid": 1, "app": "Notes"})
    assert out["ok"]
    return out, ax


def test_a_row_that_only_shows_a_menu_is_selected_never_pressed(monkeypatch):
    out, ax = _notes_sidebar(monkeypatch)
    row = next(e for e in out["elements"] if e["label"] == "Sam")
    assert row["can"] == ["select"]
    done = worker._do_ax_act({"view": out["view"], "id": row["id"], "op": "press"})
    assert done == {"ok": False, "error": "it cannot be pressed"} and ax.performed == []   # no menu opened


def test_a_control_that_presses_is_pressed_not_shown_its_menu(monkeypatch):
    out, ax = _notes_sidebar(monkeypatch)
    button = next(e for e in out["elements"] if e["label"] == "New Note")
    assert "press" in button["can"]
    worker._do_ax_act({"view": out["view"], "id": button["id"], "op": "press"})
    assert ax.performed == [("AXButton", "AXPress")]
    assert worker._PRESS_ACTIONS == ("AXPress", "AXConfirm", "AXPick")


def test_the_view_says_a_menu_open_in_the_app_and_only_then(monkeypatch):
    menu = {"role": "AXMenu", "title": "", "items": ["Pin Note", "Delete"]}
    assert _notes_sidebar(monkeypatch, menu)[0]["menu"] == menu
    assert "menu" not in _notes_sidebar(monkeypatch)[0]
    from backend.ghost_hands import ax_windows

    def unreadable(pid):
        raise RuntimeError("AX error -25204")
    monkeypatch.setattr(ax_windows, "open_menu", unreadable)
    window = _Node("AXWindow", AXTitle="Notes")
    monkeypatch.setattr(worker, "_window", lambda app: window)
    out = worker._do_ax_view({"pid": 1, "app": "Notes"})
    assert out["ok"] and "menu" not in out                                          # unreadable: not said open

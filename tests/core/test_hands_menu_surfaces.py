"""A menu command or shortcut is verified against every surface of the app
it can change, and the work moves there (live-session problem 2).

The 2026-11-24 live session: "File > New" in TextEdit opened a document --
a window that was not the one the hands were reading. Nothing changed in the
window read, so the step was taken for failed and tried again. A command can
open a new window, a new tab inside a window (macOS "Prefer tabs", a
browser), a sheet or panel (Save As, Print, Open), or close a window: each
is evidence, and the hands then read and type into that surface.

Nothing here drives an app: the worker and Accessibility are stand-ins.
"""
from __future__ import annotations

import asyncio
import sys
import types
from typing import Any, Dict, List

import pytest

from backend.core import app_hands as h
from backend.core import ghost_mode
from backend.core.ghost_geometry import GhostGeometry
from backend.ghost_hands import ax_windows as axw
from tests.core.test_app_hands import Actuator, Gate, brain_says, run
from tests.support.words_may_leave import words_may_leave  # noqa: F401 -- a fixture

DOC, NEW, PANEL = 7000, 7100, 7200


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    from backend.core import desktop_open

    async def open_app(name):                                    # the app is "open": no real launcher
        return desktop_open.OpenOutcome(True, "app", name, name.title(), "open -a")
    monkeypatch.setattr(desktop_open, "open_app", open_app)
    monkeypatch.delenv("JARVIS_APP_HANDS_SETTLE_MIN_S", raising=False)
    monkeypatch.setenv("JARVIS_APP_HANDS_SETTLE_S", "0.5")
    h.reset_for_tests()
    yield
    h.reset_for_tests()


def window(window_id, *, title="Untitled", tabs=0, document="", sheets=(), modal=False, frame=(0, 0, 800, 600)):
    return {"window_id": window_id, "title": title, "role": "AXWindow",
            "subrole": "AXDialog" if modal else "AXStandardWindow", "modal": modal, "frame": list(frame),
            "sheets": list(sheets), "tabs": tabs, "document": document}


def surfaces(*windows, front=DOC):
    return {"ok": True, "windows": list(windows), "front": front}


# ---------------------------------------------------------------- what changed
@pytest.mark.parametrize("after,kind,moves_to", [
    (surfaces(window(DOC), window(NEW, title="Untitled 2"), front=NEW), "window", NEW),
    (surfaces(window(DOC, tabs=2), window(NEW, title="Untitled 2", tabs=2), front=NEW), "tab", NEW),   # Prefer tabs
    (surfaces(window(DOC, tabs=3), front=DOC), "tab", DOC),                                            # a browser tab
    (surfaces(window(DOC, document="file:///b.txt"), front=DOC), "tab", DOC),
    (surfaces(window(DOC, sheets=["Save As"]), front=DOC), "sheet", DOC),
    (surfaces(window(DOC), window(PANEL, title="Open", modal=True), front=PANEL), "panel", PANEL),
    (surfaces(window(NEW), front=NEW), "closed", NEW),
    (surfaces(front=None), "closed", None),
])
def test_each_surface_a_command_can_change_is_told(after, kind, moves_to):
    before = surfaces(window(DOC, tabs=2 if kind == "tab" and moves_to == DOC else 0), front=DOC)
    if kind == "closed" and moves_to == NEW:
        before = surfaces(window(DOC), window(NEW), front=DOC)
    change = h.surface_change(before, after)
    assert change is not None and change["kind"] == kind and change["window_id"] == moves_to, change
    assert change["says"]


def test_a_new_window_says_its_title_and_where_it_is():
    change = h.surface_change(surfaces(window(DOC)), surfaces(window(DOC), window(NEW, title="Untitled 2",
                                                                                   frame=(10, 20, 300, 200)),
                                                              front=NEW))
    assert change == {"kind": "window", "window_id": NEW, "frame": [10, 20, 300, 200],
                      "says": 'a new window opened ("Untitled 2")'}


def test_another_window_coming_to_the_front_is_told_and_nothing_else_is_a_change():
    before = surfaces(window(DOC), window(NEW), front=DOC)
    assert h.surface_change(before, surfaces(window(DOC), window(NEW), front=NEW))["kind"] == "front"
    assert h.surface_change(before, surfaces(window(DOC), window(NEW), front=DOC)) is None
    assert h.surface_change(None, before) is None and h.surface_change(before, None) is None


def test_a_second_new_window_not_in_front_is_still_the_new_one():
    change = h.surface_change(surfaces(window(DOC)), surfaces(window(DOC), window(NEW), front=DOC))
    assert change["kind"] == "window" and change["window_id"] == NEW


def test_a_sheet_is_told_before_a_window_that_opened_with_it():
    change = h.surface_change(surfaces(window(DOC)),
                              surfaces(window(DOC, sheets=["Print"]), window(NEW), front=DOC))
    assert change["kind"] == "sheet" and "Print" in change["says"]


# ---------------------------------------------------------------- reading the surfaces
class _El:
    def __init__(self, **attrs):
        self.attrs = attrs


def test_the_surfaces_are_read_from_accessibility(monkeypatch):
    tab = lambda: _El(AXRole="AXRadioButton")                                   # noqa: E731
    group = _El(AXRole="AXTabGroup", AXTabs=[tab(), tab(), _El(AXRole="AXButton")])
    sheet = _El(AXRole="AXSheet", AXTitle="Save As")
    doc = _El(AXRole="AXWindow", AXSubrole="AXStandardWindow", AXTitle="Notes.txt", AXDocument="file:///n.txt",
              AXChildren=[group, sheet, _El(AXRole="AXTextArea")])
    panel = _El(AXRole="AXWindow", AXSubrole="AXDialog", AXTitle="Open")
    ids = {id(doc): DOC, id(panel): PANEL}
    app = _El(AXWindows=[doc, None, panel], AXFocusedWindow=panel)
    monkeypatch.setitem(sys.modules, "ApplicationServices",
                        types.SimpleNamespace(AXUIElementCreateApplication=lambda pid: app))
    monkeypatch.setattr(axw, "_attr", lambda el, name: getattr(el, "attrs", {}).get(name) if el is not None else None)
    monkeypatch.setattr(axw, "describe_window", lambda pid, w: {"window_id": ids.get(id(w)), "frame": [0, 0, 9, 9]})
    found = axw.surfaces(501)
    assert found["front"] == PANEL
    first, second = found["windows"]
    assert first == {"window_id": DOC, "title": "Notes.txt", "role": "AXWindow", "subrole": "AXStandardWindow",
                     "modal": False, "frame": [0, 0, 9, 9], "sheets": ["Save As"], "tabs": 2,
                     "document": "file:///n.txt"}
    assert second["modal"] is True and second["sheets"] == [] and second["tabs"] == 0


def test_the_surface_roles_and_operations_come_from_the_policy(monkeypatch):
    from backend.core import policy_file
    assert "AXTabGroup" in axw._surfaces_policy()["tab_group_roles"]
    assert set(h._surface_ops()) == {"menu", "keys"}
    monkeypatch.setattr(policy_file, "section", lambda name: {})
    with pytest.raises(ValueError):
        axw._surfaces_policy()
    with pytest.raises(ValueError):
        h._surface_ops()


# ---------------------------------------------------------------- the hands, end to end
class SurfacesActuator(Actuator):
    """The worker with the app's surfaces: *surfaces* in order (the last
    standing); ``ax_view`` of a window by its id answers from *windows*."""

    def __init__(self, views, *, surfaces_seen, windows=None, **kw):
        super().__init__(views, **kw)
        self.surfaces_seen, self.windows = list(surfaces_seen), dict(windows or {})

    async def request(self, cmd, *, timeout=None):
        if cmd["cmd"] == "ax_surfaces":
            self.sent.append(dict(cmd))
            return self.surfaces_seen.pop(0) if len(self.surfaces_seen) > 1 else self.surfaces_seen[0]
        if cmd["cmd"] == "ax_view" and cmd.get("window_id") in self.windows:
            self.sent.append(dict(cmd))
            self.view_no += 1
            return {"ok": True, "view": self.view_no, "pid": self.PID, "window_id": cmd["window_id"],
                    "window": "W", **self.windows[cmd["window_id"]]}
        return await super().request(cmd, timeout=timeout)



EDITOR = {"elements": [{"id": "e1", "kind": "text area", "label": "Body", "can": ["set"], "focused": True}]}
BLANK = {"elements": [{"id": "e1", "kind": "text area", "label": "Body", "can": [], "focused": True,
                      "value": ""}]}


def test_file_new_is_seen_in_the_window_it_opened_and_the_work_moves_there():
    act = SurfacesActuator([EDITOR], surfaces_seen=[surfaces(window(DOC)), surfaces(window(DOC), window(NEW),
                                                                                     front=NEW)],
                           windows={NEW: BLANK})
    brain = brain_says({"op": "menu", "path": ["File", "New"]}, {"op": "keys", "keys": "return"},
                       {"op": "done", "summary": "A new document, with a blank line."})
    out = run(act, Gate(), brain, app="textedit", goal="open a new document and press return")
    assert out.ok, out.summary
    assert any("a new window opened" in s for s in out.steps), out.steps
    [key] = [c for c in act.acts() if c["cmd"] == "key"]
    assert key["window_id"] == NEW                                          # typed into the new document
    reads = [c for c in act.sent if c["cmd"] == "ax_view"]
    assert reads[-1].get("window_id") == NEW                                # and read from it


def test_a_sheet_a_command_opened_is_evidence_and_the_window_holding_it_is_read():
    act = SurfacesActuator([EDITOR], surfaces_seen=[surfaces(window(DOC)),
                                                    surfaces(window(DOC, sheets=["Save As"]), front=DOC)],
                           windows={DOC: EDITOR})
    brain = brain_says({"op": "keys", "keys": "cmd+shift+s"}, {"op": "done", "summary": "Save As is open."})
    out = run(act, Gate(), brain, app="textedit", goal="open save as")
    assert out.ok and any("a sheet opened (Save As)" in s for s in out.steps), out.steps


def test_without_the_surfaces_only_the_windows_own_change_counts():
    act = Actuator([EDITOR])            # answers ax_surfaces with nothing to compare
    brain = brain_says({"op": "menu", "path": ["File", "New"]}, {"op": "fail", "summary": "nothing opened"})
    out = run(act, Gate(), brain, app="textedit", goal="open a new document")
    assert any("no change seen in the window" in s for s in out.steps), out.steps


def test_the_surfaces_are_read_only_for_the_operations_the_policy_names():
    act = SurfacesActuator([EDITOR, {"elements": [dict(EDITOR["elements"][0], value="milk")]}],
                           surfaces_seen=[surfaces(window(DOC))])
    brain = brain_says({"op": "type", "id": "e1", "text": "milk", "mode": "replace_all"}, {"op": "done", "summary": "ok"})
    run(act, Gate(), brain, app="textedit", goal="write milk")
    assert not [c for c in act.sent if c["cmd"] == "ax_surfaces"]


# ---------------------------------------------------------------- where the work may move
GHOST = GhostGeometry(9, "JARVIS", (3000, 0, 1920, 1080), (3000, 25, 1920, 1055), 2.0)


def test_on_jarvis_display_only_a_window_on_it_joins_the_tasks_own():
    own = ghost_mode.OwnWindows(DOC)
    run_ = h._Run(ghost_mode.Workspace(True, pid=812, geometry=GHOST, own=own))
    assert not run_.rebind({"window_id": NEW, "frame": [100, 100, 400, 300]})     # on the user's screen
    assert own.all() == [DOC]
    assert run_.rebind({"window_id": NEW, "frame": [3100, 100, 400, 300]})
    assert own.current() == NEW and run_.where() == {"window_id": NEW}
    assert not h._Run(ghost_mode.Workspace(True, pid=812, geometry=GHOST)).rebind(
        {"window_id": NEW, "frame": [3100, 100, 400, 300]})                        # no own windows to join
    assert not run_.rebind({"window_id": PANEL, "frame": None})


def test_a_window_bound_for_good_is_never_moved_from():
    bound = h._Run(ghost_mode.Workspace(False, window_id=DOC))
    assert not bound.rebind({"window_id": NEW}) and bound.where() == {"window_id": DOC}


def test_on_the_users_screen_the_work_moves_and_a_closed_surface_falls_back():
    user = h._Run(ghost_mode.USER)
    assert user.where() == {}
    assert user.rebind({"window_id": NEW}) and user.where() == {"window_id": NEW}
    assert user.rebind({"window_id": None}) and user.where() == {}


def test_when_the_surface_the_work_moved_to_closes_the_apps_window_is_read_again():
    class Closing(SurfacesActuator):
        async def request(self, cmd, *, timeout=None):
            if cmd["cmd"] == "ax_view" and cmd.get("window_id") == NEW and self.closed:
                self.sent.append(dict(cmd))
                return {"ok": False, "gone": True, "error": "window gone"}
            return await super().request(cmd, timeout=timeout)
    act = Closing([EDITOR], surfaces_seen=[surfaces(window(DOC)), surfaces(window(DOC), window(NEW), front=NEW)],
                  windows={NEW: BLANK})
    act.closed = False
    asked = []

    async def brain(messages, tools, caller_id):
        asked.append(messages[1]["content"])
        if len(asked) == 1:
            op = {"op": "menu", "path": ["File", "New"]}
        else:
            act.closed = True
            op = {"op": "done", "summary": "ok"} if len(asked) > 2 else {"op": "keys", "keys": "cmd+w"}
        call = types.SimpleNamespace(name=h.STEP_TOOL, parsed_arguments=lambda: dict(op))
        return "", types.SimpleNamespace(tool_calls=[call])
    run(act, Gate(), brain, app="textedit", goal="open and close a document")
    reads = [c for c in act.sent if c["cmd"] == "ax_view"]
    assert any(c.get("window_id") == NEW for c in reads)
    assert "window_id" not in reads[-1]                     # back to the app's window


def test_of_two_new_windows_the_one_in_front_is_where_the_work_goes():
    third = 7300
    change = h.surface_change(surfaces(window(DOC)), surfaces(window(DOC), window(NEW), window(third), front=third))
    assert change["window_id"] == third
    change = h.surface_change(surfaces(window(DOC)), surfaces(window(DOC), window(NEW), window(third), front=NEW))
    assert change["window_id"] == NEW


def test_a_new_window_with_a_single_tab_is_a_window_not_a_tab():
    change = h.surface_change(surfaces(window(DOC)), surfaces(window(DOC), window(NEW, tabs=1), front=NEW))
    assert change["kind"] == "window"


def test_a_closed_window_with_no_known_front_goes_back_to_the_apps_window():
    change = h.surface_change(surfaces(window(DOC), window(NEW)), surfaces(window(DOC), front=9999))
    assert change["kind"] == "closed" and change["window_id"] is None


def test_a_document_change_alone_is_a_tab_change():
    change = h.surface_change(surfaces(window(DOC, document="file:///a.txt")),
                              surfaces(window(DOC, document="file:///b.txt")))
    assert change["kind"] == "tab" and change["window_id"] == DOC


def test_a_window_bound_for_good_outranks_any_surface():
    bound = h._Run(ghost_mode.Workspace(False, window_id=DOC))
    bound.surface = NEW
    assert bound.where() == {"window_id": DOC}


def test_with_the_surfaces_read_a_change_in_the_window_itself_still_counts():
    act = SurfacesActuator([EDITOR, {"elements": [dict(EDITOR["elements"][0], caret=[1, 0])]}],
                           surfaces_seen=[surfaces(window(DOC))])
    brain = brain_says({"op": "keys", "keys": "return"}, {"op": "done", "summary": "ok"})
    out = run(act, Gate(), brain, app="textedit", goal="press return")
    assert out.ok and any("(the window changed)" in s for s in out.steps), out.steps


def test_surfaces_that_could_not_be_read_are_never_taken_for_every_window_closed():
    act = SurfacesActuator([EDITOR], surfaces_seen=[surfaces(window(DOC)),
                                                    {"ok": False, "error": "Accessibility permission is not granted"}])
    brain = brain_says({"op": "menu", "path": ["File", "New"]}, {"op": "fail", "summary": "nothing"})
    out = run(act, Gate(), brain, app="textedit", goal="open a new document")
    assert not any("a window closed" in s for s in out.steps), out.steps
    assert any("no change seen in the window" in s for s in out.steps), out.steps

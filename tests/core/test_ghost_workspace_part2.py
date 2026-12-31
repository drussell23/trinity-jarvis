"""Ghost Workspace, Part 2: the hands on JARVIS's own display take nothing from the user.

The operator's rules (2026-11-15, docs/architecture/GHOST_WORKSPACE.md): on
the ghost display the hands never take the user's focus, cursor or keyboard;
a window that is not there is refused when the work must be out of sight;
focus taken by JARVIS's app is given back at once, with a brief note; the
last-resort click is posted to the app's window and never touches the
user's cursor (the operator's rule, 2026-11-18). In both places nothing is typed while secure
keyboard entry is on or the screen is locked, and never into a password
field. And the cost rule: the brain's prompt and tool are the same in both
places -- where it works is a per-turn note.

Every test fakes the worker, the brain and the ghost display.
"""
from __future__ import annotations

import asyncio
import inspect
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

from backend.core import app_hands as h
from backend.core import desktop_open, ghost_geometry, ghost_mode
from tests.core.test_app_hands import Actuator, Gate, brain_says
from tests.support.words_may_leave import words_may_leave  # noqa: F401 -- a fixture

ROOT = Path(__file__).resolve().parents[2]
GHOST = ghost_geometry.GhostGeometry(display_id=21, name="JARVIS GHOST", frame=(1440, 0, 1920, 1080),
                                     visible=(1440, 0, 1920, 1080), scale=1.0)
ON_GHOST = [1700, 100, 900, 700]          # a window frame whose centre is on the ghost display
ON_USER = [100, 100, 900, 700]
USER_APP, GHOST_APP = 501, 812

NOTE = {"elements": [
    {"id": "e1", "kind": "button", "label": "New Note", "can": ["press"]},
    {"id": "e2", "kind": "text area", "label": "Body", "can": ["set"]},
    {"id": "e3", "kind": "text field", "label": "Tag", "can": []},
    {"id": "e4", "kind": "text field", "label": "Search", "can": [], "focused": True},
    {"id": "e5", "kind": "secure text field", "label": "Password", "can": ["set"], "secure": True},
    {"id": "e6", "kind": "group", "label": "Canvas", "can": []},
]}
CHANGED = {"elements": [*NOTE["elements"][:1], {**NOTE["elements"][1], "value": "milk"}, *NOTE["elements"][2:]]}


class GhostActuator(Actuator):
    """The worker for an app whose window is at *frame*; the front app as
    *fronts* says, reading by reading (the last one standing)."""

    def __init__(self, views, *, frame=ON_GHOST, fronts=(USER_APP,), **kw) -> None:
        super().__init__(views, **kw)
        self.frame, self.fronts = frame, list(fronts)

    async def request(self, cmd, *, timeout=None):
        if cmd["cmd"] == "ax_window":
            self.sent.append(dict(cmd))
            return {"ok": True, "pid": GHOST_APP, "window": "Notes", "frame": list(self.frame)}
        if cmd["cmd"] == "input_state":
            self.sent.append(dict(cmd))
            front = self.fronts.pop(0) if len(self.fronts) > 1 else self.fronts[0]
            return {**(self.state() if callable(self.state) else self.state), "front_pid": front}
        if cmd["cmd"] == "pid_click":
            self.sent.append(dict(cmd))
            return {"ok": True, "point": [2000, 400], "window_id": 3021, "route": "skylight"}
        return await super().request(cmd, timeout=timeout)

    def of(self, name: str) -> List[Dict[str, Any]]:
        return [c for c in self.sent if c["cmd"] == name]


@pytest.fixture
def ghost(monkeypatch):
    """The ghost display there; opening an app in front is a failure; what is said, recorded."""
    async def current(timeout=None):
        return GHOST

    async def never_open(name):
        raise AssertionError("an app on JARVIS's display was opened in front")
    said: List[str] = []

    async def say(text):
        said.append(text)
    monkeypatch.setattr(ghost_geometry, "current", current)
    monkeypatch.setattr(desktop_open, "open_app", never_open)
    monkeypatch.setattr(ghost_mode, "say", say)
    return said


def run(actuator, brain, *, on_ghost=False, goal="write milk in a new note"):
    return asyncio.run(h.operate("Notes", goal, actuator=actuator, gate=Gate(), brain=brain, on_ghost=on_ghost))


# -- where the hands are working ------------------------------------------------------------------------

def test_the_workspace_is_measured_from_the_window_against_the_ghost_display(ghost):
    on = asyncio.run(ghost_mode.workspace_for(GhostActuator([NOTE]), "Notes"))
    assert on.ghost and on.pid == GHOST_APP and on.within()["frame"] == [1440, 0, 1920, 1080]
    off = asyncio.run(ghost_mode.workspace_for(GhostActuator([NOTE], frame=ON_USER), "Notes"))
    assert not off.ghost and off.why == ""
    required = asyncio.run(ghost_mode.workspace_for(GhostActuator([NOTE], frame=ON_USER), "Notes", require=True))
    assert not required.ghost and "on your screen" in required.why


def test_no_ghost_display_is_the_users_screen_unless_out_of_sight_was_required(monkeypatch):
    async def none(timeout=None):
        return None
    monkeypatch.setattr(ghost_geometry, "current", none)
    assert not asyncio.run(ghost_mode.workspace_for(GhostActuator([NOTE]), "Notes")).ghost
    required = asyncio.run(ghost_mode.workspace_for(GhostActuator([NOTE]), "Notes", require=True))
    assert "not there" in required.why


def test_work_required_out_of_sight_on_a_window_that_is_not_is_refused_untouched(ghost):
    act = GhostActuator([NOTE], frame=ON_USER)
    out = run(act, brain_says({"op": "done", "summary": "x"}), on_ghost=True)
    assert out.ended == h.REFUSED and "out of your sight" in out.summary and act.acts() == []


# -- nothing of the user's is taken ---------------------------------------------------------------------

def test_on_jarviss_display_the_app_is_never_brought_forward_and_fields_are_written_unfocused(ghost):
    act = GhostActuator([NOTE, NOTE, CHANGED])
    brain = brain_says({"op": "press", "id": "e1"}, {"op": "type", "id": "e2", "text": "milk", "mode": "replace_all"},
                       {"op": "done", "summary": "Wrote milk."})
    out = run(act, brain)
    assert out.ok
    assert act.of("ax_front") == []                                           # never brought forward
    writes = [{k: v for k, v in c.items() if k != "view"} for c in act.acts() if c.get("op") == "set"]
    assert writes == [{"cmd": "ax_act", "id": "e2", "op": "set", "text": "milk", "mode": "replace_all",
                       "quiet": True}]
    assert "out of the user's sight" in brain.shown[0]                        # told, per turn


def test_focus_is_refused_and_keystrokes_go_to_the_apps_process_only_into_its_cursor(ghost, monkeypatch):
    monkeypatch.setenv("JARVIS_APP_HANDS_STUCK_STEPS", "10")    # the fake window never changes
    act = GhostActuator([NOTE])
    brain = brain_says({"op": "focus", "id": "e3"}, {"op": "keys", "keys": "cmd+n"},
                       {"op": "type", "id": "e3", "text": "x", "mode": "insert_at_cursor"},
                       {"op": "type", "id": "e4", "text": "milk", "mode": "insert_at_cursor"},
                       {"op": "fail", "summary": "enough"})
    run(act, brain)
    assert not [c for c in act.acts() if c.get("op") == "focus"]
    assert "nothing is focused on JARVIS's own display" in brain.shown[1]
    assert "only into the control that already has the cursor" in brain.shown[3]   # e3 does not have it
    # Into the control with the cursor, of the app's own process, by the one way text is entered there.
    # (the window read: the worker makes it the app's keyboard window first)
    assert act.of("enter_text") == [{"cmd": "enter_text", "text": "milk", "mode": "insert_at_cursor",
                                     "pid": GHOST_APP, "window_id": Actuator.WINDOW_ID}]
    assert act.of("type_unicode") == []
    assert act.of("key") == [{"cmd": "key", "name": "n", "modifiers": ["cmd"], "pid": GHOST_APP,
                              "window_id": Actuator.WINDOW_ID}]
    assert act.of("ax_front") == []


def test_with_no_control_showing_the_cursor_nothing_is_typed_on_jarviss_display(ghost):
    blind = {"elements": [{"id": "e1", "kind": "button", "label": "New Note", "can": ["press"]}]}
    act = GhostActuator([blind])
    brain = brain_says({"op": "type", "id": "focused", "text": "milk", "mode": "replace_all", "expect_kind": "text_field"}, {"op": "fail", "summary": "x"})
    run(act, brain)
    assert act.of("type_unicode") == [] and act.of("enter_text") == []
    assert "no control with the cursor can be read in the window" in brain.shown[1]


def test_focus_taken_by_jarviss_app_is_given_back_at_once_with_a_note(ghost):
    act = GhostActuator([NOTE, CHANGED], fronts=(USER_APP, GHOST_APP, USER_APP))
    brain = brain_says({"op": "press", "id": "e1"}, {"op": "done", "summary": "ok"})
    out = run(act, brain)
    assert act.of("ax_front") == [{"cmd": "ax_front", "pid": USER_APP, "bring": True}]
    assert any("you're back where you were" in s for s in ghost)
    assert "the user's app was given back" in " ".join(out.steps)


def test_when_the_user_changes_apps_themselves_jarvis_follows_instead_of_fighting(ghost):
    other = 777
    act = GhostActuator([NOTE, CHANGED, CHANGED], fronts=(USER_APP, other, other))
    brain = brain_says({"op": "press", "id": "e1"}, {"op": "press", "id": "e1"}, {"op": "done", "summary": "ok"})
    run(act, brain)
    assert act.of("ax_front") == [] and ghost == []


def test_an_unreadable_window_on_jarviss_display_opens_sight_there(ghost):
    """Part 3b: sight works on JARVIS's display (backend.core.sight_on_ghost),
    so an unreadable ghost window opens the fallback -- which looks at that
    display, never the user's (tests/core/test_ghost_workspace_part3b.py)."""
    from backend.core import app_readability

    app_readability.reset_for_tests()
    out = run(GhostActuator([{"elements": []}]), brain_says({"op": "done", "summary": "x"}))
    assert out.ended == h.NO_CONTROLS
    assert app_readability.readable("Notes") is False


# -- the keyboard is never typed into when it is not safe ----------------------------------------------

@pytest.mark.parametrize("where", ["ghost", "user"])
def test_nothing_is_typed_while_secure_entry_is_on_or_the_screen_locked(ghost, monkeypatch, where):
    unsafe = {**Actuator.SAFE, "typing_is_safe": False, "why_not": "1Password has secure keyboard entry on"}
    if where == "user":
        async def opened(name):
            return desktop_open.OpenOutcome(True, "app", name, name.title(), "open -a")
        monkeypatch.setattr(desktop_open, "open_app", opened)
    act = GhostActuator([NOTE], frame=ON_GHOST if where == "ghost" else ON_USER, state=unsafe)
    brain = brain_says({"op": "type", "id": "e4", "text": "milk", "mode": "replace_all"}, {"op": "keys", "keys": "return"},
                       {"op": "fail", "summary": "x"})
    run(act, brain)
    assert act.of("type_unicode") == [] and act.of("key") == []
    assert "secure keyboard entry on, so nothing was typed" in brain.shown[1]
    assert "so nothing was pressed" in brain.shown[2]


def test_nothing_is_ever_written_into_a_password_field(ghost):
    act = GhostActuator([NOTE])
    brain = brain_says({"op": "type", "id": "e5", "text": "hunter2", "mode": "replace_all"}, {"op": "fail", "summary": "x"})
    run(act, brain)
    assert not [c for c in act.acts() if c.get("text") == "hunter2"]
    assert "password field" in brain.shown[1]
    worker = (ROOT / "backend/ghost_hands/cgevent_worker.py").read_text()
    assert '"AXSecureTextField"' in worker and "JARVIS never writes into one" in worker   # the worker refuses too


# -- the last-resort click ------------------------------------------------------------------------------

def test_the_click_is_only_for_jarviss_display(monkeypatch):
    async def opened(name):
        return desktop_open.OpenOutcome(True, "app", name, name.title(), "open -a")
    monkeypatch.setattr(desktop_open, "open_app", opened)
    act = GhostActuator([NOTE], frame=ON_USER)
    brain = brain_says({"op": "click", "id": "e6"}, {"op": "fail", "summary": "x"})
    run(act, brain)
    assert act.of("pid_click") == [] and "only for JARVIS's own display" in brain.shown[1]


def test_a_control_that_can_be_pressed_is_pressed_first_and_clicked_only_when_that_failed(ghost):
    class PressFails(GhostActuator):
        async def request(self, cmd, *, timeout=None):
            if cmd["cmd"] == "ax_act" and cmd.get("op") == "press":
                self.sent.append(dict(cmd))
                return {"ok": False, "error": "the app refused it (AX error -25205)"}
            return await super().request(cmd, timeout=timeout)
    act = PressFails([NOTE])
    brain = brain_says({"op": "click", "id": "e1"}, {"op": "press", "id": "e1"}, {"op": "click", "id": "e1"},
                       {"op": "fail", "summary": "x"})
    run(act, brain)
    assert "can be used directly (press): use that first" in brain.shown[1]
    clicks = act.of("pid_click")
    assert len(clicks) == 1 and clicks[0]["id"] == "e1" and clicks[0]["pid"] == GHOST_APP
    assert clicks[0]["within"]["display_id"] == 21
    assert not {"idle_s", "restore_pid"} & set(clicks[0])                  # nothing of the user's is borrowed


@pytest.mark.parametrize("state", [{"idle_s": 0.0}, {"idle_s": None}])
def test_a_click_takes_nothing_from_a_busy_user_so_it_neither_waits_nor_warns(ghost, state):
    act = GhostActuator([NOTE], state={**Actuator.SAFE, **state})
    run(act, brain_says({"op": "click", "id": "e6"}, {"op": "fail", "summary": "x"}))
    assert len(act.of("pid_click")) == 1 and ghost == []


@pytest.mark.parametrize("state", [{"screen_locked": True}, {"screen_locked": None}, {"ok": False}])
def test_no_click_while_the_screen_is_locked_or_that_is_unknown(ghost, state):
    act = GhostActuator([NOTE], state={**Actuator.SAFE, **state})
    brain = brain_says({"op": "click", "id": "e6"}, {"op": "fail", "summary": "x"})
    run(act, brain)
    assert act.of("pid_click") == [] and "the screen is locked" in brain.shown[1]


# -- the click itself: addressed to one window, the cursor never touched ---------------------------------

APP_WINDOW = {"pid": GHOST_APP, "window_id": 3021, "layer": 0, "alpha": 1.0, "frame": [1700.0, 100.0, 900.0, 700.0]}


class Poster:
    """The window list and the post, scripted."""

    def __init__(self, windows, *, fail_on: str = "") -> None:
        self._windows, self.fail_on = list(windows), fail_on
        self.posts: List[Tuple[str, Any, Dict[str, Any]]] = []

    def windows(self):
        return self._windows

    def post(self, kind, point, **where):
        self.posts.append((kind, point, where))
        if kind == self.fail_on and len([p for p in self.posts if p[0] == kind]) == 1:
            raise OSError("the window server refused it")
        return "skylight"

    def sleep(self, seconds):
        pass


def pid_click(poster, point=(2000.0, 400.0), **kw):
    from backend.ghost_hands.pid_click import click
    return click(poster, GHOST_APP, point, **kw)


def test_a_click_is_posted_to_the_apps_window_at_its_window_local_point():
    p = Poster([APP_WINDOW])
    out = pid_click(p)
    assert out == {"ok": True, "how": "posted", "point": [2000, 400], "window_id": 3021, "pid": GHOST_APP,
                   "route": "skylight"}
    assert [k for k, _, _ in p.posts] == ["down", "up"]
    assert all(w == {"pid": GHOST_APP, "window_id": 3021, "local": (300.0, 300.0)} for _, _, w in p.posts)


def test_a_point_where_another_apps_window_is_in_front_is_not_clicked():
    other = {**APP_WINDOW, "pid": 999, "window_id": 77}
    p = Poster([other, APP_WINDOW])
    out = pid_click(p)
    assert not out["ok"] and "another app's window" in out["error"] and p.posts == []


def test_an_overlay_above_the_windows_and_the_apps_own_popover_are_handled_as_what_they_are():
    overlay = {"pid": 999, "window_id": 5, "layer": 25, "alpha": 1.0, "frame": [0.0, 0.0, 5000.0, 5000.0]}
    popover = {"pid": GHOST_APP, "window_id": 4000, "layer": 101, "alpha": 1.0, "frame": [1900.0, 350.0, 200.0, 100.0]}
    p = Poster([overlay, popover, APP_WINDOW])
    assert pid_click(p)["window_id"] == 4000                               # the app's own menu, in front
    assert pid_click(Poster([overlay, APP_WINDOW]))["window_id"] == 3021  # another's overlay: not what was shown


def test_a_controls_own_window_is_addressed_even_with_another_window_in_front():
    other = {**APP_WINDOW, "pid": 999, "window_id": 77}
    assert pid_click(Poster([other, APP_WINDOW]), window_id=3021)["ok"]
    gone = pid_click(Poster([other]), window_id=3021)
    assert not gone["ok"] and "no longer on the screen" in gone["error"]
    outside = pid_click(Poster([APP_WINDOW]), (10.0, 10.0), window_id=3021)
    assert not outside["ok"] and "not inside" in outside["error"]
    theirs = pid_click(Poster([other]), window_id=77)
    assert not theirs["ok"] and "not the app's" in theirs["error"]


def test_no_window_of_the_app_at_the_point_is_said_and_nothing_is_posted():
    p = Poster([{**APP_WINDOW, "alpha": 0.0}])
    out = pid_click(p)
    assert not out["ok"] and "no window of the app" in out["error"] and p.posts == []


def test_a_fault_with_the_button_down_still_releases_it():
    p = Poster([APP_WINDOW], fail_on="up")
    out = pid_click(p)
    assert not out["ok"] and "the click failed" in out["error"]
    assert [k for k, _, _ in p.posts] == ["down", "up", "up"]


def test_a_window_list_that_cannot_be_read_is_said():
    class Broken(Poster):
        def windows(self):
            raise OSError("no window server")
    out = pid_click(Broken([]))
    assert not out["ok"] and "could not be read" in out["error"]


# -- the worker -----------------------------------------------------------------------------------------

def test_the_worker_sends_keystrokes_to_one_process_and_writes_fields_without_focus():
    from backend.ghost_hands import cgevent_worker as w
    assert "Quartz.CGEventPostToPid(int(pid), event)" in inspect.getsource(w._post)
    act = inspect.getsource(w._do_ax_act)
    assert "if not quiet:" in act and 'if quiet:\n            return {"ok": False' in act
    for fn in (w._do_key, w._do_type_unicode):
        assert "_post(event, pid)" in inspect.getsource(fn)
    assert "_within(cmd" in inspect.getsource(w._do_pid_click)                    # never off the ghost display
    assert "require_inside" in inspect.getsource(w._within)
    click_io = inspect.getsource(w._QuartzPidClickIO)
    for taker in ("CGWarpMouseCursorPosition", "kCGHIDEventTap", "CGEventPost(", "CGAssociateMouseAndMouseCursorPosition"):
        assert taker not in click_io                                              # the cursor is never touched


# -- the cost rule: the same prompt and tool in both places ---------------------------------------------

def test_the_brains_prompt_and_tool_are_the_same_on_either_display(ghost, monkeypatch):
    seen: Dict[str, Any] = {}

    def recording(name):
        brain = brain_says({"op": "done", "summary": "ok"})

        async def wrapped(messages, tools, caller_id):
            seen[name] = (messages[0], tools, messages[1]["content"])
            return await brain(messages, tools, caller_id)
        return wrapped
    run(GhostActuator([NOTE]), recording("ghost"))
    async def opened(name):
        return desktop_open.OpenOutcome(True, "app", name, name.title(), "open -a")
    monkeypatch.setattr(desktop_open, "open_app", opened)
    run(GhostActuator([NOTE], frame=ON_USER), recording("user"))
    assert seen["ghost"][0] == seen["user"][0] and seen["ghost"][1] == seen["user"][1]   # cached front kept
    assert "out of the user's sight" in seen["ghost"][2] and "out of the user's sight" not in seen["user"][2]
    assert "lane.call(" in inspect.getsource(h._default_brain)                 # the voice lane: cache-marked

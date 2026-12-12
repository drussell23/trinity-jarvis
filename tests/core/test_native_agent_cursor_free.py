"""The native-app agent clicks and scrolls without the user's cursor.

It drove a command-line clicker (a real click with the real pointer, wherever
the user had it), fell back to AppleScript's ``click at {x, y}``, and "scrolled" with
an AppleScript command System Events does not have -- reporting the step as
done each time. Now a position is clicked through ``backend.core.cursor_free``
(posted to the app's own window; refused when the window it was read off has
moved since the picture), and what the worker answered is what is said.

No test here runs ``osascript`` or reaches the desktop: the seam and the
process runner are stand-ins.
"""
from __future__ import annotations

import asyncio
import inspect
from typing import Any, Dict, List, Optional, Tuple

import pytest

from backend.core import cursor_free
from backend.ghost_hands import running_apps
from backend.neural_mesh.agents import native_app_control_agent as nac

LOOK = [{"pid": 812, "window_id": 3021, "layer": 0, "alpha": 1.0, "frame": [100.0, 100.0, 800.0, 600.0]}]
DRIFTED = {"ok": False, "refusal": "window_drifted",
           "error": "the window at that point has moved or changed size since it was looked at, "
                    "so nothing was clicked: look again"}


class Desk:
    """What the agent asked the seam for, what the seam answers, and whether
    the last resort (System Events, by description) finds the element."""

    def __init__(self) -> None:
        self.asked: List[Tuple[str, tuple, Dict[str, Any]]] = []
        self.answers: List[Dict[str, Any]] = []
        self.scripts: List[str] = []
        self.described, self.at, self.pid = False, None, 812

    def answer(self) -> Dict[str, Any]:
        return dict(self.answers.pop(0)) if self.answers else {"ok": True, "how": "posted"}


@pytest.fixture
def desk(monkeypatch) -> Desk:
    d = Desk()

    def record(name: str) -> Any:
        async def fn(*args: Any, **kwargs: Any) -> Dict[str, Any]:
            d.asked.append((name, args, kwargs))
            return d.answer()
        return fn

    async def look(**_kw: Any) -> Optional[list]:
        return list(LOOK)

    class Ran:
        def __init__(self, code: int) -> None:
            self.returncode = code

        async def wait(self) -> int:
            return self.returncode

    async def run(*argv: str, **_kw: Any) -> Ran:
        assert argv[0] == "osascript", argv                   # nothing else may be started
        d.scripts.append(argv[-1])
        return Ran(0 if d.described else 1)
    for name in ("click", "scroll"):
        monkeypatch.setattr(cursor_free, name, record(name))
    monkeypatch.setattr(cursor_free, "look", look)
    monkeypatch.setattr(running_apps, "pid_for", lambda app: d.pid)
    monkeypatch.setattr(nac.asyncio, "create_subprocess_exec", run)
    return d


def agent(desk: Desk) -> Any:
    made = nac.NativeAppControlAgent.__new__(nac.NativeAppControlAgent)

    class Resolver:
        async def resolve(self, **_kw: Any) -> Optional[Dict[str, int]]:
            return desk.at
    made._get_resolver = lambda: Resolver()
    return made


def test_an_element_accessibility_finds_is_clicked_where_it_is_now_in_its_own_app(desk):
    desk.at = {"x": 640, "y": 400}
    acted = asyncio.run(agent(desk)._click_element({"element": "Send", "x": 1, "y": 2}, "Notes", seen=LOOK))
    assert acted == nac.Acted(True)
    # Read now, so no picture comes with it; named by pid, so another app's window there takes nothing.
    assert desk.asked == [("click", ((640, 400),), {"pid": 812})] and desk.scripts == []


def test_a_position_read_off_the_picture_goes_with_the_look_taken_with_it(desk):
    acted = asyncio.run(agent(desk)._click_element({"element": "Send", "x": 300, "y": 410}, "Notes", seen=LOOK))
    assert acted.ok and desk.asked == [("click", ((300, 410),), {"pid": 812, "seen": LOOK})]
    desk.asked.clear()
    asyncio.run(agent(desk)._click_element({"element": "Send", "x": 300, "y": 410}, "Notes"))
    assert desk.asked == [("click", ((300, 410),), {"pid": 812})]          # no picture, no look


def test_a_refusal_is_said_and_the_next_way_is_tried_never_the_same_one_again(desk):
    desk.at, desk.answers = {"x": 640, "y": 400}, [dict(DRIFTED, error="another app's window is in front of that "
                                                                         "point, so nothing was clicked"), DRIFTED]
    acted = asyncio.run(agent(desk)._click_element({"element": "Send", "x": 300, "y": 410}, "Notes", seen=LOOK))
    assert not acted.ok and "moved or changed size" in acted.why           # the last refusal, in the worker's words
    assert [name for name, _, _ in desk.asked] == ["click", "click"]        # each way once
    assert len(desk.scripts) == 1 and 'description contains "Send"' in desk.scripts[0]

    desk.asked.clear(); desk.scripts.clear()
    desk.answers, desk.described = [DRIFTED, DRIFTED], True               # System Events presses it by description
    assert asyncio.run(agent(desk)._click_element({"element": "Send", "x": 300, "y": 410}, "Notes")) == nac.Acted(True)


def test_nothing_found_is_said_as_that(desk):
    acted = asyncio.run(agent(desk)._click_element({"element": ""}, "Notes"))
    assert acted == nac.Acted(False, "no way to click it was found") and desk.asked == [] and desk.scripts == []


def test_a_click_a_background_app_may_have_ignored_says_so(desk):
    desk.answers = [{"ok": True, "how": "posted", "may_be_ignored": True}]
    acted = asyncio.run(agent(desk)._click_point(10, 20, "Notes"))
    assert acted.ok and "may ignore it" in acted.why and len(desk.asked) == 1   # done once, not repeated


def test_an_app_that_cannot_be_named_is_clicked_as_whatever_is_at_the_point(desk, monkeypatch):
    desk.pid = None
    asyncio.run(agent(desk)._click_point(10, 20, "Notes"))

    def broken(app: str) -> int:
        raise RuntimeError("no workspace")
    monkeypatch.setattr(running_apps, "pid_for", broken)
    asyncio.run(agent(desk)._click_point(10, 20, "Notes"))
    assert desk.asked == [("click", ((10, 20),), {"pid": None})] * 2


def test_a_scroll_is_the_window_in_front_and_its_outcome_is_the_workers(desk):
    assert asyncio.run(agent(desk)._scroll(" Down ", 5)) == nac.Acted(True)
    assert desk.asked == [("scroll", (None,), {"direction": "down", "amount": 5})]
    desk.answers = [{"ok": False, "error": "no window is in front to scroll, so nothing was scrolled"}]
    refused = asyncio.run(agent(desk)._scroll("up", 3))
    assert not refused.ok and "no window is in front" in refused.why


def test_the_users_screen_takes_the_look_with_its_picture_and_says_what_the_click_came_to(desk):
    made = agent(desk)
    pictures: List[Optional[str]] = ["png"]

    async def shot() -> Optional[str]:
        return pictures[0]
    made._take_screenshot = shot
    screen = nac._UserScreen(made, "Notes")
    assert asyncio.run(screen.look(1.0)) == "png" and screen._seen == LOOK
    desk.answers = [DRIFTED]
    acted = asyncio.run(screen.click({"element": "", "x": 300, "y": 410}))
    assert not acted.ok and "look again" in acted.why
    assert desk.asked == [("click", ((300, 410),), {"pid": 812, "seen": LOOK})]
    assert asyncio.run(screen.scroll("down", 3)) == nac.Acted(True)
    pictures[0] = None                                        # no picture: no look kept from an earlier one
    assert asyncio.run(screen.look(1.0)) is None and screen._seen is None


def test_the_agent_has_no_way_left_to_take_the_cursor():
    source = inspect.getsource(nac)
    # Spelled in halves: the guard (test_nothing_takes_the_cursor) reads this file too.
    for gone in ("cli" + "click", "click " + "at {", "_cg_click", "py" + "autogui", "CGWarp" + "MouseCursorPosition"):
        assert gone not in source, gone
    assert not hasattr(nac.NativeAppControlAgent, "_click")

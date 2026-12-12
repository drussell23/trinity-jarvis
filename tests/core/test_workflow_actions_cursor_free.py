"""Workflow actions never move or click with the user's pointer.

Two of them did. "Check notifications" posted a real click into the hardware
event stream ten points in from the top-right corner of the screen -- where
the clock happened to be drawn -- and the unlock action nudged the pointer a
point "to wake the display" that ``caffeinate -u`` had already woken. Now the
clock is pressed through Accessibility, found by its identifier
(``cursor_free.menu_extra`` -> the worker's ``ax_extra``), and nothing nudges
anything.

Every test fakes the menu bar, the lock and the worker.
"""
from __future__ import annotations

import asyncio
import inspect
from typing import Any, Dict, List

import pytest

from backend.api import action_executors
from backend.core import cursor_free
from backend.ghost_hands import cgevent_worker as worker

CC = "com.apple.controlcenter"


@pytest.fixture
def bar(monkeypatch) -> Dict[str, Any]:
    """Control Center's menu-bar items, the lock, and what was pressed."""
    state: Dict[str, Any] = {"items": [("com.apple.menuextra.wifi", "Wi-Fi", "the wifi item"),
                                       ("com.apple.menuextra.clock", "Clock", "the clock item"),
                                       ("", "", "an unnamed item")],
                             "pressable": True, "pressed": [], "locked": False, "asked": []}

    def extras(bundle: str) -> List[tuple]:
        state["asked"].append(bundle)
        return list(state["items"]) if bundle == CC else []

    def pressed(element: Any) -> bool:
        if state["pressable"]:
            state["pressed"].append(element)
        return state["pressable"]

    def locked(undone: str) -> Any:
        if state["locked"] is False:
            return None
        return {"ok": False, "error": f"the screen is locked (or that cannot be told), so nothing was {undone}"}
    monkeypatch.setattr(worker, "_extras", extras)
    monkeypatch.setattr(worker, "_pressed", pressed)
    monkeypatch.setattr(worker, "_locked_refusal", locked)
    monkeypatch.setattr(worker, "_bound_ax_calls", lambda: None)
    return state


def extra(**cmd: Any) -> Dict[str, Any]:
    return worker._do_ax_extra({"bundle": CC, **cmd})


def test_a_menu_bar_item_is_pressed_by_its_identifier(bar):
    assert extra(identifier="com.apple.menuextra.clock") == {"ok": True, "how": "press",
                                                              "identifier": "com.apple.menuextra.clock"}
    assert bar["pressed"] == ["the clock item"]               # that one, and no other


def test_an_item_that_is_not_there_or_takes_no_press_is_said(bar):
    missing = extra(identifier="com.apple.menuextra.airplay")
    assert not missing["ok"] and "there is no menu-bar item" in missing["error"] and bar["pressed"] == []
    assert not worker._do_ax_extra({"bundle": "com.example.absent", "identifier": "x"})["ok"]
    bar["pressable"] = False
    refused = extra(identifier="com.apple.menuextra.clock")
    assert not refused["ok"] and "does not take a press" in refused["error"]
    for cmd in ({}, {"bundle": CC}, {"identifier": "com.apple.menuextra.clock"}):
        assert "was not given" in worker._do_ax_extra(cmd)["error"]
    assert "" not in [i for i in (extra(identifier="") or {}).get("items", [])]   # an unnamed item is never "found"


def test_nothing_is_pressed_while_the_screen_is_locked_and_the_list_is_only_read(bar):
    bar["locked"] = True
    refused = extra(identifier="com.apple.menuextra.clock")
    assert not refused["ok"] and "locked" in refused["error"] and bar["pressed"] == [] and bar["asked"] == []
    listed = extra(list=True)
    assert listed["ok"] and {"identifier": "com.apple.menuextra.clock", "description": "Clock"} in listed["items"]
    assert bar["pressed"] == []


def test_a_menu_bar_that_cannot_be_read_is_a_refusal(bar, monkeypatch):
    def broken(bundle: str) -> List[tuple]:
        raise OSError("no accessibility")
    monkeypatch.setattr(worker, "_extras", broken)
    out = extra(identifier="com.apple.menuextra.clock")
    assert not out["ok"] and "could not be read" in out["error"]


class Worker:
    def __init__(self, answer: Dict[str, Any]) -> None:
        self.sent: List[Dict[str, Any]] = []
        self.answer = answer

    async def request(self, cmd: Dict[str, Any], **_kw: Any) -> Dict[str, Any]:
        self.sent.append(dict(cmd))
        return dict(self.answer)


def test_the_seam_asks_for_the_item_by_identifier_and_refuses_off_macos(monkeypatch):
    monkeypatch.setattr(cursor_free.sys, "platform", "darwin")
    w = Worker({"ok": True, "how": "press"})
    assert asyncio.run(cursor_free.menu_extra(cursor_free.CLOCK, actuator=w))["ok"]
    assert w.sent == [{"cmd": "ax_extra", "bundle": "com.apple.controlcenter",
                       "identifier": "com.apple.menuextra.clock"}]
    monkeypatch.setattr(cursor_free.sys, "platform", "linux")
    w = Worker({"ok": True})
    out = asyncio.run(cursor_free.menu_extra(cursor_free.CLOCK, actuator=w))
    assert not out["ok"] and "nothing was pressed" in out["error"] and w.sent == []


def test_checking_notifications_presses_the_clock_and_says_what_happened(monkeypatch):
    asked: List[tuple] = []
    answer: Dict[str, Any] = {"ok": True, "how": "press"}

    async def menu_extra(identifier: str, **kwargs: Any) -> Dict[str, Any]:
        asked.append((identifier, kwargs))
        return dict(answer)
    monkeypatch.setattr(cursor_free, "menu_extra", menu_extra)
    checker = action_executors.ResourceCheckerExecutor()
    out = asyncio.run(checker._check_notifications(context=None))
    assert out == {"status": "success", "message": "Notification center opened"}
    # The STATE is asked for (open), on the panel Notification Center draws -- not a toggle.
    assert asked == [("com.apple.menuextra.clock", {"panel": "com.apple.notificationcenterui", "want": "open"})]
    answer.update(how="already")
    assert asyncio.run(checker._check_notifications(context=None))["message"] == "Notification center was already open"
    answer.update(ok=False, error="the screen is locked (or that cannot be told), so nothing was pressed")
    with pytest.raises(Exception, match="Notification check failed: the screen is locked"):
        asyncio.run(checker._check_notifications(context=None))


def test_workflow_actions_have_no_pointer_helper_left():
    source = inspect.getsource(action_executors)
    # Spelled in halves: the guard (test_nothing_takes_the_cursor) reads this file too.
    for gone in ("py" + "autogui", "CGEventCreate" + "MouseEvent", "kCGHID" + "EventTap", "_move_rel", "_click_at",
                 "_screen_size"):
        assert gone not in source, gone
    wake = inspect.getsource(action_executors.SystemUnlockExecutor._wake_display)
    assert "caffeinate" in wake                               # what wakes the display


# -- a panel's STATE, not a toggle ---------------------------------------------------------------------
#
# Measured 2026-11-21: with Notification Center already open, one clock press
# left it open and the next closed it; from inside Control Center's Screen
# Mirroring list, a press goes back to the main panel and a second closes it.

@pytest.fixture
def panel(monkeypatch, bar) -> Dict[str, Any]:
    """The panel the clock opens: showing or not, and what each press does
    to it (a list of outcomes, the last one standing)."""
    state: Dict[str, Any] = {"open": False, "effects": ["toggle"], "presses": 0}

    def pressed(element: Any) -> bool:
        state["presses"] += 1
        effect = state["effects"].pop(0) if len(state["effects"]) > 1 else state["effects"][0]
        if effect == "toggle":
            state["open"] = not state["open"]
        return True
    monkeypatch.setattr(worker, "_pressed", pressed)
    monkeypatch.setattr(worker, "_panels", lambda bundle: ["the panel"] if state["open"] else [])
    monkeypatch.setenv("JARVIS_PANEL_SETTLE_S", "0.2")
    return state


def toward(want: str) -> Dict[str, Any]:
    return extra(identifier="com.apple.menuextra.clock", panel="com.apple.notificationcenterui", want=want)


def test_a_panel_already_as_wanted_is_not_pressed(panel):
    assert toward("closed") == {"ok": True, "how": "already", "open": False} and panel["presses"] == 0
    panel["open"] = True
    assert toward("open") == {"ok": True, "how": "already", "open": True} and panel["presses"] == 0


def test_a_press_is_confirmed_by_the_panel_itself(panel):
    assert toward("open") == {"ok": True, "how": "press", "open": True, "presses": 1} and panel["open"] is True
    assert toward("closed") == {"ok": True, "how": "press", "open": False, "presses": 1} and panel["open"] is False


def test_a_press_the_panel_absorbed_is_followed_by_one_judged_the_same_way(panel):
    panel["open"], panel["effects"] = True, ["absorbed", "toggle"]      # the measured Notification Center case
    assert toward("closed") == {"ok": True, "how": "press", "open": False, "presses": 2}


def test_a_panel_that_never_changes_is_said_and_not_pressed_without_end(panel, monkeypatch):
    panel["effects"] = ["absorbed"]
    out = toward("open")
    assert out["ok"] is False and out["refusal"] == "panel_unchanged" and out["open"] is False
    assert panel["presses"] == 2                                          # JARVIS_PANEL_PRESS_ATTEMPTS
    monkeypatch.setenv("JARVIS_PANEL_PRESS_ATTEMPTS", "1")
    panel["presses"] = 0
    assert toward("open")["refusal"] == "panel_unchanged" and panel["presses"] == 1


def test_a_panel_is_neither_read_nor_pressed_while_locked_and_a_wish_must_be_open_or_closed(panel, bar):
    bar["locked"] = True
    assert "locked" in toward("open")["error"] and panel["presses"] == 0
    assert "locked" in worker._do_ax_extra({"panel": "com.apple.notificationcenterui", "state": True})["error"]
    bar["locked"] = False
    assert "is not open or closed" in toward("ajar")["error"] and panel["presses"] == 0
    assert worker._do_ax_extra({"panel": "com.apple.notificationcenterui", "state": True}) == {"ok": True, "open": False}


def test_a_panel_is_showing_only_when_its_window_is_on_screen_where_accessibility_says(monkeypatch):
    """Not the process (it runs either way), not an Accessibility window
    alone, not a title (localized): a system-dialog window the window server
    has on screen at the same place."""
    import types

    import Quartz

    shown: List[Dict[str, Any]] = []
    windows: List[Any] = []
    monkeypatch.setattr(worker, "_bundle_pids", lambda bundle: [769])
    monkeypatch.setattr(Quartz, "CGWindowListCopyWindowInfo", lambda *a: list(shown))
    fake_as = types.SimpleNamespace(
        AXUIElementCreateApplication=lambda pid: "app",
        AXUIElementCopyAttributeValue=lambda el, name, _: (0, windows) if name == "AXWindows" else (0, el["frame"]))
    monkeypatch.setattr(worker, "_ax", lambda: fake_as)
    monkeypatch.setattr(worker, "_attrs", lambda el, names: {"AXSubrole": el["subrole"]})
    monkeypatch.setattr(worker, "_box", lambda frame: frame)
    full = (0, 0, 1440, 900)
    assert worker._panels("com.apple.notificationcenterui") == []                       # nothing at all
    windows.append({"subrole": "AXSystemDialog", "frame": full})
    assert worker._panels("com.apple.notificationcenterui") == []                       # AX says so; not on screen
    shown.append({"kCGWindowOwnerPID": 769, "kCGWindowAlpha": 1.0,
                  "kCGWindowBounds": {"X": 0, "Y": 0, "Width": 1440, "Height": 900}})
    assert worker._panels("com.apple.notificationcenterui") == [windows[0]]             # both: showing
    windows[0] = {"subrole": "AXNotificationCenterBanner", "frame": full}
    assert worker._panels("com.apple.notificationcenterui") == []                       # another kind of window
    windows[0] = {"subrole": "AXSystemDialog", "frame": full}
    shown[0]["kCGWindowAlpha"] = 0.0
    assert worker._panels("com.apple.notificationcenterui") == []                       # faded out


def test_the_seam_asks_for_a_state_and_reads_one(monkeypatch):
    monkeypatch.setattr(cursor_free.sys, "platform", "darwin")
    w = Worker({"ok": True, "how": "already", "open": True})
    asyncio.run(cursor_free.menu_extra(cursor_free.CLOCK, panel=cursor_free.NOTIFICATION_CENTER, want="open", actuator=w))
    assert w.sent == [{"cmd": "ax_extra", "bundle": "com.apple.controlcenter", "identifier": "com.apple.menuextra.clock",
                       "want": "open", "panel": "com.apple.notificationcenterui"}]
    assert asyncio.run(cursor_free.panel_open(cursor_free.NOTIFICATION_CENTER, actuator=Worker({"ok": True, "open": True}))) is True
    assert asyncio.run(cursor_free.panel_open(cursor_free.NOTIFICATION_CENTER, actuator=Worker({"ok": False, "error": "locked"}))) is None

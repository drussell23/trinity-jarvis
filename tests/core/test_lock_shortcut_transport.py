"""The computer-use lock transport presses the shortcut and is judged by the lock.

It could never work: ``get_computer_use_loop()`` (a plain function) was
awaited, and the TypeError was swallowed, so the transport always said "not
available"; past that, its tools were called as if callable (they are not)
with arguments they do not take; and after the shortcut it slept half a
second and "verified" the lock by taking a screenshot -- ``verified: True``
whenever one was taken. Now the shortcut is pressed through the worker's
keyboard, and the lock itself, waited on, is the answer.

Every test fakes the keyboard and the lock reading; nothing is pressed.
"""
from __future__ import annotations

import asyncio
import inspect
from typing import Any, Dict, List, Optional

import pytest

from backend.core import transport_handlers as th
from backend.intelligence import computer_use_refinements as cur


class Keys:
    def __init__(self, error: Optional[str] = None) -> None:
        self.pressed: List[Dict[str, Any]] = []
        self.error = error

    async def execute_with_timeout(self, **kwargs: Any) -> Any:
        self.pressed.append(kwargs)
        return cur.ToolResult(error=self.error) if self.error else cur.ToolResult(output="done")


@pytest.fixture
def mac(monkeypatch) -> Dict[str, Any]:
    """The lock, reading by reading (the last one stands), and the keyboard."""
    state: Dict[str, Any] = {"locks": [False], "keys": Keys(), "loops": 0}

    def locked() -> Optional[bool]:
        return state["locks"].pop(0) if len(state["locks"]) > 1 else state["locks"][0]

    def loop() -> object:
        state["loops"] += 1
        return object()
    monkeypatch.setattr(th, "_is_locked_now", locked)
    monkeypatch.setattr(cur, "get_computer_use_loop", loop)
    monkeypatch.setattr(cur, "KeyboardTool", lambda: state["keys"])
    monkeypatch.setattr(th, "COMPUTER_USE_ENABLED", True)
    monkeypatch.setattr(th, "_computer_use_initialized", False)
    monkeypatch.setattr(th, "_computer_use_loop", None)
    monkeypatch.setattr(th, "_safety_monitor", None)
    monkeypatch.setenv("JARVIS_LOCK_CONFIRM_S", "0.3")
    monkeypatch.delenv("JARVIS_LOCK_SHORTCUT", raising=False)
    return state


def lock() -> Dict[str, Any]:
    return asyncio.run(th.computer_use_handler("lock_screen", {}))


def test_the_transport_initializes_now(mac):
    assert asyncio.run(th._ensure_computer_use_initialized()) is True and mac["loops"] == 1


def test_the_shortcut_is_pressed_and_the_lock_itself_confirms_it(mac):
    mac["locks"] = [False, False, True]                       # unlocked before; locked once the shortcut lands
    out = lock()
    assert out["success"] is True and out["execution_method"] == "keyboard_shortcut"
    assert out["verification"] == {"verified": True, "expected_state": "locked", "screen_locked": True}
    assert mac["keys"].pressed == [{"action": "press", "keys": ["control", "command", "q"]}]


def test_a_screen_already_locked_is_not_pressed_at(mac):
    mac["locks"] = [True]
    out = lock()
    assert out["success"] is True and out["execution_method"] == "already_locked" and mac["keys"].pressed == []


def test_a_lock_that_never_shows_is_not_reported_done(mac):
    out = lock()
    assert out["success"] is False and out["error"] == "lock_not_confirmed" and "not locked" in out["message"]
    assert out["verification"]["verified"] is False and len(mac["keys"].pressed) == 1


def test_a_lock_that_cannot_be_read_is_said_as_that(mac):
    mac["locks"] = [False, None]
    out = lock()
    assert out["success"] is False and out["verification"]["verified"] is None
    assert "could not be read" in out["message"]


def test_a_shortcut_the_keyboard_refused_is_said(mac):
    mac["keys"] = Keys(error="the worker is not running")
    out = lock()
    assert out["success"] is False and out["error"] == "keyboard_failed" and "worker" in out["message"]


def test_the_shortcut_is_configurable(mac, monkeypatch):
    monkeypatch.setenv("JARVIS_LOCK_SHORTCUT", "control + command + q")
    mac["locks"] = [False, True]
    lock()
    assert mac["keys"].pressed == [{"action": "press", "keys": ["control", "command", "q"]}]


def test_a_keystroke_is_a_press_with_modifiers_or_typed_text(mac):
    out = asyncio.run(th.computer_use_handler("send_keystroke", {"key": "t", "modifiers": ["command"]}))
    assert out["success"] is True
    asyncio.run(th.computer_use_handler("send_keystroke", {"text": "hello"}))
    assert mac["keys"].pressed == [{"action": "press", "keys": ["command", "t"]}, {"action": "type", "text": "hello"}]


def test_a_screen_state_is_read_from_the_lock_not_from_a_screenshot(mac):
    mac["locks"] = [True]
    assert asyncio.run(th._verify_screen_state("locked")) == {"verified": True, "expected_state": "locked",
                                                               "screen_locked": True}
    mac["locks"] = [None]
    assert asyncio.run(th._verify_screen_state("locked"))["verified"] is None


def test_no_fixed_sleep_and_no_call_of_a_tool_object_remain():
    source = inspect.getsource(th)
    for gone in ("await get_computer_use_loop()", "await keyboard(", "await screenshot()", "await screenshot_tool()",
                 "asyncio.sleep(0.5)", "_verify_screen_state_with_screenshot"):
        assert gone not in source, gone

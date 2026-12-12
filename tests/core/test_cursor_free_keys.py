"""cursor_free's keyboard and Accessibility entries: a key combination, a
window's controls, and a press of one of them -- each one request to the
worker, never the pointer. The worker is a stand-in that records requests."""
from __future__ import annotations

import asyncio

import pytest

from backend.core import cursor_free


class Worker:
    def __init__(self, answer=None, error=None):
        self.sent, self.answer, self.error = [], answer, error

    async def request(self, cmd, **_kw):
        self.sent.append(cmd)
        if self.error is not None:
            raise self.error
        return self.answer if self.answer is not None else {"ok": True}


@pytest.fixture(autouse=True)
def on_macos(monkeypatch):
    monkeypatch.setattr(cursor_free, "_unavailable", lambda undone: None)


@pytest.mark.parametrize("combo,expected", [
    ("Return", ("return", [])),
    ("super+Return", ("return", ["cmd"])),
    ("ctrl+shift+Page_Up", ("pageup", ["ctrl", "shift"])),
    ("command + w", ("w", ["cmd"])),
    ("BackSpace", ("backspace", [])),
    ("option+Next", ("pagedown", ["alt"])),
    ("", ("", [])),
])
def test_a_combination_is_spelled_as_the_worker_spells_it(combo, expected):
    assert cursor_free.key_parts(combo) == expected


def test_a_key_is_one_keyboard_request_to_the_app_named():
    worker = Worker()
    assert asyncio.run(cursor_free.key("cmd+shift+n", pid=812, actuator=worker)) == {"ok": True}
    assert worker.sent == [{"cmd": "key", "name": "n", "modifiers": ["cmd", "shift"], "pid": 812}]
    asyncio.run(cursor_free.key("Return", actuator=worker))
    assert worker.sent[-1] == {"cmd": "key", "name": "return"}


def test_no_key_named_presses_nothing_and_a_failing_worker_is_said():
    worker = Worker()
    assert asyncio.run(cursor_free.key("  ", actuator=worker))["ok"] is False and worker.sent == []
    said = asyncio.run(cursor_free.key("return", actuator=Worker(error=RuntimeError("pipe"))))
    assert said == {"ok": False, "error": "the key could not be pressed: RuntimeError"}


def test_off_macos_nothing_is_pressed_and_that_is_said(monkeypatch):
    monkeypatch.setattr(cursor_free, "_unavailable",
                        lambda undone: {"ok": False, "error": f"macOS only, so nothing was {undone}"})
    worker = Worker()
    assert asyncio.run(cursor_free.key("return", actuator=worker))["ok"] is False
    assert asyncio.run(cursor_free.press({"view": 1}, "e1", actuator=worker))["ok"] is False
    assert asyncio.run(cursor_free.view(pid=1, actuator=worker)) is None
    assert worker.sent == []


def test_a_view_is_the_workers_answer_or_none():
    seen = {"ok": True, "view": 4, "elements": [{"id": "e1", "label": "Send", "can": ["press"]}]}
    worker = Worker(seen)
    assert asyncio.run(cursor_free.view(pid=812, actuator=worker)) == seen
    assert worker.sent == [{"cmd": "ax_view", "pid": 812}]
    assert asyncio.run(cursor_free.view(pid=812, actuator=Worker({"ok": False, "error": "no"}))) is None
    assert asyncio.run(cursor_free.view(actuator=worker)) is None and len(worker.sent) == 1   # no app named
    assert asyncio.run(cursor_free.view(pid=1, actuator=Worker(error=OSError("gone")))) is None


def test_a_press_names_the_view_it_was_read_from():
    worker = Worker()
    asyncio.run(cursor_free.press({"ok": True, "view": 4}, "e7", actuator=worker))
    assert worker.sent == [{"cmd": "ax_act", "view": 4, "id": "e7", "op": "press"}]
    said = asyncio.run(cursor_free.press({"view": 4}, "e7", actuator=Worker(error=RuntimeError("x"))))
    assert said["ok"] is False and "could not be pressed" in said["error"]

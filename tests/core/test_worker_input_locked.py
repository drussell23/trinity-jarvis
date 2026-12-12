"""The worker refuses every command that puts input into an app while the
screen is locked or that cannot be told: keys, typed characters, presses
and menu items, as well as clicks at a point.

Nothing reaches the desktop: the worker's handlers are stand-ins that record
being called, its replies are captured, and the lock state is told to it.
"""
from __future__ import annotations

import io
import json
import sys
from types import SimpleNamespace

import pytest

from backend.ghost_hands import cgevent_worker as worker

INPUT = [{"cmd": "key", "name": "return"},
         {"cmd": "type_unicode", "text": "hello"},
         {"cmd": "ax_act", "view": 1, "id": "e1", "op": "press"},
         {"cmd": "ax_act", "view": 1, "id": "e1", "op": "set", "text": "x"},
         {"cmd": "ax_menu", "app": "Notes", "path": ["File", "New Note"]}]


@pytest.fixture
def run(monkeypatch):
    called = []
    for name in ("_do_key", "_do_type_unicode", "_do_ax_act", "_do_ax_menu"):
        monkeypatch.setattr(worker, name, lambda *a, _n=name, **k: called.append(_n) or {"ok": True})
    monkeypatch.setattr(worker, "_keystrokes_to", lambda cmd: None)
    monkeypatch.setitem(sys.modules, "Quartz", SimpleNamespace())

    def go(commands, locked):
        monkeypatch.setattr(worker, "_locked_refusal", lambda undone: None if locked is False else
                            {"ok": False, "error": f"the screen is locked (or that cannot be told), so nothing was {undone}"})
        replies = []
        monkeypatch.setattr(worker, "_respond", replies.append)
        monkeypatch.setattr(sys, "stdin", io.StringIO("".join(json.dumps(c) + "\n" for c in commands)))
        worker.main()
        return replies[1:]                              # after "ready"
    return go, called


@pytest.mark.parametrize("locked", [True, None])          # locked, or it cannot be told
def test_no_input_reaches_an_app_while_the_screen_is_locked_or_unknown(run, locked):
    go, called = run
    replies = go(INPUT, locked)
    assert called == []
    assert all(r["ok"] is False and "locked" in r["error"] for r in replies)
    assert [r["error"].rsplit(" ", 1)[-1] for r in replies] == ["pressed", "typed", "done", "done", "pressed"]


def test_unlocked_the_commands_are_carried_out(run):
    go, called = run
    replies = go(INPUT, False)
    assert called == ["_do_key", "_do_type_unicode", "_do_ax_act", "_do_ax_act", "_do_ax_menu"]
    assert all(r == {"ok": True} for r in replies)


def test_reading_a_menu_is_not_input_and_is_answered_while_locked(run):
    go, called = run
    replies = go([{"cmd": "ax_menu", "app": "Notes", "path": [], "list": True}], True)
    assert called == ["_do_ax_menu"] and replies == [{"ok": True}]


def test_a_reply_keeps_its_request_id(run):
    go, _called = run
    [reply] = go([{"cmd": "key", "name": "return", worker.REQUEST_ID: 7}], True)
    assert reply[worker.REQUEST_ID] == 7 and reply["ok"] is False

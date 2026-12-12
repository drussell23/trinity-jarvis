"""Text is entered one way, and never through the user's clipboard.

Three paths pasted text JARVIS typed -- pbcopy (or pyperclip) then Cmd+V --
and never put the clipboard back: the worker's ``type`` command, the lean
vision loop's ``_cu_type`` and the step executor's ``_clipboard_type``. They
are one: ``cursor_free.enter_text`` -> the worker's ``enter_text``, which
inserts at the caret through Accessibility where the field allows it and
otherwise sends keyboard events carrying the characters.

Nothing here types: the worker's AX and keyboard calls are stand-ins.
"""
from __future__ import annotations

import ast
import asyncio
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend.ghost_hands import cgevent_worker as worker

REPO = Path(__file__).resolve().parents[2]


class Field:
    def __init__(self, *, subrole: str = "", selectable: bool = True, refuse: bool = False):
        self.subrole, self.selectable, self.refuse = subrole, selectable, refuse
        self.inserted: List[str] = []


class AX:
    def __init__(self, field: Any):
        self.field = field
        self.asked_for: List[Any] = []

    def AXUIElementCreateApplication(self, pid):
        self.asked_for.append(("app", pid))
        return "app"

    def AXUIElementCreateSystemWide(self):
        self.asked_for.append(("system",))
        return "system"

    def AXUIElementSetMessagingTimeout(self, element, seconds):
        return 0

    def AXUIElementCopyAttributeValue(self, owner, name, _):
        return (0, self.field) if name == "AXFocusedUIElement" and self.field is not None else (-25212, None)

    def AXUIElementCopyMultipleAttributeValues(self, node, names, options, _):
        return 0, ["AXTextField" if n == "AXRole" else (node.subrole or None) for n in names]

    def AXUIElementIsAttributeSettable(self, node, name, _):
        return 0, node.selectable

    def AXUIElementSetAttributeValue(self, node, name, value):
        if node.refuse:
            return -25200
        node.inserted.append(value)
        return 0


@pytest.fixture
def desk(monkeypatch):
    """The worker with stand-ins: what AX holds, what keys were sent, and the lock."""
    state: Dict[str, Any] = {"keys": [], "locked": False}
    monkeypatch.setattr(worker, "_bound_ax_calls", lambda: None)
    monkeypatch.setattr(worker, "_locked_refusal",
                        lambda undone: {"ok": False, "error": f"locked: nothing was {undone}"} if state["locked"] else None)
    monkeypatch.setattr(worker, "_do_type_unicode", lambda text, pid=None: (state["keys"].append((text, pid)), {"ok": True})[1])

    def with_field(field):
        ax = AX(field)
        monkeypatch.setattr(worker, "_ax", lambda: ax)
        state["ax"] = ax
        return ax
    state["with_field"] = with_field
    return state


def test_text_goes_in_at_the_caret_through_accessibility(desk):
    field = Field()
    ax = desk["with_field"](field)
    done = worker._do_enter_text({"text": "call mom at 5", "pid": 812})
    assert done == {"ok": True, "how": "ax"} and field.inserted == ["call mom at 5"] and desk["keys"] == []
    assert ax.asked_for == [("app", 812)]                            # that app's focused field, not the front one


def test_where_the_field_cannot_take_it_the_characters_are_sent_as_keys(desk):
    for field in (Field(selectable=False), Field(refuse=True), None):
        desk["keys"].clear()
        desk["with_field"](field)
        done = worker._do_enter_text({"text": "héllo ✓", "pid": 812})
        assert done == {"ok": True, "how": "keys"} and desk["keys"] == [("héllo ✓", 812)]


def test_a_password_field_and_a_locked_screen_get_nothing(desk):
    field = Field(subrole="AXSecureTextField")
    desk["with_field"](field)
    done = worker._do_enter_text({"text": "hunter2"})
    assert done["ok"] is False and "password" in done["error"] and field.inserted == [] and desk["keys"] == []
    desk["locked"] = True
    desk["with_field"](Field())
    done = worker._do_enter_text({"text": "anything"})
    assert done["ok"] is False and desk["keys"] == []


def test_the_old_type_command_is_the_same_text_entry(desk, monkeypatch):
    """SilentActuator.type_text still says "type": it no longer pastes."""
    seen = []
    monkeypatch.setattr(worker, "_do_enter_text", lambda cmd: (seen.append(cmd), {"ok": True})[1])
    monkeypatch.setattr(worker, "_keystrokes_to", lambda cmd: None)
    source = (REPO / "backend/ghost_hands/cgevent_worker.py").read_text(encoding="utf-8")
    assert 'elif action in ("enter_text", "type"):' in source


def test_cursor_free_enter_text_asks_the_worker_and_never_raises():
    class Worker:
        def __init__(self, answer=None, error=None):
            self.sent, self.answer, self.error = [], answer, error

        async def request(self, cmd):
            self.sent.append(cmd)
            if self.error:
                raise self.error
            return self.answer
    from backend.core import cursor_free
    ok = Worker({"ok": True, "how": "ax"})
    assert asyncio.run(cursor_free.enter_text("hello", pid=812, actuator=ok)) == {"ok": True, "how": "ax"}
    assert ok.sent == [{"cmd": "enter_text", "text": "hello", "mode": "insert_at_cursor", "pid": 812}]
    broken = Worker(error=BrokenPipeError("worker gone"))
    done = asyncio.run(cursor_free.enter_text("hello", actuator=broken))
    assert done["ok"] is False and "BrokenPipeError" in done["error"]


def test_the_vision_loops_type_through_it_and_say_nothing_of_what_they_typed(monkeypatch, caplog):
    from backend.core import cursor_free
    from backend.vision import lean_loop
    typed = []

    async def enter(text, **_k):
        typed.append(text)
        return {"ok": True, "how": "keys"}
    monkeypatch.setattr(cursor_free, "enter_text", enter)
    loop = lean_loop.LeanVisionLoop.__new__(lean_loop.LeanVisionLoop)
    with caplog.at_level("INFO"):
        assert asyncio.run(loop._cu_type("my secret note")) == (True, None)
    assert typed == ["my secret note"] and "my secret note" not in caplog.text


@pytest.mark.parametrize("rel", ["backend/ghost_hands/cgevent_worker.py", "backend/vision/lean_loop.py",
                                 "backend/vision/loop_step.py", "backend/core/cursor_free.py",
                                 "backend/core/app_hands.py"])
def test_no_typing_path_touches_the_clipboard(rel):
    """Read from the source: no pbcopy, no pyperclip, no NSPasteboard, no
    pasting shortcut in any of the paths that type for the user."""
    tree = ast.parse((REPO / rel).read_text(encoding="utf-8"))
    strings = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    names = {getattr(n, "id", None) or getattr(n, "attr", None) for n in ast.walk(tree)
             if isinstance(n, (ast.Name, ast.Attribute))}
    imported = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))
                for a in n.names} | {(n.module or "").split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    docs = {n.body[0].value.value for n in ast.walk(tree)
            if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.body
            and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
    code_strings = [s for s in strings if s not in docs]
    assert not [s for s in code_strings if s == "pbcopy" or 'keystroke "v" using command down' in s]
    assert "pyperclip" not in imported and "NSPasteboard" not in names and "generalPasteboard" not in names

"""macos_helper.sight_hotkeyd without a window server: its first-line bindings, what it answers per
binding (bound / taken), and a press -- through a fake Carbon. The real registration is measured
live (scripts/probes/hotkey_thread_probe.py --self-test); this pins the protocol around it."""
from __future__ import annotations

import ctypes
import json
from typing import Any, List

import pytest

from backend.macos_helper import sight_hotkeyd as hk


@pytest.fixture
def said(monkeypatch) -> List[dict]:
    lines: List[dict] = []
    monkeypatch.setattr(hk, "emit", lines.append)
    return lines


class Carbon:
    """Carbon's four calls the helper makes, recorded; *statuses* answers each registration."""

    def __init__(self, statuses: List[int], install: int = 0) -> None:
        self.statuses, self.install = list(statuses), install
        self.registered: List[tuple] = []
        self.handler: Any = None
        self.pressed_id = hk.EventHotKeyID(hk.SIGNATURE, 1)

    def GetApplicationEventTarget(self) -> int:
        return 7

    def InstallEventHandler(self, target, handler, count, spec, data, ref) -> int:
        self.handler = handler
        return self.install

    def RegisterEventHotKey(self, key, mods, hotkey_id, target, options, ref) -> int:
        self.registered.append((key, mods, hotkey_id.signature, hotkey_id.id, target))
        return self.statuses.pop(0)

    def GetEventParameter(self, event, name, kind, actual, size, out_size, out) -> int:
        ctypes.memmove(out, ctypes.byref(self.pressed_id), size)
        return 0


def test_the_first_line_names_each_binding() -> None:
    line = json.dumps({"bind": {"stop_looking": [53, 6400], "look_again": [36, 6400]}})
    assert hk._bindings(line) == [("stop_looking", 53, 6400), ("look_again", 36, 6400)]


@pytest.mark.parametrize("line, why", [
    ('{"bind": {}}', "no bindings"), ('{"other": 1}', "no bindings"),
    ('{"bind": {"x": [53]}}', "not \\[key code, modifiers\\]"),
    ('{"bind": {"x": ["53", 6400]}}', "not \\[key code, modifiers\\]"),
    ('{"bind": {"x": 53}}', "not \\[key code, modifiers\\]"),
])
def test_a_first_line_that_binds_nothing_well_is_refused(line: str, why: str) -> None:
    with pytest.raises(ValueError, match=why):
        hk._bindings(line)


def test_each_binding_is_registered_on_the_application_target_and_answered(said) -> None:
    carbon = Carbon([0, -9878])
    hk.register(carbon, [("stop_looking", 53, 6400), ("look_again", 36, 6400)])
    assert carbon.registered == [(53, 6400, hk.SIGNATURE, 1, 7), (36, 6400, hk.SIGNATURE, 2, 7)]
    assert said == [{"event": "bound", "name": "stop_looking"},
                    {"event": "taken", "name": "look_again", "status": -9878}]


def test_a_handler_that_cannot_be_installed_is_raised(said) -> None:
    with pytest.raises(OSError, match="InstallEventHandler failed"):
        hk.register(Carbon([0], install=-50), [("stop_looking", 53, 6400)])
    assert said == []


def test_a_press_is_said_by_its_binding_name(said) -> None:
    carbon = Carbon([0, 0])
    hk.register(carbon, [("stop_looking", 53, 6400), ("look_again", 36, 6400)])
    said.clear()
    carbon.pressed_id = hk.EventHotKeyID(hk.SIGNATURE, 2)
    assert carbon.handler(None, None, None) == 0
    assert said == [{"event": "pressed", "name": "look_again"}]


def test_a_press_of_another_apps_hotkey_is_not_said(said) -> None:
    carbon = Carbon([0])
    hk.register(carbon, [("stop_looking", 53, 6400)])
    said.clear()
    carbon.pressed_id = hk.EventHotKeyID(0x41424344, 1)        # another signature
    carbon.handler(None, None, None)
    carbon.pressed_id = hk.EventHotKeyID(hk.SIGNATURE, 9)      # not one of ours
    carbon.handler(None, None, None)
    assert said == []


def test_a_line_is_one_json_object_flushed_at_once(monkeypatch) -> None:
    """Flushed as written: over the pipe a press must not wait in a buffer."""
    seen: List[str] = []

    class Pipe:
        def write(self, text: str) -> None:
            seen.append(text)

        def flush(self) -> None:
            seen.append("<flush>")
    monkeypatch.setattr(hk.sys, "stdout", Pipe())
    hk.emit({"event": "ready"})
    assert seen == ['{"event": "ready"}\n', "<flush>"]

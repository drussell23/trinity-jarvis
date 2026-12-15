"""The voice-unlock lock probe never takes a picture of the screen.

It once ran ``screencapture -x -c`` as a "lock test": the whole screen went onto the operator's
clipboard on every check (and on every run of this module's tests). Every slow path is driven
here -- no session answer, so each fallback runs -- with every child process recorded, never run.
"""
from __future__ import annotations

import subprocess
import sys
from typing import Any, List

import pytest

from backend.voice_unlock.objc.server import screen_lock_detector as sld


class Ran:
    """subprocess.run as the probe sees it: each argv recorded, a plain 'unlocked' answer."""

    def __init__(self) -> None:
        self.argv: List[List[str]] = []

    def __call__(self, argv: Any, *args: Any, **kwargs: Any) -> subprocess.CompletedProcess:
        self.argv.append([str(a) for a in argv])
        out = "" if kwargs.get("text") else b""
        return subprocess.CompletedProcess(argv, 0, out, out)


@pytest.fixture
def ran(monkeypatch) -> Ran:
    recorder = Ran()
    monkeypatch.setattr(sld.subprocess, "run", recorder)
    monkeypatch.setattr(sld, "_check_cgsession_locked_via_ctypes", lambda: None)
    monkeypatch.setattr(sld, "_get_cgsession_details_via_ctypes", lambda: None)
    monkeypatch.setattr(sld, "_check_session_locked_via_osascript", lambda: False)
    monkeypatch.setattr(sld, "_check_lockscreen_process", lambda: False)
    monkeypatch.setattr(sys, "platform", "darwin")
    return recorder


def _pictures(recorder: Ran) -> List[List[str]]:
    return [argv for argv in recorder.argv if argv and argv[0].rsplit("/", 1)[-1] == "screencapture"]


def test_is_screen_locked_takes_no_picture_on_its_slowest_path(ran: Ran) -> None:
    sld.is_screen_locked()
    assert ran.argv, "the fallbacks did not run: this test would prove nothing"
    assert _pictures(ran) == []


def test_the_state_report_takes_no_picture(ran: Ran) -> None:
    details = sld.get_screen_state_details()
    assert ran.argv and _pictures(ran) == []
    assert "screenCapture" not in details["methods"] and "screenCapture_error" not in details["diagnostics"]


def test_the_module_names_no_capture_command() -> None:
    """Belt and braces against a probe coming back by another spelling (a list, a string, a path)."""
    source = open(sld.__file__, encoding="utf-8").read()
    code = "\n".join(line for line in source.splitlines() if not line.lstrip().startswith("#"))
    assert "screencapture" not in code

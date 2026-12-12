"""Which apps run, and which is in front, are asked of the system each time --
never of AppKit's own copy, which froze at its first answer in a process with
no main run loop (2026-11-14: WhatsApp, opened after the CGEvent worker
started, was "not running" to the hands)."""
from __future__ import annotations

import pathlib
import re
import sys
import types
from typing import Dict, List

import pytest

from backend.ghost_hands import running_apps as ra

REPO = pathlib.Path(__file__).resolve().parents[2]


class _App:
    def __init__(self, pid: int, name: str, *, bundle: str = "", regular: bool = True, active: bool = False):
        self.pid, self.name, self.bundle, self.regular, self.active = pid, name, bundle, regular, active
        self.terminated = False

    def processIdentifier(self):
        return self.pid

    def localizedName(self):
        return self.name

    def activationPolicy(self):
        return 0 if self.regular else 1

    def isActive(self):
        return self.active

    def isTerminated(self):
        return self.terminated

    def bundleURL(self):
        if not self.bundle:
            return None
        return types.SimpleNamespace(lastPathComponent=lambda: self.bundle)


@pytest.fixture
def system(monkeypatch):
    """The process table and LaunchServices, scripted -- and changed between
    askings, as a launch would."""
    table: Dict[int, _App] = {}
    asked: List[int] = []

    def by_pid(pid):
        asked.append(pid)
        return table.get(pid)
    monkeypatch.setitem(sys.modules, "psutil", types.SimpleNamespace(pids=lambda: [0, *table]))
    monkeypatch.setitem(sys.modules, "AppKit", types.SimpleNamespace(
        NSRunningApplication=types.SimpleNamespace(runningApplicationWithProcessIdentifier_=by_pid)))
    return table


def test_an_app_launched_after_the_first_ask_is_found(system):
    system[10] = _App(10, "Notes")
    assert ra.pid_for("WhatsApp") is None
    system[20] = _App(20, "‎WhatsApp", bundle="WhatsApp.app")       # launched now
    assert ra.pid_for("WhatsApp") == 20
    system[20].terminated = True                                         # and quit
    assert ra.pid_for("WhatsApp") is None


def test_the_app_in_front_is_the_one_in_front_now(system):
    system[1] = _App(1, "Terminal", active=True)
    system[2] = _App(2, "Calculator")
    assert ra.frontmost().localizedName() == "Terminal"
    system[1].active, system[2].active = False, True
    assert ra.frontmost().localizedName() == "Calculator"


def test_names_are_matched_as_a_person_says_them(system):
    system[1] = _App(1, "‎WhatsApp", bundle="WhatsApp.app")
    system[2] = _App(2, "AutoFill (‎WhatsApp)", regular=False)
    system[3] = _App(3, "Code", bundle="Visual Studio Code.app")
    system[4] = _App(4, "Google Chrome Helper", regular=False)
    system[5] = _App(5, "Google Chrome", bundle="Google Chrome.app")
    assert ra.pid_for("whatsapp") == 1                 # invisible marks ignored; the app before its helper
    assert ra.pid_for("Visual Studio Code") == 3       # by its bundle's name too
    assert ra.pid_for("chrome") == 5                   # contained: a regular app before a helper
    assert ra.pid_for("") is None and ra.pid_for("Nope") is None


def test_the_shared_lookup_is_the_one_every_caller_uses(system):
    from backend.neural_mesh.agents.accessibility_resolver import pid_for_app

    system[7] = _App(7, "‎WhatsApp")
    assert pid_for_app("WhatsApp") == 7


def test_the_workers_front_check_reads_now_and_waits_on_evidence(system, monkeypatch):
    from backend.ghost_hands import cgevent_worker as worker

    system[1] = _App(1, "Terminal", active=True)
    system[2] = _App(2, "Notes")
    activated: List[int] = []

    class Running:
        @staticmethod
        def runningApplicationWithProcessIdentifier_(pid):
            app = system.get(pid)
            if app is None:
                return None
            # Activation takes effect a moment later, as it does on macOS.
            app.activateWithOptions_ = lambda options: activated.append(pid)
            return app
    monkeypatch.setitem(sys.modules, "AppKit", types.SimpleNamespace(
        NSRunningApplication=Running, NSApplicationActivateIgnoringOtherApps=1))
    readings = []

    def frontmost():
        readings.append(1)
        if activated and len(readings) >= 3:
            system[1].active, system[2].active = False, True
        return next((a for a in system.values() if a.active), None)
    monkeypatch.setattr(ra, "frontmost", frontmost)
    monkeypatch.setenv("JARVIS_AX_ACTIVATE_POLL_S", "0.001")
    assert worker._do_ax_front({"pid": 2}) == {"ok": True, "front": False, "pid": 2}
    assert worker._do_ax_front({"pid": 2, "bring": True}) == {"ok": True, "pid": 2, "front": True}
    assert activated == [2]


def test_nothing_reads_appkits_frozen_copy_of_the_workspace():
    """Only the desktop watcher (it runs AppKit's loop and follows its
    notifications) may read NSWorkspace's running apps or front app."""
    allowed = {"backend/ghost_hands/desktop_watcher.py", "backend/ghost_hands/running_apps.py"}
    pattern = re.compile(r"\.(frontmostApplication|runningApplications)\(\)")
    offenders = []
    for path in (REPO / "backend").rglob("*.py"):
        rel = path.relative_to(REPO).as_posix()
        if rel in allowed or "/tests/" in rel:
            continue
        text = path.read_text(errors="replace")
        for number, line in enumerate(text.splitlines(), 1):
            if pattern.search(line) and not line.lstrip().startswith(("#", "``")):
                offenders.append(f"{rel}:{number}: {line.strip()}")
    assert not offenders, "\n".join(offenders)


def test_the_mac_close_decides_against_the_apps_running_now(system, monkeypatch):
    """2026-11-14 07:06: "close the application for messages" listed nothing
    on a Mac and failed twice -- "nothing open matches" -- with Messages open."""
    import asyncio

    from backend.core import desktop_close

    system[1] = _App(1, "Terminal")
    system[2] = _App(2, "Messages", active=True)
    system[3] = _App(3, "‎WhatsApp")
    system[4] = _App(4, "AutoFill (Messages)", regular=False)
    monkeypatch.setattr(desktop_close, "_IS_WINDOWS", False)
    monkeypatch.setattr(desktop_close, "_IS_MACOS", True)
    assert asyncio.run(desktop_close.open_windows()) == [("Messages", ""), ("Terminal", ""), ("WhatsApp", "")]

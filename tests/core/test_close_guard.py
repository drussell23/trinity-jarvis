"""Closing an app on macOS: one close, graceful, verified, and guarded.

The assistant's three macOS close paths (desktop_close, through
app_closer_enhanced; macos_controller.close_application; and
dynamic_app_controller.close_app_intelligently) escalated from an AppleScript
quit to a Cmd-Q keystroke into whatever was in front, then SIGTERM, SIGKILL
and ``killall -9`` -- an app asking to save was killed, a keystroke meant for
it could land in the user's own window, and nothing stopped one of them
naming JARVIS or macOS itself. Now every path is ``desktop_close.close_mac_sync``:
the application is asked to quit as its own Quit menu would, the close is
verified by asking the system again, an app still running is reported and
never forced, and JARVIS's own processes and the operating system's are left
alone -- as is a process whose identity cannot be read.

No real application is touched: AppKit's ``NSRunningApplication`` and the
running-apps lookup are stood in for.
"""
from __future__ import annotations

import ast
import asyncio
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

from backend.core import desktop_close as dc
from backend.core.process_identity_verifier import ComponentPatternMatcher, is_system_process

ROOT = Path(__file__).resolve().parents[2]


def free_pid(after: int = 0) -> int:
    """A pid no process holds: a stand-in app the desktop guard lets a test
    "quit" (it refuses an app that was running before the session)."""
    import psutil

    taken = set(psutil.pids())
    pid = max(taken) + 10_000 + after
    while pid in taken:
        pid += 1
    return pid


class FakeApp:
    """One running application as LaunchServices answers for it."""

    def __init__(self, pid, name, exe, bundle="com.example.app", quits=True):
        self.pid, self.name, self.exe, self.bundle, self.quits = pid, name, exe, bundle, quits
        self.terminated = False
        self.asked = 0

    def processIdentifier(self):
        return self.pid

    def localizedName(self):
        return self.name

    def bundleIdentifier(self):
        return self.bundle

    def executableURL(self):
        if self.exe is None:
            return None
        return types.SimpleNamespace(path=lambda: self.exe)

    def isTerminated(self):
        return self.terminated

    def activationPolicy(self):
        return 0

    def isActive(self):
        return False

    def terminate(self):
        self.asked += 1
        if self.quits:
            self.terminated = True
        return True


class Desktop:
    """The running applications, and LaunchServices asked about one by pid."""

    def __init__(self, monkeypatch, *apps, target_pid=None, replaced_by=None):
        self.apps = {a.pid: a for a in apps}
        self.replaced_by = replaced_by or {}
        from backend.ghost_hands import running_apps

        first = target_pid if target_pid is not None else (apps[0].pid if apps else None)
        monkeypatch.setattr(running_apps, "pid_for", lambda name: first)
        monkeypatch.setattr(running_apps, "running", lambda: [a for a in self.apps.values() if not a.terminated])
        monkeypatch.setattr(running_apps, "display_name", lambda app: app.name)
        fake = types.ModuleType("AppKit")
        fake.NSRunningApplication = types.SimpleNamespace(runningApplicationWithProcessIdentifier_=self.by_pid)
        monkeypatch.setitem(sys.modules, "AppKit", fake)
        quick_close(monkeypatch)

    def by_pid(self, pid):
        if pid in self.replaced_by and self.apps.get(pid) and self.apps[pid].terminated:
            return self.replaced_by[pid]
        app = self.apps.get(pid)
        return None if app is None or app.terminated else app


def quick_close(monkeypatch, wait=0.2, first=0.01):
    """desktop.close from the policy, short (the file untouched)."""
    from backend.core import policy_file
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda name: dict(real(name), close={
        "wait_max_s": wait, "first_check_s": first}) if name == "desktop" else real(name))


@pytest.fixture
def never_forced(monkeypatch):
    """A close never kills, never runs a command, never types."""
    def refused(*a, **k):
        raise AssertionError(f"a close must never force or script: {a!r}")

    monkeypatch.setattr(os, "kill", refused)
    monkeypatch.setattr(subprocess, "run", refused)
    monkeypatch.setattr(subprocess, "Popen", refused)


def user_app(pid=None, name="TextEdit", **kw):
    return FakeApp(free_pid() if pid is None else pid, name, f"/Applications/{name}.app/Contents/MacOS/{name}", **kw)


# ------------------------------------------------------------------ the close

def test_a_users_app_is_asked_to_quit_and_its_close_is_verified(monkeypatch, never_forced):
    app = user_app()
    Desktop(monkeypatch, app)
    outcome = dc.quit_mac_sync("textedit")
    assert (outcome.ok, outcome.closed, outcome.method, app.asked) == (True, ("TextEdit",), "terminate", 1)
    assert outcome.describe() == "Quit TextEdit -- it is no longer running." and outcome.quit


def test_an_app_still_open_is_reported_never_forced(monkeypatch, never_forced):
    app = user_app(quits=False)
    Desktop(monkeypatch, app)
    outcome = dc.quit_mac_sync("textedit")
    assert (outcome.ok, outcome.closed, outcome.still_open, app.asked) == (False, (), ("TextEdit",), 1)
    assert "may be asking whether to save" in outcome.describe()


def test_every_instance_of_the_app_is_asked(monkeypatch, never_forced):
    one, two = user_app(free_pid(0)), user_app(free_pid(1))
    Desktop(monkeypatch, one, two)
    outcome = dc.quit_mac_sync("textedit")
    assert outcome.ok and (one.asked, two.asked) == (1, 1)


def test_a_pid_taken_by_another_program_after_the_quit_counts_as_gone(monkeypatch, never_forced):
    app = user_app()
    stranger = FakeApp(app.pid, "Other", "/Applications/Other.app/Contents/MacOS/Other", bundle="com.other")
    Desktop(monkeypatch, app, replaced_by={app.pid: stranger})
    assert dc.quit_mac_sync("textedit").closed == ("TextEdit",)


def test_nothing_running_by_that_name(monkeypatch, never_forced):
    Desktop(monkeypatch, target_pid=None)
    outcome = dc.quit_mac_sync("nothing")
    assert (outcome.ok, outcome.error) == (False, "it is not running")


# ------------------------------------------------------------------ the guard

@pytest.mark.parametrize("exe, pid", [
    ("/System/Library/CoreServices/Finder.app/Contents/MacOS/Finder", 600),
    ("/System/Library/CoreServices/Dock.app/Contents/MacOS/Dock", 601),
    ("/usr/libexec/sharingd", 602),
    ("/sbin/launchd", 1),
])
def test_a_process_of_the_operating_system_is_never_asked(monkeypatch, never_forced, exe, pid):
    app = FakeApp(pid, exe.rsplit("/", 1)[-1], exe, bundle="com.apple.x")
    Desktop(monkeypatch, app)
    outcome = dc.quit_mac_sync("x")
    assert app.asked == 0 and outcome.refused == (app.name,) and not outcome.ok
    assert "part of the operating system" in outcome.describe()


def test_jarvis_itself_is_never_asked(monkeypatch, never_forced):
    app = user_app(pid=os.getpid(), name="Terminal")
    Desktop(monkeypatch, app)
    outcome = dc.quit_mac_sync("terminal")
    assert app.asked == 0 and outcome.spared == ("Terminal",) and "JARVIS is running in it" in outcome.describe()


def test_an_app_whose_identity_cannot_be_read_is_left_alone(monkeypatch, never_forced):
    app = FakeApp(free_pid(), "Mystery", None)
    Desktop(monkeypatch, app)
    outcome = dc.quit_mac_sync("mystery")
    assert app.asked == 0 and not outcome.ok and "could not tell what Mystery is" in outcome.describe()


def test_closing_some_while_one_is_unreadable_says_both(monkeypatch, never_forced):
    good, odd = user_app(free_pid(0)), FakeApp(free_pid(1), "TextEdit", None)
    Desktop(monkeypatch, good, odd)
    text = dc.quit_mac_sync("textedit").describe()
    assert text.startswith("Quit TextEdit -- it is no longer running") and "could not tell what TextEdit is" in text


def test_a_failure_inside_is_an_outcome_not_a_raise(monkeypatch, never_forced):
    from backend.ghost_hands import running_apps

    Desktop(monkeypatch, user_app())

    def broken(name):
        raise RuntimeError("LaunchServices said no")

    monkeypatch.setattr(running_apps, "pid_for", broken)
    outcome = dc.quit_mac_sync("textedit")
    assert not outcome.ok and "LaunchServices said no" in outcome.error


# ------------------------------------------------------------------ what counts as the system

@pytest.mark.parametrize("name, exe, pid, system", [
    ("Finder", "/System/Library/CoreServices/Finder.app/Contents/MacOS/Finder", 400, True),
    ("Safari", "/Applications/Safari.app/Contents/MacOS/Safari", 900, False),
    ("x", "/System/Library2/x", 900, False),                 # a path boundary, not a prefix
    ("WindowServer", "/opt/odd/WindowServer", 900, True),     # a system daemon by name
    ("anything", "/Applications/A.app/Contents/MacOS/A", 1, True),
    ("anything", "/Applications/A.app/Contents/MacOS/A", 0, True),
    ("anything", "/Applications/A.app/Contents/MacOS/A", None, True),
])
def test_is_system_process(name, exe, pid, system):
    assert is_system_process(name, exe, pid) is system


def test_the_system_is_read_from_the_one_set_the_verifier_keeps():
    for root in ComponentPatternMatcher.SYSTEM_PATHS:
        assert is_system_process("u", root + "/bin/u", 5000)
    for name in ComponentPatternMatcher.SYSTEM_INDICATORS:
        assert is_system_process(name, "/Applications/x", 5000)


# ------------------------------------------------------------------ every macOS close is the one close

def test_the_controller_closes_through_the_one_close(monkeypatch):
    from backend.system_control import macos_controller as mc

    asked = []
    monkeypatch.setattr(dc, "quit_mac_sync", lambda name: asked.append(name) or dc.CloseOutcome(True, name, ("X",)))
    controller = mc.MacOSController.__new__(mc.MacOSController)
    controller.app_aliases = {"txt": "TextEdit"}
    controller._check_screen_lock_status = lambda: False
    assert controller.close_application("txt") == (True, "Closed X.") and asked == ["TextEdit"]


def test_the_controller_still_refuses_while_the_screen_is_locked(monkeypatch):
    from backend.system_control import macos_controller as mc

    monkeypatch.setattr(dc, "quit_mac_sync", lambda name: pytest.fail("closed while locked"))
    controller = mc.MacOSController.__new__(mc.MacOSController)
    controller.app_aliases = {}
    controller._check_screen_lock_status = lambda: True
    controller._handle_locked_screen_command = lambda op: (False, "the screen is locked")
    assert controller.close_application("TextEdit") == (False, "the screen is locked")


def test_the_dynamic_controller_closes_through_the_one_close(monkeypatch):
    from backend.system_control import dynamic_app_controller as dac

    async def close(target):
        return dc.CloseOutcome(True, target, ("Notes",))

    monkeypatch.setattr(dc, "quit_target", close)                     # closing an application is quitting it
    controller = dac.DynamicAppController.__new__(dac.DynamicAppController)
    assert asyncio.run(controller.close_app_intelligently("notes")) == (True, "Closed Notes.")


def _python_sources():
    listed = subprocess.run(["git", "ls-files", "--", "backend/*.py"], cwd=ROOT, capture_output=True,
                            text=True, check=True).stdout.split()
    return [rel for rel in listed if "/archive/" not in rel and "/tests/" not in rel]


def test_no_macos_close_types_cmd_q_or_kills():
    """A quit is never a Cmd-Q keystroke into the front app (Ctrl-Cmd-Q, the
    lock shortcut, is a different thing) and never a kill by name."""
    found = []
    for rel in _python_sources():
        text = (ROOT / rel).read_text(encoding="utf-8", errors="replace")
        for bad in ('keystroke "q" using command down', 'keystroke "q" using {command down, option down}',
                    "killall -9", "pkill -x '"):
            if bad in text:
                found.append((rel, bad))
    assert found == []


def test_the_old_escalating_closer_is_gone_and_nothing_imports_it():
    assert not (ROOT / "backend/system_control/app_closer_enhanced.py").exists()
    hits = subprocess.run(["git", "grep", "-l", "-E", "app_closer_enhanced|close_app_enhanced", "--", "*.py",
                           ":!" + str(Path(__file__).resolve().relative_to(ROOT))],
                          cwd=ROOT, capture_output=True, text=True).stdout.split()
    assert hits == []


def test_the_close_runs_off_the_event_loop():
    tree = ast.parse((ROOT / "backend/core/desktop_close.py").read_text(encoding="utf-8"))
    close_macos = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "quit_target")
    assert "asyncio.to_thread(quit_mac_sync, target)" in ast.unparse(close_macos)


def test_launchd_is_refused_as_the_systems_even_unread_and_though_it_is_an_ancestor(monkeypatch, never_forced):
    app = FakeApp(1, "launchd", None, bundle="")
    Desktop(monkeypatch, app)
    outcome = dc.quit_mac_sync("launchd")
    assert app.asked == 0 and outcome.refused == ("launchd",) and outcome.spared == ()


def test_jarvis_is_spared_even_when_its_executable_cannot_be_read(monkeypatch, never_forced):
    app = FakeApp(os.getpid(), "Python", None)
    Desktop(monkeypatch, app)
    outcome = dc.quit_mac_sync("python")
    assert app.asked == 0 and outcome.spared == ("Python",) and not outcome.error



# ------------------------------------------------------------------ a test can never quit the operator's apps

def test_every_quit_is_announced_as_an_audit_event_first(monkeypatch, never_forced):
    seen = []
    _HEARD.append(seen)
    try:
        app = user_app()
        Desktop(monkeypatch, app)
        dc.quit_mac_sync("textedit")
    finally:
        _HEARD.remove(seen)
    assert seen == [(app.pid, "TextEdit")] and app.asked == 1


def test_the_test_guard_refuses_to_quit_an_app_older_than_the_session():
    from tests import desktop_guard

    assert desktop_guard.QUIT_EVENT == dc.QUIT_EVENT
    older = os.getppid()                                   # the shell that started pytest: running before it
    why = desktop_guard.quits_the_operators_app((older, "Terminal"))
    assert why and "Terminal" in why
    assert desktop_guard.quits_the_operators_app((free_pid(), "Stand-in")) is None
    assert desktop_guard.quits_the_operators_app(("not a pid",)) is not None


def test_a_refused_quit_asks_nothing_and_says_why(monkeypatch, never_forced):
    from tests import desktop_guard

    app = user_app()
    Desktop(monkeypatch, app)
    monkeypatch.setattr(desktop_guard, "quits_the_operators_app", lambda args: "the operator's own app")
    outcome = dc.quit_mac_sync("textedit")
    desktop_guard.forget(os.environ.get("PYTEST_CURRENT_TEST", "").rsplit(" (", 1)[0])
    assert app.asked == 0 and not outcome.ok and "PermissionError" in outcome.error


_HEARD: list = []


def _listen(event, args):
    if event == dc.QUIT_EVENT:
        for seen in _HEARD:
            seen.append(tuple(args))


sys.addaudithook(_listen)

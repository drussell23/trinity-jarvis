"""A close on macOS closes WINDOWS; only a quit ends an app; what is said is the receipt.

2026-11-25 22:28, "close Messages, do not quit it": the close QUIT Messages
(``NSRunningApplication.terminate``, the only close macOS had), the tool said
"Closed Messages.", and the reply told the user the app had not been quit.
Now a close presses each window's own close button through the CGEvent
worker, confirms the window gone with the window server, reports a window
whose "save changes?" sheet keeps it (never answering it), and says the app
is still running; ``quit_for_user`` is the only thing that quits.

No real window or app is touched: the window server, the worker and AppKit
are stood in for.
"""
from __future__ import annotations

import asyncio
import sys
import types

import pytest

from backend.core import desktop_close as dc

BUNDLE = "com.example.notes"


def quick(monkeypatch, wait=0.2, first=0.01):
    from backend.core import policy_file
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda name: dict(real(name), close={
        "wait_max_s": wait, "first_check_s": first}) if name == "desktop" else real(name))


def free_pid(after=0):
    import psutil
    taken = set(psutil.pids())
    pid = max(taken) + 20_000 + after
    while pid in taken:
        pid += 1
    return pid


class Screen:
    """The window server's list, the worker's answers, and who asked what."""

    def __init__(self, monkeypatch, windows, *, closes=True, asks=None, press=None):
        self.windows = list(windows)                      # dicts: pid, wid, title, program, layer
        self.closes, self.asks, self.press = closes, asks or {}, press or {}
        self.asked = []
        apps = {}
        for w in self.windows:
            apps.setdefault(w["pid"], types.SimpleNamespace(pid=w["pid"], name=w["program"]))
        from backend.ghost_hands import running_apps
        monkeypatch.setattr(running_apps, "regular", lambda: [types.SimpleNamespace(
            processIdentifier=lambda a=a: a.pid, name=a.name) for a in apps.values()])
        monkeypatch.setattr(running_apps, "display_name", lambda app: app.name)
        quartz = types.ModuleType("Quartz")
        quartz.kCGWindowListOptionOnScreenOnly, quartz.kCGWindowListExcludeDesktopElements = 1, 16
        quartz.kCGNullWindowID = 0
        quartz.CGWindowListCopyWindowInfo = lambda _opts, _id: [
            {"kCGWindowOwnerPID": w["pid"], "kCGWindowNumber": w["wid"], "kCGWindowName": w["title"],
             "kCGWindowLayer": w.get("layer", 0)} for w in self.windows]
        monkeypatch.setitem(sys.modules, "Quartz", quartz)
        from backend.core import window_presence
        monkeypatch.setattr(window_presence, "server_record",
                            lambda wid: next(({"kCGWindowNumber": wid} for w in self.windows if w["wid"] == wid),
                                             None))
        monkeypatch.setattr(dc, "_actuator", lambda: self)
        monkeypatch.setattr(dc, "_protected_pids", lambda: set())
        monkeypatch.setattr(dc, "_is_jarvis", lambda pid, protected: pid in self.jarvis)
        self.jarvis = set()
        quick(monkeypatch)

    async def request(self, cmd):
        self.asked.append(dict(cmd))
        if cmd["cmd"] == "window_close":
            reply = self.press.get(cmd["window_id"], {"ok": True, "pressed": True, "reason": ""})
            if reply.get("ok") and self.closes:
                self.windows = [w for w in self.windows if w["wid"] != cmd["window_id"]]
            return reply
        if cmd["cmd"] == "window_asks":
            return {"ok": True, "gone": False, "asks": self.asks.get(cmd["window_id"], "")}
        raise AssertionError(f"unexpected {cmd}")


@pytest.fixture
def never_quits(monkeypatch):
    """A close never quits an app, kills or scripts anything."""
    fake = types.ModuleType("AppKit")

    def refused(*a, **k):
        raise AssertionError("a close must never quit the app")
    fake.NSRunningApplication = types.SimpleNamespace(runningApplicationWithProcessIdentifier_=refused)
    monkeypatch.setitem(sys.modules, "AppKit", fake)
    import os
    import subprocess
    monkeypatch.setattr(os, "kill", refused)
    monkeypatch.setattr(subprocess, "run", refused)


def notes_windows(pid):
    return [{"pid": pid, "wid": 101, "title": "Shopping", "program": "Notes"},
            {"pid": pid, "wid": 102, "title": "Ideas", "program": "Notes"}]


def run(coro):
    return asyncio.run(coro)


# ------------------------------------------------------------------ the close
def test_a_closed_app_name_closes_its_windows_and_the_app_keeps_running(monkeypatch, never_quits):
    pid = free_pid()
    screen = Screen(monkeypatch, notes_windows(pid))
    outcome = run(dc.close_target("notes"))
    assert outcome.ok and outcome.method == dc.WINDOW and not outcome.quit
    assert outcome.closed == ("Shopping", "Ideas") and outcome.running == ("Notes",)
    assert outcome.describe() == 'Closed the windows "Shopping" and "Ideas"; Notes is still running.'
    assert [c["window_id"] for c in screen.asked if c["cmd"] == "window_close"] == [101, 102]


def test_a_window_title_closes_only_that_window(monkeypatch, never_quits):
    pid = free_pid()
    screen = Screen(monkeypatch, notes_windows(pid))
    outcome = run(dc.close_target("Ideas"))
    assert outcome.closed == ("Ideas",) and [w["wid"] for w in screen.windows] == [101]
    assert outcome.describe() == 'Closed the window "Ideas"; Notes is still running.'


def test_a_save_sheet_keeps_the_window_and_is_left_for_the_user(monkeypatch, never_quits):
    pid = free_pid()
    screen = Screen(monkeypatch, notes_windows(pid), closes=False, asks={101: "sheet"})
    outcome = run(dc.close_target("notes"))
    assert not outcome.ok and outcome.still_open == ("Shopping", "Ideas") and outcome.asking == ("Shopping",)
    assert outcome.describe() == ('"Shopping" is asking whether to save -- I left that for you to answer; '
                                  '"Ideas" is still open.')
    presses = [c for c in screen.asked if c["cmd"] == "window_close"]
    assert len(presses) == 2                                           # one press each: the sheet is never answered


def test_a_window_whose_button_cannot_be_pressed_says_why(monkeypatch, never_quits):
    pid = free_pid()
    Screen(monkeypatch, notes_windows(pid),
           press={102: {"ok": False, "pressed": False, "reason": "close_button_disabled"}})
    outcome = run(dc.close_target("notes"))
    assert not outcome.ok and outcome.closed == ("Shopping",) and "Ideas: close_button_disabled" in outcome.error
    assert outcome.describe().endswith("Ideas: close_button_disabled.")


def test_a_worker_that_cannot_answer_is_a_failure_said(monkeypatch, never_quits):
    pid = free_pid()
    Screen(monkeypatch, notes_windows(pid)[:1], press={101: {"ok": False, "error": "worker down"}})
    outcome = run(dc.close_target("Shopping"))
    assert not outcome.ok and outcome.error == "Shopping: worker down"


def test_nothing_on_the_screen_matches(monkeypatch, never_quits):
    Screen(monkeypatch, notes_windows(free_pid()))
    outcome = run(dc.close_target("Spreadsheet of doom"))
    assert not outcome.ok and outcome.method == dc.WINDOW
    assert outcome.describe() == "Could not close Spreadsheet of doom: no window open on the screen matches it."


def test_jarvis_own_window_is_spared(monkeypatch, never_quits):
    pid = free_pid()
    screen = Screen(monkeypatch, [{"pid": pid, "wid": 7, "title": "jarvis -- zsh", "program": "Terminal"}])
    screen.jarvis = {pid}
    outcome = run(dc.close_target("terminal"))
    assert outcome.spared == ("jarvis -- zsh",) and not [c for c in screen.asked if c["cmd"] == "window_close"]


def test_an_untitled_window_is_named_by_its_app(monkeypatch, never_quits):
    pid = free_pid()
    Screen(monkeypatch, [{"pid": pid, "wid": 9, "title": "", "program": "Calculator"}])
    outcome = run(dc.close_target("calculator"))
    assert outcome.closed == ("Calculator",) and outcome.running == ("Calculator",)


def test_every_window_close_is_announced_as_an_audit_event_first(monkeypatch, never_quits):
    pid = free_pid()
    Screen(monkeypatch, notes_windows(pid)[:1])
    seen = []

    def hook(event, args):
        if event == dc.WINDOW_CLOSE_EVENT:
            seen.append(args)
    sys.addaudithook(hook)
    run(dc.close_target("Shopping"))
    assert (pid, 101, "Shopping") in seen


def test_the_window_server_list_holds_only_the_ordinary_windows_of_a_persons_apps(monkeypatch):
    pid = free_pid()
    screen = Screen(monkeypatch, notes_windows(pid))
    screen.windows.append({"pid": pid, "wid": 103, "title": "menu", "program": "Notes", "layer": 25})
    screen.windows.append({"pid": free_pid(1), "wid": 104, "title": "a helper", "program": ""})
    listed = dc._mac_windows()
    assert [(w.hwnd, w.title, w.program, w.pid) for w in listed] == [(101, "Shopping", "Notes", pid),
                                                                       (102, "Ideas", "Notes", pid)]


def test_on_a_mac_the_open_list_holds_apps_and_their_titled_windows(monkeypatch):
    pid = free_pid()
    Screen(monkeypatch, notes_windows(pid) + [{"pid": pid, "wid": 105, "title": "", "program": "Notes"}])
    assert dc._mac_programs() == [("Notes", ""), ("Notes", "Shopping"), ("Notes", "Ideas")]


# ------------------------------------------------------------------ the receipt
@pytest.mark.parametrize("outcome, said", [
    (dc.CloseOutcome(True, "x", closed=("Messages",), method=dc.QUIT), "Quit Messages -- it is no longer running."),
    (dc.CloseOutcome(False, "x", still_open=("Messages",), method=dc.QUIT),
     "Messages is still running -- it may be asking whether to save."),
    (dc.CloseOutcome(True, "x", closed=("Chat",), running=("Messages",), method=dc.WINDOW),
     'Closed the window "Chat"; Messages is still running.'),
    (dc.CloseOutcome(True, "x", closed=("Chat",), method=dc.WINDOW), 'Closed the window "Chat".'),
    (dc.CloseOutcome(True, "x", closed=("Firefox",), method="wm_close"), "Closed Firefox."),
    (dc.CloseOutcome(False, "x", error="nothing open matches it"), "Could not close x: nothing open matches it."),
])
def test_the_receipt_says_what_was_done_and_nothing_else(outcome, said):
    assert outcome.describe() == said


def test_a_quit_is_a_quit_only_when_something_quit():
    assert dc.CloseOutcome(True, "x", closed=("A",), method=dc.QUIT).quit
    assert not dc.CloseOutcome(False, "x", method=dc.QUIT).quit
    assert not dc.CloseOutcome(True, "x", closed=("A",), method=dc.WINDOW).quit


# ------------------------------------------------------------------ the quit
def test_a_quit_on_a_mac_asks_the_app_to_quit(monkeypatch):
    monkeypatch.setattr(dc, "_IS_MACOS", True)
    monkeypatch.setattr(dc, "quit_mac_sync", lambda target: dc.CloseOutcome(True, target, ("Messages",), method=dc.QUIT))
    outcome = run(dc.quit_target(" Messages "))
    assert outcome.quit and outcome.target == "Messages"


def test_a_quit_elsewhere_is_the_programs_close(monkeypatch):
    monkeypatch.setattr(dc, "_IS_MACOS", False)

    async def close(target):
        return dc.CloseOutcome(True, target, ("Firefox",), method="wm_close")
    monkeypatch.setattr(dc, "close_target", close)
    assert run(dc.quit_target("firefox")).closed == ("Firefox",)


def test_a_quit_of_nothing_and_a_quit_that_fails_are_outcomes(monkeypatch):
    assert run(dc.quit_target("  ")).error == "nothing was named to quit"
    monkeypatch.setattr(dc, "_IS_MACOS", True)

    def broken(_t):
        raise RuntimeError("AppKit gone")
    monkeypatch.setattr(dc, "quit_mac_sync", broken)
    assert run(dc.quit_target("x")).error == "RuntimeError: AppKit gone"


def test_a_close_on_a_mac_never_reaches_the_quit(monkeypatch):
    monkeypatch.setattr(dc, "_IS_MACOS", True)
    monkeypatch.setattr(dc, "_IS_WINDOWS", False)
    monkeypatch.setattr(dc, "quit_mac_sync", lambda t: pytest.fail("a close quit the app"))

    async def windows(target):
        return dc.CloseOutcome(True, target, ("W",), method=dc.WINDOW)
    monkeypatch.setattr(dc, "_close_macos", windows)
    assert run(dc.close_target("Messages")).method == dc.WINDOW


# ------------------------------------------------------------------ the policy
def test_the_close_waits_are_the_policys():
    assert dc._close_wait_s() > 0 and dc._close_poll_s() > 0


@pytest.mark.parametrize("close", [None, {}, {"wait_max_s": 5}, {"wait_max_s": 0, "first_check_s": 0.1},
                                   {"wait_max_s": 5, "first_check_s": -1}, {"wait_max_s": "x", "first_check_s": 1}])
def test_a_close_with_no_policy_wait_is_refused_not_guessed(monkeypatch, close):
    from backend.core import policy_file
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section",
                        lambda name: dict(real(name), close=close) if name == "desktop" else real(name))
    with pytest.raises(ValueError):
        dc._close_wait_s()


# ------------------------------------------------------------------ the capabilities
def bound(monkeypatch, windows, closed):
    from backend.core import desktop_close
    from backend.core import runtime_task_orchestrator as rto

    async def open_windows():
        return windows

    async def close(target):
        closed.append(("close", target))
        return dc.CloseOutcome(True, target, closed=("Chat",), running=("Messages",), method=dc.WINDOW)

    async def quitting(target):
        closed.append(("quit", target))
        return dc.CloseOutcome(True, target, closed=(target,), method=dc.QUIT)
    monkeypatch.setattr(desktop_close, "open_windows", open_windows)
    monkeypatch.setattr(desktop_close, "close_target", close)
    monkeypatch.setattr(desktop_close, "quit_target", quitting)
    from backend.core import spoken_names
    monkeypatch.setattr(spoken_names, "unsaid", lambda target: "")

    seen = []

    class Prime:
        async def generate(self, prompt, **_):
            seen.append(prompt)
            return types.SimpleNamespace(content='{"close": "Messages"}')
    return rto.RuntimeTaskOrchestrator(prime_client=Prime()), seen


def test_close_for_user_closes_windows_and_says_the_app_is_still_running(monkeypatch):
    done = []
    orch, _ = bound(monkeypatch, [("Messages", ""), ("Messages", "Chat")], done)
    result = run(orch._dispatch_to_close("close Messages but do not quit it", {}))
    assert done == [("close", "Messages")] and "quit" not in result
    assert result["result"] == 'Closed the window "Chat"; Messages is still running.'
    assert result["running"] == ["Messages"] and result["asking"] == [] and result["success"]


def test_quit_for_user_quits_and_chooses_among_apps_only(monkeypatch):
    done = []
    orch, prompts = bound(monkeypatch, [("Messages", ""), ("Messages", "Chat"), ("Notes", "Ideas")], done)
    result = run(orch._dispatch_to_quit("quit Messages", {}))
    assert done == [("quit", "Messages")] and result["quit"] == ["Messages"]
    assert result["result"] == "Quit Messages -- it is no longer running."
    assert "window: Chat" not in prompts[0] and "program: Notes | window: \n" in prompts[0] + "\n"


def test_a_quit_with_nothing_to_quit_says_quit(monkeypatch):
    done = []
    orch, _ = bound(monkeypatch, [], done)
    orch._prime = None
    result = run(orch._dispatch_to_quit("quit it", {}))
    assert result == {"success": False, "result": "nothing open matches what you asked me to quit"}


def test_quitting_is_its_own_capability_bound_to_its_own_route():
    from backend.core import agent_bindings as ab
    assert ab.route_for_capability("quit_for_user") == "quit"
    assert ab.route_for_capability("close_for_user") == "close"
    assert ab.effect_of("quit_for_user") == ab.EFFECT_ACTS
    from backend.core.action_contract import declared_actions
    from backend.core.runtime_task_orchestrator import RuntimeTaskOrchestrator
    actions = declared_actions(RuntimeTaskOrchestrator)
    assert "app keeps running" in actions["close_for_user"].summary and "quit_for_user" in actions["close_for_user"].summary
    assert "only when the user asks to QUIT" in actions["quit_for_user"].summary


# ------------------------------------------------------------------ the worker and Accessibility
class AX:
    """ApplicationServices, for one window and its close button."""

    def __init__(self, button=True, enabled=True, fails=False, sheet=False):
        self.button, self.enabled, self.fails, self.sheet = button, enabled, fails, sheet
        self.pressed = []

    def AXUIElementPerformAction(self, element, action):
        self.pressed.append((element, action))
        return 1 if self.fails else 0


def ax_window(monkeypatch, ax, present=True):
    from backend.ghost_hands import ax_windows
    attrs = {"AXCloseButton": "close-button" if ax.button else None}
    window = types.SimpleNamespace(name="window")
    monkeypatch.setattr(ax_windows, "window_by_id", lambda pid, wid, strict=False: window if present else None)
    monkeypatch.setattr(ax_windows, "_attr", lambda el, name: (
        attrs.get(name) if el is window else (ax.enabled if name == "AXEnabled" else None)))
    monkeypatch.setattr(ax_windows, "panel_of", lambda w: "sheet" if ax.sheet else "")
    monkeypatch.setitem(sys.modules, "ApplicationServices", ax)
    return ax_windows


@pytest.mark.parametrize("ax, present, reply", [
    (AX(), True, {"pressed": True, "reason": ""}),
    (AX(), False, {"pressed": False, "reason": "window_gone"}),
    (AX(button=False), True, {"pressed": False, "reason": "no_close_button"}),
    (AX(enabled=False), True, {"pressed": False, "reason": "close_button_disabled"}),
    (AX(fails=True), True, {"pressed": False, "reason": "press_failed"}),
])
def test_press_close_presses_only_the_windows_own_close_button(monkeypatch, ax, present, reply):
    ax_windows = ax_window(monkeypatch, ax, present)
    assert ax_windows.press_close(812, 4711) == reply
    if reply["pressed"] or reply["reason"] == "press_failed":
        assert ax.pressed == [("close-button", "AXPress")]
    else:
        assert ax.pressed == []


def test_asks_says_whether_the_window_is_gone_or_asking(monkeypatch):
    assert ax_window(monkeypatch, AX(sheet=True)).asks(812, 4711) == {"gone": False, "asks": "sheet"}
    assert ax_window(monkeypatch, AX(), present=False).asks(812, 4711) == {"gone": True, "asks": ""}
    assert ax_window(monkeypatch, AX()).asks(812, 4711) == {"gone": False, "asks": ""}


@pytest.mark.parametrize("cmd", [{}, {"pid": 1}, {"pid": "x", "window_id": 2}, {"pid": 0, "window_id": 2},
                                 {"pid": 1, "window_id": 0}, {"pid": 1, "window_id": None}])
def test_the_worker_refuses_a_window_command_that_names_no_window(cmd):
    from backend.ghost_hands import cgevent_worker as cw
    assert cw._do_window_close(cmd)["ok"] is False and "pid and a window_id" in cw._do_window_close(cmd)["error"]
    assert cw._do_window_asks(cmd)["ok"] is False


def test_the_worker_asks_nothing_without_accessibility(monkeypatch):
    from backend.ghost_hands import cgevent_worker as cw
    monkeypatch.setattr(cw, "_ax", lambda: types.SimpleNamespace(AXIsProcessTrusted=lambda: False))
    for do in (cw._do_window_close, cw._do_window_asks):
        assert do({"pid": 1, "window_id": 2}) == {"ok": False, "error": "Accessibility permission is not granted to JARVIS"}


def test_the_worker_passes_one_window_to_ax_windows(monkeypatch):
    from backend.ghost_hands import ax_windows
    from backend.ghost_hands import cgevent_worker as cw
    monkeypatch.setattr(cw, "_ax", lambda: types.SimpleNamespace(AXIsProcessTrusted=lambda: True))
    monkeypatch.setattr(cw, "_bound_ax_calls", lambda: None)
    monkeypatch.setattr(ax_windows, "press_close", lambda pid, wid: {"pressed": (pid, wid) == (5, 9), "reason": ""})
    monkeypatch.setattr(ax_windows, "asks", lambda pid, wid: {"gone": False, "asks": f"{pid}:{wid}"})
    assert cw._do_window_close({"pid": "5", "window_id": "9"}) == {"ok": True, "pressed": True, "reason": ""}
    assert cw._do_window_asks({"pid": 5, "window_id": 9}) == {"ok": True, "gone": False, "asks": "5:9"}
    assert cw._do_window_close({"pid": 5, "window_id": 8})["ok"] is False


# ------------------------------------------------------------------ the test sessions' guard
def test_the_guard_refuses_to_close_an_operators_window_but_not_a_stand_ins():
    import os
    from tests import desktop_guard
    assert desktop_guard.WINDOW_CLOSE_EVENT == dc.WINDOW_CLOSE_EVENT
    why = desktop_guard.closes_the_operators_window((os.getppid(), 1, "Inbox"))
    assert why is not None and "'Inbox'" in why
    assert desktop_guard.closes_the_operators_window((free_pid(), 1, "stand-in")) is None
    assert "cannot be read" in desktop_guard.closes_the_operators_window(("x",))


def test_a_refused_window_close_presses_nothing_and_says_why(monkeypatch, never_quits):
    """Through the real audit hook: the guard refuses, the close button is never pressed."""
    import os
    from tests import desktop_guard
    pid = free_pid()
    screen = Screen(monkeypatch, notes_windows(pid)[:1])
    monkeypatch.setattr(desktop_guard, "closes_the_operators_window", lambda args: "the operator's own window")
    outcome = run(dc.close_target("Shopping"))                          # an outcome, never a raise
    forgotten = desktop_guard.forget(os.environ.get("PYTEST_CURRENT_TEST", "").rsplit(" (", 1)[0])
    assert forgotten and not [c for c in screen.asked if c["cmd"] == "window_close"]
    assert not outcome.ok and "PermissionError" in outcome.error and "the operator's own window" in outcome.error


# ------------------------------------------------------------------ edges (pinned by mutation testing)
def test_every_exported_name_is_there_and_the_methods_are_named():
    from backend.ghost_hands import ax_windows
    for module in (dc, ax_windows):
        assert all(hasattr(module, name) for name in module.__all__), module.__name__
    assert {"quit_target", "quit_mac_sync", "close_target", "WINDOW_CLOSE_EVENT", "QUIT"} <= set(dc.__all__)
    assert {"press_close", "asks"} <= set(ax_windows.__all__)
    assert (dc.QUIT, dc.WINDOW) == ("terminate", "ax_close")


def test_the_worker_is_asked_about_that_one_window_by_pid_and_id(monkeypatch, never_quits):
    pid = free_pid()
    screen = Screen(monkeypatch, notes_windows(pid)[:1], closes=False, asks={101: "sheet"})
    run(dc.close_target("Shopping"))
    assert screen.asked == [{"cmd": "window_close", "pid": pid, "window_id": 101},
                            {"cmd": "window_asks", "pid": pid, "window_id": 101}]


def test_a_worker_with_no_answer_at_all_and_two_failures_are_both_said(monkeypatch, never_quits):
    pid = free_pid()
    screen = Screen(monkeypatch, notes_windows(pid))

    async def silent(cmd):
        screen.asked.append(cmd)
        return None
    screen.request = silent
    outcome = run(dc.close_target("notes"))
    assert outcome.error == "Shopping: it could not be asked; Ideas: it could not be asked"


def test_a_window_that_takes_a_moment_to_go_is_waited_for(monkeypatch, never_quits):
    pid = free_pid()
    screen = Screen(monkeypatch, notes_windows(pid)[:1], closes=False)
    from backend.core import window_presence
    looks = {"n": 0}

    def record(wid):
        looks["n"] += 1
        return None if looks["n"] > 2 else {"kCGWindowNumber": wid}       # gone on the third look
    monkeypatch.setattr(window_presence, "server_record", record)
    outcome = run(dc.close_target("Shopping"))
    assert outcome.ok and outcome.closed == ("Shopping",) and looks["n"] >= 3
    assert not [c for c in screen.asked if c["cmd"] == "window_asks"]  # gone: nothing more to ask


def test_the_actuator_is_the_one_worker():
    from backend.ghost_hands import silent_actuator
    assert dc._actuator() is silent_actuator.SilentActuator.get_instance()


def test_an_open_window_off_a_mac_is_said_as_before():
    assert dc.CloseOutcome(False, "x", still_open=("Notepad",), method="wm_close").describe() == \
        "Notepad is still open -- it may be asking whether to save."


def test_a_quit_that_cannot_be_made_is_never_ok(monkeypatch):
    assert run(dc.quit_target("")).ok is False
    monkeypatch.setattr(dc, "_IS_MACOS", True)

    def broken(_t):
        raise RuntimeError("x")
    monkeypatch.setattr(dc, "quit_mac_sync", broken)
    assert run(dc.quit_target("x")).ok is False


@pytest.mark.parametrize("close, why", [(None, "not in the policy"), ({"wait_max_s": 0, "first_check_s": 1}, "malformed")])
def test_the_policy_refusal_says_which(monkeypatch, close, why):
    from backend.core import policy_file
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section",
                        lambda name: dict(real(name), close=close) if name == "desktop" else real(name))
    with pytest.raises(ValueError, match=why):
        dc._close_poll_s()


def test_on_windows_each_window_gets_wm_close_and_is_waited_for(monkeypatch):
    import ctypes
    alive = {11: 2, 12: 99}                                            # 11 goes after two looks; 12 stays

    class User32:
        def __init__(self):
            self.posted = []

        def PostMessageW(self, hwnd, msg, w, l):
            self.posted.append((hwnd, msg))

        def IsWindow(self, hwnd):
            alive[hwnd] -= 1
            return alive[hwnd] > 0
    user32 = User32()
    monkeypatch.setattr(ctypes, "windll", types.SimpleNamespace(user32=user32), raising=False)
    windows = [dc._Window(11, "notes.txt - Notepad", "notepad.exe", free_pid(), "Notepad", {"Notepad"}),
               dc._Window(12, "draft.txt - Notepad", "notepad.exe", free_pid(1), "Notepad", {"Notepad"})]
    monkeypatch.setattr(dc, "_win_windows", lambda: windows)
    monkeypatch.setattr(dc, "_protected_pids", lambda: set())
    monkeypatch.setattr(dc, "_is_jarvis", lambda pid, protected: False)
    quick(monkeypatch, wait=0.1, first=0.005)
    outcome = run(dc._close_windows("notepad"))
    assert user32.posted == [(11, 0x0010), (12, 0x0010)]
    assert outcome.method == "wm_close" and not outcome.ok and outcome.still_open == ("Notepad",)
    assert outcome.closed == ("Notepad",)                              # the first went, once waited for


def test_the_accessibility_reads_are_bound_to_the_one_window(monkeypatch):
    from backend.ghost_hands import ax_windows
    asked = []
    monkeypatch.setattr(ax_windows, "window_by_id", lambda pid, wid, strict=False: asked.append(strict))
    monkeypatch.setitem(sys.modules, "ApplicationServices", AX())
    assert ax_windows.press_close(1, 2) == {"pressed": False, "reason": "window_gone"}
    assert ax_windows.asks(1, 2) == {"gone": True, "asks": ""}
    assert asked == [True, True]                                       # never another window of the app


def test_the_worker_bounds_its_accessibility_calls_and_dispatches_the_commands(monkeypatch, capsys):
    import io
    import json
    from backend.ghost_hands import ax_windows
    from backend.ghost_hands import cgevent_worker as cw
    bounded = []
    monkeypatch.setattr(cw, "_ax", lambda: types.SimpleNamespace(AXIsProcessTrusted=lambda: True))
    monkeypatch.setattr(cw, "_bound_ax_calls", lambda: bounded.append(1))
    monkeypatch.setattr(ax_windows, "press_close", lambda pid, wid: {"pressed": True, "reason": ""})
    monkeypatch.setattr(ax_windows, "asks", lambda pid, wid: {"gone": True, "asks": ""})
    cw._do_window_close({"pid": 1, "window_id": 1})                    # the smallest real ids
    cw._do_window_asks({"pid": 1, "window_id": 1})
    assert bounded == [1, 1]
    assert cw._do_window_asks({})["error"] == "window_asks needs a pid and a window_id"
    monkeypatch.setitem(sys.modules, "Quartz", types.ModuleType("Quartz"))
    monkeypatch.setattr(cw, "_input_refusal", lambda cmd: None)
    monkeypatch.setattr(cw, "_test_session_refusal", lambda cmd: None)
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"cmd":"window_close","pid":3,"window_id":4}\n'
                                                  '{"cmd":"window_asks","pid":3,"window_id":4}\n'))
    capsys.readouterr()
    cw.main()
    replies = [json.loads(line) for line in capsys.readouterr().out.splitlines()][1:]
    assert replies == [{"ok": True, "pressed": True, "reason": ""}, {"ok": True, "gone": True, "asks": ""}]


def test_a_window_close_is_input_refused_while_locked_and_by_a_test_sessions_worker(monkeypatch):
    from backend.ghost_hands import cgevent_worker as cw
    assert cw._INPUT_COMMANDS == {"key": "pressed", "type_unicode": "typed", "ax_act": "done", "ax_menu": "pressed",
                                  "ax_menu_close": "closed", "window_close": "closed"}
    assert cw._APP_COMMANDS == {"app_launch", "app_focus", "window_close"}
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "x")
    monkeypatch.delenv("JARVIS_TESTS_MAY_USE_DESKTOP", raising=False)
    assert cw._test_session_refusal({"cmd": "window_close"})["refused"] == "test_session"
    assert cw._test_session_refusal({"cmd": "window_asks"}) is None    # a read


def test_the_guard_names_what_it_refused_within_its_bound(monkeypatch):
    import os
    from tests import desktop_guard
    monkeypatch.delenv(desktop_guard.ALLOW_ENV, raising=False)
    with pytest.raises(PermissionError):
        desktop_guard._hook(dc.WINDOW_CLOSE_EVENT, (os.getppid(), 1, "x" * 400))
    with pytest.raises(PermissionError):
        desktop_guard._hook(dc.QUIT_EVENT, (os.getppid(), "Terminal"))
    refused = desktop_guard.forget(os.environ.get("PYTEST_CURRENT_TEST", "").rsplit(" (", 1)[0])
    assert refused[0].command.startswith("window close (") and len(refused[0].command) == 300
    assert refused[1].command.startswith("quit (")


def test_the_quit_route_reaches_the_quit(monkeypatch):
    done = []
    orch, _ = bound(monkeypatch, [("Messages", "")], done)
    result = run(orch._dispatch_desktop_route("quit", "quit Messages", {}))
    assert done == [("quit", "Messages")] and result["quit"] == ["Messages"]

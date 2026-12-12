"""The app called X is the APP, not a process carrying its name; launching is not "not answering"; yabai is a field, not a reason.

2026-11-25 22:29 (reports/2026-11-25-live-rca_messages_yabai.md):
- Messages had been quit, and "Messages Assistant Extension" -- an ``.appex``
  whose display name is "Messages" -- matched instead (``running_apps.pid_for``);
- it had finished launching hours before but answered no Accessibility
  request, so ``app_readiness`` called it "still launching" for good, and the
  opener never ran;
- the focus failure then carried yabai's status -- "Start it once with: yabai
  --start-service" -- which the brain told the user, though yabai could have
  changed nothing (the app was not on another Space; it was not running).

No real app is touched: AppKit's running applications and the hands' worker
are stood in for.
"""
from __future__ import annotations

import asyncio
import sys
import types

import pytest

from backend.core import app_readiness as ar
from backend.core import computer_use_bridge as cub
from backend.core import desktop_truth as dt
from tests.core.test_app_readiness import Worker, facts, window
from tests.core.test_native_focus_and_yabai_health import Bridge

REGULAR, ACCESSORY, PROHIBITED = 0, 1, 2


class App:
    def __init__(self, pid, name, policy=REGULAR, names=()):
        self.pid, self.name, self.policy, self.names = pid, name, policy, list(names) or [name]

    def processIdentifier(self):
        return self.pid

    def activationPolicy(self):
        return self.policy

    def isActive(self):
        return False


@pytest.fixture
def apps(monkeypatch):
    from backend.ghost_hands import running_apps
    listed = []
    monkeypatch.setattr(running_apps, "running", lambda: list(listed))
    monkeypatch.setattr(running_apps, "names_of", lambda app: list(app.names))
    return listed


# ------------------------------------------------------------------ the app called X
def test_an_extension_carrying_the_apps_name_is_never_the_app(apps):
    from backend.ghost_hands import running_apps
    apps.append(App(76367, "Messages Assistant Extension", PROHIBITED, names=["Messages Assistant Extension",
                                                                             "Messages"]))
    apps.append(App(1159, "MessagesActionExtension", ACCESSORY))
    assert running_apps.pid_for("Messages") is None                    # not running: the opener starts it
    apps.append(App(99699, "Messages", REGULAR))
    assert running_apps.pid_for("messages") == 99699


def test_a_helper_with_a_dock_icon_policy_is_still_found_by_name_and_helpers_never(apps):
    from backend.ghost_hands import running_apps
    apps.append(App(10, "Code Helper", ACCESSORY, names=["Code Helper", "Code"]))
    apps.append(App(11, "Visual Studio Code", REGULAR, names=["Visual Studio Code", "Code"]))
    assert running_apps.pid_for("code") == 11


def test_the_exact_name_beats_the_shortest_name_that_holds_it(apps):
    from backend.ghost_hands import running_apps
    apps.append(App(20, "Notes Plus", REGULAR))
    apps.append(App(21, "Sticky Notes Pro Edition", REGULAR))
    assert running_apps.pid_for("notes") == 20                         # the shortest that holds it
    apps.append(App(22, "Notes", REGULAR))
    assert running_apps.pid_for("notes") == 22                         # an exact name first
    assert running_apps.pid_for("   ") is None and running_apps.pid_for("Mail") is None


def test_a_quit_of_an_app_that_only_an_extension_names_says_it_is_not_running(apps, monkeypatch):
    from backend.core import desktop_close as dc
    apps.append(App(76367, "Messages Assistant Extension", PROHIBITED, names=["Messages"]))
    fake = types.ModuleType("AppKit")
    fake.NSRunningApplication = types.SimpleNamespace(runningApplicationWithProcessIdentifier_=lambda pid: None)
    monkeypatch.setitem(sys.modules, "AppKit", fake)
    assert dc.quit_mac_sync("Messages").error == "it is not running"


# ------------------------------------------------------------------ launching is not "not answering"
def test_finished_and_silent_is_not_answering_and_only_unfinished_is_launching():
    assert ar.classify(facts(finished=True, ax="no_answer")).state == ar.NOT_ANSWERING
    assert ar.classify(facts(finished=False, ax="no_answer")).state == ar.LAUNCHING
    assert ar.classify(facts(finished=False, ax="ok")).state == ar.LAUNCHING
    assert ar.classify(facts(window(), finished=True, ax="ok")).state == ar.READY_WITH_WINDOW
    said = ar.classify(facts(ax="no_answer")).said("Messages")
    assert said == "Messages is running but not answering (it may be busy or stuck)" and "launching" not in said
    assert not ar.classify(facts(ax="no_answer")).ready and "NOT_ANSWERING" in ar.__all__


def test_a_launch_that_first_does_not_answer_is_still_a_fresh_launch_given_its_settle():
    worker = Worker(facts(ax="no_answer"), facts(), facts(window()))
    ready = asyncio.run(ar.settle("TextEdit", actuator=worker))
    assert ready.state == ar.READY_WITH_WINDOW                         # settled to its window, not windowless at once


def test_an_app_that_never_answers_is_said_as_not_answering_when_the_budget_runs_out(monkeypatch):
    monkeypatch.setenv("JARVIS_APP_LAUNCH_BUDGET_S", "0.3")
    worker = Worker(facts(ax="no_answer"))
    ready = asyncio.run(ar.settle("Messages", actuator=worker))
    assert ready.state == ar.NOT_ANSWERING and not ready.ready


# ------------------------------------------------------------------ yabai: a field, only when it could matter
@pytest.fixture
def no_yabai_status(monkeypatch):
    from backend.core import yabai_service

    async def refused():
        raise AssertionError("yabai was asked about an app whose windows are not on another Space")
    monkeypatch.setattr(yabai_service, "status", refused)


def test_a_focus_failure_not_about_spaces_never_names_yabai(monkeypatch, no_yabai_status):
    class Stuck(Worker):
        async def request(self, cmd, *, timeout=None):
            if cmd.get("cmd") == "app_focus":
                return {"ok": True, "front": False, "state": facts(ax="no_answer")}
            return await super().request(cmd, timeout=timeout)
    out = Bridge(monkeypatch, Stuck(facts(ax="no_answer"))).switch("Messages")
    assert out.result is cub.SwitchResult.FAILED and out.cross_space_mover == ""
    assert out.degraded_note == "Messages is running but not answering (it may be busy or stuck)"
    assert "yabai" not in out.degraded_note.lower()


def test_minimised_windows_are_not_another_space(monkeypatch, no_yabai_status):
    class Minimised(Worker):
        async def request(self, cmd, *, timeout=None):
            if cmd.get("cmd") == "app_focus":
                return {"ok": True, "front": False, "state": facts(window(minimized=True))}
            return await super().request(cmd, timeout=timeout)
    bridge = Bridge(monkeypatch, Minimised(facts(window(minimized=True))), yabai=dt.INSTALLED_NOT_RUNNING)
    out = bridge.switch()
    assert bridge.yabai_asked == 0 and out.cross_space_mover == "" and "1 minimised" in out.degraded_note


def test_windows_on_another_space_carry_yabais_state_as_a_field_and_its_sentence_stays_in_the_log(monkeypatch, caplog):
    import logging
    from backend.core import yabai_service
    caplog.set_level(logging.INFO, logger="backend.core.computer_use_bridge")

    async def status():
        return yabai_service.YabaiStatus(dt.YabaiHealth(dt.INSTALLED_NOT_RUNNING, "/opt/homebrew/bin/yabai",
                                                        "no socket"), loaded=False)
    monkeypatch.setattr(yabai_service, "status", status)

    class Away(Worker):
        async def request(self, cmd, *, timeout=None):
            if cmd.get("cmd") == "app_focus":
                return {"ok": True, "front": False, "state": facts(elsewhere=2)}
            return await super().request(cmd, timeout=timeout)
    out = Bridge(monkeypatch, Away(facts(elsewhere=2))).switch()
    assert out.result is cub.SwitchResult.FAILED and out.cross_space_mover == yabai_service.NOT_LOADED
    assert out.degraded_note == "TextEdit is running with no window here (2 on another Space)"
    assert out.to_dict()["cross_space_mover"] == yabai_service.NOT_LOADED
    assert any("yabai --start-service" in r.getMessage() for r in caplog.records)   # for the operator's log


def test_the_agent_puts_the_field_beside_the_reason_and_only_when_it_is_set(monkeypatch):
    from backend.neural_mesh.agents.spatial_awareness_agent import SpatialAwarenessAgent

    def agent_with(operation):
        agent = SpatialAwarenessAgent.__new__(SpatialAwarenessAgent)
        agent._successful_switches = agent._failed_switches = agent._space_teleports = agent._app_switches = 0
        agent._last_context = None
        agent.knowledge_graph = None

        async def switch(app_name, narrate=True):
            return operation
        agent._proprioception = {"switch_to_app_smart": switch, "SwitchResult": cub.SwitchResult}
        return agent
    away = cub.SwitchOperation(cub.SwitchResult.FAILED, "TextEdit", None, None, narration="I couldn't bring it",
                               transport="native", degraded_note="TextEdit is running with no window here "
                                                                 "(1 on another Space)",
                               cross_space_mover="installed_not_loaded")
    plain = cub.SwitchOperation(cub.SwitchResult.FAILED, "Messages", None, None, transport="native",
                                degraded_note="Messages is not running")
    got = asyncio.run(agent_with(away)._switch_to_app("TextEdit"))
    assert got["cross_space_mover"] == "installed_not_loaded" and got["error"].startswith("TextEdit is running")
    got = asyncio.run(agent_with(plain)._switch_to_app("Messages"))
    assert "cross_space_mover" not in got and got["error"] == "Messages is not running"


def test_a_switch_operation_says_no_mover_unless_one_was_set():
    op = cub.SwitchOperation(cub.SwitchResult.SUCCESS, "Notes", None, None)
    assert op.cross_space_mover == "" and op.to_dict()["cross_space_mover"] == ""


# ------------------------------------------------------------------ one way to show an app
class Running:
    def __init__(self, path):
        self.path = path

    def bundleURL(self):
        return None if self.path is None else types.SimpleNamespace(path=lambda: self.path)


def focus(monkeypatch, states, *, front=True, bundle="/Applications/TextEdit.app"):
    """Run the worker's app_focus against scripted app_state answers."""
    from backend.ghost_hands import ax_windows, running_apps
    from backend.ghost_hands import cgevent_worker as cw
    answers = list(states)
    launched = []
    monkeypatch.setattr(cw, "_resolve_pid", lambda cmd: 4321)
    monkeypatch.setattr(cw, "_bound_ax_calls", lambda: None)
    monkeypatch.setattr(cw, "_ax", lambda: types.SimpleNamespace(AXIsProcessTrusted=lambda: True))
    monkeypatch.setattr(ax_windows, "bring_forward", lambda pid, wid: {"unhidden": False, "unminimized": False,
                                                                       "raised": True, "activated": True})
    monkeypatch.setattr(ax_windows, "app_state",
                        lambda pid, trusted: answers.pop(0) if len(answers) > 1 else answers[0])
    monkeypatch.setattr(running_apps, "frontmost",
                        lambda: types.SimpleNamespace(processIdentifier=lambda: 4321) if front else None)
    monkeypatch.setattr(cw, "_launch_bundle", lambda path, *, activate, wait_s=None: launched.append(
        (path, activate)) or {"ok": True, "pid": 4321})
    fake = types.ModuleType("AppKit")
    fake.NSRunningApplication = types.SimpleNamespace(
        runningApplicationWithProcessIdentifier_=lambda pid: Running(bundle))
    monkeypatch.setitem(sys.modules, "AppKit", fake)
    monkeypatch.setenv("JARVIS_AX_ACTIVATE_WAIT_S", "0.05")
    return cw._do_app_focus({"cmd": "app_focus", "pid": 4321, "settle_s": 0.2}), launched


def strip(state):
    return {k: v for k, v in state.items() if k != "ok"}


def test_a_running_app_with_no_window_anywhere_is_reopened_as_the_opener_would(monkeypatch):
    reply, launched = focus(monkeypatch, [strip(facts(active=True)), strip(facts(window(), active=True))])
    assert launched == [("/Applications/TextEdit.app", True)] and reply["reopened"] is True
    assert ar.classify(reply["state"]).state == ar.READY_WITH_WINDOW


@pytest.mark.parametrize("state", [facts(window(minimized=True), active=True), facts(elsewhere=1, active=True),
                                   facts(window(), active=True), facts(window(), hidden=True, active=True)])
def test_an_app_with_a_window_somewhere_is_never_reopened(monkeypatch, state):
    reply, launched = focus(monkeypatch, [strip(state)])
    assert launched == [] and reply["reopened"] is False


def test_an_app_not_in_front_or_without_a_bundle_is_not_reopened(monkeypatch):
    reply, launched = focus(monkeypatch, [strip(facts())], front=False)
    assert launched == [] and reply["reopened"] is False
    reply, launched = focus(monkeypatch, [strip(facts(active=True))], bundle=None)
    assert launched == [] and reply["reopened"] is False


def test_a_reopen_the_system_refused_is_said(monkeypatch):
    from backend.ghost_hands import cgevent_worker as cw
    reply, _ = focus(monkeypatch, [strip(facts(active=True))])
    monkeypatch.setattr(cw, "_launch_bundle", lambda path, *, activate, wait_s=None: {"ok": False, "error": "no"})
    reply = cw._do_app_focus({"cmd": "app_focus", "pid": 4321})
    assert reply["reopened"] is False


def test_open_and_focus_use_the_one_launcher_call(monkeypatch):
    from backend.ghost_hands import cgevent_worker as cw
    seen = []
    monkeypatch.setattr(cw, "_launch_bundle", lambda path, *, activate, wait_s=None: seen.append(
        (path, activate, wait_s)) or {"ok": True, "pid": 1})
    assert cw._do_app_launch({"path": "/Applications/Notes.app", "activate": False, "wait_s": 3}) == {"ok": True,
                                                                                                   "pid": 1}
    assert cw._do_app_launch({"path": "/Applications/Notes.app"})["ok"]
    assert seen == [("/Applications/Notes.app", False, 3), ("/Applications/Notes.app", True, None)]


def test_the_launcher_refuses_a_path_that_is_no_bundle():
    from backend.ghost_hands import cgevent_worker as cw
    assert cw._launch_bundle("", activate=True) == {"ok": False, "error": "no application at (no path given)"}
    assert cw._launch_bundle("/no/such.app", activate=True)["error"] == "no application at /no/such.app"


# ------------------------------------------------------------------ edges (pinned by mutation testing)
def test_the_state_is_named_and_exported():
    assert ar.NOT_ANSWERING == "not_answering"
    assert all(hasattr(ar, name) for name in ar.__all__)


def test_after_a_reopen_the_answer_is_what_the_app_shows_now_even_with_no_settle(monkeypatch):
    from backend.ghost_hands import cgevent_worker as cw
    focus(monkeypatch, [strip(facts(active=True)), strip(facts(window(), active=True))])
    from backend.ghost_hands import ax_windows
    answers = [strip(facts(active=True)), strip(facts(window(), active=True))]
    monkeypatch.setattr(ax_windows, "app_state", lambda pid, trusted: answers.pop(0) if len(answers) > 1 else answers[0])
    reply = cw._do_app_focus({"cmd": "app_focus", "pid": 4321})            # no settle: read once more, after the reopen
    assert reply["reopened"] is True and ar.classify(reply["state"]).state == ar.READY_WITH_WINDOW


class Workspace:
    """NSWorkspace for one launch: answers through its completion handler."""

    def __init__(self, answer):
        self.answer, self.configs, self.urls = answer, [], []

    def sharedWorkspace(self):
        return self

    def openApplicationAtURL_configuration_completionHandler_(self, url, config, handler):
        self.urls.append(url)
        self.configs.append(config)
        if self.answer is not None:
            handler(*self.answer)


def launcher(monkeypatch, tmp_path, answer):
    from backend.ghost_hands import cgevent_worker as cw
    bundle = tmp_path / "Notes.app"
    bundle.mkdir()
    workspace = Workspace(answer)

    class Config:
        def __init__(self):
            self.activates = None

        @classmethod
        def configuration(cls):
            return cls()

        def setActivates_(self, value):
            self.activates = value
    appkit = types.ModuleType("AppKit")
    appkit.NSWorkspace, appkit.NSWorkspaceOpenConfiguration = workspace, Config
    foundation = types.ModuleType("Foundation")
    foundation.NSURL = types.SimpleNamespace(fileURLWithPath_=lambda p: f"file://{p}")
    monkeypatch.setitem(sys.modules, "AppKit", appkit)
    monkeypatch.setitem(sys.modules, "Foundation", foundation)
    return cw, str(bundle), workspace


def test_the_launcher_asks_launchservices_once_and_answers_with_its_pid(monkeypatch, tmp_path):
    started = types.SimpleNamespace(processIdentifier=lambda: 812)
    cw, path, workspace = launcher(monkeypatch, tmp_path, (started, None))
    assert cw._launch_bundle(path, activate=False) == {"ok": True, "pid": 812}
    assert workspace.urls == [f"file://{path}"] and workspace.configs[0].activates is False


def test_the_launcher_says_what_the_system_refused(monkeypatch, tmp_path):
    error = types.SimpleNamespace(localizedDescription=lambda: "damaged app")
    cw, path, _ = launcher(monkeypatch, tmp_path, (None, error))
    assert cw._launch_bundle(path, activate=True) == {"ok": False, "error": "damaged app"}
    (tmp_path / "second").mkdir()
    cw, path2, _ = launcher(monkeypatch, tmp_path / "second", (None, None))
    assert cw._launch_bundle(path2, activate=True) == {"ok": False, "error": "the system would not start it"}


@pytest.mark.parametrize("wait_s, env, limit", [(0.05, None, 0.05), (None, "0.05", 0.05), ("x", "0.05", 0.05)])
def test_the_launcher_waits_its_budget_for_the_systems_word(monkeypatch, tmp_path, wait_s, env, limit):
    import time
    if env is not None:
        monkeypatch.setenv("JARVIS_APP_LAUNCH_WAIT_S", env)
    cw, path, _ = launcher(monkeypatch, tmp_path, None)                     # the system never answers
    began = time.monotonic()
    reply = cw._launch_bundle(path, activate=True, wait_s=wait_s)
    took = time.monotonic() - began
    assert reply["ok"] is False and reply["unanswered"] is True and "Notes.app" in reply["error"]
    assert limit * 0.8 <= took < limit + 0.5

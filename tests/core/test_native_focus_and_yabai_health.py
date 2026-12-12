"""Bringing an app forward needs nothing installed; yabai, when it runs, only adds what macOS will not do alone.

2026-11-23 09:57, live: the planner's step "bring TextEdit to the front" ran
`open -a TextEdit` -- which worked -- and reported ``yabai_unavailable``, a
failure, because yabai's service was stopped. The brain planned the whole task
again. And the log said "yabai not installed" of a yabai at
/opt/homebrew/bin/yabai: the check kept the binary's path only when a query
succeeded.
"""
from __future__ import annotations

import asyncio
import logging
import os
import socket
import tempfile
from typing import Any, Dict, List, Optional

import pytest

from backend.core import app_readiness as ar
from backend.core import computer_use_bridge as cub
from backend.core import desktop_open
from backend.core import desktop_truth as dt
from tests.core.test_app_readiness import OPEN_PANEL, Worker, facts, window


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for name in [n for n in os.environ if n.startswith(("JARVIS_YABAI", "YABAI_", "JARVIS_APP_"))]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JARVIS_APP_SETTLE_S", "0.05")
    from backend.vision import ghost_persistence_manager as gpm

    async def on_the_users_screen(window_id):
        return gpm.ELSEWHERE, ""                       # no window server is asked: the window is on their screen
    monkeypatch.setattr(gpm.GhostPersistenceManager, "where", staticmethod(on_the_users_screen))
    dt.reset_for_tests()
    ar.reset_for_tests()
    yield
    dt.reset_for_tests()


# -- yabai: three states, asked separately -------------------------------------------------------

@pytest.fixture
def sock_dir():
    # A unix socket's path is short by law (104 bytes on macOS): not pytest's tmp_path.
    with tempfile.TemporaryDirectory(prefix="yb", dir="/tmp") as folder:
        yield folder


def _binary(folder: str) -> str:
    path = os.path.join(folder, "yabai")
    with open(path, "w") as fh:
        fh.write("#!/bin/sh\nexit 0\n")
    os.chmod(path, 0o755)
    return path


def test_not_installed_installed_not_running_and_running_are_three_different_answers(monkeypatch, sock_dir):
    sock = os.path.join(sock_dir, "yabai.socket")
    monkeypatch.setenv("JARVIS_YABAI_SOCKET", sock)
    monkeypatch.setenv("PATH", sock_dir)                                  # nothing named yabai on it yet

    missing = dt.yabai_health_sync(fresh=True)
    assert (missing.state, missing.executable, missing.available, missing.installed) == (dt.NOT_INSTALLED, None, False, False)
    from backend.core import yabai_service as ys
    assert ys.YabaiStatus(missing).said() == "yabai is not installed; windows are opened and brought forward without it"

    binary = _binary(sock_dir)
    stopped = dt.yabai_health_sync(fresh=True)
    assert (stopped.state, stopped.executable, stopped.available, stopped.installed) == \
        (dt.INSTALLED_NOT_RUNNING, binary, False, True)
    # Not loaded in launchd: started with --start-service (a kickstart cannot);
    # loaded, not answering: --restart-service (backend.core.yabai_service).
    assert "launchd has not loaded" in ys.YabaiStatus(stopped, loaded=False).said()
    assert "yabai --start-service" in ys.YabaiStatus(stopped, loaded=False).said()
    assert "not answering" in ys.YabaiStatus(stopped, loaded=True).said()
    assert "yabai --restart-service" in ys.YabaiStatus(stopped, loaded=True).said()

    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(sock)
    listener.listen(1)
    try:
        running = dt.yabai_health_sync(fresh=True)
        assert (running.state, running.executable, running.available) == (dt.RUNNING_HEALTHY, binary, True)
    finally:
        listener.close()
    stale = dt.yabai_health_sync(fresh=True)                             # the socket file is still there; nobody listens
    assert stale.state == dt.INSTALLED_NOT_RUNNING and "no listener" in stale.detail
    assert max(missing.probe_ms, stopped.probe_ms, running.probe_ms, stale.probe_ms) < 50.0


def test_a_yabai_that_answers_is_running_wherever_its_binary_is(monkeypatch, sock_dir):
    sock = os.path.join(sock_dir, "yabai.socket")
    monkeypatch.setenv("JARVIS_YABAI_SOCKET", sock)
    monkeypatch.setenv("PATH", sock_dir)
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(sock)
    listener.listen(1)
    try:
        assert dt.yabai_health_sync(fresh=True).state == dt.RUNNING_HEALTHY      # a message needs only the socket
    finally:
        listener.close()


def test_one_look_answers_a_burst_and_a_started_service_is_seen_soon(monkeypatch, sock_dir):
    sock = os.path.join(sock_dir, "yabai.socket")
    monkeypatch.setenv("JARVIS_YABAI_SOCKET", sock)
    monkeypatch.setenv("PATH", sock_dir)
    _binary(sock_dir)
    looks: List[str] = []
    real = dt._socket_takes_a_connection
    monkeypatch.setattr(dt, "_socket_takes_a_connection", lambda path, budget: (looks.append(path), real(path, budget))[1])
    monkeypatch.setenv("JARVIS_YABAI_HEALTH_TTL_S", "30")
    assert [dt.yabai_health_sync().state for _ in range(5)] == [dt.INSTALLED_NOT_RUNNING] * 5 and len(looks) == 1
    monkeypatch.setenv("JARVIS_YABAI_HEALTH_TTL_S", "0")
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(sock)
    listener.listen(1)
    try:
        assert dt.yabai_health_sync().state == dt.RUNNING_HEALTHY and len(looks) == 2
    finally:
        listener.close()
    assert asyncio.run(dt.yabai_health(fresh=True)).state == dt.INSTALLED_NOT_RUNNING


def test_the_detector_keeps_the_path_of_a_stopped_yabai_and_never_calls_it_missing(monkeypatch, sock_dir, caplog):
    from backend.vision import yabai_space_detector as ysd

    monkeypatch.setenv("JARVIS_YABAI_SOCKET", os.path.join(sock_dir, "yabai.socket"))
    monkeypatch.setenv("PATH", sock_dir)
    binary = _binary(sock_dir)
    assert ysd._quick_yabai_check() == (False, binary)                   # not answering -- and installed
    assert asyncio.run(ysd.async_quick_yabai_check()) == (False, binary)
    cache = ysd._YABAI_AVAILABILITY_CACHE
    assert (cache["state"], cache["available"], cache["path"]) == (dt.INSTALLED_NOT_RUNNING, False, binary)

    started: List[Any] = []
    monkeypatch.setattr(ysd.subprocess, "run", lambda *a, **k: started.append(a) or (_ for _ in ()).throw(
        AssertionError("a health check started a window manager")))
    detector = ysd.YabaiSpaceDetector.__new__(ysd.YabaiSpaceDetector)
    detector._health = type("H", (), {"yabai_path": None, "is_running": False})()
    caplog.set_level("INFO", logger=ysd.__name__)
    assert detector._attempt_startup() is False and started == []        # a read: nothing started
    assert detector._health.yabai_path == binary
    assert detector._attempt_startup() is False
    # The state is said once, by yabai_service's watch -- not by the detector.
    assert not [r for r in caplog.records if r.name == ysd.__name__ and r.levelno >= logging.INFO]


# -- bringing an app forward ---------------------------------------------------------------------

class Bridge:
    def __init__(self, monkeypatch, worker: Worker, *, yabai: str = dt.INSTALLED_NOT_RUNNING) -> None:
        from backend.ghost_hands import silent_actuator as sa

        self.worker = worker
        monkeypatch.setattr(sa.SilentActuator, "get_instance", classmethod(lambda cls: worker))

        async def health(*, fresh: bool = False):
            return dt.YabaiHealth(yabai, "/opt/homebrew/bin/yabai" if yabai != dt.NOT_INSTALLED else None, "no socket")
        monkeypatch.setattr(dt, "yabai_health", health)
        self.manager = cub.SpatialAwarenessManager.__new__(cub.SpatialAwarenessManager)
        self.narrated: List[str] = []

        async def narrate(text):
            self.narrated.append(text)
        self.manager._narrate = narrate
        self.yabai_asked = 0

        async def with_yabai(app_name, narrate, start_time):
            self.yabai_asked += 1
            return self.yabai_answer
        self.manager._switch_with_yabai = with_yabai
        self.yabai_answer: Optional[cub.SwitchOperation] = None
        self.opened: List[str] = []

        async def open_app(name, *, background=False):
            self.opened.append(name)
            return self.open_answer
        monkeypatch.setattr(desktop_open, "open_app", open_app)
        self.open_answer = desktop_open.OpenOutcome(True, "app", "TextEdit", "TextEdit", "launch_services", pid=4321,
                                                    readiness=ar.READY_WINDOWLESS)

    def switch(self, app="TextEdit") -> cub.SwitchOperation:
        return asyncio.run(self.manager.switch_to_app_smart(app, narrate=True))


def test_there_is_no_outcome_named_for_a_tool():
    assert {r.value for r in cub.SwitchResult} == {"success", "already_focused", "switched_space", "launched_app",
                                                    "failed"}


def test_a_running_app_is_brought_forward_with_yabai_stopped_and_that_is_success(monkeypatch):
    worker = Worker(facts(window(minimized=True)), facts(window("Letter"), active=True))
    bridge = Bridge(monkeypatch, worker, yabai=dt.INSTALLED_NOT_RUNNING)

    out = bridge.switch()
    assert (out.result, out.transport, out.degraded_note) == (cub.SwitchResult.SUCCESS, "native", "")
    assert worker.asked("app_focus") == 1 and bridge.yabai_asked == 0 and bridge.opened == []
    assert out.to_dict()["transport"] == "native" and out.window_id == 77


def test_an_app_already_in_front_with_its_window_is_left_alone(monkeypatch):
    worker = Worker(facts(window("Letter"), active=True))
    bridge = Bridge(monkeypatch, worker)

    out = bridge.switch()
    assert out.result is cub.SwitchResult.ALREADY_FOCUSED and out.transport == "native"
    assert worker.asked("app_focus") == 0


def test_an_app_that_is_not_running_is_opened_by_the_one_opener(monkeypatch):
    bridge = Bridge(monkeypatch, Worker(facts(running=False)), yabai=dt.NOT_INSTALLED)

    out = bridge.switch()
    assert bridge.opened == ["TextEdit"] and bridge.worker.asked("app_focus") == 0
    assert (out.result, out.transport) == (cub.SwitchResult.LAUNCHED_APP, "native")
    assert out.narration == "Opened TextEdit; it is ready, with no window open yet (a new document or window can be made)"
    bridge.open_answer = desktop_open.OpenOutcome(False, "app", "TextEdit", error="application not found")
    assert bridge.switch().result is cub.SwitchResult.FAILED


def test_in_front_with_no_window_is_success_with_a_note_not_a_failure(monkeypatch):
    worker = Worker(facts(), facts(active=True))
    out = Bridge(monkeypatch, worker).switch()
    assert out.result is cub.SwitchResult.SUCCESS and out.transport == "native"
    assert "has no window open" in out.degraded_note


def test_windows_left_on_another_space_use_yabai_only_when_it_is_running(monkeypatch):
    away = [facts(elsewhere=1), facts(elsewhere=1, active=True)]
    stopped = Bridge(monkeypatch, Worker(*away), yabai=dt.INSTALLED_NOT_RUNNING)
    out = stopped.switch()
    assert stopped.yabai_asked == 0 and out.result is cub.SwitchResult.SUCCESS and out.transport == "native"
    # The reason is the app's observed state; yabai's state is a field of its own, never an instruction.
    assert out.degraded_note == "TextEdit is running with no window here (1 on another Space)"
    from backend.core import yabai_service
    assert out.cross_space_mover == yabai_service.NOT_ANSWERING and "yabai" not in out.degraded_note

    running = Bridge(monkeypatch, Worker(*away), yabai=dt.RUNNING_HEALTHY)
    running.yabai_answer = cub.SwitchOperation(cub.SwitchResult.SWITCHED_SPACE, "TextEdit", 1, 3, window_id=77)
    out = running.switch()
    assert running.yabai_asked == 1 and (out.result, out.transport) == (cub.SwitchResult.SWITCHED_SPACE, "yabai")

    running = Bridge(monkeypatch, Worker(*away), yabai=dt.RUNNING_HEALTHY)        # yabai could not say: not a tier
    out = running.switch()
    assert running.yabai_asked == 1 and out.result is cub.SwitchResult.SUCCESS and out.transport == "native"


def test_an_app_that_will_not_come_forward_is_a_failure_that_says_why(monkeypatch):
    class Stuck(Worker):
        async def request(self, cmd, *, timeout=None):
            if cmd.get("cmd") == "app_focus":
                self.sent.append(dict(cmd))
                return {"ok": False, "error": "TextEdit is not answering"}
            return await super().request(cmd, timeout=timeout)

    out = Bridge(monkeypatch, Stuck(facts(window(minimized=True)))).switch()
    assert out.result is cub.SwitchResult.FAILED and out.transport == "native"
    assert out.degraded_note == "TextEdit is not answering" and out.narration == "I couldn't bring TextEdit forward"


def test_the_agent_reports_the_outcome_with_how_it_was_done_beside_it(monkeypatch):
    from backend.neural_mesh.agents import spatial_awareness_agent as saa

    async def switch(app_name, narrate=True):
        return cub.SwitchOperation(cub.SwitchResult.SUCCESS, app_name, None, None, transport="native",
                                   degraded_note="TextEdit is running and has no window open")
    agent = saa.SpatialAwarenessAgent.__new__(saa.SpatialAwarenessAgent)
    agent._proprioception = {"switch_to_app_smart": switch, "SwitchResult": cub.SwitchResult}
    agent._successful_switches = agent._space_teleports = agent._failed_switches = agent._app_switches = 0
    agent._last_context = object()
    agent.knowledge_graph = None
    out = asyncio.run(agent._switch_to_app("TextEdit"))
    assert out["success"] is True and out["result"] == "success" and out["transport"] == "native"
    assert "no window open" in out["note"] and "error" not in out


# -- in front means on the user's screen (live 2026-11-27, L4) ----------------------------------
# Notes answered "already_focused" while its window sat on JARVIS's display:
# the app was in front, the user saw nothing. Success is now the window seen
# on one of the user's displays; one on JARVIS's display is handed back first.

class Places:
    def __init__(self, monkeypatch, *answers, handed=None) -> None:
        from backend.core import ghost_placement as gp
        from backend.vision import ghost_persistence_manager as gpm
        self.answers, self.asked, self.handed = list(answers), [], []

        async def where(window_id):
            self.asked.append(window_id)
            return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        monkeypatch.setattr(gpm.GhostPersistenceManager, "where", staticmethod(where))

        async def hand_back(app=None, *, window_id=None, actuator=None, to=None):
            self.handed.append((app, window_id))
            return handed if handed is not None else [gp.Placement(gp.PLACED, app, "back", window_id=window_id)]
        monkeypatch.setattr(gp, "hand_back", hand_back)


def test_an_app_in_front_whose_window_is_on_jarviss_display_is_handed_back_before_success(monkeypatch):
    from backend.vision import ghost_persistence_manager as gpm
    places = Places(monkeypatch, (gpm.ON_GHOST, ""), (gpm.ELSEWHERE, ""))
    bridge = Bridge(monkeypatch, Worker(facts(window("Letter"), active=True)))

    out = bridge.switch()
    assert places.handed == [("TextEdit", 77)] and places.asked == [77, 77]
    assert (out.result, out.window_id) == (cub.SwitchResult.SUCCESS, 77)
    assert out.narration == "Brought TextEdit back to your screen from my display"


def test_a_window_that_does_not_come_back_from_jarviss_display_is_not_success(monkeypatch):
    from backend.core import ghost_placement as gp
    from backend.vision import ghost_persistence_manager as gpm
    places = Places(monkeypatch, (gpm.ON_GHOST, ""),
                    handed=[gp.Placement(gp.FAILED, "TextEdit", "TextEdit's window did not return to your screen")])
    out = Bridge(monkeypatch, Worker(facts(window("Letter"), active=True))).switch()
    assert out.result is cub.SwitchResult.FAILED and places.handed == [("TextEdit", 77)]
    assert out.narration == "TextEdit's window is on my display and did not come back to your screen"
    assert out.degraded_note == "TextEdit's window did not return to your screen"


def test_a_hand_back_that_says_placed_but_leaves_it_there_is_not_success(monkeypatch):
    from backend.vision import ghost_persistence_manager as gpm
    Places(monkeypatch, (gpm.ON_GHOST, ""), (gpm.ON_GHOST, ""))
    out = Bridge(monkeypatch, Worker(facts(window("Letter"), active=True))).switch()
    assert out.result is cub.SwitchResult.FAILED


@pytest.mark.parametrize("why", ["window_server_unreadable", "displays_unknown", "window_bounds_unknown",
                                 "off_every_display"])
def test_a_window_whose_place_cannot_be_told_is_not_called_seen_and_says_why(monkeypatch, why):
    from backend.core import ghost_placement as gp
    from backend.vision import ghost_persistence_manager as gpm
    places = Places(monkeypatch, (gpm.UNKNOWN, why))
    out = Bridge(monkeypatch, Worker(facts(window("Letter"), active=True))).switch()
    assert out.result is cub.SwitchResult.FAILED and places.handed == []
    assert out.narration == "TextEdit is in front, but I can't see its window on your screen"
    assert out.degraded_note == gp.PlacementError(why).said and "asleep" not in out.degraded_note


def test_a_window_that_closed_is_said_closed(monkeypatch):
    from backend.vision import ghost_persistence_manager as gpm
    Places(monkeypatch, (gpm.GONE, ""))
    out = Bridge(monkeypatch, Worker(facts(window("Letter"), active=True))).switch()
    assert (out.result, out.narration) == (cub.SwitchResult.FAILED, "TextEdit's window was closed")


def test_a_window_brought_forward_onto_jarviss_display_is_handed_back_too(monkeypatch):
    from backend.vision import ghost_persistence_manager as gpm
    places = Places(monkeypatch, (gpm.ON_GHOST, ""), (gpm.ELSEWHERE, ""))
    worker = Worker(facts(window(minimized=True)), facts(window("Letter"), active=True))
    out = Bridge(monkeypatch, worker).switch()
    assert worker.asked("app_focus") == 1 and places.handed == [("TextEdit", 77)]
    assert out.result is cub.SwitchResult.SUCCESS


def test_an_app_in_front_with_no_window_asks_no_window_server(monkeypatch):
    from backend.vision import ghost_persistence_manager as gpm
    places = Places(monkeypatch, (gpm.UNKNOWN, "displays_unknown"))
    out = Bridge(monkeypatch, Worker(facts(), facts(active=True))).switch()
    assert out.result is cub.SwitchResult.SUCCESS and places.asked == []


def test_each_way_a_window_is_not_seen_says_its_own_note(monkeypatch):
    from backend.core import ghost_placement as gp
    from backend.vision import ghost_persistence_manager as gpm
    Places(monkeypatch, (gpm.GONE, ""))
    gone = Bridge(monkeypatch, Worker(facts(window("Letter"), active=True))).switch()
    assert (gone.degraded_note, gone.transport) == ("the window server has no such window", "native")
    Places(monkeypatch, (gpm.UNKNOWN, ""))
    assert Bridge(monkeypatch, Worker(facts(window("Letter"), active=True))).switch().degraded_note == (
        "its place could not be told")
    Places(monkeypatch, (gpm.ON_GHOST, ""), (gpm.ON_GHOST, ""),
           handed=[gp.Placement(gp.PLACED, "TextEdit", "back", window_id=77)])
    assert Bridge(monkeypatch, Worker(facts(window("Letter"), active=True))).switch().degraded_note == (
        "it did not move")                                     # said placed, every placement ok, still there


def _focus_trace(monkeypatch, tmp_path, worker):
    import json
    from backend.core import turn_trace
    written = tmp_path / f"turn-traces-{len(list(tmp_path.iterdir()))}.jsonl"      # one per call
    monkeypatch.setenv("JARVIS_TURN_TRACE_PATH", str(written))
    monkeypatch.setenv("JARVIS_TURN_TRACE_LINGER_S", "0")
    turn_trace.reset_for_tests()
    bridge = Bridge(monkeypatch, worker)

    async def go():
        async with turn_trace.turn("focus-l4", text="bring textedit"):
            out = await bridge.manager.switch_to_app_smart("TextEdit", narrate=True)
        for _ in range(250):
            if written.exists():
                return out, json.loads(written.read_text().splitlines()[0])
            await asyncio.sleep(0.02)
    try:
        out, record = asyncio.run(go())
    finally:
        turn_trace.reset_for_tests()
    [span] = [s for s in record["spans"] if s["name"] == "app.focus"]
    return out, span["attrs"]


def test_the_trace_says_how_the_focus_ended_on_the_users_screen(monkeypatch, tmp_path):
    from backend.vision import ghost_persistence_manager as gpm
    Places(monkeypatch, (gpm.UNKNOWN, "displays_unknown"))
    _, attrs = _focus_trace(monkeypatch, tmp_path, Worker(facts(window("Letter"), active=True)))
    assert (attrs["transport"], attrs["outcome"]) == ("native", "not_on_users_screen")
    from backend.core import ghost_placement as gp
    assert attrs["why"] == gp.PlacementError("displays_unknown").said
    Places(monkeypatch, (gpm.ON_GHOST, ""), (gpm.ELSEWHERE, ""))
    _, attrs = _focus_trace(monkeypatch, tmp_path, Worker(facts(window("Letter"), active=True)))
    assert (attrs["transport"], attrs["outcome"]) == ("native", "handed_back")
    Places(monkeypatch, (gpm.ELSEWHERE, ""))
    _, attrs = _focus_trace(monkeypatch, tmp_path, Worker(facts(window("Letter"), active=True)))
    assert (attrs["transport"], attrs["outcome"]) == ("native", "already_focused")
    _, attrs = _focus_trace(monkeypatch, tmp_path, Worker(facts(window(minimized=True)),
                                                         facts(window("Letter"), active=True)))
    assert attrs["transport"] == "native" and attrs["outcome"] in ("success", "success_degraded")

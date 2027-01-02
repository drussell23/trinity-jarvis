"""An app that was opened is asked what it is showing; nothing waits for a window it has said it does not have.

2026-11-23 09:57, live: "open TextEdit and type live text one" spent ten
seconds between asking for TextEdit and looking at it. The open waited for "a
window with a known frame" until ``JARVIS_OPEN_WINDOW_WAIT_S`` ran out, and
TextEdit had come up with no window. Read from the real apps that day
(``ax_windows.app_state``): Finder lists its desktop -- an AXScrollArea -- as
a window; TextEdit, no window on this Space and a titled one elsewhere.
"""
from __future__ import annotations

import asyncio
import json
import os
from typing import Any, Dict, List, Optional

import pytest

from backend.core import app_readiness as ar
from backend.core import desktop_open as d
from backend.core import turn_trace as tt
from tests.support.words_may_leave import words_may_leave  # noqa: F401 -- a fixture


def facts(*windows: Dict[str, Any], running=True, finished=True, ax="ok", hidden=False, active=False,
          elsewhere=0, pid=4321) -> Dict[str, Any]:
    return {"ok": True, "pid": pid, "running": running, "finished_launching": finished, "hidden": hidden,
            "active": active, "ax": ax, "windows": list(windows), "elsewhere": elsewhere}


def window(title="Untitled", frame=(100, 80, 600, 500), subrole="AXStandardWindow", minimized=False, panel="",
           wid: Optional[int] = 77) -> Dict[str, Any]:
    return {"window": title, "frame": list(frame) if frame else None, "subrole": subrole, "minimized": minimized,
            "panel": panel, "window_id": wid}


OPEN_PANEL = window("Open", subrole="AXDialog", panel="open", wid=91)


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    for name in [n for n in os.environ if n.startswith(("JARVIS_APP_", "JARVIS_OPEN_WINDOW", "JARVIS_TURN_TRACE"))]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JARVIS_TURN_TRACE_PATH", str(tmp_path / "turn-traces.jsonl"))
    monkeypatch.setenv("JARVIS_TURN_TRACE_LINGER_S", "0.1")
    ar.reset_for_tests()
    tt.reset_for_tests()
    yield
    tt.reset_for_tests()


# -- the four ready states, and what is not ready ------------------------------------------------

@pytest.mark.parametrize("given, state", [
    (facts(window()), ar.READY_WITH_WINDOW),
    (facts(), ar.READY_WINDOWLESS),                                              # TextEdit, no document
    (facts(OPEN_PANEL), ar.READY_WITH_OPEN_PANEL),                               # the Open dialog as its own window
    (facts(window(panel="open")), ar.READY_WITH_OPEN_PANEL),                     # ...or as a sheet on a window
    (facts(window(), OPEN_PANEL), ar.READY_WITH_OPEN_PANEL),                     # the dialog is what is being asked
    (facts(window(minimized=True)), ar.READY_MINIMIZED_OR_OTHER_SPACE),          # in the Dock
    (facts(elsewhere=1), ar.READY_MINIMIZED_OR_OTHER_SPACE),                     # on another Space
    (facts(window(), hidden=True), ar.READY_MINIMIZED_OR_OTHER_SPACE),           # Cmd-H: none of them is shown
    (facts(window(minimized=True), window("Notes")), ar.READY_WITH_WINDOW),      # one here is enough
    (facts(running=False), ar.NOT_RUNNING),
    (facts(finished=False), ar.LAUNCHING),
    # Finished launching but not serving its event loop: busy, hung, or not an app -- never "launching"
    (facts(window(), ax="no_answer"), ar.NOT_ANSWERING),
    (facts(finished=False, ax="no_answer"), ar.LAUNCHING),                       # the system says it is launching
    (facts(window(), ax="untrusted"), ar.READY_WITH_WINDOW),                     # no permission: the system's word
    ({"ok": False, "error": "Worker not running"}, ar.UNKNOWN),
    (None, ar.UNKNOWN),
])
def test_an_app_is_one_of_four_ready_states_or_not_ready(given, state):
    got = ar.classify(given)
    assert got.state == state and got.ready is (state in ar.READY)


def test_the_window_a_person_works_in_is_named_with_its_frame_and_id():
    got = ar.classify(facts(window("Find", subrole="AXFloatingWindow", wid=5), window("Letter", wid=9), active=True))
    assert (got.window, got.window_id, got.frame, got.front) == ("Letter", 9, (100, 80, 600, 500), True)
    panel = ar.classify(facts(window(), OPEN_PANEL))
    assert (panel.window, panel.window_id) == ("Open", 91)
    sheet = ar.classify(facts(window(panel="sheet")))
    assert sheet.state == ar.READY_WITH_WINDOW and sheet.sheet is True
    away = ar.classify(facts(window(minimized=True), window(minimized=True), elsewhere=3))
    assert (away.minimized, away.elsewhere, away.window) == (2, 3, "")


@pytest.mark.parametrize("given, words", [
    (facts(), "has no window open: a new document or window has to be made first"),
    (facts(OPEN_PANEL), "New Document button makes one"),
    (facts(window(minimized=True), elsewhere=2), "no window here (1 minimised, 2 on another Space)"),
    (facts(window("Letter")), 'is open with its window "Letter"'),
])
def test_each_state_is_said_in_words_the_hands_can_act_on(given, words):
    assert words in ar.classify(given).said("TextEdit")


# -- the two waits: for the launch, and one learned settle ---------------------------------------

class Worker:
    """Stands in for the hands' worker: answers ``app_state`` from a script
    (the last answer repeats) and records every command it was sent."""

    def __init__(self, *answers: Dict[str, Any]) -> None:
        self.answers, self.sent = list(answers), []

    async def request(self, cmd: Dict[str, Any], *, timeout: Optional[float] = None) -> Dict[str, Any]:
        self.sent.append(dict(cmd))
        if cmd.get("cmd") == "app_state":
            return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if cmd.get("cmd") == "app_focus":
            return {"ok": True, "front": True, "unminimized": True, "pid": cmd.get("pid")}
        return {"ok": False, "error": f"no stand-in for {cmd.get('cmd')}"}

    def asked(self, name: str) -> int:
        return sum(1 for c in self.sent if c.get("cmd") == name)


async def _timed(coro) -> tuple:
    loop = asyncio.get_running_loop()
    began = loop.time()
    return await coro, loop.time() - began


def test_an_app_already_running_with_no_window_is_ready_at_once_not_after_ten_seconds():
    worker = Worker(facts())                                             # running, answering, nothing to show

    ready, took = asyncio.run(_timed(ar.settle("TextEdit", actuator=worker)))
    assert ready.state == ar.READY_WINDOWLESS and took < 0.5 and worker.asked("app_state") == 1
    assert ready.settled_ms == 0.0                                       # nothing to settle: it was not launched now


def test_an_app_launched_now_is_waited_for_until_it_answers_then_given_one_short_settle(monkeypatch):
    monkeypatch.setenv("JARVIS_APP_SETTLE_S", "0.15")
    worker = Worker(facts(running=False), facts(finished=False), facts(ax="no_answer"), facts())

    ready, took = asyncio.run(_timed(ar.settle("TextEdit", actuator=worker)))
    assert ready.state == ar.READY_WINDOWLESS
    assert 0.15 <= took < 1.5, took                                      # its launch, then the settle -- never the 10 s
    assert ready.settled_ms >= 140 and worker.asked("app_state") >= 5


def test_the_settle_ends_the_moment_a_window_shows_and_is_learned_for_that_app(monkeypatch):
    monkeypatch.setenv("JARVIS_APP_SETTLE_S", "2.0")
    monkeypatch.setenv("JARVIS_APP_SETTLE_MAX_S", "5.0")
    worker = Worker(facts(finished=False), facts(), facts(), facts(OPEN_PANEL))

    ready, took = asyncio.run(_timed(ar.settle("Pages", actuator=worker)))
    assert ready.state == ar.READY_WITH_OPEN_PANEL and took < 1.0       # not the whole two seconds
    assert "pages" in ar._FIRST_WINDOW and ar._FIRST_WINDOW["pages"].count == 1
    assert ar.settle_s("Pages") == 2.0                                   # never below the floor...
    for _ in range(8):
        ar.learn_first_window("Slow App", 2.6)
    assert 2.6 < ar.settle_s("Slow App") <= 5.0                          # ...longer for an app whose window is slow
    monkeypatch.setenv("JARVIS_APP_SETTLE_MAX_S", "2.5")
    assert ar.settle_s("Slow App") == 2.5                                # ...never past the ceiling
    assert ar.settle_s("Never Seen") == 2.0


def test_a_window_already_there_when_it_answers_needs_no_settle():
    worker = Worker(facts(finished=False), facts(window("Letter")))

    ready, took = asyncio.run(_timed(ar.settle("TextEdit", actuator=worker)))
    assert ready.state == ar.READY_WITH_WINDOW and ready.settled_ms == 0.0 and took < 0.5


def test_a_launch_that_never_finishes_is_said_so_when_its_budget_ends(monkeypatch):
    monkeypatch.setenv("JARVIS_OPEN_WINDOW_WAIT_S", "0.2")
    worker = Worker(facts(finished=False))

    ready, took = asyncio.run(_timed(ar.settle("WhatsApp", actuator=worker)))
    assert ready.state == ar.LAUNCHING and not ready.ready and 0.2 <= took < 1.0


def test_what_cannot_be_asked_is_unknown_at_once():
    class Gone:
        async def request(self, cmd, *, timeout=None):
            raise ConnectionError("the worker closed its output")

    ready, took = asyncio.run(_timed(ar.settle("Notes", actuator=Gone())))
    assert ready.state == ar.UNKNOWN and took < 0.5


async def test_both_waits_are_stages_of_the_turns_trace(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_APP_SETTLE_S", "0.05")
    worker = Worker(facts(finished=False), facts())
    async with tt.turn("audiod-open-1", text="open text edit"):
        ready = await ar.settle("TextEdit", actuator=worker)
    assert ready.state == ar.READY_WINDOWLESS
    path = tmp_path / "turn-traces.jsonl"
    for _ in range(200):
        if path.exists() and path.read_text().strip():
            break
        await asyncio.sleep(0.02)
    spans = {s["name"]: s for s in json.loads(path.read_text().splitlines()[-1])["spans"]}
    assert spans["app.wait_ready"]["attrs"]["state"] == ar.READY_WINDOWLESS
    assert spans["app.classify_state"]["attrs"]["state"] == ar.READY_WINDOWLESS
    assert spans["app.classify_state"]["attrs"]["launched_now"] in (True, "True")


# -- an open acts on the state ------------------------------------------------------------------

class World:
    """An open on macOS with the worker stood in for and no desktop watch."""

    def __init__(self, monkeypatch, worker: Worker) -> None:
        from backend.core import desktop_watch as dw
        from backend.ghost_hands import silent_actuator as sa

        self.worker = worker
        monkeypatch.setattr(sa.SilentActuator, "get_instance", classmethod(lambda cls: worker))

        class NoWatch:
            live, state = False, None

            def start(self):
                return False
        monkeypatch.setattr(dw, "get_desktop_watch", lambda: NoWatch())

    async def open(self, app: str) -> d.OpenOutcome:
        async def opener():
            return d.OpenOutcome(True, "app", app, app, "launch_services", pid=4321)
        return await d._opened_where_seen_macos(opener(), app)


def test_an_open_of_a_windowless_app_returns_at_once_and_says_what_it_found(monkeypatch):
    world = World(monkeypatch, Worker(facts(active=True)))

    out, took = asyncio.run(_timed(world.open("TextEdit")))
    assert took < 0.5 and out.ok and out.readiness == ar.READY_WINDOWLESS and out.evidenced
    assert out.describe() == "Opened TextEdit; it is ready, with no window open yet (a new document or window can be made)"
    assert "has no window open" in out.ready_note and out.in_front is True


def test_an_open_that_lands_on_the_open_dialog_says_so(monkeypatch):
    world = World(monkeypatch, Worker(facts(OPEN_PANEL)))

    out = asyncio.run(world.open("TextEdit"))
    assert out.readiness == ar.READY_WITH_OPEN_PANEL and out.window == "Open"
    assert out.describe() == "Opened TextEdit; it is ready, at its Open dialog (New Document makes a document)"
    assert "New Document" in out.ready_note


def test_an_app_whose_windows_are_elsewhere_is_brought_forward_by_the_systems_own_means(monkeypatch):
    worker = Worker(facts(window(minimized=True)), facts(window(minimized=True)), facts(window("Letter"), active=True))
    world = World(monkeypatch, worker)

    out = asyncio.run(world.open("TextEdit"))
    assert worker.asked("app_focus") == 1 and [c for c in worker.sent if c["cmd"] == "app_focus"][0]["pid"] == 4321
    assert out.readiness == ar.READY_WITH_WINDOW and out.window == "Letter"


def test_the_launcher_is_the_systems_own_first_and_open_only_when_that_fails(monkeypatch):
    from pathlib import Path

    from backend.ghost_hands import installed_apps

    monkeypatch.setattr(installed_apps, "find", lambda name: Path("/System/Applications/TextEdit.app"))
    ran: List[List[str]] = []

    async def run(argv, timeout):
        ran.append(list(argv))
        return 0, ""
    monkeypatch.setattr(d, "_run", run)
    asked: List[tuple] = []

    async def native(bundle, *, activate):
        asked.append((str(bundle), activate))
        return 4321, ""
    monkeypatch.setattr(d, "_launch_native", native)
    out = asyncio.run(d._open_app_macos("text edit"))
    assert asked == [("/System/Applications/TextEdit.app", True)] and ran == []      # nothing forked
    assert out.ok and out.method == "launch_services" and out.pid == 4321 and out.resolved == "TextEdit"
    out = asyncio.run(d._open_app_macos("text edit", background=True))
    assert asked[-1] == ("/System/Applications/TextEdit.app", False) and ran == []

    async def refused(bundle, *, activate):
        return None, "a test session may not start or raise the operator's apps"
    monkeypatch.setattr(d, "_launch_native", refused)
    out = asyncio.run(d._open_app_macos("text edit"))
    assert ran == [["open", "-a", "/System/Applications/TextEdit.app"]] and out.ok and out.method == "open -a"


def test_a_worker_started_from_a_test_session_never_starts_or_raises_an_app(monkeypatch):
    from backend.ghost_hands import cgevent_worker as w

    monkeypatch.delenv("JARVIS_TESTS_MAY_USE_DESKTOP", raising=False)
    assert os.environ.get("PYTEST_CURRENT_TEST")                         # as a worker started here inherits it
    for name in ("app_launch", "app_focus"):
        refused = w._test_session_refusal({"cmd": name, "path": "/System/Applications/TextEdit.app"})
        assert refused == {"ok": False, "refused": "test_session",
                           "error": "a test session may not start or raise the operator's apps"}
    assert w._test_session_refusal({"cmd": "app_state", "app": "TextEdit"}) is None   # a read is a read
    monkeypatch.setenv("JARVIS_TESTS_MAY_USE_DESKTOP", "1")
    assert w._test_session_refusal({"cmd": "app_launch"}) is None        # a deliberate live run
    monkeypatch.delenv("JARVIS_TESTS_MAY_USE_DESKTOP")
    monkeypatch.delenv("PYTEST_CURRENT_TEST")
    assert w._test_session_refusal({"cmd": "app_launch"}) is None        # the kernel's own worker


# -- the hands work on what the app said it is showing --------------------------------------------

async def test_the_hands_first_look_is_told_what_the_app_said_and_every_stage_before_it_is_named(monkeypatch, tmp_path):
    from backend.core import app_hands as h
    from tests.core.test_app_hands import Actuator, Gate, brain_says

    note = ar.classify(facts(OPEN_PANEL)).said("TextEdit")

    async def open_app(name):
        return d.OpenOutcome(True, "app", name, "TextEdit", "launch_services", pid=4321,
                             readiness=ar.READY_WITH_OPEN_PANEL, ready_note=note)
    monkeypatch.setattr(d, "open_app", open_app)
    monkeypatch.setenv("JARVIS_APP_HANDS_SETTLE_S", "0")
    panel = {"elements": [{"id": "e1", "kind": "button", "label": "New Document", "can": ["press"]}]}
    doc = {"elements": [{"id": "e2", "kind": "text area", "label": "Body", "can": ["set"]}]}
    brain = brain_says({"op": "press", "id": "e1"}, {"op": "done", "summary": "Made a new document."})
    async with tt.turn("audiod-hands-1", text="open text edit and type live test one"):
        async with tt.span("step.operate_app"):
            out = await h.operate("text edit", "type live test one in a new document",
                                  actuator=Actuator([panel, doc, doc]), gate=Gate(), brain=brain)
    assert out.ended == h.DONE
    assert "When it was opened: TextEdit is open and showing the system's Open dialog" in brain.shown[0]
    assert "New Document button makes one" in brain.shown[0]
    assert "When it was opened" not in brain.shown[1]                    # told once, with the first look
    path = tmp_path / "turn-traces.jsonl"
    for _ in range(250):
        if path.exists() and path.read_text().strip():
            break
        await asyncio.sleep(0.02)
    names = [s["name"] for s in json.loads(path.read_text().splitlines()[-1])["spans"]]
    assert "hands.workspace" in names and "hands.first_capture" in names
    assert names.index("hands.workspace") < names.index("hands.first_capture")

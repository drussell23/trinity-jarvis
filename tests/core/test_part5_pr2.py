"""Part 5 live session, PR 2 (2026-11-16): JARVIS works in a window of its
OWN on its display, the user's windows and Space untouched, and every window
the app makes mid-task follows it there.

The live session: "in the background, open TextEdit and write a note"
fetched the user's TextEdit window from another Space (two visible Space
flicks, 19 s), then the hands pressed "New Document" and the new window opened
on the USER's screen -- nothing followed the app's windows mid-task, and the
lease pointed at a window that no longer existed.
"""
from __future__ import annotations

import asyncio
import json
import types
from typing import Any, Dict, List

import pytest

from backend.core import desktop_watch as dw, ghost_mode, ghost_placement as gp
from tests.core.test_ghost_workspace_part3a import (  # noqa: F401  (world is a fixture)
    GHOST_DISPLAY, NOTES, ON_USER, USER_APP, Worker, world,
)
from tests.support.words_may_leave import words_may_leave  # noqa: F401 -- a fixture

GHOST_FRAME = [1440 + 100, 100, 800, 600]


class OwnWorker(Worker):
    """The worker, plus the app's "new window" menu command: pressing it makes
    a new window (announced by the test through the watch)."""

    def __init__(self, *, has_new=True, **kw) -> None:
        super().__init__(**kw)
        self.has_new, self.made = has_new, []
        self.windows: Dict[int, List[int]] = {}

    async def request(self, cmd, *, timeout=None):
        if cmd["cmd"] == "ax_menu" and cmd.get("shortcut"):
            self.sent.append(dict(cmd))
            if not self.has_new:
                return {"ok": False, "error": "no menu item has that shortcut"}
            self.made.append(cmd)
            return {"ok": True, "pressed": "New Document"}
        if cmd["cmd"] == "ax_window" and cmd.get("window_id") in self.windows:
            self.sent.append(dict(cmd))
            return {"ok": True, "pid": NOTES, "window": "Untitled", "window_id": cmd["window_id"],
                    "frame": list(self.windows[cmd["window_id"]])}
        return await super().request(cmd, timeout=timeout)


def _new_window_on_press(world, worker, wid=5100):
    """When the shortcut is pressed, the app's new window opens on the user's
    screen and the watcher says so (as macOS does)."""
    real = worker.request

    async def request(cmd, *, timeout=None):
        out = await real(cmd, timeout=timeout)
        if cmd["cmd"] == "ax_menu" and cmd.get("shortcut") and out.get("ok"):
            worker.windows[wid] = list(ON_USER)

            async def later():
                await asyncio.sleep(0)
                await world.watch.say(dw.WINDOW_CREATED, {"app": "Notes", "pid": NOTES, "window": "Untitled",
                                                          "window_id": wid, "frame": tuple(ON_USER)})
            asyncio.ensure_future(later())
        return out
    worker.request = request
    return worker


@pytest.fixture
def placed_moves(world, monkeypatch):
    """The window manager's move: the window ends where it is told (by id)."""
    from backend.core import desktop_open

    async def move(state, display, target, seen):
        world.leases.order.append("moved")
        world.moves.append((display["id"], target, state.window_id))
        worker = world.worker
        if worker is not None:
            if state.window_id in getattr(worker, "windows", {}):
                worker.windows[state.window_id] = list(target)
            else:
                worker.frame = list(target)
        return await seen(state)
    monkeypatch.setattr(desktop_open, "move_to_display", move)
    monkeypatch.setenv("JARVIS_GHOST_NEW_WINDOW_WAIT_S", "1")
    return world


# ---------------------------------------------------------------- a window of JARVIS's own
def test_a_running_app_gets_a_new_window_of_jarviss_own_and_the_users_is_never_touched(world, placed_moves):
    worker = _new_window_on_press(world, OwnWorker())
    world.worker = worker
    out = asyncio.run(gp.own_window_on_ghost("Notes", actuator=worker))
    assert out.ended == gp.PLACED and out.window_id == 5100
    assert worker.made == [{"cmd": "ax_menu", "pid": NOTES, "shortcut": gp.new_window_shortcut()}]
    assert [m[2] for m in world.moves] == [5100]                       # only JARVIS's own window moved
    assert worker.frame == ON_USER and 4711 not in world.leases.records  # the user's stays theirs, unleased
    assert 5100 in world.leases.records                                # JARVIS's own is leased (show me)
    assert ("watch", NOTES) in world.watch.watched and ("unwatch", NOTES) in world.watch.watched


def test_an_app_with_no_new_window_command_says_so_and_moves_nothing(world, placed_moves):
    worker = OwnWorker(has_new=False)
    world.worker = worker
    out = asyncio.run(gp.own_window_on_ghost("Notes", actuator=worker))
    assert out.ended == gp.NO_OWN_WINDOW and world.moves == [] and world.leases.records == {}


def test_an_app_not_running_is_launched_out_of_sight_as_its_own(world, placed_moves, monkeypatch):
    launched = []

    async def launch(app, *, consent=None, actuator=None):
        launched.append((app, consent))
        return gp.Placement(gp.PLACED, app, "launched", NOTES, 5200, GHOST_FRAME)
    monkeypatch.setattr(gp, "launch_on_ghost", launch)
    worker = OwnWorker(running=False)
    out = asyncio.run(gp.own_window_on_ghost("Notes", actuator=worker))
    assert out.ended == gp.PLACED and launched == [("Notes", gp.OWN)]


def test_a_window_already_leased_on_jarviss_display_is_used_again(world, placed_moves):
    from backend.vision import ghost_persistence_manager as gpm
    worker = OwnWorker()
    worker.windows[5300] = list(GHOST_FRAME)
    world.leases.records[5300] = types.SimpleNamespace(window_id=5300, app_name="Notes")
    world.leases.where = gpm.ON_GHOST

    async def states():
        return dict(world.leases.records)
    world.leases.get_all_window_states = states
    out = asyncio.run(gp.own_window_on_ghost("Notes", actuator=worker))
    assert out.ended == gp.ALREADY and out.window_id == 5300 and worker.made == [] and world.moves == []


@pytest.mark.parametrize("raw, want", [
    (None, {"key": "n", "modifiers": 0}), ("cmd+n", {"key": "n", "modifiers": 0}),
    ("cmd+shift+n", {"key": "n", "modifiers": 1}), ("option+cmd+t", {"key": "t", "modifiers": 2}),
    ("ctrl+n", {"key": "n", "modifiers": 4 | 8}),
])
def test_the_new_window_command_is_configured_not_kept_per_app(monkeypatch, raw, want):
    if raw is None:
        monkeypatch.delenv("JARVIS_GHOST_NEW_WINDOW_SHORTCUT", raising=False)
    else:
        monkeypatch.setenv("JARVIS_GHOST_NEW_WINDOW_SHORTCUT", raw)
    assert gp.new_window_shortcut() == want


# ---------------------------------------------------------------- the task's windows, kept
def test_every_window_the_app_makes_during_the_task_goes_to_jarviss_display_and_becomes_its_own(world, placed_moves):
    worker = OwnWorker()
    world.worker = worker
    own = ghost_mode.OwnWindows(5100)

    async def run():
        async with gp.kept_on_ghost("Notes", NOTES, own, actuator=worker) as kept:
            assert kept is True
            worker.windows[5101] = list(ON_USER)                      # "New Document": on the user's screen
            await world.watch.say(dw.WINDOW_CREATED, {"app": "Notes", "pid": NOTES, "window": "Untitled 2",
                                                      "window_id": 5101, "frame": tuple(ON_USER)})
        assert world.watch.subscribers == []                           # let go after the task
        worker.windows[5102] = list(ON_USER)                          # after the task: not followed
        await world.watch.say(dw.WINDOW_CREATED, {"app": "Notes", "pid": NOTES, "window_id": 5102,
                                                  "frame": tuple(ON_USER)})
    asyncio.run(run())
    assert own.all() == [5100, 5101] and own.current() == 5101
    assert [m[2] for m in world.moves] == [5101] and 5101 in world.leases.records
    assert world.watch.watched == [("watch", NOTES), ("unwatch", NOTES)]


def test_without_a_watch_the_task_still_runs_unkept(world):
    world.watch.live = False
    own = ghost_mode.OwnWindows(5100)

    async def run():
        async with gp.kept_on_ghost("Notes", NOTES, own, actuator=OwnWorker()) as kept:
            return kept
    assert asyncio.run(run()) is False and world.watch.watched == []


def test_one_apps_watch_is_counted_so_the_first_to_let_go_does_not_end_the_others():
    sent: List[Dict[str, Any]] = []
    worker = types.SimpleNamespace(alive=lambda: True, writer=types.SimpleNamespace(
        write=lambda b: sent.append(json.loads(b)), drain=lambda: asyncio.sleep(0)))
    watch = dw.DesktopWatch()
    watch._worker = worker

    async def run():
        await watch.watch_app(NOTES)                                   # the launch's follower
        await watch.watch_app(NOTES)                                   # the task's keeper
        await watch.unwatch_app(NOTES)                                 # the launch lets go
        assert sent == [{"cmd": "watch_app", "pid": NOTES}]            # still watched
        sent.clear()
        await watch._rewatch()                                         # a restarted watcher
        assert sent == [{"cmd": "watch_app", "pid": NOTES}]
        await watch.unwatch_app(NOTES)                                 # the task lets go: now it ends
        assert sent[-1] == {"cmd": "unwatch_app", "pid": NOTES} and watch._watched == {}
    asyncio.run(run())


# ---------------------------------------------------------------- the hands in the task's own window
def test_own_windows_follow_the_newest_still_open():
    own = ghost_mode.OwnWindows(10)
    own.add(11)
    own.add(11)
    ws = ghost_mode.Workspace(True, pid=NOTES, own=own)
    assert ws.bound() == 11 and ws.target() == {"window_id": 11}
    assert own.gone(11) is True and ws.target() == {"window_id": 10}
    assert own.gone(10) is False and ws.target() == {}
    assert ghost_mode.Workspace(True, window_id=7).target() == {"window_id": 7}
    assert ghost_mode.Workspace(False).target() == {}


@pytest.mark.asyncio
async def test_the_hands_read_and_type_only_into_the_tasks_window_and_follow_it_when_replaced(monkeypatch):
    """TextEdit's Open panel (the task's first window) gives way to the
    document: the hands follow to the task's newer window -- every read and
    keystroke names it."""
    from backend.core import app_hands as h, ghost_geometry

    own = ghost_mode.OwnWindows(600)
    own.add(601)                                    # the document (kept_on_ghost added it)
    geometry = types.SimpleNamespace(contains=lambda x, y: True, display_id=21, name="JARVIS GHOST",
                                     frame=(1440, 0, 1920, 1080), visible=(1440, 0, 1920, 1080), scale=1.0)

    async def current():
        return geometry
    monkeypatch.setattr(ghost_geometry, "current", current)
    sent: List[Dict[str, Any]] = []
    field = {"id": "e1", "kind": "text area", "label": "Body", "can": ["set"], "focused": True, "context": ""}
    written = {"ok": True, "window": "Untitled", "elements": [{**field, "value": "hello"}]}

    class Actuator:
        async def request(self, cmd, *, timeout=None):
            sent.append(dict(cmd))
            if cmd["cmd"] == "ax_window":
                return {"ok": True, "pid": NOTES, "window_id": cmd.get("window_id"), "frame": GHOST_FRAME}
            if cmd["cmd"] == "input_state":
                return {"ok": True, "typing_is_safe": True, "front_pid": USER_APP}
            if cmd["cmd"] == "ax_view":
                if cmd.get("window_id") == 601 and not any(c.get("_gone") for c in sent):
                    sent[-1]["_gone"] = True
                    return {"ok": False, "gone": True, "error": "window 601 is no longer open"}
                return {"ok": True, "window": "Untitled", "elements": [field]} if len(
                    [c for c in sent if c["cmd"] == "ax_view"]) < 3 else written
            return {"ok": True}

    turns = iter([[{"op": "type", "id": "e1", "text": "hello"}], [{"op": "done", "summary": "Wrote hello."}]])

    async def brain(messages, tools, label):
        ops = next(turns)
        call = types.SimpleNamespace(name=h.STEP_TOOL, parsed_arguments=lambda: {"ops": ops})
        return None, types.SimpleNamespace(tool_calls=[call])
    from tests.core.test_app_hands import Gate
    monkeypatch.setenv("JARVIS_APP_HANDS_SETTLE_S", "0")
    out = await h.operate("Notes", "write hello", actuator=Actuator(), gate=Gate(), brain=brain, on_ghost=True,
                          own=own)
    reads = [c for c in sent if c["cmd"] in ("ax_view", "ax_window")]
    assert all("window_id" in c for c in reads)                       # never an unbound read
    assert [c["window_id"] for c in sent if c["cmd"] == "ax_view"][0] == 601
    assert own.current() == 600 and all(c["window_id"] == 600 for c in sent if c["cmd"] == "ax_view"
                                        and not c.get("_gone"))
    assert out.ok, out.summary


def test_keystrokes_for_a_window_go_only_once_it_is_the_apps_keyboard_window(monkeypatch):
    from backend.ghost_hands import ax_windows, cgevent_worker as cw
    monkeypatch.setattr(cw, "_bound_ax_calls", lambda: None)
    answers = {"made": True}
    monkeypatch.setattr(ax_windows, "make_keyboard_window", lambda pid, wid: answers["made"])
    monkeypatch.setattr(ax_windows, "keyboard_blocker", lambda pid, wid: None)       # nothing else holds it
    assert cw._keystrokes_to({"cmd": "type_unicode", "text": "x"}) is None           # unbound: as before
    assert cw._keystrokes_to({"cmd": "type_unicode", "window_id": 5}) == {
        "ok": False, "error": "keystrokes for one window need its process"}
    assert cw._keystrokes_to({"cmd": "type_unicode", "pid": NOTES, "window_id": 5}) is None
    answers["made"] = False
    refused = cw._keystrokes_to({"cmd": "key", "pid": NOTES, "window_id": 5})
    assert refused["ok"] is False and "another of its windows" in refused["error"]
    answers["made"] = None
    gone = cw._keystrokes_to({"cmd": "key", "pid": NOTES, "window_id": 5})
    assert gone["ok"] is False and gone["gone"] is True


def test_the_hands_keystroke_target_names_the_bound_window():
    from backend.core import app_hands as h
    run = h._Run(ghost_mode.Workspace(True, pid=NOTES, own=ghost_mode.OwnWindows(42)))
    assert h._keystroke_target(run, {"pid": 1, "window_id": 7}) == {"pid": NOTES, "window_id": 42}
    # On the user's screen: the window the hands read (tests/core/test_hands_keys_to_the_read_window.py)
    assert h._keystroke_target(h._Run(ghost_mode.USER), {}) == {}


# ---------------------------------------------------------------- the task flow
def _flow(monkeypatch, *, consent, own_result, user_result=None):
    from backend.core import ghost_task as gt
    calls: List[tuple] = []

    async def consent_of(app, step, words, brain=None):
        return consent, None

    async def own_window(app, *, actuator=None):
        calls.append(("own", app))
        return own_result

    async def to_ghost(app, *, consent=None, actuator=None, **kw):
        calls.append(("user's", consent))
        return user_result or gp.Placement(gp.NEEDS_CONSENT, app, "on your screen", NOTES, 4711, ON_USER,
                                           question="Shall I move it?")

    async def act(app, goal, **kw):
        calls.append(("act", kw.get("own").all() if kw.get("own") else None))
        return gt.TaskOutcome(gt.DONE, app, goal, "done")

    class Kept:
        def __init__(self, *a, **k):
            calls.append(("kept", a[1]))

        async def __aenter__(self):
            return True

        async def __aexit__(self, *exc):
            return False
    monkeypatch.setattr(gt, "_consent", consent_of)
    monkeypatch.setattr(gp, "own_window_on_ghost", own_window)
    monkeypatch.setattr(gp, "to_ghost", to_ghost)
    monkeypatch.setattr(gp, "kept_on_ghost", Kept)
    monkeypatch.setattr(gt, "act_on_ghost", act)
    monkeypatch.setattr(gt, "_remembered_way", lambda goal, app: asyncio.sleep(0, None))
    monkeypatch.setattr(gt, "_keep_way", lambda *a, **k: asyncio.sleep(0))
    monkeypatch.setattr(gt, "_remember_task", lambda *a, **k: None)
    monkeypatch.setattr(ghost_mode, "say", lambda text: asyncio.sleep(0))
    return gt, calls


def test_a_background_task_not_naming_a_window_works_in_jarviss_own(monkeypatch):
    gt, calls = _flow(monkeypatch, consent=None,
                      own_result=gp.Placement(gp.PLACED, "Notes", "mine", NOTES, 5100, GHOST_FRAME))
    out = asyncio.run(gt.run_in_background("Notes", "write hello", announce=False))
    assert out.ok and calls == [("own", "Notes"), ("kept", NOTES), ("act", [5100])]
    assert out.window_id == 5100


def test_a_command_naming_the_users_window_moves_that_window(monkeypatch):
    gt, calls = _flow(monkeypatch, consent=gp.NAMED, own_result=None,
                      user_result=gp.Placement(gp.PLACED, "Notes", "yours", NOTES, 4711, GHOST_FRAME))
    out = asyncio.run(gt.run_in_background("Notes", "write hello", announce=False))
    assert out.ok and calls[0] == ("user's", gp.NAMED) and ("own", "Notes") not in calls
    assert ("act", [4711]) in calls


def test_an_app_that_makes_no_second_window_asks_for_the_users(monkeypatch):
    gt, calls = _flow(monkeypatch, consent=None,
                      own_result=gp.Placement(gp.NO_OWN_WINDOW, "Notes", "no new-window command", NOTES))
    out = asyncio.run(gt.run_in_background("Notes", "write hello", announce=False))
    assert out.ended == gt.NEEDS_CONSENT and calls == [("own", "Notes"), ("user's", None)]


def test_the_judge_is_told_background_work_is_not_moving_the_users_window():
    import inspect
    from backend.core import intent_audit
    src = inspect.getsource(intent_audit.window_directive)
    assert "Doing the work in the background or out of sight is not" in src
    assert "in the background, open TextEdit and write a note" in src


def test_a_window_asked_for_by_id_is_that_window_or_none_never_another(monkeypatch):
    """Bound to JARVIS's own window: a missing one is None (strict), never the
    app's other window -- the user's -- in its place."""
    import sys
    from backend.ghost_hands import ax_windows as axw
    users, jarviss = object(), object()
    ids = {id(users): 4711, id(jarviss): 5100}
    monkeypatch.setitem(sys.modules, "ApplicationServices",
                        types.SimpleNamespace(AXUIElementCreateApplication=lambda pid: "app"))
    monkeypatch.setattr(axw, "_attr", lambda el, name: {"AXFocusedWindow": users, "AXMainWindow": users,
                                                        "AXWindows": [users, jarviss]}.get(name))
    monkeypatch.setattr(axw, "shown", lambda w: True)
    monkeypatch.setattr(axw, "describe_window", lambda pid, w: {"window_id": ids[id(w)]})
    monkeypatch.setattr(axw, "server_windows", lambda pid: {4711: {}, 5100: {}})
    monkeypatch.setattr(axw, "exact_window_id", lambda pid, w, listed=None: ids[id(w)] if ids[id(w)] in listed else None)
    monkeypatch.setattr(axw, "window_of", lambda app: users)
    assert axw.window_by_id(NOTES, 5100, strict=True) is jarviss
    assert axw.window_by_id(NOTES, 9999, strict=True) is None          # gone: never the user's instead
    assert axw.window_by_id(NOTES, 9999) is users                       # unbound callers: as before
    assert axw.keyboard_window_is(NOTES, 4711) is True and axw.keyboard_window_is(NOTES, 5100) is False

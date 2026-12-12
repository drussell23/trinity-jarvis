"""Ghost Workspace, Part 3a: putting a window on JARVIS's display, and nothing of the user's moving with it.

The operator's decisions (2026-11-15, docs/architecture/GHOST_WORKSPACE.md):
a window on the user's screen moves only with consent (decision 1: asked, or
named by the command); an app that grabs the front when launched is given
back at once on the watch's event, with a spoken note (decision 4). Every
move is leased BEFORE it happens and confirmed AFTER from the app's own
answer; the user's keyboard never stays pointed at a window that left.

Every test fakes the desktop watch, the worker, the lease store, yabai's
navigator and the window manager: none touches the real desktop.
"""
from __future__ import annotations

import asyncio
import dataclasses
import inspect
import json
import types
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from backend.core import desktop_open, desktop_truth as dt, desktop_watch as dw, ghost_mode
from backend.core import ghost_placement as gp
from backend.core.own_hardware import ghost_display_name

ROOT = Path(__file__).resolve().parents[2]
USER_DISPLAY = {"id": 1, "name": "Built-in Retina Display", "main": True, "frame": (0, 0, 1440, 900),
                "visible": (0, 25, 1440, 875), "scale": 2.0}
GHOST_DISPLAY = {"id": 21, "name": ghost_display_name(), "main": False, "frame": (1440, 0, 1920, 1080),
                 "visible": (1440, 0, 1920, 1080), "scale": 1.0}
ON_USER = [100, 100, 800, 600]
NOTES, USER_APP, OTHER_APP = 812, 501, 777


class Watch:
    """The desktop watch: its state, its subscribers, the watch commands sent."""

    def __init__(self, *, live: bool = True, displays=(USER_DISPLAY, GHOST_DISPLAY)) -> None:
        self.live = live
        self.state = dw.DesktopState(displays=tuple(displays))
        self.subscribers: List[Any] = []
        self.watched: List[tuple] = []

    def start(self) -> bool:
        return True

    def subscribe(self, cb):
        self.subscribers.append(cb)
        return lambda: self.subscribers.remove(cb) if cb in self.subscribers else None

    async def watch_app(self, pid):
        self.watched.append(("watch", pid))
        return True

    async def unwatch_app(self, pid):
        self.watched.append(("unwatch", pid))
        return True

    async def say(self, kind: str, detail: Dict[str, Any] = None, **front) -> None:
        state = dataclasses.replace(self.state, **front) if front else self.state
        for cb in list(self.subscribers):
            out = cb(dw.DesktopEvent(kind, state, self.state, dict(detail or {})))
            if inspect.isawaitable(out):
                await out


class Worker:
    """The CGEvent worker: Notes' window where it is; the front app as *fronts* says."""

    def __init__(self, *, frame=ON_USER, window_id=4711, fronts=(USER_APP,), running=True,
                 has_window=True, top=None) -> None:
        self.frame, self.window_id, self.fronts = list(frame), window_id, list(fronts)
        self.running, self.has_window, self.top = running, has_window, top
        self.sent: List[Dict[str, Any]] = []

    async def request(self, cmd, *, timeout=None):
        self.sent.append(dict(cmd))
        name = cmd["cmd"]
        if name == "ax_window":
            if not (self.running and self.has_window):
                return {"ok": False, "error": "not running" if not self.running else "no window"}
            return {"ok": True, "pid": NOTES, "window": "Shopping", "window_id": self.window_id,
                    "frame": list(self.frame)}
        if name == "input_state":
            front = self.fronts.pop(0) if len(self.fronts) > 1 else self.fronts[0]
            return {"ok": True, "typing_is_safe": True, "front_pid": front}
        if name == "ax_front":
            if cmd.get("bring"):
                return {"ok": True, "front": True, "pid": cmd.get("pid")}
            return {"ok": True, "front": False, "pid": NOTES} if self.running else {"ok": False, "error": "not running"}
        if name == "topmost_window":
            return {"ok": True, **(self.top or {"pid": None, "window_id": None})}
        return {"ok": True}

    def of(self, name):
        return [c for c in self.sent if c["cmd"] == name]


class Leases:
    def __init__(self, where=None) -> None:
        self.records: Dict[int, Dict[str, Any]] = {}
        self.returned: List[int] = []
        self.order: List[str] = []
        self.where = where

    async def record_teleportation(self, **kw):
        self.order.append("leased")
        self.records[kw["window_id"]] = kw

    async def record_return(self, window_id):
        self.returned.append(window_id)
        self.records.pop(window_id, None)

    async def get_window_state(self, window_id):
        return self.records.get(window_id)

    async def where_is(self, window_id):
        from backend.vision import ghost_persistence_manager as gpm
        return self.where or gpm.ELSEWHERE


@pytest.fixture
def world(monkeypatch):
    """The watch, the lease store, the truth and what is said -- all fakes;
    the window manager's move puts the window where it is told (or, with
    world.refuse, nowhere)."""
    from backend.vision import ghost_persistence_manager as gpm

    watch, leases, said = Watch(), Leases(), []
    world = types.SimpleNamespace(watch=watch, leases=leases, said=said, refuse=False, worker=None, moves=[],
                                  truth=dt.DesktopTruth(displays=(
                                      dt.Display(id=1, name="Built-in", is_ghost=False, main=True, frame=None,
                                                 visible=None, index=1, spaces=(1, 2, 3, 4), space_in_view=4),
                                      dt.Display(id=21, name="JARVIS GHOST", is_ghost=True, main=False, frame=None,
                                                 visible=None, index=2, spaces=(6,), space_in_view=6)),
                                      windows=(dt.Window(id=4711, app="Notes", title="Shopping", space=4,
                                                         display_id=1, reachable=True),)))

    async def move(state, display, target, seen):
        leases.order.append("moved")
        world.moves.append((display["id"], target))
        if not world.refuse and world.worker is not None:
            world.worker.frame = list(target)
        return await seen(state)

    async def truth(timeout=None):
        return world.truth

    async def say(text):
        said.append(text)
    monkeypatch.setattr(dw, "get_desktop_watch", lambda: watch)
    monkeypatch.setattr(gpm, "get_persistence_manager", lambda **k: leases)
    monkeypatch.setattr(desktop_open, "move_to_display", move)
    monkeypatch.setattr(dt, "bounded_truth", truth)
    monkeypatch.setattr(ghost_mode, "say", say)
    monkeypatch.setenv("JARVIS_GHOST_PLACE_CONFIRM_S", "0.2")
    return world


def place(world, worker, **kw):
    world.worker = worker
    return asyncio.run(gp.to_ghost("Notes", actuator=worker, **kw))


# -- decision 1: the user's window moves only with consent ------------------------------------------------

def test_a_window_on_the_users_screen_is_not_moved_without_consent(world):
    worker = Worker()
    out = place(world, worker)
    assert out.ended == gp.NEEDS_CONSENT and "Shall I move it to my display" in out.question
    assert world.moves == [] and world.leases.records == {}


@pytest.mark.parametrize("consent", [gp.NAMED, gp.ASKED, gp.OWN])
def test_with_consent_it_is_leased_first_moved_fitted_and_confirmed(world, consent):
    worker = Worker()
    out = place(world, worker, consent=consent)
    assert out.ended == gp.PLACED and out.ok
    assert world.leases.order == ["leased", "moved"]                      # the way home is on disk first
    lease = world.leases.records[4711]
    assert (lease["original_space"], lease["original_display"], lease["ghost_space"]) == (4, 1, 6)
    assert (lease["original_x"], lease["original_y"], lease["original_width"]) == (100, 100, 800)
    display, target = world.moves[0]
    assert display == 21 and target == desktop_open.fit_into(ON_USER, GHOST_DISPLAY)
    assert out.frame == target                                            # seen there, from the app's answer
    assert worker.of("ax_front") == []                                    # never brought into sight


def test_a_move_not_seen_on_the_ghost_display_fails_and_drops_its_lease(world):
    world.refuse = True
    out = place(world, Worker(), consent=gp.NAMED)
    assert out.ended == gp.FAILED and world.leases.returned == [4711]


def test_a_failed_move_whose_window_cannot_be_located_keeps_its_lease(world):
    from backend.vision import ghost_persistence_manager as gpm
    world.refuse = True
    world.leases.where = gpm.UNKNOWN
    out = place(world, Worker(), consent=gp.NAMED)
    assert out.ended == gp.FAILED and world.leases.returned == [] and 4711 in world.leases.records


def test_a_window_already_on_jarviss_display_is_leased_if_it_was_not(world):
    out = place(world, Worker(frame=[1500, 50, 800, 600]))
    assert out.ended == gp.ALREADY and 4711 in world.leases.records and world.moves == []


@pytest.mark.parametrize("why,setup", [
    ("not being watched", lambda w: setattr(w.watch, "live", False)),
    ("not there", lambda w: setattr(w.watch, "state", dw.DesktopState(displays=(USER_DISPLAY,)))),
])
def test_without_the_watch_or_the_ghost_display_nothing_moves(world, why, setup):
    setup(world)
    out = place(world, Worker(), consent=gp.NAMED)
    assert out.ended == gp.REFUSED and why in out.summary and world.moves == []


def test_a_window_whose_identity_cannot_be_told_is_not_moved(world):
    out = place(world, Worker(window_id=None), consent=gp.NAMED)
    assert out.ended == gp.FAILED and "couldn't promise to bring it back" in out.summary and world.moves == []


# -- the user's keyboard stays on their screen -------------------------------------------------------------

def test_moving_the_window_in_front_hands_the_focus_to_the_next_window_on_the_users_screen(world):
    worker = Worker(fronts=(NOTES, NOTES), top={"pid": OTHER_APP, "window_id": 3021})
    place(world, worker, consent=gp.NAMED)
    assert worker.of("topmost_window")[0]["exclude_window"] == 4711
    assert worker.of("ax_front") == [{"cmd": "ax_front", "pid": OTHER_APP, "bring": True}]
    assert any("Notes is on my display now" in s for s in world.said)


def test_when_the_next_window_is_the_same_apps_that_window_is_focused(world, monkeypatch):
    focused: List[tuple] = []

    async def ask(*args, timeout=None):
        focused.append(args)
        return dt.YabaiReply(dt.OK, None)
    monkeypatch.setattr(dt, "yabai_ask", ask)
    worker = Worker(fronts=(NOTES, NOTES), top={"pid": NOTES, "window_id": 5000})
    place(world, worker, consent=gp.NAMED)
    assert ("window", "--focus", "5000") in focused and worker.of("ax_front") == []


def test_a_move_that_brings_jarviss_app_forward_gives_the_users_app_back(world):
    worker = Worker(fronts=(USER_APP, NOTES))
    place(world, worker, consent=gp.NAMED)
    assert worker.of("ax_front") == [{"cmd": "ax_front", "pid": USER_APP, "bring": True}]
    assert any("Notes jumped in front; you're back where you were" in s for s in world.said)


# -- a window on a Space out of view ----------------------------------------------------------------------

def hidden(world):
    world.truth = dataclasses.replace(world.truth, windows=(dt.Window(id=4711, app="Notes", title="Shopping", space=2,
                                                             display_id=1, reachable=False),))


def test_a_window_on_a_hidden_space_is_never_fetched_and_the_users_screen_never_switched(world, monkeypatch):
    """2026-11-16 (Part 5): placement stepped the user's Space there and back
    (19 s, visible) for a task that needed no window of theirs. With SIP on no
    command moves it from there; it is said, with a window of JARVIS's own
    offered -- nothing leased, nothing moved, no Space switched."""
    from backend.vision import yabai_space_detector as ysd

    def no_navigator(*a, **k):
        raise AssertionError("the user's Space was switched")
    monkeypatch.setattr(ysd, "get_yabai_detector", no_navigator)
    hidden(world)
    out = place(world, Worker(), consent=gp.ASKED)
    assert out.ended == gp.REFUSED and "Space 2" in out.summary and "window of my own" in out.summary
    assert world.moves == [] and world.leases.records == {} and world.leases.order == []


# -- a launch out of sight (decision 4) --------------------------------------------------------------------

def launch(world, worker, monkeypatch, *, script, consent=None):
    """launch_on_ghost with open_app recorded; *script(watch)* plays the
    watcher's events once the app is opened."""
    opened: List[tuple] = []

    async def open_app(name, *, background=False):
        opened.append((name, background))
        await script(world.watch)
        return desktop_open.OpenOutcome(True, "app", name, name, "open -g -a")
    monkeypatch.setattr(desktop_open, "open_app", open_app)
    monkeypatch.setenv("JARVIS_GHOST_LAUNCH_WAIT_S", "1")
    monkeypatch.setenv("JARVIS_GHOST_LAUNCH_GUARD_S", "0")
    world.worker = worker

    async def go():
        out = await gp.launch_on_ghost("Notes", actuator=worker, consent=consent)
        await asyncio.sleep(0.05)                   # the follow period (0 s here) lets go
        return out
    return asyncio.run(go()), opened


def test_an_app_is_launched_without_coming_forward_and_its_window_routed_to_jarviss_display(world, monkeypatch):
    worker = Worker(running=False)

    async def script(watch):
        worker.running, worker.has_window = True, False
        await watch.say(dw.APP_LAUNCHED, {"app": "Notes", "pid": NOTES, "bundle": "com.apple.Notes"})

    async def window_later():
        await asyncio.sleep(0.01)
        worker.has_window = True
        await world.watch.say(dw.WINDOW_CREATED, {"app": "Notes", "pid": NOTES, "window": "Shopping",
                                                  "window_id": 4711, "frame": tuple(ON_USER)})

    async def scripted(watch):
        await script(watch)
        asyncio.ensure_future(window_later())
    out, opened = launch(world, worker, monkeypatch, script=scripted)
    assert opened == [("Notes", True)]                                    # open -g: not brought forward
    assert out.ended == gp.PLACED and world.moves and world.moves[0][0] == 21
    assert ("watch", NOTES) in world.watch.watched and ("unwatch", NOTES) in world.watch.watched


def test_an_app_that_grabs_the_front_on_launch_is_given_back_at_once_with_a_note(world, monkeypatch):
    worker = Worker(running=False)

    async def script(watch):
        worker.running = True
        await watch.say(dw.APP_LAUNCHED, {"app": "Notes", "pid": NOTES, "bundle": "com.apple.Notes"})
        await watch.say(dw.APP_ACTIVATED, None, app="Notes", pid=NOTES, bundle="com.apple.Notes")
    launch(world, worker, monkeypatch, script=script)
    assert {"cmd": "ax_front", "pid": USER_APP, "bring": True} in worker.sent
    assert any("Notes jumped in front; you're back where you were" in s for s in world.said)


def test_an_app_already_on_the_users_screen_still_needs_consent(world, monkeypatch):
    worker = Worker()

    async def script(watch):                       # pragma: no cover -- never opened
        raise AssertionError("an app with a window on the user's screen was launched again")
    out, opened = launch(world, worker, monkeypatch, script=script)
    assert out.ended == gp.NEEDS_CONSENT and opened == []


def test_an_app_running_without_a_window_is_not_waited_on_for_a_launch(world, monkeypatch):
    worker = Worker(has_window=False)

    async def script(watch):
        worker.has_window = True                   # open -g made its window; no app_launched comes
    out, _ = launch(world, worker, monkeypatch, script=script)
    assert out.ended == gp.PLACED and ("watch", NOTES) in world.watch.watched


# -- the watch and the launch, underneath --------------------------------------------------------------------

def test_the_watch_reports_a_watched_apps_windows_without_changing_the_front():
    st, _ = dw.apply(None, {"event": "state", "app": "Terminal", "pid": 1, "frame": [0, 0, 10, 10]})
    st2, detail = dw.apply(st, {"event": "window_created", "app": "Notes", "pid": NOTES, "window": "Shopping",
                                "window_id": 4711, "frame": [100, 100, 800, 600]})
    assert st2.app == "Terminal" and detail["window_id"] == 4711 and detail["frame"] == (100, 100, 800, 600)
    src = (ROOT / "backend/ghost_hands/desktop_watcher.py").read_text()
    assert '"AXWindowCreated"' in src and '"watch_app"' in src and "unwatch(info[\"pid\"])" in src


def test_watch_app_is_sent_to_the_watcher():
    written: List[bytes] = []
    worker = types.SimpleNamespace(alive=lambda: True, writer=types.SimpleNamespace(
        write=written.append, drain=lambda: asyncio.sleep(0)))
    watch = dw.DesktopWatch()
    watch._worker = worker
    assert asyncio.run(watch.watch_app(NOTES)) is True
    assert json.loads(written[0]) == {"cmd": "watch_app", "pid": NOTES}
    watch._worker = None
    assert asyncio.run(watch.unwatch_app(NOTES)) is False                 # no watcher: said, not pretended


def test_a_background_launch_is_open_g_and_is_not_placed_in_front(monkeypatch):
    from backend.ghost_hands import installed_apps          # which bundle: test_ghost_pr1_gaps
    monkeypatch.setattr(installed_apps, "find", lambda name: None)
    ran: List[List[str]] = []

    async def run(argv, timeout):
        ran.append(list(argv))
        return 0, ""

    async def never(*a, **k):
        raise AssertionError("a background launch was placed in front")
    monkeypatch.setattr(desktop_open, "_run", run)
    monkeypatch.setattr(desktop_open, "_opened_in_front", never)
    monkeypatch.setattr(desktop_open, "_IS_MACOS", True)
    monkeypatch.setattr(desktop_open, "_IS_WINDOWS", False)
    out = asyncio.run(desktop_open.open_app("Notes", background=True))
    assert out.ok and ran == [["open", "-g", "-a", "Notes"]]


def test_placement_on_the_users_screen_still_brings_the_window_into_sight():
    src = inspect.getsource(desktop_open.place_window)
    assert "move_to_display(" in src and "await _show(state)" in src
    assert "_show(" not in inspect.getsource(desktop_open.move_to_display)  # the shared move never shows


# -- the cost rule for Part 3: placement makes no model call ----------------------------------------------

def test_placement_and_launch_run_on_events_and_answers_never_on_a_model():
    """Placement, background launch and focus restore are driven by the
    desktop watch and confirmed by the app's and yabai's answers: no brain
    and no vision client is reachable from them (GHOST_WORKSPACE.md, cost
    criteria, Part 3)."""
    import ast
    tree = ast.parse((ROOT / "backend/core/ghost_placement.py").read_text())
    imported = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    imported |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    for model_path in ("voice_brain_lane", "local_vision_client", "prime_client", "claude_vision", "doubleword"):
        assert not any(model_path in m for m in imported), model_path

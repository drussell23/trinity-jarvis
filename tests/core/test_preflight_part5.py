"""Before the Part 5 live session (2026-11-15).

* "show me" brings back the windows that serve the one handed back -- a
  dialog, an alert, a panel raised while JARVIS worked on its own display --
  instead of leaving them stranded there (``DesktopTruth.dependents_of``,
  ``ghost_placement.hand_back``).
* JARVIS's memory file waits, boundedly, for another process holding it, and
  creates its schema in one transaction (``voice_memory``).
"""
from __future__ import annotations

import asyncio
import sqlite3
import types

import pytest

from backend.core import desktop_truth as dt


def _yabai_window(wid, pid, display, *, subrole="AXStandardWindow", root=True, frame=(1920, 0, 960, 540),
                  app="Safari"):
    x, y, w, h = frame
    return {"id": wid, "pid": pid, "app": app, "title": f"w{wid}", "space": 3, "display": display,
            "is-visible": True, "is-minimized": False, "is-hidden": False, "subrole": subrole,
            "root-window": root, "frame": {"x": float(x), "y": float(y), "w": float(w), "h": float(h)}}


# ---------------------------------------------------------------- the desktop model knows what serves what
@pytest.mark.asyncio
async def test_the_truth_reads_each_windows_process_frame_and_role():
    displays = [{"id": 1, "index": 1, "frame": {}}, {"id": 2, "index": 2, "frame": {}}]
    spaces = [{"index": 3, "display": 2, "is-visible": True}]
    windows = [_yabai_window(501, 88, 2), _yabai_window(777, 88, 2, subrole="AXDialog", frame=(2200, 200, 400, 180)),
               _yabai_window(778, 88, 2, subrole="AXStandardWindow", root=False),
               {"id": 9, "app": "Old yabai", "display": 1}]          # fields not said: defaults, not a fault

    async def ask(*args, **_):
        return dt.YabaiReply(status=dt.OK, data={"--displays": displays, "--spaces": spaces,
                                                 "--windows": windows}[args[1]])
    watch = types.SimpleNamespace(state=types.SimpleNamespace(displays=({"id": 1}, {"id": 2}), running=()),
                                  subscribe=lambda fn: None)
    truth = await dt.DesktopTruthSource(ask=ask, watch=watch).truth()
    w = truth.window(777)
    assert (w.pid, w.frame, w.subrole, w.root, w.depends) == (88, (2200, 200, 400, 180), "AXDialog", True, True)
    assert truth.window(501).depends is False and truth.window(778).depends is True       # a child window
    old = truth.window(9)
    assert (old.pid, old.frame, old.subrole, old.root, old.depends) == (None, None, "", True, False)


def _truth(*windows):
    return dt.DesktopTruth(windows=tuple(windows))


def _w(wid, pid, display, **kw):
    return dt.Window(id=wid, app="Safari", title=None, space=3, display_id=display, reachable=True, pid=pid,
                     frame=kw.pop("frame", (1920, 0, 960, 540)), **kw)


def test_dependents_are_the_same_process_on_the_same_display_children_first():
    truth = _truth(_w(501, 88, 2), _w(777, 88, 2, subrole="AXDialog"), _w(776, 88, 2, root=False),
                   _w(600, 88, 2),                                   # another document window: stands alone
                   _w(778, 88, 1, subrole="AXDialog"),               # on the user's display already
                   _w(900, 99, 2, subrole="AXDialog"),               # another app's dialog
                   _w(779, 88, 2, subrole="AXFloatingWindow"))       # leased in its own right
    assert [w.id for w in truth.dependents_of(501, exclude=[779])] == [776, 777]
    assert truth.dependents_of(12345) == [] and truth.dependents_of(None) == []
    assert _truth(dt.Window(1, "A", None, 1, None, True)).dependents_of(1) == []   # nothing known of it


# ---------------------------------------------------------------- show me brings the dialog along
def _world(monkeypatch, truth, *, dialog_moves=True):
    from backend.core import desktop_watch as dw, ghost_placement
    from backend.ghost_hands.silent_actuator import SilentActuator
    from backend.vision import ghost_persistence_manager as gpm

    user = {"id": 1, "index": 1, "name": "Built-in", "main": True, "frame": [0, 0, 1440, 900],
            "visible": [0, 25, 1440, 875]}
    ghost = {"id": 2, "index": 2, "name": "JARVIS GHOST", "main": False, "frame": [1920, 0, 1920, 1080],
             "visible": [1920, 0, 1920, 1080], "space_ids": [3]}
    frames = {501: [1920, 0, 960, 540], 777: [2400, 270, 480, 270]}
    calls = {"focus": [], "returned": []}

    class Actuator:
        async def request(self, cmd):
            if cmd.get("cmd") == "ax_window":
                wid = cmd.get("window_id", 501)
                return {"ok": True, "pid": 88, "window_id": wid, "frame": list(frames[wid])}
            if cmd.get("cmd") == "ax_place":
                if cmd.get("window_id") == 777 and not dialog_moves:
                    return {"ok": True, "frame": list(frames[777])}
                frames[cmd.get("window_id", 501)][:] = [int(v) for v in cmd["frame"]]
                return {"ok": True, "frame": list(frames[cmd.get("window_id", 501)])}
            return {"ok": True}

    class Manager:
        async def get_all_window_states(self):
            return {501: types.SimpleNamespace(window_id=501, app_name="Safari", original_x=100, original_y=100,
                                               original_width=800, original_height=600, teleported_at=1.0)}

        async def where_is(self, wid):
            return gpm.ON_GHOST

        async def where(self, wid):
            from backend.vision import ghost_persistence_manager as _gpm
            found = await self.where_is(wid)
            return found, (_gpm.DISPLAYS_UNKNOWN if found == _gpm.UNKNOWN else "")

        async def record_return(self, wid):
            calls["returned"].append(wid)
            return True

    async def yabai(*args, **_):
        if args[:2] == ("window", "--focus"):
            calls["focus"].append(int(args[2]))
        if args[:2] == ("query", "--windows"):
            return dt.YabaiReply(status=dt.OK, data={"is-floating": True, "display": 2, "space": 3,
                                                     "is-visible": True})
        return dt.YabaiReply(status=dt.OK, data={})

    async def bounded(timeout=None):
        return truth
    actuator = Actuator()
    monkeypatch.setattr(SilentActuator, "get_instance", lambda: actuator)
    monkeypatch.setattr(dw, "get_desktop_watch", lambda: types.SimpleNamespace(
        live=True, state=dw.DesktopState(displays=(user, ghost), app="Notes", pid=10, window="a.txt",
                                         frame=(0, 25, 600, 400), running=())))
    monkeypatch.setattr(dt, "yabai_ask", yabai)
    monkeypatch.setattr(dt, "bounded_truth", bounded)
    monkeypatch.setattr(gpm, "get_persistence_manager", lambda: Manager())
    return ghost_placement, actuator, calls, frames


@pytest.mark.asyncio
async def test_show_me_brings_the_windows_dialog_back_with_it_and_focuses_the_dialog(monkeypatch):
    truth = _truth(_w(501, 88, 2), _w(777, 88, 2, subrole="AXDialog", frame=(2400, 270, 480, 270)),
                   _w(900, 99, 2, subrole="AXDialog"))
    gp, actuator, calls, frames = _world(monkeypatch, truth)
    out = await gp.hand_back("Safari", actuator=actuator)
    assert [(p.window_id, p.ended, p.serves) for p in out] == [(501, gp.PLACED, None), (777, gp.PLACED, 501)]
    assert frames[777] == [360, 244, 360, 219]           # a quarter across and down, as it was on JARVIS's
    assert calls["focus"] == [777] and calls["returned"] == [501]   # the modal takes the focus; 501's lease ends


@pytest.mark.asyncio
async def test_a_dialog_that_does_not_come_back_is_said(monkeypatch):
    from backend.core import ghost_mode, ghost_task

    truth = _truth(_w(501, 88, 2), _w(777, 88, 2, subrole="AXDialog", frame=(2400, 270, 480, 270)))
    gp, actuator, calls, frames = _world(monkeypatch, truth, dialog_moves=False)
    monkeypatch.setenv("JARVIS_GHOST_PLACE_CONFIRM_S", "0.1")
    said = []

    async def say(text):
        said.append(text)
    monkeypatch.setattr(ghost_mode, "say", say)
    monkeypatch.setattr(ghost_task, "_LAST_FINISHED", None)
    shown = await ghost_task.show_me("Safari", window_id=501, actuator=actuator)
    assert shown.ended == ghost_task.SHOWN and shown.window_id == 501
    assert "Safari's dialog stayed on my display" in shown.summary and calls["focus"] == [501]


@pytest.mark.asyncio
async def test_no_desktop_reading_hands_back_the_window_alone(monkeypatch):
    gp, actuator, calls, frames = _world(monkeypatch, None)
    out = await gp.hand_back("Safari", actuator=actuator)
    assert [(p.window_id, p.ended) for p in out] == [(501, gp.PLACED)] and calls["focus"] == [501]


# ---------------------------------------------------------------- the memory file and another process
def test_the_memory_file_waits_for_another_process_then_opens_whole(tmp_path, monkeypatch):
    from backend.core import voice_memory as vm

    path = tmp_path / "mem" / "memory.db"
    path.parent.mkdir()
    other = sqlite3.connect(str(path), isolation_level=None)   # another process, mid-write, on a
    other.execute("CREATE TABLE t(x)")                          # file not yet in WAL: SQLite refuses
    other.execute("BEGIN IMMEDIATE")                            # the switch at once, without its wait
    other.execute("INSERT INTO t VALUES (1)")
    monkeypatch.setenv("JARVIS_MEMORY_BUSY_TIMEOUT_S", "5")

    async def scenario():
        memory = vm.VoiceMemory(path, model="none")
        loop = asyncio.get_running_loop()
        loop.call_later(0.3, lambda: other.execute("COMMIT"))      # it finishes while we wait
        try:
            assert await memory.plan_count() == 0                    # opened, after waiting
            tables = await memory._run(lambda: {r[0] for r in memory._conn().execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table', 'index')")})
            assert {"turns", "facts", "vectors", "activity", "plans", "turns_at", "activity_at"} <= tables
            assert await memory._run(lambda: memory._conn().execute("PRAGMA journal_mode").fetchone()[0]) == "wal"
        finally:
            await memory.close()
    asyncio.run(scenario())
    other.close()


def test_a_holder_past_the_bound_fails_the_open_and_leaks_nothing(tmp_path, monkeypatch):
    from backend.core import voice_memory as vm

    path = tmp_path / "mem" / "memory.db"
    path.parent.mkdir()
    other = sqlite3.connect(str(path), isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    monkeypatch.setenv("JARVIS_MEMORY_BUSY_TIMEOUT_S", "0.05")

    async def scenario():
        memory = vm.VoiceMemory(path, model="none")
        try:
            with pytest.raises(sqlite3.OperationalError):
                await memory._run(memory._conn)
            assert memory._db is None                                # nothing half-open kept
            other.execute("COMMIT")
            assert await memory.plan_count() == 0                    # the next use opens it
        finally:
            await memory.close()
    asyncio.run(scenario())
    other.close()
    assert vm.busy_timeout_s() == 0.05

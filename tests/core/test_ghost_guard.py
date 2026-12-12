"""JARVIS's own display holds only what JARVIS put there: a window macOS
returned to it is brought back to the user's (2026-11-13: Notes, once on the
ghost display, went back there every time BetterDisplay restored it)."""
from __future__ import annotations

import asyncio

from backend.core import desktop_watch as dw
from backend.core import ghost_guard as gg

MAIN = {"id": 1, "name": "Built-in Retina Display", "frame": [0, 0, 1440, 900], "visible": [0, 30, 1440, 799],
        "main": True}
GHOST = {"id": 7, "name": "JARVIS GHOST", "frame": [1440, 0, 2560, 1440], "visible": [1440, 0, 2560, 1440],
         "main": False}


def at(frame, wid=9, app="Notes", displays=(MAIN, GHOST)):
    s, _ = dw.apply(None, {"event": "state", "app": app, "pid": 5, "bundle": "com.apple.Notes", "window": "W",
                           "window_id": wid, "frame": frame, "displays": list(displays)})
    return s


def guard(teleported=(), placed=True):
    moves = []

    async def tele():
        return set(teleported)

    async def place(state, previous):
        moves.append(state.window_id)
        return [0, 30, 1400, 799] if placed else None
    return gg.GhostGuard(teleported=tele, place=place), moves


def run(g, *states):
    async def go():
        for s in states:
            await g.observe(dw.DesktopEvent(dw.APP_ACTIVATED, s, None))
    asyncio.run(go())


def test_a_stray_on_jarviss_display_is_returned():
    g, moves = guard()
    run(g, at([1444, 35, 2552, 1401]))
    assert moves == [9] and g.moved == 1


def test_a_window_jarvis_put_there_is_left_there():
    g, moves = guard(teleported={9})
    run(g, at([1444, 35, 2552, 1401]))
    assert moves == []


def test_windows_on_the_users_display_are_never_touched():
    g, moves = guard()
    run(g, at([4, 35, 1432, 790]))
    assert moves == []


def test_without_a_display_of_the_users_nothing_is_moved():
    g, moves = guard()
    run(g, at([1444, 35, 2552, 1401], displays=(GHOST,)))
    assert moves == []


def test_a_window_that_goes_back_after_being_returned_was_moved_on_purpose():
    g, moves = guard()
    ghost = at([1444, 35, 2552, 1401])
    run(g, ghost, ghost, ghost)
    assert moves == [9]                                             # returned once, then left


def test_a_window_that_could_not_be_moved_is_tried_again_next_time():
    g, moves = guard(placed=False)
    ghost = at([1444, 35, 2552, 1401])
    run(g, ghost, ghost)
    assert moves == [9, 9] and g.moved == 0


def test_a_window_already_stranded_when_it_starts_is_seen(monkeypatch):
    watch = dw.DesktopWatch()
    watch.state, watch._live = at([1444, 35, 2552, 1401]), True
    monkeypatch.setattr(watch, "start", lambda: True)
    monkeypatch.setattr(dw, "_WATCH", watch)
    g, moves = guard()

    async def go():
        assert g.start()
        await asyncio.sleep(0.05)
    asyncio.run(go())
    assert moves == [9]


def test_switched_off_it_follows_nothing(monkeypatch):
    monkeypatch.setenv("JARVIS_GHOST_GUARD_ENABLED", "false")
    assert gg.GhostGuard().start() is False


def test_the_system_event_monitor_starts_it_with_the_watch():
    import inspect
    from backend.macos_helper import system_event_monitor as sem
    assert "get_ghost_guard().start()" in inspect.getsource(sem.SystemEventMonitor._start_monitoring_tasks)



def test_a_window_spanning_displays_is_no_stray():
    """Finder's desktop reports one frame across every display."""
    g, moves = guard()
    run(g, at([0, 0, 4000, 1440], app="Finder"))
    assert moves == []

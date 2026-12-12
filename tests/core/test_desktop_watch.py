"""The desktop as events from macOS (one watcher process), not a dozen
``osascript`` a second (2026-11-13: System Events backed up behind them)."""
from __future__ import annotations

import asyncio
import subprocess
import sys
import textwrap


from backend.core import desktop_watch as dw


# ---------------------------------------------------------------- the state, line by line
def test_each_line_says_the_desktop_after_it():
    state, _ = dw.apply(None, {"event": "state", "app": "Finder", "pid": 1, "bundle": "com.apple.finder",
                               "window": "Recents", "window_id": 7, "frame": [0, 0, 800, 600],
                               "accessibility": True, "running": [{"app": "Finder", "pid": 1, "bundle": "f"}]})
    assert (state.app, state.window, state.window_id, state.frame) == ("Finder", "Recents", 7, (0, 0, 800, 600))
    assert state.accessibility and [a["app"] for a in state.running] == ["Finder"]
    state, launched = dw.apply(state, {"event": "app_launched", "app": "Notes", "pid": 2, "bundle": "n"})
    assert launched == {"app": "Notes", "pid": 2, "bundle": "n"} and len(state.running) == 2
    state, _ = dw.apply(state, {"event": "app_activated", "app": "Notes", "pid": 2, "bundle": "n",
                                "window": "Shopping", "window_id": 9, "frame": [1, 2, 3, 4]})
    assert (state.app, state.window, state.frame) == ("Notes", "Shopping", (1, 2, 3, 4))
    assert len(state.running) == 2                                   # activation keeps the running list
    retitled, _ = dw.apply(state, {"event": "window_changed", "app": "Notes", "pid": 2, "bundle": "n",
                                   "window": "Shopping (edited)", "window_id": 9, "frame": [1, 2, 3, 4]})
    assert retitled.window_key() == state.window_key()                # same window, new title
    state, quit_ = dw.apply(retitled, {"event": "app_terminated", "app": "Finder", "pid": 1, "bundle": "f"})
    assert quit_["app"] == "Finder" and [a["app"] for a in state.running] == ["Notes"]


# ---------------------------------------------------------------- the process
_FAKE = textwrap.dedent('''
    import json, sys
    say = lambda o: print(json.dumps(o), flush=True)
    say({"event": "state", "app": "Finder", "pid": 1, "bundle": "f", "running": []})
    for line in sys.stdin:
        cmd = json.loads(line)
        if cmd.get("cmd") == "state":
            say({"event": "app_activated", "app": "Notes", "pid": 2, "bundle": "n", "window": "W"})
        if cmd.get("cmd") == "die":
            sys.exit(3)
''')


def _spawner(tmp_path):
    script = tmp_path / "watcher.py"
    script.write_text(_FAKE)
    made = []

    def spawn(_path):
        proc = subprocess.Popen([sys.executable, str(script)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, start_new_session=True, bufsize=0)
        made.append(proc)
        return proc
    return spawn, made


def test_events_reach_subscribers_and_a_dead_watcher_is_restarted(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_DESKTOP_WATCH_RESTART_S", "0.05")
    spawn, made = _spawner(tmp_path)

    async def scenario():
        watch = dw.DesktopWatch(spawn=spawn)
        seen, awaited = [], []

        async def slow(event):
            awaited.append(event.kind)

        def broken(event):
            raise RuntimeError("a bad subscriber")
        watch.subscribe(broken)
        watch.subscribe(lambda e: seen.append((e.kind, e.state.app)))
        watch.subscribe(slow)
        assert watch.start() and await watch.wait_ready(5)
        nxt = asyncio.ensure_future(watch.next_event({dw.APP_ACTIVATED}, timeout=5))
        await asyncio.sleep(0.05)
        await watch.refresh()
        event = await nxt
        assert event.kind == dw.APP_ACTIVATED and event.state.app == "Notes" and event.previous.app == "Finder"
        assert await watch.next_event({dw.DISPLAYS_CHANGED}, timeout=0.05) is None
        watch._worker.writer.write(b'{"cmd": "die"}\n')
        await watch._worker.writer.drain()
        for _ in range(100):
            if watch.restarts and watch.live:
                break
            await asyncio.sleep(0.05)
        restarts = watch.restarts
        await watch.stop()
        await asyncio.sleep(0.05)
        return seen, awaited, restarts
    seen, awaited, restarts = asyncio.run(scenario())
    assert seen[:2] == [("state", "Finder"), ("app_activated", "Notes")]
    assert seen.count(("state", "Finder")) == 2 and restarts == 1     # restarted, the state said again
    assert "app_activated" in awaited                                   # coroutine subscribers too
    assert all(p.poll() is not None for p in made)                      # nothing left running


def test_where_it_cannot_run_it_says_so(monkeypatch):
    monkeypatch.setenv("JARVIS_DESKTOP_WATCH_ENABLED", "false")
    assert dw.DesktopWatch().start() is False and not dw.DesktopWatch().live


def test_the_watcher_process_never_polls():
    """It runs on macOS's notifications and timers set by a change: no
    sleep, no loop asking the desktop."""
    import inspect
    from backend.ghost_hands import desktop_watcher
    source = inspect.getsource(desktop_watcher)
    assert "time.sleep" not in source and "asyncio" not in source
    for name in ("NSWorkspaceDidActivateApplicationNotification", "AXObserverCreate",
                 "NSApplicationDidChangeScreenParametersNotification",
                 "NSWorkspaceActiveSpaceDidChangeNotification"):
        assert name in source


def test_the_watcher_is_an_application_so_macos_tells_it_when_displays_change():
    """Display changes are delivered only to a process running an
    APPLICATION's event loop. Under a console run loop the watcher reported
    none (2026-11-16: the ghost display attaching and the user's screen
    changing mode were both unseen) -- measured live: the same observers fire
    under ``runEventLoop`` and never under ``runConsoleEventLoop``."""
    import ast
    import inspect
    from backend.ghost_hands import desktop_watcher

    tree = ast.parse(inspect.getsource(desktop_watcher))
    called = {node.func.attr for node in ast.walk(tree)
              if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)}
    assert "runEventLoop" in called and "runConsoleEventLoop" not in called
    assert "sharedApplication" in called and "setActivationPolicy_" in called
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    assert "NSApplicationActivationPolicyProhibited" in names        # invisible: no Dock icon, never activated
    assert "CGDisplayRegisterReconfigurationCallback" not in called   # one source for a display change


# ---------------------------------------------------------------- the system event monitor
def test_the_event_monitor_says_the_watchs_changes_as_its_own_events(monkeypatch):
    from backend.macos_helper import system_event_monitor as sem

    monitor = sem.SystemEventMonitor()
    emitted = []

    async def emit(event):
        emitted.append(event)
    monitor._emit_event = emit
    spaces = []

    async def space():
        spaces.append(1)
        return True
    monitor._update_current_space = space
    s0, _ = dw.apply(None, {"event": "state", "app": "Finder", "pid": 1, "bundle": "f", "window": "Recents",
                            "running": [{"app": "Finder", "pid": 1, "bundle": "f"}]})
    s1, _ = dw.apply(s0, {"event": "app_activated", "app": "Notes", "pid": 2, "bundle": "n", "window": "Shopping"})
    s2, launched = dw.apply(s1, {"event": "app_launched", "app": "Mail", "pid": 3, "bundle": "m"})
    s3, quit_ = dw.apply(s2, {"event": "app_terminated", "app": "Mail", "pid": 3, "bundle": "m"})

    async def scenario():
        for event in (dw.DesktopEvent(dw.STATE, s0, None), dw.DesktopEvent(dw.APP_ACTIVATED, s1, s0),
                      dw.DesktopEvent(dw.WINDOW_CHANGED, s1, s1),                 # nothing new: no event
                      dw.DesktopEvent(dw.APP_LAUNCHED, s2, s1, launched),
                      dw.DesktopEvent(dw.APP_TERMINATED, s3, s2, quit_),
                      dw.DesktopEvent(dw.SPACE_CHANGED, s3, s3)):
            await monitor._on_desktop_event(event)
    asyncio.run(scenario())
    kinds = [(type(e).__name__, getattr(e, "app_name", ""), getattr(e.event_type, "name", "")) for e in emitted]
    assert ("WindowEvent", "Finder", "WINDOW_FOCUSED") in kinds and ("WindowEvent", "Notes", "WINDOW_FOCUSED") in kinds
    assert [k for k in kinds if k[0] == "WindowEvent"] == [("WindowEvent", "Finder", "WINDOW_FOCUSED"),
                                                          ("WindowEvent", "Notes", "WINDOW_FOCUSED")]
    assert ("AppEvent", "Mail", "APP_LAUNCHED") in kinds and ("AppEvent", "Mail", "APP_TERMINATED") in kinds
    assert monitor._frontmost_app == "n" and "m" not in monitor._running_apps and spaces == [1]


def test_with_the_watch_running_the_monitor_starts_no_polling_loop(monkeypatch):
    from backend.macos_helper import system_event_monitor as sem

    watch = dw.DesktopWatch()
    monkeypatch.setattr(watch, "start", lambda: True)
    monkeypatch.setattr(dw, "_WATCH", watch)
    monitor = sem.SystemEventMonitor()
    started = []
    monitor._create_monitoring_loop = lambda coro, name: (coro.close(), started.append(name))
    monitor._create_monitored_task = lambda coro, name: (coro.close(), started.append(name))
    asyncio.run(monitor._start_monitoring_tasks())
    assert not {"app_monitor", "window_monitor", "space_monitor"} & set(started)
    assert monitor._on_desktop_event in watch._subscribers

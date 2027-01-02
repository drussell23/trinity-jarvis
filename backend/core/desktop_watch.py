"""
desktop_watch - what is on the user's desktop, as macOS says it changes.

WHY
---
Five things asked the desktop the same questions on timers, each its own way:
``system_event_monitor`` ran an ``osascript`` through System Events every
100 ms (the focused window) and every 500 ms (the running apps) and queried
Spaces every 250 ms; the retired UAE context manager ran two ``osascript`` (one of
them starting a Python interpreter for the cursor) and a full-screen
``screencapture`` every 2 s. More than a dozen processes a second, answering
"nothing changed" -- System Events backed up behind them (2026-11-13: its
requests timing out at 3 s, an app's ``activate`` hanging 15 s).

WHAT
----
One watcher process (``ghost_hands/desktop_watcher``) turns macOS's own
notifications into events -- an app activated, launched or quit; the focused
window or its title changed; the Space or the displays changed -- and this
module keeps the result as one :class:`DesktopState` (front app, its focused
window, that window's id and frame, the running apps) and hands each change
to every subscriber. The watcher is restarted with backoff when it exits.

* :func:`get_desktop_watch` -- the process's one watch; ``start()`` once
  (macOS, ``JARVIS_DESKTOP_WATCH_ENABLED``); ``state`` is the latest;
  ``subscribe(callback)`` gets every :class:`DesktopEvent` (a callback may
  be a coroutine function; its failure is logged, never propagated).
* ``live`` says whether events are arriving: a consumer that has no other way
  to know (the watcher could not start) keeps its own fallback.

Configuration:
  JARVIS_DESKTOP_WATCH_ENABLED        false: never started (true)
  JARVIS_DESKTOP_WATCH_RESTART_S      first restart delay (1); doubles to
  JARVIS_DESKTOP_WATCH_RESTART_MAX_S  at most (60); reset after a minute of life
  JARVIS_DESKTOP_WINDOW_DEBOUNCE_S / _MAX_DELAY_S   (the watcher's, see there)
"""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import sys
import time
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

APP_ACTIVATED = "app_activated"
WINDOW_CHANGED = "window_changed"
APP_LAUNCHED = "app_launched"
APP_TERMINATED = "app_terminated"
#: A window of a WATCHED app (``DesktopWatch.watch_app``) was created / moved
#: -- its detail is the window ({app, pid, window, window_id, frame}); the
#: front window the state holds is not changed by it.
WINDOW_CREATED = "window_created"
WINDOW_MOVED = "window_moved"
#: A window of a watched app was minimised / restored / closed -- its detail
#: is the window as for WINDOW_CREATED (a closed one: as it was last known).
WINDOW_MINIMIZED = "window_minimized"
WINDOW_RESTORED = "window_restored"
WINDOW_CLOSED = "window_closed"
#: Every event about one window of a watched app.
WINDOW_EVENTS = frozenset({WINDOW_CREATED, WINDOW_MOVED, WINDOW_MINIMIZED, WINDOW_RESTORED, WINDOW_CLOSED})
SPACE_CHANGED = "space_changed"
DISPLAYS_CHANGED = "displays_changed"
#: The screens went to sleep / woke (NSWorkspace): while asleep, macOS has no
#: active display -- nothing on them can be seen, and the window manager can
#: list none (desktop_truth).
SCREENS_SLEPT = "screens_slept"
SCREENS_WOKE = "screens_woke"
STATE = "state"


def _num(name: str, default: float, lo: float, hi: float) -> float:
    try:
        return min(hi, max(lo, float((os.environ.get(name) or "").strip() or default)))
    except ValueError:
        return default


def enabled() -> bool:
    flag = (os.environ.get("JARVIS_DESKTOP_WATCH_ENABLED") or "true").strip().lower()
    return sys.platform == "darwin" and flag not in ("0", "false", "no", "off")


@dataclass(frozen=True)
class DesktopState:
    """The desktop as last said."""
    app: str = ""
    pid: Optional[int] = None
    bundle: str = ""
    window: str = ""                                  # the focused window's title
    window_id: Optional[int] = None                   # the window server's id (screencapture -l)
    frame: Optional[Tuple[int, int, int, int]] = None  # x, y, width, height (points)
    running: Tuple[Dict[str, Any], ...] = ()          # regular apps: {app, pid, bundle}
    accessibility: bool = False
    #: Every display: {id, name, frame, visible (not under the menu bar /
    #: Dock), main, scale (pixels per point)} -- global points, top-left
    #: origin, like window frames.
    displays: Tuple[Dict[str, Any], ...] = ()
    #: The screens are asleep (from the watcher's sleep/wake notifications).
    screens_asleep: bool = False
    at: float = field(default_factory=time.time)

    @staticmethod
    def is_jarviss(display: Optional[Dict[str, Any]]) -> bool:
        """Is *display* JARVIS's own virtual display (``own_hardware``: known
        by its name)?"""
        from backend.core.own_hardware import ghost_display_spellings

        own = {n.lower() for n in ghost_display_spellings()}
        return display is not None and str(display.get("name") or "").strip().lower() in own

    def user_displays(self) -> List[Dict[str, Any]]:
        """The displays that are the user's: all but JARVIS's own, main first."""
        mine = [d for d in self.displays if not self.is_jarviss(d)]
        return sorted(mine, key=lambda d: not d.get("main"))

    def display_of(self, frame: Optional[Tuple[int, ...]]) -> Optional[Dict[str, Any]]:
        """The display *frame*'s centre is on, or None (off every display)."""
        if not frame or len(frame) != 4:
            return None
        cx, cy = frame[0] + frame[2] / 2.0, frame[1] + frame[3] / 2.0
        for display in self.displays:
            x, y, w, h = display.get("frame") or (0, 0, 0, 0)
            if x <= cx < x + w and y <= cy < y + h:
                return display
        return None

    def within(self, frame: Optional[Tuple[int, ...]]) -> Optional[Dict[str, Any]]:
        """The display *frame* lies ENTIRELY on, or None -- a window spanning
        displays (Finder's desktop reports one, [0, 0, 4000, 1440]) is on no
        one display."""
        if not frame or len(frame) != 4:
            return None
        x, y, w, h = frame
        for display in self.displays:
            dx, dy, dw, dh = display.get("frame") or (0, 0, 0, 0)
            if dx <= x and dy <= y and x + w <= dx + dw and y + h <= dy + dh:
                return display
        return None

    def on_user_display(self, frame: Optional[Tuple[int, ...]]) -> Optional[bool]:
        """Is *frame* where the user can see it -- on one of their displays?
        None when that cannot be told (no frame, or no displays known)."""
        if not frame or not self.displays:
            return None
        where = self.display_of(frame)
        return where is not None and where in self.user_displays()

    def window_key(self) -> Tuple[Any, ...]:
        """Which window, where -- equal while the same window stays put
        (a title that changes does not change it)."""
        return (self.pid, self.window_id, self.frame)


@dataclass(frozen=True)
class DesktopEvent:
    kind: str
    state: DesktopState                               # the desktop after the change
    previous: Optional[DesktopState]                  # before it
    detail: Dict[str, Any] = field(default_factory=dict)   # the app launched / quit


def _front(data: Dict[str, Any]) -> Dict[str, Any]:
    frame = data.get("frame")
    return {"app": str(data.get("app") or ""), "pid": data.get("pid"), "bundle": str(data.get("bundle") or ""),
            "window": str(data.get("window") or ""), "window_id": data.get("window_id"),
            "frame": tuple(int(v) for v in frame) if isinstance(frame, (list, tuple)) and len(frame) == 4 else None}


def apply(state: Optional[DesktopState], data: Dict[str, Any]) -> Tuple[DesktopState, Dict[str, Any]]:
    """The state after the watcher's line *data*, and the detail of the event
    (the app that launched or quit). Pure: the transport's test drives it."""
    kind = data.get("event")
    now = time.time()
    if kind == STATE:
        running = tuple(_app(a) for a in data.get("running") or () if isinstance(a, dict))
        return DesktopState(**_front(data), running=running, accessibility=bool(data.get("accessibility")),
                            displays=_displays(data), at=now), {}
    base = state or DesktopState()
    if kind == DISPLAYS_CHANGED and "displays" in data:
        return replace(base, displays=_displays(data), at=now), {}
    if kind in (SCREENS_SLEPT, SCREENS_WOKE):
        return replace(base, screens_asleep=kind == SCREENS_SLEPT, at=now), {}
    if kind in (APP_ACTIVATED, WINDOW_CHANGED):
        return replace(base, **_front(data), at=now), {}
    if kind == APP_LAUNCHED:
        app = _app(data)
        running = tuple(a for a in base.running if a.get("pid") != app["pid"]) + (app,)
        return replace(base, running=running, at=now), app
    if kind in WINDOW_EVENTS:
        return replace(base, at=now), _front(data)
    if kind == APP_TERMINATED:
        app = _app(data)
        return replace(base, running=tuple(a for a in base.running if a.get("pid") != app["pid"]), at=now), app
    return replace(base, at=now), {}


def _displays(data: Dict[str, Any]) -> Tuple[Dict[str, Any], ...]:
    out = []
    for d in data.get("displays") or ():
        if isinstance(d, dict) and isinstance(d.get("frame"), (list, tuple)) and len(d["frame"]) == 4:
            scale = d.get("scale")
            out.append({"id": d.get("id"), "name": str(d.get("name") or ""), "main": bool(d.get("main")),
                        "frame": tuple(int(v) for v in d["frame"]),
                        "visible": tuple(int(v) for v in (d.get("visible") or d["frame"])),
                        # None when the watcher did not say (an older watcher): never assumed 1 or 2.
                        "scale": float(scale) if isinstance(scale, (int, float)) and scale > 0 else None})
    return tuple(out)


def _app(data: Dict[str, Any]) -> Dict[str, Any]:
    return {"app": str(data.get("app") or ""), "pid": data.get("pid"), "bundle": str(data.get("bundle") or "")}


Subscriber = Callable[[DesktopEvent], Any]


class DesktopWatch:
    """The watcher process and the state it reports."""

    def __init__(self, *, spawn: Any = None) -> None:
        self._spawn = spawn
        self.state: Optional[DesktopState] = None
        self._subscribers: List[Subscriber] = []
        self._task: Optional[asyncio.Task] = None
        self._worker: Any = None
        self._live = False
        self._ready: Optional[asyncio.Event] = None       # made on the loop that starts it
        self._delivering: set = set()
        #: pid -> how many callers asked for its windows (watch_app): the
        #: watcher observes it while any still does, and again after a restart.
        self._watched: Dict[int, int] = {}
        #: Who follows the Accessibility reader (``ghost_hands.ax_desk``): (each thing it says, a new watcher started).
        self._reader_followers: List[Tuple[Callable[[Dict[str, Any]], None], Callable[[], Any]]] = []
        self.events = 0
        self.restarts = 0

    @property
    def live(self) -> bool:
        """Events are arriving: the watcher is running and said the state."""
        return self._live

    def subscribe(self, callback: Subscriber) -> Callable[[], None]:
        """*callback* gets every event from now on; returns its unsubscribe."""
        self._subscribers.append(callback)

        def unsubscribe() -> None:
            if callback in self._subscribers:
                self._subscribers.remove(callback)
        return unsubscribe

    async def next_event(self, kinds: Any, timeout: float) -> Optional[DesktopEvent]:
        """The next event of one of *kinds*, or None after *timeout* -- for a
        consumer that refreshes on a change and, failing one, on a backstop."""
        wanted = set(kinds)
        waiter: "asyncio.Future" = asyncio.get_running_loop().create_future()

        def take(event: DesktopEvent) -> None:
            if event.kind in wanted and not waiter.done():
                waiter.set_result(event)
        unsubscribe = self.subscribe(take)
        try:
            return await asyncio.wait_for(waiter, timeout=timeout)
        except asyncio.TimeoutError:
            return None
        finally:
            unsubscribe()

    def start(self) -> bool:
        """Start watching (once). False where it cannot run (not macOS, or
        switched off): the caller keeps its own way of knowing."""
        if not enabled() and self._spawn is None:
            return False
        if self._task is None or self._task.done():
            self._ready = asyncio.Event()
            self._task = asyncio.ensure_future(self._run())
        return True

    async def wait_ready(self, timeout: float) -> bool:
        """Wait (at most *timeout*) for the first state. True once live."""
        if self._ready is None:
            return False
        try:
            await asyncio.wait_for(self._ready.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            return False
        return self._live

    async def refresh(self) -> None:
        """Ask the watcher to say the whole state again."""
        await self._send({"cmd": "state"})

    async def watch_app(self, pid: int) -> bool:
        """Have the watcher report *pid*'s windows as they are created and
        moved (WINDOW_CREATED / WINDOW_MOVED) -- an app that is not in front
        is otherwise not observed. Counted per caller: a launch and the task
        around it may both watch one app, and the first to let go must not
        end the other's watch (each call is paired with an
        :meth:`unwatch_app`). False when the watcher is not running."""
        pid = int(pid)
        self._watched[pid] = self._watched.get(pid, 0) + 1
        if self._watched[pid] > 1:
            return self._worker is not None and self._worker.alive()
        return await self._send({"cmd": "watch_app", "pid": pid})

    async def unwatch_app(self, pid: int) -> bool:
        """One caller lets go of *pid*; the watcher stops observing it when the
        last does."""
        pid = int(pid)
        left = self._watched.get(pid, 0) - 1
        if left > 0:
            self._watched[pid] = left
            return True
        self._watched.pop(pid, None)
        return await self._send({"cmd": "unwatch_app", "pid": pid})

    def follow_reader(self, told: Callable[[Dict[str, Any]], None], restarted: Callable[[], Any]) -> Callable[[], None]:
        """*told* gets all the Accessibility reader says; returns its unsubscribe. Apart from :meth:`subscribe`:
        a control may change with each key pressed, and the desktop's subscribers would look at the desktop again."""
        one = (told, restarted)
        self._reader_followers.append(one)

        def unfollow() -> None:
            if one in self._reader_followers:
                self._reader_followers.remove(one)
        return unfollow

    async def ask_reader(self, cmd: Dict[str, Any]) -> bool:
        """A request for the Accessibility reader; False when the watcher is not running."""
        return await self._send(cmd)

    def _reader_said(self, data: Dict[str, Any]) -> None:
        for told, _restarted in list(self._reader_followers):
            try:
                told(data)
            except Exception as exc:  # noqa: BLE001 -- one follower never stops the others; what was read is not said
                logger.warning("[DesktopWatch] a follower failed on %s: %s", data.get("event"), type(exc).__name__)

    async def _rewatch(self) -> None:
        """A (re)started watcher observes again every app still watched."""
        for pid in list(self._watched):
            await self._send({"cmd": "watch_app", "pid": pid})
        for _told, restarted in list(self._reader_followers):
            try:
                await restarted()
            except Exception as exc:  # noqa: BLE001 -- its reader stays off; the watcher itself runs on
                logger.warning("[DesktopWatch] the Accessibility reader stays off: %s", type(exc).__name__)

    async def _send(self, cmd: Dict[str, Any]) -> bool:
        worker = self._worker
        if worker is None or not worker.alive():
            return False
        import json
        worker.writer.write((json.dumps(cmd) + "\n").encode())
        await worker.writer.drain()
        return True

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except BaseException:  # noqa: BLE001 -- stopping
                pass
        await self._end()

    async def _end(self) -> None:
        worker, self._worker = self._worker, None
        self._live = False
        if worker is not None:
            from backend.ghost_hands.worker_process import end_worker
            await end_worker(worker.proc, worker.writer)

    async def _run(self) -> None:
        from backend.ghost_hands.worker_process import start_worker

        script = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                              "ghost_hands", "desktop_watcher.py")
        delay = _num("JARVIS_DESKTOP_WATCH_RESTART_S", 1.0, 0.05, 600)
        while True:
            started = time.monotonic()
            try:
                self._worker = await start_worker(script, "desktop-watcher.log", spawn=self._spawn)
                await self._rewatch()
                await self._read(self._worker.reader)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 -- restarted below
                logger.warning("[DesktopWatch] watcher failed: %r", exc)
            finally:
                await self._end()
            if time.monotonic() - started > 60:
                delay = _num("JARVIS_DESKTOP_WATCH_RESTART_S", 1.0, 0.05, 600)
            self.restarts += 1
            logger.warning("[DesktopWatch] watcher ended; restarting in %.1fs", delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, _num("JARVIS_DESKTOP_WATCH_RESTART_MAX_S", 60.0, 0.1, 3600))

    async def _read(self, reader: asyncio.StreamReader) -> None:
        while True:
            raw = await reader.readline()
            if not raw:
                return                                 # the watcher exited
            try:
                data = json.loads(raw.decode())
            except ValueError:
                continue
            if data.get("event") == "unavailable":
                logger.warning("[DesktopWatch] %s", data.get("error"))
                continue
            if str(data.get("event")).startswith("ax_"):
                self._reader_said(data)
                continue
            previous = self.state
            self.state, detail = apply(previous, data)
            self.events += 1
            if data.get("event") == STATE and not self._live:
                self._live = True
                if self._ready is not None:
                    self._ready.set()
                logger.info("[DesktopWatch] watching (front: %s; accessibility %s)", self.state.app,
                            "on" if self.state.accessibility else "OFF -- window titles unavailable")
            self._deliver(DesktopEvent(str(data.get("event")), self.state, previous, detail))

    def _deliver(self, event: DesktopEvent) -> None:
        for callback in list(self._subscribers):
            try:
                outcome = callback(event)
            except Exception as exc:  # noqa: BLE001 -- one subscriber never stops the others
                logger.warning("[DesktopWatch] a subscriber failed on %s: %r", event.kind, exc)
                continue
            if inspect.isawaitable(outcome):
                task = asyncio.ensure_future(outcome)
                self._delivering.add(task)
                task.add_done_callback(self._delivered)

    def _delivered(self, task: "asyncio.Future") -> None:
        self._delivering.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.warning("[DesktopWatch] a subscriber failed: %r", task.exception())

    def status(self) -> Dict[str, Any]:
        return {"live": self._live, "events": self.events, "restarts": self.restarts,
                "front": self.state.app if self.state else None, "subscribers": len(self._subscribers)}


_WATCH: Optional[DesktopWatch] = None


def get_desktop_watch() -> DesktopWatch:
    global _WATCH
    if _WATCH is None:
        _WATCH = DesktopWatch()
    return _WATCH


def reset_for_tests() -> None:
    global _WATCH
    _WATCH = None


__all__ = ["APP_ACTIVATED", "APP_LAUNCHED", "APP_TERMINATED", "DISPLAYS_CHANGED", "DesktopEvent",
           "DesktopState", "DesktopWatch", "SCREENS_SLEPT", "SCREENS_WOKE", "SPACE_CHANGED", "STATE",
           "WINDOW_CHANGED", "WINDOW_CREATED", "WINDOW_MOVED", "apply", "enabled",
           "get_desktop_watch", "reset_for_tests"]

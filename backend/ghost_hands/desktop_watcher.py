#!/usr/bin/env python3
"""
Desktop Watcher -- the user's desktop as EVENTS, from macOS itself.

One process (started by ``backend.core.desktop_watch``; the kernel never
imports AppKit -- ``macos_helper.lock_state_listener`` says why) runs a Cocoa
run loop and writes one JSON line per change:

  {"event":"state", ...}             at start and on {"cmd":"state"}: everything below
  {"event":"app_activated","app":"Notes","pid":812,"bundle":"com.apple.Notes",
   "window":"Shopping","window_id":4711,"frame":[x,y,w,h]}
  {"event":"window_changed", ...same fields...}   the front app's focused window or its title
  {"event":"app_launched","app":..,"pid":..,"bundle":..}
  {"event":"app_terminated","app":..,"pid":..,"bundle":..}
  {"event":"window_created","app":..,"pid":..,"window":..,"window_id":..,"frame":[..]}
  {"event":"window_moved", ...same fields...}   a window of an app being WATCHED (below)
  {"event":"window_minimized", ...} / {"event":"window_restored", ...}   one of its windows was minimised / restored
  {"event":"window_closed","app":..,"pid":..,"window":..,"window_id":..,"frame":[..]}
                                     one of its windows was closed (as it was last known: a closed
                                     window can no longer be asked)
  {"event":"space_changed"}
  {"event":"screens_slept"} / {"event":"screens_woke"}   the screens went to sleep / woke (then displays_changed)
  {"event":"displays_changed","displays":[{"id":1,"name":"Built-in Retina Display",
   "frame":[x,y,w,h],"visible":[x,y,w,h],"main":true,"scale":2.0}, ...]}   (also in "state")

  {"event":"ax_on"|"ax_refused"|"ax_changed"|"ax_found"|"ax_slow", ...}   the Accessibility reader, off until
                                     the kernel turns it on (``ax_desk``)

Where each comes from -- nothing here polls:
  * NSWorkspace notifications: an app activated, launched, terminated; the
    active Space changed.
  * An Accessibility observer (AXObserver) on the FRONT app, moved to each
    new front app: its focused window changed, a window's title changed.
  * An observer on each app the kernel asks to WATCH ({"cmd":"watch_app",
    "pid":N} / {"cmd":"unwatch_app","pid":N}): an app JARVIS launched in the
    background never comes to the front, so its windows are reported as they
    are created, moved, minimised, restored and closed -- what places them
    on JARVIS's own display, and what tells a watch of one that it is gone.
    At most JARVIS_DESKTOP_WATCH_APPS_MAX at once; an app that quits is
    forgotten.
    Without the Accessibility permission the observer cannot be made; app
    events still come, with the window field empty.
  * NSApplicationDidChangeScreenParametersNotification: a display was added,
    removed, rearranged, or changed mode. It is delivered only to a process
    running an APPLICATION's event loop -- so this process is one (invisible:
    no Dock icon, never activated). Under a console run loop neither it nor
    CGDisplayRegisterReconfigurationCallback is ever delivered: until
    2026-11-16 no display change was reported at all, and everything built
    on "the displays as they are" read the displays as they were at start.
The front window's id and frame (``window_id``, ``frame``) come from the
window server's list, read once per event -- what a capture of THAT window
(``screencapture -l``) needs.

A burst of changes (a page loading retitles its window several times) is said
once: window events wait ``JARVIS_DESKTOP_WINDOW_DEBOUNCE_S`` for quiet, but
no longer than ``JARVIS_DESKTOP_WINDOW_MAX_DELAY_S`` after the first change;
an event that says nothing new is not said.
The process ends when its stdin closes (the kernel went away).
"""
from __future__ import annotations

import json
import os
import sys
import threading
from typing import Any, Dict, List, Optional

# The repository root, for the window rule this process shares with the
# CGEvent worker (backend.ghost_hands.ax_windows).
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

_LOCK = threading.Lock()

#: A watched app's window notifications, and the event each is said as.
#: Destroyed is observed on each WINDOW (the app's own element says nothing
#: of its windows' end); the rest on the app.
WATCHED_WINDOW_EVENTS: Dict[str, str] = {
    "AXWindowCreated": "window_created",
    "AXWindowMoved": "window_moved",
    "AXWindowResized": "window_moved",
    "AXWindowMiniaturized": "window_minimized",
    "AXWindowDeminiaturized": "window_restored",
    "AXUIElementDestroyed": "window_closed",
}
_APP_NOTIFICATIONS = tuple(n for n in WATCHED_WINDOW_EVENTS if n != "AXUIElementDestroyed")


class KnownWindows:
    """The windows of the watched apps as last described, by their AX
    element: a closed window can no longer be asked who it was, so it is said
    as it was last known. Elements compare by the system's own equality."""

    def __init__(self) -> None:
        self._by_pid: Dict[int, List[List[Any]]] = {}

    def note(self, pid: int, element: Any, info: Dict[str, Any]) -> bool:
        """Remember (or refresh) *element*'s description; True when it is new."""
        rows = self._by_pid.setdefault(int(pid), [])
        for row in rows:
            if row[0] == element:
                row[1] = dict(info)
                return False
        rows.append([element, dict(info)])
        return True

    def take(self, pid: int, element: Any) -> Optional[Dict[str, Any]]:
        """*element* is gone: its last description (None when never known)."""
        rows = self._by_pid.get(int(pid), [])
        for i, row in enumerate(rows):
            if row[0] == element:
                return rows.pop(i)[1]
        return None

    def forget(self, pid: int) -> None:
        self._by_pid.pop(int(pid), None)

    def count(self, pid: int) -> int:
        return len(self._by_pid.get(int(pid), []))


def emit(obj: Dict[str, Any]) -> None:
    with _LOCK:
        try:
            sys.stdout.write(json.dumps(obj, default=str) + "\n")
            sys.stdout.flush()
        except BrokenPipeError:
            os._exit(0)          # whoever read this process is gone: so is it


def _num_env(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


def displays_info() -> List[Dict[str, Any]]:
    """Every display: its id, NAME (JARVIS's own virtual display is told
    apart by it), frame and the part not under the menu bar or Dock -- in
    global points with a top-left origin, as window frames are."""
    import Quartz
    from AppKit import NSScreen

    screens = list(NSScreen.screens() or ())
    if not screens:
        return []
    top = screens[0].frame().size.height        # the primary screen: the origin's display
    main = int(Quartz.CGMainDisplayID())
    out = []
    for screen in screens:
        number = screen.deviceDescription().get("NSScreenNumber")
        f, v = screen.frame(), screen.visibleFrame()
        flip = lambda r: [int(r.origin.x), int(top - (r.origin.y + r.size.height)),  # noqa: E731
                          int(r.size.width), int(r.size.height)]
        out.append({"id": int(number) if number is not None else None,
                    "name": str(screen.localizedName() or ""), "frame": flip(f), "visible": flip(v),
                    "main": int(number or 0) == main,
                    # Pixels per point, as the display renders now (a HiDPI
                    # mode is 2.0, a 1x virtual screen 1.0): read, never assumed.
                    "scale": float(screen.backingScaleFactor())})
    return out


def main() -> None:  # noqa: C901 -- one run loop, its handlers beside it
    try:
        import objc
        import ApplicationServices as AS
        import Quartz
        from AppKit import (NSApplication, NSApplicationActivationPolicyProhibited,
                            NSApplicationDidChangeScreenParametersNotification,
                            NSRunningApplication, NSWorkspace, NSWorkspaceActiveSpaceDidChangeNotification,
                            NSWorkspaceDidActivateApplicationNotification,
                            NSWorkspaceDidLaunchApplicationNotification,
                            NSWorkspaceDidTerminateApplicationNotification,
                            NSWorkspaceScreensDidSleepNotification, NSWorkspaceScreensDidWakeNotification)
        from Foundation import NSNotificationCenter, NSObject, NSTimer
        from PyObjCTools import AppHelper
    except ImportError as exc:
        emit({"event": "unavailable", "error": f"AppKit unavailable: {exc}"})
        sys.exit(1)

    # An application, so the window server tells it when displays change
    # (module docstring) -- one the user never sees.
    application = NSApplication.sharedApplication()
    application.setActivationPolicy_(NSApplicationActivationPolicyProhibited)
    workspace = NSWorkspace.sharedWorkspace()
    debounce = _num_env("JARVIS_DESKTOP_WINDOW_DEBOUNCE_S", 0.15)
    trusted = bool(AS.AXIsProcessTrusted())
    AS.AXUIElementSetMessagingTimeout(AS.AXUIElementCreateSystemWide(),
                                      _num_env("JARVIS_AX_MESSAGING_TIMEOUT_S", 1.5))
    state: Dict[str, Any] = {"observer": None, "observed_pid": None, "pending": None, "pending_since": 0.0,
                             "said": None, "watched": {}, "displays_said": None}

    def emit_window(kind: str, info: Dict[str, Any]) -> None:
        """A window event, only when what it says differs from the last one:
        a burst of AX notifications that changed nothing says nothing."""
        said = (info.get("pid"), info.get("window"), info.get("window_id"), tuple(info.get("frame") or ()))
        if kind == "window_changed" and said == state["said"]:
            return
        state["said"] = said
        emit({"event": kind, **info})

    def describe_app(app: Any) -> Dict[str, Any]:
        if app is None:
            return {"app": "", "pid": None, "bundle": ""}
        return {"app": str(app.localizedName() or ""), "pid": int(app.processIdentifier()),
                "bundle": str(app.bundleIdentifier() or "")}

    from backend.ghost_hands.ax_desk import AxDesk, Running
    from backend.ghost_hands.ax_windows import describe

    def front_window(pid: Optional[int]) -> Dict[str, Any]:
        """The front app's window: title, frame and id (``ax_windows.describe``,
        the rule the CGEvent worker uses too)."""
        return describe(pid, trusted)

    def front() -> Dict[str, Any]:
        app = describe_app(workspace.frontmostApplication())
        return {**app, **front_window(app["pid"])}

    @objc.callbackFor(AS.AXObserverCreate)
    def ax_callback(observer: Any, element: Any, notification: Any, refcon: Any) -> None:
        schedule_window_event()

    def observe(pid: Optional[int]) -> None:
        """Move the Accessibility observer to the front app *pid*."""
        if not trusted or pid is None or pid == state["observed_pid"]:
            return
        old = state["observer"]
        if old is not None:
            Quartz.CFRunLoopRemoveSource(Quartz.CFRunLoopGetCurrent(), AS.AXObserverGetRunLoopSource(old),
                                         Quartz.kCFRunLoopDefaultMode)
        state["observer"], state["observed_pid"] = None, None
        err, observer = AS.AXObserverCreate(pid, ax_callback, None)
        if err or observer is None:
            return
        element = AS.AXUIElementCreateApplication(pid)
        # Moved / resized too: a window's frame is part of what is said (a
        # placement is confirmed by SEEING the window arrive).
        for name in ("AXFocusedWindowChanged", "AXMainWindowChanged", "AXTitleChanged",
                     "AXWindowMoved", "AXWindowResized"):
            AS.AXObserverAddNotification(observer, element, name, None)
        Quartz.CFRunLoopAddSource(Quartz.CFRunLoopGetCurrent(), AS.AXObserverGetRunLoopSource(observer),
                                  Quartz.kCFRunLoopDefaultMode)
        state["observer"], state["observed_pid"] = observer, pid

    from backend.ghost_hands.ax_windows import describe_window

    known = KnownWindows()

    def follow_window(pid: int, observer: Any, element: Any) -> Dict[str, Any]:
        """Describe *element* and, the first time it is seen, observe its end."""
        info = describe_window(pid, element)
        if known.note(pid, element, info):
            AS.AXObserverAddNotification(observer, element, "AXUIElementDestroyed", None)
        return info

    @objc.callbackFor(AS.AXObserverCreate)
    def watched_callback(observer: Any, element: Any, notification: Any, refcon: Any) -> None:
        pid = next((p for p, o in state["watched"].items() if o is observer), None)
        kind = WATCHED_WINDOW_EVENTS.get(str(notification))
        if pid is None or kind is None:
            return
        app = describe_app(NSRunningApplication.runningApplicationWithProcessIdentifier_(pid))
        if kind == "window_closed":
            last = known.take(pid, element)
            if last is not None:                     # a window of the app's, not some other element's end
                emit({"event": kind, **app, **last})
            return
        emit({"event": kind, **app, **follow_window(pid, observer, element)})

    def unwatch(pid: Optional[int]) -> None:
        observer = state["watched"].pop(pid, None)
        if pid is not None:
            known.forget(pid)
        if observer is not None:
            Quartz.CFRunLoopRemoveSource(Quartz.CFRunLoopGetCurrent(), AS.AXObserverGetRunLoopSource(observer),
                                         Quartz.kCFRunLoopDefaultMode)

    def watch(pid: Optional[int]) -> None:
        """Report *pid*'s windows as they are created and moved (see the
        module docstring)."""
        if not trusted or not pid or pid in state["watched"]:
            return
        limit = int(_num_env("JARVIS_DESKTOP_WATCH_APPS_MAX", 8))
        while len(state["watched"]) >= max(limit, 1):
            unwatch(next(iter(state["watched"])))          # the oldest gives way
        err, observer = AS.AXObserverCreate(int(pid), watched_callback, None)
        if err or observer is None:
            emit({"event": "watch_failed", "pid": pid, "error": f"AX error {err}"})
            return
        element = AS.AXUIElementCreateApplication(int(pid))
        for name in _APP_NOTIFICATIONS:
            AS.AXObserverAddNotification(observer, element, name, None)
        Quartz.CFRunLoopAddSource(Quartz.CFRunLoopGetCurrent(), AS.AXObserverGetRunLoopSource(observer),
                                  Quartz.kCFRunLoopDefaultMode)
        state["watched"][int(pid)] = observer
        # Its windows open now: their end is observed too (one created later
        # is followed as it is created).
        err, windows = AS.AXUIElementCopyAttributeValue(element, "AXWindows", None)
        for window in list(windows or ()) if not err else ():
            if window is not None:
                follow_window(int(pid), observer, window)

    def say_displays(force: bool = False) -> None:
        """The displays as they are now -- once per arrangement: macOS posts
        one reconfiguration several times, and a repeat says nothing new."""
        displays = displays_info()
        if force or displays != state["displays_said"]:
            state["displays_said"] = displays
            emit({"event": "displays_changed", "displays": displays})

    ax = AxDesk(emit, AppHelper.callAfter, lambda: [
        Running(int(a.processIdentifier()), str(a.bundleIdentifier() or ""), a.activationPolicy() == 0 and not a.isHidden())
        for a in workspace.runningApplications()], trusted)

    class Watcher(NSObject):
        def activated_(self, note: Any) -> None:
            app = note.userInfo().get("NSWorkspaceApplicationKey")
            info = describe_app(app)
            observe(info["pid"])
            emit_window("app_activated", {**info, **front_window(info["pid"])})
            # Its window may be ordered in only after it activated: looked at
            # again once things are quiet (said only if it changed).
            schedule_window_event()
            ax.look(info["pid"])

        def launched_(self, note: Any) -> None:
            emit({"event": "app_launched", **describe_app(note.userInfo().get("NSWorkspaceApplicationKey"))})

        def terminated_(self, note: Any) -> None:
            info = describe_app(note.userInfo().get("NSWorkspaceApplicationKey"))
            unwatch(info["pid"])
            emit({"event": "app_terminated", **info})
            ax.look()

        def spaceChanged_(self, note: Any) -> None:
            emit({"event": "space_changed"})
            ax.look()

        def screensSlept_(self, note: Any) -> None:
            emit({"event": "screens_slept"})

        def screensWoke_(self, note: Any) -> None:
            # Displays may have come back changed (a virtual one registers as
            # they wake): said with them.
            emit({"event": "screens_woke"})
            say_displays(force=True)

        def displaysChanged_(self, note: Any) -> None:
            say_displays()

        def windowQuiet_(self, timer: Any) -> None:
            state["pending"] = None
            emit_window("window_changed", front())
            ax.look()

    watcher = Watcher.alloc().init()

    max_delay = _num_env("JARVIS_DESKTOP_WINDOW_MAX_DELAY_S", 1.0)

    def schedule_window_event() -> None:
        """Say the window once things are quiet -- but within ``max_delay`` of
        the first change: a title that never stops changing (a spinner) is
        still said, at that pace."""
        import time as _time
        pending = state["pending"]
        if pending is not None:
            if _time.monotonic() - state["pending_since"] >= max_delay:
                return                       # it fires within `debounce` as scheduled
            pending.invalidate()
        else:
            state["pending_since"] = _time.monotonic()
        state["pending"] = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            debounce, watcher, "windowQuiet:", None, False)

    center = workspace.notificationCenter()
    for selector, name in (("activated:", NSWorkspaceDidActivateApplicationNotification),
                           ("launched:", NSWorkspaceDidLaunchApplicationNotification),
                           ("terminated:", NSWorkspaceDidTerminateApplicationNotification),
                           ("spaceChanged:", NSWorkspaceActiveSpaceDidChangeNotification),
                           ("screensSlept:", NSWorkspaceScreensDidSleepNotification),
                           ("screensWoke:", NSWorkspaceScreensDidWakeNotification)):
        center.addObserver_selector_name_object_(watcher, selector, name, None)

    # Posted once NSScreen holds the new arrangement (which displays_info
    # reads); one reconfiguration may post it more than once.
    NSNotificationCenter.defaultCenter().addObserver_selector_name_object_(
        watcher, "displaysChanged:", NSApplicationDidChangeScreenParametersNotification, None)

    def state_event() -> Dict[str, Any]:
        running = [describe_app(a) for a in workspace.runningApplications()
                   if a.activationPolicy() == 0]          # regular apps (a Dock icon)
        state["displays_said"] = displays_info()
        return {"event": "state", "accessibility": trusted, **front(), "running": running,
                "displays": state["displays_said"]}

    def commands() -> None:
        """Requests on stdin; its end is the kernel's end, and this process's."""
        for line in sys.stdin:
            try:
                cmd = json.loads(line)
            except ValueError:
                continue
            if cmd.get("cmd") == "state":
                AppHelper.callAfter(lambda: emit(state_event()))
            elif cmd.get("cmd") in ("watch_app", "unwatch_app") and isinstance(cmd.get("pid"), int):
                act, pid = (watch if cmd["cmd"] == "watch_app" else unwatch), cmd["pid"]
                AppHelper.callAfter(lambda act=act, pid=pid: act(pid))
            else:
                AppHelper.callAfter(ax.take, cmd)
        os._exit(0)

    threading.Thread(target=commands, name="desktop-watcher-stdin", daemon=True).start()
    in_front = describe_app(workspace.frontmostApplication())["pid"]
    observe(in_front)
    ax.look(in_front)
    emit(state_event())
    AppHelper.runEventLoop(installInterrupt=False)


if __name__ == "__main__":
    main()

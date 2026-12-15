#!/usr/bin/env python3
"""sight_hotkeyd - the operator's global hotkeys, in a process of their own (macOS).

WHY A PROCESS OF ITS OWN
------------------------
Measured 2026-12-14 (``scripts/probes/hotkey_thread_probe.py --self-test``): a Carbon
``RegisterEventHotKey`` press is delivered ONLY to a main thread running a Cocoa application's
event loop. A background thread (CFRunLoop or RunCurrentEventLoop) and a main thread running a
plain CFRunLoop received nothing. The kernel's main thread runs asyncio and never imports AppKit
(``macos_helper.lock_state_listener`` says why), and ``desktop_watcher``'s main thread makes
Accessibility calls that can block it for its messaging timeout -- so the hotkeys get this small
process, whose main thread does nothing else: a press is written out as it arrives.

PROTOCOL (one JSON object per line)
-----------------------------------
stdin, first line:  {"bind": {"<name>": [<key code>, <Carbon modifier mask>], ...}}
stdout:             {"event": "bound", "name": n}          registered
                    {"event": "taken", "name": n, "status": s}   refused (-9878: another app holds it)
                    {"event": "ready"}                     every binding was answered
                    {"event": "pressed", "name": n}        the operator pressed it
                    {"event": "unavailable", "error": e}   it cannot run here (then it exits)
The kernel parses the combos (``core.global_hotkey``): this process imports nothing of JARVIS.
When stdin closes (the kernel ended, however it ended) it exits: it never outlives its owner.
"""
from __future__ import annotations

import ctypes
import json
import os
import sys
import threading
from typing import Any, Dict, List, Tuple

K_EVENT_CLASS_KEYBOARD = 0x6B657962          # 'keyb'
K_EVENT_HOTKEY_PRESSED = 5
K_EVENT_PARAM_DIRECT_OBJECT = 0x2D2D2D2D     # '----'
TYPE_EVENT_HOTKEY_ID = 0x686B6964            # 'hkid'
SIGNATURE = 0x4A535450                       # 'JSTP'


class EventTypeSpec(ctypes.Structure):
    _fields_ = [("eventClass", ctypes.c_uint32), ("eventKind", ctypes.c_uint32)]


class EventHotKeyID(ctypes.Structure):
    _fields_ = [("signature", ctypes.c_uint32), ("id", ctypes.c_uint32)]


HANDLER = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)


def emit(event: Dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(event) + "\n")
    sys.stdout.flush()


def _carbon() -> Any:
    carbon = ctypes.CDLL("/System/Library/Frameworks/Carbon.framework/Carbon")
    carbon.GetApplicationEventTarget.restype = ctypes.c_void_p
    carbon.RegisterEventHotKey.argtypes = [ctypes.c_uint32, ctypes.c_uint32, EventHotKeyID, ctypes.c_void_p,
                                           ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)]
    carbon.InstallEventHandler.argtypes = [ctypes.c_void_p, HANDLER, ctypes.c_size_t,
                                           ctypes.POINTER(EventTypeSpec), ctypes.c_void_p,
                                           ctypes.POINTER(ctypes.c_void_p)]
    carbon.GetEventParameter.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
                                         ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p]
    return carbon


def _bindings(line: str) -> List[Tuple[str, int, int]]:
    """The first stdin line's bindings: (name, key code, modifier mask). Raises ValueError."""
    found = json.loads(line).get("bind")
    if not isinstance(found, dict) or not found:
        raise ValueError("no bindings were given")
    out = []
    for name, pair in found.items():
        if not (isinstance(pair, list) and len(pair) == 2 and all(isinstance(v, int) for v in pair)):
            raise ValueError(f"binding {name!r} is not [key code, modifiers]")
        out.append((str(name), pair[0], pair[1]))
    return out


def _handler(carbon: Any, names: Dict[int, str]) -> Any:
    @HANDLER
    def on_press(_next: Any, event: Any, _data: Any) -> int:
        hotkey = EventHotKeyID()
        carbon.GetEventParameter(event, K_EVENT_PARAM_DIRECT_OBJECT, TYPE_EVENT_HOTKEY_ID, None,
                                 ctypes.sizeof(hotkey), None, ctypes.byref(hotkey))
        name = names.get(hotkey.id)
        if hotkey.signature == SIGNATURE and name is not None:
            emit({"event": "pressed", "name": name})
        return 0
    return on_press


def register(carbon: Any, bindings: List[Tuple[str, int, int]]) -> Tuple[Any, List[Any]]:
    """Every binding registered on the application target; each answered (bound / taken)."""
    names = {n: name for n, (name, _k, _m) in enumerate(bindings, 1)}
    handler, kept = _handler(carbon, names), []
    spec, ref = EventTypeSpec(K_EVENT_CLASS_KEYBOARD, K_EVENT_HOTKEY_PRESSED), ctypes.c_void_p()
    status = carbon.InstallEventHandler(carbon.GetApplicationEventTarget(), handler, 1, ctypes.byref(spec),
                                        None, ctypes.byref(ref))
    if status != 0:
        raise OSError(f"InstallEventHandler failed ({status})")
    for n, (name, key, mods) in enumerate(bindings, 1):
        hotkey = ctypes.c_void_p()
        status = carbon.RegisterEventHotKey(key, mods, EventHotKeyID(SIGNATURE, n),
                                            carbon.GetApplicationEventTarget(), 0, ctypes.byref(hotkey))
        emit({"event": "bound", "name": name} if status == 0 else {"event": "taken", "name": name, "status": status})
        kept.append(hotkey)
    return handler, kept


def _exit_when_stdin_closes() -> None:
    sys.stdin.read()                         # the owner's end of the pipe closed: it is gone
    os._exit(0)


def _application() -> Tuple[Any, Any]:
    """The invisible application, and its latency-critical activity. App Nap throttles an app
    that is not visible once it has been idle a while -- this one is idle for hours between
    presses, and a press must not wait on it (not measured: it takes hours of idle to show).
    Measured 2026-12-14 with it: a press reaches the owner in ~21 ms first, ~4 ms after."""
    from AppKit import NSApplication, NSApplicationActivationPolicyProhibited
    from Foundation import NSActivityLatencyCritical, NSActivityUserInitiatedAllowingIdleSystemSleep, NSProcessInfo
    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(NSApplicationActivationPolicyProhibited)   # never in the Dock or app switcher
    app.finishLaunching()
    activity = NSProcessInfo.processInfo().beginActivityWithOptions_reason_(
        NSActivityUserInitiatedAllowingIdleSystemSleep | NSActivityLatencyCritical,
        "the operator's stop-looking hotkey")
    return app, activity


def _next(app: Any, until: Any) -> Any:
    from AppKit import NSEventMaskAny
    from Foundation import NSDefaultRunLoopMode
    return app.nextEventMatchingMask_untilDate_inMode_dequeue_(NSEventMaskAny, until, NSDefaultRunLoopMode, True)


def _run(app: Any) -> None:
    """The Cocoa event loop on this (main) thread: what delivers a hot-key press."""
    from Foundation import NSDate
    forever = NSDate.distantFuture()
    while True:
        event = _next(app, forever)
        if event is not None:
            app.sendEvent_(event)


def main() -> None:
    try:
        bindings = _bindings(sys.stdin.readline())
        app, activity = _application()             # noqa: F841 -- the activity must stay alive
        keep = register(_carbon(), bindings)       # noqa: F841 -- the handler and refs must stay alive
    except Exception as exc:  # noqa: BLE001 -- said to the owner, which decides
        emit({"event": "unavailable", "error": f"{type(exc).__name__}: {exc}"})
        sys.exit(1)
    emit({"event": "ready"})
    threading.Thread(target=_exit_when_stdin_closes, name="sight-hotkeyd-stdin", daemon=True).start()
    _run(app)


if __name__ == "__main__":
    main()

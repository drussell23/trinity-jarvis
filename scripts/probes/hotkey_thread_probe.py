"""Does a Carbon hot key reach a BACKGROUND thread of a process whose main thread runs no Cocoa loop?

The stop-looking lock (2026-12-14) puts ``RegisterEventHotKey`` on its own run-loop thread inside
the kernel, whose main thread runs asyncio. Carbon delivers hot-key events through an event
queue; whether the background thread's pump ever sees them is measured here, not assumed.

All five listeners run AT ONCE for 30 s, each on its own combo (keys every Mac keyboard has):
  ctrl+option+cmd+1   background thread, CFRunLoop, application target
  ctrl+option+cmd+2   background thread, CFRunLoop, dispatcher target
  ctrl+option+cmd+3   background thread, RunCurrentEventLoop, dispatcher target
  ctrl+option+cmd+4   main thread, CFRunLoop, application target (the control)
  ctrl+option+cmd+5   main thread, an invisible Cocoa app's event loop (positive control: what
                      desktop_watcher runs; if this one hears nothing, the presses did not land)
Press each once. Run it in Terminal (not with "!": that shows output only at the end). It never
posts a key itself and prints only what it received and when.
    ~/.jarvis/venv/bin/python scripts/probes/hotkey_thread_probe.py
"""
from __future__ import annotations

import ctypes
import ctypes.util
import os
import threading
import time

CARBON = ctypes.CDLL("/System/Library/Frameworks/Carbon.framework/Carbon")
CF = ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))

K_EVENT_CLASS_KEYBOARD = 0x6B657962          # 'keyb'
K_EVENT_HOTKEY_PRESSED = 5
CONTROL, OPTION, CMD = 1 << 12, 1 << 11, 1 << 8
KVK_DIGITS = {1: 0x12, 2: 0x13, 3: 0x14, 4: 0x15, 5: 0x17}   # kVK_ANSI_1..5
SIGNATURE = 0x4A535450                       # 'JSTP'


class EventTypeSpec(ctypes.Structure):
    _fields_ = [("eventClass", ctypes.c_uint32), ("eventKind", ctypes.c_uint32)]


class EventHotKeyID(ctypes.Structure):
    _fields_ = [("signature", ctypes.c_uint32), ("id", ctypes.c_uint32)]


HANDLER = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
CARBON.GetApplicationEventTarget.restype = ctypes.c_void_p
CARBON.GetEventDispatcherTarget.restype = ctypes.c_void_p
CARBON.RegisterEventHotKey.argtypes = [ctypes.c_uint32, ctypes.c_uint32, EventHotKeyID, ctypes.c_void_p,
                                       ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)]
CARBON.InstallEventHandler.argtypes = [ctypes.c_void_p, HANDLER, ctypes.c_size_t, ctypes.POINTER(EventTypeSpec),
                                       ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
CARBON.UnregisterEventHotKey.argtypes = [ctypes.c_void_p]
CARBON.RemoveEventHandler.argtypes = [ctypes.c_void_p]
CARBON.RunCurrentEventLoop.argtypes = [ctypes.c_double]
CF.CFRunLoopRunInMode.argtypes = [ctypes.c_void_p, ctypes.c_double, ctypes.c_bool]
DEFAULT_MODE = ctypes.c_void_p.in_dll(CF, "kCFRunLoopDefaultMode")


def trial(name: str, digit: int, target_fn, pump, until: float, began: float) -> int:
    pressed = []

    @HANDLER
    def on_press(_next, _event, _data):
        pressed.append(time.monotonic())
        print(f"  [{digit}] {name}: received at +{pressed[-1] - began:.2f}s", flush=True)
        return 0

    spec = EventTypeSpec(K_EVENT_CLASS_KEYBOARD, K_EVENT_HOTKEY_PRESSED)
    handler, hotkey = ctypes.c_void_p(), ctypes.c_void_p()
    installed = CARBON.InstallEventHandler(target_fn(), on_press, 1, ctypes.byref(spec), None, ctypes.byref(handler))
    registered = CARBON.RegisterEventHotKey(KVK_DIGITS[digit], CONTROL | OPTION | CMD, EventHotKeyID(SIGNATURE, digit),
                                            target_fn(), 0, ctypes.byref(hotkey))
    print(f"  [{digit}] {name}: install={installed} register={registered} (-9878 = taken)", flush=True)
    while time.monotonic() < until:
        pump()
    CARBON.UnregisterEventHotKey(hotkey)
    CARBON.RemoveEventHandler(handler)
    return len(pressed)


MODES = {
    1: ("thread+CFRunLoop, application target", True, "GetApplicationEventTarget", "cf"),
    2: ("thread+CFRunLoop, dispatcher target", True, "GetEventDispatcherTarget", "cf"),
    3: ("thread+RunCurrentEventLoop, dispatcher target", True, "GetEventDispatcherTarget", "carbon"),
    4: ("main thread, CFRunLoop, application target (the control)", False, "GetApplicationEventTarget", "cf"),
    5: ("main thread, Cocoa app loop, application target (positive control)", False, "GetApplicationEventTarget",
        "cocoa"),
}
WINDOW_S = 30.0


def _cocoa_pump():
    """An invisible NSApplication's event loop, one slice per call (how desktop_watcher runs)."""
    from AppKit import NSApplication, NSApplicationActivationPolicyProhibited, NSEventMaskAny
    from Foundation import NSDate, NSDefaultRunLoopMode
    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(NSApplicationActivationPolicyProhibited)
    app.finishLaunching()

    def pump() -> None:
        event = app.nextEventMatchingMask_untilDate_inMode_dequeue_(
            NSEventMaskAny, NSDate.dateWithTimeIntervalSinceNow_(0.25), NSDefaultRunLoopMode, True)
        if event is not None:
            app.sendEvent_(event)
    return pump


def child(digit: int, began_wall: float) -> None:
    """One listener in its own process (the four interfere inside one: measured 2026-12-14)."""
    name, threaded, target, pump_kind = MODES[digit]
    began = time.monotonic() - (time.time() - began_wall)
    until = began + WINDOW_S
    pump = {"cf": lambda: CF.CFRunLoopRunInMode(DEFAULT_MODE, 0.25, False),
            "carbon": lambda: CARBON.RunCurrentEventLoop(0.25)}.get(pump_kind) or _cocoa_pump()
    result = []
    work = lambda: result.append(trial(name, digit, getattr(CARBON, target), pump, until, began))  # noqa: E731
    if threaded:
        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        thread.join(timeout=WINDOW_S + 3.0)
    else:
        work()
    print(f"COUNT {digit} {result[0] if result else 'pump did not return'}", flush=True)
    os._exit(0)


def main() -> None:
    import subprocess
    import sys
    began = time.time()
    kids = {d: subprocess.Popen([sys.executable, __file__, "--child", str(d), repr(began)],
                                stdout=subprocess.PIPE, text=True) for d in MODES}
    time.sleep(1.0)                                  # a probe: let each child register before the prompt
    print("\nPress ctrl+option+cmd+1, then 2, 3, 4 and 5 -- once each (30 s)...\n", flush=True)
    found = {}
    for digit, kid in kids.items():
        try:
            out, _ = kid.communicate(timeout=WINDOW_S + 10.0)
        except subprocess.TimeoutExpired:
            kid.kill()
            out, _ = kid.communicate()
        for line in out.splitlines():
            print(line) if not line.startswith("COUNT") else None
        counts = [l.split(" ", 2)[2] for l in out.splitlines() if l.startswith("COUNT")]
        found[MODES[digit][0]] = counts[0] if counts else "killed: hung past the window"
    print("\nRESULT:", found, flush=True)


def _post_once(digit: int) -> None:
    """ONE synthetic ctrl+option+cmd+<digit> (down, up) into the session (operator-approved
    2026-12-14 for digit 5 only). Never moves or touches the cursor."""
    import Quartz
    flags = Quartz.kCGEventFlagMaskControl | Quartz.kCGEventFlagMaskAlternate | Quartz.kCGEventFlagMaskCommand
    for down in (True, False):
        event = Quartz.CGEventCreateKeyboardEvent(None, KVK_DIGITS[digit], down)
        Quartz.CGEventSetFlags(event, flags)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)


def self_test(mode: int = 5) -> None:
    """Listener *mode* alone, on ctrl+option+cmd+5, sent one synthetic press of it."""
    import subprocess
    import sys
    began = time.time()
    kid = subprocess.Popen([sys.executable, __file__, "--child", str(mode), repr(began), "5"],
                           stdout=subprocess.PIPE, text=True)
    time.sleep(3.0)                                  # a probe: let the child register before the press
    _post_once(5)
    out, _ = kid.communicate(timeout=WINDOW_S + 10.0)
    print(out, flush=True)
    path = os.path.join(os.environ.get("TMPDIR", "/tmp"), "hotkey_probe_result.txt")
    with open(path, "w") as kept:
        kept.write(out)
    print("kept at", path)


if __name__ == "__main__":
    import sys
    if sys.argv[1:2] == ["--self-test"]:
        self_test(int(sys.argv[2]) if len(sys.argv) > 2 else 5)
    elif len(sys.argv) in (4, 5) and sys.argv[1] == "--child":
        if len(sys.argv) == 5:                       # listen on another digit's key (self-test)
            KVK_DIGITS[int(sys.argv[2])] = KVK_DIGITS[int(sys.argv[4])]
        child(int(sys.argv[2]), float(sys.argv[3]))
    else:
        main()

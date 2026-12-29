"""axread -- Accessibility, read and timed.

Reads only. Nothing is set (``AXManualAccessibility`` and ``AXEnhancedUserInterface``
least of all: an Electron app is measured as it answers a client that asks for
nothing), nothing is pressed or raised, no app is started, and no picture is
taken: this module imports no capture code.
"""
from __future__ import annotations

import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .. import settings
from ..settings import Refused

Timed = Tuple[Any, float, int]                    # the value (None: not given), milliseconds, the AX error


def _ax() -> Any:
    import ApplicationServices

    return ApplicationServices


def ready() -> None:
    """:class:`Refused` unless this process may read Accessibility. Every read is bounded (the policy's)."""
    ax = _ax()
    if not ax.AXIsProcessTrusted():
        raise Refused("this terminal may not use Accessibility (System Settings > Privacy & Security > "
                      "Accessibility): nothing can be read")
    ax.AXUIElementSetMessagingTimeout(ax.AXUIElementCreateSystemWide(),
                                      settings.number("phase0", "ax", "messaging_timeout_s"))


def running(bundle_ids: Sequence[str]) -> Dict[str, int]:
    """bundle id -> pid, for each of *bundle_ids* running now. Never starts one."""
    from AppKit import NSWorkspace

    wanted = {name.lower(): name for name in bundle_ids}
    found: Dict[str, int] = {}
    for app in NSWorkspace.sharedWorkspace().runningApplications():
        name = wanted.get(str(app.bundleIdentifier() or "").lower())
        if name and name not in found:
            found[name] = int(app.processIdentifier())
    return found


def application(pid: int) -> Any:
    return _ax().AXUIElementCreateApplication(int(pid))


def _timed(call: Callable[[], Tuple[int, Any]]) -> Timed:
    started = time.perf_counter_ns()
    try:
        err, found = call()
    except Exception:  # noqa: BLE001 -- an element that went away mid-read: not given
        err, found = -1, None
    return (found if not err else None), round((time.perf_counter_ns() - started) / 1e6, 3), int(err)


def value(element: Any, name: str) -> Timed:
    """One attribute of *element*."""
    return _timed(lambda: _ax().AXUIElementCopyAttributeValue(element, name, None))


def at(element: Any, x: float, y: float) -> Timed:
    """The element of *element*'s app at a point of the desktop (global points). Asking moves nothing."""
    return _timed(lambda: _ax().AXUIElementCopyElementAtPosition(element, float(x), float(y), None))


def text(element: Any, name: str) -> Optional[str]:
    found = value(element, name)[0] if element is not None else None
    return str(found) if found is not None else None


def focused_window(pid: int) -> Any:
    """The app's focused window (``ax_windows.window_of``: the rule the hands use), or None."""
    from backend.ghost_hands import ax_windows

    return ax_windows.window_of(application(pid))


def frame(window: Any) -> Optional[Tuple[float, float, float, float]]:
    from backend.ghost_hands import ax_windows

    found = ax_windows.frame(window) if window is not None else None
    return tuple(float(v) for v in found) if found else None      # type: ignore[return-value]


def same(one: Any, other: Any) -> bool:
    """Whether two readings are the same element."""
    if one is None or other is None:
        return one is other
    import CoreFoundation

    return bool(CoreFoundation.CFEqual(one, other))


def below(element: Any, role: str, depth: int, budget: List[int]) -> Any:
    """The first element of *role* at most *depth* levels under *element*, reading at most
    ``budget[0]`` elements in all (it is counted down); None when there is none."""
    if element is None or budget[0] <= 0:
        return None
    budget[0] -= 1
    if text(element, "AXRole") == role:
        return element
    if depth <= 0:
        return None
    for child in value(element, "AXChildren")[0] or ():
        found = below(child, role, depth - 1, budget)
        if found is not None:
            return found
    return None


def watch(pid: int, names: Sequence[str], seconds: float, every_s: float,
          heard: Callable[[str, int], None], tick: Callable[[], None]) -> List[str]:
    """Hear app *pid*'s notifications *names* for *seconds* on THIS thread, calling *tick*
    between them at least every *every_s*. Blocks. Returns the names the app let be asked for."""
    import objc
    import Quartz

    ax = _ax()

    @objc.callbackFor(ax.AXObserverCreate)
    def said(observer: Any, element: Any, notification: Any, refcon: Any) -> None:
        heard(str(notification), time.monotonic_ns())

    err, observer = ax.AXObserverCreate(int(pid), said, None)
    if err or observer is None:
        raise Refused(f"no Accessibility observer could be made for pid {pid} (error {err})")
    asked = [name for name in names if not ax.AXObserverAddNotification(observer, application(pid), name, None)]
    loop, source = Quartz.CFRunLoopGetCurrent(), ax.AXObserverGetRunLoopSource(observer)
    Quartz.CFRunLoopAddSource(loop, source, Quartz.kCFRunLoopDefaultMode)
    try:
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            Quartz.CFRunLoopRunInMode(Quartz.kCFRunLoopDefaultMode, every_s, True)
            tick()
    finally:
        Quartz.CFRunLoopRemoveSource(loop, source, Quartz.kCFRunLoopDefaultMode)
    return asked


__all__ = ["Timed", "application", "at", "below", "focused_window", "frame", "ready", "running", "same", "text",
           "value", "watch"]

"""windowlist -- the windows on screen, by owner, layer and size. No name, no text and no picture is asked for."""
from __future__ import annotations

import os
from typing import Any, Dict, NamedTuple, Tuple

_POLICIES = {0: "regular", 1: "accessory", 2: "prohibited"}      # NSApplicationActivationPolicy
NOT_AN_APP = "not_an_app"


class Window(NamedTuple):
    number: int
    pid: int
    layer: int
    size: Tuple[float, float]        # points


class Owner(NamedTuple):
    process: str                     # its executable's name
    bundle: str                      # "" when it has none, or is no app
    policy: str


def shown() -> Dict[int, Window]:
    """number -> each window on screen now, every layer and every process's. One wholly transparent
    is listed by the system and shows nothing: it is left out."""
    import Quartz

    out: Dict[int, Window] = {}
    for one in Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID) or ():
        if one.get(Quartz.kCGWindowAlpha, 1.0) <= 0:
            continue
        number, bounds = int(one[Quartz.kCGWindowNumber]), one[Quartz.kCGWindowBounds]
        out[number] = Window(number, int(one[Quartz.kCGWindowOwnerPID]), int(one[Quartz.kCGWindowLayer]),
                             (float(bounds["Width"]), float(bounds["Height"])))
    return out


def display_area() -> float:
    """The main display's area, in points."""
    import Quartz

    size = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID()).size
    return float(size.width) * float(size.height)


def owner(os_reader: Any, pid: int) -> Owner:
    """Who *pid* is. (An app is asked of the system by pid: current without a run loop.)"""
    from AppKit import NSRunningApplication

    process = os.path.basename(os_reader.exe_path(pid)) or "unknown"
    app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
    if app is None:
        return Owner(process, "", NOT_AN_APP)
    policy = int(app.activationPolicy())
    return Owner(process, str(app.bundleIdentifier() or ""), _POLICIES.get(policy, str(policy)))


__all__ = ["NOT_AN_APP", "Owner", "Window", "display_area", "owner", "shown"]

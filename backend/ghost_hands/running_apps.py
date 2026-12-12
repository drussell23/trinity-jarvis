"""
running_apps - the applications running NOW, asked from any process or thread.

WHY
---
``NSWorkspace.runningApplications()`` and ``frontmostApplication()`` answer
from AppKit's own copy of the workspace, which is kept current by
notifications delivered on the MAIN thread's run loop. A process that never
runs that loop keeps the copy it made the first time it asked:

* the CGEvent worker (``ghost_hands/cgevent_worker``) reads commands from
  stdin on its main thread and never runs the loop;
* the kernel asks from worker threads (``asyncio.to_thread``), whose own
  loops are not the one AppKit delivers to.

So an app launched after that first ask was "not running", and the app "in
front" was the one in front back then. 2026-11-14 00:08, "message Zach on
WhatsApp": WhatsApp was opened, was in front, and the hands said "WhatsApp is
not running" three times in 0.1 s each -- the planner fell back to working by
sight (61 s, failed) and to a screen question (112 s). Notes, running since
before the worker started, had always worked. Measured on this Mac: in a
process without the loop, Calculator launched after the first ask was absent
from the list and the front app stayed "Terminal"; by its pid, LaunchServices
answered at once that it was running and active.

WHAT
----
Every answer is made new: the process table (``psutil.pids``, ~0.3 ms), each
pid asked of LaunchServices (``NSRunningApplication`` by pid -- current, no
run loop needed; ~4 ms for all of them). One lookup for the whole system:
``accessibility_resolver.pid_for_app``, the worker's ``ax_front``, and the
vision modules that ask which app is in front all read it. (The desktop
watcher runs its own loop and follows AppKit's notifications; it needs none
of this.)
"""
from __future__ import annotations

from backend.core.module_identity import unify as _unify_module_identity

# One module under both of its names (``backend.ghost_hands.x`` and, with
# backend/ on sys.path, ``ghost_hands.x``): loaded twice, the narration engine
# started twice, each with a voice of its own (2026-11-17 08:14).
_unify_module_identity(__name__)

import logging
import unicodedata
from typing import Any, List, Optional

logger = logging.getLogger(__name__)

#: NSApplicationActivationPolicyRegular: an app with a Dock icon -- what a
#: person means by an app's name, before a helper that shares it.
_REGULAR = 0


def plain(name: Any) -> str:
    """A name as a person says it: without the invisible format characters an
    app may carry (WhatsApp calls itself "\\u200eWhatsApp"), case folded."""
    return "".join(c for c in str(name or "") if unicodedata.category(c) != "Cf").strip().casefold()


def display_name(app: Any) -> str:
    """*app*'s name as it is shown: without the invisible format characters
    it may carry ("\u200eWhatsApp" is "WhatsApp"), its case kept."""
    return "".join(c for c in str(app.localizedName() or "") if unicodedata.category(c) != "Cf").strip()


def regular() -> List[Any]:
    """The apps a person works in (a Dock icon), running now, the one in
    front first."""
    apps = [app for app in running() if app.activationPolicy() == _REGULAR]
    return sorted(apps, key=lambda app: not app.isActive())


def running() -> List[Any]:
    """Every running application (``NSRunningApplication``), as it is now."""
    import psutil
    from AppKit import NSRunningApplication

    apps = []
    for pid in psutil.pids():
        if pid <= 0:
            continue
        app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        if app is not None and not app.isTerminated():
            apps.append(app)
    return apps


def frontmost() -> Optional[Any]:
    """The application in front now, or None."""
    return next((app for app in running() if app.isActive()), None)


def bundle_of(pid: int) -> str:
    """The bundle identifier of the app running as *pid* (lower case), asked
    of LaunchServices by pid -- current without a run loop; "" when no app
    runs as it, or it has none."""
    from AppKit import NSRunningApplication

    app = NSRunningApplication.runningApplicationWithProcessIdentifier_(int(pid)) if pid and pid > 0 else None
    return str(app.bundleIdentifier() or "").lower() if app is not None else ""


#: The bundle's own names for itself (Info.plist), beside the name it shows.
_BUNDLE_NAME_KEYS = ("CFBundleDisplayName", "CFBundleName")


def names_of(app: Any) -> List[str]:
    """What the user may call *app*: the name it shows, its bundle's names
    for itself (``CFBundleDisplayName``, ``CFBundleName``) and its bundle's
    file name ("Code" is "Visual Studio Code.app") -- read from the app, never
    a list kept here."""
    names = [plain(app.localizedName())]
    try:
        bundle = app.bundleURL()
        stem = str(bundle.lastPathComponent() or "") if bundle is not None else ""
        if stem.endswith(".app"):
            names.append(plain(stem[: -len(".app")]))
        if bundle is not None:
            from Foundation import NSBundle
            info = NSBundle.bundleWithURL_(bundle)
            info = info.infoDictionary() if info is not None else None
            for key in _BUNDLE_NAME_KEYS:
                value = info.get(key) if info is not None else None
                if value:
                    names.append(plain(value))
    except Exception:  # noqa: BLE001 -- a bundle that cannot be read names nothing
        pass
    return list(dict.fromkeys(n for n in names if n))


def pid_for(app_name: str) -> Optional[int]:
    """The pid of the running APPLICATION the user calls *app_name* -- one a
    person works in (a Dock icon: the system's *regular* activation policy):
    an app one of whose names IS that (however it was split or heard: "text
    edit" is TextEdit -- ``action_contract.name_key``), else the shortest
    name holding it. Never an app extension (``.appex``), an XPC service or
    a helper: they carry the app's names, and are not it. None when no such
    app runs -- the app is then NOT running, and an opener starts it.

    2026-11-25 22:29: Messages had been quit; "Messages Assistant Extension"
    (an ``.appex`` whose display name is "Messages") matched instead, read as
    "still launching" for good, and a focus waited on it to come forward."""
    from backend.core.action_contract import name_key

    wanted = name_key(app_name)
    if not wanted:
        return None
    apps = [app for app in running() if app.activationPolicy() == _REGULAR]
    keyed = {int(app.processIdentifier()): [name_key(n) for n in names_of(app)] for app in apps}
    for app in apps:
        if wanted in keyed[int(app.processIdentifier())]:
            return int(app.processIdentifier())
    containing = sorted((min(len(k) for k in keyed[int(app.processIdentifier())] if wanted in k),
                         int(app.processIdentifier()))
                        for app in apps if any(wanted in k for k in keyed[int(app.processIdentifier())]))
    return containing[0][1] if containing else None


def names_for(app_name: str) -> List[str]:
    """Every name of the running application the user calls *app_name*
    (``names_of``), *app_name* first; just *app_name* when none runs. For a
    judge comparing what the user said with an app: they may have said any
    of them. NEVER raises."""
    try:
        pid = pid_for(app_name)
        if pid is not None:
            from AppKit import NSRunningApplication
            app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
            if app is not None:
                return list(dict.fromkeys([str(app_name), *names_of(app)]))
    except Exception:  # noqa: BLE001
        logger.debug("[RunningApps] names of %r not read", app_name, exc_info=True)
    return [str(app_name)]


__all__ = ["bundle_of", "display_name", "frontmost", "names_for", "names_of", "pid_for", "plain", "regular", "running"]

"""window_facts -- reads, for every window on the screen, what decides whether it may be sent.

``sending_rule`` judges; this gathers, in two parts of very different cost:

* :meth:`Mac.glance`, under a millisecond: which windows are on the screen, whose, where, in what
  order, and who holds the keyboard in secure entry. Taken on either side of a picture;
* :func:`verdicts`, tens of milliseconds: each window's answer. An app's signature is checked once a
  launch. Only a window that its level and its app leave open is looked into, by the hands' worker,
  for its pages and password fields, every app side by side.

No title, label or text is read. What cannot be read is an unknown verdict; a window list that
cannot be read is :class:`Unreadable`: there is no picture to send.
"""
from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Dict, FrozenSet, List, Mapping, Optional, Sequence, Tuple

from backend.core.egress_verdict import Verdict, from_wire, unknown
from backend.vision.capture_geometry import Rect
from backend.vision.sending_rule import App, Kind, Rule, Unreadable, rule, settled, shown_verdict, words_verdict

#: An address of each kind, to ask macOS which apps open it. Never opened.
_WEB, _MAIL = "https://example.com", "mailto:someone@example.com"
#: Security.framework's text for "signed by Apple itself" (not merely by a developer Apple knows).
_APPLE = "anchor apple"


@dataclass(frozen=True)
class Placed:
    """One window: what the window server alone says of it."""
    window_id: int
    pid: int
    layer: int
    frame: Rect                                       # global points


@dataclass(frozen=True)
class Glance:
    """The screen's windows, front to back, and who holds secure keyboard entry, at one moment."""
    windows: Tuple[Placed, ...]
    secure_input: Any


class Mac:
    """What is asked of macOS. Blocking."""

    def __init__(self) -> None:
        self._apps: Dict[Tuple[int, float], App] = {}      # one process, one launch: checked once

    def glance(self) -> Glance:
        """The screen now. Raises :class:`Unreadable`."""
        import Quartz

        from backend.core import secure_input
        try:
            listed = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID)
            windows = tuple(_placed(info) for info in listed or () if info.get("kCGWindowAlpha", 1) != 0)
        except Exception as exc:  # noqa: BLE001 -- the screen is not known: nothing of it is sent
            raise Unreadable(f"the windows on the screen cannot be read ({type(exc).__name__})") from None
        if not windows:
            raise Unreadable("no window is on the screen, not even the desktop's")
        return Glance(windows, secure_input.read())

    def apps(self, pids: FrozenSet[int]) -> Dict[int, App]:
        web, mail = self._opens(_WEB), self._opens(_MAIL)
        return {pid: self._app(pid, web, mail) for pid in pids}

    def _app(self, pid: int, web: FrozenSet[str], mail: FrozenSet[str]) -> App:
        from AppKit import NSRunningApplication
        running = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        name = str(running.bundleIdentifier()) if running is not None and running.bundleIdentifier() else None
        began = running.launchDate() if running is not None else None
        key = (pid, began.timeIntervalSince1970()) if began is not None else None
        if key in self._apps:                              # never None: that one is not kept
            return self._apps[key]
        app = App(name, signed_as(pid), signed_as(pid, _APPLE), kind_of(name, web, mail))
        if key is not None and web and mail:
            self._apps[key] = app
        return app

    def _opens(self, address: str) -> FrozenSet[str]:
        from AppKit import NSURL, NSBundle, NSWorkspace
        found = NSWorkspace.sharedWorkspace().URLsForApplicationsToOpenURL_(NSURL.URLWithString_(address)) or []
        bundles = [NSBundle.bundleWithURL_(url) for url in found]
        return frozenset(str(b.bundleIdentifier()).lower() for b in bundles if b is not None and b.bundleIdentifier())


def _placed(info: Mapping[str, Any]) -> Placed:
    """A window wholly transparent shows nothing and is left out by the caller; any other has a place."""
    bounds = info["kCGWindowBounds"]
    frame = tuple(float(bounds[k]) for k in ("X", "Y", "Width", "Height"))
    return Placed(int(info["kCGWindowNumber"]), int(info["kCGWindowOwnerPID"]), int(info["kCGWindowLayer"]), frame)


def kind_of(name: Optional[str], web: FrozenSet[str], mail: FrozenSet[str]) -> Kind:
    """What the app opens. No opener at all of either kind is macOS not answering."""
    if not name or not web or not mail:
        return Kind.UNKNOWN
    known = name.lower()
    return Kind.BROWSER if known in web else Kind.MAIL if known in mail else Kind.OTHER


def signed_as(pid: int, required: str = "") -> Optional[str]:
    """The name in the running code's signature, when it holds (and meets *required*); else None."""
    import Security as S
    needed = None
    if required:
        err, needed = S.SecRequirementCreateWithString(required, 0, None)
        if err:
            return None
    err, code = S.SecCodeCopyGuestWithAttributes(None, {S.kSecGuestAttributePid: pid}, 0, None)
    if err or S.SecCodeCheckValidity(code, 0, needed):
        return None
    err, said = S.SecCodeCopySigningInformation(code, 0, None)
    name = said.get(S.kSecCodeInfoIdentifier) if not err and said else None
    return str(name) if name else None


def limits() -> Dict[str, Any]:
    """The policy's ``vision_egress.sending.window_read``. Raises :class:`Unreadable`."""
    from backend.core import policy_file
    try:
        said = policy_file.section("vision_egress")["sending"]["window_read"]
        given = {"max_elements": int(said["max_elements"]), "app_budget_s": float(said["app_budget_s"]),
                 "side_by_side": int(said["side_by_side"])}
        if not all(math.isfinite(v) and v > 0 for v in given.values()):
            raise ValueError("not positive")
        return given
    except Exception as exc:  # noqa: BLE001 -- no limit: no window is looked into
        raise Unreadable(f"vision_egress.sending.window_read cannot be read ({type(exc).__name__})") from None


async def _looked_into(windows: Sequence[Placed], apps: Mapping[int, App], worker: Any) -> Dict[int, Mapping[str, Any]]:
    """What the worker says each of *windows* shows, by window. One it does not answer for is absent."""
    given = await asyncio.to_thread(limits)
    wanted = [{"pid": w.pid, "window_id": w.window_id, "browser": apps[w.pid].kind is Kind.BROWSER} for w in windows]
    if not wanted:
        return {}
    try:
        said = await worker.request({"cmd": "window_privacy", "windows": wanted, **given})
        return {one["window_id"]: one for one in said["windows"]} if said.get("ok") is True else {}
    except Exception:  # noqa: BLE001 -- not read: they stay home
        return {}


def _shown(window: Placed, app: App, said: Optional[Mapping[str, Any]], known: Rule) -> Verdict:
    pages = said.get("pages") if said is not None else None
    if not isinstance(pages, list):
        return unknown("window_unread")
    return shown_verdict(app, pages, from_wire(said.get("fields"), unread="fields_unread"), known)


async def verdicts(seen: Glance, known: Rule, *, mac: Any, worker: Any) -> Dict[int, Verdict]:
    """Each window's answer, by window. *worker*: the hands' (``cursor_free``'s)."""
    try:
        apps = await asyncio.to_thread(mac.apps, frozenset(w.pid for w in seen.windows))
    except Exception as exc:  # noqa: BLE001 -- no app is known: nothing is sent
        raise Unreadable(f"the apps on the screen cannot be read ({type(exc).__name__})") from None
    out = {w.window_id: settled(w.layer, apps[w.pid], known) for w in seen.windows}
    left = [w for w in seen.windows if out[w.window_id] is None]
    said = await _looked_into(left, apps, worker)
    out.update({w.window_id: _shown(w, apps[w.pid], said.get(w.window_id), known) for w in left})
    return out


@lru_cache(maxsize=None)
def this_mac() -> Mac:
    """The process's one reader: an app's signature is checked once a launch, whoever asks."""
    return Mac()


def words_verdicts(pids: FrozenSet[int], *, mac: Any = None) -> Dict[int, Verdict]:
    """Whether the words of each app's windows may be told to a model, by pid. Blocking. RAISES
    when the policy or the apps cannot be read: then none may."""
    known = rule()
    return {pid: words_verdict(app, known) for pid, app in (mac or this_mac()).apps(pids).items()}


__all__ = ["Glance", "Mac", "Placed", "kind_of", "limits", "signed_as", "this_mac", "verdicts", "words_verdicts"]

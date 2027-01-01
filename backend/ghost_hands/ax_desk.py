"""ax_desk -- the Accessibility reader inside the desktop watcher.

Off until the kernel turns it on with ``{"cmd": "ax", "settings": {...}, "scope": ...}``: the policy's
numbers, and the bundle ids of the apps capture may look at. An app outside them is never listened to;
a scope that is missing is refused, not taken for all of them.
``{"cmd": "ax_find", "pid", "place", "number"}`` asks what a place belongs to. ``{"cmd": "ax_off"}`` ends it.

Said besides what ``ax_listener`` tells: ``ax_on`` or ``ax_refused`` with why.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Mapping, Optional, Set, Tuple

from backend.ghost_hands.ax_listener import Listener, Settings
from backend.ghost_hands.ax_resolve import Found, Resolver
from backend.ghost_hands.ax_tree import AppTree
from backend.ghost_hands.ax_watch import AppShown


@dataclass(frozen=True)
class Running:
    pid: int
    bundle: str
    regular: bool


class MacObservers:
    """``ax_listener.Observers`` on macOS: one AXObserver an app, on this thread's run loop."""

    def __init__(self, services: Any = None, quartz: Any = None, callback: Any = None) -> None:
        if services is None:
            import ApplicationServices as services
            import objc
            import Quartz as quartz
            callback = objc.callbackFor(services.AXObserverCreate)
        self._as, self._quartz, self._callback = services, quartz, callback

    def start(self, pid: int, names: Tuple[str, ...], heard: Callable[[Any, str], None]) -> Any:
        @self._callback
        def said(_observer: Any, element: Any, name: Any, _refcon: Any) -> None:
            heard(element, str(name))

        err, observer = self._as.AXObserverCreate(pid, said, None)
        if err or observer is None:
            return None
        app = self._as.AXUIElementCreateApplication(pid)
        added = [self._as.AXObserverAddNotification(observer, app, name, None) for name in names]
        if all(added):                                # every one refused: it would never say anything
            return None
        self._source(self._quartz.CFRunLoopAddSource, observer)
        return observer, said                         # the function lives as long as its observer

    def stop(self, handle: Any) -> None:
        self._source(self._quartz.CFRunLoopRemoveSource, handle[0])

    def _source(self, act: Callable[..., None], observer: Any) -> None:
        act(self._quartz.CFRunLoopGetCurrent(), self._as.AXObserverGetRunLoopSource(observer),
            self._quartz.kCFRunLoopDefaultMode)


def visible_pids() -> Set[int]:
    """The apps with an ordinary window on the Space in front: one read of the window server's list."""
    import Quartz

    listed = Quartz.CGWindowListCopyWindowInfo(
        Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements, Quartz.kCGNullWindowID)
    return {int(w["kCGWindowOwnerPID"]) for w in listed or () if int(w.get("kCGWindowLayer", 1)) == 0}


def _scope(given: Any) -> FrozenSet[str]:
    if not isinstance(given, list) or not all(isinstance(b, str) for b in given):
        raise ValueError("scope is missing or unusable")
    return frozenset(b.lower() for b in given)


class AxDesk:
    def __init__(self, emit: Callable[[Dict[str, Any]], None], later: Callable[..., None],
                 running: Callable[[], Iterable[Running]], trusted: bool, observers: Callable[[], Any] = MacObservers,
                 tree: Callable[..., Any] = AppTree, visible: Callable[[], Set[int]] = visible_pids) -> None:
        self._emit, self._later, self._running, self._trusted = emit, later, running, trusted
        self._observers, self._tree, self._visible = observers, tree, visible
        self._listener: Optional[Listener] = None
        self._bundles: FrozenSet[str] = frozenset()
        self._front: Optional[int] = None

    def take(self, cmd: Mapping[str, Any]) -> None:
        """One of the kernel's requests; any other is not this one's."""
        act = {"ax": self._on, "ax_off": self._off, "ax_find": self._find}.get(str(cmd.get("cmd")))
        if act is not None:
            act(cmd)

    def look(self, front: Optional[int] = None) -> None:
        """The desktop changed. *front*: the app that came to the front, when one did. Nothing while off."""
        self._front = front or self._front
        if self._listener is None:
            return
        apps, seen = self._apps(), self._visible()
        self._listener.shown([AppShown(a.pid, a.regular, a.pid in seen) for a in apps])
        if self._front in {a.pid for a in apps}:
            self._listener.focused(self._front)

    def _apps(self) -> List[Running]:
        return [a for a in self._running() if a.bundle.lower() in self._bundles]

    def _on(self, cmd: Mapping[str, Any]) -> None:
        self._off(cmd)
        try:
            if not self._trusted:
                raise ValueError("no Accessibility permission")
            settings, self._bundles = Settings.of(cmd.get("settings") or {}), _scope(cmd.get("scope"))
        except ValueError as exc:
            self._emit({"event": "ax_refused", "error": str(exc)})
            return
        self._listener = Listener(settings, self._observers(), lambda pid: self._looker(pid, settings), self._emit, self._later)
        self._emit({"event": "ax_on"})
        self.look()

    def _off(self, _cmd: Mapping[str, Any]) -> None:
        listener, self._listener = self._listener, None
        if listener is not None:
            listener.shown(())

    def _find(self, cmd: Mapping[str, Any]) -> None:
        if self._listener is None:
            self._emit({"event": "ax_found", "pid": cmd["pid"], "number": cmd["number"], "answer": "unobserved"})
        else:
            self._listener.find(cmd["pid"], tuple(cmd["place"]), cmd["number"])

    def _looker(self, pid: int, settings: Settings) -> Callable[[Any], Found]:
        """What reads one app: a place is a tuple; anything else is an element that spoke."""
        resolver = Resolver(self._tree(pid, settings.messaging_timeout_ms), settings.limits, time.monotonic)
        return lambda what: resolver.resolve(what) if isinstance(what, tuple) else resolver.describe(what)


__all__ = ["AxDesk", "MacObservers", "Running", "visible_pids"]

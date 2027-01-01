"""ax_listener -- the apps in the pool are listened to, and what they say is told.

Joins the parts, in the process that runs a Cocoa run loop (``desktop_watcher``):
``ax_watch`` says which apps, an Accessibility observer hears each, ``ax_readers``
reads what changed on that app's own thread, ``ax_resolve`` says what it is.

Everything here runs on the run loop's thread; *later* brings what a reader's
thread says back to it. The run loop itself never waits for an app's answer.

Told, one event each: ``ax_changed`` (a control said it changed), ``ax_found``
(the answer to a place that was asked for, by its number) and ``ax_slow``.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, Mapping, Optional, Protocol, Tuple

from backend.ghost_hands.ax_readers import Readers
from backend.ghost_hands.ax_resolve import Found, Limits, Rect, number
from backend.ghost_hands.ax_watch import AppShown, ObserverPool

FOUND, CHANGED = "ax_found", "ax_changed"


@dataclass(frozen=True)
class Settings:
    """The policy's ``ax`` numbers, as the kernel sends them."""
    limits: Limits
    notifications: Tuple[str, ...]
    max_observed_apps: int
    queue_places: int
    messaging_timeout_ms: float

    @classmethod
    def of(cls, given: Mapping[str, Any]) -> "Settings":
        names = given.get("notifications")
        if not isinstance(names, (list, tuple)) or not names or not all(isinstance(n, str) and n for n in names):
            raise ValueError("notifications is missing or unusable")
        return cls(Limits.of(given), tuple(names), int(number(given, "max_observed_apps")),
                   int(number(given, "queue_places")), number(given, "messaging_timeout_ms"))


class Observers(Protocol):
    """macOS's observers. ``start`` answers a handle, or None when the app cannot be observed."""

    def start(self, pid: int, names: Tuple[str, ...], heard: Callable[[Any, str], None]) -> Any: ...
    def stop(self, handle: Any) -> None: ...


class Listener:
    """*look*: ``(pid) -> (Rect or element) -> Found``, made on the app's own thread."""

    def __init__(self, settings: Settings, observers: Observers, look: Callable[[int], Callable[[Any], Found]],
                 emit: Callable[[Dict[str, Any]], None], later: Callable[..., None]) -> None:
        self._names, self._observers, self._emit = settings.notifications, observers, emit
        self._pool = ObserverPool(settings.max_observed_apps)
        self._readers = Readers(look, settings.queue_places, told=lambda *said: later(self._told, *said),
                                slow=lambda pid: later(self._slow, pid))
        self._handles: Dict[int, Any] = {}

    def shown(self, apps: Iterable[AppShown]) -> None:
        self._settle(*self._pool.shown(apps))

    def focused(self, pid: int) -> None:
        self._settle(*self._pool.focused(pid))

    def find(self, pid: int, place: Rect, number: int) -> None:
        """What *place* belongs to, told as ``ax_found`` with *number*; ``unobserved`` when nobody can say."""
        if not self._readers.ask(pid, place, (FOUND, number)):
            self._emit({"event": FOUND, "pid": pid, "number": number, "answer": "unobserved"})

    def _settle(self, attach: Iterable[int], detach: Iterable[int]) -> None:
        for pid in detach:
            self._readers.detach(pid)
            handle = self._handles.pop(pid, None)
            if handle is not None:
                self._observers.stop(handle)
        for pid in attach:
            handle = self._observers.start(pid, self._names, lambda element, name, pid=pid: self._heard(pid, element, name))
            if handle is None:
                self._slow(pid)
                continue
            self._handles[pid] = handle
            self._readers.attach(pid)

    def _heard(self, pid: int, element: Any, name: str) -> None:
        self._readers.ask(pid, element, (CHANGED, name))

    def _told(self, pid: int, question: Tuple[str, Any], found: Optional[Found]) -> None:
        event, about = question
        self._emit({"event": event, "pid": pid, ("number" if event == FOUND else "name"): about, **_said(found)})

    def _slow(self, pid: int) -> None:
        self._emit({"event": "ax_slow", "pid": pid})
        self._settle(*self._pool.slow(pid))


def _said(found: Optional[Found]) -> Dict[str, Any]:
    if found is None:
        return {"answer": "too_many"}
    if found.frame is None:
        return {"answer": found.answer.value}
    return {"answer": found.answer.value, "role": found.role, "box": list(found.frame), "label": found.label,
            "value": found.value}


__all__ = ["Listener", "Observers", "Settings"]

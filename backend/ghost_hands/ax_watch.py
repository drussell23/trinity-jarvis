"""ax_watch -- which apps are listened to, and what is known of their password fields.

Decisions only, for the process that holds the Accessibility observers
(``desktop_watcher``): nothing here asks macOS anything, and nothing waits.

**The pool.** An observer costs the app it listens to, so only an ordinary app
with a window on screen has one, up to ``max_observed_apps``: the front app
always, then the ones focused most recently. What is *protected* never depends
on it -- that comes from the list of every window on screen.

**The password check.** A window with no observer has its password fields read
once on request before any text of it is. The answer is kept for that window,
its generation and the focus, at most ``secure_check_ttl_s``. One check of a
window runs at a time. No answer in time is not "none": it is not kept, and the
window stays unread. A kept "none" may be old by a moment, so text read on it
stays on this Mac; sending asks again (``fresh``).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Dict, FrozenSet, Iterable, List, Optional, Set, Tuple


@dataclass(frozen=True)
class AppShown:
    """An app as macOS lists it: *regular* has a Dock icon; *visible* has a window on the Space in front."""
    pid: int
    regular: bool
    visible: bool


class ObserverPool:
    """Which apps have an observer. Each call answers ``(attach, detach)``, detach first when acting on it."""

    def __init__(self, most: int) -> None:
        if most < 1:
            raise ValueError("max_observed_apps is at least 1: the front app is always listened to")
        self._most = most
        self._recent: List[int] = []                   # focused most recently first
        self._able: Set[int] = set()
        self._slow: Set[int] = set()
        self._held: FrozenSet[int] = frozenset()

    @property
    def observed(self) -> FrozenSet[int]:
        return self._held

    def shown(self, apps: Iterable[AppShown]) -> Tuple[FrozenSet[int], FrozenSet[int]]:
        """The apps as they are now: launched, quit, hidden, or their last window closed."""
        listed = tuple(apps)
        running = {app.pid for app in listed}
        self._able = {app.pid for app in listed if app.regular and app.visible}
        self._recent = [pid for pid in self._recent if pid in running]
        self._slow &= running                          # its pid may be another app's next time
        return self._settle()

    def focused(self, pid: int) -> Tuple[FrozenSet[int], FrozenSet[int]]:
        self._recent = [pid] + [p for p in self._recent if p != pid]
        return self._settle()

    def slow(self, pid: int) -> Tuple[FrozenSet[int], FrozenSet[int]]:
        """It did not answer in time: its windows are read another way until it quits."""
        self._slow.add(pid)
        return self._settle()

    def _settle(self) -> Tuple[FrozenSet[int], FrozenSet[int]]:
        able = self._able - self._slow
        order = [p for p in self._recent if p in able] + sorted(able.difference(self._recent))
        before, self._held = self._held, frozenset(order[:self._most])
        return self._held - before, before - self._held


@dataclass(frozen=True)
class Check:
    """One password check that is running, and what it is of."""
    window: int
    generation: int
    focus: int


class SecureChecks:
    """What is known of the password fields of windows nobody listens to."""

    def __init__(self, ttl_s: float, clock: Callable[[], float]) -> None:
        self._ttl_s, self._clock = ttl_s, clock
        self._generation: Dict[int, int] = {}
        self._focus = 0
        self._known: Dict[int, Tuple[Check, bool, float]] = {}
        self._running: Dict[int, Check] = {}

    def focus_changed(self) -> None:
        self._focus += 1
        self._known.clear()

    def window_changed(self, window: int) -> None:
        """Its place, size, title or order changed, or a large part of it did."""
        self._generation[window] = self._generation.get(window, 0) + 1
        self._known.pop(window, None)

    def gone(self, window: int) -> None:
        """It closed. Its number may be another window's next: no check of it says anything any more."""
        for kept in (self._generation, self._known, self._running):
            kept.pop(window, None)

    def holds_password(self, window: int, *, fresh: bool = False) -> Optional[bool]:
        """Whether *window* has a password field; None: not known, treat it as one. *fresh*: for
        sending, where what was found a moment ago does not count."""
        kept = self._known.get(window)
        if fresh or kept is None or self._clock() - kept[2] >= self._ttl_s:
            return None
        return kept[1]

    def begin(self, window: int) -> Optional[Check]:
        """Start a check of *window*; None while one of it as it is now is running."""
        now = Check(window, self._generation.get(window, 0), self._focus)
        if self._running.get(window) == now:
            return None
        self._running[window] = now
        return now

    def finish(self, check: Check, found: Optional[bool]) -> Optional[bool]:
        """*found* by *check* (None: no answer in time). What it says of the window as it is now:
        None when it says nothing, because the window or the focus changed meanwhile."""
        if self._running.get(check.window) is not check:
            return None
        del self._running[check.window]
        current = check.generation == self._generation.get(check.window, 0) and check.focus == self._focus
        if found is None or not current:
            return None
        self._known[check.window] = (check, found, self._clock())
        return found


__all__ = ["AppShown", "Check", "ObserverPool", "SecureChecks"]

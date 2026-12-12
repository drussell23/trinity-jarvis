"""
ambient_context - JARVIS knows what the user is doing on this Mac, and what they were doing.

WHY
---
Each turn began blind: "summarise this", "what was I working on at three?",
"go back to the doc I had open" had nothing to stand on. The desktop watch
(``backend.core.desktop_watch``) now says, as it happens, which app and
window is in front. This module turns that into a TIMELINE and gives it to
the brains -- context only: it never speaks on its own and takes no
screenshot (the operator's choice, 2026-11-13).

WHAT
----
* A **stretch** is time spent in one app and one window (the window's
  identity: its title may change inside it -- the latest is kept). A switch
  ends it; one shorter than ``JARVIS_AMBIENT_MIN_STRETCH_S`` (flicking
  through apps) is not kept.
* Each finished stretch is kept in the local memory store
  (``voice_memory``, kind ``activity``; ``JARVIS_MEMORY_ACTIVITY_RETENTION_DAYS``)
  -- found later by time, by words and by meaning (``recall_memory``).
* :meth:`AmbientContext.notes` -- for every turn -- says what is in front
  now and for how long, and the stretches of the last
  ``JARVIS_AMBIENT_RECENT_S``, at most ``JARVIS_AMBIENT_RECENT_STRETCHES``.
* A **protected** app (``protected_apps.is_protected_app``: credential
  managers, secure messengers, mail, and the user's FORBIDDEN_APP memories)
  is kept by name only: its window titles -- a message, a password entry's
  name -- are never kept or shown.
* JARVIS's own windows (``own_hardware``: its ghost display) are the
  user's context too when they are in front -- nothing is filtered by guess.

THE POLICY
----------
How aware JARVIS is between requests is ONE decision, the operator's
(``JARVIS_AMBIENT_MODE``), and every part of JARVIS that watches or speaks
on its own asks it here:

* ``context`` (the operator's choice, 2026-11-13): this module's timeline
  only -- no continuous screen capture, and nothing spoken that the user
  did not ask for.
* ``continuous``: continuous screen vision (``vision.realtime.vision_cortex``:
  a screenshot every few seconds, analysed) and its spoken observations.

2026-11-14 07:37: with the policy at "context", the vision cortex was
capturing the screen every 3 s and saying "app changed -- WhatsApp" in macOS
``say``'s voice beside JARVIS's -- started because the on-demand vision
loop's flag doubled as its own default.
"""
from __future__ import annotations

import logging
import os
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Deque, Optional, Tuple

logger = logging.getLogger(__name__)


def _num(name: str, default: float, lo: float, hi: float) -> float:
    try:
        return min(hi, max(lo, float((os.environ.get(name) or "").strip() or default)))
    except ValueError:
        return default


def enabled() -> bool:
    return (os.environ.get("JARVIS_AMBIENT_ENABLED") or "true").strip().lower() not in ("0", "false", "no", "off")


CONTEXT = "context"
CONTINUOUS = "continuous"
MODES = (CONTEXT, CONTINUOUS)


def mode() -> str:
    """The operator's ambient policy (``JARVIS_AMBIENT_MODE``); an unknown
    value is the stricter one (context): awareness is never widened by a typo."""
    raw = (os.environ.get("JARVIS_AMBIENT_MODE") or CONTEXT).strip().lower()
    if raw not in MODES:
        logger.warning("[Ambient] unknown JARVIS_AMBIENT_MODE=%r: %s", raw, CONTEXT)
        return CONTEXT
    return raw


def continuous_vision_allowed() -> bool:
    """May JARVIS capture and analyse the screen continuously, unasked?"""
    return mode() == CONTINUOUS


def unprompted_speech_allowed() -> bool:
    """May JARVIS say something the user did not ask for (an observation)?"""
    return mode() == CONTINUOUS


def min_stretch_s() -> float:
    return _num("JARVIS_AMBIENT_MIN_STRETCH_S", 5.0, 0.0, 3600.0)


def recent_s() -> float:
    return _num("JARVIS_AMBIENT_RECENT_S", 3600.0, 60.0, 7 * 86400.0)


def recent_stretches() -> int:
    return int(_num("JARVIS_AMBIENT_RECENT_STRETCHES", 8, 1, 200))


def _protected(bundle: str) -> bool:
    try:
        from backend.core.protected_apps import is_protected_app
        return bool(is_protected_app(bundle))
    except Exception:  # noqa: BLE001 -- what cannot be checked is treated as protected
        logger.debug("[Ambient] protected-app check unavailable", exc_info=True)
        return True


def shown_window(state: Any) -> str:
    """The focused window's title as JARVIS may keep or pass it on: none for
    a protected app (its titles are messages, the names of stored logins)."""
    return "" if _protected(getattr(state, "bundle", "")) else str(getattr(state, "window", "") or "")


@dataclass
class Stretch:
    app: str
    bundle: str
    window: str
    key: Tuple[Any, ...]          # (pid, window_id): the window, whatever its title
    began: float
    ended: Optional[float] = None

    def seconds(self, now: Optional[float] = None) -> float:
        return (self.ended or now or time.time()) - self.began

    def said(self) -> str:
        return f'{self.app} -- "{self.window}"' if self.window else self.app


def _clock(at: float) -> str:
    return datetime.fromtimestamp(at).strftime("%I:%M %p").lstrip("0")


def _span(seconds: float) -> str:
    minutes = int(seconds // 60)
    if minutes < 1:
        return "under a minute"
    if minutes < 60:
        return f"{minutes} min"
    return f"{minutes // 60} h {minutes % 60} min"


class AmbientContext:
    """The timeline, kept from the desktop watch's events."""

    def __init__(self, *, memory: Any = None) -> None:
        self._memory = memory
        self.current: Optional[Stretch] = None
        self.recent: Deque[Stretch] = deque(maxlen=max(recent_stretches() * 4, 16))
        self._unsubscribe: Any = None

    def _store(self) -> Any:
        if self._memory is None:
            from backend.core.voice_memory import get_voice_memory
            return get_voice_memory()
        return self._memory

    # -- following the desktop -------------------------------------------------------
    def start(self) -> bool:
        """Follow the desktop watch (once). False where it cannot run."""
        if not enabled():
            return False
        if self._unsubscribe is not None:
            return True
        from backend.core.desktop_watch import get_desktop_watch

        watch = get_desktop_watch()
        if not watch.start():
            return False
        self._unsubscribe = watch.subscribe(self.observe)
        if watch.state is not None:
            self._front(watch.state, time.time())
        return True

    def stop(self) -> None:
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        self._close(time.time())

    def observe(self, event: Any) -> None:
        from backend.core import desktop_watch as dw

        if event.kind in (dw.STATE, dw.APP_ACTIVATED, dw.WINDOW_CHANGED):
            self._front(event.state, time.time())

    def _front(self, state: Any, now: float) -> None:
        if not state.app:
            return
        window = shown_window(state)
        key = (state.pid, state.window_id if state.window_id is not None else window)
        current = self.current
        if current is not None and current.key == key:
            current.window = window or current.window          # retitled in place: the latest title
            return
        self._close(now)
        self.current = Stretch(state.app, state.bundle, window, key, now)

    def _close(self, now: float) -> None:
        done, self.current = self.current, None
        if done is None:
            return
        done.ended = now
        if done.seconds() < min_stretch_s():
            return
        self.recent.append(done)
        try:
            self._store().record_activity(done.began, done.ended, done.app, done.window)
        except Exception as exc:  # noqa: BLE001 -- the timeline is never a reason to fail
            logger.debug("[Ambient] stretch not kept: %r", exc)

    # -- for the brains ------------------------------------------------------------------
    def notes(self, now: Optional[float] = None) -> str:
        """What the user is doing, and was just doing -- "" when nothing is
        known (the watch is not running)."""
        now = now or time.time()
        lines = []
        if self.current is not None:
            lines.append(f"Now in front: {self.current.said()} (for {_span(self.current.seconds(now))}).")
        cutoff = now - recent_s()
        earlier = [s for s in self.recent if (s.ended or now) >= cutoff][-recent_stretches():]
        if earlier:
            lines.append("Before that, most recent last: " + "; ".join(
                f"{s.said()} ({_clock(s.began)}-{_clock(s.ended or now)})" for s in earlier) + ".")
        if not lines:
            return ""
        return ('What the user is doing on this Mac (what is in front is what "this" and "here" '
                "mean; earlier activity can be looked up with recall_memory):\n" + "\n".join(lines))


_AMBIENT: Optional[AmbientContext] = None


def get_ambient_context() -> AmbientContext:
    global _AMBIENT
    if _AMBIENT is None:
        _AMBIENT = AmbientContext()
    return _AMBIENT


def reset_for_tests() -> None:
    global _AMBIENT
    if _AMBIENT is not None:
        _AMBIENT.stop()
    _AMBIENT = None


__all__ = ["AmbientContext", "Stretch", "enabled", "get_ambient_context", "reset_for_tests", "shown_window"]

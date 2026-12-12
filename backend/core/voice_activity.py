"""voice_activity - what the voice surface is doing right now, for whoever shows it.

The terminal showed a spoken exchange only once it was over: the words as a
``›`` line when the turn ended, the answer as ``⏺`` when it was said. In
between -- the microphone hearing something, the words arriving, JARVIS
working on them, JARVIS speaking -- it showed nothing, so a turn that waited
out a silence, or was heard and ignored, looked the same as a dead microphone.

This is that state, held in one place: the voice loop
(``backend/audio/mac_voice_loop``) says what happens as the audio daemon
reports it, and the terminal's status region
(``backend/core/supervisor/elite_dashboard``) reads it each frame. A holder,
not a bus: last-writer-wins, thread-safe, no listeners to stall a speaker.

    idle       nothing is being said
    hearing    the user is speaking; ``text`` is the transcript so far
    thinking   the turn ended and its command is running; ``text`` is the words
    speaking   JARVIS is speaking

A state that nothing refreshes goes stale: a daemon that died mid-utterance
must not leave "hearing" on the screen. ``current()`` answers ``idle`` once a
state is older than ``JARVIS_VOICE_ACTIVITY_STALE_S`` (hearing and speaking
are refreshed by the events that continue them; thinking by its command).

It also says since when NOBODY has been audible (:func:`quiet_since`): the
user speaking and JARVIS speaking both count, so a speaker who waits for a
silence -- the progress narrator -- never starts over either of them.
"""
from __future__ import annotations

import os
import threading
import time
from typing import Callable, List
from dataclasses import dataclass

from backend.core.module_identity import unify as _unify_module_identity

_unify_module_identity(__name__)

IDLE = "idle"
HEARING = "hearing"
THINKING = "thinking"
SPEAKING = "speaking"
STATES = (IDLE, HEARING, THINKING, SPEAKING)


@dataclass(frozen=True)
class Activity:
    state: str = IDLE
    text: str = ""
    since: float = 0.0          # time.monotonic() when this state began
    updated: float = 0.0        # ...and when it was last confirmed

    def age_s(self, now: float = 0.0) -> float:
        """Seconds this state has lasted."""
        return max(0.0, (now or time.monotonic()) - self.since)


AUDIBLE = frozenset({HEARING, SPEAKING})

_lock = threading.Lock()
_current = Activity()
#: When someone was last audible (time.monotonic(); 0.0: never): refreshed
#: while the user or JARVIS speaks, and set when they stop.
_last_audible = 0.0
#: Told of every change of state (:func:`on_change`).
_listeners: "List[Callable[[str], None]]" = []
#: Told that a state still holds (:func:`on_confirm`), and when they were last told anything.
_confirmers: "List[Callable[[str], None]]" = []
_told_at = 0.0


def stale_after_s() -> float:
    """``JARVIS_VOICE_ACTIVITY_STALE_S``: how long a state stands without
    being confirmed before it reads as idle (default 30 s)."""
    try:
        value = float(os.environ.get("JARVIS_VOICE_ACTIVITY_STALE_S", "") or 30.0)
    except ValueError:
        return 30.0
    return value if value > 0 else 30.0


def note(state: str, text: str = "") -> None:
    """The voice surface is now in *state* (one of :data:`STATES`; anything
    else is idle). The same state again confirms it and may update its text
    (the transcript growing) without restarting its clock. A change of
    state is told to whoever asked (:func:`on_change`). Never raises."""
    global _current, _last_audible, _told_at
    state = state if state in STATES else IDLE
    now = time.monotonic()
    with _lock:
        same = _current.state == state
        if state in AUDIBLE or _current.state in AUDIBLE:
            _last_audible = now          # speaking now, or just stopped
        _current = Activity(state=state, text=(text or (_current.text if same else "")).strip(),
                            since=_current.since if same else now, updated=now)
        if not same:
            listeners, _told_at = list(_listeners), now
        elif state != IDLE and now - _told_at >= stale_after_s() / 3:
            # Still so: whoever keeps this state for someone else (another
            # process) is told often enough that it never goes stale there.
            listeners, _told_at = list(_confirmers), now
        else:
            listeners = []
    for listener in listeners:           # outside the lock: a listener may read current()
        try:
            listener(state)
        except Exception:  # noqa: BLE001 -- the voice surface never fails on who watches it
            pass


def on_change(listener: "Callable[[str], None]") -> "Callable[[], None]":
    """Call *listener(state)* whenever the voice surface CHANGES state --
    from the thread that noted it, so a listener that touches an event loop
    hands off to it (``loop.call_soon_threadsafe``). Work that must stay out
    of a conversation's way (reading settled turns for facts) is told the
    moment one begins, and the moment the surface is idle again, instead of
    asking on a timer. Returns the call that stops it."""
    with _lock:
        _listeners.append(listener)

    def stop() -> None:
        with _lock:
            if listener in _listeners:
                _listeners.remove(listener)
    return stop


def on_confirm(listener: "Callable[[str], None]") -> "Callable[[], None]":
    """Call *listener(state)* when a state that is not idle is noted AGAIN
    and nobody has been told anything for a third of :func:`stale_after_s`
    -- from the thread that noted it. For whoever repeats the state to
    someone who cannot see this process (``core.live_session``): there it
    would go stale while here it is still confirmed. Returns the call that
    stops it."""
    with _lock:
        _confirmers.append(listener)

    def stop() -> None:
        with _lock:
            if listener in _confirmers:
                _confirmers.remove(listener)
    return stop


def current() -> Activity:
    """What the voice surface is doing; idle when the last word on it is stale."""
    with _lock:
        activity = _current
    if activity.state != IDLE and time.monotonic() - activity.updated > stale_after_s():
        return Activity()
    return activity


def quiet_since() -> "float | None":
    """Since when (time.monotonic()) neither the user nor JARVIS has been
    audible; None while one of them is (0.0: nobody has been, as far as the
    voice surface has said). A state gone stale (:func:`current`) is not
    audible."""
    activity = current()
    if activity.state in AUDIBLE:
        return None
    with _lock:
        return _last_audible


def reset() -> None:
    """Testing seam."""
    global _current, _last_audible, _told_at
    with _lock:
        _current = Activity()
        _last_audible = 0.0
        _told_at = 0.0
        del _listeners[:]
        del _confirmers[:]


__all__ = ["AUDIBLE", "Activity", "HEARING", "IDLE", "SPEAKING", "STATES", "THINKING", "current", "note", "on_change",
           "on_confirm", "quiet_since", "reset", "stale_after_s"]

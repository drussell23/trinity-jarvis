"""scope_tracker -- what the cockpit knows about the audio scope.

The cockpit never opens a microphone. It reads two frames from the
supervisor's audio-state socket and folds them, with what this cockpit asked
for itself, into one honest state (``cockpit_view_model.SCOPE_STATES``):

* ``active_voice`` -- a level arrived less than ``decay_ms`` ago (cyan for
  the operator, venom green for Karen, from the frame's plane);
* ``listening_quiet`` -- the mic is armed and the supervisor said, within
  ``stale_ms``, that it is capturing (or the arm is younger than that);
* ``stream_unavailable`` -- armed, but no word from the supervisor for
  ``stale_ms``, or it says it is not capturing; or it said it is shedding
  samples (``degraded``), which holds until a heartbeat says otherwise;
* ``mic_off`` -- nothing armed it: not this cockpit, and the supervisor does
  not say it is capturing.

Armed means this cockpit sent ``wake`` (:meth:`ScopeTracker.set_armed`) or
the supervisor's last heartbeat said ``capturing`` / ``degraded`` -- another
holder, or a stream that has since gone quiet, which is exactly the case to
show in amber.

The trace belongs to one utterance. Every way out of ``active_voice`` -- the
producer's settle, ``decay_ms`` of silence, sleep, a lost feed -- ends it, so
the next voice starts on a flat baseline (:meth:`ScopeTracker._end_voice`).

Zero idle frames. :meth:`ScopeTracker.frame_delay` names the one moment a
redraw is due without a new frame -- the settle after voice, or the turn to
amber -- and None otherwise, so the surface disarms its timer. New frames
repaint by arriving (:meth:`on_message` says whether one changed anything).

The probe (:func:`probe_line`) is read-only: counts and ages this cockpit
already holds, for ``/organism`` and ``/senses``.
"""
from __future__ import annotations

import math
import threading
import time
from collections import deque
from typing import Any, Callable, Deque, Mapping, Optional

from backend.core.ouroboros.ui import scope_gate
from backend.core.ouroboros.ui.cockpit_view_model import (
    ACTIVE_VOICE, LISTENING_QUIET, MIC_OFF, STREAM_UNAVAILABLE, AudioScopeView,
)

#: The frame types this tracker reads (``audio_state_ipc`` MSG_* values).
LEVEL = "rms_level"
HEARTBEAT = "rms_heartbeat"
#: A frame's plane as the scope's colour lane.
PLANES = {"user": "user", "mic": "user", "system": "system", "karen": "system", "tts": "system"}
#: Heartbeat states that mean a microphone is open.
_LIVE = ("capturing", "degraded")


def _unit(value: Any) -> float:
    """*value* as a level in 0..1; anything else is silence."""
    try:
        level = float(value)
    except (TypeError, ValueError):
        return 0.0
    return min(1.0, max(0.0, level)) if math.isfinite(level) else 0.0


class ScopeTracker:
    """The audio scope's state in one cockpit (module docstring)."""

    def __init__(self, *, read: Callable[[], Optional[scope_gate.ScopeSettings]] = scope_gate.settings,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._read, self._clock = read, clock
        self._lock = threading.Lock()
        self._levels: Deque[float] = deque()
        self._plane = ""
        self._last_level_at = -math.inf
        self._last_rx_at: Optional[float] = None
        self._last_capture_at = -math.inf
        self._bridge_state = ""
        self._rx_count = 0
        self._armed_at: Optional[float] = None
        self._connected = False
        self._socket_path = ""

    # -- inputs ---------------------------------------------------------

    def on_message(self, msg: Any) -> bool:
        """Fold one socket frame in; whether it was a scope frame (and the
        surface should repaint). Never raises."""
        kind = msg.get("type") if isinstance(msg, Mapping) else None
        if kind not in (LEVEL, HEARTBEAT):
            return False
        found = self._read()
        if found is None:
            return False
        with self._lock:
            now = self._clock()
            self._rx_count += 1
            self._last_rx_at = now
            if kind == HEARTBEAT:
                self._on_heartbeat(msg, now)
            else:
                self._on_level(msg, now, found)
        return True

    def _on_heartbeat(self, msg: Mapping[str, Any], now: float) -> None:
        self._bridge_state = str(msg.get("bridge_state") or "")
        if self._bridge_state == "capturing":
            self._last_capture_at = now

    def _on_level(self, msg: Mapping[str, Any], now: float, found: scope_gate.ScopeSettings) -> None:
        level = _unit(msg.get("level"))
        if level <= 0 or now - self._last_level_at >= found.decay_s:
            self._end_voice()  # the settle, or a new utterance after the last one decayed
        if level <= 0:
            return
        self._levels.append(level)
        while len(self._levels) > found.history_samples:
            self._levels.popleft()
        self._plane = PLANES.get(str(msg.get("plane") or "user").lower(), "user")
        self._last_level_at = now
        if self._plane == "user":  # the operator's voice proves the mic captures; Karen's does not
            self._last_capture_at = now

    def _end_voice(self) -> None:
        """Leave ``active_voice``: no samples of this utterance survive it."""
        self._levels.clear()
        self._last_level_at = -math.inf

    def set_armed(self, armed: bool) -> None:
        """This cockpit sent ``wake`` (True) or put the mic to sleep (False)."""
        with self._lock:
            self._armed_at = self._clock() if armed else None
            if not armed:
                self._end_voice()

    def set_connected(self, connected: bool, socket_path: str = "") -> None:
        """Whether this cockpit holds a subscription, and to which socket."""
        with self._lock:
            self._connected = bool(connected)
            if not connected:
                self._end_voice()
            if socket_path:
                self._socket_path = str(socket_path)

    # -- the state ------------------------------------------------------

    def _quiet_until(self, found: scope_gate.ScopeSettings) -> float:
        """When ``listening_quiet`` turns amber with no new frame: ``stale_s``
        after the last evidence the mic captures (a ``capturing`` heartbeat
        or the operator's voice), or after this cockpit armed it."""
        armed_at = self._armed_at if self._armed_at is not None else -math.inf
        return max(armed_at, self._last_capture_at) + found.stale_s

    def _state(self, found: scope_gate.ScopeSettings, now: float) -> str:
        if now - self._last_level_at < found.decay_s:
            return ACTIVE_VOICE
        if self._armed_at is None and self._bridge_state not in _LIVE:
            return MIC_OFF
        if self._bridge_state == "degraded":  # latched until a heartbeat says otherwise
            return STREAM_UNAVAILABLE
        return LISTENING_QUIET if now < self._quiet_until(found) else STREAM_UNAVAILABLE

    def view(self) -> Optional[AudioScopeView]:
        """The scope now; None when no ``audio_scope`` policy holds (said
        once by ``scope_gate``), and the cockpit shows no scope."""
        found = self._read()
        if found is None:
            return None
        with self._lock:
            now = self._clock()
            state = self._state(found, now)
            active = state == ACTIVE_VOICE
            age = None if self._last_rx_at is None else int((now - self._last_rx_at) * 1000)
            return AudioScopeView(state=state, plane=self._plane if active else "",
                                  levels=tuple(self._levels) if active else (), rx_count=self._rx_count,
                                  last_rx_age_ms=age, socket_path=self._socket_path,
                                  bridge_state=self._bridge_state)

    def frame_delay(self) -> Optional[float]:
        """Seconds until the scope changes with no new frame -- the settle
        after voice, or the turn to amber -- or None: then nothing is due,
        and the surface arms no timer."""
        found = self._read()
        if found is None:
            return None
        with self._lock:
            now = self._clock()
            state = self._state(found, now)
            if state == ACTIVE_VOICE:
                return max(0.0, self._last_level_at + found.decay_s - now)
            if state == LISTENING_QUIET:
                return max(0.0, self._quiet_until(found) - now)
            return None


_STATE_WORDS = {MIC_OFF: "mic off", STREAM_UNAVAILABLE: "stream unavailable",
                LISTENING_QUIET: "listening, quiet", ACTIVE_VOICE: "voice"}


def probe_line(view: Optional[AudioScopeView]) -> str:
    """The read-only probe, one line: the scope's state, what this cockpit
    received and when, what the supervisor last said, and the socket."""
    if view is None:
        return f"audio scope: not shown ({scope_gate.SECTION} policy not read)"
    state = _STATE_WORDS.get(view.state, view.state)
    if view.state == ACTIVE_VOICE and view.plane:
        state += f" ({view.plane})"
    last = "nothing received yet" if view.last_rx_age_ms is None else f"last {view.last_rx_age_ms} ms ago"
    bridge = f"supervisor {view.bridge_state}" if view.bridge_state else "no heartbeat yet"
    where = view.socket_path or "not connected"
    return f"audio scope: {state} · received {view.rx_count:,} · {last} · {bridge} · {where}"


_TRACKER: Optional[ScopeTracker] = None
_TRACKER_LOCK = threading.Lock()


def cockpit_tracker() -> ScopeTracker:
    """This cockpit process's tracker (one cockpit per process)."""
    global _TRACKER
    with _TRACKER_LOCK:
        if _TRACKER is None:
            _TRACKER = ScopeTracker()
        return _TRACKER


def reset_for_tests() -> None:
    global _TRACKER
    with _TRACKER_LOCK:
        _TRACKER = None


__all__ = ["HEARTBEAT", "LEVEL", "PLANES", "ScopeTracker", "cockpit_tracker", "probe_line", "reset_for_tests"]

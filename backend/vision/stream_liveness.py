"""
stream_liveness - is a capture stream alive, idle, stopped by the user, or wedged?

Answered from evidence, never from a number somebody chose:

* **What the stream says** (the ring's ``stream_state``, written by the native
  stream from ScreenCaptureKit's own delegate): stopped by the user (the
  system's stop-sharing control) or not authorised to capture -- TERMINAL,
  never answered by starting it again; stopped with an error -- recoverable;
  inactive (every window a window stream shares is closed) -- waiting for a
  window to reopen, not wedged; stopped by its owner.
* **How it has delivered** (layer 2): ScreenCaptureKit calls back on every
  frame AND, while the picture is unchanged, with idle frames (measured
  2026-11-24, macOS 26.6.2, main display at 60 fps requested: 407 callbacks in
  10 s, 132 complete and 275 idle, the largest gap between any two 39 ms).
  The LONGEST gap between two deliveries (the native writer keeps it, over
  every delivery, not only the frames a reader saw) is learned per stream
  class (``adaptive_poll.Learned``, kept in StateDirs) -- only over a stretch
  the stream was active throughout: one across the screens sleeping, waking
  or a Space change (``suspend``) is taken and discarded, not learned.
* **When it is quiet** (layer 3): a stream quiet past what it has needed
  before is ASKED -- the reader asks to be woken by its next delivery
  (``ShmFrameReader.probe``) and waits as long as the stream has ever needed
  -- and is wedged only when nothing comes. A stream that has never sent an
  idle delivery (a "silent idle" stream: a virtual display or a window may
  send nothing while unchanged) is not judged by its heartbeat at all; the
  native stream is asked whether it runs. One check runs at a time per
  stream: concurrent callers share it. A check changes nothing; only a caller
  acts on a wedged verdict.
"""
from __future__ import annotations

try:
    from backend.core import state_dirs as _sd
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs as _sd  # type: ignore[no-redef]

import asyncio
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Optional

logger = logging.getLogger(__name__)

#: States that are never answered by starting the stream again.
TERMINAL = frozenset({"user_stopped", "permission_denied"})

_REASONS = {
    "user_stopped": "the capture was stopped by the user",
    "permission_denied": "screen capture is not authorised for JARVIS (Screen Recording permission)",
    "stopped_error": "the capture stopped with an error",
    "stopped": "the capture was stopped",
    "inactive": "every window it captures is closed",
}


@dataclass(frozen=True)
class Verdict:
    alive: bool
    state: str                   # the stream's state by name
    reason: str = ""
    terminal: bool = False       # never start it again for this
    recoverable: bool = False    # starting it again may help (an error, or wedged)


def _store_path() -> Path:
    raw = (os.environ.get("JARVIS_STREAM_LIVENESS_STATE_PATH") or "").strip()
    if raw:
        return Path(raw).expanduser()
    return _sd.get().data_dir / "vision" / "stream_cadence.json"


_STORE: Any = None


def _store() -> Any:
    global _STORE
    if _STORE is None:
        from backend.core.adaptive_poll import LearnedStore
        _STORE = LearnedStore(_store_path())
    return _STORE


def reset_for_tests() -> None:
    global _STORE
    _STORE = None
    _LIVE.clear()


class StreamLiveness:
    """One stream's liveness, read from its ring (*reader*: an open
    ``shm_frame_reader.ShmFrameReader``). *stream_class* keys what is learned
    ("display:main", "display:other", "window"); *is_running* asks the native
    stream whether it runs (for a silent-idle stream)."""

    def __init__(self, reader: Any, stream_class: str, *, is_running: Optional[Callable[[], bool]] = None,
                 store: Any = None) -> None:
        self._reader = reader
        self._store = store if store is not None else _store()
        self._learned = self._store.get(stream_class)
        self._is_running = is_running
        self._prev: Optional[tuple] = None          # (heartbeat_ns, beats, frames) at the last active observation
        # (heartbeat_ns is kept for a reading's identity; the gap learned is the writer's own longest.)
        self._last_beats = 0                        # deliveries at the last observation (any state)
        self._beats_seen = 0
        self._frames_seen = 0
        self._delivered: Optional[asyncio.Event] = None
        self._inflight: Optional["asyncio.Task[Verdict]"] = None

    # -- layer 2: what it has needed -------------------------------------------------

    def suspend(self) -> None:
        """The screens slept or woke, or the Space changed: the gap across it
        is not the stream's cadence -- not learned."""
        self._prev = None

    def observe(self) -> None:
        """Read the ring now (on every wake): learn the gap between deliveries
        since the last active reading, and wake a check waiting for one."""
        state = self._reader.stream_state()
        beat, beats, frames = self._reader.heartbeat_ns(), self._reader.beat_count(), self._reader.counter()
        if beats > self._last_beats and self._delivered is not None:
            self._delivered.set()                       # it delivered since asked: alive, learned or not
        self._last_beats = beats
        longest = self._reader.take_beat_gap_max_s()      # taken always: a stretch not learned is dropped
        previous, self._prev = self._prev, ((beat, beats, frames) if state == "active" else None)
        if previous is None or state != "active":
            return
        delivered, framed = beats - previous[1], frames - previous[2]
        if delivered > 0:
            if longest > 0:
                self._learned.observe(longest)
            self._beats_seen += delivered
            self._frames_seen += max(0, framed)

    @property
    def silent_idle(self) -> bool:
        """Has every delivery seen been a frame -- no idle delivery at all? (A
        stream whose picture changed throughout reads the same: then too a
        quiet heartbeat proves nothing, and it is not judged by it.)"""
        return self._beats_seen > 0 and self._beats_seen <= self._frames_seen

    def expected_gap_s(self) -> Optional[float]:
        """The longest gap between two deliveries this stream class has
        needed (the learned bound over its longest gaps); None before anything
        is learned."""
        return self._learned.bound() if self._learned.count else None

    def save(self) -> None:
        self._store.save()

    # -- what it says, and layer 3 ----------------------------------------------------

    def _said(self, state: str) -> Optional[Verdict]:
        """A verdict the stream's own state settles, or None (active, starting)."""
        if state in TERMINAL:
            return Verdict(False, state, _REASONS[state], terminal=True)
        if state == "stopped_error":
            code = self._reader.last_error_code()
            return Verdict(False, state, f"{_REASONS[state]} ({code})" if code else _REASONS[state], recoverable=True)
        if state in ("stopped", "inactive"):
            return Verdict(False, state, _REASONS[state])
        if state not in ("active", "starting"):
            return Verdict(False, state, f"the capture is in an unknown state ({state})")
        return None

    def assess(self) -> Verdict:
        """Without waiting: what the state says, or -- active -- whether it has
        delivered within what it has needed. A quiet stream reads "quiet"
        (``alive`` False, recoverable False): ask :meth:`check` before acting."""
        state = self._reader.stream_state()
        said = self._said(state)
        if said is not None:
            return said
        if state == "starting":
            return Verdict(True, state, "the capture has not delivered yet")
        age, expected = self._reader.heartbeat_age_s(), self.expected_gap_s()
        if age is None or expected is None or age <= expected:
            return Verdict(True, state)
        if self.silent_idle:
            # It sends nothing while unchanged: its quiet proves nothing. The
            # native stream says whether it runs (no wait, no probe).
            if self._is_running is None or self._is_running():
                return Verdict(True, state, "quiet; it does not deliver while unchanged")
            return Verdict(False, state, "the capture is not running", recoverable=True)
        return Verdict(False, state, f"quiet for {age:.3f}s (it has needed at most {expected:.3f}s)")

    async def check(self) -> Verdict:
        """The stream's verdict, asking it when it is quiet. Concurrent callers
        share one check. Non-destructive: nothing is stopped or started."""
        if self._inflight is None or self._inflight.done():
            self._inflight = asyncio.ensure_future(self._check())
        return await asyncio.shield(self._inflight)

    async def _check(self) -> Verdict:
        quick = self.assess()
        if quick.alive or quick.terminal or quick.recoverable or quick.state != "active":
            return quick
        # Active and quiet past its cadence. A silent-idle stream would have
        # passed assess(); here the stream normally beats while unchanged.
        expected = self.expected_gap_s()
        if expected is None:                            # (quiet is judged against what was learned)
            return quick
        if not self._reader.probe():
            # Its writer is not in this process: no way to ask it. Not wedged by evidence.
            return Verdict(True, "active", "quiet; its writer cannot be asked from here")
        self._delivered = asyncio.Event()
        try:
            await asyncio.wait_for(self._delivered.wait(), timeout=expected)
            return Verdict(True, "active")
        except asyncio.TimeoutError:
            pass
        finally:
            self._delivered = None
        settled = self._said(self._reader.stream_state())
        if settled is not None:
            return settled
        if self._is_running is not None and self._is_running():
            # The native stream runs but has not delivered: wedged (ScreenCaptureKit
            # stopped calling back without saying so).
            return Verdict(False, "active", f"wedged: no delivery within {expected:.3f}s of being asked",
                           recoverable=True)
        return Verdict(False, "active", f"no delivery within {expected:.3f}s of being asked", recoverable=True)


# -- the live streams, by ring (for a reader that does not own the stream) --

_LIVE: Dict[bytes, StreamLiveness] = {}


def register(ring: bytes, liveness: StreamLiveness) -> None:
    _LIVE[ring] = liveness


def unregister(ring: bytes, liveness: StreamLiveness) -> None:
    if _LIVE.get(ring) is liveness:
        del _LIVE[ring]


def of(ring: bytes) -> Optional[StreamLiveness]:
    """The liveness of the stream writing *ring* in this process, or None."""
    return _LIVE.get(ring)


__all__ = ["StreamLiveness", "TERMINAL", "Verdict", "of", "register", "reset_for_tests", "unregister"]

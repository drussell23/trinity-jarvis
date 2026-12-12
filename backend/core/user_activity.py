"""user_activity -- how long since the user last did anything, from facts; or "cannot say".

Two facts are read, and the more recent wins:

* **input** -- the OS's own count of seconds since the last keyboard, mouse or
  trackpad event (``CGEventSourceSecondsSinceLastEventType``, HID system
  state, any input type). Read, never generated: no event is posted and no
  permission is needed.
* **voice** -- the voice surface (``core.voice_activity``): a turn being
  heard, run or spoken is activity now; otherwise the time since it was last
  audible.

A fact that cannot be read is absent, never "idle". With no fact at all the
answer is ``None``, and every gate that asks decides what unknown means for
it -- the dream engine's is closed, because its gate exists to keep
speculative work off a user's time (kernel audit K2: the old adapter read a
field the kernel never set and answered "idle for 9999 s", always).
"""
from __future__ import annotations

import ctypes
import ctypes.util
import sys
import threading
import time
from typing import Any, Callable, Optional

#: CGEventSourceStateID for the hardware event state.
_HID_SYSTEM_STATE = 1
#: CGEventType wildcard: every input event type.
_ANY_INPUT_EVENT = 0xFFFFFFFF

_reader: Optional[Callable[[int, int], float]] = None
_reader_lock = threading.Lock()
_reader_failed = False


def _load_reader() -> Optional[Callable[[int, int], float]]:
    """CoreGraphics' idle counter, loaded once; None where there is none."""
    global _reader, _reader_failed
    with _reader_lock:
        if _reader is None and not _reader_failed:
            try:
                path = ctypes.util.find_library("CoreGraphics")
                fn = ctypes.CDLL(path).CGEventSourceSecondsSinceLastEventType
                fn.restype, fn.argtypes = ctypes.c_double, [ctypes.c_int32, ctypes.c_uint32]
                _reader = fn
            except (OSError, AttributeError, TypeError):
                _reader_failed = True
        return _reader


def input_idle_s() -> Optional[float]:
    """Seconds since the last input event, or None when the OS cannot be asked."""
    if sys.platform != "darwin":
        return None
    reader = _load_reader()
    if reader is None:
        return None
    try:
        seconds = float(reader(_HID_SYSTEM_STATE, _ANY_INPUT_EVENT))
    except (OSError, ValueError, ctypes.ArgumentError):
        return None
    return seconds if seconds >= 0.0 else None


def voice_idle_s(now: Optional[float] = None) -> Optional[float]:
    """0.0 while a turn is heard, run or spoken; else seconds since the voice
    surface was last audible; None when it has never said anything."""
    from backend.core import voice_activity
    if voice_activity.current().state != voice_activity.IDLE:
        return 0.0
    since = voice_activity.quiet_since()
    if not since:
        return None
    return max(0.0, (time.monotonic() if now is None else now) - since)


def idle_s() -> Optional[float]:
    """Seconds since the user's last activity by any fact that can be read
    (the most recent wins), or None when no fact can be read."""
    known = [s for s in (input_idle_s(), voice_idle_s()) if s is not None]
    return min(known) if known else None


class ActivityMonitor:
    """The ``last_activity_s()`` the dream engine's idle gate reads. None: cannot say."""

    def last_activity_s(self) -> Optional[float]:
        return idle_s()


def _reset_for_tests(reader: Any = None, failed: bool = False) -> None:
    global _reader, _reader_failed
    with _reader_lock:
        _reader, _reader_failed = reader, failed

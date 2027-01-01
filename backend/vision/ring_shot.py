"""ring_shot -- a picture of a display, from its capture stream's ring, shown between two moments.

A still screen gives no new frame, so waiting for one is not enough: once the earliest moment has
come the stream is asked, once, for a picture taken now (``CaptureStream.take_now``). Whichever comes
first is taken. It is never answered from an older frame, and never by another way of capturing.

When a frame was shown is the ring's own word: its display time, and for a picture taken on request
the time between asking and the answer (``shm_frame_reader.last_info``).
"""
from __future__ import annotations

import time
from typing import Any, Callable, Optional

from backend.vision.capture_bracket import Shot, Take
from backend.vision.capture_geometry import CaptureGeometry

_NS = 1_000_000_000

#: The place of a picture of this many pixels (width, height).
PlaceOf = Callable[[int, int], CaptureGeometry]


def _newest(reader: Any, not_before: int, place: PlaceOf) -> Optional[Shot]:
    pixels, _counter = reader.read_current(rgb=True)
    if pixels is None:
        return None
    shown, came = int(reader.last_info["display_time_ns"]), int(reader.last_info["capture_ns"])
    if shown < not_before:                              # 0, a time that was not said, among them
        return None
    height, width = pixels.shape[:2]
    return Shot(pixels, shown, max(shown, came), place(width, height))


def taker(reader: Any, ask: Callable[[], None], place: PlaceOf, *, pause_s: float,
          clock: Callable[[], int] = time.monotonic_ns, pause: Callable[[float], None] = time.sleep) -> Take:
    """How ``capture_bracket`` takes one picture. *reader*: an open ``ShmFrameReader`` of the stream's
    ring; *ask*: puts a picture taken now in it. Blocking."""

    def take(not_before: int, until: int) -> Optional[Shot]:
        seen, asked = reader.counter(), False           # what is there now is older than not_before
        while True:
            counter = reader.counter()
            if counter != seen:
                seen, shot = counter, _newest(reader, not_before, place)
                if shot is not None:
                    return shot
            now = clock()
            if now >= until:
                return None
            if not asked and now >= not_before:
                asked = True
                ask()
            pause(min(pause_s, (until - now) / _NS))
    return take


__all__ = ["PlaceOf", "taker"]

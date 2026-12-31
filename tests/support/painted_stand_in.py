"""Pictures as the one way out hands them over, for tests of what comes after it.

``backend/vision/outgoing_picture.py`` paints a picture, encodes it and writes its bytes down; the
screen gate refuses any other. Tests of the gate, the exits and the senders start from a picture that
passed through there: these say so, with no screen and no worker.
"""
from __future__ import annotations

from typing import Any, Optional, Sequence

from backend.core import painted_pictures
from backend.core.egress_verdict import CLEAN, Verdict
from backend.vision import outgoing_picture
from backend.vision.capture_geometry import CaptureGeometry


def recorded(data: Any) -> Any:
    """*data*, written down as painted; handed back."""
    painted_pictures.record(data)
    return data


def painted(pixels: Any, place: Optional[CaptureGeometry] = None, boxes: Sequence[Any] = (),
            secrets: Verdict = CLEAN) -> outgoing_picture.Painted:
    """*pixels*, nothing in them private. *place*: a display at the origin, one pixel to a point."""
    height, width = pixels.shape[:2]
    where = place or CaptureGeometry(1, (0.0, 0.0), (float(width), float(height)), (width, height))
    return outgoing_picture.Painted(pixels, where, tuple(boxes), secrets)


async def of(stream: Any) -> outgoing_picture.Painted:
    """``outgoing_picture.of``: the stream's latest frame, painted."""
    if stream is None or stream.latest_frame is None:
        raise outgoing_picture.NoPicture("stream_unreadable")
    return painted(stream.latest_frame.data)

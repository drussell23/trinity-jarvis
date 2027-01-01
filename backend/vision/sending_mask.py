"""sending_mask -- what of the screen is painted out before a picture of it may leave this Mac.

JARVIS sees the whole desktop; it may not SEND all of it (operator rule W2(a), 2026-12-29: banking,
sign-in, mail and password managers stay home). This is the one place that turns "these windows are
on the screen" into "these pixels are gone" (sight spec 13.4), for a whole screen, a crop or a
thumbnail alike.

* **Unknown is not sendable.** A window is painted out unless its verdict is CONFIRMED_CLEAN.
* **Full size first.** The picture given is the one captured, before any scaling: shrinking blends
  a protected pixel into its neighbours, where no paint reaches it.
* **Covered parts.** A protected window's part is left alone only where a window in front of it is
  KNOWN to be opaque. Any doubt, it is painted.
* **Outward.** A fraction of a pixel is painted, never left (``CaptureGeometry.to_pixels``).
* **Bracketed elsewhere.** That the windows are the ones the picture shows is ``capture_bracket``'s
  to prove; what is given here is what it proved.

It decides nothing about who may be sent and reads nothing: it is given the windows. Its errors
name no window.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, List, Sequence, Tuple

from backend.core.egress_verdict import CLEAN, Verdict, unknown
from backend.vision.capture_geometry import Box, CaptureGeometry, Rect

#: What stands where a protected window was.
PAINT = 0


class NotMasked(RuntimeError):
    """The picture cannot be masked exactly, so there is none to send."""


@dataclass(frozen=True)
class Window:
    """One window on the screen. Said nowhere, it may not be sent and may be seen through."""

    window_id: int
    frame: Rect                                   # global points
    verdict: Verdict = unknown("not_judged")
    covers: Verdict = unknown("opacity_unread")   # clean: nothing behind it shows through, anywhere in its frame


def _less(rect: Rect, cover: Rect) -> List[Rect]:
    """*rect* without the part under *cover*: up to four pieces that do not overlap."""
    x, y, w, h = rect
    left, top = max(x, cover[0]), max(y, cover[1])
    right, bottom = min(x + w, cover[0] + cover[2]), min(y + h, cover[1] + cover[3])
    if right <= left or bottom <= top:
        return [rect]
    pieces = [(x, y, w, top - y), (x, bottom, w, y + h - bottom),
              (x, top, left - x, bottom - top), (right, top, x + w - right, bottom - top)]
    return [piece for piece in pieces if piece[2] > 0 and piece[3] > 0]


def _checked(windows: Sequence[Window]) -> None:
    for window in windows:
        if len(window.frame) != 4 or not all(math.isfinite(v) for v in window.frame) \
                or window.frame[2] < 0 or window.frame[3] < 0:
            raise NotMasked("a window's place on the screen cannot be told")


def protected_parts(windows: Sequence[Window]) -> List[Rect]:
    """Every part of the screen (points) that shows, or may show, a window that may not be sent.
    *windows*: all that are on the screen, front to back."""
    _checked(windows)
    parts: List[Rect] = []
    for depth, window in enumerate(windows):
        if window.verdict == CLEAN:
            continue
        shows = [window.frame]
        for front in windows[:depth]:
            if front.covers == CLEAN:
                shows = [piece for part in shows for piece in _less(part, front.frame)]
        parts.extend(shows)
    return parts


def boxes(windows: Sequence[Window], place: CaptureGeometry) -> List[Box]:
    """The pixels of the picture at *place* to paint."""
    found = [place.to_pixels(part) for part in protected_parts(windows)]
    return [box for box in found if box is not None]


def masked(picture: Any, windows: Sequence[Window], place: CaptureGeometry) -> Tuple[Any, List[Box]]:
    """A copy of *picture* (rows x columns x channels, as captured) with every protected part
    painted solid, and what was painted. *place* must describe this very picture."""
    if tuple(picture.shape[:2]) != (place.pixels[1], place.pixels[0]):
        raise NotMasked("the picture is not the size its place says: it was scaled, or is another one")
    where, out = boxes(windows, place), picture.copy()
    painted(out, where)
    return out, where


def painted(picture: Any, where: Sequence[Box]) -> None:
    """Paint *where* solid, in *picture* itself."""
    for left, top, right, bottom in where:
        picture[top:bottom, left:right] = PAINT


__all__ = ["NotMasked", "PAINT", "Window", "boxes", "masked", "painted", "protected_parts"]

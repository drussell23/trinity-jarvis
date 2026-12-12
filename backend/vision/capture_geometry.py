"""Where a picture of the screen is: the one record of a capture's place.

A picture sent to a model is a grid of pixels; what JARVIS knows about the
screen -- a window's frame, a field's frame, a point to click -- is in global
logical points. Every capture that may leave the Mac carries a
:class:`CaptureGeometry`, fixed when it was taken, and the ONE projection
from points to its pixels is :meth:`CaptureGeometry.to_pixels`: the
secret-field mask (``capture_mask``) is drawn with it, so it covers the
field where the picture shows it, at the picture's own scale.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional, Sequence, Tuple

Rect = Tuple[float, float, float, float]          # x, y, width, height (points)
Box = Tuple[int, int, int, int]                   # left, top, right, bottom (pixels, exclusive)


@dataclass(frozen=True)
class CaptureGeometry:
    """One capture: which display, where it is in global points, how many
    pixels the picture has, and (when it is one window's) which window."""

    display_id: int
    origin: Tuple[float, float]                   # the picture's top-left, global points
    size: Tuple[float, float]                     # what it covers, points
    pixels: Tuple[int, int]                       # the picture as sent
    window_id: Optional[int] = None

    @property
    def pixels_per_point(self) -> Tuple[float, float]:
        return (self.pixels[0] / self.size[0], self.pixels[1] / self.size[1])

    def to_pixels(self, rect: Sequence[float], pad_points: float = 0.0) -> Optional[Box]:
        """*rect* (global points) as the picture's pixels, grown by
        *pad_points* on every side and clipped to the picture -- outward, so
        a fraction of a pixel is covered, never left out. None when none of
        it is in the picture."""
        x, y, w, h = (float(v) for v in rect)
        sx, sy = self.pixels_per_point
        left = math.floor((x - pad_points - self.origin[0]) * sx)
        top = math.floor((y - pad_points - self.origin[1]) * sy)
        right = math.ceil((x + w + pad_points - self.origin[0]) * sx)
        bottom = math.ceil((y + h + pad_points - self.origin[1]) * sy)
        left, top = max(0, left), max(0, top)
        right, bottom = min(self.pixels[0], right), min(self.pixels[1], bottom)
        return (left, top, right, bottom) if right > left and bottom > top else None


def union(rects: Sequence[Sequence[float]]) -> Optional[Rect]:
    """The smallest rect holding every one of *rects* (points), or None."""
    held = [tuple(float(v) for v in r) for r in rects if r is not None and len(r) == 4]
    if not held:
        return None
    left = min(r[0] for r in held)
    top = min(r[1] for r in held)
    right = max(r[0] + r[2] for r in held)
    bottom = max(r[1] + r[3] for r in held)
    return (left, top, right - left, bottom - top)


__all__ = ["Box", "CaptureGeometry", "Rect", "union"]

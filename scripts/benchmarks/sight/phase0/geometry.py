"""geometry -- one rectangle in every space a captured frame passes through. Pure arithmetic.

    points   global logical points, origin top-left (what Accessibility says a window's frame is)
    buffer   the pixels of the buffer the capture source delivered (where it says what changed)
    ring     the pixels of the frame the ring holds (the buffer, reduced by a whole factor or not)
    unit     the recogniser's boxes: fractions of the frame, origin BOTTOM-left

A box is ``(x, y, w, h)`` in its space. A :class:`Capture` is what ties the
spaces together for one window at one moment. Nothing here rounds: a caller
that needs whole pixels rounds outward itself, and says so.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

Box = Tuple[float, float, float, float]
Point = Tuple[float, float]
CORNERS = ("top_left", "top_right", "bottom_left", "bottom_right")


@dataclass(frozen=True)
class Capture:
    """One window, captured: where it is on the desktop and how many pixels hold it."""

    origin_pt: Point                 # the window's top-left, global points
    size_pt: Point                   # the window's size, points
    buffer_px: Tuple[int, int]       # the delivered buffer
    ring_px: Tuple[int, int]         # the ring's frame

    @property
    def per_point(self) -> Point:
        """Ring pixels per point, each way."""
        return self.ring_px[0] / self.size_pt[0], self.ring_px[1] / self.size_pt[1]

    @property
    def reduction(self) -> Point:
        """Buffer pixels per ring pixel, each way (1: the buffer is the ring's frame)."""
        return self.buffer_px[0] / self.ring_px[0], self.buffer_px[1] / self.ring_px[1]


def scaled(box: Box, sx: float, sy: float) -> Box:
    return box[0] * sx, box[1] * sy, box[2] * sx, box[3] * sy


def points_to_ring(capture: Capture, box: Box) -> Box:
    sx, sy = capture.per_point
    return scaled((box[0] - capture.origin_pt[0], box[1] - capture.origin_pt[1], box[2], box[3]), sx, sy)


def ring_to_points(capture: Capture, box: Box) -> Box:
    sx, sy = capture.per_point
    x, y, w, h = scaled(box, 1 / sx, 1 / sy)
    return x + capture.origin_pt[0], y + capture.origin_pt[1], w, h


def buffer_to_ring(capture: Capture, box: Box) -> Box:
    rx, ry = capture.reduction
    return scaled(box, 1 / rx, 1 / ry)


def ring_to_buffer(capture: Capture, box: Box) -> Box:
    return scaled(box, *capture.reduction)


def ring_to_unit(capture: Capture, box: Box) -> Box:
    """The recogniser's box for a ring box: fractions, measured from the BOTTOM-left."""
    width, height = capture.ring_px
    return box[0] / width, 1.0 - (box[1] + box[3]) / height, box[2] / width, box[3] / height


def unit_to_ring(capture: Capture, box: Box) -> Box:
    width, height = capture.ring_px
    return box[0] * width, (1.0 - box[1] - box[3]) * height, box[2] * width, box[3] * height


def corners(box: Box) -> Dict[str, Point]:
    x, y, w, h = box
    return dict(zip(CORNERS, ((x, y), (x + w, y), (x, y + h), (x + w, y + h))))


def corner_errors(expected: Box, found: Box) -> Dict[str, float]:
    """Per corner, how far *found* is from *expected* (the larger of its x and y distances),
    and the largest of the four (``max``)."""
    want, got = corners(expected), corners(found)
    out = {name: max(abs(got[name][0] - want[name][0]), abs(got[name][1] - want[name][1])) for name in CORNERS}
    return {**out, "max": max(out.values())}


def round_trip(capture: Capture, box_pt: Box) -> Box:
    """*box_pt* taken through every space and back: points -> ring -> buffer -> ring -> unit -> ring -> points."""
    ring = buffer_to_ring(capture, ring_to_buffer(capture, points_to_ring(capture, box_pt)))
    return ring_to_points(capture, unit_to_ring(capture, ring_to_unit(capture, ring)))


def union(boxes: Sequence[Box]) -> Optional[Box]:
    if not boxes:
        return None
    left, top = min(b[0] for b in boxes), min(b[1] for b in boxes)
    return left, top, max(b[0] + b[2] for b in boxes) - left, max(b[1] + b[3] for b in boxes) - top


def _overlap(one: Box, other: Box) -> float:
    wide = min(one[0] + one[2], other[0] + other[2]) - max(one[0], other[0])
    tall = min(one[1] + one[3], other[1] + other[3]) - max(one[1], other[1])
    return max(0.0, wide) * max(0.0, tall)


def covered(truth: Box, said: Sequence[Box]) -> float:
    """The fraction of *truth*'s area inside the box that holds every one of *said* (0: none said)."""
    around, area = union(said), truth[2] * truth[3]
    return _overlap(truth, around) / area if around is not None and area > 0 else 0.0


def beyond(said: Sequence[Box], size: Tuple[float, float]) -> float:
    """How far past a frame of *size* the furthest of *said* reaches (0: all of them are inside it)."""
    return max([0.0] + [max(b[0] + b[2] - size[0], b[1] + b[3] - size[1], -b[0], -b[1]) for b in said])


def agreeing_factor(truth: Box, said: Sequence[Box], size: Tuple[float, float],
                    factors: Iterable[float]) -> Dict[str, float]:
    """Which of *factors*, applied to *said*, makes it agree with *truth*: the one that covers
    the most of it and then reaches the least past the frame. 1 says the units already agree."""
    tried, scored = list(factors), []
    for factor in tried:
        boxes = [scaled(box, factor, factor) for box in said]
        scored.append((covered(truth, boxes), -beyond(boxes, size), -abs(factor - 1.0)))
    best = max(range(len(scored)), key=scored.__getitem__)
    return {"factor": tried[best], "covered": round(scored[best][0], 4), "beyond_px": round(-scored[best][1], 2)}


__all__ = ["Box", "CORNERS", "Capture", "agreeing_factor", "beyond", "buffer_to_ring", "corner_errors", "corners",
           "covered", "points_to_ring", "ring_to_buffer", "ring_to_points", "ring_to_unit", "round_trip", "scaled",
           "union", "unit_to_ring"]

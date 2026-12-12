"""
ghost_geometry - where JARVIS's own virtual display is, read live, and points kept on it.

JARVIS works out of the user's sight on its ghost display ("JARVIS GHOST",
``system.phantom_hardware_manager``). Anything it points at there -- a click,
a window it places, a pixel in a capture -- must land on THAT display and
nowhere else: a point that leaks onto the user's screen acts on their work.

Nothing here is a constant. The ghost display's CGDirectDisplayID, frame,
visible frame and backing scale come from :mod:`backend.core.desktop_truth`
(the desktop watcher's NSScreen reading joined with yabai), rebuilt after
every display reconfiguration the watcher reports. A capture pixel maps to a
screen point by the capture's OWN size against the display's frame -- not by
an assumed scale -- so a frame downsampled, captured at a different backing
scale, or taken after a mode change still maps exactly.

Out of bounds is an ERROR (:class:`OutsideGhost`), never clamped: a point
outside the ghost display means the coordinates are wrong, and acting at the
nearest edge instead would act somewhere nobody chose.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Tuple

Point = Tuple[float, float]


class OutsideGhost(ValueError):
    """A point that is not on the ghost display (or not in the capture it was read from)."""


@dataclass(frozen=True)
class GhostGeometry:
    display_id: int
    name: str
    frame: Tuple[int, int, int, int]          # global points, top-left origin
    visible: Tuple[int, int, int, int]        # the part not under a menu bar / Dock
    scale: Optional[float]                    # pixels per point, as rendered (None: not reported)

    @property
    def size(self) -> Tuple[int, int]:
        return self.frame[2], self.frame[3]

    def contains(self, x: float, y: float) -> bool:
        fx, fy, fw, fh = self.frame
        return fx <= x < fx + fw and fy <= y < fy + fh

    def require_inside(self, x: float, y: float) -> Point:
        """(x, y) itself, a GLOBAL point -- or OutsideGhost."""
        if not self.contains(x, y):
            raise OutsideGhost(f"({x:.1f}, {y:.1f}) is not on {self.name} (frame {self.frame})")
        return float(x), float(y)

    def to_global(self, local_x: float, local_y: float) -> Point:
        """A point given relative to the ghost display's top-left corner, as a
        global point -- or OutsideGhost."""
        fx, fy, fw, fh = self.frame
        if not (0 <= local_x < fw and 0 <= local_y < fh):
            raise OutsideGhost(f"local ({local_x:.1f}, {local_y:.1f}) is outside {self.name}'s {fw}x{fh}")
        return self.require_inside(fx + local_x, fy + local_y)

    def from_capture(self, px: float, py: float, image_width: int, image_height: int) -> Point:
        """A pixel of a capture of the WHOLE ghost display, as a global point:
        scaled by the capture's own size against the display's frame (never an
        assumed backing scale). OutsideGhost for a pixel outside the image."""
        if image_width <= 0 or image_height <= 0:
            raise OutsideGhost(f"a {image_width}x{image_height} capture has no pixels")
        if not (0 <= px < image_width and 0 <= py < image_height):
            raise OutsideGhost(f"pixel ({px:.1f}, {py:.1f}) is outside the {image_width}x{image_height} capture")
        fw, fh = self.size
        return self.to_global(px * fw / image_width, py * fh / image_height)


def box_in_capture(geometry: GhostGeometry, box: Tuple[float, float, float, float], image_width: int,
                   image_height: int) -> Tuple[int, int, int, int]:
    """A global box [x, y, w, h] as pixel bounds (left, top, right, bottom) of
    a capture of the WHOLE ghost display -- the inverse of
    :meth:`GhostGeometry.from_capture`, by the capture's own size; the part of
    the box on the display. OutsideGhost when none of it is."""
    fx, fy, fw, fh = geometry.frame
    x, y, w, h = box
    left, top = max(x, fx), max(y, fy)
    right, bottom = min(x + w, fx + fw), min(y + h, fy + fh)
    if right <= left or bottom <= top or image_width <= 0 or image_height <= 0:
        raise OutsideGhost(f"the box {tuple(box)} is not on {geometry.name} (frame {geometry.frame})")
    sx, sy = image_width / fw, image_height / fh
    return (int((left - fx) * sx), int((top - fy) * sy), int(round((right - fx) * sx)), int(round((bottom - fy) * sy)))


def from_truth(truth) -> Optional[GhostGeometry]:
    """The ghost display's geometry from a :class:`desktop_truth.DesktopTruth`,
    or None when there is no ghost display (or its frame is not known)."""
    if truth is None:
        return None
    ghost = truth.ghost()
    if ghost is None or ghost.id is None or not ghost.frame:
        return None
    return GhostGeometry(display_id=int(ghost.id), name=ghost.name, frame=tuple(ghost.frame),
                         visible=tuple(ghost.visible or ghost.frame), scale=ghost.scale)


async def current(timeout: Optional[float] = None) -> Optional[GhostGeometry]:
    """The ghost display as it is now (bounded), or None. NEVER raises."""
    from backend.core.desktop_truth import bounded_truth
    return from_truth(await bounded_truth(timeout))


__all__ = ["GhostGeometry", "OutsideGhost", "box_in_capture", "current", "from_truth"]

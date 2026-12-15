"""change_notice -- which parts of a frame changed, from the capture source's own word.

Before: every changed frame was copied out of the ring and then judged by an
8x8 dHash of the WHOLE frame plus its mean luminance. A typed character or a
scrolled line moves neither, so the gate dropped them: typing, 32 of 34
changed frames dropped and 31 of 32 steps never reached a subscriber, while
the ring's dirty regions were right 38 of 38 (2026-12-11 measurements).

Now a frame is judged by the regions the capture source says it changed
(``FrameChange.dirty``, read without a pixel copied), each checked against
the last frame kept, only where it changed:

1. **Regions.** Each changed commit's dirty rectangles, in the ring's pixels.
   A commit that did not say where it changed, said too many, or a reader
   that lapped the ring: the whole frame is the region.
2. **Clustering bounded by waste.** Two regions merge only while the box
   around both is mostly changed pixels (``max_waste``: the share of the box
   neither covers). Two edits in opposite corners never become one
   whole-screen crop.
3. **Line-snapped context.** Each region grows by ``context_lines`` lines of
   ``line_height_pt`` above and below, its height a whole number of lines,
   and ``context_pad_pt`` either side -- in the frame's own pixels per point --
   then regions that now overlap are clustered again.
4. **Noise.** A region whose every pixel is within ``noise_levels`` of the
   last frame kept is the source's noise (a settled window is re-delivered
   about a second later, off by 1 or 2 levels), not a change.
5. **Caret.** A small region (at most ``caret_max_pt2``) whose picture is the
   one it had two notices ago, and not the last one, is blinking: a caret.

A frame is kept when any region survives; its regions go with it (what a
reader crops, bug 5). Bounds: ``vision_loop.notice`` in the policy, all or
nothing -- a notice never guesses them.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import numpy as np

SECTION = "vision_loop"

#: (left, top, right, bottom) in the frame's pixels, right and bottom exclusive.
Box = Tuple[int, int, int, int]


@dataclass(frozen=True)
class Settings:
    max_waste: float
    context_lines: int
    line_height_pt: float
    context_pad_pt: float
    noise_levels: int
    caret_max_pt2: float
    caret_memory: int


_NUMBERS = ("max_waste", "line_height_pt", "context_pad_pt", "caret_max_pt2")
_COUNTS = ("context_lines", "noise_levels", "caret_memory")


def settings(raw: Optional[Mapping[str, Any]] = None) -> Settings:
    """``vision_loop.notice``; ``ValueError`` naming what is missing or unusable."""
    if raw is None:
        from backend.core import policy_file
        raw = (policy_file.section(SECTION) or {}).get("notice") or {}
    given: Mapping[str, Any] = raw
    try:
        found: Dict[str, Any] = {k: float(given[k]) for k in _NUMBERS}
        found.update({k: int(given[k]) for k in _COUNTS})
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"{SECTION}.notice needs {', '.join(_NUMBERS + _COUNTS)}: {exc}") from None
    if not 0.0 <= found["max_waste"] < 1.0 or found["line_height_pt"] <= 0 or found["caret_memory"] < 1:
        raise ValueError(f"{SECTION}.notice: 0 <= max_waste < 1, line_height_pt > 0, caret_memory >= 1")
    if min(found["context_lines"], found["noise_levels"], found["context_pad_pt"], found["caret_max_pt2"]) < 0:
        raise ValueError(f"{SECTION}.notice: no value may be negative")
    return Settings(**found)


@dataclass(frozen=True)
class Notice:
    """What changed in one frame: its regions (none: nothing did); *whole*: the source did not say
    where; *scale*: the frame's pixels per point (the last the source said; None: no source has said,
    and the frame's own word stands)."""
    regions: Tuple[Box, ...]
    whole: bool = False
    scale: Optional[float] = None

    @property
    def kept(self) -> bool:
        return bool(self.regions)


# -- boxes -------------------------------------------------------------------------------------------

def area(box: Box) -> int:
    return max(0, box[2] - box[0]) * max(0, box[3] - box[1])


def union(a: Box, b: Box) -> Box:
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def overlap(a: Box, b: Box) -> int:
    return area((max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])))


def waste(a: Box, b: Box) -> float:
    """The share of the box around *a* and *b* that neither covers."""
    around = area(union(a, b))
    if around <= 0:
        return 0.0
    return (around - (area(a) + area(b) - overlap(a, b))) / around


def cluster(boxes: Iterable[Box], max_waste: float) -> List[Box]:
    """Merge boxes pairwise while the merged box wastes at most *max_waste* of itself."""
    found = [b for b in boxes if area(b) > 0]
    merged = True
    while merged:
        merged = False
        for i in range(len(found)):
            for j in range(i + 1, len(found)):
                if waste(found[i], found[j]) <= max_waste:
                    found[i] = union(found[i], found.pop(j))
                    merged = True
                    break
            if merged:
                break
    return sorted(found)


def clip(box: Box, size: Tuple[int, int]) -> Box:
    return (max(0, box[0]), max(0, box[1]), min(size[0], box[2]), min(size[1], box[3]))


def pad(box: Box, line_px: float, lines: int, side_px: float, size: Tuple[int, int]) -> Box:
    """*box* with *lines* lines of *line_px* above and below, its height a whole number of lines,
    and *side_px* either side -- within the frame (*size*: width, height)."""
    top = box[1] - lines * line_px
    height = box[3] + lines * line_px - top
    whole = max(1, -(-height // line_px)) * line_px
    grown = (int(box[0] - side_px), int(top), int(-(-(box[2] + side_px) // 1)), int(-(-(top + whole) // 1)))
    return clip(grown, size)


# -- where the source said it changed ----------------------------------------------------------------

def ring_boxes(change: Any, size: Tuple[int, int]) -> List[Box]:
    """A commit's dirty rectangles (said in the delivered buffer's pixels) in the ring's pixels."""
    source = change.source_size if all(change.source_size) else size
    sx, sy = size[0] / source[0], size[1] / source[1]
    return [clip((int(x * sx), int(y * sy), int(-(-((x + w) * sx) // 1)), int(-(-((y + h) * sy) // 1))), size)
            for x, y, w, h in change.dirty]


def pixels_per_point(change: Any, size: Tuple[int, int]) -> Optional[float]:
    """The ring's pixels per point for a commit: its backing scale (ScreenCaptureKit's, said with
    each delivery), at the ring's size of its buffer. None when the delivery did not say it."""
    if not change.scale_factor or change.scale_factor <= 0:
        return None
    source = change.source_size if all(change.source_size) else size
    return float(change.scale_factor) * size[0] / source[0]


def said(changes: Any, size: Tuple[int, int]) -> Tuple[List[Box], bool, Optional[float]]:
    """The regions *changes* (``FrameChanges``; None: the source cannot say) changed, whether that is
    the whole frame, and the ring's pixels per point (None when no commit said it)."""
    whole = [(0, 0, size[0], size[1])]
    if changes is None:
        return whole, True, None
    changed = [c for c in changes.changes if c.changed]
    stated = [s for s in (pixels_per_point(c, size) for c in changed) if s is not None]
    scale = stated[-1] if stated else None      # the newest delivery that said: a window moved to another screen
    if changes.lapped or any(not c.localized for c in changed):
        return whole, True, scale
    return [b for c in changed for b in ring_boxes(c, size)], False, scale


# -- what is real ------------------------------------------------------------------------------------

def within_noise(frame: np.ndarray, before: Optional[np.ndarray], box: Box, levels: int) -> bool:
    """Whether every pixel of *box* is within *levels* of *before* (no earlier frame, or another size:
    not noise)."""
    if before is None or before.shape != frame.shape:
        return False
    now, then = frame[box[1]:box[3], box[0]:box[2]], before[box[1]:box[3], box[0]:box[2]]
    if now.size == 0:
        return True
    return int(np.max(np.abs(now.astype(np.int16) - then.astype(np.int16)))) <= levels


class CaretFilter:
    """Two states of one small place, alternating: a caret blinking. Each place keeps the hash of its
    last two pictures; places not seen for the longest are forgotten past *memory*."""

    def __init__(self, memory: int) -> None:
        self._memory = memory
        self._seen: "OrderedDict[Box, Tuple[Optional[int], Optional[int]]]" = OrderedDict()

    def blinks(self, box: Box, picture: np.ndarray) -> bool:
        now = hash(np.ascontiguousarray(picture).tobytes())
        before_last, last = self._seen.pop(box, (None, None))
        self._seen[box] = (last, now)
        while len(self._seen) > self._memory:
            self._seen.popitem(last=False)
        return before_last is not None and now == before_last and now != last


class ChangeNotice:
    """One stream's notice: what each frame changed, against the last frame it kept."""

    def __init__(self, bounds: Optional[Settings] = None) -> None:
        self._s = bounds if bounds is not None else settings()
        self._kept: Optional[np.ndarray] = None
        self._scale: Optional[float] = None       # pixels per point, once a source has said
        self._caret = CaretFilter(self._s.caret_memory)

    def notice(self, frame: np.ndarray, changes: Any = None, own_scale: float = 1.0) -> Notice:
        """What *frame* changed: the regions *changes* names (None: the source cannot say -- all of it),
        clustered, padded to whole lines, less noise and a blinking caret. Measured at the last scale
        the source said, else at *own_scale* (the frame's own word: a source with no ring)."""
        size = (int(frame.shape[1]), int(frame.shape[0]))
        boxes, whole, stated = said(changes, size)
        if stated is not None:
            self._scale = stated                  # a commit that does not say keeps the last one said
        scale = self._scale if self._scale is not None else float(own_scale or 1.0)
        regions = self._shaped(boxes, scale, size)
        real = tuple(box for box in regions if self._real(frame, box, scale))
        if real:
            self._kept = frame
        return Notice(real, whole=whole, scale=self._scale)

    def _shaped(self, boxes: Sequence[Box], scale: float, size: Tuple[int, int]) -> List[Box]:
        s = self._s
        padded = [pad(b, s.line_height_pt * scale, s.context_lines, s.context_pad_pt * scale, size)
                  for b in cluster(boxes, s.max_waste)]
        return cluster(padded, s.max_waste)

    def _real(self, frame: np.ndarray, box: Box, scale: float) -> bool:
        # A small place's picture is told to the caret filter every time it is seen, noise or not:
        # a caret's two states alternate whether or not the last frame kept shows one of them.
        small = area(box) <= self._s.caret_max_pt2 * scale * scale
        blinking = small and self._caret.blinks(box, frame[box[1]:box[3], box[0]:box[2]])
        return not blinking and not within_noise(frame, self._kept, box, self._s.noise_levels)

    def reset(self) -> None:
        """Forget the last frame kept (the next frame is new throughout)."""
        self._kept = None


__all__ = ["Box", "CaretFilter", "ChangeNotice", "Notice", "SECTION", "Settings", "area", "clip", "cluster",
           "overlap", "pad", "pixels_per_point", "ring_boxes", "said", "settings", "union", "waste",
           "within_noise"]

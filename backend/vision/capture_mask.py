"""A picture of the screen, with every field this turn typed a secret into
masked out of it -- or, when that cannot be done exactly, not cleared to
leave at all.

The rule (secret_vault.frames_leave_unmasked): a field that shows a secret
shows it in pixels, past every redaction of text. A picture may leave the
Mac only when it was CLEARED: taken while no field was tainted, or taken
with each tainted field masked where the picture shows it.

Exact masking, never a guess:

1. Each tainted field (``tainted_fields``: this turn's or an earlier one's
   -- the digits outlive the turn) has its live frame read
   (``cursor_free.pinned``: the worker kept the field when the secret was
   typed) just BEFORE the capture and just AFTER it, so a field that moved while the picture was taken is
   covered where it was and where it went: the union of the two.
2. The union, grown by the policy's padding, is projected into the
   picture's pixels by its :class:`CaptureGeometry` -- the one projection --
   and painted out by the one place that makes a picture fit to send
   (``outgoing_picture``), at the size it was captured.
3. Any doubt is a refusal: a field whose place cannot be read, or one typed
   into while the picture was taken. That picture is not cleared (it stays on
   the Mac: the loop may still judge progress with it), and it is not written
   to disk either.

A field the worker says is GONE is no longer on the screen: nothing of it to
mask. One outside the picture: nothing to mask either.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from backend.vision.capture_geometry import Box, CaptureGeometry, union

logger = logging.getLogger(__name__)


def padding_points() -> float:
    """``vision_loop.capture_mask.padding_pt`` from the policy. Raises when
    missing: no padding is not a default to fall back on."""
    from backend.core import policy_file

    # The policy file parsed once per change (policy_file), never per call.
    section = policy_file.section("vision_loop")
    value = (section.get("capture_mask") or {}).get("padding_pt")
    if value is None or float(value) < 0:
        raise ValueError("vision_loop.capture_mask.padding_pt is not in the policy")
    return float(value)


def plan(before: Sequence[Mapping[str, Any]], after: Sequence[Mapping[str, Any]],
         geometry: Optional[CaptureGeometry], pad_points: float) -> Optional[List[Box]]:
    """The pixel boxes to paint out of a picture: one per tainted field still
    there and in the picture (the union of where it was before and after the
    capture). None when any of it cannot be told -- the picture is then not
    cleared."""
    if geometry is None or len(before) != len(after):
        return None
    boxes: List[Box] = []
    for seen in zip(before, after):
        rects = []
        for reading in seen:
            if reading.get("ok") and reading.get("frame") and len(reading["frame"]) == 4:
                rects.append(reading["frame"])
            elif reading.get("gone"):
                continue
            else:
                return None                   # there, but where cannot be told
        where = union(rects)
        if where is None:
            continue                          # gone before and after: not on the screen
        box = geometry.to_pixels(where, pad_points)
        if box is not None:
            boxes.append(box)
    return boxes


#: The reading for a field that could not be kept when its secret was typed:
#: where it is can never be told, so no picture is cleared while it lasts.
_UNLOCATED = {"ok": False, "error": "the field was not kept when the secret was typed"}


async def _read_all(fields: Sequence[Any]) -> List[Dict[str, Any]]:
    from backend.core import cursor_free
    return [await cursor_free.pinned(field.pin) if field.pin else dict(_UNLOCATED) for field in fields]


@dataclass(frozen=True)
class Before:
    """The fields a secret was typed into, and where each was before the picture was taken."""
    fields: Tuple[Any, ...]
    readings: Tuple[Mapping[str, Any], ...]


async def before() -> Before:
    from backend.core import tainted_fields
    fields = tuple(tainted_fields.active())
    return Before(fields, tuple(await _read_all(fields)))


async def after(seen: Before, place: CaptureGeometry) -> Optional[List[Box]]:
    """What to paint out of the picture at *place*, taken since :func:`before`: every such field,
    where it was and where it is. None when any of them cannot be told: the picture is not cleared."""
    from backend.core import tainted_fields

    if any(field not in seen.fields for field in tainted_fields.active()):
        return None                                      # typed into while the picture was taken
    if not seen.fields:
        return []
    readings = await _read_all(seen.fields)
    for field, reading in zip(seen.fields, readings):
        tainted_fields.observed(field, reading)          # gone or emptied: released; still there: renewed
    try:
        boxes = plan(seen.readings, readings, place, padding_points())
    except (OSError, ValueError) as exc:
        logger.warning("[CaptureMask] no padding in the policy (%s): the picture is not cleared", exc)
        return None
    if boxes is None:
        logger.info("[CaptureMask] a tainted field's place could not be told: the picture is not cleared")
    return boxes


__all__ = ["Before", "after", "before", "padding_points", "plan"]

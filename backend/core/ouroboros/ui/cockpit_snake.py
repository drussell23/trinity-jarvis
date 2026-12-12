"""The five-sense snake on the input frame's top rule (cockpit spec §3, §15
feature 1, §17 L3; slice 3).

The snake is drawn from semantic state only -- how loaded O+V is, which
senses just reported, whether something needs the operator -- never from
wall-clock ticks of its own:

* its body is one segment per declared sense (``segments``, set from the
  sense registry); a segment is lit while its sense's bit is set in ``senses``;
* it moves only while O+V works. Its speed follows ``load``;
* when something needs the operator it stops, and the ball turns amber;
* idle, or under reduced motion, it rests still: :func:`frame_delay` is
  None, so the surface arms no timer and draws no frame (zero idle CPU).

Pure: the caller passes the time and the settings.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from backend.core.ouroboros.ui.cockpit_view_model import Pulse, Snake

@dataclass(frozen=True)
class SnakeSettings:
    """Motion limits; the surface reads them from policy (L3)."""

    max_hz: float = 12.0
    min_cells_s: float = 4.0
    max_cells_s: float = 12.0
    lead: int = 6
    chase_s: float = 4.0
    rest_head: int = 5
    # One body segment per declared sense: the live cockpit sets it from
    # ``sense_registry.declared_ids()``; five is the design's five senses.
    segments: int = 5


def _mask(senses: int, segments: int) -> int:
    try:
        return int(senses) & ((1 << max(0, int(segments))) - 1)
    except (TypeError, ValueError):
        return 0


def moving(pulse: Pulse, working: bool, reduced_motion: bool) -> bool:
    """Whether the snake moves: only while O+V works, nothing needs the
    operator, and motion is allowed."""
    return bool(working) and not pulse.needs_you and not reduced_motion


def speed(pulse: Pulse, settings: SnakeSettings) -> float:
    """Cells per second, from the load (clamped to 0..1)."""
    try:
        load = min(1.0, max(0.0, float(pulse.load)))
    except (TypeError, ValueError):
        load = 0.0
    low, high = settings.min_cells_s, max(settings.min_cells_s, settings.max_cells_s)
    return low + (high - low) * load


def frame_delay(pulse: Pulse, working: bool, reduced_motion: bool,
                settings: SnakeSettings = SnakeSettings()) -> Optional[float]:
    """Seconds until the next frame is due, or None when no frame is: the
    surface then disarms its timer. Never faster than ``max_hz``, and never
    faster than one cell per frame."""
    if not moving(pulse, working, reduced_motion):
        return None
    cells_s = speed(pulse, settings)
    if cells_s <= 0 or settings.max_hz <= 0:
        return None
    return max(1.0 / settings.max_hz, 1.0 / cells_s)


def _resting(pulse: Pulse, settings: SnakeSettings) -> Snake:
    head = max(0, int(settings.rest_head))
    return Snake(head=head, body=settings.segments, prey=head + max(2, int(settings.lead) // 2),
                 lit=_mask(pulse.senses, settings.segments), alert=bool(pulse.needs_you))


def pose(pulse: Pulse, working: bool, reduced_motion: bool, width: int, t: float,
         settings: SnakeSettings = SnakeSettings()) -> Snake:
    """The snake at time *t* on a rule *width* cells long. At rest it is the
    same pose whatever *t* is."""
    if not moving(pulse, working, reduced_motion) or width <= settings.segments + 2:
        return _resting(pulse, settings)
    step = int(float(t) * speed(pulse, settings))
    head = step % width
    period = max(0.001, float(settings.chase_s))
    progress = (float(t) % period) / period
    gap = max(1, round(max(2, int(settings.lead)) * (1.0 - progress)))
    return Snake(head=head, body=settings.segments, prey=(head + gap) % width,
                 lit=_mask(pulse.senses, settings.segments), alert=False)


__all__ = ["Pulse", "SnakeSettings", "frame_delay", "moving", "pose", "speed"]

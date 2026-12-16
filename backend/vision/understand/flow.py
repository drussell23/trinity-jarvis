"""flow -- how looks flow while a window moves: never a look cancelled for a newer change.

A look in flight runs to its answer. A change seen meanwhile waits in ONE overwrite slot
(:class:`Pending`): a newer change takes the slot's frame, and the regions every change in it
touched are kept together, so the look that takes the slot asks about all of them on the newest
picture (an M/G/c queue with one waiting place, ``c`` = ``max_in_flight``). Before, a newer change
cancelled the look in flight, so in a burst each upload was paid for and thrown away; the answer
that came back was only ever the last one's.

A look in flight is cancelled only when what it shows can no longer be stood behind: "stop
looking" (the stage halts) or a stream restart (a new stream epoch). The stage asks about one
window, so another window is another stage.

Bounds (``sight.understand.flow``): ``max_in_flight`` looks at once, and ``max_toctou_retries``
tries again when the window's security state changed while a look's crops were checked (see
:mod:`bracket`).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, List, Mapping, Optional, Tuple

from . import crops, policy

PART = "flow"
Box = Tuple[int, int, int, int]


@dataclass(frozen=True)
class Settings:
    max_in_flight: int
    max_toctou_retries: int


def settings(given: Optional[Mapping[str, Any]] = None) -> Settings:
    found = policy.numbers(PART, (), tuple(Settings.__dataclass_fields__), given=given)
    if found["max_in_flight"] < 1 or found["max_toctou_retries"] < 0:
        raise policy.refuse(PART, "max_in_flight at least 1, max_toctou_retries at least 0")
    return Settings(**found)


def _box(box: Any) -> Box:
    x0, y0, x1, y1 = (int(v) for v in box)
    return x0, y0, x1, y1


@dataclass(frozen=True)
class Taken:
    """What a look took from the slot: the newest frame, and every region changed since the last
    look took it (boxes in the frame's own pixels)."""
    frame: Any
    regions: Tuple[Box, ...]
    epoch: int = 0                        # the stream epoch the frame came from, once a look took it


class Pending:
    """The one waiting place. Memory is bounded however long the motion: past *limit* regions, the
    regions held become the one box holding them all (what :func:`crops.cut` would send)."""

    def __init__(self, limit: int) -> None:
        self._limit = max(1, int(limit))
        self.frame: Any = None
        self._regions: List[Box] = []
        self.coalesced = 0                    # changes a newer one took the place of, never asked alone

    @property
    def empty(self) -> bool:
        return self.frame is None

    def put(self, frame: Any) -> None:
        """A change: it takes the place of any waiting, its regions joining theirs."""
        if self.frame is not None:
            self.coalesced += 1
        self.frame = frame
        self._regions.extend(_box(box) for box in frame.regions)
        if len(self._regions) > self._limit:
            self._regions = [crops.hull(self._regions)]

    def take(self) -> Optional[Taken]:
        """The waiting change and every region held, the slot emptied; None when nothing waits."""
        if self.frame is None:
            return None
        out = Taken(self.frame, tuple(self._regions))
        self.clear()
        return out

    def clear(self) -> None:
        self.frame, self._regions = None, []


def joined(first: Taken, newest: Any, also: Optional[Taken], epoch: int = 0) -> Taken:
    """*first*'s regions with those *also* holds, on the frame *newest*: a look's picture is the
    newest kept frame, and every region changed since the last look is asked about on it."""
    held = [first] if also is None else [first, also]
    regions = [box for taken in held for box in taken.regions]
    if all(int(newest.frame_number) != int(taken.frame.frame_number) for taken in held):
        regions.extend(_box(box) for box in (getattr(newest, "regions", None) or ()))
    return Taken(newest, tuple(dict.fromkeys(regions)), int(epoch))


__all__ = ["PART", "Pending", "Settings", "Taken", "joined", "settings"]

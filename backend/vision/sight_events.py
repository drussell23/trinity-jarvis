"""sight_events -- what changed on the screen, as jarvis-sightd tells it.

The daemon looks at each new picture while it has it and tells only places and
times: a place that changed (``changed``, at once), the window still again
(``settled``), a clock or ticker (``periodic``) and a video (``media``), both
now and then. A blinking caret, a spinner and the source's own noise are never
told. No pixel, no hash and no word of the screen comes here.

Of a password field or a protected app's window only that it changed is told, and
why no more (``withheld``). What is hidden is read here and sent (:func:`hidden`,
``RemoteStream.hide``); the daemon asks when its reading is too old to speak for a
new picture, and holds back what it is given no answer for.

A reader that is slow costs the daemon nothing: what waits is bounded on both
sides (``vision_loop.events.outbox``), and a reader that missed something is
told so (``Batch.missed``) and must look again.

Bounds: ``vision_loop.events`` in the policy, all or nothing. ``max_waste`` and
``noise_levels`` are ``vision_loop.notice``'s: one home for each number.
"""
from __future__ import annotations

import asyncio
import logging
import threading
from collections import deque
from dataclasses import dataclass
from typing import Any, AsyncIterator, Callable, Deque, Dict, List, Mapping, Optional, Tuple

logger = logging.getLogger(__name__)

SECTION = "vision_loop"
KINDS = frozenset({"changed", "settled", "periodic", "media", "withheld"})
#: Why a place is ``withheld`` (HiddenPlaces.swift): never a title, a name or a text.
REASONS = frozenset({"secure_input", "protected_app", "password_field", "not_known", "out_of_date"})
#: What the screen shows is never an instruction (``tainted_fields``).
PROVENANCE = "UNTRUSTED_SCREEN"

#: x, y, width, height, in points.
Place = Tuple[float, float, float, float]


class EventsDown(RuntimeError):
    """The stream is over: nothing more will be told of the screen (said why)."""


@dataclass(frozen=True)
class Change:
    seq: int                       # grows within its stream; a gap alone is not a loss
    kind: str
    epoch: int                     # the content filter it was seen under
    display_time_ns: int           # when it was shown, on time.monotonic_ns's clock
    boxes: Tuple[Place, ...]
    whole: bool                    # more changed than the boxes say: all of it
    why: str = ""                  # of ``withheld`` alone: one of REASONS


@dataclass(frozen=True)
class Batch:
    changes: Tuple[Change, ...]
    emitted_ns: int
    missed: bool = False           # something was let go: look again
    provenance: str = PROVENANCE


def settings() -> Dict[str, Any]:
    """The policy's numbers as the daemon takes them (it names one that is
    missing or unusable). Raises RuntimeError when there are none."""
    from backend.core import policy_file

    whole = policy_file.section(SECTION) or {}
    declared, notice = whole.get("events"), whole.get("notice")
    if not isinstance(declared, dict) or not isinstance(notice, dict):
        raise RuntimeError(f"{SECTION}.events and {SECTION}.notice are not both declared in the policy: "
                           f"changes of the screen are not told")
    found = {name: dict(part) for name, part in declared.items() if isinstance(part, dict)}
    found.setdefault("burst", {})["max_waste"] = notice.get("max_waste")
    found.setdefault("regions", {})["noise_levels"] = notice.get("noise_levels")
    return found


def _change(said: Mapping[str, Any]) -> Change:
    kind = str(said["kind"])
    if kind not in KINDS:
        raise ValueError(f"unknown kind {kind!r}")
    why = str(said.get("why") or "")
    if (why in REASONS) != (kind == "withheld"):
        raise ValueError("held back without a reason, or a reason and nothing held back")
    boxes: List[Place] = []
    for box in said["boxes"]:
        x, y, width, height = (float(v) for v in box)
        boxes.append((x, y, width, height))
    return Change(int(said["seq"]), kind, int(said["epoch"]), int(said["display_time_ns"]), tuple(boxes),
                  said["whole"] is True, why)


def parse(message: Mapping[str, Any]) -> Batch:
    """The daemon's ``changes`` message; ValueError when it is not one."""
    try:
        return Batch(tuple(_change(said) for said in message["events"]), int(message["emitted_ns"]),
                     missed=message.get("lagged") is not None)
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"the sight daemon's word on what changed cannot be read: {type(exc).__name__}") from None


def hidden(found: Mapping[str, Any], read_ns: int, origin: Tuple[float, float]) -> Dict[str, Any]:
    """The daemon's ``hidden`` request. *found*: the mask set's own words (``ax_mask.MaskSet.wire``), its
    places on the desktop. *read_ns*: ``time.monotonic_ns`` from before they were read. *origin*: where the
    stream's pictures begin on the desktop, in points."""
    left, top = origin
    places = [{"box": [x - left, y - top, width, height], "why": str(place["why"])}
              for place in found["places"] for x, y, width, height in (place["box"],)]
    return {"number": int(found["number"]), "read_ns": int(read_ns), "places": places,
            "secure_input": found["secure_input"] is not False}


class _Reader:
    """One reader's waiting changes. Filled on the daemon's thread, read on its own loop."""

    def __init__(self, most: int) -> None:
        self._loop = asyncio.get_running_loop()
        self._ready = asyncio.Event()
        self._guard = threading.Lock()
        self._most = most
        self._waiting: Deque[Change] = deque()
        self._missed = False
        self._emitted_ns = 0
        self._ended = ""

    def add(self, batch: Batch) -> None:
        with self._guard:
            woken = bool(self._waiting) or self._missed
            self._waiting.extend(batch.changes)
            self._missed = self._missed or batch.missed or len(self._waiting) > self._most
            while len(self._waiting) > self._most:
                self._waiting.popleft()
            self._emitted_ns = batch.emitted_ns
            something = bool(self._waiting) or self._missed
        if something and not woken:                    # one wake, however much comes before it is read
            self._wake()

    def end(self, why: str) -> None:
        with self._guard:
            self._ended = why
        self._wake()

    def _wake(self) -> None:
        try:
            self._loop.call_soon_threadsafe(self._ready.set)
        except RuntimeError:                           # its loop has ended: nobody reads
            logger.debug("[SightEvents] a reader's loop has ended")

    async def next(self) -> Batch:
        """What waits; EventsDown once the stream is over and all of it was read."""
        await self._ready.wait()
        with self._guard:
            if self._ended and not self._waiting and not self._missed:
                raise EventsDown(self._ended)
            if not self._ended:
                self._ready.clear()
            batch = Batch(tuple(self._waiting), self._emitted_ns, self._missed)
            self._waiting.clear()
            self._missed = False
        return batch


class SightEvents:
    """One stream's changes, for any number of readers."""

    def __init__(self, ask_hidden: Optional[Callable[[], None]] = None) -> None:
        """*ask_hidden*: what is hidden must be read again and sent; called on the daemon's thread, so it
        only starts that. None: nobody reads it, and everything is withheld."""
        self.settings = settings()
        self._ask_hidden = ask_hidden
        self._readers: List[_Reader] = []
        self._ended = ""

    def heard(self, message: Mapping[str, Any]) -> None:
        """On the daemon's thread. A message that cannot be read is a loss, never a guess."""
        try:
            batch = parse(message)
        except ValueError as exc:
            logger.warning("[SightEvents] %s", exc)
            batch = Batch((), 0, missed=True)
        for reader in tuple(self._readers):
            reader.add(batch)

    def hidden_due(self) -> None:
        """On the daemon's thread."""
        if self._ask_hidden is None:
            return
        try:
            self._ask_hidden()
        except Exception as exc:  # noqa: BLE001 -- not read: the daemon holds the picture back
            logger.warning("[SightEvents] what is hidden is not read: %s", type(exc).__name__)

    def ended(self, why: str) -> None:
        """The stream these are of is over. Every reader is told, and any that comes later."""
        self._ended = why
        for reader in tuple(self._readers):
            reader.end(why)

    async def follow(self) -> AsyncIterator[Batch]:
        """Everything told from now on, in batches; close it (``aclosing``) to stop.
        Raises EventsDown when the stream is over."""
        reader = _Reader(int(self.settings["outbox"]["max_events"]))
        self._readers.append(reader)
        if self._ended:
            reader.end(self._ended)
        try:
            while True:
                yield await reader.next()
        finally:
            self._readers.remove(reader)


__all__ = ["Batch", "Change", "EventsDown", "KINDS", "PROVENANCE", "REASONS", "SightEvents", "hidden", "parse",
           "settings"]

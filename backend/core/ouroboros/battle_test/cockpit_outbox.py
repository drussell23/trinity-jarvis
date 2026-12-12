"""cockpit_outbox - each attached cockpit's outgoing frames, most important first, bounded.

The attach bridge wrote every frame straight into each cockpit's socket buffer
(audit 2026-12-01). A cockpit that read slowly -- a stalled terminal, a
suspended laptop -- made the organism buffer for it without bound, and a
reply to that cockpit's own command waited behind every stream line queued
before it.

Each cockpit now has an :class:`Outbox`. While its socket keeps up (nothing
queued, and the transport's buffer below its own high-water mark) a frame
is written straight through, so a burst never costs a reading cockpit a
frame. When it does not keep up, frames wait in three queues written by ONE
pump in order -- CONTROL (a reply to that cockpit, a prompt, a mode
change), then TRUTH (what the organism says of itself), then STREAM (output
as it happens). The pump awaits that cockpit's socket alone, so a
slow reader slows only its own pump. When the stream queue is full its
oldest frame is dropped and COUNTED (the replay ring's loss notice says how
many); a full control or truth queue means the cockpit has stopped reading
altogether, and it is let go (it may reattach).

Which frame is which, and the bounds: ``command_plane.outbound`` in the policy.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import collections
import logging
from typing import Any, Callable, Deque, Dict, FrozenSet, Iterable, Mapping, Optional, Union

logger = logging.getLogger(__name__)

CONTROL, TRUTH, STREAM = "control", "truth", "stream"
ORDER = (CONTROL, TRUTH, STREAM)
_said_missing = False


def policy() -> Optional[Dict[str, Any]]:
    """``command_plane.outbound``: ``control`` and ``truth`` (frame types) and
    ``max_stream_frames`` / ``max_priority_frames`` (>= 1). None when it does
    not hold -- every frame is then STREAM and nothing is bounded (as before),
    said once."""
    global _said_missing
    try:
        from backend.core import policy_file
        found = policy_file.section("command_plane")["outbound"]
        kinds: Dict[str, FrozenSet[str]] = {}
        for name in (CONTROL, TRUTH):
            listed = found[name]
            if not isinstance(listed, list) or not all(isinstance(t, str) and t.strip() for t in listed):
                raise ValueError(f"outbound.{name} is a list of frame types")
            kinds[name] = frozenset(t.strip() for t in listed)
        if kinds[CONTROL] & kinds[TRUTH]:
            raise ValueError(f"both control and truth: {sorted(kinds[CONTROL] & kinds[TRUTH])}")
        bounds = {k: found[k] for k in ("max_stream_frames", "max_priority_frames")}
        for key, value in bounds.items():
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"outbound.{key} is a whole number from 1")
        return {"kinds": kinds, **bounds}
    except Exception as exc:  # noqa: BLE001
        if not _said_missing:
            _said_missing = True
            logger.warning("[CockpitOutbox] command_plane.outbound does not hold (%s): frames are sent "
                           "unordered and unbounded", exc)
        return None


def frame_class(msg: Mapping[str, Any], found: Optional[Dict[str, Any]]) -> str:
    """A frame addressed to one cockpit is a reply to it: CONTROL. Else by its
    type, as the policy lists it; anything unlisted is STREAM."""
    if found is None:
        return STREAM
    if msg.get("addressed") is True:
        return CONTROL
    kind = msg.get("type")
    for name in (CONTROL, TRUTH):
        if kind in found["kinds"][name]:
            return name
    return STREAM


class Outbox:
    """One cockpit's outgoing frames (module docstring)."""

    def __init__(self, writer: Any, found: Optional[Dict[str, Any]], *,
                 on_fault: Callable[[], None], held: bool = False) -> None:
        self._writer = writer
        #: Held: frames queue but nothing is written until :meth:`release` --
        #: a cockpit's catch-up must land before what happened meanwhile.
        self.held = held
        self._found = found
        self._on_fault = on_fault
        #: Frames, and markers (futures) that :meth:`deliver` waits on.
        self._queues: Dict[str, Deque[Union[bytes, "asyncio.Future[bool]"]]] = {
            name: collections.deque() for name in ORDER}
        self._ready = asyncio.Event()
        self._task: Optional["asyncio.Task[None]"] = None
        #: Stream frames dropped for this cockpit because it read too slowly.
        self.dropped = 0

    def start(self) -> None:
        if self._task is None and not self.held:
            self._task = asyncio.ensure_future(self._pump())

    def release(self) -> None:
        """Begin writing what was held (idempotent)."""
        self.held = False
        self.start()

    def put(self, data: bytes, kind: str) -> bool:
        """Send *data* as *kind*: straight through while the socket keeps up,
        else queued. A full stream queue drops its OLDEST frame (counted);
        False when a control or truth queue is full -- this cockpit has
        stopped reading, and the caller lets it go. A socket that fails on a
        straight-through write raises, for the caller to let it go too."""
        if not data:
            return True
        if self._keeping_up():
            self._writer.write(data)                  # nothing waits ahead of it, and the socket has room
            return True
        queue = self._queues[kind if kind in self._queues else STREAM]
        if self._found is not None:
            if queue is self._queues[STREAM]:
                if len(queue) >= self._found["max_stream_frames"]:
                    queue.popleft()
                    self.dropped += 1
            elif len(queue) >= self._found["max_priority_frames"]:
                return False
        queue.append(data)
        self._ready.set()
        return True

    async def deliver(self, frames: Iterable[bytes], kind: str, *, first: bool = False) -> bool:
        """Queue *frames* as *kind* and wait until they are written and drained:
        True then, False when the socket failed first. *first*: ahead of
        everything already queued (a catch-up, older than what waits), and the
        outbox is released. Not bounded here -- what is delivered this way (a
        cockpit's retained history) was bounded where it was kept."""
        marker: "asyncio.Future[bool]" = asyncio.get_running_loop().create_future()
        queue = self._queues[kind if kind in self._queues else STREAM]
        batch = [f for f in frames if f] + [marker]
        if first:
            for item in reversed(batch):
                queue.appendleft(item)
            self.release()
        else:
            queue.extend(batch)
        self._ready.set()
        return await marker

    def _keeping_up(self) -> bool:
        """Nothing queued and the transport below its high-water mark (its own
        limits, ``get_write_buffer_limits``). A writer without a transport to ask
        counts as not keeping up: its frames are queued, never lost."""
        if self.held or any(self._queues.values()):
            return False
        try:
            transport = self._writer.transport
            return transport.get_write_buffer_size() < transport.get_write_buffer_limits()[1]
        except Exception:  # noqa: BLE001
            return False

    def pending(self) -> Dict[str, int]:
        return {name: len(queue) for name, queue in self._queues.items()}

    def _next(self) -> Optional[Union[bytes, "asyncio.Future[bool]"]]:
        for name in ORDER:
            if self._queues[name]:
                return self._queues[name].popleft()
        return None

    async def _pump(self) -> None:
        """Write the most important frame first, one at a time, waiting on this
        cockpit's socket only. A broken socket is the bridge's to handle."""
        try:
            while True:
                data = self._next()
                if data is None:
                    self._ready.clear()
                    await self._ready.wait()
                    continue
                if isinstance(data, asyncio.Future):
                    if not data.done():
                        data.set_result(True)          # everything before it is on the wire
                    continue
                self._writer.write(data)
                await self._writer.drain()
        except asyncio.CancelledError:
            self._settle(False)
            raise
        except Exception:  # noqa: BLE001 -- a broken pipe, a reset: this cockpit is gone
            logger.debug("[CockpitOutbox] a cockpit's socket failed", exc_info=True)
            self._settle(False)
            try:
                self._on_fault()
            except Exception:  # noqa: BLE001
                pass

    def _settle(self, delivered: bool) -> None:
        """Answer every waiting :meth:`deliver` (the pump has stopped)."""
        for queue in self._queues.values():
            for item in queue:
                if isinstance(item, asyncio.Future) and not item.done():
                    item.set_result(delivered)

    def close(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()


def reset_for_tests() -> None:
    global _said_missing
    _said_missing = False


__all__ = ["CONTROL", "ORDER", "Outbox", "STREAM", "TRUTH", "frame_class", "policy", "reset_for_tests"]

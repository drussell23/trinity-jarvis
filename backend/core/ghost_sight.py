"""
ghost_sight - JARVIS seeing its own display: one shared stream, and pictures taken on evidence.

The Ghost Workspace (docs/architecture/GHOST_WORKSPACE.md), Part 3b. What
JARVIS looks at on its own display ("JARVIS GHOST") comes from ONE stream of
that display: the Ferrari engine -- ScreenCaptureKit into a shared-memory
ring (``FramePipeline(display_id=...)``, Part 1) -- shared by every reader
(the sight agent; the VMSI watcher next), never a second capture loop and
never the user's screen standing in for it (a stream of a particular display
fails rather than fall back to capturing the main one).

:func:`watching` gives a reader the stream for as long as it needs it: the
first reader starts it, the last one's leaving lets it go after the policy's
``linger_s`` (so task after task does not restart it). :func:`peek` and
:func:`changed_since` are reads: they answer from a stream that is already
running and never start one (a reader that only looks when JARVIS is
already looking -- the O+V vision sensor).
The stream is keyed by the display's id: a ghost display recreated under a
new id is a new stream.

:meth:`GhostEyes.look` is a picture taken on evidence -- the latest frame, or
the first frame newer than a moment (an action just taken), waited for at
most a budget. An unchanged display within the budget is itself the answer
(``Sight.changed`` False): the stream's motion filter sends only frames that
differ, so "nothing new" means "nothing changed".

The picture is the display's own: its pixel size is the capture's, and a
position a model gives in it maps to a global point through
``ghost_geometry.GhostGeometry.from_capture`` (never an assumed scale).

Configuration: the policy section ``vision_loop.ghost_sight``
(``brain_selection_policy.yaml``: ``first_frame_s``, ``first_pause_s``,
``linger_s``), read through ``policy_file`` -- parsed once per change, never
on the loop. Not declared, or not positive numbers: the display is not seen
(said why), and a stream with no reader left stops at once.
``JARVIS_SCREENSHOT_MAX_DIM`` (1536) is the picture's longest side as a model
is shown it, shared with the other agents that show a model a screenshot.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import base64
import logging
import os
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from typing import Any, AsyncIterator, Dict, Optional, Tuple

logger = logging.getLogger(__name__)


def _num(name: str, default: float, lo: float, hi: float) -> float:
    try:
        return min(hi, max(lo, float((os.environ.get(name) or "").strip() or default)))
    except ValueError:
        return default


class SightUnavailable(RuntimeError):
    """JARVIS's display cannot be seen now (said why)."""


@dataclass(frozen=True)
class _Bounds:
    first_frame_s: float
    first_pause_s: float
    linger_s: float


def _bounds() -> _Bounds:
    """The policy's ``vision_loop.ghost_sight``. Raises
    :class:`SightUnavailable` when it is not declared as positive numbers
    (``linger_s`` may be 0: the stream stops with its last reader)."""
    from backend.core import policy_file

    declared = policy_file.section("vision_loop").get("ghost_sight")
    try:
        found = _Bounds(*(float(declared[k]) for k in ("first_frame_s", "first_pause_s", "linger_s")))
        if isinstance(declared, dict) and any(isinstance(declared[k], bool) for k in declared):
            raise TypeError("a yes/no is not a number")
        if not (found.first_frame_s > 0 and found.first_pause_s > 0 and found.linger_s >= 0):
            raise ValueError("not positive")
    except (KeyError, TypeError, ValueError) as exc:
        raise SightUnavailable(f"JARVIS's display cannot be seen: vision_loop.ghost_sight (first_frame_s, "
                               f"first_pause_s, linger_s) is not in the policy ({exc})") from None
    return found


@dataclass(frozen=True)
class Sight:
    jpeg_b64: str
    sent: Tuple[int, int]          # the picture's size, as the model is shown it
    captured: Tuple[int, int]      # the frame's own pixel size (what positions map against)
    at: float                      # when it was captured
    changed: bool                  # newer than the moment asked about (or the first look)
    #: The frame's RGB pixels (H, W, 3): for a reader that reads the same
    #: frame (OCR, a crop, its digest) -- never captured twice.
    pixels: Any = field(default=None, compare=False, repr=False)
    #: The frame's number in its stream, and the stream's generation (one per
    #: start of a display's stream): ``(generation, seq)`` names this frame,
    #: so a reader can tell "the same frame" from "a newer one" in O(1).
    seq: int = 0
    generation: int = 0


def _raw(frame: Any, *, changed: bool, generation: int) -> Sight:
    """The frame as a Sight for a reader on this Mac (OCR, a digest): its pixels as captured, no JPEG
    (``jpeg_b64`` empty, ``sent`` the capture's own size). Never to be sent."""
    captured = (int(frame.width), int(frame.height))
    return Sight("", captured, captured, float(frame.timestamp), changed, frame.data,
                 int(getattr(frame, "frame_number", 0) or 0), generation)


async def _painted(pipeline: Any) -> Any:
    """What the display shows now, everything that stays home painted out (``outgoing_picture``)."""
    from backend.vision import outgoing_picture
    try:
        return await outgoing_picture.of(pipeline)
    except outgoing_picture.NoPicture as exc:
        raise SightUnavailable(f"JARVIS's display cannot be shown to a model: {exc}") from exc


async def _jpeg(painted: Any, box: Any = None) -> Tuple[bytes, Tuple[int, int]]:
    from backend.core.async_offload import call_off_loop
    from backend.vision import outgoing_picture
    return await call_off_loop(outgoing_picture.encoded, painted, box=box, kind="JPEG",
                               longest=int(_num("JARVIS_SCREENSHOT_MAX_DIM", 1536, 256, 8192)))


async def _sight(frame: Any, *, changed: bool, encode: bool, shared: "_Shared") -> Sight:
    """The frame as a Sight. *encode*: as a model may be shown it -- a picture taken now, painted, and
    ``pixels`` the painted ones, so what is read of it is what was sent."""
    raw = _raw(frame, changed=changed, generation=shared.generation)
    if not encode:
        return raw
    painted = await _painted(shared.pipeline)
    jpeg, sent = await _jpeg(painted)
    return replace(raw, jpeg_b64=base64.b64encode(jpeg).decode("ascii"), sent=tuple(sent),
                   captured=painted.place.pixels, pixels=painted.pixels)


class GhostEyes:
    """A reader's handle on the stream of the ghost display. Each read is
    its lease's use (``leases.Lease.touch``): a lease taken back (the reader
    stopped reading for too long, or the display was preempted) raises
    :class:`SightUnavailable` on the next read, never a stale frame."""

    def __init__(self, shared: "_Shared", lease: Any = None) -> None:
        self._shared = shared
        self._lease = lease

    def _reading(self) -> None:
        if self._lease is None:
            return
        from backend.core.leases import LeaseRevokedError
        try:
            self._lease.touch()
        except LeaseRevokedError as exc:
            raise SightUnavailable(f"JARVIS's display is no longer watched: {exc}") from exc

    def rest(self) -> None:
        """Nothing to look at for now (the window is hidden): the lease is kept."""
        if self._lease is not None:
            self._lease.rest()

    @property
    def geometry(self) -> Any:
        return self._shared.geometry

    async def to_send(self, rect: Any) -> bytes:
        """The part of the display at *rect* (global points) as it is now, as a JPEG a model may be
        shown. Raises :class:`SightUnavailable`: there is none, or all of it stays home (one flat
        colour is taken as that: there is nothing in it to ask about)."""
        from backend.core.window_presence import blank
        self._reading()
        painted = await _painted(self._shared.pipeline)
        box = painted.place.to_pixels(rect)
        if box is None or blank(painted.pixels[box[1]:box[3], box[0]:box[2]]):
            raise SightUnavailable("nothing of that window may be shown to a model")
        return (await _jpeg(painted, box))[0]

    def mark(self) -> Optional[Tuple[int, int]]:
        """``(generation, seq)`` of the latest frame, or None (no frame yet, or
        the stream failed). No wait, no picture."""
        self._reading()
        pipeline = self._shared.pipeline
        latest = None if pipeline.failure else pipeline.latest_frame
        return None if latest is None else (self._shared.generation, int(getattr(latest, "frame_number", 0) or 0))

    async def settled(self, at: float, *, quiet_s: float, first_ask_s: float) -> bool:
        """Whether the picture has stopped changing since the frame captured
        at *at* (see :func:`settled`)."""
        self._reading()
        pipeline = self._shared.pipeline

        def newer() -> bool:
            frame = None if pipeline.failure else pipeline.latest_frame
            return frame is None or float(frame.timestamp) > float(at)
        return await _quiet(newer, quiet_s=quiet_s, first_ask_s=first_ask_s)

    async def look(self, *, after: Optional[float] = None, budget_s: Optional[float] = None,
                   encode: bool = True) -> Sight:
        """The latest picture -- or, with *after*, the first one captured
        after that moment (``time.time()``), waited for at most *budget_s*;
        within it, an unchanged display is the latest picture with
        ``changed`` False. ``encode=False``: the pixels without a JPEG.
        Raises :class:`SightUnavailable`."""
        self._reading()
        pipeline = self._shared.pipeline
        if pipeline.failure:
            raise SightUnavailable(f"JARVIS's display cannot be seen: {pipeline.failure}")
        latest = pipeline.latest_frame
        if after is None:
            if latest is None:
                raise SightUnavailable("JARVIS's display has shown no frame yet")
            return await _sight(latest, changed=True, encode=encode, shared=self._shared)
        from backend.core.adaptive_poll import until

        async def newer() -> Optional[Any]:
            frame = pipeline.latest_frame
            return frame if frame is not None and frame.timestamp > after else None
        fresh = await until(newer, budget_s=float(budget_s if budget_s is not None else 0.0),
                            first_pause_s=_bounds().first_pause_s)
        if fresh is not None:
            return await _sight(fresh, changed=True, encode=encode, shared=self._shared)
        if pipeline.failure:
            raise SightUnavailable(f"JARVIS's display cannot be seen: {pipeline.failure}")
        # Nothing newer: unchanged -- or a stream that stopped delivering. Its
        # supervisor (the pipeline's, the stream's one owner) is asked to judge
        # it now (once, shared by concurrent looks); a reader never marks the
        # stream failed or restarts it -- the supervisor restarts a wedged one.
        supervisor = getattr(pipeline, "supervisor", None)
        if supervisor is not None:
            await supervisor.request_probe()
            if not supervisor.readable:
                raise SightUnavailable(f"JARVIS's display cannot be seen: {supervisor.why or supervisor.phase.value}")
        latest = pipeline.latest_frame
        if latest is None:
            raise SightUnavailable("JARVIS's display has shown no frame yet")
        return await _sight(latest, changed=False, encode=encode, shared=self._shared)


@dataclass
class _Shared:
    display_id: int
    geometry: Any
    pipeline: Any
    generation: int = 0


#: How many streams have been started in this process: each start is a new
#: generation, so a frame of a restarted stream is never "the same frame".
_GENERATIONS = 0


def _new_signal() -> Any:
    from backend.vision.ring_commits import Signal
    return Signal()


#: One step each time a stream of JARVIS's display is registered or let go
#: (:func:`streams_changed`): told AFTER ``_STREAMS`` changed, so a reader
#: woken by it reads the streams as they now are.
_CHANGED = _new_signal()


def streams_changed() -> Any:
    """A reader's place in the steps of this process's streams of JARVIS's
    display (``ring_commits.Watch``): its ``waiter(seen)`` is done when one
    starts, stops or is dropped after failing. Read :func:`running` then."""
    return _CHANGED.watch()


def _pipeline_for(display_id: int) -> Any:
    """The display's stream. A look asks whether the display CHANGED since a
    frame, so the stream writes only frames whose picture changed (the native
    writer reads ScreenCaptureKit's own frame status and changed regions): an
    unchanged display is no newer frame."""
    from backend.vision.realtime.frame_pipeline import FramePipeline
    return FramePipeline(use_sck=True, display_id=display_id, skip_idle_frames=True)


async def _start(display_id: int, geometry: Any) -> _Shared:
    """The stream of *geometry*'s display, started and showing a frame."""
    from backend.core.adaptive_poll import until

    bounds = _bounds()                                  # before anything is started
    pipeline = _pipeline_for(display_id)
    await pipeline.start()

    async def ready() -> Optional[bool]:
        return True if pipeline.latest_frame is not None or pipeline.failure else None
    await until(ready, budget_s=bounds.first_frame_s, first_pause_s=bounds.first_pause_s)
    if pipeline.failure or pipeline.latest_frame is None:
        why = pipeline.failure or "no frame came from it"
        await pipeline.stop()
        raise SightUnavailable(f"JARVIS's display cannot be seen: {why}")
    logger.info("[GhostSight] streaming JARVIS's display %s (%dx%d frames)", display_id,
                pipeline.latest_frame.width, pipeline.latest_frame.height)
    global _GENERATIONS
    _GENERATIONS += 1
    return _Shared(display_id, geometry, pipeline, generation=_GENERATIONS)


async def _stop(shared: _Shared) -> None:
    await shared.pipeline.stop()


def _refusal(shared: _Shared) -> Optional[BaseException]:
    """A failed stream the user stopped, or that is not authorised: said,
    never answered by starting it again."""
    if getattr(shared.pipeline, "failure_terminal", False):
        return SightUnavailable(f"JARVIS's display cannot be seen: {shared.pipeline.failure}")
    return None


def _linger_s(_display_id: Any) -> float:
    return _bounds().linger_s


def _leases() -> Any:
    from backend.core.leases import Leases
    return Leases("GhostSight", start=_start, stop=_stop, linger_s=_linger_s,
                  failed=lambda shared: bool(shared.pipeline.failure), refuse=_refusal,
                  changed=lambda: _CHANGED.tell(), sight=True)


#: The streams of JARVIS's display, one per display id, each held by its
#: readers (``core.leases``: a slow start of one display never holds another).
_LEASES = _leases()
#: display id -> its running stream (the registry's own map).
_STREAMS: Dict[int, _Shared] = _LEASES.held


@asynccontextmanager
async def watching(geometry: Any) -> AsyncIterator[GhostEyes]:
    """The shared stream of the ghost display (*geometry*:
    ``ghost_geometry.GhostGeometry``) for the duration of the ``async
    with``: the first reader starts it, the last one's leaving lets it go
    after the policy's ``linger_s``. Raises :class:`SightUnavailable` when
    it cannot be seen."""
    if geometry is None:
        raise SightUnavailable("JARVIS's own display is not there")
    async with _LEASES.holding(int(geometry.display_id), geometry) as lease:
        shared = lease.resource
        shared.geometry = geometry                    # the latest reading of where it is
        yield GhostEyes(shared, lease)


def _running(display_id: int) -> Optional[_Shared]:
    """The stream of *display_id* already running, or None. Never starts
    one; a stream that failed raises :class:`SightUnavailable`."""
    shared = _STREAMS.get(int(display_id))
    if shared is None:
        return None
    if shared.pipeline.failure:
        raise SightUnavailable(f"JARVIS's display cannot be seen: {shared.pipeline.failure}")
    return shared


def peek(display_id: int) -> Optional[Sight]:
    """The latest frame of *display_id*, for a reader on this Mac, from a
    stream that is already running -- None when none is, or it has shown no
    frame yet. Never starts a stream and never waits: a reader that only looks
    while JARVIS already looks. Raises :class:`SightUnavailable` when that
    stream failed."""
    shared = _running(display_id)
    latest = None if shared is None else shared.pipeline.latest_frame
    return None if latest is None else _raw(latest, changed=True, generation=shared.generation)


def running() -> Tuple[int, ...]:
    """The displays whose stream runs in this process and has not failed:
    what a reader that only watches may read. Never starts one."""
    return tuple(sorted(d for d, shared in _STREAMS.items() if not shared.pipeline.failure))


def geometry_of(display_id: int) -> Optional[Any]:
    """Where the running stream's display is (its latest
    ``ghost_geometry.GhostGeometry``), or None when no stream of it runs.
    Never starts one; a stream that failed raises :class:`SightUnavailable`."""
    shared = _running(display_id)
    return None if shared is None else shared.geometry


def changed_since(display_id: int, at: float) -> Optional[bool]:
    """Whether *display_id*'s running stream has a frame captured after *at*
    (``time.time()``) -- the stream writes only frames whose picture changed,
    so a newer frame is a change. None when no stream of it is running (or
    it has shown no frame): unknown, never "unchanged". Never starts one."""
    shared = _running(display_id)
    latest = None if shared is None else shared.pipeline.latest_frame
    return None if latest is None else float(latest.timestamp) > float(at)


async def stop_all() -> None:
    """Every stream, stopped now (shutdown; tests)."""
    await _LEASES.stop_all()


def reset_for_tests() -> None:
    global _GENERATIONS, _CHANGED
    _LEASES.reset_for_tests()
    _GENERATIONS = 0
    _CHANGED.close()
    _CHANGED = _new_signal()


async def _quiet(newer: Any, *, quiet_s: float, first_ask_s: float) -> bool:
    """True when *newer()* stays false for *quiet_s*: asked on evidence (the
    first look after *first_ask_s*, each next twice as late)."""
    from backend.core.adaptive_poll import until

    async def changed() -> Optional[bool]:
        return True if newer() else None
    return await until(changed, budget_s=quiet_s, first_pause_s=first_ask_s) is None


async def settled(display_id: int, at: float, *, quiet_s: float, first_ask_s: float) -> bool:
    """Whether *display_id*'s picture has stopped changing since the frame
    captured at *at*: no newer frame within *quiet_s*. A stream that is gone
    or failed is not settled. Never starts a stream."""
    def newer() -> bool:
        try:
            return changed_since(display_id, at) is not False
        except SightUnavailable:
            return True
    return await _quiet(newer, quiet_s=quiet_s, first_ask_s=first_ask_s)


__all__ = ["GhostEyes", "Sight", "SightUnavailable", "changed_since", "geometry_of", "peek", "reset_for_tests",
           "running", "settled", "stop_all", "streams_changed", "watching"]

"""
window_settle - has the target window settled after an action? Answered from the capture stream's own changes.

The vision loop used to find out by looking: a screenshot soon after the
action, then each time twice as late, until two in a row matched or a
ceiling passed (``StepRunner._settled``). Every look was a capture, a resize,
a PNG and a hash, and a blinking caret, a ticking menu-bar clock or a spinner
in the next window kept a screen "changing" that the action had long finished
changing.

Here the stream says what changed and nothing is looked at until it is over:

* **Woken, never polling.** The capture stream's reader tells every waiter
  in this process of each commit (``ring_commits``); the ring says what each
  frame changed, every frame since the action, without a pixel copied
  (``ShmFrameReader.changes_since``). The waiter otherwise sleeps until the
  moment it has to decide by.
* **Only the target window counts.** Each changed region is projected
  against the window's frame with the one projection from points to a
  picture's pixels (``CaptureGeometry.to_pixels``), at the frame's own pixel
  size -- a region outside the window (the menu-bar clock, another window's
  spinner) is not a change of this window. A frame that did not say WHERE it
  changed, or a commit the ring no longer holds (it lapped), counts as a
  change everywhere: what is not known is never taken for "still".
* **Flicker is learned, not listed.** A small region (at most
  ``flicker_max_window_fraction`` of the window) that changes on its own in
  one place again and again -- a caret, a spinner, a clock -- is flicker:
  after ``flicker_repeats`` sightings it no longer counts, and it is kept per
  (app, window role) in StateDirs, so the next settle of that window ignores
  it from the start. A small region seen once is a change (a checkbox ticked).
* **Timing is learned.** How long the app's window takes to START changing
  after an action, and the longest pause between its changes while it
  settles, are learned per (app, window role) (``adaptive_poll.Learned``):
  a window that changed and then stayed quiet that long is SETTLED; one that
  did not start changing within that long is UNCHANGED -- neither waits out
  a ceiling. ``settle_max_s`` bounds the whole (STILL_CHANGING).
* **The window's lifecycle ends it.** The desktop's events for the app
  (``window_presence.DeskEvents``) prompt a check of the window's presence:
  closed, minimised, hidden or moved to another Space ends the settle at
  once with that state; moved or resized is a change, and the window is
  followed where it went. The stream ending ends it too.
* **A change of scale is a change.** The display's size in points is read
  again when the frame's pixel size or backing scale changes, so the window
  is projected at the scale the frame was captured at.

Nothing here judges whether the action WORKED: the loop still takes one look
when the window has settled and compares states as before (``loop_state``),
so the step's record in the causal ledger has the same signature.
"""
from __future__ import annotations

try:
    from backend.core import state_dirs as _sd
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs as _sd  # type: ignore[no-redef]

import asyncio
import json
import logging
import os
import threading
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from backend.vision.capture_geometry import Box, CaptureGeometry, Rect

logger = logging.getLogger(__name__)

# ------------------------------------------------------------------ outcomes
SETTLED = "settled"                     # changed, then quiet
UNCHANGED = "unchanged"                 # did not start changing within what it has needed
STILL_CHANGING = "still_changing"       # settle_max_s passed while it changed
WINDOW_CLOSED = "window_closed"
WINDOW_MINIMIZED = "window_minimized"
WINDOW_HIDDEN = "window_hidden"
WINDOW_OFF_SPACE = "window_off_space"
STREAM_ENDED = "stream_ended"
UNWATCHABLE = "unwatchable"             # no stream in this process sees the window: nothing to wait on

#: Outcomes after which the window cannot be seen: the loop is told, not left to guess.
TERMINAL = frozenset({WINDOW_CLOSED, WINDOW_MINIMIZED, WINDOW_HIDDEN, WINDOW_OFF_SPACE, STREAM_ENDED})

#: What a change in one wake was.
NOTHING, NOISE, CHANGE = "nothing", "noise", "change"

_POLICY_KEYS = ("first_change_initial_s", "quiet_initial_s", "learned_min_samples", "flicker_max_window_fraction",
                "flicker_overlap", "flicker_repeats", "flicker_max_per_window")


def policy() -> Dict[str, Any]:
    """``vision_loop.settle`` from the policy. Raises when it is missing or
    malformed: a settle is then not run on a guess."""
    from backend.core import policy_file

    found = dict(policy_file.section("vision_loop").get("settle") or {})
    for key in _POLICY_KEYS:
        if key not in found:
            raise ValueError(f"vision_loop.settle.{key} is not in the policy")
    if not (0 < float(found["flicker_max_window_fraction"]) < 1 and 0 < float(found["flicker_overlap"]) <= 1
            and int(found["flicker_repeats"]) >= 2 and int(found["flicker_max_per_window"]) >= 1
            and int(found["learned_min_samples"]) >= 1 and float(found["first_change_initial_s"]) > 0
            and float(found["quiet_initial_s"]) > 0):
        raise ValueError("vision_loop.settle is malformed")
    return found


@dataclass(frozen=True)
class Settled:
    outcome: str
    why: str = ""
    moved: bool = False                 # the window changed after the action
    waited_s: float = 0.0
    changes: int = 0                    # wakes that changed the window
    noise: int = 0                      # wakes whose only change in the window was flicker

    @property
    def terminal(self) -> bool:
        return self.outcome in TERMINAL


# ------------------------------------------------------------------ what is watched
@dataclass
class Target:
    """The window an action was made in: its owner, the window server's id,
    its frame (global points), and its kind ("window", "dialog") and app's
    bundle, which key what is learned."""

    pid: int
    window_id: Optional[int]
    frame: Rect
    role: str = "window"
    bundle: str = ""

    @property
    def key(self) -> str:
        return f"{self.bundle or f'pid:{self.pid}'}|{self.role or 'window'}"


@dataclass
class Source:
    """Where the window's pictures come from: one capture stream's ring, of
    one display (its id, its top-left in global points) whose size in points
    *size_points* reads NOW. *ensure* (optional) starts the stream when no
    stream in this process writes the ring."""

    ring: bytes
    display_id: int
    origin: Tuple[float, float]
    size_points: Callable[[], Tuple[float, float]]
    ensure: Optional[Callable[[], Awaitable[bool]]] = None
    reader: Any = None                  # an open ShmFrameReader of *ring* (made on first use)


# ------------------------------------------------------------------ geometry
class _Projection:
    """The window's box in a frame's pixels, at that frame's own scale: the
    display's size in points is read again when the frame's pixel size or
    backing scale changes (a resolution or scale change is never projected
    at the scale before it)."""

    def __init__(self, source: Source, size_points: Tuple[float, float]) -> None:
        self.source = source
        self.points = size_points
        self._pixels: Optional[Tuple[int, int]] = None
        self._scale = 0.0
        self.rescaled = False

    def geometry(self, change: Any) -> Optional[CaptureGeometry]:
        pixels = tuple(change.source_size) if all(change.source_size) else tuple(change.size)
        if not all(pixels):
            return None
        self.rescaled = False
        if self._pixels is not None and (pixels != self._pixels or (change.scale_factor and self._scale
                                                                    and change.scale_factor != self._scale)):
            self.rescaled = True
            self.points = self.source.size_points()
        self._pixels = pixels  # type: ignore[assignment]
        self._scale = float(change.scale_factor or self._scale)
        if self.points[0] <= 0 or self.points[1] <= 0:
            return None
        return CaptureGeometry(display_id=self.source.display_id, origin=self.source.origin, size=self.points,
                               pixels=pixels)  # type: ignore[arg-type]


def _clip(rect: Sequence[float], box: Box) -> Optional[Box]:
    left, top = max(box[0], int(rect[0])), max(box[1], int(rect[1]))
    right = min(box[2], int(-(-(rect[0] + rect[2]) // 1)))
    bottom = min(box[3], int(-(-(rect[1] + rect[3]) // 1)))
    return (left, top, right, bottom) if right > left and bottom > top else None


def _area(box: Box) -> int:
    return max(0, box[2] - box[0]) * max(0, box[3] - box[1])


def overlap(a: Rect, b: Rect) -> float:
    """Intersection over union of two rects (x, y, w, h)."""
    ix = max(0.0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = a[2] * a[3] + b[2] * b[3] - inter
    return inter / union if union > 0 else 0.0


def in_window(change: Any, geometry: Optional[CaptureGeometry], frame: Optional[Rect],
              max_fraction: float) -> Tuple[str, List[Rect]]:
    """What *change* (one committed frame's account) did to the window at
    *frame* (global points; None: the whole display counts):

    - ``(NOTHING, [])`` -- a heartbeat, or every changed region is outside it;
    - ``(CHANGE, [])`` -- a region of more than *max_fraction* of the window,
      or a frame that did not say where it changed (counted as changed
      everywhere), or a window that cannot be projected;
    - ``(NOISE, rects)`` -- only small regions: *rects* in points relative to
      the window's top-left, for the caller to tell flicker from a change.
    """
    if not change.changed:
        return NOTHING, []
    if not change.localized or geometry is None:
        return CHANGE, []
    if frame is None:
        return (CHANGE, []) if change.dirty else (NOTHING, [])
    box = geometry.to_pixels(frame)
    if box is None:
        return NOTHING, []                          # the window is not on this display's picture
    window_area = _area(box)
    small: List[Rect] = []
    sx, sy = geometry.pixels_per_point
    for rect in change.dirty:
        clipped = _clip(rect, box)
        if clipped is None:
            continue
        if _area(clipped) > max_fraction * window_area:
            return CHANGE, []
        small.append(((clipped[0] / sx + geometry.origin[0]) - frame[0],
                      (clipped[1] / sy + geometry.origin[1]) - frame[1],
                      (clipped[2] - clipped[0]) / sx, (clipped[3] - clipped[1]) / sy))
    return (NOISE, small) if small else (NOTHING, [])


# ------------------------------------------------------------------ what is learned
def _state_dir() -> Path:
    raw = (os.environ.get("JARVIS_WINDOW_SETTLE_STATE_DIR") or "").strip()
    if raw:
        return Path(raw).expanduser()
    return _sd.get().data_dir / "vision"


class FlickerBook:
    """Places in a window (points from its top-left, by (app, window role))
    where a small region keeps changing on its own: kept across runs in one
    JSON file (atomic write, readable by this user only)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        try:
            raw = json.loads(path.read_text())
        except (OSError, ValueError):
            raw = {}
        self._places: Dict[str, List[List[float]]] = {}
        for key, places in (raw.items() if isinstance(raw, dict) else ()):
            kept = [[float(v) for v in p] for p in places or ()
                    if isinstance(p, list) and len(p) == 5 and all(isinstance(v, (int, float)) for v in p)]
            if kept:
                self._places[str(key)] = kept

    def known(self, key: str, rect: Rect, overlap_min: float, repeats: int) -> bool:
        with self._lock:
            return any(p[4] >= repeats and overlap(tuple(p[:4]), rect) >= overlap_min  # type: ignore[arg-type]
                       for p in self._places.get(key, ()))

    def note(self, key: str, rect: Rect, hits: int, overlap_min: float, keep: int) -> None:
        """*rect* was seen changing on its own *hits* times in one place."""
        with self._lock:
            places = self._places.setdefault(key, [])
            for place in places:
                if overlap(tuple(place[:4]), rect) >= overlap_min:  # type: ignore[arg-type]
                    place[4] = max(place[4], float(hits))
                    break
            else:
                places.append([float(v) for v in rect] + [float(hits)])
            places.sort(key=lambda p: -p[4])
            del places[keep:]

    def save(self) -> None:
        with self._lock:
            data = {k: v for k, v in self._places.items() if v}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
            os.chmod(tmp, 0o600)
            tmp.replace(self.path)
        except OSError as exc:
            logger.debug("[WindowSettle] the flicker learned could not be kept (%s): %s", self.path, exc)


_STORES: Dict[str, Any] = {}


def _timing() -> Any:
    if "timing" not in _STORES:
        from backend.core.adaptive_poll import LearnedStore
        _STORES["timing"] = LearnedStore(_state_dir() / "window_settle_timing.json")
    return _STORES["timing"]


def _flicker() -> FlickerBook:
    if "flicker" not in _STORES:
        _STORES["flicker"] = FlickerBook(_state_dir() / "window_flicker.json")
    return _STORES["flicker"]


def reset_for_tests() -> None:
    _STORES.clear()


def _bound(learned: Any, initial: float, min_samples: int) -> float:
    return float(learned.bound()) if learned.count >= min_samples else float(initial)


# ------------------------------------------------------------------ presence
_PRESENCE_OUTCOME = {"closed": WINDOW_CLOSED, "minimized": WINDOW_MINIMIZED, "hidden": WINDOW_HIDDEN,
                     "off_space": WINDOW_OFF_SPACE}

PresenceFn = Callable[[Target], Awaitable[Any]]


async def _presence_now(target: Target) -> Any:
    from backend.core import window_presence
    from backend.ghost_hands.silent_actuator import SilentActuator

    return await window_presence.of(SilentActuator.get_instance(), pid=target.pid, app="",
                                    window_id=target.window_id, frame=tuple(int(v) for v in target.frame))


def main_display_source(ensure: Optional[Callable[[], Awaitable[bool]]] = None) -> Optional[Source]:
    """The main display's capture stream as a :class:`Source` -- the ring its
    pictures are read from first -- or None off macOS. *ensure* starts the
    stream when none writes the ring (the vision loop passes its owner's);
    without it a settle is watched only while the stream already runs."""
    import sys

    if sys.platform != "darwin":
        return None
    from backend.vision.shm_frame_reader import SHM_NAME

    def main_display() -> Tuple[float, float]:
        # Read NOW, not cached: a resolution or scale change is a new size.
        import Quartz
        bounds = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())
        return float(bounds.size.width), float(bounds.size.height)

    display = 0
    try:
        import Quartz
        display = int(Quartz.CGMainDisplayID())
    except Exception:  # noqa: BLE001 -- informative only
        pass
    return Source(ring=SHM_NAME, display_id=display, origin=(0.0, 0.0), size_points=main_display, ensure=ensure)


# ------------------------------------------------------------------ one settle
class Settler:
    """One action's settle: armed BEFORE the action (so a frame committed
    while it was being made is counted), awaited after it."""

    def __init__(self, source: Optional[Source], target: Optional[Target], *, why: str = "",
                 watch: Any = None, desk: Any = None, presence: Optional[PresenceFn] = None,
                 settings: Optional[Mapping[str, Any]] = None, timing: Any = None,
                 flicker: Optional[FlickerBook] = None, projection: Optional[_Projection] = None) -> None:
        self.source, self.target, self._why = source, target, why
        self._watch, self._desk, self._presence = watch, desk, presence
        self.settings = dict(settings or {})
        self._timing, self._projection = timing, projection
        self._flicker: Any = flicker
        self._mark = int(source.reader.counter()) if source is not None and source.reader is not None else 0
        self._generation = int(watch.generation) if watch is not None else 0   # wakes up to arming
        self._t0 = time.monotonic()

    @property
    def watchable(self) -> bool:
        return self._watch is not None and self.target is not None

    async def settled(self, max_s: float) -> Settled:
        """Wait until the target window has settled, did not change, ended,
        or *max_s* (from when this was armed) has passed."""
        if not self.watchable:
            return Settled(UNWATCHABLE, self._why or "no capture stream in this process sees the window")
        target, settings = self.target, self.settings
        assert target is not None
        key = target.key
        min_samples = int(settings["learned_min_samples"])
        first_learned = self._timing.get(f"{key}|first_change")
        quiet_learned = self._timing.get(f"{key}|quiet")
        first_s = _bound(first_learned, float(settings["first_change_initial_s"]), min_samples)
        quiet_s = _bound(quiet_learned, float(settings["quiet_initial_s"]), min_samples)
        deadline = self._t0 + float(max_s)
        frame: Optional[Rect] = tuple(float(v) for v in target.frame)  # type: ignore[assignment]
        counter = self._mark
        generation = self._generation                # a commit during the action wakes the first wait
        seen_alone: List[List[Any]] = []            # [rect, hits] of small regions this settle
        moved, last_change, changes, noise = False, 0.0, 0, 0

        def done(outcome: str, why: str = "") -> Settled:
            waited = time.monotonic() - self._t0
            result = Settled(outcome, why, moved, round(waited, 4), changes, noise)
            logger.info("[WindowSettle] %s: %s after %.3fs (%d change%s, %d flicker)%s", key, outcome, waited,
                        changes, "" if changes == 1 else "s", noise, f": {why}" if why else "")
            return result

        while True:
            now = time.monotonic()
            decide_at = (last_change + quiet_s) if moved else (self._t0 + first_s)
            if now >= deadline:
                self._save()
                return done(STILL_CHANGING if moved else UNCHANGED,
                            f"{float(max_s):g}s passed" if moved else "")
            if now >= decide_at:
                self._save()
                return done(SETTLED if moved else UNCHANGED)
            waits: List["asyncio.Future[Any]"] = [self._watch.waiter(generation)]
            if self._desk is not None:
                waits.append(asyncio.ensure_future(self._desk.changed.wait()))
            try:
                await asyncio.wait(waits, timeout=max(0.0, min(decide_at, deadline) - now),
                                   return_when=asyncio.FIRST_COMPLETED)
            finally:
                for w in waits:
                    if not w.done():
                        w.cancel()
            woke_at = time.monotonic()
            if self._watch.ended:
                self._save()
                return done(STREAM_ENDED, self._watch.ended)
            if self._desk is not None and self._desk.changed.is_set():
                kinds = self._desk.take()
                verdict = await self._presence(target) if self._presence is not None else None
                state = getattr(verdict, "state", "unknown")
                if state in _PRESENCE_OUTCOME:
                    self._save()
                    return done(_PRESENCE_OUTCOME[state], getattr(verdict, "why", ""))
                new_frame = getattr(verdict, "frame", None)
                if state == "present" and new_frame and tuple(float(v) for v in new_frame) != frame:
                    frame = tuple(float(v) for v in new_frame)  # type: ignore[assignment]
                    target.frame = frame  # type: ignore[assignment]
                    moved, last_change, changes = self._changed(moved, last_change, woke_at, changes,
                                                                first_learned, quiet_learned)
                if "window_created" in kinds:
                    # A window of the app appeared (a dialog, a new document): its
                    # drawing anywhere on the display is this action's effect.
                    frame = None
                    moved, last_change, changes = self._changed(moved, last_change, woke_at, changes,
                                                                first_learned, quiet_learned)
            if self._watch.generation == generation:
                continue
            generation = self._watch.generation
            got = self.source.reader.changes_since(counter) if self.source and self.source.reader else None
            if got is None:
                continue
            counter = got.counter
            verdict_now = CHANGE if got.lapped else NOTHING
            small: List[Rect] = []
            for change in got.changes:
                if verdict_now == CHANGE:
                    break
                geometry = self._projection.geometry(change) if self._projection is not None else None
                kind, rects = in_window(change, geometry, frame, float(settings["flicker_max_window_fraction"]))
                if self._projection is not None and self._projection.rescaled:
                    kind = CHANGE                               # a new scale: the window is drawn anew
                if kind == CHANGE:
                    verdict_now = CHANGE
                elif kind == NOISE:
                    small.extend(rects)
            if verdict_now != CHANGE and small:
                verdict_now = self._small(key, small, seen_alone)
                noise += verdict_now == NOISE
            if verdict_now == CHANGE:
                moved, last_change, changes = self._changed(moved, last_change, woke_at, changes,
                                                            first_learned, quiet_learned)

    def _changed(self, moved: bool, last_change: float, at: float, changes: int, first_learned: Any,
                 quiet_learned: Any) -> Tuple[bool, float, int]:
        if moved:
            quiet_learned.observe(at - last_change)
        else:
            first_learned.observe(at - self._t0)
        return True, at, changes + 1

    def _small(self, key: str, rects: List[Rect], seen_alone: List[List[Any]]) -> str:
        """Small regions only: NOISE when every one is flicker (known for this
        window, or seen alone in its place often enough this settle), else CHANGE."""
        settings = self.settings
        overlap_min, repeats = float(settings["flicker_overlap"]), int(settings["flicker_repeats"])
        verdict = NOISE
        for rect in rects:
            if self._flicker.known(key, rect, overlap_min, repeats):
                continue
            place = next((p for p in seen_alone if overlap(p[0], rect) >= overlap_min), None)
            if place is None:
                seen_alone.append([rect, 1])
                verdict = CHANGE                            # once: a change (a box ticked)
                continue
            place[1] += 1
            if place[1] >= repeats:
                self._flicker.note(key, rect, place[1], overlap_min, int(settings["flicker_max_per_window"]))
            else:
                verdict = CHANGE
        return verdict

    def _save(self) -> None:
        for store in (self._timing, self._flicker):
            try:
                store.save()
            except Exception as exc:  # noqa: BLE001 -- what was learned is kept when it can be
                logger.debug("[WindowSettle] not kept: %s", exc)


def _reader_for(source: Source) -> Tuple[Any, str]:
    if source.reader is None:
        from backend.vision.shm_frame_reader import ShmFrameReader
        reader = ShmFrameReader(source.ring)
        if not reader.open():
            return None, f"the ring {source.ring.decode()} cannot be read: {reader.last_error}"
        source.reader = reader
    return source.reader, ""


@asynccontextmanager
async def arming(source: Optional[Source], target: Optional[Target], *,
                 settings: Optional[Mapping[str, Any]] = None, presence: Optional[PresenceFn] = None,
                 desk: Any = None, timing: Any = None, flicker: Optional[FlickerBook] = None
                 ) -> AsyncIterator[Settler]:
    """A :class:`Settler` for an action about to be made in *target*'s window,
    seen through *source*, for the duration of the ``async with``: the action
    is made inside it, then ``await settler.settled(max_s)``. Never raises for
    want of a stream: the settler then says UNWATCHABLE (and why)."""
    from backend.vision import ring_commits

    if source is None or target is None:
        yield Settler(None, None, why="no capture stream or no target window to watch")
        return
    watch = ring_commits.watch(source.ring)
    if watch is None and source.ensure is not None:
        try:
            await source.ensure()
        except Exception as exc:  # noqa: BLE001 -- not started: said below
            logger.debug("[WindowSettle] the stream of %s did not start: %s", source.ring.decode(), exc)
        watch = ring_commits.watch(source.ring)
    if watch is None:
        yield Settler(None, None, why=f"no stream in this process writes {source.ring.decode()}")
        return
    try:
        settings = dict(settings or policy())
        timing = timing if timing is not None else _timing()
        flicker = flicker if flicker is not None else _flicker()
        reader, why = _reader_for(source)
        points = await asyncio.to_thread(source.size_points) if reader is not None else (0.0, 0.0)
    except Exception as exc:  # noqa: BLE001 -- a settle that cannot be armed is said, never a failed action
        reader, why, points = None, f"the settle could not be armed ({type(exc).__name__}: {exc})", (0.0, 0.0)
    if reader is None:
        yield Settler(None, None, why=why)
        return
    projection = _Projection(source, points)
    owned_desk = None
    if desk is None and target.pid:
        from backend.core.window_presence import DeskEvents
        owned_desk = DeskEvents([target.pid])
        desk = await owned_desk.__aenter__()
    try:
        yield Settler(source, target, watch=watch, desk=desk, presence=presence or _presence_now,
                      settings=settings, timing=timing, flicker=flicker, projection=projection)
    finally:
        if owned_desk is not None:
            await owned_desk.__aexit__(None, None, None)


__all__ = ["CHANGE", "FlickerBook", "NOISE", "NOTHING", "SETTLED", "STILL_CHANGING", "STREAM_ENDED", "Settled",
           "Settler", "Source", "TERMINAL", "Target", "UNCHANGED", "UNWATCHABLE", "WINDOW_CLOSED", "WINDOW_HIDDEN",
           "WINDOW_MINIMIZED", "WINDOW_OFF_SPACE", "arming", "in_window", "main_display_source", "overlap", "policy",
           "reset_for_tests"]

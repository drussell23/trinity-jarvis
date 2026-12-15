"""stream_supervisor -- the ONE owner of a capture stream's liveness and its restarts.

Before: the capture loop waited for its next frame with no bound, so a stream
that went silent was judged only when a reader happened to look -- and only
the ghost display's reader looked (``ghost_sight`` marked a wedged stream
failed so the next lease started another). A window on a Space not showing
gets no frames at all, which looked the same as a wedge (2026-12-14, the
benchmark's blind run: 14 of 14 changes never delivered).

Now the pipeline that owns the stream supervises it, for every kind of stream,
through four phases::

    ACTIVE <-> PAUSED_OFFSCREEN          (the target is not where it can be seen)
    ACTIVE  -> STALLED_RECOVERING -> ACTIVE   (wedged while seen: a new session)
    any     -> TERMINATED              (stopped by the user, not authorised,
                                        the target gone, or too many restarts)

* A wait for the next frame is bounded by what the stream has needed before
  (``StreamLiveness.expected_gap_s``: learned from its own deliveries, idle
  ones included), within ``sight.liveness``'s floor and cap -- then the
  stream is ASKED (``StreamLiveness.check``), never judged on a number alone.
* Whether the target can be seen is asked of a probe of its own kind
  (:class:`WindowProbe`, :class:`DisplayProbe`, :class:`VirtualDisplayProbe`,
  chosen once by :func:`probe_for`): the phase machine has no branch on kind.
  A Space switch never pauses the virtual display, which no Space hides.
* A restart happens only for a stream wedged while its target is seen and
  quiet past ``sight.liveness.stall_floor_s``; it is paced and said through
  ``recurring_failure`` (K6), and refused (:meth:`StreamSupervisor.preflight`)
  when no reader holds the stream any more or memory is at the policy's
  deferring level. Each new session bumps :attr:`StreamSupervisor.epoch`, so a
  reader can drop a frame from before it.
* Readers never mark a stream failed: they read :attr:`StreamSupervisor.phase`
  and may ask for a check now (:meth:`StreamSupervisor.request_probe`, which
  changes nothing by itself).
"""
from __future__ import annotations

import asyncio
import enum
import logging
import random
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, Mapping, Optional

logger = logging.getLogger(__name__)

SECTION = "sight"
SITE = "frame_pipeline.stream"


class Phase(str, enum.Enum):
    ACTIVE = "active"
    PAUSED_OFFSCREEN = "paused_offscreen"
    STALLED_RECOVERING = "stalled_recovering"
    TERMINATED = "terminated"


class StreamStalled(RuntimeError):
    """A session ended because its stream wedged while its target was seen: start another."""


class StreamTerminated(RuntimeError):
    """The stream must not be started again (``str()`` says why)."""


@dataclass(frozen=True)
class Seen:
    """What a probe says of its target: visible (None: cannot tell), or gone for good."""
    visible: Optional[bool]
    gone: bool = False
    why: str = ""


@dataclass(frozen=True)
class Settings:
    wait_floor_s: float
    wait_cap_s: float
    stall_floor_s: float
    healthy_reset_s: float
    max_consecutive_restarts: int
    defer_pressure_level: int


_NUMBERS = ("wait_floor_s", "wait_cap_s", "stall_floor_s", "healthy_reset_s")
_COUNTS = ("max_consecutive_restarts", "defer_pressure_level")


def settings(raw: Optional[Mapping[str, Any]] = None) -> Settings:
    """``sight.liveness`` from the policy file. Raises ``ValueError`` naming what is missing or
    not usable: a supervisor without its bounds does not guess them."""
    if raw is None:
        from backend.core import policy_file
        raw = (policy_file.section(SECTION) or {}).get("liveness") or {}
    given: Mapping[str, Any] = raw
    try:
        found: Dict[str, Any] = {k: float(given[k]) for k in _NUMBERS}
        found.update({k: int(given[k]) for k in _COUNTS})
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"{SECTION}.liveness needs {', '.join(_NUMBERS + _COUNTS)}: {exc}") from None
    if min(found.values()) <= 0 or found["wait_floor_s"] > found["wait_cap_s"]:
        raise ValueError(f"{SECTION}.liveness: every value positive, wait_floor_s <= wait_cap_s")
    return Settings(**found)


# -- whether the target can be seen ------------------------------------------------------------

class WindowProbe:
    """A window, by its window server id: gone when the server no longer lists it; not visible
    when it is off screen (another Space, minimized) or wholly covered by opaque windows above it."""

    def __init__(self, window_id: int, read: Optional[Callable[[], Any]] = None,
                 exists: Optional[Callable[[int], bool]] = None) -> None:
        self.window_id = int(window_id)
        self._read, self._exists = read or _onscreen_windows, exists or _exists

    def seen(self) -> Seen:
        listed = self._read()
        if listed is None:
            return Seen(None, why="the window server could not be read")
        order = [int(info.get("kCGWindowNumber", 0)) for info in listed]
        if self.window_id not in order:
            return Seen(False, gone=not self._exists(self.window_id), why="the window is not on screen")
        above = listed[:order.index(self.window_id)]
        mine = _bounds(listed[order.index(self.window_id)])
        if covered(mine, [_bounds(info) for info in above if _opaque(info)]):
            return Seen(False, why="the window is covered by windows above it")
        return Seen(True)


class DisplayProbe:
    """A user's display: gone when the desktop no longer lists it; not visible while the screens sleep."""

    def __init__(self, display_id: int, state: Optional[Callable[[], Any]] = None) -> None:
        self.display_id = int(display_id)
        self._state = state or _desktop_state

    def seen(self) -> Seen:
        state = self._state()
        if state is None or not getattr(state, "displays", ()):
            return Seen(None, why="the displays are not known")
        if self.display_id and not any(_display_id(d) == self.display_id for d in state.displays):
            return Seen(False, gone=True, why=f"display {self.display_id} is gone")
        if getattr(state, "screens_asleep", False):
            return Seen(False, why="the screens are asleep")
        return Seen(True)


class VirtualDisplayProbe(DisplayProbe):
    """JARVIS's own display: no Space hides it and no person looks at it, so only its
    disappearance counts -- a Space switch or the user's screens sleeping never pauses it."""

    def seen(self) -> Seen:
        state = self._state()
        if state is None or not getattr(state, "displays", ()):
            return Seen(None, why="the displays are not known")
        if not any(_display_id(d) == self.display_id for d in state.displays):
            return Seen(False, gone=True, why=f"JARVIS's display {self.display_id} is gone")
        return Seen(True)


def probe_for(window_id: int, display_id: int, state: Optional[Callable[[], Any]] = None) -> Any:
    """The probe for a stream's target, chosen once (the supervisor never asks which kind)."""
    if int(window_id or 0) > 0:
        return WindowProbe(window_id)
    reader = state or _desktop_state
    current = reader()
    jarviss = getattr(type(current), "is_jarviss", None) if current is not None else None
    for display in getattr(current, "displays", ()) or ():
        if _display_id(display) == int(display_id or 0) and jarviss is not None and jarviss(display):
            return VirtualDisplayProbe(display_id, reader)
    return DisplayProbe(display_id, reader)


def covered(box: Optional[tuple], above: Any) -> bool:
    """Whether the rectangles *above* together cover every point of *box* (axis-aligned)."""
    if box is None or box[2] <= 0 or box[3] <= 0:
        return False
    rects = [r for r in above if r is not None and r[2] > 0 and r[3] > 0]
    xs = sorted({box[0], box[0] + box[2], *[min(max(v, box[0]), box[0] + box[2])
                                             for r in rects for v in (r[0], r[0] + r[2])]})
    ys = sorted({box[1], box[1] + box[3], *[min(max(v, box[1]), box[1] + box[3])
                                             for r in rects for v in (r[1], r[1] + r[3])]})
    for x0, x1 in zip(xs, xs[1:]):
        for y0, y1 in zip(ys, ys[1:]):
            cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
            if not any(r[0] <= cx < r[0] + r[2] and r[1] <= cy < r[1] + r[3] for r in rects):
                return False
    return True


def _bounds(info: Mapping[str, Any]) -> Optional[tuple]:
    b = info.get("kCGWindowBounds") or {}
    try:
        return tuple(float(b[k]) for k in ("X", "Y", "Width", "Height"))
    except (KeyError, TypeError, ValueError):
        return None


def _opaque(info: Mapping[str, Any]) -> bool:
    return int(info.get("kCGWindowLayer", 0) or 0) >= 0 and float(info.get("kCGWindowAlpha", 1.0) or 0.0) >= 1.0


def _display_id(display: Any) -> int:
    try:
        return int((display or {}).get("id") or 0)
    except (TypeError, ValueError, AttributeError):
        return 0


def _onscreen_windows() -> Optional[list]:
    """The window server's on-screen windows, front to back; None when it cannot be read."""
    try:
        import Quartz
        return list(Quartz.CGWindowListCopyWindowInfo(
            Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
            Quartz.kCGNullWindowID) or [])
    except Exception:  # noqa: BLE001 -- not readable: the probe says it cannot tell
        return None


def _exists(window_id: int) -> bool:
    """Whether the window server still has *window_id* at all (on any Space, minimized or not)."""
    try:
        import Quartz
        found = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionIncludingWindow, int(window_id)) or []
        return any(int(info.get("kCGWindowNumber", 0)) == int(window_id) for info in found)
    except Exception:  # noqa: BLE001 -- cannot tell: never call it gone on no evidence
        return True


def _desktop_state() -> Any:
    try:
        from backend.core import desktop_watch
        return desktop_watch.get_desktop_watch().state
    except Exception:  # noqa: BLE001 -- no watcher here: the probe cannot tell
        return None


def pressure_level() -> Optional[int]:
    """The kernel's memory pressure level now (1 normal, 2 warn, 4 critical), from the memory
    observer's own platform reading; None where it cannot be read."""
    try:
        from backend.core.sovereign_observer import platform_backend
        backend, _ = platform_backend.load()
        return int(backend.memory()["pressure_level"]) if backend is not None else None
    except Exception:  # noqa: BLE001 -- unread: the pre-flight does not defer on no evidence
        return None


# -- the phase machine ---------------------------------------------------------------------------

class MemoryDeferred(RuntimeError):
    """A restart waits: memory is at the policy's deferring level (said through K6)."""


class StreamSupervisor:
    """One stream's phase, its restarts and its epoch. The capture pipeline is its only writer:
    it runs each session through :meth:`supervise` and waits for each frame through :meth:`next_wake`.
    Time and waiting are injected (*clock_ns*, *wait_for*, *sleep*), so it is tested without a clock."""

    def __init__(self, probe: Any, *, bounds: Optional[Settings] = None, clock_ns: Callable[[], int] = time.monotonic_ns,
                 wait_for: Callable[..., Any] = asyncio.wait_for, sleep: Callable[[float], Any] = asyncio.sleep,
                 pressure: Callable[[], Optional[int]] = pressure_level, note: Optional[Callable[..., float]] = None,
                 rng: Optional[random.Random] = None) -> None:
        self.probe, self._bounds = probe, bounds if bounds is not None else settings()
        self._clock_ns, self._wait_for, self._sleep, self._pressure = clock_ns, wait_for, sleep, pressure
        self._note, self._rng = note or _k6_note, rng or random.Random()
        self.phase, self.why, self.epoch, self.restarts = Phase.ACTIVE, "", 0, 0
        self.wake = asyncio.Event()
        self._last_wake_ns = self._healthy_since_ns = clock_ns()
        self._probe_due = False
        self._judged: Optional["asyncio.Future[Phase]"] = None
        self._last_delay = 0.0

    # -- what readers may ask ------------------------------------------------------------------

    @property
    def readable(self) -> bool:
        """Whether the stream's newest frame is the screen now (ACTIVE: delivering, or idle and alive)."""
        return self.phase is Phase.ACTIVE

    def request_probe(self) -> "asyncio.Future[Phase]":
        """Ask the supervisor to judge the stream now; the phase it settles on. Changes nothing
        by itself (the supervisor judges, as on a quiet wait), and callers before the judgement
        share one: asking twice asks once."""
        if self.phase is Phase.TERMINATED:
            return _settled(self.phase)
        if self._judged is None or self._judged.done():
            self._judged = asyncio.get_running_loop().create_future()
        self._probe_due = True
        self.wake.set()
        return self._judged

    # -- the session's wait --------------------------------------------------------------------

    def wait_s(self, expected: Optional[float]) -> float:
        """How long to wait for the next wake: what the stream has needed, within the policy's
        floor and cap (the cap before anything is learned)."""
        b = self._bounds
        return b.wait_cap_s if expected is None else min(b.wait_cap_s, max(b.wait_floor_s, float(expected)))

    async def next_wake(self, liveness: Any) -> None:
        """Return at the stream's next wake. A quiet wait, or a reader's request, is judged
        (:meth:`judge`): it may pause, or end the session (StreamStalled, StreamTerminated)."""
        while True:
            try:
                await self._wait_for(self.wake.wait(), timeout=self.wait_s(liveness.expected_gap_s()))
            except asyncio.TimeoutError:
                await self.judge(liveness)
                continue
            self.wake.clear()
            if self._probe_due:
                await self.judge(liveness)
            return

    def delivered(self) -> None:
        """The stream delivered (frame or idle beat): ACTIVE; a streak of restarts is forgotten
        once the stream has delivered for ``healthy_reset_s`` since its last start."""
        now = self._clock_ns()
        self._last_wake_ns = now
        if self.phase is not Phase.TERMINATED:
            self._enter(Phase.ACTIVE, "")
        if self.restarts and now - self._healthy_since_ns >= self._bounds.healthy_reset_s * 1e9:
            self.restarts, self._last_delay = 0, 0.0

    async def judge(self, liveness: Any) -> None:
        """Ask the stream (``liveness.check``) and its target (the probe): ACTIVE, PAUSED_OFFSCREEN,
        or -- wedged while seen and quiet past ``stall_floor_s`` -- StreamStalled; gone or stopped
        for good, StreamTerminated. Answers every reader that asked."""
        self._probe_due = False
        try:
            self._settle(await liveness.check(), self.probe.seen())
        finally:
            self._answer()

    def _answer(self) -> None:
        """Tell every reader waiting on a judgement the phase now (never left waiting)."""
        if self._judged is not None and not self._judged.done():
            self._judged.set_result(self.phase)

    def _settle(self, verdict: Any, seen: Seen) -> None:
        if getattr(verdict, "terminal", False):
            raise self._terminate(verdict.reason)
        if seen.gone:
            raise self._terminate(seen.why)
        if getattr(verdict, "alive", False):
            self._enter(Phase.ACTIVE, "")
            return
        if seen.visible is False:
            self._enter(Phase.PAUSED_OFFSCREEN, seen.why)
            return
        quiet_s = (self._clock_ns() - self._last_wake_ns) / 1e9
        if getattr(verdict, "recoverable", False) and quiet_s >= self._bounds.stall_floor_s:
            self._enter(Phase.STALLED_RECOVERING, verdict.reason)
            raise StreamStalled(verdict.reason)

    # -- sessions and restarts -----------------------------------------------------------------

    async def supervise(self, session: Callable[[], Awaitable[None]], wanted: Callable[[], bool]) -> None:
        """Run *session* until it ends on its own; a stalled one is started again (paced, checked
        first). Raises StreamTerminated when the stream must not run again."""
        while True:
            self._last_wake_ns = self._healthy_since_ns = self._clock_ns()
            try:
                await session()
                return
            except StreamStalled as exc:
                await self._recover(exc, wanted)
            finally:
                self._answer()

    async def _recover(self, exc: StreamStalled, wanted: Callable[[], bool]) -> None:
        if self.restarts >= self._bounds.max_consecutive_restarts:
            raise self._terminate(f"restarted {self.restarts} times in a row and still stalls: {exc}")
        self.restarts += 1
        await self._sleep(self._paced(exc))
        await self.preflight(wanted)
        self.epoch += 1

    def _paced(self, exc: BaseException) -> float:
        """The wait before a restart: K6's backoff for the streak (said there), decorrelated by
        jitter between it and three times the last wait, never past K6's own ceiling."""
        base = max(0.0, float(self._note(exc, site=SITE)))
        ceiling = _k6_ceiling(base)
        self._last_delay = min(ceiling, self._rng.uniform(base, max(base, 3.0 * self._last_delay)))
        return self._last_delay

    async def preflight(self, wanted: Callable[[], bool]) -> None:
        """Before a restart: no reader holds the stream -> TERMINATED at once; memory at the policy's
        deferring level -> wait (said through K6) and ask again. The privacy scope is re-resolved by
        the new session's own start (the stream is never restarted with the old one)."""
        while True:
            if not wanted():
                raise self._terminate("no reader holds the stream any more")
            level = self._pressure()
            if level is None or level < self._bounds.defer_pressure_level:
                return
            delay = self._note(MemoryDeferred(f"memory pressure level {level}"), site=SITE)
            await self._sleep(max(float(delay), self._bounds.wait_floor_s))

    def _enter(self, phase: Phase, why: str) -> None:
        if phase is not self.phase:
            logger.info("[StreamSupervisor] %s -> %s%s", self.phase.value, phase.value, f": {why}" if why else "")
        self.phase, self.why = phase, why

    def _terminate(self, why: str) -> StreamTerminated:
        self._enter(Phase.TERMINATED, why)
        logger.warning("[StreamSupervisor] terminated site=%s epoch=%d restarts=%d why=%s",
                       SITE, self.epoch, self.restarts, why)
        self._answer()
        return StreamTerminated(why)


def _settled(phase: Phase) -> "asyncio.Future[Phase]":
    done = asyncio.get_running_loop().create_future()
    done.set_result(phase)
    return done


def _k6_note(exc: BaseException, *, site: str) -> float:
    from backend.core import recurring_failure
    return recurring_failure.note(exc, site=site)


def _k6_ceiling(floor: float) -> float:
    """K6's longest wait (``recurring_failure.max_backoff_s``); *floor* where K6 has no bounds."""
    from backend.core import recurring_failure
    found = recurring_failure.bounds()
    return max(floor, found.max_backoff_s) if found is not None else floor


_SUPERVISORS: Dict[bytes, StreamSupervisor] = {}


def register(ring: bytes, supervisor: StreamSupervisor) -> None:
    _SUPERVISORS[ring] = supervisor


def unregister(ring: bytes, supervisor: StreamSupervisor) -> None:
    if _SUPERVISORS.get(ring) is supervisor:
        del _SUPERVISORS[ring]


def of(ring: bytes) -> Optional[StreamSupervisor]:
    """The supervisor of the stream writing *ring* in this process, if any (for a reader that does
    not hold the pipeline)."""
    return _SUPERVISORS.get(ring)


__all__ = ["DisplayProbe", "MemoryDeferred", "Phase", "SECTION", "SITE", "Seen", "Settings", "StreamStalled", "StreamSupervisor", "StreamTerminated",
           "VirtualDisplayProbe", "WindowProbe", "covered", "of", "pressure_level", "probe_for", "register", "settings", "unregister"]

"""capture_rate -- how often a capture stream may deliver a frame: one envelope, one governor.

Every ScreenCaptureKit stream (``FramePipeline``) and the sight benchmark read
the rate from here, so they cannot drift apart: the policy's
``vision_loop.capture.envelope``, parsed once per read (:func:`envelope`).

* **The ceiling** (:func:`ceiling_fps`): ``min(active_target_fps, the live
  refresh of the display the stream shows)`` -- a 120 Hz or 144 Hz display is
  held at the target, a 50 Hz one at 50 -- and the policy's
  ``fallback_refresh_hz`` where the display cannot say (0 Hz: a virtual display,
  some scaled modes).
* **The governor** (:class:`CadenceGovernor`): pure and clock-free, so it is
  tested on a virtual clock. It stays at the ceiling except while sustained
  motion (changed frames a second at or above ``high_motion_fps_threshold``
  for ``downshift_dwell_s``) meets strain (on battery, Low Power Mode, or
  thermal at ``strained_thermal`` or hotter): then the floor, until
  ``upshift_dwell_s`` without it. The threshold is at most the floor (checked
  when the policy is read), so a stream held at the floor still reads as
  moving and cannot swing between the two. Under the emergency valve
  (thermal at ``emergency.thermal`` or memory pressure at
  ``emergency.memory_pressure_level``) it drops to ``emergency.fps`` at once;
  leaving it, it steps to the floor first, then up as above.
* **The keeper** (:class:`RateKeeper`): runs one governor for one running
  stream. Each changed frame is a cheap count; it wakes only when the verdict
  may change (a frame that changes it, a power or display event, or the end
  of a dwell) and moves the stream in place (``set_frame_rate``, no restart).
  Every emergency step and every refused change is said through
  ``recurring_failure`` (K6): degradation is never silent.

Nothing here polls: the keeper's only timed wait is the end of a dwell or of
the motion window that is in progress.
"""
from __future__ import annotations

import asyncio
import logging
import math
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Deque, Mapping, NamedTuple, Optional, Tuple

logger = logging.getLogger(__name__)

SITE = "backend/vision/capture_rate.py in RateKeeper"
TARGET, FLOOR, EMERGENCY = "target", "floor", "emergency"
#: macOS's thermal states, coolest first (power_source.THERMAL_STATES).
THERMAL = ("nominal", "fair", "serious", "critical")


class FloorBreach(RuntimeError):
    """A stream was moved below the envelope's floor by the emergency valve (said through K6)."""


class RateNotApplied(RuntimeError):
    """The capture source did not take a rate change (said through K6)."""


# -- the envelope ----------------------------------------------------------------------------------

@dataclass(frozen=True)
class Envelope:
    target_fps: float
    floor_fps: float
    fallback_refresh_hz: float
    skip_idle_frames: bool
    apply_timeout_ms: int
    high_motion_fps: float
    motion_window_s: float
    downshift_dwell_s: float
    upshift_dwell_s: float
    strained_thermal: str
    conditions_max_age_s: float
    emergency_fps: float
    emergency_thermal: str
    emergency_memory_level: int


def _number(found: Mapping[str, Any], key: str, where: str) -> float:
    value = found.get(key) if isinstance(found, Mapping) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise RuntimeError(f"vision_loop.capture.envelope.{where}{key} is not a positive number ({value!r}): "
                           f"the capture stream does not start")
    return float(value)


def _thermal(found: Mapping[str, Any], key: str, where: str) -> str:
    value = found.get(key) if isinstance(found, Mapping) else None
    if value not in THERMAL:
        raise RuntimeError(f"vision_loop.capture.envelope.{where}{key} is not one of {THERMAL} ({value!r}): "
                           f"the capture stream does not start")
    return str(value)


def _section(raw: Optional[Mapping[str, Any]]) -> Mapping[str, Any]:
    if raw is not None:
        return raw
    from backend.core import policy_file
    found = (policy_file.section("vision_loop").get("capture") or {}).get("envelope")
    if not isinstance(found, Mapping):
        raise RuntimeError("vision_loop.capture.envelope is not declared: the capture stream does not start")
    return found


def envelope(raw: Optional[Mapping[str, Any]] = None) -> Envelope:
    """The policy's envelope (*raw*: the section itself, for a caller that has
    it). RuntimeError, saying which setting, when any part is missing or
    breaks a rule the governor relies on (:func:`_checked`)."""
    found = _section(raw)
    gov, emer = found.get("governor") or {}, found.get("emergency") or {}
    skip = found.get("skip_idle_frames")
    if not isinstance(skip, bool):
        raise RuntimeError(f"vision_loop.capture.envelope.skip_idle_frames is not true or false ({skip!r})")
    return _checked(Envelope(
        _number(found, "active_target_fps", ""), _number(found, "active_floor_fps", ""),
        _number(found, "fallback_refresh_hz", ""), skip, int(_number(found, "apply_timeout_ms", "")),
        _number(gov, "high_motion_fps_threshold", "governor."), _number(gov, "motion_window_s", "governor."),
        _number(gov, "downshift_dwell_s", "governor."), _number(gov, "upshift_dwell_s", "governor."),
        _thermal(gov, "strained_thermal", "governor."), _number(gov, "conditions_max_age_s", "governor."),
        _number(emer, "fps", "emergency."), _thermal(emer, "thermal", "emergency."),
        int(_number(emer, "memory_pressure_level", "emergency."))))


def _checked(env: Envelope) -> Envelope:
    """The rules between the numbers: floor <= target; the emergency rate below
    the floor; the motion threshold at most the floor (else a stream held at
    the floor reads as still, steps up, reads as moving again: oscillation)."""
    broken = [why for bad, why in (
        (env.floor_fps > env.target_fps, "active_floor_fps is above active_target_fps"),
        (env.emergency_fps >= env.floor_fps, "emergency.fps is not below active_floor_fps"),
        (env.high_motion_fps > env.floor_fps, "governor.high_motion_fps_threshold is above active_floor_fps"),
    ) if bad]
    if broken:
        raise RuntimeError(f"vision_loop.capture.envelope: {'; '.join(broken)}: the capture stream does not start")
    return env


# -- the ceiling -------------------------------------------------------------------------------------

def ceiling_fps(env: Envelope, refresh_hz: Optional[float]) -> float:
    """The most a stream on a display refreshing at *refresh_hz* may ask for:
    never above the target, never above what the display shows; the policy's
    fallback where the display cannot say (None, 0, or not a number)."""
    said = refresh_hz if isinstance(refresh_hz, (int, float)) and not isinstance(refresh_hz, bool) else 0.0
    hz = float(said) if math.isfinite(said) and said > 0 else env.fallback_refresh_hz
    return min(env.target_fps, hz)


def floor_fps(env: Envelope, ceiling: float) -> float:
    """The floor on a display that refreshes slower than it (a 24 Hz mode): the ceiling."""
    return min(env.floor_fps, ceiling)


def asked(fps: float) -> int:
    """The whole frames a second the capture source is asked for: never above *fps* (59.94 Hz asks 59)."""
    return max(1, int(math.floor(fps + 1e-9)))


# -- the conditions ----------------------------------------------------------------------------------

class Conditions(NamedTuple):
    """What strains the Mac now. Unknown is no strain: a reading that cannot be
    had never moves a stream down."""
    on_battery: bool = False
    low_power: bool = False
    thermal: str = "unknown"
    memory_level: Optional[int] = None


def _hot(state: str, at: str) -> bool:
    return state in THERMAL and THERMAL.index(state) >= THERMAL.index(at)


def strained(env: Envelope, c: Conditions) -> bool:
    return c.on_battery or c.low_power or _hot(c.thermal, env.strained_thermal)


def emergency(env: Envelope, c: Conditions) -> bool:
    return _hot(c.thermal, env.emergency_thermal) or (
        c.memory_level is not None and c.memory_level >= env.emergency_memory_level)


def conditions_from(reading: Any, memory_level: Optional[int]) -> Conditions:
    """A ``power_source.PowerReading`` and a memory pressure level as :class:`Conditions`."""
    source = str(getattr(reading, "source", "unknown"))
    return Conditions(on_battery=source in ("battery", "ups"),
                      low_power=bool(getattr(reading, "low_power_mode", False)),
                      thermal=str(getattr(reading, "thermal", "unknown")), memory_level=memory_level)


def read_conditions() -> Conditions:
    """The conditions now, read natively. Blocking (IOKit, sysctl): off the loop."""
    from backend.core import power_source
    from backend.vision.stream_supervisor import pressure_level
    return conditions_from(power_source.read_native(), pressure_level())


# -- motion --------------------------------------------------------------------------------------------

class MotionMeter:
    """Changed frames a second over the last ``motion_window_s``, from the
    ring's picture counter (``content_seq``): an unchanged delivery is not motion."""

    def __init__(self, window_s: float) -> None:
        self._window_s = float(window_s)
        self._marks: Deque[Tuple[float, int]] = deque()      # (when, frames changed then)
        self._seq: Optional[int] = None

    def observe(self, now: float, seq: int) -> None:
        if self._seq is not None and seq > self._seq:
            self._marks.append((now, seq - self._seq))
        self._seq = seq if self._seq is None or seq > self._seq else self._seq
        self._forget(now)

    def _forget(self, now: float) -> None:
        while self._marks and self._marks[0][0] <= now - self._window_s:
            self._marks.popleft()

    def rate(self, now: float) -> float:
        self._forget(now)
        return sum(n for _, n in self._marks) / self._window_s

    def quiet_at(self) -> Optional[float]:
        """When the oldest counted change leaves the window (the rate can only fall then)."""
        return self._marks[0][0] + self._window_s if self._marks else None


# -- the governor --------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Verdict:
    mode: str
    fps: int
    why: str


class CadenceGovernor:
    """See the module. Pure: every call is given *now*, the motion rate, the
    conditions and the ceiling."""

    def __init__(self, env: Envelope) -> None:
        self.env = env
        self.mode = TARGET
        self._pressing_since: Optional[float] = None   # motion under strain, continuously since
        self._clear_since: Optional[float] = None      # without it, continuously since

    def decide(self, now: float, rate: float, c: Conditions, ceiling: float) -> Verdict:
        if emergency(self.env, c):
            self.mode, self._pressing_since, self._clear_since = EMERGENCY, None, None
        else:
            self._track(now, rate >= self.env.high_motion_fps and strained(self.env, c))
            self.mode = self._next(now)
        return self._verdict(ceiling, rate, c)

    def _track(self, now: float, pressing: bool) -> None:
        if pressing:
            self._clear_since = None
            self._pressing_since = now if self._pressing_since is None else self._pressing_since
        else:
            self._pressing_since = None
            self._clear_since = now if self._clear_since is None else self._clear_since

    def _next(self, now: float) -> str:
        if self.mode == TARGET:
            held = self._pressing_since is not None and now - self._pressing_since >= self.env.downshift_dwell_s
            return FLOOR if held else TARGET
        cleared = self._clear_since is not None and now - self._clear_since >= self.env.upshift_dwell_s
        return TARGET if cleared else FLOOR

    def _verdict(self, ceiling: float, rate: float, c: Conditions) -> Verdict:
        if self.mode == EMERGENCY:
            fps = min(self.env.emergency_fps, ceiling)
            return Verdict(EMERGENCY, asked(fps), f"emergency valve: thermal {c.thermal}, memory level "
                                                  f"{c.memory_level}")
        if self.mode == FLOOR:
            return Verdict(FLOOR, asked(floor_fps(self.env, ceiling)),
                           f"sustained motion ({rate:.0f} changed frames a second) under strain {_strain(c)}")
        return Verdict(TARGET, asked(ceiling), "the envelope's target, held to the display")

    def due(self) -> Optional[float]:
        """When a dwell in progress ends (the verdict may change then without a new input)."""
        if self.mode == TARGET and self._pressing_since is not None:
            return self._pressing_since + self.env.downshift_dwell_s
        if self.mode == FLOOR and self._clear_since is not None:
            return self._clear_since + self.env.upshift_dwell_s
        return None


def _strain(c: Conditions) -> str:
    parts = [name for on, name in ((c.on_battery, "battery"), (c.low_power, "Low Power Mode"),
                                   (c.thermal not in ("nominal", "fair", "unknown"), f"thermal {c.thermal}")) if on]
    return "(" + ", ".join(parts) + ")" if parts else "(none)"


# -- the keeper ----------------------------------------------------------------------------------------

Apply = Callable[[int], Awaitable[bool]]
Read = Callable[[], Awaitable[Any]]


class RateKeeper:
    """One running stream's rate (see the module). *apply* moves the stream
    (True: taken); *refresh* reads the live refresh of the stream's display;
    *conditions* reads :class:`Conditions`. Time is injected (*clock*), and
    each failure goes to *note* (``recurring_failure.note`` by default)."""

    def __init__(self, env: Envelope, *, apply: Apply, refresh: Read, conditions: Read,
                 clock: Callable[[], float] = time.monotonic,
                 note: Optional[Callable[..., float]] = None) -> None:
        self.env, self._apply, self._refresh, self._read_conditions = env, apply, refresh, conditions
        self._clock = clock
        self._note = note if note is not None else _k6
        self.governor, self.meter = CadenceGovernor(env), MotionMeter(env.motion_window_s)
        self.ceiling, self.conditions, self._conditions_at = env.fallback_refresh_hz, Conditions(), -math.inf
        self.applied: Optional[int] = None
        self.changes, self.refused, self.breaches = 0, 0, 0
        self._wake = asyncio.Event()
        self._reread_display = False

    async def first(self) -> int:
        """The rate the stream starts at: the ceiling of its display under the conditions now."""
        self.ceiling = ceiling_fps(self.env, await self._refresh())
        await self._fresh_conditions()
        verdict = self.governor.decide(self._clock(), 0.0, self.conditions, self.ceiling)
        self.applied = verdict.fps
        self._said(verdict)
        return verdict.fps

    def observe(self, seq: int) -> None:
        """A wake of the stream with the ring's picture counter. Cheap: wakes the
        keeper only when the verdict would change or the conditions are stale."""
        now = self._clock()
        self.meter.observe(now, seq)
        stale = now - self._conditions_at >= self.env.conditions_max_age_s
        verdict = self.governor.decide(now, self.meter.rate(now), self.conditions, self.ceiling)
        if stale or verdict.fps != self.applied:
            self._wake.set()

    def nudge(self, *, display: bool = False, conditions: Optional[Conditions] = None) -> None:
        """Something changed outside the stream: its display (*display*), or the
        power (*conditions*, already read)."""
        if conditions is not None:
            self.conditions, self._conditions_at = conditions, self._clock()
        self._reread_display = self._reread_display or display
        self._wake.set()

    async def run(self) -> None:
        """Until cancelled: wait for a wake or the next due moment, then settle the rate."""
        while True:
            await self._wait()
            self._wake.clear()
            await self.settle()

    async def _wait(self) -> None:
        moments = [m for m in (self.governor.due(), self.meter.quiet_at()) if m is not None]
        if not moments:
            await self._wake.wait()
            return
        try:
            await asyncio.wait_for(self._wake.wait(), max(0.0, min(moments) - self._clock()))
        except asyncio.TimeoutError:
            pass

    async def settle(self) -> Verdict:
        """Read what is stale, decide, and move the stream when the verdict differs."""
        if self._reread_display:
            self._reread_display = False
            self.ceiling = ceiling_fps(self.env, await self._refresh())
        await self._fresh_conditions()
        now = self._clock()
        verdict = self.governor.decide(now, self.meter.rate(now), self.conditions, self.ceiling)
        if verdict.fps != self.applied:
            await self._move(verdict)
        return verdict

    async def _fresh_conditions(self) -> None:
        now = self._clock()
        if now - self._conditions_at >= self.env.conditions_max_age_s:   # never read: -inf, so stale
            self.conditions, self._conditions_at = await self._read_conditions(), now

    async def _move(self, verdict: Verdict) -> None:
        if await self._apply(verdict.fps):
            self.applied, self.changes = verdict.fps, self.changes + 1
            self._said(verdict)
            return
        self.refused += 1
        self._note(RateNotApplied(f"{verdict.fps} fps ({verdict.why}) was not taken"), site=SITE)

    def _said(self, verdict: Verdict) -> None:
        logger.info("[CaptureRate] %d fps: %s", verdict.fps, verdict.why)
        if verdict.mode == EMERGENCY:
            self.breaches += 1
            self._note(FloorBreach(f"{verdict.fps} fps, below the floor of {self.env.floor_fps:g}: {verdict.why}"),
                       site=SITE)

    def status(self) -> dict:
        return {"fps": self.applied, "mode": self.governor.mode, "ceiling": self.ceiling,
                "changes": self.changes, "refused": self.refused, "breaches": self.breaches}


@dataclass
class RingHealth:
    """What a faster rate asks of the ring, counted as the stream runs: wakes of
    its reader, reads that lapped (a frame gone before its word was read), and
    seqlock retries (a read that met the writer in its slot and read again)."""
    wakes: int = 0
    laps: int = 0
    reads: int = 0
    retries: int = 0
    retries_max: int = 0

    def read(self, attempts: Any) -> None:
        extra = max(0, int(attempts) - 1) if isinstance(attempts, int) else 0
        self.reads, self.retries = self.reads + 1, self.retries + extra
        self.retries_max = max(self.retries_max, extra)

    def status(self) -> dict:
        return {"wakes": self.wakes, "laps": self.laps, "reads": self.reads, "retries": self.retries,
                "retries_max": self.retries_max}


def _k6(exc: BaseException, *, site: str) -> float:
    from backend.core import recurring_failure
    return recurring_failure.note(exc, site=site)


__all__ = ["Conditions", "CadenceGovernor", "Envelope", "FloorBreach", "MotionMeter", "RateKeeper", "RateNotApplied",
           "RingHealth",
           "Verdict", "asked", "ceiling_fps", "conditions_from", "emergency", "envelope", "floor_fps",
           "read_conditions", "strained"]

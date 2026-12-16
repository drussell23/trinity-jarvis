"""clock -- where a frame's arrival sits beside the refresh it is shown at (operator lock 4).

Every time of a frame is on one clock (``time.monotonic_ns``; the ring's:
``tests/core/test_ring_one_clock_native.py``). A frame's display time is the
scanout the window server SCHEDULED it for, and the capture source hands the
composited frame over up to about one refresh before that. So
``capture_ns - display_time_ns`` is rightly negative at times. How far it may
go either way follows from the display's refresh, asked of the display while
the run is on -- never from a number written here:

    -max_compositor_lead_frames * frame_period_ns
        <= capture_ns - display_time_ns <= max_delivery_lag_ns

Both limits, and the refresh to assume where no display can say, are the
policy's (``sight_bench.clock``).

What rows carry (``None`` or left out when the source did not say when the
frame is displayed):

``compositor_lead_ns``     ``capture_ns - display_time_ns``, signed: what the
                           pipeline did (negative: in the ring before its scanout).
``glass_to_<stage>_ns``    ``max(0, stage_ns - display_time_ns)``: how long after
                           the frame was on the glass a stage was done with it --
                           what a person watching the screen would feel.
"""
from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

from . import settings
from .settings import Refused

OK, EARLY, LATE = "ok", "early_beyond_bound", "late_beyond_bound"


def _envelope() -> Any:
    """The production envelope (``backend.vision.capture_rate``): the benchmark
    judges by the rules the streams run by. :class:`Refused` when it is not declared."""
    from backend.vision import capture_rate

    try:
        return capture_rate.envelope()
    except RuntimeError as exc:
        raise Refused(str(exc)) from None


def refresh_hz(said: Any) -> float:
    """The refresh to judge by, frames a second: what the display *said* (the
    test window asks its own screen), else the envelope's
    ``fallback_refresh_hz`` -- the one the capture streams use where no display can say."""
    if isinstance(said, (int, float)) and not isinstance(said, bool) and said > 0:
        return float(said)
    return _envelope().fallback_refresh_hz


def period_ns(hz: float) -> int:
    """One refresh at *hz* frames a second, in ns."""
    return int(1e9 / hz)


def envelope(hz: float) -> Dict[str, float]:
    """The rate envelope for a display refreshing at *hz*, as the capture streams
    resolve it (``capture_rate.ceiling_fps`` / ``floor_fps``): the target never
    above what the display shows. :class:`Refused` when the policy does not declare it."""
    from backend.vision import capture_rate

    env = _envelope()
    ceiling = capture_rate.ceiling_fps(env, hz)
    return {"active_target_fps": ceiling, "active_floor_fps": capture_rate.floor_fps(env, ceiling)}


def lead_ns(capture_ns: int, display_ns: int) -> Optional[int]:
    """``capture_ns - display_time_ns``, signed; None when either is not known."""
    return int(capture_ns) - int(display_ns) if capture_ns and display_ns else None


def glass(display_ns: int, **stages: int) -> Dict[str, int]:
    """``glass_to_<stage>_ns`` for each stage done (name=when, 0: it was not)
    with a frame displayed at *display_ns*; nothing when that is not known."""
    if not display_ns:
        return {}
    return {f"glass_to_{name}_ns": max(0, int(at) - int(display_ns)) for name, at in stages.items() if at}


def bounds_ns(frame_period_ns: int) -> Tuple[int, int]:
    """The least and the most ``capture_ns - display_time_ns`` may be on a
    display whose refresh takes *frame_period_ns*."""
    lead_frames = settings.number("clock", "max_compositor_lead_frames")
    return -int(lead_frames * frame_period_ns), int(settings.number("clock", "max_delivery_lag_ns"))


def delivered(lead: Optional[int], bounds: Tuple[int, int]) -> str:
    """How a frame's arrival sat inside *bounds* (a frame that does not say
    when it is displayed is not judged)."""
    if lead is None or bounds[0] <= lead <= bounds[1]:
        return OK
    return EARLY if lead < bounds[0] else LATE


__all__ = ["EARLY", "LATE", "OK", "bounds_ns", "delivered", "envelope", "glass", "lead_ns", "period_ns",
           "refresh_hz"]

"""Exercise 117.3 (reference solution): fitting a thrust vector to the envelope, then the slew.

Reimplements fit_envelope (:456-475) and limit_slew (:477-486) of trinity-exosuit
native/src/safety_limiter.cpp at dd8353190d. Vectors are (x, y, z) tuples in newtons, z up. Run:

    pytest docs/architecture/paper_assets/exercises/s117 -k ex_117_3
"""
from __future__ import annotations

import math

MAX_THRUST_N = 2000.0       # max_thrust_n
MIN_THRUST_N = 0.0          # min_thrust_n (engine idle)
MAX_TILT_RAD = 0.6          # max_tilt_rad
SLEW_N_PER_S = 4000.0       # max_thrust_slew_n_per_s

Vec = tuple[float, float, float]


def norm(v: Vec) -> float:
    return math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])


def fit_envelope(thrust: Vec, max_thrust: float = MAX_THRUST_N, max_tilt: float = MAX_TILT_RAD,
                 min_thrust: float = MIN_THRUST_N) -> tuple[Vec, set[str]]:
    """Keep the vertical part (within the magnitude), shrink the horizontal part to fit."""
    limits: set[str] = set()
    up = min(max(thrust[2], 0.0), max_thrust)
    if up != thrust[2]:
        limits.add("tilt" if up == 0.0 else "max_thrust")
    sx, sy = thrust[0], thrust[1]
    by_tilt = up * math.tan(max_tilt)
    by_size = math.sqrt(max_thrust * max_thrust - up * up)
    side_max = min(by_tilt, by_size)
    side_len = math.hypot(sx, sy)
    if side_len > side_max:
        limits.add("tilt" if by_tilt <= by_size else "max_thrust")
        sx, sy = sx * side_max / side_len, sy * side_max / side_len
    fitted = (sx, sy, up)
    size = norm(fitted)
    if size < min_thrust:
        limits.add("min_thrust")
        if size > 0.0:
            return tuple(c * min_thrust / size for c in fitted), limits  # type: ignore[return-value]
        return (0.0, 0.0, min_thrust), limits
    return fitted, limits


def limit_slew(thrust: Vec, previous: Vec, dt_s: float, slew: float = SLEW_N_PER_S) -> tuple[Vec, bool]:
    """Move from the previous output toward thrust by at most slew * dt_s in length."""
    step = (thrust[0] - previous[0], thrust[1] - previous[1], thrust[2] - previous[2])
    step_len = norm(step)
    step_max = slew * dt_s
    if step_len <= step_max:
        return thrust, False
    k = step_max / step_len
    return (previous[0] + step[0] * k, previous[1] + step[1] * k, previous[2] + step[2] * k), True


def in_envelope(v: Vec, max_thrust: float = MAX_THRUST_N, max_tilt: float = MAX_TILT_RAD,
                tol: float = 1e-6) -> bool:
    """The convex set of Exercise 117.4: z >= 0, |v| <= max_thrust, |horizontal| <= z tan(max_tilt)."""
    return (v[2] >= -tol and norm(v) <= max_thrust + tol
            and math.hypot(v[0], v[1]) <= v[2] * math.tan(max_tilt) + tol)

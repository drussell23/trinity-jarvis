"""Exercise 117.3: fitting a thrust vector to the envelope, then the slew (§117.4, Eqs. 117.13-117.14).

Reimplement fit_envelope (:456-475) and limit_slew (:477-486) of trinity-exosuit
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
    """Euclidean length."""
    raise NotImplementedError


def fit_envelope(thrust: Vec, max_thrust: float = MAX_THRUST_N, max_tilt: float = MAX_TILT_RAD,
                 min_thrust: float = MIN_THRUST_N) -> tuple[Vec, set[str]]:
    """Fit thrust to the envelope, lift first. Return (fitted, limits hit).

    1. up = z clamped to [0, max_thrust]. If that changed z, add "tilt" when up became 0, else "max_thrust".
    2. The horizontal part may be at most min(up tan(max_tilt), sqrt(max_thrust^2 - up^2)). If it is
       longer, scale it down to that length, keeping its direction, and add "tilt" if the tilt bound is
       the smaller (ties count as tilt), else "max_thrust".
    3. If the fitted vector is shorter than min_thrust, add "min_thrust": scale it up to min_thrust, or
       return (0, 0, min_thrust) if it is the zero vector.
    O(1).
    """
    raise NotImplementedError


def limit_slew(thrust: Vec, previous: Vec, dt_s: float, slew: float = SLEW_N_PER_S) -> tuple[Vec, bool]:
    """Move from previous toward thrust by at most slew * dt_s in Euclidean length.

    Return (output, True) if the step had to be shortened (along the same direction), else (thrust, False).
    dt_s = 0 holds the previous output (unless thrust equals it). O(1).
    """
    raise NotImplementedError


def in_envelope(v: Vec, max_thrust: float = MAX_THRUST_N, max_tilt: float = MAX_TILT_RAD,
                tol: float = 1e-6) -> bool:
    """True if z >= 0, |v| <= max_thrust and |horizontal| <= z tan(max_tilt), each within tol."""
    raise NotImplementedError

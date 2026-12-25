"""Exercise 117.1 (reference solution): the braking horizon and its inverse.

Reimplements reach() and stoppable_speed() of trinity-exosuit native/src/safety_limiter.cpp at
dd8353190d (:52-54, :90-139, :148-204, :420-435), without the shed back to hover that the code adds
near touchdown (shed_jerk = 0, the ceiling's form). Run:

    pytest docs/architecture/paper_assets/exercises/s117 -k ex_117_1
"""
from __future__ import annotations

import math
from dataclasses import dataclass

G = 9.80665                 # vehicle gravity, m/s^2
MASS_KG = 100.0             # suit_spec.yaml:8
MAX_THRUST_N = 2000.0       # safety_envelope.yaml
SLEW_N_PER_S = 4000.0       # safety_envelope.yaml
BRAKE_FRACTION = 0.8        # brake_authority_fraction
TOUCHDOWN_M_S = 0.5         # max_touchdown_speed_m_s
SPEED_BISECTIONS = 32       # kSpeedBisections, safety_limiter.cpp:43


@dataclass(frozen=True)
class Approach:
    distance: float     # metres left to the boundary
    decel: float        # planned braking deceleration, m/s^2
    hold_s: float       # one tick: the output is held
    reaction_s: float   # time to slew to full braking
    accel_now: float    # acceleration toward the boundary now, m/s^2
    end_speed: float    # speed allowed at the boundary


def ramp_position(a0: float, jerk: float, v: float, tau: float) -> float:
    """Distance covered tau seconds into a constant-jerk ramp entered at speed v."""
    return v * tau + 0.5 * a0 * tau * tau - jerk * tau ** 3 / 6.0


def _slow_in_ramp(a: Approach, jerk: float, x: float, speed: float) -> float:
    # The speed's margin over end_speed during the ramp is c + a0 t - j t^2 / 2.
    c = speed - a.end_speed
    disc = a.accel_now ** 2 + 2.0 * jerk * c
    slow = (a.accel_now + math.sqrt(disc)) / jerk if disc >= 0.0 else 0.0
    if slow <= 0.0:
        return 0.0
    tau = min(slow, a.reaction_s)
    return max(0.0, x + ramp_position(a.accel_now, jerk, speed, tau))


def reach(a: Approach, v: float) -> float:
    """How far toward the boundary the suit gets, from speed v, if it brakes as hard as allowed."""
    h, e, a0 = a.hold_s, a.end_speed, a.accel_now
    if v > e and v + a0 * h <= e:               # slows enough during the hold
        tau = (v - e) / -a0
        return v * tau + 0.5 * a0 * tau * tau
    x = v * h + 0.5 * a0 * h * h
    speed = v + a0 * h
    ramp_x = 0.0
    if a.reaction_s > 0.0:
        jerk = (a0 + a.decel) / a.reaction_s
        t = a.reaction_s
        ramp_end = speed + a0 * t - 0.5 * jerk * t * t
        if ramp_end <= e:
            return _slow_in_ramp(a, jerk, x, speed)
        ramp_x = ramp_position(a0, jerk, speed, t)
        speed = ramp_end
    if speed <= e:
        return 0.0
    braking = (speed * speed - e * e) / (2.0 * a.decel)
    return max(0.0, x + ramp_x + braking)


def gain_to_braking(a: Approach) -> float:
    """Speed gained from now until full braking starts, the same for any starting speed."""
    return a.accel_now * a.hold_s + 0.5 * (a.accel_now - a.decel) * a.reaction_s


def _braking_case_speed(a: Approach) -> float:
    # reach() = d is a quadratic in s, the speed when braking starts; v = s - gain.
    b, h, t, e = a.decel, a.hold_s, a.reaction_s, a.end_speed
    k = 0.5 * (a.accel_now - b) * t
    c = t * t * (a.accel_now / 3.0 - b / 6.0)
    lead = b * (h + t)
    room = a.distance + k * (h + t) + 0.5 * a.accel_now * h * h - c
    disc = lead * lead + e * e + 2.0 * b * room
    return -lead + math.sqrt(disc) - gain_to_braking(a) if disc > 0.0 else 0.0


def stoppable_speed(a: Approach) -> float:
    """Fastest speed toward the boundary from which reach() stays within a.distance."""
    if a.distance <= 0.0:
        return a.end_speed if a.end_speed > 0.0 else -math.sqrt(2.0 * a.decel * -a.distance)
    v_b = a.end_speed - gain_to_braking(a)
    if v_b <= 0.0 or reach(a, v_b) <= a.distance:
        return max(0.0, _braking_case_speed(a))
    if reach(a, 0.0) > a.distance:
        return 0.0
    lo, hi = 0.0, v_b
    for _ in range(SPEED_BISECTIONS):
        mid = 0.5 * (lo + hi)
        if reach(a, mid) <= a.distance:
            lo = mid
        else:
            hi = mid
    return lo


def floor_approach(height_m: float, sink_m_s: float, output_up_n: float, dt_s: float = 0.01) -> Approach:
    """The floor approach, planned from the lowest thrust this tick can reach (shed omitted)."""
    now = output_up_n - SLEW_N_PER_S * dt_s
    decel = BRAKE_FRACTION * (MAX_THRUST_N / MASS_KG - G)
    return Approach(
        distance=height_m - max(sink_m_s, 0.0) * dt_s,
        decel=decel,
        hold_s=dt_s,
        reaction_s=max(0.0, MASS_KG * (G + decel) - now) / SLEW_N_PER_S,
        accel_now=G - now / MASS_KG,
        end_speed=TOUCHDOWN_M_S,
    )

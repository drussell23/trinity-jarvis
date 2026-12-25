"""Exercise 117.1: the braking horizon and its inverse (§117.4, §117.5).

Reimplement reach() and stoppable_speed() of trinity-exosuit native/src/safety_limiter.cpp at
dd8353190d (:52-54, :90-139, :148-204) and floor_approach() (:420-435). Leave out the shed back
to hover that the code adds near touchdown: take shed_jerk = 0, the ceiling's form. Run:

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
    """Distance covered tau seconds into a ramp entered at speed v.

    The acceleration toward the boundary starts at a0 and falls at a constant jerk:
    a(t) = a0 - jerk t. Return v tau + a0 tau^2 / 2 - jerk tau^3 / 6. O(1).
    """
    raise NotImplementedError


def reach(a: Approach, v: float) -> float:
    """How far toward the boundary the suit gets from speed v (>= 0) if it brakes as hard as allowed.

    Phases, as safety_limiter.cpp:114-139 without the shed:
      1. Hold for hold_s at accel_now. If the speed is above end_speed and falls to end_speed within
         the hold (only possible when accel_now < 0), return the distance until it does.
      2. Ramp for reaction_s (if > 0) at constant jerk (accel_now + decel) / reaction_s. If the speed at
         the end of the ramp is at most end_speed, return the distance until the speed falls to
         end_speed inside the ramp: the later root of c + a0 t - jerk t^2 / 2 = 0 with c = speed - end_speed,
         capped at reaction_s, and 0 if that root is not positive.
      3. Brake at decel from the ramp's end speed down to end_speed.
    Return 0 if the speed never exceeds end_speed, and never a negative distance. O(1).
    """
    raise NotImplementedError


def gain_to_braking(a: Approach) -> float:
    """Speed gained from now until full braking starts: accel_now hold_s + (accel_now - decel) reaction_s / 2."""
    raise NotImplementedError


def stoppable_speed(a: Approach) -> float:
    """The fastest speed toward the boundary from which reach(a, v) <= a.distance.

    - distance <= 0: return end_speed if it is positive, else -sqrt(2 decel |distance|) (head back).
    - Let v_b = end_speed - gain_to_braking(a), the speed whose ramp ends exactly at end_speed.
      If v_b <= 0 or reach(a, v_b) <= distance, the answer is in the braking case. There, reach() is a
      quadratic in s, the speed when braking starts. Solve it in closed form, return v = s - gain, and
      never a negative speed.
    - Otherwise, if reach(a, 0) > distance, return 0. Else bisect [0, v_b] SPEED_BISECTIONS times, keeping
      the lower end feasible, and return it.
    O(1) work per call apart from the fixed bisection, which is O(SPEED_BISECTIONS).
    """
    raise NotImplementedError


def floor_approach(height_m: float, sink_m_s: float, output_up_n: float, dt_s: float = 0.01) -> Approach:
    """The floor approach, planned from the lowest thrust this tick can reach (shed omitted).

    now = output_up_n - SLEW_N_PER_S dt_s; decel = BRAKE_FRACTION (MAX_THRUST_N / MASS_KG - G);
    distance = height_m - max(sink_m_s, 0) dt_s; hold_s = dt_s;
    reaction_s = max(0, MASS_KG (G + decel) - now) / SLEW_N_PER_S; accel_now = G - now / MASS_KG;
    end_speed = TOUCHDOWN_M_S.
    """
    raise NotImplementedError

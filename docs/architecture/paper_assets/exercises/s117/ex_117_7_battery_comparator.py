"""Exercise 117.7: the battery check as a noisy comparator (electrical engineering, §117.3).

safety_limiter.cpp:253 at dd8353190d (trinity-exosuit) latches the failsafe on the first tick whose state of
charge reads below min_battery_soc. Model each reading as the true charge plus N(0, sigma^2) noise,
independent from tick to tick, and compare that single-sample comparator with a k-in-a-row debounce. Run:

    pytest docs/architecture/paper_assets/exercises/s117 -k ex_117_7
"""
from __future__ import annotations

import math

MIN_BATTERY_SOC = 0.15      # safety_envelope.yaml
RATE_HZ = 100.0             # the limiter's tick rate in the simulation


def p_below(true_soc: float, sigma: float, threshold: float = MIN_BATTERY_SOC) -> float:
    """Probability that one reading is below threshold: Phi((threshold - true_soc) / sigma), with math.erf.

    sigma <= 0 means a noiseless reading: 1.0 if true_soc < threshold, else 0.0. O(1).
    """
    raise NotImplementedError


def run_probability(p: float, n: int, k: int) -> float:
    """Probability of at least one run of k consecutive hits in n independent trials of probability p.

    Use a dynamic programme over the length of the current run (0 .. k-1): O(n k) time, O(k) space.
    k <= 0 gives 1.0; k > n gives 0.0.
    """
    raise NotImplementedError


def false_latch_probability(true_soc: float, sigma: float, seconds: float, k: int = 1,
                            rate_hz: float = RATE_HZ) -> float:
    """Probability that a battery truly at true_soc latches at least once in `seconds`.

    The number of ticks is round(seconds * rate_hz). With k = 1 (the code as written) that is 1 - (1 - p)^n;
    otherwise the latch needs k readings below the threshold in a row.
    """
    raise NotImplementedError


def smallest_debounce(true_soc: float, sigma: float, seconds: float, target: float,
                      rate_hz: float = RATE_HZ, k_max: int = 50) -> int:
    """Smallest k in 1..k_max whose false-latch probability over `seconds` is at most target; -1 if none."""
    raise NotImplementedError


def detection_delay_s(k: int, rate_hz: float = RATE_HZ) -> float:
    """Extra time a k-in-a-row debounce needs to latch a battery that is clearly low: (k - 1) / rate_hz."""
    raise NotImplementedError

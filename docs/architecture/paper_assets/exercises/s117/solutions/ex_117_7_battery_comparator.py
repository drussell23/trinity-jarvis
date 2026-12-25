"""Exercise 117.7 (reference solution): the battery check as a noisy comparator.

safety_limiter.cpp:253 at dd8353190d (trinity-exosuit) latches the failsafe on the first tick whose state of
charge reads below min_battery_soc. This models the reading as the true charge plus Gaussian noise, and
compares that single-sample comparator with a k-in-a-row debounce. Run:

    pytest docs/architecture/paper_assets/exercises/s117 -k ex_117_7
"""
from __future__ import annotations

import math

MIN_BATTERY_SOC = 0.15      # safety_envelope.yaml
RATE_HZ = 100.0             # the limiter's tick rate in the simulation


def p_below(true_soc: float, sigma: float, threshold: float = MIN_BATTERY_SOC) -> float:
    """Probability that one reading, true_soc plus N(0, sigma^2) noise, is below threshold."""
    if sigma <= 0.0:
        return 1.0 if true_soc < threshold else 0.0
    z = (threshold - true_soc) / sigma
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def run_probability(p: float, n: int, k: int) -> float:
    """Probability of at least one run of k consecutive hits in n independent trials of probability p.

    Dynamic programme over the length of the current run (0 .. k-1); O(n k) time, O(k) space.
    """
    if k <= 0:
        return 1.0
    state = [1.0] + [0.0] * (k - 1)
    hit = 0.0
    for _ in range(n):
        new = [0.0] * k
        new[0] = sum(state) * (1.0 - p)
        hit += state[k - 1] * p
        for j in range(k - 1):
            new[j + 1] = state[j] * p
        state = new
    return hit


def false_latch_probability(true_soc: float, sigma: float, seconds: float, k: int = 1,
                            rate_hz: float = RATE_HZ) -> float:
    """Probability that a battery truly above the threshold latches at least once within `seconds`."""
    n = int(round(seconds * rate_hz))
    p = p_below(true_soc, sigma)
    if k == 1:
        return 1.0 - (1.0 - p) ** n
    return run_probability(p, n, k)


def smallest_debounce(true_soc: float, sigma: float, seconds: float, target: float,
                      rate_hz: float = RATE_HZ, k_max: int = 50) -> int:
    """Smallest k whose false-latch probability over `seconds` is at most target; -1 if none up to k_max."""
    for k in range(1, k_max + 1):
        if false_latch_probability(true_soc, sigma, seconds, k, rate_hz) <= target:
            return k
    return -1


def detection_delay_s(k: int, rate_hz: float = RATE_HZ) -> float:
    """Extra time a k-in-a-row debounce takes to latch a battery that is truly, and clearly, low."""
    return (k - 1) / rate_hz

"""Exercise 119.2 (reference solution): exact binomial bounds for small samples (§119.1, §119.8).

See the starter, ``s119/ex_119_2_exact_interval.py``, for the statement. Run the tests with
    pytest docs/architecture/paper_assets/exercises/s119 -k ex_119_2
Use only the standard library.
"""
from __future__ import annotations

import math
from typing import Callable, Tuple

TOL = 1e-12


def _check(k: int, n: int, conf: float) -> None:
    if not (isinstance(n, int) and isinstance(k, int)) or n < 1 or not 0 <= k <= n:
        raise ValueError(f"need integers 0 <= k <= n and n >= 1, got k={k}, n={n}")
    if not 0.0 < conf < 1.0:
        raise ValueError(f"conf must lie strictly between 0 and 1, got {conf}")


def binom_cdf(k: int, n: int, p: float) -> float:
    """P(X <= k) for X ~ Binomial(n, p). 0 for k < 0 and 1 for k >= n."""
    if k < 0:
        return 0.0
    if k >= n:
        return 1.0
    total = sum(math.comb(n, i) * p ** i * (1.0 - p) ** (n - i) for i in range(k + 1))
    return min(1.0, total)


def _bisect(too_high: Callable[[float], bool]) -> float:
    """The boundary in [0, 1] between p where *too_high* is False (below) and True (above)."""
    lo, hi = 0.0, 1.0
    while hi - lo > TOL:
        mid = (lo + hi) / 2
        if too_high(mid):
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def clopper_pearson(k: int, n: int, conf: float = 0.95) -> Tuple[float, float]:
    """The two-sided exact interval: each tail gets (1 - conf) / 2."""
    _check(k, n, conf)
    half = (1.0 - conf) / 2
    # Lower end: the p at which P(X >= k) rises to `half`. P(X >= k) grows with p.
    lo = 0.0 if k == 0 else _bisect(lambda p: 1.0 - binom_cdf(k - 1, n, p) >= half)
    # Upper end: the p at which P(X <= k) falls to `half`. P(X <= k) shrinks as p grows.
    hi = 1.0 if k == n else _bisect(lambda p: binom_cdf(k, n, p) <= half)
    return lo, hi


def all_success_lower(n: int, conf: float = 0.95) -> float:
    """One-sided lower bound after n successes in n: the p with p**n = 1 - conf."""
    _check(n, n, conf)
    return (1.0 - conf) ** (1.0 / n)


def zero_event_upper(n: int, conf: float = 0.95) -> float:
    """One-sided upper bound after 0 events in n: 1 - (1 - conf)**(1/n). The rule of three is 3/n."""
    _check(0, n, conf)
    return 1.0 - (1.0 - conf) ** (1.0 / n)


def runs_needed(target: float, conf: float = 0.95) -> int:
    """The fewest runs, all successes, whose one-sided lower bound is at least *target*."""
    if not 0.0 < conf < 1.0:
        raise ValueError(f"conf must lie strictly between 0 and 1, got {conf}")
    if target >= 1.0:
        raise ValueError("no finite number of runs bounds the rate below by 1")
    if target <= 1.0 - conf:
        return 1
    n = max(1, math.ceil(math.log(1.0 - conf) / math.log(target)))
    # Floating point can put the ceiling one off either way; settle it on the exact condition.
    while n > 1 and target ** (n - 1) <= 1.0 - conf:
        n -= 1
    while target ** n > 1.0 - conf:
        n += 1
    return n

"""Exercise 119.2: exact binomial bounds for small samples (§119.1, §119.8).

§119.1 reports small counts: five of five small tasks succeeded, each run once, and in red teaming the
harm was still reproduced in "6/24 (25%)". §119.8 reports that users "blocked only 29 of the 138
problematic actions", and asks a Mac benchmark to "run each task at least three times". Problem 3 of
§119 bounds the five of five by hand. Here you write the general tool: the exact (Clopper-Pearson)
interval for any k successes in n independent trials, the zero-numerator bounds and the run count a
claim needs. No JARVIS code is involved; the counts are the paper's. Left out: any correction for
tasks that are not independent or not drawn at random, which §119.1 says these were not.

Run the tests with
    pytest docs/architecture/paper_assets/exercises/s119 -k ex_119_2
Use only the standard library.
"""
from __future__ import annotations

import math
from typing import Tuple

#: Bisection stops when the bracket is narrower than this.
TOL = 1e-12


def binom_cdf(k: int, n: int, p: float) -> float:
    """P(X <= k) for X ~ Binomial(n, p), 0 <= p <= 1. Returns 0.0 for k < 0 and 1.0 for k >= n.
    Use exact integer binomial coefficients (math.comb). O(k)."""
    raise NotImplementedError


def clopper_pearson(k: int, n: int, conf: float = 0.95) -> Tuple[float, float]:
    """The two-sided exact interval (lo, hi) for the success rate after k successes in n trials.

    lo is the p at which P(X >= k) = (1 - conf) / 2, and hi the p at which P(X <= k) = (1 - conf) / 2.
    lo is exactly 0.0 when k == 0 and hi exactly 1.0 when k == n. Find each end by bisection on [0, 1]
    to within TOL: O(k log(1/TOL)) each. Raise ValueError unless k and n are integers with n >= 1 and
    0 <= k <= n, and 0 < conf < 1.
    """
    raise NotImplementedError


def all_success_lower(n: int, conf: float = 0.95) -> float:
    """The one-sided lower bound on the rate after n successes in n trials: the p with p**n = 1 - conf.
    ValueError for n < 1 or conf outside (0, 1). O(1)."""
    raise NotImplementedError


def zero_event_upper(n: int, conf: float = 0.95) -> float:
    """The one-sided upper bound on the rate of an event seen 0 times in n trials:
    1 - (1 - conf)**(1/n). (The rule of three approximates it at 95% by 3/n.) ValueError as above."""
    raise NotImplementedError


def runs_needed(target: float, conf: float = 0.95) -> int:
    """The fewest runs n, all of them successes, for which all_success_lower(n, conf) >= target.

    That is the least n >= 1 with target**n <= 1 - conf. Return 1 when target <= 1 - conf. Raise
    ValueError for target >= 1 (no finite n will do) or conf outside (0, 1). Use logarithms, then
    settle the answer on the exact condition, since floating point can put a ceiling one off. O(1).
    """
    raise NotImplementedError

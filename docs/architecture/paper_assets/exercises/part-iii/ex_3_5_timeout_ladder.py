"""Exercise 3.5 — deriving the pytest wall and pricing the VALIDATE ladder (§13.5).

Two pure budget computations sit under VALIDATE. ``derive_test_timeouts``
(test_timeout_derivation.py:341, arithmetic in ``_derive`` :416-500) turns the seconds left for
an adapter and a learned cost into a subprocess wall and a per-test cap. ``plan_iteration`` and
``negotiate_depth`` (validate_ladder_planner.py:204, :336) decide how many sibling candidates the
next iteration may validate and how many retries the op can pay for.

Left out: the EWMA estimator itself (the projected cost is a parameter; 0 means "cold"), the
environment knobs (their defaults are the constants below), and the plan dataclasses (plain
numbers are returned).

Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-iii -k ex_3_5
Use only the standard library.
"""
from __future__ import annotations

from typing import Optional, Tuple

# test_timeout_derivation.py:123-133
DEFAULT_MAX_VALIDATE_RETRIES = 2      # JARVIS_MAX_VALIDATE_RETRIES; ladder depth is 1 + this
LEGACY_FLOOR_S = 120.0                # JARVIS_TEST_TIMEOUT_S, now a floor
PER_TEST_FRACTION = 0.25              # JARVIS_TEST_PER_TEST_FRACTION
TIMEOUT_SAFETY = 2.0                  # JARVIS_TEST_TIMEOUT_SAFETY
MAX_BUDGET_FRACTION = 0.9             # JARVIS_TEST_TIMEOUT_MAX_BUDGET_FRACTION
BUCKET_CAP = 32                       # JARVIS_TEST_SHARD_BUCKET_CAP
ABSOLUTE_FLOOR_S = 5.0
# validate_ladder_planner.py:113-114
CONCURRENCY_K = 0.5                   # JARVIS_VALIDATION_RESERVE_CONCURRENCY_K
LADDER_SAFETY = 1.25                  # JARVIS_VALIDATE_LADDER_SAFETY


def shard_bucket(shard_size: int, cap: int = BUCKET_CAP) -> str:
    """Estimator key: ``python:n0`` for n <= 0, ``python:n{cap}+`` for n > cap, otherwise
    ``python:n{p}`` with p the smallest power of two >= n (1 -> n1, 3 -> n4, 32 -> n32). O(1)."""
    raise NotImplementedError


def derive_wall(budget_s: float, projected_s: float, *, depth: int = 1 + DEFAULT_MAX_VALIDATE_RETRIES,
                floor_s: float = LEGACY_FLOOR_S, safety: float = TIMEOUT_SAFETY,
                max_frac: float = MAX_BUDGET_FRACTION,
                operator_ceiling_s: Optional[float] = None) -> Tuple[float, int]:
    """``(invocation_s, per_test_s)`` for one pytest run, exactly as ``_derive`` computes it.

    budget <= 0: return ``(ABSOLUTE_FLOOR_S, max(1, int(ABSOLUTE_FLOOR_S * PER_TEST_FRACTION)))``.
    Otherwise, in this order:
      share_cap = min(budget / depth if depth > 0 else budget, budget * max_frac)
      want      = projected * safety if projected > 0 else share_cap        (cold start moves UP)
      wall      = max(want, floor)                                           (floor first ...)
      if share_cap > 0: wall = min(wall, max(share_cap, floor))              (... then ceilings)
      wall      = min(wall, budget)
      if operator_ceiling_s is a positive number: wall = min(wall, operator_ceiling_s)
      wall      = max(ABSOLUTE_FLOOR_S, wall)
      per_test  = max(1, int(wall * PER_TEST_FRACTION))
    """
    raise NotImplementedError


def iteration_cost(per_candidate_s: float, n: int, k: float = CONCURRENCY_K, safety: float = LADDER_SAFETY) -> float:
    """Projected wall time of one iteration validating ``n`` siblings concurrently:
    ``per * (1 + k * (n - 1)) * safety``; 0.0 when n <= 0 or per <= 0."""
    raise NotImplementedError


def admit(remaining_s: float, offered: int, per_candidate_s: float,
          k: float = CONCURRENCY_K, safety: float = LADDER_SAFETY) -> int:
    """How many of ``offered`` siblings the next iteration may validate (``plan_iteration``).

    In order: offered <= 0 -> offered; remaining <= 0 -> 0 (STOP); per <= 0 -> offered (cold start
    admits all); iteration_cost(offered) <= remaining -> offered (FULL); otherwise the largest n in
    [1, offered - 1] with iteration_cost(n) <= remaining (PRUNED), or 0 if none (STOP).

    Required: O(1) arithmetic, independent of ``offered`` (no scan over n). Your answer must still
    agree EXACTLY with the definition above, including at floating-point boundaries, so check the
    candidate your formula gives with ``iteration_cost`` and correct it by a step if needed.
    """
    raise NotImplementedError


def negotiate_depth(remaining_s: float, configured: int, n_candidates: int, per_candidate_s: float,
                    k: float = CONCURRENCY_K, safety: float = LADDER_SAFETY) -> int:
    """The retry count the budget can pay for (``negotiate_depth``): ``configured`` (floored at 0)
    when per <= 0 (cold); 0 when remaining <= 0; otherwise with ``cost = iteration_cost(per,
    max(1, n_candidates))``, ``max(0, min(configured, int(remaining // cost) - 1))``. It can only
    lower the configured depth. O(1)."""
    raise NotImplementedError

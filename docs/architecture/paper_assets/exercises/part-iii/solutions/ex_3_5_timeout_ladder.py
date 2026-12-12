"""Reference solution for Exercise 3.5."""
from __future__ import annotations

import math
from typing import Optional, Tuple

DEFAULT_MAX_VALIDATE_RETRIES = 2
LEGACY_FLOOR_S = 120.0
PER_TEST_FRACTION = 0.25
TIMEOUT_SAFETY = 2.0
MAX_BUDGET_FRACTION = 0.9
BUCKET_CAP = 32
ABSOLUTE_FLOOR_S = 5.0
CONCURRENCY_K = 0.5
LADDER_SAFETY = 1.25


def shard_bucket(shard_size: int, cap: int = BUCKET_CAP) -> str:
    n = int(shard_size)
    if n <= 0:
        return "python:n0"
    if n > cap:
        return f"python:n{cap}+"
    return f"python:n{1 << (n - 1).bit_length()}"   # next power of two >= n


def derive_wall(budget_s: float, projected_s: float, *, depth: int = 1 + DEFAULT_MAX_VALIDATE_RETRIES,
                floor_s: float = LEGACY_FLOOR_S, safety: float = TIMEOUT_SAFETY,
                max_frac: float = MAX_BUDGET_FRACTION,
                operator_ceiling_s: Optional[float] = None) -> Tuple[float, int]:
    budget = float(budget_s)
    if budget <= 0.0:
        return ABSOLUTE_FLOOR_S, max(1, int(ABSOLUTE_FLOOR_S * PER_TEST_FRACTION))
    ladder_share = budget / depth if depth > 0 else budget
    share_cap = min(ladder_share, budget * max_frac)
    want = projected_s * safety if projected_s > 0.0 else share_cap
    wall = max(want, floor_s)
    if share_cap > 0.0:
        wall = min(wall, max(share_cap, floor_s))     # the share never pulls below the floor
    wall = min(wall, budget)                          # ... but the budget always wins
    if operator_ceiling_s is not None and math.isfinite(operator_ceiling_s) and operator_ceiling_s > 0.0:
        wall = min(wall, operator_ceiling_s)
    wall = max(ABSOLUTE_FLOOR_S, wall)
    return wall, max(1, int(wall * PER_TEST_FRACTION))


def iteration_cost(per_candidate_s: float, n: int, k: float = CONCURRENCY_K, safety: float = LADDER_SAFETY) -> float:
    if n <= 0 or per_candidate_s <= 0.0:
        return 0.0
    return per_candidate_s * (1.0 + k * (n - 1)) * safety


def admit(remaining_s: float, offered: int, per_candidate_s: float,
          k: float = CONCURRENCY_K, safety: float = LADDER_SAFETY) -> int:
    if offered <= 0:
        return offered
    if remaining_s <= 0.0:
        return 0
    if per_candidate_s <= 0.0:
        return offered

    def fits(n: int) -> bool:
        return iteration_cost(per_candidate_s, n, k, safety) <= remaining_s

    if fits(offered):
        return offered
    if not fits(1):
        return 0
    if k <= 0.0:
        return 0          # cost does not depend on n: if one fits, all fit (handled above)
    # Solve per*(1 + k(n-1))*safety <= rem for n, then fix rounding by at most a step each way.
    n = int(math.floor((remaining_s / (per_candidate_s * safety) - 1.0) / k)) + 1
    n = max(1, min(n, offered - 1))
    while n > 1 and not fits(n):
        n -= 1
    while n + 1 <= offered - 1 and fits(n + 1):
        n += 1
    return n


def negotiate_depth(remaining_s: float, configured: int, n_candidates: int, per_candidate_s: float,
                    k: float = CONCURRENCY_K, safety: float = LADDER_SAFETY) -> int:
    cfg = max(0, int(configured))
    if per_candidate_s <= 0.0:
        return cfg
    if remaining_s <= 0.0:
        return 0
    cost = iteration_cost(per_candidate_s, max(1, n_candidates), k, safety)
    if cost <= 0.0:
        return cfg
    affordable = int(remaining_s // cost)
    return max(0, min(cfg, affordable - 1))          # N iterations = N - 1 retries

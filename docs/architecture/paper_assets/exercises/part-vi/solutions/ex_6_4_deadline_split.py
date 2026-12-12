"""Reference solution for Exercise 6.4 — the deadline split and the outer gate (§42.7)."""
from __future__ import annotations

from typing import Dict, Optional

TIER0_BUDGET_FRACTION = 0.65
TIER0_MAX_WAIT_S = 90.0
TIER1_MIN_RESERVE_S = 25.0
TIER0_FRACTION_CEILING = 0.90
COMPLEX_MIN_MULTIPLIER = 1.231
COMPLEX_MAX_WAIT_S = 120.0
COMPLEX_MIN_RESERVE_S = 20.0
TIER0_RT_CAP_STANDARD_COMPLEX_S = 90.0
REFLEX_HARD_CAP_S = 30.0
BACKGROUND_TIER0_CAP_S = 180.0
SPECULATIVE_TIER0_CAP_S = 300.0
COMPLEXITY_MULTIPLIER: Dict[str, float] = {
    "trivial": 0.31, "simple": 0.50, "moderate": 1.077, "standard": 1.077,
    "complex": 1.231, "heavy_code": 1.231,
}

PRIMARY_BUDGET_FRACTION = 0.65
FALLBACK_MIN_RESERVE_S = 30.0
FALLBACK_RESERVE_FRACTION = 0.35
PRIMARY_MAX_TIMEOUT_S = 30.0
HEAVY_TTFT_SCALAR = 2.5
HEAVY_TTFT_CAP_S = 240.0
BATCH_TIMEOUT_S = 300.0
AUTARKY_MAX_BUDGET_S = 180.0
LOCAL_KILL_LINE_S = 1200.0

FALLBACK_MAX_TIMEOUT_S = 120.0
FALLBACK_MAX_TIMEOUT_COMPLEX_S = 180.0
BG_READONLY_SUBAGENT_WALLCLOCK_S = 3 * 90.0
BG_READONLY_SYNTHESIS_RESERVE_S = 180.0
FALLBACK_THINKING_CAP_S = 360.0
FALLBACK_MIN_GUARANTEED_S = 90.0
FALLBACK_MIN_GUARANTEED_THINKING_S = 360.0
FALLBACK_MIN_VIABLE_S = 5.0

OUTER_GATE_GRACE_S = 15.0
TIER0_EXTENSION_CAP_S = 30.0
TIER0_EXTENSION_MIN_S = 5.0


def likely_thinking(route: str, complexity: str) -> bool:
    tc = (complexity or "").strip().lower()
    r = (route or "").strip().lower()
    return tc not in ("", "trivial") and r != "immediate"


def tier0_budget(total_s: float, complexity: str = "trivial", route: str = "standard") -> float:
    if total_s <= 0:
        return 0.0
    if route == "immediate":
        return 0.0
    if route == "background":
        return min(total_s, BACKGROUND_TIER0_CAP_S)
    if route == "speculative":
        return min(total_s, SPECULATIVE_TIER0_CAP_S)
    mult = COMPLEXITY_MULTIPLIER.get(complexity, 1.0)
    if route == "complex":
        f = min(TIER0_BUDGET_FRACTION * max(mult, COMPLEX_MIN_MULTIPLIER), TIER0_FRACTION_CEILING)
        max_wait, min_reserve = COMPLEX_MAX_WAIT_S, COMPLEX_MIN_RESERVE_S
    else:
        f = min(TIER0_BUDGET_FRACTION * mult, TIER0_FRACTION_CEILING)
        max_wait, min_reserve = TIER0_MAX_WAIT_S, TIER1_MIN_RESERVE_S
    # The "reserve" is the SMALLER of the constant and the leftover share, so it shrinks with T.
    reserve = min(min_reserve, total_s * (1.0 - f))
    rt_cap = TIER0_RT_CAP_STANDARD_COMPLEX_S if route in ("standard", "complex") else REFLEX_HARD_CAP_S
    # Strictest of four named constraints wins.
    return max(min(total_s * f, max_wait, total_s - reserve, rt_cap), 0.0)


def primary_budget(total_s: float, *, heavy: bool = False, force_batch: bool = False,
                   fallback_dead: bool = False, local_seat: bool = False) -> float:
    if total_s <= 0:
        return 0.0
    if force_batch:
        return max(min(total_s, BATCH_TIMEOUT_S), 0.0)
    if fallback_dead:
        cap = LOCAL_KILL_LINE_S if local_seat else AUTARKY_MAX_BUDGET_S
        return max(min(total_s, cap), 0.0)
    fb_reserve = min(FALLBACK_MIN_RESERVE_S, total_s * FALLBACK_RESERVE_FRACTION)
    cap = min(PRIMARY_MAX_TIMEOUT_S * HEAVY_TTFT_SCALAR, HEAVY_TTFT_CAP_S) if heavy else PRIMARY_MAX_TIMEOUT_S
    return max(min(total_s * PRIMARY_BUDGET_FRACTION, total_s - fb_reserve, cap), 0.0)


def fallback_cap(route: str, complexity: str, read_only: bool = False) -> float:
    r = (route or "").strip().lower()
    if read_only and r == "background":
        cap = FALLBACK_MAX_TIMEOUT_S + BG_READONLY_SUBAGENT_WALLCLOCK_S + BG_READONLY_SYNTHESIS_RESERVE_S
    elif r == "complex":
        cap = FALLBACK_MAX_TIMEOUT_COMPLEX_S
    else:
        cap = FALLBACK_MAX_TIMEOUT_S
    if likely_thinking(r, complexity):
        cap = max(cap, FALLBACK_THINKING_CAP_S)   # max: never shrinks the read-only BG cap
    return cap


def fallback_budget(parent_remaining_s: float, route: str, complexity: str,
                    read_only: bool = False) -> Optional[float]:
    if parent_remaining_s <= FALLBACK_MIN_VIABLE_S:
        return None
    floor = (FALLBACK_MIN_GUARANTEED_THINKING_S if likely_thinking(route, complexity)
             else FALLBACK_MIN_GUARANTEED_S)
    # max before min: the floor may lift the budget past the op's own deadline.
    return min(max(parent_remaining_s, floor), fallback_cap(route, complexity, read_only))


def paid_cascade(gen_timeout_s: float, complexity: str, route: str = "standard", *,
                 dw_primary: bool, dw_streaming_at_budget: bool = False) -> Dict[str, Optional[float]]:
    out: Dict[str, Optional[float]] = dict.fromkeys(
        ["tier0_start", "tier0_end", "primary_start", "primary_end", "fallback_start",
         "fallback_requested_end", "fallback_end", "fallback_granted"])
    gate = gen_timeout_s + OUTER_GATE_GRACE_S
    out["gate"] = gate
    t = 0.0
    b0 = tier0_budget(gen_timeout_s, complexity, route)
    if b0 > 0:
        out["tier0_start"], t = 0.0, b0
        if dw_streaming_at_budget:
            ext = min(TIER0_EXTENSION_CAP_S, (gen_timeout_s - t) - TIER1_MIN_RESERVE_S)
            if ext > TIER0_EXTENSION_MIN_S:
                t += ext
        out["tier0_end"] = t
    if not dw_primary:
        out["primary_start"] = t
        t += primary_budget(gen_timeout_s - t)
        out["primary_end"] = t
    b = fallback_budget(gen_timeout_s - t, route, complexity)
    if b is None:
        return out
    out["fallback_start"] = t
    out["fallback_requested_end"] = t + b
    out["fallback_end"] = min(t + b, gate)       # the outer wait_for is the only timer that cancels
    out["fallback_granted"] = out["fallback_end"] - t
    return out

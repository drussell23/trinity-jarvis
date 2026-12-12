"""Exercise 6.4 — the deadline split of the paid cascade and the outer gate (§42.7).

Reimplement the budget functions of ``CandidateGenerator`` (candidate_generator.py:11887
``_compute_tier0_budget``, :12045 ``_compute_primary_budget``, :10800-10876 the fallback cap,
:11174-11182 the fallback refresh, :1095 ``gen_call_likely_thinking``) and then simulate one
paid-host cascade against the outer ``wait_for`` gate (generate_park_wrapper.py:321-324). Run
    pytest docs/architecture/paper_assets/exercises/part-vi -k ex_6_4
Use only the standard library.

Left out: env overrides (every constant below is its default), the p95 latency tracker (it can
only lower Tier 0, :11969-12014), lane dilation (a no-op without recorded collapses, :12017),
the parked-batch horizon, and the adaptive Tier 0 RT cap that applies only when a model id or
prompt size is passed (:589-622). ``heavy`` stands for ``_is_heavy_model(model_id)``.
"""
from __future__ import annotations

from typing import Dict, Optional

# Tier 0 (DoubleWord realtime) — candidate_generator.py:129-131, :293-300, :381-383, :349-351.
TIER0_BUDGET_FRACTION = 0.65
TIER0_MAX_WAIT_S = 90.0
TIER1_MIN_RESERVE_S = 25.0
TIER0_FRACTION_CEILING = 0.90
COMPLEX_MIN_MULTIPLIER = 1.231
COMPLEX_MAX_WAIT_S = 120.0
COMPLEX_MIN_RESERVE_S = 20.0
TIER0_RT_CAP_STANDARD_COMPLEX_S = 90.0      # JARVIS_DW_TIER0_RT_BUDGET_S
REFLEX_HARD_CAP_S = 30.0                    # _TIER3_REFLEX_HARD_CAP_S, the RT cap of other routes
BACKGROUND_TIER0_CAP_S = 180.0
SPECULATIVE_TIER0_CAP_S = 300.0
COMPLEXITY_MULTIPLIER: Dict[str, float] = {
    "trivial": 0.31, "simple": 0.50, "moderate": 1.077, "standard": 1.077,
    "complex": 1.231, "heavy_code": 1.231,
}

# Tier 1 primary — :301-302, :630-632, :437-438, and the env defaults read at :12113-12163.
PRIMARY_BUDGET_FRACTION = 0.65
FALLBACK_MIN_RESERVE_S = 30.0
FALLBACK_RESERVE_FRACTION = 0.35
PRIMARY_MAX_TIMEOUT_S = 30.0
HEAVY_TTFT_SCALAR = 2.5
HEAVY_TTFT_CAP_S = 240.0
BATCH_TIMEOUT_S = 300.0                     # JARVIS_DW_BATCH_TIMEOUT_S
AUTARKY_MAX_BUDGET_S = 180.0                # JARVIS_DW_AUTARKY_MAX_BUDGET_S
LOCAL_KILL_LINE_S = 1200.0                  # local_inference_director._absolute_ceiling_ms / 1000

# Tier 1 fallback — :10537-10555, :10585-10587, :714-716, :1118-1127, subagent_contracts.py:75-91.
FALLBACK_MAX_TIMEOUT_S = 120.0
FALLBACK_MAX_TIMEOUT_COMPLEX_S = 180.0
BG_READONLY_SUBAGENT_WALLCLOCK_S = 3 * 90.0
BG_READONLY_SYNTHESIS_RESERVE_S = 180.0
FALLBACK_THINKING_CAP_S = 360.0
FALLBACK_MIN_GUARANTEED_S = 90.0
FALLBACK_MIN_GUARANTEED_THINKING_S = 360.0
FALLBACK_MIN_VIABLE_S = 5.0                 # pre-semaphore refusal, :10769-10790

# The outer gate and the Tier 0 streaming extension — generate_runner.py:115; :5692-5699.
OUTER_GATE_GRACE_S = 15.0
TIER0_EXTENSION_CAP_S = 30.0
TIER0_EXTENSION_MIN_S = 5.0


def likely_thinking(route: str, complexity: str) -> bool:
    """``gen_call_likely_thinking``: complexity set and not "trivial", route not "immediate"
    (both compared stripped and lower-cased)."""
    raise NotImplementedError


def tier0_budget(total_s: float, complexity: str = "trivial", route: str = "standard") -> float:
    """``_compute_tier0_budget``.

    total_s <= 0 -> 0. Route "immediate" -> 0; "background" -> min(T, 180);
    "speculative" -> min(T, 300). Otherwise, with mult = COMPLEXITY_MULTIPLIER.get(complexity, 1.0):
    route "complex": f = min(0.65 * max(mult, 1.231), 0.90), max_wait 120, min_reserve 20;
    any other route: f = min(0.65 * mult, 0.90), max_wait 90, min_reserve 25.
    reserve = min(min_reserve, T * (1 - f));
    budget = min(T * f, max_wait, T - reserve, rt_cap), where rt_cap is 90 for "standard" and
    "complex" and 30 for every other route; return max(budget, 0).
    """
    raise NotImplementedError


def primary_budget(total_s: float, *, heavy: bool = False, force_batch: bool = False,
                   fallback_dead: bool = False, local_seat: bool = False) -> float:
    """``_compute_primary_budget``, branches in this order:

    total_s <= 0 -> 0. force_batch -> min(T, 300). fallback_dead -> min(T, 1200) on the local seat,
    else min(T, 180). Otherwise cap = min(30 * 2.5, 240) if heavy else 30, and
    budget = min(0.65 * T, T - min(30, 0.35 * T), cap), at least 0.
    """
    raise NotImplementedError


def fallback_cap(route: str, complexity: str, read_only: bool = False) -> float:
    """The fallback's ceiling: 120 + 270 + 180 for a read-only "background" op, 180 for "complex",
    120 otherwise; then max(that, 360) if likely_thinking(route, complexity)."""
    raise NotImplementedError


def fallback_budget(parent_remaining_s: float, route: str, complexity: str,
                    read_only: bool = False) -> Optional[float]:
    """The refreshed fallback budget: None (refused) if parent_remaining_s <= 5; otherwise
    min(max(parent_remaining_s, floor), fallback_cap(...)) with floor 360 if likely thinking,
    else 90. Note the max comes BEFORE the min: the result can exceed the time the op has left."""
    raise NotImplementedError


def paid_cascade(gen_timeout_s: float, complexity: str, route: str = "standard", *,
                 dw_primary: bool, dw_streaming_at_budget: bool = False) -> Dict[str, Optional[float]]:
    """One unsealed STANDARD/COMPLEX op on a paid host, worst case: every tier runs for its whole
    budget and fails, calls are back to back, and no semaphore wait. Times are seconds from the
    start of generate(); ``gen_timeout_s`` is the window GENERATE computed, so the op deadline is
    at gen_timeout_s and the outer gate at gen_timeout_s + 15.

    1. Tier 0 from t = 0 for tier0_budget(gen_timeout_s, complexity, route); skipped (both keys
       None) if that is 0. If ``dw_streaming_at_budget`` it gets an extension
       e = min(30, T - 25), T being the time left on the deadline when its budget ends, granted
       only if e > 5.
    2. If ``dw_primary`` (DoubleWord holds both Tier 0 and the primary seat) the primary is not
       called. Otherwise the primary runs for primary_budget(T) from the end of Tier 0.
    3. The fallback starts next, with budget b = fallback_budget(T, route, complexity); if b is
       None the remaining keys are None. Its own deadline is start + b, but the outer gate
       cancels it at gen_timeout_s + 15 if that comes first.

    Return keys: tier0_start, tier0_end, primary_start, primary_end, fallback_start,
    fallback_requested_end, gate, fallback_end, fallback_granted (fallback_end - fallback_start).
    """
    raise NotImplementedError

"""Event-loop blockers measured by py-spy on the 2026-10-19 boot.

1. memory_quantizer: a full gc.collect() every ~10 s, 1.2-1.6 s each, freeing
   ~0 MB -- 25 s of every 5 min of kernel loop time. The trigger read a boot
   ramp as an "emergency" trend (fixed 10 s/sample horizon, confidence from
   low variance), pre-empted a tier already reached, and nothing read back
   what each run freed.
2. coding_council ResourceMonitor: psutil.cpu_percent(interval=0.1) slept
   100 ms on the loop per /health status build (8.6 s per 5 min).
"""

from __future__ import annotations

import asyncio
import time

import pytest

np = pytest.importorskip("numpy")
psutil = pytest.importorskip("psutil")

from backend.core import memory_quantizer as mq  # noqa: E402
from backend.core.memory_quantizer import (  # noqa: E402
    MemoryMetrics,
    MemoryPressure,
    MemoryQuantizer,
    MemoryTier,
    OptimizationStrategy as S,
    PredictiveMemoryPlanner,
    StrategyYieldLedger,
)


def _metric(t: float, pct: float, rss_gb: float = 2.0, avail_gb: float = 8.0) -> MemoryMetrics:
    return MemoryMetrics(
        timestamp=t, process_memory_gb=rss_gb, system_memory_gb=64.0,
        system_memory_percent=pct, system_memory_available_gb=avail_gb,
        tier=PredictiveMemoryPlanner._usage_to_tier(pct), pressure=MemoryPressure.NORMAL,
    )


def _planner(series, step_s: float = 10.0) -> PredictiveMemoryPlanner:
    p = PredictiveMemoryPlanner()
    for i, pct in enumerate(series):
        p.add_metrics(_metric(1000.0 + i * step_s, pct))
    return p


# ---------------------------------------------------------------------------
# Forecast
# ---------------------------------------------------------------------------

def test_a_boot_ramp_that_levelled_off_is_not_an_emergency():
    # Models load (55% -> 85%), then the host is steady at 85%.
    ramp = list(np.linspace(55, 85, 25)) + [85.0] * 25
    tier, _ = _planner(ramp).predict_memory_pressure(horizon_minutes=5)
    assert tier is PredictiveMemoryPlanner._usage_to_tier(85.0)
    assert tier is not MemoryTier.EMERGENCY


def test_a_sustained_climb_is_forecast_with_confidence():
    climb = list(np.linspace(60, 80, 50))
    tier, confidence = _planner(climb).predict_memory_pressure(horizon_minutes=5)
    assert tier.severity > PredictiveMemoryPlanner._usage_to_tier(80.0).severity
    assert confidence > 0.9


def test_never_extrapolates_past_the_observed_span():
    # 10 samples, 1 s apart, +1 %/s: 5 min ahead would be +300 %, the data
    # supports 9 s.
    tier, _ = _planner([50.0 + i for i in range(10)], step_s=1.0).predict_memory_pressure(5)
    assert tier is PredictiveMemoryPlanner._usage_to_tier(59.0 + 9.0)


def test_flat_noise_has_no_trend():
    rng = np.random.default_rng(3)
    flat = list(70 + rng.normal(0, 0.3, 50))
    tier, _ = _planner(flat).predict_memory_pressure(5)
    assert tier is PredictiveMemoryPlanner._usage_to_tier(flat[-1])


def test_preempt_only_a_forecast_worse_than_now(monkeypatch):
    act = MemoryQuantizer._pressure_action
    assert act(MemoryTier.CRITICAL, MemoryTier.EMERGENCY, 1.0) == "react"
    assert act(MemoryTier.CONSTRAINED, MemoryTier.CRITICAL, 0.95) == "preempt"
    assert act(MemoryTier.CONSTRAINED, MemoryTier.CRITICAL, 0.10) is None
    assert act(MemoryTier.ELEVATED, MemoryTier.ELEVATED, 1.0) is None
    monkeypatch.setattr(mq, "PREDICT_CONFIDENCE", 0.99)
    assert act(MemoryTier.CONSTRAINED, MemoryTier.CRITICAL, 0.95) is None


def test_footprint_jitter_is_the_series_own_noise():
    p = PredictiveMemoryPlanner()
    rss = [2.0 + (0.001 if i % 2 else 0.0) for i in range(30)]  # ~1 MB wobble
    for i, r in enumerate(rss):
        p.add_metrics(_metric(i * 10.0, 70.0, rss_gb=r))
    noise_p, noise_s = p.footprint_jitter_mb()
    assert 0.5 < noise_p < 3.0
    assert noise_s == 0.0


# ---------------------------------------------------------------------------
# Yield ledger
# ---------------------------------------------------------------------------

def test_unmeasured_strategies_run_and_ineffective_ones_back_off(monkeypatch):
    monkeypatch.setattr(mq, "YIELD_REPROBE_MAX_S", 35.0)
    ledger = StrategyYieldLedger(base_s=10.0)
    assert ledger.allows(S.AGGRESSIVE_GC, severity=4, now=0.0)
    delays = []
    now = 0.0
    for _ in range(4):
        ledger.record(S.AGGRESSIVE_GC, freed_process_mb=0.4, freed_system_mb=-3.0,
                      cost_s=1.3, jitter=(1.0, 50.0), severity=4, now=now)
        snap = ledger.snapshot()["aggressive_gc"]
        rec = ledger._records[S.AGGRESSIVE_GC]
        delays.append(rec.suspended_until - now)
        assert not ledger.allows(S.AGGRESSIVE_GC, severity=4, now=now + delays[-1] - 0.01)
        now += delays[-1]
        assert ledger.allows(S.AGGRESSIVE_GC, severity=4, now=now)
    assert delays == [10.0, 20.0, 35.0, 35.0]
    assert snap["runs"] == 4 and snap["effective_runs"] == 0


def test_worse_pressure_lifts_a_suspension_and_a_real_yield_clears_it():
    ledger = StrategyYieldLedger(base_s=60.0)
    ledger.record(S.AGGRESSIVE_GC, freed_process_mb=0.0, freed_system_mb=0.0,
                  cost_s=1.0, jitter=(1.0, 1.0), severity=4, now=0.0)
    assert not ledger.allows(S.AGGRESSIVE_GC, severity=4, now=1.0)
    assert ledger.allows(S.AGGRESSIVE_GC, severity=5, now=1.0)
    assert ledger.record(S.AGGRESSIVE_GC, freed_process_mb=300.0, freed_system_mb=0.0,
                         cost_s=1.0, jitter=(1.0, 1.0), severity=5, now=2.0)
    assert ledger.allows(S.AGGRESSIVE_GC, severity=0, now=2.0)


def test_out_of_process_frees_count():
    # A model unload frees memory in another process: RSS here is unchanged,
    # system availability rises well past its jitter.
    ledger = StrategyYieldLedger(base_s=10.0)
    assert ledger.record(S.COMPONENT_UNLOAD, freed_process_mb=0.0, freed_system_mb=6000.0,
                         cost_s=2.0, jitter=(5.0, 400.0), severity=4, now=0.0)


# ---------------------------------------------------------------------------
# optimize_memory: measured, then governed
# ---------------------------------------------------------------------------

def _quantizer(monkeypatch, tier: MemoryTier):
    monkeypatch.setattr(mq, "STRATEGY_SETTLE_S", 0.0)
    q = MemoryQuantizer()
    fixed = _metric(time.time(), 90.0)
    fixed.tier = tier
    monkeypatch.setattr(q, "get_current_metrics", lambda: fixed)
    monkeypatch.setattr(q, "_footprint_mb", staticmethod(lambda: (2048.0, 8192.0)))
    applied = []

    async def apply(strategy):
        applied.append(strategy)

    monkeypatch.setattr(q, "_apply_strategy", apply)
    return q, applied


def test_a_cleanup_that_frees_nothing_stops_running(monkeypatch):
    q, applied = _quantizer(monkeypatch, MemoryTier.EMERGENCY)

    async def run():
        first = await q.optimize_memory()
        second = await q.optimize_memory()
        return first, second

    first, second = asyncio.run(run())
    assert first.strategies_applied and len(applied) == len(first.strategies_applied)
    assert second.strategies_applied == [] and second.metadata["suspended"]
    assert len(applied) == len(first.strategies_applied), "a zero-yield strategy ran again"
    yield_ = q.get_status()["statistics"]["strategy_yield"]
    assert all(v["effective_runs"] == 0 and v["suspended_for_s"] > 0 for v in yield_.values())


def test_the_reported_total_is_what_the_strategies_were_measured_to_free(monkeypatch):
    q, _ = _quantizer(monkeypatch, MemoryTier.ELEVATED)
    # Each strategy: RSS drops 40 MB, or system availability rises 300 MB.
    readings = iter([(2048.0, 8000.0), (2008.0, 8000.0),
                     (2008.0, 8000.0), (2008.0, 8300.0)] * 4)
    monkeypatch.setattr(q, "_footprint_mb", staticmethod(lambda: next(readings)))
    result = asyncio.run(q.optimize_memory())
    expected = [40.0, 300.0, 40.0, 300.0][: len(result.strategies_applied)]
    assert result.memory_freed_mb == pytest.approx(sum(expected))


def test_no_unmeasured_gc_after_the_strategies(monkeypatch):
    q, _ = _quantizer(monkeypatch, MemoryTier.ELEVATED)
    calls = []
    monkeypatch.setattr(mq.gc, "collect", lambda *a: calls.append(a) or 0)
    asyncio.run(q.optimize_memory())
    assert calls == [], "optimize_memory collected outside a measured strategy"


# ---------------------------------------------------------------------------
# Coding council: status reads never sleep on the loop
# ---------------------------------------------------------------------------

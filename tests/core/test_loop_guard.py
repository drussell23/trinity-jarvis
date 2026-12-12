"""core.loop_guard: a recurring loop can never spin.

Every vector by which a compute-before-sleep loop spun is driven here: an
interval computation that raises, and a value that is not a positive finite
number. Each must still await a positive wait, back off with jitter, be said
through recurring_failure (K6), and reset on recovery. Cancellation always
propagates.
"""
from __future__ import annotations

import asyncio
import math
import random
from typing import Any, Dict, List

import pytest

from backend.core import loop_guard as lg
from backend.core import recurring_failure as rf

_real_sleep = asyncio.sleep

RAW: Dict[str, Any] = {"min_yield_s": 0.01, "max_interval_s": 100, "error_backoff_base_s": 1,
                       "error_backoff_max_s": 8, "jitter_ratio": 0.2,
                       "min_interval_s": {"probe": 5}}


@pytest.fixture()
def waits(monkeypatch) -> List[float]:
    """Every wait the guard awaits (no real sleeping), under RAW."""
    taken: List[float] = []

    async def _sleep(s: float) -> None:
        taken.append(s)
        await _real_sleep(0)                  # yields, as a real wait does

    monkeypatch.setattr(lg.asyncio, "sleep", _sleep)
    monkeypatch.setattr(lg, "policy", lambda: lg.parse(dict(RAW)))
    rf.reset_for_tests()
    yield taken
    rf.reset_for_tests()


def _pacer(site: str = "loop", fallback_s: float = 30.0) -> lg.Pacer:
    return lg.Pacer(site, fallback_s=fallback_s, rng=random.Random(7))


# -- the policy ------------------------------------------------------------------------------------------------


def test_the_real_policy_holds():
    from backend.core import policy_file
    found = lg.parse(policy_file.section(lg.SECTION))
    assert found.min_yield_s > 0 and found.floor("governed_loop.health_probe") == 5


@pytest.mark.parametrize("over", [{"min_yield_s": 0}, {"min_yield_s": float("nan")}, {"jitter_ratio": 1},
                                  {"error_backoff_base_s": 0.001}, {"error_backoff_max_s": 0.5},
                                  {"max_interval_s": 0.001}, {"min_interval_s": {"probe": 1000}},
                                  {"min_interval_s": [5]}, {"min_yield_s": True}])
def test_bounds_that_do_not_hold_are_refused(over):
    with pytest.raises(ValueError):
        lg.parse({**RAW, **over})


def test_an_unreadable_policy_is_said_and_none(monkeypatch, caplog):
    from backend.core import policy_file
    monkeypatch.setattr(policy_file, "section", lambda _n: {"min_yield_s": -1})
    rf.reset_for_tests()
    with caplog.at_level("WARNING"):
        assert lg.policy() is None
    assert "loop_guard policy" in caplog.text


# -- a valid interval ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("value,wait", [(30, 30.0), (0.001, 0.01), (1e9, 100.0)])
async def test_a_valid_interval_is_clamped_to_the_policy(waits, value, wait):
    assert await _pacer().sleep(lambda: value) == wait
    assert waits == [wait]


async def test_a_sites_own_floor_applies(waits):
    assert await _pacer("probe").sleep(lambda: 1) == 5.0


async def test_an_async_computation_is_awaited(waits):
    async def _compute() -> float:
        return 12.0
    assert await _pacer().sleep(_compute) == 12.0


# -- every spin vector -----------------------------------------------------------------------------------------


def _raises() -> float:
    raise RuntimeError("fsm broke")


@pytest.mark.parametrize("compute", [_raises, lambda: None, lambda: math.nan, lambda: math.inf, lambda: -math.inf,
                                     lambda: 0, lambda: -3, lambda: True, lambda: "30"],
                         ids=["raises", "none", "nan", "inf", "-inf", "zero", "negative", "bool", "string"])
async def test_every_spin_vector_backs_off_with_a_positive_wait(waits, compute):
    pacer = _pacer()
    got = [await pacer.sleep(compute) for _ in range(6)]
    assert all(w >= RAW["min_yield_s"] and math.isfinite(w) for w in got)
    assert got[0] == pytest.approx(1, rel=0.2) and got[1] == pytest.approx(2, rel=0.2)
    assert got[3] == pytest.approx(8, rel=0.2) and all(w <= 8 for w in got)   # capped at error_backoff_max_s
    assert pacer.failures == 6 and waits == got


async def test_recovery_resets_the_backoff(waits):
    pacer = _pacer()
    for _ in range(3):
        await pacer.sleep(_raises)
    assert await pacer.sleep(lambda: 30) == 30.0 and pacer.failures == 0
    assert await pacer.sleep(_raises) == pytest.approx(1, rel=0.2)


async def test_jitter_spreads_failing_loops(waits):
    first = {await lg.Pacer("x", fallback_s=1, rng=random.Random(seed)).sleep(_raises) for seed in range(20)}
    assert len(first) > 1 and all(0.8 <= w <= 1.2 for w in first)


async def test_a_failure_is_said_through_k6_rate_limited(waits, caplog):
    pacer = _pacer("governed_loop.health_probe")
    with caplog.at_level("WARNING"):
        for _ in range(5):
            await pacer.sleep(_raises)
    said = [r for r in caplog.records if "governed_loop.health_probe" in r.getMessage()]
    assert len(said) == 1 and "fsm broke" in said[0].getMessage()


async def test_failed_backs_off_the_ticks_own_error(waits):
    pacer = _pacer()
    assert await pacer.failed(RuntimeError("tick")) == pytest.approx(1, rel=0.2)
    assert await pacer.failed(RuntimeError("tick")) == pytest.approx(2, rel=0.2)


# -- cancellation ----------------------------------------------------------------------------------------------


async def test_cancellation_in_the_computation_propagates(waits):
    def _cancelled() -> float:
        raise asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await _pacer().sleep(_cancelled)
    assert waits == []


async def test_cancellation_handed_to_failed_propagates(waits):
    with pytest.raises(asyncio.CancelledError):
        await _pacer().failed(asyncio.CancelledError())
    assert waits == []


# -- without a policy --------------------------------------------------------------------------------------------


async def test_without_a_policy_a_failure_waits_the_loops_own_base(waits, monkeypatch):
    monkeypatch.setattr(lg, "policy", lambda: None)
    assert await _pacer(fallback_s=30).sleep(_raises) == 30.0
    assert await _pacer(fallback_s=30).sleep(lambda: 7) == 7.0


async def test_without_a_policy_or_a_usable_base_the_loop_ends_loudly(waits, monkeypatch):
    monkeypatch.setattr(lg, "policy", lambda: None)
    with pytest.raises(lg.LoopGuardUnavailable):
        await _pacer(fallback_s=0).sleep(_raises)
    assert waits == []


# -- the governed loop's loops -----------------------------------------------------------------------------------


def _gls(fsm_interval: Any, base: float = 30.0) -> Any:
    from unittest.mock import MagicMock
    from backend.core.ouroboros.governance.governed_loop_service import GovernedLoopService
    gls = object.__new__(GovernedLoopService)
    gls._config = MagicMock(health_probe_interval_s=base)
    gls._generator = MagicMock()
    gls._generator._primary = None
    if isinstance(fsm_interval, Exception):
        gls._generator.fsm.recommended_probe_interval.side_effect = fsm_interval
    else:
        gls._generator.fsm.recommended_probe_interval.return_value = fsm_interval
    return gls


async def _ticks(loop: Any, waits: List[float], n: int) -> None:
    """Run *loop* until it has awaited *n* waits; a spin would never get there."""
    task = asyncio.ensure_future(loop())
    for _ in range(10000):
        if len(waits) >= n or task.done():
            break
        await _real_sleep(0)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("fsm_interval", [RuntimeError("fsm"), math.nan, 0.0, None],
                         ids=["raises", "nan", "zero", "none"])
async def test_the_health_probe_loop_never_spins(waits, fsm_interval):
    gls = _gls(fsm_interval)
    await _ticks(gls._health_probe_loop, waits, 3)
    assert len(waits) >= 3 and all(w >= RAW["min_yield_s"] for w in waits)
    assert waits[1] > waits[0]                                   # backing off, not retrying at once


async def test_the_health_probe_loop_keeps_its_cadence_when_healthy(waits):
    gls = _gls(12.0)
    await _ticks(gls._health_probe_loop, waits, 2)
    assert waits[:2] == [12.0, 12.0]


async def test_a_health_probe_without_a_generator_waits_its_base(waits):
    gls = _gls(1.0, base=0.0)
    gls._generator = None
    await _ticks(gls._health_probe_loop, waits, 2)            # base 0 used to be sleep(0) forever
    assert waits[1] > waits[0] >= RAW["min_yield_s"]


async def test_a_cancelled_health_probe_loop_returns(waits):
    gls = _gls(12.0)
    task = asyncio.ensure_future(gls._health_probe_loop())
    await _real_sleep(0)
    task.cancel()
    assert await asyncio.wait_for(task, 2) is None


@pytest.mark.parametrize("env", ["junk", "nan", "0", "-1", "inf"])
async def test_the_failover_and_breaker_loops_never_spin_on_their_env(waits, monkeypatch, env):
    from unittest.mock import MagicMock
    from backend.core.ouroboros.governance.governed_loop_service import GovernedLoopService
    monkeypatch.setenv("JARVIS_FAILOVER_TICK_INTERVAL_S", env)
    monkeypatch.setenv("JARVIS_TRANSPORT_BREAKER_PROBE_INTERVAL_S", env)
    gls = object.__new__(GovernedLoopService)
    gls._config, gls._failover_controller = MagicMock(), None
    for loop in (gls._failover_loop, gls._transport_breaker_probe_loop):
        waits.clear()
        await _ticks(loop, waits, 3)
        assert len(waits) >= 3 and waits[1] > waits[0] >= RAW["min_yield_s"]


async def test_the_health_probe_wait_is_capped_at_twice_its_base(waits):
    gls = _gls(80.0, base=30.0)
    await _ticks(gls._health_probe_loop, waits, 1)
    assert waits[0] == 60.0


async def test_a_failing_probe_backs_off_instead_of_keeping_pace(waits):
    gls = _gls(12.0)

    async def _broken() -> None:
        raise RuntimeError("probe wiring broke")
    gls._probe_health_once = _broken
    await _ticks(gls._health_probe_loop, waits, 6)
    assert any(w < 12.0 for w in waits[1::2])                   # the failure's backoff, between probes


async def test_a_failing_breaker_tick_backs_off(waits, monkeypatch):
    from unittest.mock import MagicMock
    from backend.core.ouroboros.governance import transport_circuit_breaker as tcb
    from backend.core.ouroboros.governance.governed_loop_service import GovernedLoopService

    def _broken() -> bool:
        raise RuntimeError("breaker broke")
    monkeypatch.setattr(tcb, "breaker_enabled", _broken)
    monkeypatch.setenv("JARVIS_TRANSPORT_BREAKER_PROBE_INTERVAL_S", "40")
    gls = object.__new__(GovernedLoopService)
    gls._config = MagicMock()
    await _ticks(gls._transport_breaker_probe_loop, waits, 4)
    assert waits[0] == 40.0 and waits[1] < 40.0


# -- the wait known before it is taken ---------------------------------------------------------------------------


@pytest.mark.parametrize("value,wait", [(30, 30.0), (2, 5.0), (0.001, 5.0), (1e9, 100.0)])
async def test_bounded_is_the_wait_the_pacer_takes(waits, value, wait):
    assert lg.bounded("probe", value) == wait
    assert await _pacer("probe").sleep(lambda: value) == wait          # one clamp, never two answers


@pytest.mark.parametrize("value", [math.nan, math.inf, 0, -1, None, True, "5"])
def test_bounded_refuses_what_is_not_a_wait(waits, value):
    with pytest.raises(lg.LoopIntervalError):
        lg.bounded("probe", value)


def test_bounded_without_a_policy_is_the_value_itself(monkeypatch):
    monkeypatch.setattr(lg, "policy", lambda: None)
    assert lg.bounded("probe", 2) == 2.0
    with pytest.raises(lg.LoopIntervalError):
        lg.bounded("probe", 0)

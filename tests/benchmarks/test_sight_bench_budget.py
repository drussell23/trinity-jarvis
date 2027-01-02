"""The sight benchmark's caps: $1.50 a run, $5.00 a baseline, never passed -- against the real ledger."""
from __future__ import annotations

import asyncio

import pytest

from backend.core import spend_ledger as sl
from backend.core import task_budget
from backend.core.ouroboros.governance import paid_lanes
from scripts.benchmarks.sight import budget
from backend.core.spend_allowance import Allowance

UNLIMITED = Allowance(*[float("inf")] * 5, 0.0)

MODEL = "claude-haiku-5-5"


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    path = tmp_path / "spend" / "ledger.db"
    monkeypatch.setattr(sl, "ledger_path", lambda: path)
    for env in ("JARVIS_CLAUDE_ENABLED", "JARVIS_PROVIDER_CLAUDE_DISABLED", paid_lanes.MASTER_ENV):
        monkeypatch.delenv(env, raising=False)
    monkeypatch.setenv("JARVIS_CLAUDE_DAILY_CAP_USD", "1000")     # neither the day's cap nor the
    monkeypatch.setattr("backend.core.spend_allowance.current", lambda: UNLIMITED)    # allowance is what is tested here
    yield path
    asyncio.run(sl.close_ledger())


@pytest.fixture
def roomy_pool(monkeypatch):
    """The benchmark's daily pool out of the way: the frames alone decide."""
    from backend.core import spend_pools
    monkeypatch.setattr(spend_pools, "caps_for", lambda job: None)


def test_the_policys_caps_are_the_operators_lock():
    assert task_budget.limits(budget.RUN_PROFILE)[1] == 1.50
    assert task_budget.limits(budget.BASELINE_PROFILE)[1] == 5.00


def test_the_benchmarks_pool_is_its_own_and_holds_the_baselines_five_dollars():
    from backend.core import spend_pools
    caps = spend_pools.caps_for(budget.JOB)
    assert caps is not None and caps.pool.name == "sight_benchmark" and caps.pool.daily_cap_usd == 5.00


def test_a_run_is_a_frame_inside_its_baseline():
    run = budget.run_frame("r1")
    assert [frame.scope for frame in run.frames()] == [budget.RUN_PROFILE, budget.BASELINE_PROFILE]
    assert run.parent.task_id == budget.baseline_frame().task_id        # the same pool, wherever it is made


async def _many(frame, count: int, usd: float):
    async def one():
        try:
            return await budget.reserve(frame, "claude", MODEL, usd)
        except budget.Capped as exc:
            return exc
    return await asyncio.gather(*(one() for _ in range(count)))


def test_eight_calls_at_once_never_pass_the_runs_cap(ledger, roomy_pool):
    """8 in flight at $0.25 each: exactly 6 fit in $1.50; the other 2 are refused, nothing sent."""
    done = asyncio.run(_many(budget.run_frame("r1"), 8, 0.25))
    held = [one for one in done if not isinstance(one, budget.Capped)]
    assert len(held) == 6 and sum(one.reserved_usd for one in held) == pytest.approx(1.50)
    assert all("its cap is $1.50" in str(one) for one in done if isinstance(one, budget.Capped))


def test_runs_of_one_baseline_share_its_five_dollars_across_frames_made_apart(ledger, roomy_pool):
    """Four runs, each frame made on its own (as four processes would): $1.50 + $1.50 + $1.50 + $0.50."""
    async def spend():
        got = []
        for name in ("r1", "r2", "r3", "r4"):
            done = await _many(budget.run_frame(name), 6, 0.25)
            got.append(sum(one.reserved_usd for one in done if not isinstance(one, budget.Capped)))
        return got
    assert asyncio.run(spend()) == pytest.approx([1.50, 1.50, 1.50, 0.50])


def test_a_call_past_the_baseline_names_the_baseline_and_its_cap(ledger, roomy_pool):
    async def spend():
        for name in ("r1", "r2", "r3"):
            await _many(budget.run_frame(name), 6, 0.25)
        await _many(budget.run_frame("r4"), 2, 0.25)                 # the baseline is now at $5.00
        with pytest.raises(budget.Capped) as refused:
            await budget.reserve(budget.run_frame("r5"), "claude", MODEL, 0.01)
        return str(refused.value)
    assert "its cap is $5.00" in asyncio.run(spend())


def test_another_baseline_is_another_pool(ledger, roomy_pool):
    async def spend():
        await _many(budget.run_frame("r1", budget.baseline_frame("first")), 6, 0.25)
        return await _many(budget.run_frame("r1", budget.baseline_frame("second")), 6, 0.25)
    assert not any(isinstance(one, budget.Capped) for one in asyncio.run(spend()))


def test_a_released_hold_gives_its_room_back(ledger, roomy_pool):
    async def spend():
        frame = budget.run_frame("r1")
        held = await _many(frame, 6, 0.25)
        await sl.release(held[0], "never sent")
        return await budget.reserve(frame, "claude", MODEL, 0.25)
    assert asyncio.run(spend()).reserved_usd == 0.25


def test_the_benchmarks_daily_pool_refuses_as_capped_too(ledger):
    """With the real pool: $5.00 a day for the benchmark, whatever the frames have left."""
    async def spend():
        for name in ("first", "second", "third", "fourth"):
            await _many(budget.run_frame("r", budget.baseline_frame(name)), 5, 0.25)     # 4 x $1.25
        with pytest.raises(budget.Capped) as refused:
            await budget.reserve(budget.run_frame("r", budget.baseline_frame("fifth")), "claude", MODEL, 0.25)
        return str(refused.value)
    assert "sight_benchmark" in asyncio.run(spend())


def test_work_inside_a_runs_scope_sees_its_frame():
    assert task_budget.current() is None
    with budget.run_scope("r9") as frame:
        assert task_budget.current() is frame and frame.scope == budget.RUN_PROFILE
    assert task_budget.current() is None

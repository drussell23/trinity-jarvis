"""The three offload pools as leased resources, and the small stops Fix 2 added.

Adversarial: the last holder letting go while a new user arrives (the new
user must get a NEW pool at once, never the one being drained), two holders,
a pool nobody ever built, a sensor asleep for a day, an observer the server
did not start, an index build cut short.
"""
from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from typing import Any, List

import pytest

from backend.core import policy_file
from backend.core import shared_resources as sr
from backend.core.ouroboros.governance import ast_compile_helper as ach
from backend.core.ouroboros.governance import cooperative_fs_io as fsio
from backend.core.ouroboros.governance import operation_advisor as adv
from backend.core.ouroboros.governance import target_stratification as ts

#: (the shared resource, the module, the module's slot, what builds the pool, the lock its slot is swapped under)
POOLS = [
    pytest.param(fsio.SHARED_POOL, fsio, "_FS_PROCESS_POOL", "_get_fs_process_pool", "_FS_PROCESS_POOL_LOCK", id="fs"),
    pytest.param(ach.SHARED_POOL, ach, "_pool", "_get_pool", "_pool_lock", id="ast"),
    pytest.param(adv.SHARED_POOL, adv, "_ADVISOR_BLAST_EXECUTOR", "_get_advisor_blast_executor",
                 "_ADVISOR_BLAST_EXECUTOR_INIT_LOCK", id="advisor"),
]


def _empty_slots() -> None:
    """Every pool out of its slot and drained: a pool another test of the same process left there."""
    for param in POOLS:
        shared = param.values[0]
        shared.reset_for_tests()
        left = shared._leases.detach("held")
        if left is not None:
            (sr.drain_threads if shared is adv.SHARED_POOL else sr.drain_pool)(left, 20.0)


@pytest.fixture(autouse=True)
def _no_linger(monkeypatch):
    section = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda name: (
        {"linger_s": 0, "stop_timeout_s": 20} if name == sr.SECTION else section(name)))
    sr.reset_for_tests()
    _empty_slots()
    yield
    _empty_slots()
    sr.reset_for_tests()


def _workers(pool: Any) -> List[Any]:
    return list((getattr(pool, "_processes", None) or {}).values()) or list(getattr(pool, "_threads", ()))


def _running(parts: List[Any]) -> List[Any]:
    return [p for p in parts if sr._alive(p)]


@pytest.mark.parametrize("shared, module, slot, build, lock", POOLS)
async def test_the_last_holder_drains_the_pool_and_the_next_use_builds_a_new_one(shared, module, slot, build, lock):
    holding = sr.Holding()
    assert await holding.take(shared) and getattr(module, slot) is None, "holding builds nothing"
    pool = getattr(module, build)()
    assert pool.submit(pow, 2, 5).result(60) == 32
    workers = _workers(pool)
    assert workers and getattr(module, slot) is pool
    await holding.release()
    assert getattr(module, slot) is None and _running(workers) == [], "drained when the release returned"
    again = getattr(module, build)()
    try:
        assert again is not pool and again.submit(pow, 2, 2).result(60) == 4
    finally:
        setattr(module, slot, None)
        again.shutdown(wait=True)


@pytest.mark.parametrize("shared, module, slot, build, lock", POOLS)
async def test_a_second_holder_keeps_the_pool_through_the_firsts_release(shared, module, slot, build, lock):
    first, second = sr.Holding(), sr.Holding()
    await first.take(shared)
    await second.take(shared)
    pool = getattr(module, build)()
    assert pool.submit(pow, 3, 2).result(60) == 9
    await first.release()
    await first.release()
    assert getattr(module, slot) is pool and pool.submit(pow, 3, 3).result(60) == 27, "still the sibling's"
    await second.release()
    assert getattr(module, slot) is None and _running(_workers(pool)) == []


@pytest.mark.parametrize("shared, module, slot, build, lock", POOLS)
async def test_a_user_arriving_mid_drain_gets_a_new_pool_at_once(shared, module, slot, build, lock, monkeypatch):
    """The retiring pool leaves its slot BEFORE its drain: nobody is ever handed a pool that is shutting down."""
    gate, draining = threading.Event(), threading.Event()
    kind = "drain_pool" if shared is not adv.SHARED_POOL else "drain_threads"
    drain = getattr(sr, kind)

    def held(pool: Any, *args: Any, **kwargs: Any) -> str:
        draining.set()
        gate.wait(30)
        return drain(pool, *args, **kwargs)
    monkeypatch.setattr(sr, kind, held)
    holding = sr.Holding()
    await holding.take(shared)
    old = getattr(module, build)()
    assert old.submit(pow, 2, 3).result(60) == 8
    leaving = asyncio.ensure_future(holding.release())
    assert await asyncio.to_thread(draining.wait, 30), "the drain is under way"
    try:
        assert getattr(module, slot) is None and not leaving.done(), "out of its slot; its drain has not finished"
        arriving = sr.Holding()
        assert await asyncio.wait_for(arriving.take(shared), 5), "a new hold does not wait for the drain"
        new = getattr(module, build)()
        assert new is not old and new.submit(pow, 5, 2).result(60) == 25, "a fresh pool, working, mid-drain"
    finally:
        gate.set()
    await asyncio.wait_for(leaving, 60)
    assert getattr(module, slot) is new, "the old pool's drain never touched the new one"
    assert _running(_workers(old)) == [] and new.submit(pow, 5, 1).result(60) == 5
    await arriving.release()
    assert getattr(module, slot) is None and _running(_workers(new)) == []


@pytest.mark.parametrize("shared, module, slot, build, lock", POOLS)
async def test_the_drain_does_not_wait_behind_the_loops_default_pool(shared, module, slot, build, lock):
    """The default pool is where every sensor's blocking work queues. With its
    one thread taken, a stop that used it (``asyncio.to_thread``) would wait
    for the load it is there to end."""
    from concurrent.futures import ThreadPoolExecutor
    loop, gate, taken = asyncio.get_running_loop(), threading.Event(), threading.Event()
    loop.set_default_executor(ThreadPoolExecutor(max_workers=1, thread_name_prefix="default-full"))
    loop.run_in_executor(None, lambda: (taken.set(), gate.wait(60)))
    try:
        while not taken.is_set():
            await asyncio.sleep(0.01)
        holding = sr.Holding()
        await holding.take(shared)
        pool = getattr(module, build)()
        assert pool.submit(pow, 2, 4).result(60) == 16
        workers = _workers(pool)
        try:
            await asyncio.wait_for(holding.release(), 30)
        except asyncio.TimeoutError:
            raise AssertionError("the drain is queued behind the default pool") from None
        assert getattr(module, slot) is None and _running(workers) == []
    finally:
        gate.set()


@pytest.mark.parametrize("shared, module, slot, build, lock", POOLS)
async def test_a_pool_nobody_built_is_released_without_building_one(shared, module, slot, build, lock):
    holding = sr.Holding()
    await holding.take(shared)
    await holding.release()
    assert getattr(module, slot) is None and shared.holders() == 0 and shared.running() is None


@pytest.mark.parametrize("shared, module, slot, build, lock", POOLS)
def test_the_slot_is_emptied_under_the_lock_its_builder_takes(shared, module, slot, build, lock):
    """Detach and build share one lock: a build can never see a half-swapped slot."""
    detach = shared._leases.detach
    marker, taken = object(), []
    setattr(module, slot, marker)
    real = getattr(module, lock)

    class Watched:
        def __enter__(self) -> None:
            real.acquire()
            taken.append(getattr(module, slot))

        def __exit__(self, *exc: Any) -> None:
            taken.append(getattr(module, slot))
            real.release()
    try:
        setattr(module, lock, Watched())
        assert detach("held") is marker
    finally:
        setattr(module, lock, real)
        setattr(module, slot, None)
    assert taken == [marker, None], "swapped inside the lock"
    assert detach("held") is None, "nothing built: nothing to drain"


def test_the_ast_pools_shutdown_says_what_happened():
    assert ach.shutdown_pool() == "idle"
    pool = ach._get_pool()
    assert pool.submit(pow, 2, 2).result(60) == 4
    workers = _workers(pool)
    assert ach.shutdown_pool(deadline_s=20.0) == "graceful" and ach._pool is None and _running(workers) == []
    assert ach.shutdown_pool() == "idle"


def test_a_stuck_ast_worker_is_escalated_and_said(caplog):
    import logging
    pool = ach._get_pool()
    assert pool.submit(pow, 2, 2).result(60) == 4
    pool.submit(time.sleep, 600)
    workers = _workers(pool)
    time.sleep(0.2)
    with caplog.at_level(logging.WARNING, logger=ach.logger.name):
        assert ach.shutdown_pool(deadline_s=0.3) == "escalated"
    assert _running(workers) == [] and ach._pool is None
    said = [r.getMessage() for r in caplog.records if "ORACLE_TEARDOWN_ESCALATION" in r.getMessage()]
    assert len(said) == 1 and "past 0.3s deadline" in said[0]


def test_what_the_ast_drain_is_told(monkeypatch):
    """A holder letting go lets queued parses finish within the policy's bound; a shutdown drops them; no time is 0."""
    told: List[Any] = []
    monkeypatch.setattr(sr, "drain_pool", lambda pool, deadline, *, drop_queued=False: told.append(
        (pool, deadline, drop_queued)) or "graceful")
    asyncio.run(ach._drain_ast_pool("pool-a"))
    assert told == [("pool-a", 20.0, False)], "the policy's stop_timeout_s, and queued work is kept"
    told.clear()
    ach._pool = "pool-b"
    assert ach.shutdown_pool(deadline_s=-5) == "graceful" and ach._pool is None
    assert told == [("pool-b", 0.0, True)], "a negative deadline is no time, said as 0"
    told.clear()
    asyncio.run(ach._drain_ast_pool(None))
    assert told == [], "nothing was built: nothing to drain"


def test_a_negative_deadline_is_no_wait_and_never_an_error():
    pool = ach._get_pool()
    assert pool.submit(pow, 2, 2).result(60) == 4
    workers = _workers(pool)
    assert ach.shutdown_pool(deadline_s=-5) in ("graceful", "escalated") and _running(workers) == []


# ------------------------------------------------------------------ DocStalenessSensor.stop
async def test_a_doc_sensor_asleep_until_its_next_poll_is_stopped_now(tmp_path, monkeypatch):
    from backend.core.ouroboros.governance.intake.sensors import doc_staleness_sensor as dss
    monkeypatch.setattr(dss, "sensor_enabled", lambda: True)
    sensor = dss.DocStalenessSensor(repo="jarvis", router=object(), poll_interval_s=86400, project_root=tmp_path)
    entered = asyncio.Event()

    async def sleeping_loop() -> None:
        entered.set()
        await asyncio.sleep(86400)
    monkeypatch.setattr(sensor, "_poll_loop", sleeping_loop)
    await sensor.start()
    await entered.wait()
    task = sensor._task
    sensor._fs_debounce_task = debounce = asyncio.ensure_future(asyncio.sleep(86400))
    sensor.stop()
    await asyncio.gather(task, debounce, return_exceptions=True)
    assert task.cancelled() and debounce.cancelled() and sensor._running is False
    sensor.stop()                                   # again, with finished tasks: harmless


def test_a_doc_sensor_that_never_started_stops_without_error(tmp_path):
    from backend.core.ouroboros.governance.intake.sensors import doc_staleness_sensor as dss
    sensor = dss.DocStalenessSensor(repo="jarvis", router=object(), project_root=tmp_path)
    sensor.stop()
    assert sensor._task is None and sensor._fs_debounce_task is None and sensor._running is False


# ------------------------------------------------------------------ an index build cut short
@pytest.fixture
def coverage(monkeypatch, tmp_path):
    monkeypatch.setattr(ts, "_coverage_index_enabled", lambda: True)
    monkeypatch.setattr(ts, "_coverage_index_retry_s", lambda: 3600.0)
    ts.reset_coverage_index()
    yield tmp_path
    ts.reset_coverage_index()


async def _trigger(root: Path) -> "asyncio.Task[Any]":
    before = ts.coverage_index_build_tasks()
    assert ts.trigger_coverage_index_build(root) == "started"
    [task] = ts.coverage_index_build_tasks() - before
    return task


async def test_a_cancelled_build_arms_no_cooldown_and_frees_the_next_trigger(coverage, monkeypatch):
    entered = asyncio.Event()

    async def hangs(*args: Any, **kwargs: Any) -> Any:
        entered.set()
        await asyncio.Event().wait()
    monkeypatch.setattr(fsio, "offload", hangs)
    task = await _trigger(coverage)
    await entered.wait()
    assert ts.trigger_coverage_index_build(coverage) == "skipped_running"
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled(), "a cancellation is passed on, not swallowed"
    assert ts._coverage_index_failed_at == {} and ts._coverage_index_building == set()
    assert task not in ts.coverage_index_build_tasks()
    again = await _trigger(coverage)                # "started": no cooldown stands in the way
    again.cancel()
    await asyncio.gather(again, return_exceptions=True)


async def test_a_failed_build_still_arms_the_cooldown(coverage, monkeypatch):
    async def fails(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the pool is gone")
    monkeypatch.setattr(fsio, "offload", fails)
    task = await _trigger(coverage)
    await task
    assert not task.cancelled() and task.exception() is None, "a failure is never raised out of the build"
    assert list(ts._coverage_index_failed_at) == [ts._resolve_scan_root(coverage)]
    assert ts.trigger_coverage_index_build(coverage) == "skipped_failed_cooldown"


def test_settling_a_build_swaps_or_arms_or_neither():
    root = Path("/nowhere/at/all")
    ts.reset_coverage_index()
    try:
        ts._coverage_index_building.add(root)
        ts._settle_coverage_build(root, None, cut_short=True)
        assert (ts._coverage_index_failed_at, ts._coverage_index_building, dict(ts._coverage_index)) == ({}, set(), {})
        ts._coverage_index_building.add(root)
        ts._settle_coverage_build(root, None, cut_short=False)
        assert list(ts._coverage_index_failed_at) == [root] and ts._coverage_index_building == set()
        built = object()
        ts._settle_coverage_build(root, built, cut_short=False)
        assert ts._coverage_index[root] is built and ts._coverage_index_failed_at == {}, "a success clears the cooldown"
    finally:
        ts.reset_coverage_index()

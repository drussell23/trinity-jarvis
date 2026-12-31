"""The guard that lets running operations finish before the services stop."""

from __future__ import annotations

import asyncio

import pytest

from backend.core.resilience.graceful_shutdown import OperationGuard

#: Long enough for a loaded machine; a guard that waits for itself never answers.
ANSWER_S = 5.0


def _answers(coroutine):
    return asyncio.wait_for(coroutine, timeout=ANSWER_S)


async def _both_draining(guard):
    while len(guard.get_stats()["draining_categories"]) < 2:
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_global_shutdown_answers_after_an_operation_has_run():
    guard = OperationGuard()
    async with guard.operation("database"):
        pass

    await _answers(guard.begin_global_shutdown())

    assert guard.is_shutting_down
    assert guard.get_stats()["draining_categories"] == ["database"]
    assert await _answers(guard.wait_for_drain("database", timeout=ANSWER_S))
    assert not guard.try_start("database")


@pytest.mark.asyncio
async def test_shutdown_waits_for_every_running_operation():
    guard = OperationGuard()
    assert guard.try_start("database") and guard.try_start("files")

    everything = asyncio.ensure_future(guard.wait_for_all_drain(timeout=ANSWER_S * 2))
    await _answers(_both_draining(guard))
    guard.finish("database")
    await asyncio.sleep(0)
    assert not everything.done()
    guard.finish("files")

    assert await _answers(everything) is True


@pytest.mark.asyncio
async def test_an_operation_that_never_ends_is_reported_not_waited_for():
    guard = OperationGuard()
    assert guard.try_start("database")

    assert await _answers(guard.wait_for_all_drain(timeout=0.01)) is False
    assert guard.get_total_active() == 1


@pytest.mark.asyncio
async def test_draining_one_kind_takes_the_lock_and_leaves_the_others_open():
    guard = OperationGuard()
    async with guard._lock:
        drain = asyncio.ensure_future(guard.begin_drain("database"))
        await asyncio.sleep(0)
        assert guard.get_stats()["draining_categories"] == []

    await _answers(drain)

    assert not guard.try_start("database")
    assert guard.try_start("files")

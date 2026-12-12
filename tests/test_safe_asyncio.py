# [Ouroboros] Modified by Ouroboros (op=op-01a16906-) at 2026-10-23 13:53 UTC
# Reason: `backend/core/safe_asyncio.py` has no corresponding test module. CREATE `tests/test_safe_asyncio.py` containing focused 

import asyncio
import pytest
from unittest.mock import patch, MagicMock

# Import the module under test
from backend.core.safe_asyncio import (
    get_asyncio_module,
    get_event_loop_safe,
    new_event_loop_safe,
    set_event_loop_safe,
    sleep_safe,
    create_task_safe,
    gather_safe,
    wait_for_safe,
    shield_safe,
    run_safe,
    iscoroutine_safe,
    iscoroutinefunction_safe,
    all_tasks_safe,
    current_task_safe,
    Event,
    Lock,
    Semaphore,
    Queue,
    ensure_asyncio_imported,
    cancel_tasks_safely,
    run_with_timeout_and_cleanup,
    TaskGroup,
    create_subprocess_exec_safe,
    get_subprocess_stats,
)


def test_import_smoke():
    """Test that all public functions and classes can be imported."""
    assert get_asyncio_module is not None
    assert get_event_loop_safe is not None
    assert new_event_loop_safe is not None
    assert set_event_loop_safe is not None
    assert sleep_safe is not None
    assert create_task_safe is not None
    assert gather_safe is not None
    assert wait_for_safe is not None
    assert shield_safe is not None
    assert run_safe is not None
    assert iscoroutine_safe is not None
    assert iscoroutinefunction_safe is not None
    assert all_tasks_safe is not None
    assert current_task_safe is not None
    assert Event is not None
    assert Lock is not None
    assert Semaphore is not None
    assert Queue is not None
    assert ensure_asyncio_imported is not None
    assert cancel_tasks_safely is not None
    assert run_with_timeout_and_cleanup is not None
    assert TaskGroup is not None
    assert create_subprocess_exec_safe is not None
    assert get_subprocess_stats is not None


@pytest.mark.asyncio
async def test_get_event_loop_safe():
    """Test that get_event_loop_safe works correctly."""
    loop = get_event_loop_safe()
    assert loop is not None
    assert hasattr(loop, 'run_until_complete')


@pytest.mark.asyncio
async def test_sleep_safe():
    """Test that sleep_safe works correctly."""
    # Test basic sleep
    await sleep_safe(0.01)
    
    # Test with result
    result = await sleep_safe(0.01, result='test')
    assert result == 'test'


@pytest.mark.asyncio
async def test_create_task_safe():
    """Test that create_task_safe works correctly."""
    async def dummy_coro():
        return 'done'

    task = create_task_safe(dummy_coro())
    assert task is not None
    assert asyncio.isfuture(task)
    
    # Test with name
    task_named = create_task_safe(dummy_coro(), name='test_task')
    assert task_named is not None


@pytest.mark.asyncio
async def test_gather_safe():
    """Test that gather_safe works correctly."""
    async def coro1():
        return 1

    async def coro2():
        return 2

    # Test normal gathering
    results = await gather_safe(coro1(), coro2())
    assert results == [1, 2]

    # Test with return_exceptions=True
    async def failing_coro():
        raise ValueError('test')

    results = await gather_safe(coro1(), failing_coro(), return_exceptions=True)
    assert results[0] == 1
    assert isinstance(results[1], ValueError)


@pytest.mark.asyncio
async def test_wait_for_safe():
    """Test that wait_for_safe works correctly."""
    async def slow_coro():
        await asyncio.sleep(0.1)
        return 'done'

    # Test normal wait
    result = await wait_for_safe(slow_coro(), timeout=1.0)
    assert result == 'done'

    # Test timeout
    async def very_slow_coro():
        await asyncio.sleep(1.0)
        return 'done'

    with pytest.raises(asyncio.TimeoutError):
        await wait_for_safe(very_slow_coro(), timeout=0.01)


@pytest.mark.asyncio
async def test_shield_safe():
    """Test that shield_safe works correctly."""
    async def coro():
        return 'shilded_result'

    result = await shield_safe(coro())
    assert result == 'shilded_result'




@pytest.mark.asyncio
async def test_iscoroutine_safe():
    """Test that iscoroutine_safe works correctly."""
    async def coro():
        pass

    assert iscoroutine_safe(coro())
    assert not iscoroutine_safe(coro)
    assert not iscoroutine_safe('not_a_coroutine')


@pytest.mark.asyncio
async def test_iscoroutinefunction_safe():
    """Test that iscoroutinefunction_safe works correctly."""
    async def coro():
        pass

    assert iscoroutinefunction_safe(coro)
    assert not iscoroutinefunction_safe('not_a_coroutine_function')


@pytest.mark.asyncio
async def test_event_class():
    """Test that Event class works correctly."""
    event = Event()
    assert not event.is_set()
    
    event.set()
    assert event.is_set()
    
    event.clear()
    assert not event.is_set()
    
    # Test wait
    async def set_event():
        await asyncio.sleep(0.01)
        event.set()
    
    task = asyncio.create_task(set_event())
    await event.wait()  # Should not block
    await task


@pytest.mark.asyncio
async def test_lock_class():
    """Test that Lock class works correctly."""
    lock = Lock()
    assert not lock.locked()
    
    # Test acquire/release
    await lock.acquire()
    assert lock.locked()
    lock.release()
    assert not lock.locked()
    
    # Test context manager
    async with lock:
        assert lock.locked()
    assert not lock.locked()


@pytest.mark.asyncio
async def test_semaphore_class():
    """Test that Semaphore class works correctly."""
    semaphore = Semaphore(2)
    assert not semaphore.locked()
    
    # Test acquire/release
    await semaphore.acquire()
    assert not semaphore.locked()  # Semaphore is not locked when value > 0
    semaphore.release()
    
    # Test context manager
    async with semaphore:
        pass




@pytest.mark.asyncio
async def test_ensure_asyncio_imported():
    """Test that ensure_asyncio_imported works correctly."""
    result = ensure_asyncio_imported()
    assert result is True


@pytest.mark.asyncio
async def test_cancel_tasks_safely():
    """Test that cancel_tasks_safely works correctly."""
    async def long_running_coro():
        await asyncio.sleep(1.0)
        return 'done'

    tasks = [create_task_safe(long_running_coro()) for _ in range(2)]
    results = await cancel_tasks_safely(tasks)
    assert len(results) == 2
    assert all(r is None for r in results)  # All cancelled


@pytest.mark.asyncio
async def test_run_with_timeout_and_cleanup():
    """Test that run_with_timeout_and_cleanup works correctly."""
    async def slow_coro():
        await asyncio.sleep(0.1)
        return 'done'

    result = await run_with_timeout_and_cleanup(slow_coro(), timeout=1.0)
    assert result == 'done'

    # Test timeout
    async def very_slow_coro():
        await asyncio.sleep(1.0)
        return 'done'

    with pytest.raises(asyncio.TimeoutError):
        await run_with_timeout_and_cleanup(very_slow_coro(), timeout=0.01)


@pytest.mark.asyncio
async def test_taskgroup_context_manager():
    """Test that TaskGroup context manager works correctly."""
    async def coro1():
        await asyncio.sleep(0.01)
        return 'task1'

    async def coro2():
        await asyncio.sleep(0.01)
        return 'task2'

    async with TaskGroup() as tg:
        task1 = tg.create_task(coro1())
        task2 = tg.create_task(coro2())

    # Tasks should complete normally
    assert task1.done()
    assert task2.done()





# [Ouroboros] Modified by Ouroboros (op=op-01a169cb-) at 2026-10-23 17:27 UTC
# Reason: `backend/core/blocking_executor.py` has no corresponding test module. CREATE `tests/test_blocking_executor.py` containin

from __future__ import annotations
import asyncio
import logging
import os
import threading
import time
import unittest.mock as mock
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Awaitable, Callable, Optional
import pytest
from backend.core.blocking_executor import (
    get_blocking_executor,
    shutdown_executor,
    run_blocking,
    blocking_init,
)

class _FakeModule:
    """
    A fake module for testing lazy loading behavior.
    """
    def __init__(self, name: str):
        self.__name__ = name
        self.value = 42
        
    def get_value(self) -> int:
        return self.value

class _FakeClass:
    """
    A fake class for testing lazy loading behavior.
    """
    def __init__(self, value: int = 10):
        self.value = value
        
    def get_value(self) -> int:
        return self.value

class _FakeModuleWithClass:
    """
    A fake module with a class for testing lazy loading behavior.
    """
    def __init__(self):
        self.__name__ = "fake_module_with_class"
        
    @staticmethod
    def get_fake_class():
        return _FakeClass

def test_import_smoke_test():
    """
    Test that the module can be imported without errors.
    """
    assert get_blocking_executor is not None
    assert run_blocking is not None
    assert blocking_init is not None
    assert shutdown_executor is not None

def test_get_blocking_executor_singleton():
    """
    Test that get_blocking_executor returns the same executor instance on subsequent calls.
    """
    executor1 = get_blocking_executor()
    executor2 = get_blocking_executor()
    assert executor1 is executor2
    assert isinstance(executor1, ThreadPoolExecutor)

def test_get_blocking_executor_creates_new_on_reset():
    """
    Test that a new executor is created after shutdown.
    """
    executor1 = get_blocking_executor()
    shutdown_executor(wait=False)
    executor2 = get_blocking_executor()
    assert executor1 is not executor2
    assert isinstance(executor2, ThreadPoolExecutor)

def test_run_blocking_success():
    """
    Test that run_blocking executes a function successfully.
    """
    def sync_func(x: int, y: int) -> int:
        return x + y
    
    async def test_coroutine():
        result = await run_blocking(sync_func, 2, 3)
        assert result == 5
    
    asyncio.run(test_coroutine())

def test_run_blocking_with_kwargs():
    """
    Test that run_blocking passes keyword arguments correctly.
    """
    def sync_func_with_kwargs(name: str, value: int = 10) -> str:
        return f"{name}: {value}"
    
    async def test_coroutine():
        result = await run_blocking(sync_func_with_kwargs, name="test", value=42)
        assert result == "test: 42"
    
    asyncio.run(test_coroutine())

def test_run_blocking_exception_propagation():
    """
    Test that exceptions raised by the function are propagated correctly.
    """
    def sync_func_that_raises() -> None:
        raise ValueError("test error")
    
    async def test_coroutine():
        with pytest.raises(ValueError, match="test error"):
            await run_blocking(sync_func_that_raises)
    
    asyncio.run(test_coroutine())

def test_blocking_init_decorator():
    """
    Test that the blocking_init decorator works correctly.
    """
    @blocking_init
    def sync_init_func(x: int, y: int) -> int:
        return x * y
    
    async def test_coroutine():
        result = await sync_init_func(3, 4)
        assert result == 12
    
    asyncio.run(test_coroutine())

def test_blocking_init_with_kwargs():
    """
    Test that the blocking_init decorator passes keyword arguments correctly.
    """
    @blocking_init
    def sync_init_func_with_kwargs(name: str, value: int = 10) -> str:
        return f"{name}: {value}"
    
    async def test_coroutine():
        result = await sync_init_func_with_kwargs(name="test", value=20)
        assert result == "test: 20"
    
    asyncio.run(test_coroutine())

async def test_blocking_init_cancelled_error_propagation():
    """
    Test that CancelledError is propagated correctly when the task is cancelled.
    """
    @blocking_init
    def slow_sync_func() -> int:
        time.sleep(0.1)  # Simulate blocking work
        return 42
    
    async def test_coroutine():
        # Create a task that will be cancelled
        task = asyncio.create_task(slow_sync_func())
        await asyncio.sleep(0.01)  # Let it start
        task.cancel()  # Cancel the task
        with pytest.raises(asyncio.CancelledError):
            await task
    
    await test_coroutine()

def test_resolve_max_workers_default():
    """
    Test that _resolve_max_workers returns correct default value.
    """
    # Mock os.cpu_count to return a known value
    with mock.patch("os.cpu_count", return_value=8):
        from backend.core.blocking_executor import _resolve_max_workers
        assert _resolve_max_workers() == 4  # min(4, cpu_count)

def test_resolve_max_workers_env_override():
    """
    Test that _resolve_max_workers respects environment variable.
    """
    with mock.patch.dict(os.environ, {"JARVIS_BLOCKING_EXECUTOR_WORKERS": "2"}):
        from backend.core.blocking_executor import _resolve_max_workers
        assert _resolve_max_workers() == 2

def test_resolve_max_workers_invalid_env():
    """
    Test that _resolve_max_workers handles invalid environment variable gracefully.
    """
    with mock.patch.dict(os.environ, {"JARVIS_BLOCKING_EXECUTOR_WORKERS": "invalid"}):
        with mock.patch("backend.core.blocking_executor.logger") as mock_logger:
            from backend.core.blocking_executor import _resolve_max_workers
            result = _resolve_max_workers()
            assert result == 4  # default value
            mock_logger.warning.assert_called_once()

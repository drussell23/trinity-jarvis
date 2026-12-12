"""
Safe Asyncio Utilities v1.0 - Defensive Asyncio Access

This module provides guaranteed-safe access to asyncio functionality,
preventing "local variable 'asyncio' referenced before assignment" errors
that can occur from shadowing or conditional imports.

Usage:
    from core.safe_asyncio import safe_asyncio, get_event_loop_safe, sleep_safe

    # Instead of: import asyncio; asyncio.sleep(1)
    await sleep_safe(1)

    # Instead of: loop = asyncio.get_event_loop()
    loop = get_event_loop_safe()

Author: JARVIS Development Team
Version: 1.0.0 (January 2026)
"""

from __future__ import annotations

# Guaranteed import - this happens at module load time, before any function execution
import asyncio as _asyncio_module
import logging
import threading
from typing import Any, Coroutine, Dict, Optional, Tuple, TypeVar, Union

logger = logging.getLogger(__name__)

# Type variable for generic coroutine return types
T = TypeVar('T')

# Store the module reference to prevent any possible shadowing
_ASYNCIO = _asyncio_module


def get_asyncio_module():
    """
    Get the asyncio module safely.

    This function provides guaranteed access to the asyncio module,
    regardless of any local variable shadowing that might occur.

    Returns:
        The asyncio module
    """
    return _ASYNCIO


# Alias for convenience
safe_asyncio = _ASYNCIO


def get_event_loop_safe() -> _asyncio_module.AbstractEventLoop:
    """
    Get the current event loop safely.

    Returns:
        The current event loop
    """
    try:
        return _ASYNCIO.get_running_loop()
    except RuntimeError:
        # No running loop, try to get or create one
        try:
            return _ASYNCIO.get_event_loop()
        except RuntimeError:
            # Create a new event loop
            loop = _ASYNCIO.new_event_loop()
            _ASYNCIO.set_event_loop(loop)
            return loop


def new_event_loop_safe() -> _asyncio_module.AbstractEventLoop:
    """Create a new event loop safely."""
    return _ASYNCIO.new_event_loop()


def set_event_loop_safe(loop: Optional[_asyncio_module.AbstractEventLoop]) -> None:
    """Set the current event loop safely."""
    _ASYNCIO.set_event_loop(loop)


async def sleep_safe(delay: float, result: Any = None) -> Any:
    """
    Sleep safely using asyncio.

    Args:
        delay: Time to sleep in seconds
        result: Optional result to return after sleeping

    Returns:
        The result parameter
    """
    return await _ASYNCIO.sleep(delay, result)


def create_task_safe(
    coro: Coroutine[Any, Any, T],
    *,
    name: Optional[str] = None
) -> _asyncio_module.Task[T]:
    """
    Create a task safely.

    Args:
        coro: The coroutine to wrap in a task
        name: Optional name for the task

    Returns:
        The created task
    """
    return _ASYNCIO.create_task(coro, name=name)


async def gather_safe(*coros_or_futures, return_exceptions: bool = False):
    """
    Gather coroutines or futures safely.

    Args:
        coros_or_futures: Coroutines or futures to gather
        return_exceptions: If True, exceptions are returned instead of raised

    Returns:
        List of results
    """
    return await _ASYNCIO.gather(*coros_or_futures, return_exceptions=return_exceptions)


async def wait_for_safe(
    fut: Union[Coroutine[Any, Any, T], _asyncio_module.Future[T]],
    timeout: Optional[float]
) -> T:
    """
    Wait for a future with timeout safely.

    Args:
        fut: The future or coroutine to wait for
        timeout: Timeout in seconds (None for no timeout)

    Returns:
        The result of the future

    Raises:
        asyncio.TimeoutError: If timeout is exceeded
    """
    return await _ASYNCIO.wait_for(fut, timeout=timeout)


async def shield_safe(arg: Union[Coroutine[Any, Any, T], _asyncio_module.Future[T]]) -> T:
    """
    Shield a coroutine from cancellation safely.

    Args:
        arg: The coroutine or future to shield

    Returns:
        The result of the shielded operation
    """
    return await _ASYNCIO.shield(arg)


def run_safe(main: Coroutine[Any, Any, T], *, debug: bool = False) -> T:
    """
    Run a coroutine in a new event loop safely.

    Args:
        main: The coroutine to run
        debug: If True, enable debug mode

    Returns:
        The result of the coroutine
    """
    return _ASYNCIO.run(main, debug=debug)


def iscoroutine_safe(obj: Any) -> bool:
    """Check if object is a coroutine safely."""
    return _ASYNCIO.iscoroutine(obj)


def iscoroutinefunction_safe(obj: Any) -> bool:
    """Check if object is a coroutine function safely."""
    return _ASYNCIO.iscoroutinefunction(obj)


def all_tasks_safe(loop: Optional[_asyncio_module.AbstractEventLoop] = None):
    """Get all tasks for an event loop safely."""
    return _ASYNCIO.all_tasks(loop)


def current_task_safe(loop: Optional[_asyncio_module.AbstractEventLoop] = None):
    """Get the current task safely."""
    return _ASYNCIO.current_task(loop)


class Event:
    """Safe wrapper around asyncio.Event."""

    def __init__(self):
        self._event = _ASYNCIO.Event()

    def set(self):
        self._event.set()

    def clear(self):
        self._event.clear()

    def is_set(self) -> bool:
        return self._event.is_set()

    async def wait(self):
        await self._event.wait()


class Lock:
    """Safe wrapper around asyncio.Lock."""

    def __init__(self):
        self._lock = _ASYNCIO.Lock()

    async def acquire(self):
        await self._lock.acquire()

    def release(self):
        self._lock.release()

    def locked(self) -> bool:
        return self._lock.locked()

    async def __aenter__(self):
        await self._lock.acquire()
        return self

    async def __aexit__(self, _exc_type, _exc_val, _exc_tb):
        self._lock.release()


class Semaphore:
    """Safe wrapper around asyncio.Semaphore."""

    def __init__(self, value: int = 1):
        self._semaphore = _ASYNCIO.Semaphore(value)

    async def acquire(self):
        await self._semaphore.acquire()

    def release(self):
        self._semaphore.release()

    def locked(self) -> bool:
        return self._semaphore.locked()

    async def __aenter__(self):
        await self._semaphore.acquire()
        return self

    async def __aexit__(self, _exc_type, _exc_val, _exc_tb):
        self._semaphore.release()


class Queue:
    """Safe wrapper around asyncio.Queue."""

    def __init__(self, maxsize: int = 0):
        self._queue = _ASYNCIO.Queue(maxsize=maxsize)

    async def put(self, item: Any):
        await self._queue.put(item)

    def put_nowait(self, item: Any):
        self._queue.put_nowait(item)

    async def get(self) -> Any:
        return await self._queue.get()

    def get_nowait(self) -> Any:
        return self._queue.get_nowait()

    def task_done(self):
        self._queue.task_done()

    async def join(self):
        await self._queue.join()

    def qsize(self) -> int:
        return self._queue.qsize()

    def empty(self) -> bool:
        return self._queue.empty()

    def full(self) -> bool:
        return self._queue.full()


# Exception aliases for convenience
TimeoutError = _ASYNCIO.TimeoutError
CancelledError = _ASYNCIO.CancelledError


def ensure_asyncio_imported() -> bool:
    """
    Verify that asyncio is properly imported and available.

    This can be called at the start of any monitor function to ensure
    asyncio is available before any operations.

    Returns:
        True if asyncio is properly available
    """
    try:
        _ = _ASYNCIO.get_event_loop_policy()
        return True
    except Exception as e:
        logger.error(f"[safe_asyncio] asyncio not properly available: {e}")
        return False


async def cancel_tasks_safely(
    tasks: list,
    timeout: float = 5.0,
    log_cancellations: bool = True
) -> list:
    """
    Cancel multiple tasks safely, ensuring CancelledError exceptions are retrieved.

    This prevents the "_GatheringFuture exception was never retrieved" warning
    that occurs when tasks are cancelled without awaiting them.

    Args:
        tasks: List of asyncio.Task objects to cancel
        timeout: Timeout for waiting on cancelled tasks
        log_cancellations: Whether to log cancelled task names

    Returns:
        List of results (successful task results, exceptions, or None for cancelled)

    Usage:
        tasks = [asyncio.create_task(coro()) for coro in coroutines]
        # ... some tasks may timeout ...
        results = await cancel_tasks_safely(tasks)
    """
    if not tasks:
        return []

    # Tasks belong to the loop that created them. A long-lived object (a
    # process-wide store) can outlive that loop -- each test's asyncio.run(),
    # or a component started on another thread's loop -- and is then closed
    # from a different one. Only this loop's tasks can be awaited here; one
    # on another LIVE loop is cancelled by that loop (thread-safely); one
    # whose loop is CLOSED can never run again, and cancelling it would only
    # raise "Event loop is closed".
    here = _ASYNCIO.get_running_loop()
    mine = []
    cancelled_names = []
    elsewhere = stranded = 0
    for task in tasks:
        try:
            loop = task.get_loop()
        except Exception:  # noqa: BLE001 -- a future-like without a loop: treat as ours
            loop = here
        if loop is here:
            mine.append(task)
            if not task.done():
                task.cancel()
                cancelled_names.append(task.get_name() if hasattr(task, 'get_name') else str(task))
        elif loop.is_closed():
            stranded += 0 if task.done() else 1
        elif not task.done():
            loop.call_soon_threadsafe(task.cancel)
            elsewhere += 1

    if log_cancellations and (cancelled_names or elsewhere or stranded):
        logger.debug(f"[safe_asyncio] Cancelled {len(cancelled_names)} tasks here, {elsewhere} on their own "
                     f"loop; {stranded} stranded on a closed loop")

    # CRITICAL: Await this loop's tasks to retrieve CancelledError exceptions
    # Without this, asyncio will complain about unretrieved exceptions
    if any(not t.done() for t in mine):
        try:
            await _ASYNCIO.wait_for(
                _ASYNCIO.gather(*mine, return_exceptions=True),
                timeout=timeout
            )
        except _ASYNCIO.TimeoutError:
            logger.warning(f"[safe_asyncio] Timed out waiting for task cancellation after {timeout}s")
        except Exception as e:
            logger.debug(f"[safe_asyncio] Exception during cancellation await: {e}")

    # Collect results
    results = []
    for task in tasks:
        if task.done():
            if task.cancelled():
                results.append(None)  # Task was cancelled
            else:
                try:
                    results.append(task.result())
                except Exception as e:
                    results.append(e)
        else:
            results.append(None)  # Task still not done after timeout

    return results


async def run_with_timeout_and_cleanup(
    coro,
    timeout: float,
    cleanup_timeout: float = 5.0
):
    """
    Run a coroutine with timeout, ensuring proper cleanup on timeout.

    Unlike asyncio.wait_for, this ensures the task's CancelledError is
    properly retrieved even if timeout occurs.

    Args:
        coro: Coroutine to run
        timeout: Timeout in seconds
        cleanup_timeout: Timeout for cleanup after cancellation

    Returns:
        Result of the coroutine

    Raises:
        asyncio.TimeoutError: If timeout exceeded
    """
    task = _ASYNCIO.create_task(coro)
    try:
        return await _ASYNCIO.wait_for(task, timeout=timeout)
    except _ASYNCIO.TimeoutError:
        # Cancel the task
        task.cancel()
        # Wait for cancellation to complete
        try:
            await _ASYNCIO.wait_for(
                _ASYNCIO.shield(task),
                timeout=cleanup_timeout
            )
        except (_ASYNCIO.TimeoutError, _ASYNCIO.CancelledError):
            pass
        raise


class TaskGroup:
    """
    Context manager for managing a group of tasks with safe cancellation.

    Usage:
        async with TaskGroup() as tg:
            tg.create_task(coro1())
            tg.create_task(coro2())
        # All tasks are awaited and properly cleaned up
    """

    def __init__(self, timeout: Optional[float] = None):
        self._tasks: list = []
        self._timeout = timeout
        self._entered = False

    def create_task(self, coro, *, name: Optional[str] = None):
        """Create and track a task."""
        if not self._entered:
            raise RuntimeError("TaskGroup not entered")
        task = _ASYNCIO.create_task(coro, name=name)
        self._tasks.append(task)
        return task

    async def __aenter__(self):
        self._entered = True
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        if exc_type is not None:
            # Exception occurred - cancel all tasks
            await cancel_tasks_safely(self._tasks)
        else:
            # Normal exit - wait for all tasks
            if self._tasks:
                try:
                    if self._timeout:
                        await _ASYNCIO.wait_for(
                            _ASYNCIO.gather(*self._tasks, return_exceptions=True),
                            timeout=self._timeout
                        )
                    else:
                        await _ASYNCIO.gather(*self._tasks, return_exceptions=True)
                except _ASYNCIO.TimeoutError:
                    # Timeout - cancel remaining tasks safely
                    await cancel_tasks_safely(self._tasks)

        self._tasks.clear()
        return False


# =============================================================================
# v109.1: SUBPROCESS RESOURCE LIMITER
# =============================================================================
# Prevents Python crashes from file descriptor exhaustion during startup
# by limiting concurrent subprocess execution.

# Global subprocess semaphore - limits concurrent subprocess execution
# Set to 20 to allow parallelism while preventing FD exhaustion
# (Each subprocess uses ~4 file descriptors: stdin, stdout, stderr, proc)
_SUBPROCESS_SEMAPHORE: Optional[_asyncio_module.Semaphore] = None
_SUBPROCESS_LOCK = threading.Lock()
_SUBPROCESS_COUNT = 0
_MAX_CONCURRENT_SUBPROCESSES = 20


def _get_subprocess_semaphore() -> _asyncio_module.Semaphore:
    """Get or create the global subprocess semaphore (thread-safe)."""
    global _SUBPROCESS_SEMAPHORE
    if _SUBPROCESS_SEMAPHORE is None:
        with _SUBPROCESS_LOCK:
            if _SUBPROCESS_SEMAPHORE is None:
                try:
                    _SUBPROCESS_SEMAPHORE = _ASYNCIO.Semaphore(_MAX_CONCURRENT_SUBPROCESSES)
                except RuntimeError:
                    # No event loop - create a basic semaphore
                    _SUBPROCESS_SEMAPHORE = _ASYNCIO.Semaphore(_MAX_CONCURRENT_SUBPROCESSES)
    return _SUBPROCESS_SEMAPHORE


async def create_subprocess_exec_safe(
    *args,
    stdin=None,
    stdout=_asyncio_module.subprocess.PIPE,
    stderr=_asyncio_module.subprocess.PIPE,
    timeout: Optional[float] = 30.0,
    **kwargs
) -> Tuple[Optional[bytes], Optional[bytes], int]:
    """
    Create and execute a subprocess safely with resource limiting.

    v109.1: This function prevents Python crashes from file descriptor exhaustion
    by limiting concurrent subprocess execution with a global semaphore.

    Args:
        *args: Command and arguments (e.g., 'ls', '-la')
        stdin: Stdin configuration (default: None)
        stdout: Stdout configuration (default: PIPE)
        stderr: Stderr configuration (default: PIPE)
        timeout: Timeout in seconds (default: 30.0, None for no timeout)
        **kwargs: Additional subprocess kwargs

    Returns:
        Tuple of (stdout_bytes, stderr_bytes, return_code)
        If timeout or error, returns (None, error_message_bytes, -1)

    Example:
        stdout, stderr, code = await create_subprocess_exec_safe('yabai', '-m', 'query', '--spaces')
        if code == 0:
            data = json.loads(stdout)
    """
    global _SUBPROCESS_COUNT

    semaphore = _get_subprocess_semaphore()

    try:
        # Acquire semaphore to limit concurrency
        await _ASYNCIO.wait_for(semaphore.acquire(), timeout=10.0)
    except _ASYNCIO.TimeoutError:
        logger.warning(
            f"[safe_asyncio] Subprocess semaphore timeout - too many concurrent processes "
            f"(max={_MAX_CONCURRENT_SUBPROCESSES})"
        )
        return None, b"Subprocess queue full - try again later", -1

    try:
        with _SUBPROCESS_LOCK:
            _SUBPROCESS_COUNT += 1

        # Create the subprocess
        process = await _ASYNCIO.create_subprocess_exec(
            *args,
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
            **kwargs
        )

        try:
            # Wait for completion with timeout
            if timeout:
                stdout_data, stderr_data = await _ASYNCIO.wait_for(
                    process.communicate(),
                    timeout=timeout
                )
            else:
                stdout_data, stderr_data = await process.communicate()

            return stdout_data, stderr_data, process.returncode if process.returncode is not None else -1

        except _ASYNCIO.TimeoutError:
            # Kill the hung process
            try:
                process.kill()
            except ProcessLookupError:
                pass  # Already dead

            try:
                await _ASYNCIO.wait_for(process.wait(), timeout=2.0)
            except _ASYNCIO.TimeoutError:
                pass  # Give up waiting

            return None, f"Subprocess timed out after {timeout}s".encode(), -1

        except Exception as e:
            # Ensure process is terminated on error
            try:
                if process.returncode is None:
                    process.kill()
                    await process.wait()
            except Exception:
                pass

            return None, str(e).encode(), -1

    except Exception as e:
        logger.error(f"[safe_asyncio] Subprocess creation failed: {e}")
        return None, str(e).encode(), -1

    finally:
        with _SUBPROCESS_LOCK:
            _SUBPROCESS_COUNT -= 1
        semaphore.release()


def get_subprocess_stats() -> Dict[str, Any]:
    """Get current subprocess statistics for monitoring."""
    return {
        "active_subprocesses": _SUBPROCESS_COUNT,
        "max_concurrent": _MAX_CONCURRENT_SUBPROCESSES,
        "utilization_percent": (_SUBPROCESS_COUNT / _MAX_CONCURRENT_SUBPROCESSES) * 100,
    }


# Module-level verification at import time
if not ensure_asyncio_imported():
    logger.critical("[safe_asyncio] Failed to verify asyncio availability!")

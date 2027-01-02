"""
Blocking work does not belong on the event loop — including ``import``.

Measured 2026-08-06 from ``~/Library/Logs/JARVIS/loop-stalls.log``, five
StallSampler dumps taken while the loop was provably wedged::

    dump 2 — 12.38s  main thread in ``importlib._bootstrap._lock_unlock_module``
                     networkx/algorithms/regular.py <module>
                     <- oracle.py:73 <- governed_loop_service.py:89
                     <- hud_governance_boot.py:76 <- main.py parallel_lifespan

    dump 1 —  2.34s  main thread in ``_get_module_lock.__enter__``
                     <- semantic_guardian.py:1608 <module>

    dump 4 —  2.06s  main thread in ``_path_stat`` under ``find_spec``
                     <- module_discovery.py:255

The loop was not *doing* that work. In dump 2 it was **waiting on a module
lock another thread already held** — the boot deliberately pushes heavy init
onto background threads ("Debug tasks deferred to background for fast
startup"), and one of those threads was midway through the scipy/sklearn
graph. Dump 1 caught four threads inside an import simultaneously.

So two optimizations were fighting each other over CPython's per-module import
locks: "defer heavy init to a thread" and "lazy-import inside the coroutine."
The loop lost. A module-lock wait runs no bytecode, holds the GIL region in C,
and cannot be interrupted — ``async def`` around it buys nothing, and the loop
is simply gone for the duration. Availability measured 34%, worst stall 16.33s.

Everything downstream followed from that, not from its own defect:

    [LearningDB] SQLite-first init timed out (15s) — the local path alone did
    not finish. Cloud SQL was NOT the blocker; look at event-loop starvation.
    [CapabilityRouter] 'unlock_screen' NOT authorised (I'm still loading my
    voice recognition — give me a moment and ask again.)
    [HUD] dropped a reply that waited 14.1s for the voice

This module is the one seam that keeps that work off the loop.

WHY A DEDICATED EXECUTOR AND NOT ``asyncio.to_thread``
------------------------------------------------------
``to_thread`` is already the house idiom (200+ call sites) and stays correct
for ordinary blocking calls. It is the wrong tool for *imports*, twice over:

1. It runs on asyncio's default executor, shared with every other blocking
   call in the process and sized for short work. A 12s import parked there
   starves unrelated callers.
2. It does not address the actual cost. Moving an import to *some* thread
   still leaves N threads racing for the same module locks. Funnelling every
   deferred import through **one** worker serializes the graph, so the lock
   contention that turned ~2s of work into a 12.38s wedge cannot form. The
   imports are not slower for being serialized — they were already serialized
   by the locks, just with the loop thread queued in among them.

Imports and ordinary blocking calls get separate pools for the same reason: a
long import must not delay a short secret fetch, and neither may borrow the
default executor the rest of the codebase depends on.

FAIL-OPEN, ALWAYS
-----------------
Every failure path here degrades to doing the work inline — exactly the
behaviour that existed before this module. A helper whose job is to protect
boot must never be the reason boot fails.
"""

from __future__ import annotations

import asyncio
import contextvars
import atexit
import importlib
import logging
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Mapping, Optional, Sequence, Tuple, TypeVar

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

# ── Environment surface (no hardcoded policy) ────────────────────────────────
ENV_ENABLED = "JARVIS_ASYNC_OFFLOAD_ENABLED"
ENV_IMPORT_WORKERS = "JARVIS_OFFLOAD_IMPORT_WORKERS"
ENV_CALL_WORKERS = "JARVIS_OFFLOAD_CALL_WORKERS"
ENV_SLOW_MS = "JARVIS_OFFLOAD_SLOW_MS"

_DEFAULT_IMPORT_WORKERS = 1     # serialization is the point — see module docstring
_DEFAULT_CALL_WORKERS = 4
_DEFAULT_SLOW_MS = 250.0

_POOL_LOCK = threading.Lock()
_IMPORT_POOL: Optional[ThreadPoolExecutor] = None
_CALL_POOL: Optional[ThreadPoolExecutor] = None

# Set on threads owned by this module. A worker that re-enters must do the work
# inline: with a single import worker, re-dispatching onto our own pool and
# waiting for it is a self-deadlock.
_local = threading.local()


def _flag(env: os._Environ | dict, name: str, default: bool = True) -> bool:
    """Only an explicit disabling value turns a protection off."""
    raw = str(env.get(name, "")).strip().lower()
    if not raw:
        return default
    return raw not in ("0", "false", "no", "off")


def _positive_int(name: str, default: int) -> int:
    """A malformed knob must not size a pool at zero and hang every caller."""
    try:
        value = int(str(os.environ.get(name, "")).strip())
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def _slow_threshold_ms() -> float:
    try:
        value = float(str(os.environ.get(ENV_SLOW_MS, "")).strip())
    except (TypeError, ValueError):
        return _DEFAULT_SLOW_MS
    return value if value > 0 else _DEFAULT_SLOW_MS


def offload_enabled() -> bool:
    """Master switch. Off ⇒ every call here degrades to inline execution."""
    return _flag(os.environ, ENV_ENABLED, default=True)


# ── Pools ────────────────────────────────────────────────────────────────────
def managed_pool_class() -> type:
    """The executor class every long-lived pool should use: registered for the
    kernel's executor shutdown and run on daemon workers, so idle workers never
    hold the process open (each unmanaged pool's idle workers were
    force-terminated one second apiece at every stop, and left the kernel
    exiting through ``os._exit``). The plain class where the thread manager
    cannot load."""
    try:
        from backend.core.thread_manager import ManagedThreadPoolExecutor
        return ManagedThreadPoolExecutor
    except Exception:  # noqa: BLE001 - a broken thread manager must not break pools
        return ThreadPoolExecutor


def _mark_owned() -> None:
    _local.owned = True


def _on_offload_thread() -> bool:
    return getattr(_local, "owned", False)


def _get_pool(kind: str) -> Optional[ThreadPoolExecutor]:
    """
    Lazily build a pool. Returns None if one cannot be created, which routes the
    caller to the inline path rather than raising.
    """
    global _IMPORT_POOL, _CALL_POOL

    existing = _IMPORT_POOL if kind == "import" else _CALL_POOL
    if existing is not None:
        return existing

    with _POOL_LOCK:
        existing = _IMPORT_POOL if kind == "import" else _CALL_POOL
        if existing is not None:
            return existing
        try:
            pool_class = managed_pool_class()
            if kind == "import":
                pool = pool_class(
                    max_workers=_positive_int(ENV_IMPORT_WORKERS, _DEFAULT_IMPORT_WORKERS),
                    thread_name_prefix="jarvis-import",
                    initializer=_mark_owned,
                )
                _IMPORT_POOL = pool
            else:
                pool = pool_class(
                    max_workers=_positive_int(ENV_CALL_WORKERS, _DEFAULT_CALL_WORKERS),
                    thread_name_prefix="jarvis-offload",
                    initializer=_mark_owned,
                )
                _CALL_POOL = pool
            return pool
        except Exception as exc:  # noqa: BLE001 - thread exhaustion, RLIMIT
            logger.warning(
                "[AsyncOffload] could not create %s pool (%s) — running inline; "
                "the loop may stall on this work",
                kind, exc,
            )
            return None


def _shutdown_pools(wait: bool = False) -> None:
    global _IMPORT_POOL, _CALL_POOL
    with _POOL_LOCK:
        pools = [p for p in (_IMPORT_POOL, _CALL_POOL) if p is not None]
        _IMPORT_POOL = None
        _CALL_POOL = None
    for pool in pools:
        try:
            pool.shutdown(wait=wait)
        except Exception:  # noqa: BLE001 - interpreter teardown
            pass


def _reset_after_fork() -> None:
    """
    A forked child inherits pool objects whose worker threads did not survive.
    Submitting to one blocks forever. Drop them; the next call rebuilds.
    """
    global _IMPORT_POOL, _CALL_POOL
    _IMPORT_POOL = None
    _CALL_POOL = None
    try:
        _local.owned = False
    except Exception:  # noqa: BLE001
        pass


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_after_fork)

atexit.register(_shutdown_pools, False)


# ── Import ───────────────────────────────────────────────────────────────────
def _extract(module: Any, names: Tuple[str, ...]) -> Any:
    """Mirror ``from X import a, b`` — module, one attribute, or a tuple."""
    if not names:
        return module
    if len(names) == 1:
        return getattr(module, names[0])
    return tuple(getattr(module, n) for n in names)


def _already_usable(dotted: str) -> Any:
    """
    Fast path for a module that is fully imported.

    A module present in ``sys.modules`` may still be *mid-initialization* in
    another thread, in which case its namespace is incomplete and returning it
    hands out a half-built module. ``__spec__._initializing`` is exactly the
    flag the import system uses to answer that, and is why a plain
    ``sys.modules`` check is not sufficient.
    """
    module = sys.modules.get(dotted)
    if module is None:
        return None
    spec = getattr(module, "__spec__", None)
    if spec is not None and getattr(spec, "_initializing", False):
        return None
    return module


def _timed_import(dotted: str, off_loop: bool = True) -> Any:
    """Import *dotted*, reporting it when it was slow.

    The level follows WHO paid for it. Off-loop, a slow import is a boot-time
    fact, not a fault: this module exists so that it costs the loop nothing,
    and the message says so — logging that success at WARNING put five
    "the loop stayed responsive" lines among the real boot warnings
    (2026-10-15 08:55 boot) and taught the reader to skim past the level.
    INFO keeps the timing visible. Inline (offload disabled, or no pool), the
    same import DID hold the loop for its whole duration, and that is the
    defect this module guards against — so that path stays a WARNING.
    """
    started = time.perf_counter()
    module = importlib.import_module(dotted)
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    if elapsed_ms >= _slow_threshold_ms():
        if off_loop:
            logger.info(
                "[AsyncOffload] import %s took %.0fms off-loop — "
                "the loop stayed responsive for it",
                dotted, elapsed_ms,
            )
        else:
            logger.warning(
                "[AsyncOffload] import %s took %.0fms INLINE on the calling "
                "thread — offload was unavailable, so the loop waited for it",
                dotted, elapsed_ms,
            )
    return module


async def import_off_loop(dotted: str, *names: str) -> Any:
    """
    ``from <dotted> import <names>`` without blocking the event loop.

    Returns the module when no names are given, the attribute for one name, or
    a tuple for several — so a call site converts without changing its shape.

    Resolution order, cheapest first:
      1. already imported and fully initialized → return inline, no thread hop
      2. offload disabled, no pool, or already on an offload thread → inline
      3. otherwise → the serialized import worker, awaited
    """
    ready = _already_usable(dotted)
    if ready is not None:
        return _extract(ready, names)

    if _on_offload_thread():
        # Already on an offload worker: inline here is still off the loop.
        return _extract(_timed_import(dotted), names)
    if not offload_enabled():
        return _extract(_timed_import(dotted, off_loop=False), names)

    pool = _get_pool("import")
    if pool is None:
        return _extract(_timed_import(dotted, off_loop=False), names)

    loop = asyncio.get_running_loop()
    try:
        module = await loop.run_in_executor(pool, _timed_import, dotted)
    except RuntimeError:
        # Pool shut down underneath us (interpreter teardown, fork). The work
        # still has to happen; correctness outranks the loop here.
        module = _timed_import(dotted, off_loop=False)
    return _extract(module, names)


# ── Arbitrary blocking calls ─────────────────────────────────────────────────
async def call_off_loop(fn: Callable[..., _T], *args: Any, **kwargs: Any) -> _T:
    """
    Run a blocking synchronous callable without blocking the event loop.

    For constructors and clients that do real I/O in ``__init__`` — the
    measured case being ``SecretManagerServiceClient()``, which reaches
    ``google.auth`` and shells out to ``gcloud`` via ``subprocess.check_output``
    with no timeout (dump 3, 4.40s on the loop).

    Uses a pool separate from asyncio's default executor so this can never
    contend with the 200+ ``to_thread`` call sites already in the codebase.
    """
    if not offload_enabled() or _on_offload_thread():
        return fn(*args, **kwargs)

    pool = _get_pool("call")
    if pool is None:
        return fn(*args, **kwargs)

    loop = asyncio.get_running_loop()
    # The caller's context goes with the call, as with ``asyncio.to_thread``: a
    # function that asks a context variable (the turn's secret vault, the turn's
    # working context) sees the caller's, not an empty one.
    context = contextvars.copy_context()
    try:
        # Only the hand-off: a pool already shut down (interpreter exit)
        # refuses the call here, and it runs where it was asked. A RuntimeError
        # the FUNCTION raises is its answer and goes to the caller -- it is
        # never run a second time, on the loop.
        running = loop.run_in_executor(pool, lambda: context.run(fn, *args, **kwargs))
    except RuntimeError:
        return fn(*args, **kwargs)
    return await running


# ── One-shot commands ────────────────────────────────────────────────────────
async def run_off_loop(argv: Sequence[str], *, timeout_s: float, cwd: Optional[str] = None,
                       env: Optional[Mapping[str, str]] = None,
                       stdin: Optional[bytes] = None) -> subprocess.CompletedProcess:
    """
    Run a command to completion off the loop and return what it said
    (``returncode``, ``stdout``, ``stderr``, as bytes).

    Why not ``asyncio.create_subprocess_exec``: on CPython 3.11 and 3.12 a
    task cancelled while asyncio is still connecting the child's pipes waits
    for an exit that is never reported -- ``base_subprocess._wait`` is woken
    only once every pipe has connected and closed, and a cancelled
    ``_connect_pipes`` leaves one ``None``. ``asyncio.run`` cancels every task
    when it closes, so a command started just before a loop ends held it open
    forever (2026-11-17: ``test_mac_audio_link``'s end-to-end test, on the
    app library's ``mdfind``; reproduced with ``mdfind``, ``sleep`` and
    ``true`` alone; 3.9 and 3.14 close). Here ``subprocess`` starts and reaps
    the child on a worker thread, and a cancellation kills it.

    Raises ``subprocess.TimeoutExpired`` after *timeout_s* (the child killed
    and reaped first) and ``OSError`` when it cannot be started.
    """
    command = [str(a) for a in argv]
    lock = threading.Lock()
    state: dict = {"proc": None, "cancelled": False}

    def run() -> subprocess.CompletedProcess:
        proc = subprocess.Popen(command, stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd,
                                env=dict(env) if env is not None else None)
        with lock:
            state["proc"] = proc
            cancelled = state["cancelled"]
        if cancelled:                       # cancelled while it was being started
            proc.kill()
        try:
            out, err = proc.communicate(stdin, timeout=timeout_s)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise
        return subprocess.CompletedProcess(command, proc.returncode, out, err)

    try:
        return await call_off_loop(run)
    except asyncio.CancelledError:
        with lock:
            state["cancelled"] = True
            proc = state["proc"]
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()                 # its worker then reaps it
            except ProcessLookupError:
                pass
        raise


async def spawn_off_loop(argv: Sequence[str], *, stdout: Any = subprocess.PIPE,
                         stderr: Any = subprocess.DEVNULL, cwd: Optional[str] = None,
                         env: Optional[Mapping[str, str]] = None,
                         start_new_session: bool = True) -> subprocess.Popen:
    """
    Start a LONG-LIVED child without the event loop waiting on its start:
    ``subprocess.Popen`` (fork + exec) runs on a worker thread and the child
    is returned running. :func:`run_off_loop` is for a command run to
    completion; this is for a server the caller keeps.

    ``asyncio.create_subprocess_exec`` creates its child with ``Popen`` ON the
    loop thread, and Popen does not return until the forked child reaches
    ``exec`` -- forking a kernel of several GB took 0.51 s (2026-11-25 13:18,
    the vision loop's frame server). Read its pipes with
    :func:`readline_off_loop`. In a session of its own by default (as
    ``bounded_subprocess`` starts its children), so ending its process group
    (``bounded_subprocess.reap_process_group``) ends only it. Raises
    ``OSError`` when it cannot be started.
    """
    command = [str(a) for a in argv]
    return await call_off_loop(lambda: subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr, cwd=cwd,
        env=dict(env) if env is not None else None, start_new_session=start_new_session))


async def readline_off_loop(proc: subprocess.Popen, *, timeout_s: float) -> bytes:
    """One line of *proc*'s stdout, read on a worker thread, within
    *timeout_s*. On timeout or cancellation the child is killed -- which
    closes the pipe and frees the worker -- and ``asyncio.TimeoutError`` (or
    the cancellation) is raised. b"" when the child closed its stdout."""
    if proc.stdout is None:
        raise ValueError("the child's stdout is not a pipe")
    try:
        return await asyncio.wait_for(call_off_loop(proc.stdout.readline), timeout=timeout_s)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        try:
            proc.kill()
        except (ProcessLookupError, OSError):
            pass
        raise


async def set_within(event: asyncio.Event, timeout_s: Optional[float]) -> bool:
    """Wait until *event* is set, at most *timeout_s* (None: for as long as it takes); whether it is. Not
    ``wait_for``: before Python 3.12 it loses a cancel that lands as the event is set, and a loop around it
    then never ends."""
    waiting = asyncio.ensure_future(event.wait())
    try:
        await asyncio.wait([waiting], timeout=timeout_s)
    finally:
        waiting.cancel()
    return event.is_set()


__all__ = [
    "ENV_ENABLED",
    "ENV_IMPORT_WORKERS",
    "ENV_CALL_WORKERS",
    "ENV_SLOW_MS",
    "call_off_loop",
    "set_within",
    "import_off_loop",
    "offload_enabled",
    "readline_off_loop",
    "run_off_loop",
    "spawn_off_loop",
]

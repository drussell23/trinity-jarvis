"""
process_stores - the process-wide stores, closed in order, by whoever ends
the process.

WHY
---
Three stores are process-wide singletons that hold a worker thread: the
conversation memory (``voice_memory``: one executor thread), the learning
database and the hybrid sync (each an ``aiosqlite`` connection: a NON-daemon
thread per connection, by design, so a write is never cut). Until one is
closed, its thread keeps the interpreter alive at exit.

The kernel closed them at its shutdown (``_close_process_stores``), and only
the kernel did. Any other process that opened one -- a test session, a tool
run directly -- never closed it, and its interpreter waited at exit for a
thread that would never end (2026-11-19: ``test_asr_context`` and other files
hung after their last test, every run, on the learning database's connection
thread; comparison runs ended only at their 10-minute limit).

WHAT
----
* ``STORES`` -- the one list, in dependency order (the conversation memory
  first, its pending turns written before it closes; the learning database
  before the sync it uses).
* :func:`close_process_stores` -- close each store whose module is loaded,
  each bounded by ``JARVIS_STORE_CLOSE_TIMEOUT``. A store whose module was
  never imported was never opened: nothing is imported to close it (at
  interpreter shutdown an import can itself fail). NEVER raises.
* :func:`close_at_exit` -- called by each store when it is first opened:
  makes the process close them as the interpreter begins its shutdown, BEFORE
  it waits on the threads still running (``threading._register_atexit``: the
  hook ``concurrent.futures`` closes its own pools by; ``atexit`` runs after
  that wait, too late to end the thread it waits on). Registered once, and
  never during the shutdown itself, where registering raises. Wherever a store
  is closed first -- the kernel's shutdown -- the hook finds nothing left.
"""
from __future__ import annotations

import asyncio
import logging
import sys
import threading
from typing import Dict, Tuple

logger = logging.getLogger("JARVIS.ProcessStores")

#: (name, module, close function), in dependency order.
STORES: Tuple[Tuple[str, str, str], ...] = (
    # What reads the memory ends before the memory it reads closes.
    ("fact extraction", "backend.core.memory_extraction", "close_extractor"),
    ("promise audit", "backend.core.promise_audit", "close_auditor"),
    ("conversation memory", "backend.core.voice_memory", "close_voice_memory"),
    ("learning database", "backend.intelligence.learning_database", "close_learning_database"),
    ("hybrid sync", "backend.intelligence.hybrid_database_sync", "close_hybrid_sync"),
    ("spend ledger", "backend.core.spend_ledger", "close_ledger"),
    ("turn trace", "backend.core.turn_trace", "close_turn_trace"),
)

_HOOK_LOCK = threading.Lock()
_hooked = False


def close_timeout_s() -> float:
    """Each store's close is bounded by ``JARVIS_STORE_CLOSE_TIMEOUT`` (seconds)."""
    try:
        from backend.core.owned_process import float_env
    except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
        from core.owned_process import float_env  # type: ignore[no-redef]
    return float_env("JARVIS_STORE_CLOSE_TIMEOUT", 25.0, minimum=0.001, log=logger)


def _loaded(module: str):
    """The module if it is loaded under either of its names (``backend.x`` or,
    with only ``backend/`` on the path, ``x``), else None."""
    short = module[len("backend."):] if module.startswith("backend.") else module
    return sys.modules.get(module) or sys.modules.get(short)


async def close_process_stores() -> Dict[str, str]:
    """Close every loaded store, in order, each bounded: {name: outcome}.
    Idempotent; NEVER raises."""
    out: Dict[str, str] = {}
    timeout = close_timeout_s()
    for name, module, fn in STORES:
        mod = _loaded(module)
        close = getattr(mod, fn, None) if mod is not None else None
        if close is None:
            out[name] = "not open"
            continue
        try:
            await asyncio.wait_for(close(), timeout=timeout)
            out[name] = "closed"
        except asyncio.TimeoutError:
            out[name] = f"did not close within {timeout:g} s"
        except Exception as exc:  # noqa: BLE001 -- one store never keeps the next open
            out[name] = f"{type(exc).__name__}: {exc}"
    return out


def _at_interpreter_shutdown() -> None:
    """The interpreter is ending: close what is open, on a loop of its own (no
    loop runs any more). NEVER raises -- a shutdown hook that raises can leave
    the interpreter in a worse state than the thread it was ending."""
    try:
        results = asyncio.run(close_process_stores())
        left = {k: v for k, v in results.items() if v not in ("closed", "not open")}
        if left:
            logger.warning("[ProcessStores] not closed at exit: %s", left)
    except Exception as exc:  # noqa: BLE001
        logger.debug("[ProcessStores] exit close failed: %s", exc)


def close_at_exit() -> bool:
    """Make this process close its stores as the interpreter shuts down.
    Idempotent and thread-safe; True when the hook is (now or already) in place.
    NEVER raises."""
    global _hooked
    with _HOOK_LOCK:
        if _hooked:
            return True
        register = getattr(threading, "_register_atexit", None)
        if register is None:          # an interpreter without the hook: the owner's own close stands alone
            logger.debug("[ProcessStores] no pre-shutdown hook in this interpreter")
            return False
        try:
            register(_at_interpreter_shutdown)
        except RuntimeError:          # already shutting down: too late to register, and nothing to gain
            return False
        _hooked = True
        return True


def _reset_for_tests() -> None:
    global _hooked
    with _HOOK_LOCK:
        _hooked = False


__all__ = ["STORES", "close_at_exit", "close_process_stores", "close_timeout_s"]

# One module under both of its names (as ``state_dirs``): one hook, however
# a store spelled the import.
for _name in ("backend.core.process_stores", "core.process_stores"):
    sys.modules.setdefault(_name, sys.modules[__name__])

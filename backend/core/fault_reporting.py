"""
fault_reporting - one place that arms Python's faulthandler for this process.

Why the Windows setting differs
-------------------------------
On Windows, ``faulthandler.enable()`` installs a *vectored* exception handler.
It runs before any ``__try``/``except`` gets a chance, for every SEH exception
whose code has the error bit set -- including the ones a library raises and
handles itself. COM does exactly that: a call to an object whose server went
away raises ``RPC_E_DISCONNECTED`` (0x80010108), and the caller (comtypes,
ctypes) turns it into an ordinary Python exception and carries on.

With ``all_threads=True`` (the default) each of those handled exceptions made
faulthandler walk EVERY thread's frames from inside the handler, without the
GIL, while those threads kept running. On 2026-10-15 12:09 the kernel logged
"Windows fatal exception: code 0x80010108", began dumping, and died mid-line
with an access violation -- it read a frame another thread was changing (the
dump shows ``line 1853140992``). A diagnostic killed the process it was
diagnosing. Reproduced: a handled ``RaiseException(0x80010108)`` dumps every
running thread with ``all_threads=True`` and only the raising thread without.

So on Windows the handler dumps only the thread that raised -- which is the
thread a real crash needs, read safely because it is the one executing the
handler. All-thread snapshots of a wedged loop are StallSampler's job
(backend/hud/stall_sampler.py), taken with the GIL held. Elsewhere faulthandler
is only reached by fatal signals, and all threads are dumped as before.
``JARVIS_FAULTHANDLER_ALL_THREADS`` overrides the platform default.

The operator's signal (SIGUSR1)
------------------------------
``kill -USR1 <pid>`` asks a live process what it is doing. Three things answer,
each reaching further into a stuck process than the one before:

1. faulthandler writes the stack of the thread that RECEIVED the signal to
   stderr from the C signal handler itself -- no bytecode runs, so it answers
   even while the thread that holds the GIL is blocked. Only that thread:
   the handler runs without the GIL, and a thread it interrupted cannot be
   changing its own frames, where any other thread can. It used to walk
   every thread (``all_threads=True``). That is the hazard the Windows
   section above describes, and it is not Windows': measured here on macOS
   (2026-11-09), a second SIGUSR1 arriving while another thread was running
   Python killed the process with a segmentation fault, mid-dump ("line
   239173311 in __init__"). On a kernel with dozens of worker threads there
   is always another thread running Python.
2. it then CHAINS to a Python handler that flushes the in-memory log ring to
   its file (``log_ring.flush_on_request``), synchronously -- and with it
   EVERY thread's stack, to stderr and to a file beside the ring, taken with
   the GIL held, which is the only way an all-thread walk is safe. A Python handler
   runs in the main thread between two bytecodes: an event loop that is busy,
   starved, or blocked in an interruptible call (a lock, a read, a sleep)
   reaches it -- which is every way a loop stops serving ``--dump-logs`` over
   IPC except one;
3. that one is a main thread stuck inside a C call that neither returns nor is
   interrupted. There no bytecode runs in it again, so where the OS can tell
   another thread that the signal arrived without anyone giving the signal up
   (kqueue's ``EVFILT_SIGNAL``: macOS, BSD) a watcher thread flushes the ring
   instead. It is not done by blocking the signal and ``sigwait``-ing for it:
   a blocked signal mask is inherited by every process the kernel spawns.

Idempotent; every caller (the kernel's entry point, memory_fault_guard) arms it
here so the last call cannot silently change the setting. NEVER raises.
"""
from __future__ import annotations

import faulthandler
import os
import sys
from typing import Any, Optional, TextIO

_TRUTHY = ("1", "true", "yes", "on")
_FALSY = ("0", "false", "no", "off")


def dump_all_threads() -> bool:
    """Whether the fault handler dumps every thread (see module docstring)."""
    raw = (os.environ.get("JARVIS_FAULTHANDLER_ALL_THREADS", "") or "").strip().lower()
    if raw in _TRUTHY:
        return True
    if raw in _FALSY:
        return False
    return sys.platform != "win32"


def enable_fault_reporting(file: Optional[TextIO] = None) -> bool:
    """Arm faulthandler (and, where the OS has it, a SIGUSR1 all-thread dump
    an operator can ask for). True when armed. NEVER raises."""
    try:
        kwargs = {"all_threads": dump_all_threads()}
        if file is not None:
            kwargs["file"] = file
        faulthandler.enable(**kwargs)
    except Exception:  # noqa: BLE001 -- no stderr fileno (pythonw), closed stream
        return False
    try:
        import signal

        if hasattr(signal, "SIGUSR1"):
            # Operator-requested (kill -USR1 <pid>): the receiving thread from
            # C, then the log ring and every thread with the GIL held (see
            # "The operator's signal" above). Never all_threads from C.
            chained = _arm_ring_flush(signal.SIGUSR1)
            faulthandler.register(signal.SIGUSR1, all_threads=False, chain=chained)
    except Exception:  # noqa: BLE001
        pass
    return True


_WATCHER: Optional[Any] = None


def _flush_ring(source: str) -> None:
    try:
        from backend.core.log_ring import flush_on_request

        flush_on_request(source)
    except Exception:  # noqa: BLE001 -- a diagnostic must not be what breaks the process
        pass


def _arm_ring_flush(signum: int) -> bool:
    """Install the Python handler faulthandler chains to, and the watcher
    thread where the OS has one. True when there is a handler to chain to
    (only the main thread may install one; elsewhere the stack dump stands
    alone, as it always did). NEVER raises."""
    import signal
    import threading

    if threading.current_thread() is not threading.main_thread():
        return False
    try:
        signal.signal(signum, lambda _signum, _frame: _flush_ring("SIGUSR1, main thread"))
    except Exception:  # noqa: BLE001
        return False
    _start_signal_watcher(signum)
    return True


def _start_signal_watcher(signum: int) -> None:
    """A thread the OS tells when *signum* arrives, without the signal being
    blocked or taken from its handlers (kqueue EVFILT_SIGNAL). Started once;
    a platform without it relies on the chained handler. NEVER raises."""
    global _WATCHER
    import select
    import threading

    if _WATCHER is not None and _WATCHER.is_alive():
        return
    if not (hasattr(select, "kqueue") and hasattr(select, "KQ_FILTER_SIGNAL")):
        return
    try:
        queue = select.kqueue()
        queue.control([select.kevent(signum, filter=select.KQ_FILTER_SIGNAL, flags=select.KQ_EV_ADD)], 0)
    except Exception:  # noqa: BLE001
        return

    def watch() -> None:
        while True:
            try:
                if queue.control(None, 1):
                    _flush_ring("SIGUSR1, watcher thread")
            except InterruptedError:
                continue
            except Exception:  # noqa: BLE001 -- the queue is gone: the handler remains
                return

    _WATCHER = threading.Thread(target=watch, name="jarvis-sigusr1-log-ring", daemon=True)
    _WATCHER.start()


__all__ = ["dump_all_threads", "enable_fault_reporting"]

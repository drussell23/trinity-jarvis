"""thread_names -- every Python thread tells the OS its name.

The memory observer records which threads of JARVIS's own processes use the
CPU (``sovereign_observer`` reading ``threads``). The OS knows a thread only
by the name the thread gave itself, and before Python 3.14 a Python thread
gives none: the kernel's 727 ms/s and the cockpit's 430 ms/s of idle CPU
(2026-12-06) could not be attributed to anything.

:func:`install`, called once at a process's entry point, names the calling
thread and arranges that every thread started afterwards names itself, first
thing, with its ``threading.Thread`` name.

* A thread can only be named from inside (on macOS ``pthread_setname_np``
  names the CALLING thread), so the naming runs in each new thread. The one
  public way to run code in every new thread is ``threading.setprofile``:
  the hook runs at the thread's first Python call, names the thread, then
  hands the thread back to whatever hook was installed before (none, as a
  rule), so it costs one call per thread and nothing afterwards.
* The OS keeps a bounded name (:data:`LIMITS`, in bytes); a longer one is
  cut at a character boundary.
* Per-OS setters plug in at :data:`SETTERS`. macOS has one. Where there is
  none, :func:`install` does nothing and says so by returning False; nothing
  else changes.

Not named: a thread started before :func:`install`, one renamed after it
started, and a thread a native library starts itself. Standard library
only (the kernel's entry point runs it before anything heavy is imported).
NEVER raises.
"""
from __future__ import annotations

import ctypes
import sys
import threading
from typing import Any, Callable, Dict, Optional

#: The bytes of a thread name the OS keeps (macOS: MAXTHREADNAMESIZE is 64, with its terminator).
LIMITS: Dict[str, int] = {"darwin": 63}

_state: Dict[str, Any] = {}


def clamp(name: str, limit: int) -> bytes:
    """*name* as the bytes handed to the OS: UTF-8, no NUL, at most *limit*
    bytes, cut between characters."""
    raw = str(name).replace("\0", "").encode("utf-8", "replace")[:max(0, limit)]
    return raw.decode("utf-8", "ignore").encode("utf-8")


def _darwin_setter() -> Callable[[bytes], bool]:
    call = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True).pthread_setname_np
    call.argtypes, call.restype = [ctypes.c_char_p], ctypes.c_int
    return lambda raw: call(raw) == 0


#: ``sys.platform`` -> a function that makes the OS's "name the calling thread" call.
SETTERS: Dict[str, Callable[[], Callable[[bytes], bool]]] = {"darwin": _darwin_setter}


def _setter() -> Optional[Callable[[bytes], bool]]:
    """This OS's setter, made once; None where there is none or it cannot be made."""
    if "setter" not in _state:
        try:
            make = SETTERS.get(sys.platform)
            _state["setter"] = make() if make is not None else None
        except Exception:  # noqa: BLE001 -- a missing library is "no setter", never a failed start
            _state["setter"] = None
    return _state["setter"]


def name_this_thread(name: Optional[str] = None) -> bool:
    """Tell the OS the calling thread's name (its ``threading`` name unless
    *name* is given). True when the OS took it."""
    try:
        setter = _setter()
        if setter is None:
            return False
        raw = clamp(name if name is not None else threading.current_thread().name, LIMITS.get(sys.platform, 0))
        return bool(raw) and bool(setter(raw))
    except Exception:  # noqa: BLE001
        return False


def _first_call(frame: Any, event: str, arg: Any) -> Any:
    """The profile hook of a thread that has just started: name it, then
    give the thread to the hook that was there before (and this event too)."""
    before = _state.get("before")
    sys.setprofile(before)
    name_this_thread()
    return before(frame, event, arg) if before is not None else None


def install() -> bool:
    """Name the calling thread and every thread started from now on. False
    (and nothing changed) where this OS has no setter. Calling it again
    changes nothing."""
    try:
        if _setter() is None:
            return False
        if not _state.get("installed"):
            _state["before"] = getattr(threading, "getprofile", lambda: None)()
            threading.setprofile(_first_call)
            _state["installed"] = True
        name_this_thread()
        return True
    except Exception:  # noqa: BLE001
        return False

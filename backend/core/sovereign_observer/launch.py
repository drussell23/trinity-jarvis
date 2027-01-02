"""launch -- the kernel's side: start the observer before the heavy imports,
stop it at shutdown.

:func:`start` runs at the top of ``unified_supervisor.py`` (right after the
session log, before the imports that grow the kernel by hundreds of MB):

1. the policy (``memory_sovereign.observer``): off -> nothing starts. Its
   ``backend``, and when that is not built (``swift_native``, Phase B) or
   is never ready, its ``fallback_backend`` -- said in one line. An OS
   without an observer backend starts nothing;
2. the lock (``lock.holder``): an observer started by hand keeps recording
   (it follows the kernel by its role) and none is added; one still
   finishing a previous kernel's session is waited for, until its exit or
   ``observer_ready_timeout_ms``;
3. ``python -I -S`` on the observer, in a session of its own, handed the
   write end of a READY pipe and the read end of a CONTROL pipe;
4. the wait for READY (sample #0 is on disk), bounded by
   ``observer_ready_timeout_ms``. Past it, when the observer exits first,
   or when the wait itself is interrupted (Ctrl+C), it is killed and
   reaped before anything else happens; JARVIS boots without it: FAIL-OPEN;
5. the observer is written in the children's ledger (``owned_process``,
   purpose ``telemetry_observer``): a kernel that dies leaves no observer
   for long -- the next boot's sweep ends one still in its tail.

:func:`stop` writes STOP and waits ``stop_wait_ms`` for the final sample.
Every function here NEVER raises into the kernel.
"""
from __future__ import annotations

try:
    from backend.core import state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs  # type: ignore[no-redef]

import atexit
import json
import os
import select
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import lock, platform_backend, protocol
from .protocol import EXIT_REASONS, READY, STOP
from .settings import NO_FALLBACK, Settings, handover, parse

SECTION, KEY = "memory_sovereign", "observer"
LEDGER_PURPOSE = "telemetry_observer"
_MAIN = Path(__file__).resolve().parent / "__main__.py"
_running: Dict[str, Any] = {}
_PIPE_NOWAIT = 0x1                              # winbase.h

Command = Callable[[Settings, int, int], List[str]]


def configured() -> Settings:
    """The policy's settings, with where this machine keeps captures and the lock."""
    from backend.core import gc_timing, policy_file, sovereign_state, stall_lengths

    dirs, section = state_dirs.get(), policy_file.section(SECTION)
    return parse({**section.get(KEY), "state": section.get("state")},
                 out_dir=str(dirs.ensure("data", "memory", "observer")),
                 lock_path=str(dirs.ensure("runtime", "locks") / "sovereign_observer.lock"),
                 state_path=str(sovereign_state.path(sovereign_state.settings())),
                 pause_files={"stall": str(stall_lengths.path()), "collection": str(gc_timing.default_path())})


def command(s: Settings, ready_fd: int, control_fd: int) -> List[str]:
    return [sys.executable, "-I", "-S", str(_MAIN), "--settings", json.dumps(handover(s)),
            "--kernel-pid", str(os.getpid()), "--ready-fd", str(ready_fd), "--control-fd", str(control_fd)]


def start(settings: Optional[Settings] = None, make: Command = command,
          adopt: Optional[Callable[[int], str]] = None) -> str:
    """Start the observer (module docstring); what happened, in words."""
    try:
        s = settings if settings is not None else configured()
        if not s.enabled:
            return "off (memory_sovereign.observer.enabled is false)"
        return _first_ready(s, make, adopt or _adopted)
    except Exception as exc:  # noqa: BLE001 -- FAIL-OPEN: the kernel boots without it
        return f"not started ({type(exc).__name__}: {exc}); JARVIS boots without it"


def _first_ready(s: Settings, make: Command, adopt: Callable[[int], str]) -> str:
    """The policy's backend, else its fallback: one line saying what happened."""
    tried = [s.backend] + ([s.fallback_backend] if s.fallback_backend not in (NO_FALLBACK, s.backend) else [])
    said: List[str] = []
    for name in tried:
        words, settled = _launch(name, s, make, adopt)
        said.append(words)
        if settled:
            break
        if name != tried[-1]:
            said.append(f"falling back to {tried[tried.index(name) + 1]}")
    return "; ".join(said)


def _launch(name: str, s: Settings, make: Command, adopt: Callable[[int], str]) -> Tuple[str, bool]:
    """(what happened, whether that settles it). Only the Python bridge is
    built; the Phase B native governor (swift_native) plugs in here."""
    if name != "python_bridge":
        return f"backend {name} is not built yet", False
    backend, why = platform_backend.load()
    held = why or _held(s, backend)
    if held:
        return held, True
    return _spawn(s, make, adopt)


def _held(s: Settings, backend: Any) -> str:
    who = lock.holder(s.lock_path)
    if who is None:
        return ""
    pid = who.get("observer_pid")
    if not who.get("kernel_pid"):
        return f"observer {pid}, started by hand, is already recording; it follows this kernel by its role"
    if isinstance(pid, int):
        watch = backend.Watch(pid, None)
        try:
            watch.wait(s.observer_ready_timeout_ms / 1000)
        finally:
            watch.close()
    if lock.holder(s.lock_path) is None:
        return ""
    return f"observer {pid} of kernel {who.get('kernel_pid')} still holds the lock; this boot is not recorded"


def _handed(fds: Tuple[int, ...]) -> Tuple[Tuple[int, ...], Dict[str, Any]]:
    """How *fds* reach the observer: (the numbers its command names, Popen's
    arguments). POSIX passes the descriptors themselves, in a new session.
    Windows passes only these HANDLES (made inheritable, listed so no other
    handle is inherited), in a new process group; the child turns each back
    into a descriptor (``entry.descriptor``)."""
    if sys.platform != "win32":
        return fds, {"pass_fds": fds, "start_new_session": True}
    import msvcrt
    handles = tuple(msvcrt.get_osfhandle(fd) for fd in fds)  # pyright: ignore[reportAttributeAccessIssue]
    for handle in handles:
        os.set_handle_inheritable(handle, True)  # pyright: ignore[reportAttributeAccessIssue]
    info = subprocess.STARTUPINFO(lpAttributeList={"handle_list": list(handles)})  # pyright: ignore[reportAttributeAccessIssue]
    return handles, {"startupinfo": info, "close_fds": True,
                     "creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}  # pyright: ignore[reportAttributeAccessIssue]


def _spawn(s: Settings, make: Command, adopt: Callable[[int], str]) -> Tuple[str, bool]:
    ready_r, ready_w = os.pipe()
    control_r, control_w = os.pipe()
    try:
        (ready_end, control_end), how = _handed((ready_w, control_r))
        proc = subprocess.Popen(make(s, ready_end, control_end), stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **how)
    except BaseException:
        os.close(ready_r)
        os.close(control_w)
        raise
    finally:
        os.close(ready_w)
        os.close(control_r)
    try:
        _never_wait(control_w)                  # a mark never waits on the observer
        problem = _awaited(ready_r, proc, s.observer_ready_timeout_ms / 1000)
    except BaseException:                       # Ctrl+C at boot, or worse: never leave it behind
        problem = "interrupted"
        raise
    finally:
        if problem:
            os.close(control_w)
            _end(proc)
    if problem:
        return f"observer {proc.pid} {problem}; JARVIS boots without it", False
    _running.update(proc=proc, control=control_w, settings=s)
    atexit.register(stop)
    return f"observer {proc.pid} recording to {s.out_dir} ({adopt(proc.pid)})", True


def _never_wait(fd: int) -> None:
    """Writes to the pipe *fd* return at once, full or not. ``os.set_blocking``
    knows Windows's pipes only from Python 3.12; this is the call it makes there."""
    if sys.platform != "win32":
        os.set_blocking(fd, False)
        return
    import ctypes
    import msvcrt
    from ctypes import wintypes
    change = ctypes.WinDLL("kernel32", use_last_error=True).SetNamedPipeHandleState  # pyright: ignore[reportAttributeAccessIssue]
    change.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p, ctypes.c_void_p]
    change.restype = wintypes.BOOL
    handle = msvcrt.get_osfhandle(fd)  # pyright: ignore[reportAttributeAccessIssue]
    if not change(handle, ctypes.byref(wintypes.DWORD(_PIPE_NOWAIT)), None, None):
        raise ctypes.WinError(ctypes.get_last_error())  # pyright: ignore[reportAttributeAccessIssue]


def _first_word(fd: int, budget_s: float) -> Optional[bytes]:
    """What arrives on *fd* within *budget_s*; None when nothing does. Owns
    *fd* and closes it. POSIX waits with ``select``; on Windows a pipe cannot
    be selected, so one thread reads it (and closes it once the read ends:
    at the latest when the observer, ended after a timeout, closes its end)."""
    if sys.platform != "win32":
        try:
            readable = select.select([fd], [], [], budget_s)[0]
            return os.read(fd, len(READY)) if readable else None
        finally:
            os.close(fd)
    import threading
    said: List[bytes] = []
    reader = threading.Thread(target=_read_then_close, args=(fd, said), name="observer-ready", daemon=True)
    reader.start()
    reader.join(budget_s)
    return said[0] if said else None


def _read_then_close(fd: int, said: List[bytes]) -> None:
    try:
        said.append(os.read(fd, len(READY)))
    except OSError:
        said.append(b"")
    finally:
        os.close(fd)


def _awaited(fd: int, proc: "subprocess.Popen[bytes]", budget_s: float) -> str:
    """"" once the observer said READY on *fd*; else what went wrong."""
    word = _first_word(fd, budget_s)
    if word == READY:
        return ""
    if word is None:
        return f"was not ready within {budget_s * 1000:.0f} ms"
    try:
        code = proc.wait(budget_s)
    except subprocess.TimeoutExpired:
        return "closed its ready pipe without a word"
    return f"exited ({code}: {EXIT_REASONS.get(code, 'unexpected')}) before it was ready"


def _end(proc: "subprocess.Popen[bytes]") -> None:
    if proc.poll() is None:
        proc.kill()
        proc.wait()


def _adopted(pid: int) -> str:
    try:
        from backend.core.owned_process import child_ledger
    except ImportError as exc:
        return f"not in the children's ledger: {exc}"
    found = child_ledger().record(pid, owned=True, purpose=LEDGER_PURPOSE)
    return "in the children's ledger" if found is not None else "not in the children's ledger"


def mark(stage: str) -> bool:
    """Tell the running observer the boot entered *stage* now (the machine's
    monotonic clock, as every capture row). True when it was told; never
    waits and NEVER raises: no observer, a full pipe or a name the protocol
    cannot carry is a mark not made."""
    control = _running.get("control")
    line = protocol.mark_line(stage, time.monotonic_ns())
    if control is None or line is None:
        return False
    try:
        return os.write(control, line) == len(line)
    except OSError:                             # full (non-blocking), or the observer is gone
        return False


def stop() -> str:
    """STOP to the observer, then wait ``stop_wait_ms`` for its final sample."""
    proc, control, s = (_running.pop(key, None) for key in ("proc", "control", "settings"))
    if proc is None:
        return "no observer"
    try:
        os.write(control, STOP)
    except OSError:
        pass                                    # it is gone already
    finally:
        os.close(control)
    try:
        return f"observer {proc.pid} stopped ({proc.wait(s.stop_wait_ms / 1000)})"
    except subprocess.TimeoutExpired:
        return f"observer {proc.pid} still finishing; the children's ledger ends it"

"""tethered_run - run a program that cannot watch its owner, tethered to one.

2026-11-18 11:22: the kernel was ended without a teardown (its log stops
mid-run) while ``swift build`` compiled jarvis-audiod. The build had been
started in its own session -- correctly, so a terminal's Ctrl-C reaches the
kernel and not a half-written product -- and so nothing ended it: it went on
compiling for its dead owner, at background priority, holding the machine's
compiler lock (``native_build.COMPILER_LOCK``) against the next boot's build.
``native_build`` already ends a build's process group when its owner STOPS
(``stopping()``, cancellation); an owner that is SIGKILLed, or ends with
``os._exit``, runs none of that, so only the build's side can notice
(``owned_process``: "only the child can notice"). A compiler does not read
``JARVIS_PARENT_PID``.

So the program is run under this process, which does: it watches the declared
parent with the kernel's own mechanism (``brainstem.parent_watch``: kqueue
``NOTE_EXIT`` plus the PPID poll), and when that parent is gone -- or this
process is asked to stop -- it ends its whole process group, the program and
everything the program started. It runs the program in its OWN group
(``spawn_detached`` started it as a session leader), so the owner's
``reap_process_group`` still reaches every process of the build, and the
program's exit code is this process's.

Usage (by path: it must not import the kernel)::

    python tethered_run.py -- <program> [args...]

with ``JARVIS_PARENT_PID`` declared (``owned_process.bound_to``). Undeclared,
the program simply runs: the watch is inert by the same convention as every
other child.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, List, Optional

#: How long the group has, once told to stop, before it is killed
#: (``JARVIS_TETHER_GRACE_S``).
GRACE_ENV = "JARVIS_TETHER_GRACE_S"
_DEFAULT_GRACE_S = 5.0


def grace_s() -> float:
    try:
        return max(0.1, float(os.environ.get(GRACE_ENV) or _DEFAULT_GRACE_S))
    except ValueError:
        return _DEFAULT_GRACE_S


def _end_group(child: "subprocess.Popen[bytes]", why: str) -> None:
    """TERM the whole group, wait on the child's exit for the grace, then
    KILL the group (this process with it). Runs on a worker thread, after the
    signal handler has made this process deaf to the group's TERM. NEVER
    raises."""
    try:
        sys.stderr.write(f"[tethered_run] {why}: ending the process group\n")
        sys.stderr.flush()
    except Exception:  # noqa: BLE001 -- output may be detached; the group is ended either way
        pass
    try:
        os.killpg(0, signal.SIGTERM)
    except OSError:
        pass
    try:
        child.wait(timeout=grace_s())
    except Exception:  # noqa: BLE001 -- subprocess.TimeoutExpired: it did not stop
        pass
    try:
        os.killpg(0, signal.SIGKILL)
    except OSError:
        pass
    os._exit(128 + signal.SIGTERM)


def _win_job_calls() -> Any:
    """kernel32, with the job functions' signatures declared."""
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    return k32


def _win_job_limits() -> Any:
    """An empty JOBOBJECT_EXTENDED_LIMIT_INFORMATION."""
    import ctypes
    from ctypes import wintypes

    class _Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64),
                    ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class _Extended(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", _Basic),
                    ("IoInfo", ctypes.c_uint64 * 6),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    return _Extended()


def _win_kill_on_close_job() -> Optional[object]:
    """Windows: put THIS process in a Job Object that kills every member when
    its last handle closes, and return ``(kernel32, handle)`` -- or None
    (said on stderr). NEVER raises.

    Windows has no process groups to signal, but a job is stronger: every
    process the program starts joins it, and when this process ends -- told
    to stop, its parent gone, or killed outright with TerminateProcess -- the
    handle closes and Windows ends the whole tree. Nothing can be orphaned.
    """
    try:
        import ctypes

        k32, info = _win_job_calls(), _win_job_limits()
        job = k32.CreateJobObjectW(None, None)
        if not job:
            raise OSError(ctypes.get_last_error(), "CreateJobObject")
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        # 9 = JobObjectExtendedLimitInformation
        if not (k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))
                and k32.AssignProcessToJobObject(job, k32.GetCurrentProcess())):
            err = ctypes.get_last_error()
            k32.CloseHandle(job)
            raise OSError(err, "job setup")
        return (k32, job)
    except Exception as exc:  # noqa: BLE001 -- the program still runs; its owner's tree kill still reaches it
        sys.stderr.write(f"[tethered_run] no kill-on-close job: {exc!r}\n")
        return None


def _win_end_tree(child: "subprocess.Popen[bytes]", job: Optional[object], why: str) -> None:
    """Windows ``_end_group``: Ctrl+Break to the program (its graceful stop,
    when a console is shared), the grace, then terminate the whole job --
    this process with it. NEVER raises."""
    try:
        sys.stderr.write(f"[tethered_run] {why}: ending the process tree\n")
        sys.stderr.flush()
    except Exception:  # noqa: BLE001
        pass
    try:
        os.kill(child.pid, signal.CTRL_BREAK_EVENT)  # type: ignore[attr-defined]
    except (OSError, AttributeError):
        pass  # no shared console: the job's termination below is the stop
    try:
        child.wait(timeout=grace_s())
    except Exception:  # noqa: BLE001
        pass
    code = 128 + signal.SIGTERM
    if job is not None:
        k32, handle = job  # type: ignore[misc]
        k32.TerminateJobObject(handle, code)
    try:
        child.kill()
    except OSError:
        pass
    os._exit(code)


def _run_windows(argv: List[str]) -> int:
    job = _win_kill_on_close_job()                      # before the spawn: the child inherits it
    # Its own console process group, so a Ctrl+Break reaches the program alone.
    child = subprocess.Popen(argv, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
    ended = threading.Event()

    def stop(signum: int, _frame: object) -> None:  # noqa: ARG001
        if not ended.is_set():
            ended.set()
            threading.Thread(target=_win_end_tree, args=(child, job, f"signal {signum}"),
                             daemon=True).start()

    for name in ("SIGTERM", "SIGINT", "SIGBREAK"):
        signal.signal(getattr(signal, name), stop)
    arm_watch()
    while True:
        code: Optional[int] = child.poll()
        if code is not None:
            return code
        try:
            child.wait(timeout=1.0)
        except (subprocess.TimeoutExpired, InterruptedError):
            continue


def run(argv: List[str]) -> int:
    if sys.platform == "win32":
        return _run_windows(argv)
    child = subprocess.Popen(argv)                       # same group as this process
    ended = threading.Event()

    def stop(signum: int, _frame: object) -> None:  # noqa: ARG001 -- the signal-handler signature
        if not ended.is_set():
            ended.set()
            # Here, on the main thread (the only one that may set a handler):
            # the TERM sent to the group must not re-enter this handler.
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            threading.Thread(target=_end_group, args=(child, f"signal {signum}"), daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGHUP, stop)
    # The parent watch raises SIGTERM in this process when the declared parent
    # is gone: the handler above ends the group.
    arm_watch()
    while True:
        code: Optional[int] = child.poll()
        if code is not None:
            return code
        try:
            child.wait(timeout=1.0)
        except (subprocess.TimeoutExpired, InterruptedError):
            continue


def arm_watch() -> Optional[object]:
    """Watch the declared parent (``brainstem.parent_watch``): SIGTERM is
    raised in this process when it is gone, and the process is ended
    outright if it has not finished within the watch's grace (its
    ``grace_s``). The watch, or None -- no parent declared, or it could not
    be armed (said on stderr). Shared with ``last_act``. NEVER raises."""
    root = Path(__file__).resolve().parents[2]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    try:
        from brainstem.parent_watch import install
        return install()
    except Exception as exc:  # noqa: BLE001 -- the program still runs; its owner's reap still reaches it
        sys.stderr.write(f"[{Path(sys.argv[0]).stem}] parent watch not armed: {exc!r}\n")
        return None


def main(args: List[str]) -> int:
    if args[:1] == ["--"]:
        args = args[1:]
    if not args:
        sys.stderr.write("usage: tethered_run.py -- <program> [args...]\n")
        return 2
    return run(args)


def command(argv: List[str]) -> List[str]:
    """*argv*, run tethered (for a caller in the kernel)."""
    return [sys.executable, str(Path(__file__).resolve()), "--", *argv]


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

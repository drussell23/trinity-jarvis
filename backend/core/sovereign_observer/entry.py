"""entry -- the observer process's main, and the command line.

``python -I -S <this folder>/__main__.py --settings JSON --kernel-pid N
--ready-fd R --control-fd C``: the kernel's launch. Exit codes:
``protocol.EXIT_REASONS``.

``python -m backend.core.sovereign_observer``: a recording started by hand
(policy settings, no kernel to follow; Ctrl+C ends it).
``python -m backend.core.sovereign_observer report FILE``: a capture, read back.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import sys
from typing import Any, List, Optional

from . import lock, platform_backend
from .capture import Capture
from .observer import Observer, Stopped
from .protocol import EXIT_BAD_SETTINGS, EXIT_DUPLICATE, EXIT_FAULT, EXIT_NO_BACKEND, EXIT_OK
from .settings import Settings, parse


#: What asks this process to end, by the names this OS has (Windows has no SIGHUP; its console's
#: Ctrl+Break is SIGBREAK, which reaches the process group the launcher makes).
STOP_SIGNALS = ("SIGTERM", "SIGINT", "SIGHUP", "SIGBREAK")


def _stop(signum: int, frame: Any) -> None:
    raise Stopped(signal.Signals(signum).name)


def observe(s: Settings, *, kernel_pid: Optional[int] = None, control_fd: Optional[int] = None,
            ready_fd: Optional[int] = None, backend: Any = None) -> int:
    """Take the lock, open a capture, record until the end. An exit code."""
    backend, why = (backend, "") if backend is not None else platform_backend.load()
    if backend is None:
        print(f"[sovereign_observer] {why}", file=sys.stderr)
        return EXIT_NO_BACKEND
    held = lock.hold(s.lock_path, {"observer_pid": os.getpid(), "kernel_pid": kernel_pid})
    if held is None:
        return EXIT_DUPLICATE
    capture = Capture(s.out_dir, s.max_active_mb, s.max_capture_files, s.max_capture_total_mb)
    try:
        capture.open()
        for name in STOP_SIGNALS:
            if hasattr(signal, name):
                signal.signal(getattr(signal, name), _stop)
        Observer(s, backend, capture, kernel_pid=kernel_pid, control_fd=control_fd, ready_fd=ready_fd).run()
        return EXIT_OK
    except Stopped:
        return EXIT_OK
    except Exception as exc:  # noqa: BLE001 -- said on stderr and by the exit code
        print(f"[sovereign_observer] failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_FAULT
    finally:
        capture.close()
        os.close(held)


def descriptor(end: Optional[int], flags: int) -> Optional[int]:
    """The descriptor for a pipe end the launcher handed over (``launch._handed``):
    on POSIX the number IS the descriptor; on Windows it is an inherited
    handle, opened here as one."""
    if end is None or sys.platform != "win32":
        return end
    import msvcrt
    return msvcrt.open_osfhandle(end, flags)  # pyright: ignore[reportAttributeAccessIssue]


def _arguments(argv: List[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="sovereign_observer")
    parser.add_argument("--settings", help="the launcher's JSON (default: the policy file)")
    parser.add_argument("--kernel-pid", type=int)
    parser.add_argument("--ready-fd", type=int)
    parser.add_argument("--control-fd", type=int)
    return parser.parse_args(argv)


def cli(argv: List[str]) -> int:
    if argv[:1] == ["report"]:
        from .report import main as report
        return report(argv[1:])
    args = _arguments(argv)
    try:
        if args.settings is not None:
            s = parse(json.loads(args.settings))
        else:
            from .launch import configured      # by hand: the policy file, through the backend package
            s = configured()
        if not (os.path.isabs(s.out_dir) and os.path.isabs(s.lock_path)):
            raise ValueError(f"the capture folder and lock must be absolute paths, not {s.out_dir!r}, {s.lock_path!r}")
    except ValueError as exc:
        print(f"[sovereign_observer] settings refused: {exc}", file=sys.stderr)
        return EXIT_BAD_SETTINGS
    return observe(s, kernel_pid=args.kernel_pid, control_fd=descriptor(args.control_fd, os.O_RDONLY),
                   ready_fd=descriptor(args.ready_fd, os.O_WRONLY))

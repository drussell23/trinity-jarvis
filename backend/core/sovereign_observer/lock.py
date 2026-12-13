"""lock -- one observer per machine.

The observer holds an exclusive lock on the lock file for its whole life
(``flock`` on POSIX; on Windows a ``msvcrt`` byte lock, placed past the
record so the record stays readable) and writes who it is into it (its pid, and the kernel it follows, or
none when started by hand). The kernel's launcher asks :func:`holder` before
starting one, so a recorder already running is never doubled; the lock goes
with the process, however it ends."""
from __future__ import annotations

import json
import os
import sys
from typing import Any, Dict, Mapping, Optional

#: Windows locks byte ranges, and a locked range cannot be read: the lock is
#: one byte this far into the file, past any record :func:`hold` writes.
_WINDOWS_LOCK_AT = 1 << 20


def _try(fd: int, exclusive: bool) -> bool:
    """Take the lock on *fd* without waiting: True when taken. Windows has no
    shared lock; a probe takes the same byte and lets it go."""
    if sys.platform == "win32":
        import msvcrt
        os.lseek(fd, _WINDOWS_LOCK_AT, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)  # pyright: ignore[reportAttributeAccessIssue]
        except OSError:
            return False
        return True
    import fcntl
    try:
        fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def _release(fd: int) -> None:
    if sys.platform == "win32":
        import msvcrt
        os.lseek(fd, _WINDOWS_LOCK_AT, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)  # pyright: ignore[reportAttributeAccessIssue]
        return
    import fcntl
    fcntl.flock(fd, fcntl.LOCK_UN)


def hold(path: str, who: Mapping[str, Any]) -> Optional[int]:
    """Take the lock and say *who* holds it: its fd (keep it open), or None
    when another process holds it."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
    if not _try(fd, exclusive=True):
        os.close(fd)
        return None
    os.ftruncate(fd, 0)
    os.lseek(fd, 0, os.SEEK_SET)
    os.write(fd, json.dumps(dict(who)).encode())
    return fd


def holder(path: str) -> Optional[Dict[str, Any]]:
    """Who holds the lock ({} when it cannot be read), or None when nobody does."""
    try:
        fd = os.open(path, (os.O_RDWR if sys.platform == "win32" else os.O_RDONLY) | getattr(os, "O_BINARY", 0))
    except FileNotFoundError:
        return None
    try:
        if not _try(fd, exclusive=False):
            return _read(fd)
        _release(fd)
        return None
    finally:
        os.close(fd)


def _read(fd: int) -> Dict[str, Any]:
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        found = json.loads(os.read(fd, 4096) or b"{}")
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}

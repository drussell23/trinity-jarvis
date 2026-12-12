"""lock -- one observer per machine.

The observer holds an exclusive ``flock`` on the lock file for its whole
life and writes who it is into it (its pid, and the kernel it follows, or
none when started by hand). The kernel's launcher asks :func:`holder` before
starting one, so a recorder already running is never doubled; the lock goes
with the process, however it ends."""
from __future__ import annotations

import fcntl
import json
import os
from typing import Any, Dict, Mapping, Optional


def hold(path: str, who: Mapping[str, Any]) -> Optional[int]:
    """Take the lock and say *who* holds it: its fd (keep it open), or None
    when another process holds it."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    os.ftruncate(fd, 0)
    os.pwrite(fd, json.dumps(dict(who)).encode(), 0)
    return fd


def holder(path: str) -> Optional[Dict[str, Any]]:
    """Who holds the lock ({} when it cannot be read), or None when nobody does."""
    try:
        fd = os.open(path, os.O_RDONLY)
    except FileNotFoundError:
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return _read(fd)
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)
        return None
    finally:
        os.close(fd)


def _read(fd: int) -> Dict[str, Any]:
    try:
        found = json.loads(os.pread(fd, 4096, 0) or b"{}")
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}

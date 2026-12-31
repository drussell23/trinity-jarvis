"""capture -- the observer's files: one JSON row per line, private, bounded.

A file is created exclusively at 0600 (never a moment readable by others)
in a 0700 folder the launcher made. Each row goes out in one ``write`` of a
whole line, so a crash leaves at most a torn last line (readers skip it).
Past ``max_active_mb`` the session continues in a new part; after each new
file the folder is pruned, oldest first, until it holds at most
``max_capture_files`` files and ``max_capture_total_mb`` -- never the file
being written.
"""
from __future__ import annotations

import json
import os
import time
from typing import Any, List, Mapping, Optional

PREFIX = "sovereign-"
SUFFIX = ".jsonl"
_MB = 1024 * 1024


def create_private(path: str) -> int:
    """*path* created new at 0600 for appending; raises if it exists. Windows
    has no such mode: there the file takes the access list of its folder,
    which is in the user's own profile."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_APPEND | getattr(os, "O_BINARY", 0), 0o600)
    if hasattr(os, "fchmod"):
        os.fchmod(fd, 0o600)                 # the mode is masked by the umask; this is not
    return fd


def captures(folder: str) -> List[str]:
    """The capture files in *folder*, oldest first."""
    with os.scandir(folder) as entries:
        found = [(entry.stat().st_mtime_ns, entry.name, entry.path) for entry in entries
                 if entry.is_file() and entry.name.startswith(PREFIX) and entry.name.endswith(SUFFIX)]
    return [path for _, _, path in sorted(found)]


def prune(folder: str, active: Optional[str], max_files: int, max_total_bytes: float) -> List[str]:
    """Delete the oldest captures until both bounds hold; never *active*."""
    kept = captures(folder)
    total = sum(os.path.getsize(path) for path in kept)
    removed: List[str] = []
    for path in list(kept):
        if len(kept) <= max_files and total <= max_total_bytes:
            break
        if path == active:
            continue
        size = os.path.getsize(path)
        os.unlink(path)
        kept.remove(path)
        total -= size
        removed.append(path)
    return removed


class Capture:
    def __init__(self, folder: str, max_active_mb: float, max_files: int, max_total_mb: float) -> None:
        self.folder = folder
        self._bounds = (max_active_mb * _MB, max_files, max_total_mb * _MB)
        self._stem = f"{PREFIX}{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
        self._part = 0
        self._fd: Optional[int] = None
        self._size = 0
        self.path: Optional[str] = None

    def open(self) -> str:
        self._part += 1
        self.path = os.path.join(self.folder, f"{self._stem}-{self._part}{SUFFIX}")
        self._fd, self._size = create_private(self.path), 0
        prune(self.folder, self.path, self._bounds[1], self._bounds[2])
        return self.path

    def write(self, row: Mapping[str, Any]) -> None:
        if self._fd is None:
            raise RuntimeError("the capture is not open")
        line = (json.dumps(row, separators=(",", ":"), default=str) + "\n").encode()
        view = memoryview(line)
        while view:
            view = view[os.write(self._fd, view):]
        self._size += len(line)
        if self._size >= self._bounds[0]:
            self.close()
            self.open()

    def close(self) -> None:
        """Flush to disk and close (a second close does nothing)."""
        fd, self._fd = self._fd, None
        if fd is not None:
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

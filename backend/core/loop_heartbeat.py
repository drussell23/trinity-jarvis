"""loop_heartbeat -- when the event loop last ran, readable from another process.

A process that exists is not a process that works: on 2026-12-27 the kernel
sat 150 s in a shutdown that never ended, its event loop gone, and the
benchmark's guide -- which asked only whether the PID existed -- went on
calling out phases to it.

The loop's own tick (``loop_timeline``, armed for a measured run) marks the
time here; anyone may read it:

* :class:`Beat` is the writer. ``mark`` is a store into a 16-byte shared
  mapping -- no system call, nothing on disk waits for it -- so it costs the
  loop nothing it would notice.
* :func:`read` / :func:`age_s` are the reader's: the time of the last tick on
  the MONOTONIC clock, which every process of one boot shares (mach absolute
  time, ``CLOCK_MONOTONIC``, the performance counter), and how old it is.

The file is ``<run>/loop-heartbeat-<process>``. Standard library only.
"""
from __future__ import annotations

import mmap
import os
import struct
import time
from pathlib import Path
from typing import Callable, Optional, Tuple

_FORMAT = "<dQ"                      # the last tick (monotonic seconds), how many ticks
_SIZE = struct.calcsize(_FORMAT)
PREFIX = "loop-heartbeat-"


def path_for(folder: Path, process: str) -> Path:
    return folder / f"{PREFIX}{process}"


class Beat:
    """The writer: one shared mapping, marked by the loop's tick."""

    def __init__(self, path: Path) -> None:
        fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            os.ftruncate(fd, _SIZE)
            self._map: Optional[mmap.mmap] = mmap.mmap(fd, _SIZE)
        finally:
            os.close(fd)
        self.path = path

    def mark(self, now: float, ticks: int) -> None:
        """The loop ticked at *now* (monotonic). A memory store; never raises."""
        try:
            if self._map is not None:
                struct.pack_into(_FORMAT, self._map, 0, now, ticks)
        except (ValueError, struct.error):
            pass                                            # closed under it: the loop goes on

    def close(self) -> None:
        held, self._map = self._map, None
        if held is not None:
            held.close()


def read(path: Path) -> Optional[Tuple[float, int]]:
    """(the last tick's monotonic time, ticks so far); None when no loop has
    marked one there (no file, an empty one, or one never marked)."""
    try:
        with open(path, "rb") as file:
            raw = file.read(_SIZE)
    except OSError:
        return None
    if len(raw) < _SIZE:
        return None
    beat, ticks = struct.unpack(_FORMAT, raw)
    return (beat, ticks) if ticks > 0 and beat > 0 else None


def age_s(path: Path, now: Callable[[], float] = time.monotonic) -> Optional[float]:
    """Seconds since the loop last ticked; None when it never marked a tick."""
    found = read(path)
    return None if found is None else max(0.0, now() - found[0])


__all__ = ["Beat", "PREFIX", "age_s", "path_for", "read"]

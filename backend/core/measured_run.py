"""measured_run -- is this process part of a measured run, and where its rows go.

A measured run (``scripts/benchmarks/body``) starts JARVIS with one name in the
environment, :data:`ENV`: the run's own folder. Only then do the finer
instruments arm -- the import ledger (``import_ledger``) and the loop timeline
(``loop_timeline``). Without it each asks one environment lookup and does
nothing, so an ordinary boot pays for neither.

:class:`RowQueue` is how both keep what they see: ``put`` is an append to a
bounded queue (never a write, never a wait), and one thread of its own writes
the file. A full queue drops the oldest row and counts it: a measurement that
lost something says so.

Every bound is the policy's (``measured_run``). NEVER raises into a caller.
"""
from __future__ import annotations

import atexit
import logging
import os
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Deque, Dict, Mapping, Optional

logger = logging.getLogger(__name__)

ENV = "JARVIS_MEASURED_RUN"
SECTION = "measured_run"


def folder() -> Optional[Path]:
    """The run's folder, or None: not measured (unset, relative, or not a folder)."""
    raw = os.environ.get(ENV) or ""
    path = Path(raw)
    return path if raw and path.is_absolute() and path.is_dir() else None


def positive(raw: Any, *names: str) -> Dict[str, float]:
    """*names* of the mapping *raw* as positive numbers; ValueError names the first that is not one."""
    found: Dict[str, float] = {}
    for name in names:
        value = raw.get(name) if isinstance(raw, Mapping) else None
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not value > 0:
            raise ValueError(f"{name} must be a number above zero, not {value!r}")
        found[name] = float(value)
    return found


def section(name: str) -> Mapping[str, Any]:
    """``measured_run.<name>`` of the policy; ValueError when it is not there."""
    from backend.core import policy_file

    found = policy_file.section(SECTION).get(name)
    if not isinstance(found, Mapping):
        raise ValueError(f"{SECTION}.{name} is not declared in the policy file")
    return found


class RowQueue:
    """Rows for one file, put from anywhere without waiting, written by one thread."""

    def __init__(self, path: Path, *, keep: int, flush_every_s: float, max_bytes: int) -> None:
        self.path, self.dropped = Path(path), 0
        self._keep, self._every, self._max_bytes = keep, flush_every_s, max_bytes
        self._rows: Deque[Dict[str, Any]] = deque()
        self._stop, self._writing = threading.Event(), threading.Lock()
        self._thread = threading.Thread(target=self._run, name=f"measured-{self.path.stem}", daemon=True)
        self._thread.start()
        atexit.register(self.close)

    def put(self, row: Dict[str, Any]) -> None:
        if len(self._rows) >= self._keep:
            try:
                self._rows.popleft()
            except IndexError:                      # the writer emptied it meanwhile
                pass
            self.dropped += 1
        self._rows.append({"t": round(time.time(), 3), "pid": os.getpid(), **row})

    def flush(self) -> None:
        """Write what is owed. BLOCKS: the writer's thread, or a closing process."""
        from backend.core.gc_timing import append

        with self._writing:
            owed = []
            while self._rows:
                owed.append(self._rows.popleft())
            if owed:
                try:
                    append(self.path, owed, self._max_bytes)
                except OSError as exc:
                    self.dropped += len(owed)
                    logger.warning("[MeasuredRun] %s not written: %s", self.path, exc)

    def _run(self) -> None:
        while not self._stop.wait(self._every):
            self.flush()

    def close(self) -> None:
        self._stop.set()
        self.flush()


def queue(name: str) -> Optional[RowQueue]:
    """The queue for this run's *name*.jsonl, or None when nothing is being
    measured. Raises ValueError when the policy does not bound it."""
    here = folder()
    if here is None:
        return None
    bounds = positive(section("queue"), "keep", "flush_every_s", "max_bytes")
    return RowQueue(here / f"{name}.jsonl", keep=int(bounds["keep"]), flush_every_s=bounds["flush_every_s"],
                    max_bytes=int(bounds["max_bytes"]))

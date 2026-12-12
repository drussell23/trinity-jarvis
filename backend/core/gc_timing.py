"""gc_timing -- how long the garbage collector stops this process, measured.

A collection runs with the interpreter lock held: while it walks the heap no
thread of this process runs, the event loop included. Python reports that a
collection started and that it stopped (``gc.callbacks``) but not how long it
took, so this module times it: the one owner of that measurement.

Three readers, one measurement:

* **The record** (``gc-pauses.jsonl`` beside the other logs, 0600): one line
  for every collection longer than the policy's bound, and running totals for
  each generation -- so "is the collector what stalls the loop?" is answered
  from a file, by a tool outside this process.
* **A stall dump** (``hud.stall_sampler``): whether a collection is running
  right now, or how long ago the last long one ended, in the dump's header.
* **The pressure oracle** (``pressure_aware_watchdog``): the longest
  collection of a generation since it last asked.

The callback only does arithmetic and, for a long collection, one append to a
bounded queue. The file is written by a thread that sleeps until the callback
wakes it: nothing here polls, and nothing here writes on the event loop.

Every bound is the policy's (``gc_timing`` in the policy file). A policy that
does not give them leaves the timer off, said once. NEVER raises into a
caller, and never into the collector.
"""
from __future__ import annotations

import atexit
import gc
import json
import logging
import os
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

SCHEMA = "gc_timing.1"
#: CPython's collector has three generations; the oldest is the whole heap.
GENERATIONS = 3
_KEYS = ("record_over_ms", "keep", "totals_every_s", "max_bytes")
#: One collection long enough to record: (wall time, generation, seconds, objects freed).
Pause = Tuple[float, int, float, int]


@dataclass(frozen=True)
class Settings:
    """The policy's bounds (``gc_timing``), validated."""
    record_over_s: float
    keep: int
    totals_every_s: float
    max_bytes: int


def parse(section: Dict[str, Any]) -> Optional[Settings]:
    """*section* as bounds, or None when one is missing or not a positive number."""
    try:
        values = [float(section[key]) for key in _KEYS]
    except (KeyError, TypeError, ValueError):
        return None
    if any(value <= 0 or isinstance(section[key], bool) for key, value in zip(_KEYS, values)):
        return None
    return Settings(values[0] / 1000.0, int(values[1]), values[2], int(values[3]))


def settings() -> Optional[Settings]:
    """The policy's bounds, or None when the policy does not give them."""
    try:
        from backend.core import policy_file
        return parse(policy_file.section("gc_timing"))
    except Exception:  # noqa: BLE001 -- an unreadable policy leaves the timer off
        return None


def default_path() -> Path:
    """``gc-pauses.jsonl`` where the other logs live."""
    from backend.core.host_platform import log_dir
    return log_dir() / "gc-pauses.jsonl"


def _generation(info: Dict[str, Any]) -> int:
    try:
        return min(GENERATIONS - 1, max(0, int(info.get("generation", 0))))
    except (TypeError, ValueError, AttributeError):
        return 0


class GcTimer:
    """Times every collection of this process. Its instance is the callback."""

    def __init__(self, cfg: Settings, path: Path, *, clock: Callable[[], float] = time.perf_counter,
                 wall: Callable[[], float] = time.time) -> None:
        self.cfg, self.path, self._clock, self._wall = cfg, Path(path), clock, wall
        self.count = [0] * GENERATIONS
        self.total_s = [0.0] * GENERATIONS
        self.max_s = [0.0] * GENERATIONS
        self.dropped = 0
        self._unread_max = [0.0] * GENERATIONS
        self._began: Optional[float] = None
        self._began_generation = 0
        self._last: Optional[Pause] = None
        self._pending: Deque[Pause] = deque()
        self._totals_due = wall() + cfg.totals_every_s
        self._wake, self._stop = threading.Event(), threading.Event()
        self._write_failed = False
        self._thread: Optional[threading.Thread] = None

    # -- the collector's side: arithmetic only ---------------------------------------------

    def __call__(self, phase: str, info: Dict[str, Any]) -> None:
        try:
            if phase == "start":
                self._began_generation, self._began = _generation(info), self._clock()
                return
            began, self._began = self._began, None
            if began is not None:                    # None: armed in the middle of a collection
                self._settle(max(0.0, self._clock() - began), info)
        except Exception:  # noqa: BLE001 -- nothing is ever raised into the collector
            pass

    def _settle(self, spent: float, info: Dict[str, Any]) -> None:
        gen = _generation(info)
        self.count[gen] += 1
        self.total_s[gen] += spent
        self.max_s[gen] = max(self.max_s[gen], spent)
        self._unread_max[gen] = max(self._unread_max[gen], spent)
        now = self._wall()
        if spent >= self.cfg.record_over_s:
            self._keep((now, gen, spent, int(info.get("collected", 0) or 0)))
        elif now >= self._totals_due:
            self._wake.set()

    def _keep(self, pause: Pause) -> None:
        self._last = pause
        if len(self._pending) >= self.cfg.keep:
            self._pending.popleft()
            self.dropped += 1
        self._pending.append(pause)
        self._wake.set()

    # -- what the readers ask --------------------------------------------------------------

    def in_progress(self) -> Optional[Tuple[int, float]]:
        """(generation, seconds so far) of the collection running now, or None."""
        began = self._began
        if began is None:
            return None
        return self._began_generation, max(0.0, self._clock() - began)

    def take_longest(self, generation: int) -> float:
        """The longest collection of *generation* since this was last asked (seconds)."""
        gen = min(GENERATIONS - 1, max(0, int(generation)))
        longest, self._unread_max[gen] = self._unread_max[gen], 0.0
        return longest

    def describe(self) -> str:
        """One line for a stall dump: what the collector is doing, or last did."""
        running = self.in_progress()
        if running is not None:
            return f"generation {running[0]} collection RUNNING NOW for {running[1]:.2f}s"
        last = self._last
        if last is None:
            return f"no collection over {self.cfg.record_over_s * 1000:.0f} ms yet"
        ago = max(0.0, self._wall() - last[0])
        return f"last long collection: generation {last[1]}, {last[2]:.2f}s, ended {ago:.1f}s ago"

    # -- the record: written off the loop, only when woken ---------------------------------

    def rows(self) -> List[Dict[str, Any]]:
        """What is owed to the file now: each kept pause, then the running totals."""
        out: List[Dict[str, Any]] = []
        while self._pending:
            at, gen, spent, freed = self._pending.popleft()
            out.append({"kind": "pause", "t": round(at, 3), "pid": os.getpid(), "generation": gen,
                        "ms": round(spent * 1000, 2), "collected": freed})
        out.append({"kind": "totals", "t": round(self._wall(), 3), "pid": os.getpid(), "schema": SCHEMA,
                    "count": list(self.count), "total_ms": [round(s * 1000, 2) for s in self.total_s],
                    "max_ms": [round(s * 1000, 2) for s in self.max_s], "dropped": self.dropped})
        return out

    def flush(self) -> bool:
        """Append what is owed. False when the file could not be written (said once)."""
        self._totals_due = self._wall() + self.cfg.totals_every_s
        try:
            append(self.path, self.rows(), self.cfg.max_bytes)
        except OSError as exc:
            if not self._write_failed:
                self._write_failed = True
                logger.warning("[GcTiming] %s cannot be written (%s); timing goes on in memory", self.path, exc)
            return False
        self._write_failed = False
        return True

    def _run(self) -> None:
        while True:
            self._wake.wait()
            self._wake.clear()
            if self._stop.is_set():
                return
            self.flush()

    def start(self) -> None:
        """Arm: the callback, and the thread that writes when woken."""
        self._thread = threading.Thread(target=self._run, name="gc-timing-writer", daemon=True)
        self._thread.start()
        gc.callbacks.append(self)

    def close(self) -> None:
        """Disarm and write what is owed."""
        if self in gc.callbacks:
            gc.callbacks.remove(self)
        self._stop.set()
        self._wake.set()
        self.flush()


def append(path: Path, rows: List[Dict[str, Any]], max_bytes: int) -> None:
    """*rows* as JSON lines at the end of a 0600 file; past *max_bytes* the
    file becomes ``<name>.1`` (one older file is kept) and a new one begins."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if path.stat().st_size >= max_bytes:
            os.replace(path, path.with_name(path.name + ".1"))
    except FileNotFoundError:
        pass
    text = "".join(json.dumps(row, separators=(",", ":")) + "\n" for row in rows)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(fd, text.encode())
    finally:
        os.close(fd)


# -- this process's one timer -------------------------------------------------------------------

_timer: Optional[GcTimer] = None
_lock = threading.Lock()
_said_off = False


def _off(why: str) -> None:
    global _said_off
    if not _said_off:
        _said_off = True
        logger.warning("[GcTiming] off: %s", why)


def _build() -> Optional[GcTimer]:
    cfg = settings()
    if cfg is None:
        _off("the policy's gc_timing section does not give " + ", ".join(_KEYS) + " (positive numbers)")
        return None
    armed = GcTimer(cfg, default_path())
    armed.start()
    atexit.register(armed.close)
    _tell_stall_dumps(armed)
    return armed


def _tell_stall_dumps(timer: GcTimer) -> None:
    """Every stall dump says what the collector is doing (``register_holder``)."""
    try:
        from backend.hud import stall_sampler
        stall_sampler.register_holder("gc", timer.describe)
    except Exception:  # noqa: BLE001 -- a process without the sampler still times
        logger.debug("[GcTiming] stall dumps not told", exc_info=True)


def install() -> bool:
    """Arm this process's timer once. True when it is armed. NEVER raises."""
    global _timer
    with _lock:
        if _timer is not None:
            return True
        try:
            _timer = _build()
        except Exception as exc:  # noqa: BLE001
            _off(f"could not be armed ({exc!r})")
        return _timer is not None


def timer() -> Optional[GcTimer]:
    """This process's timer, or None when it is not armed."""
    return _timer


def take_longest(generation: int) -> float:
    """The longest collection of *generation* since last asked; 0.0 when not armed."""
    armed = _timer
    return armed.take_longest(generation) if armed is not None else 0.0


def reset_for_tests() -> None:
    """Disarm and forget (tests only)."""
    global _timer, _said_off
    with _lock:
        if _timer is not None:
            _timer.close()
        _timer, _said_off = None, False

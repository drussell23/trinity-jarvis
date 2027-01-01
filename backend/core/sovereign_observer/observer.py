"""observer -- the recording's life: first sample, readiness, cadence, and its end.

Every row carries ``mono_ns``: the machine's monotonic clock, the same in
every process (``time.monotonic_ns``), so a marker the kernel writes with it
lines up with these samples exactly.

1. ``session_start``, then sample #0, then :data:`protocol.READY` on the
   ready pipe: the kernel goes on with its imports only after the body
   before them is on disk.
2. Samples at the cadence (``cadence``), woken early by the kernel's exit or
   by the control pipe (the backend's ``Watch``: nothing is polled).
3. The end, one of two:
   * ``stopped`` -- the kernel wrote :data:`protocol.STOP` (or a signal asked):
     one final sample, then the end row; the capture is fsynced and closed.
   * ``crashed`` -- the kernel exited without STOP: the post-mortem tail
     samples at ``burst_interval_s`` for ``postmortem_tail_s`` (what JARVIS
     left running, and swap as it settles), then the end row names the
     survivors. Then the observer exits: it never outlives its tail.
"""
from __future__ import annotations

import os
import sys
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from .cadence import Cadence, Signals
from .protocol import READY, STOP, parse_mark, split_lines
from .readings import Readings, Row
from .settings import SCHEMA, Settings
from .swap_watch import SwapWatch
from .swap_watch import parse as parse_swapping
from .verdict import Publisher, now_ns
from .verdict import parse as parse_state


class Stopped(Exception):
    """A signal asked the observer to stop."""


class Observer:
    def __init__(self, s: Settings, backend: Any, capture: Any, *, kernel_pid: Optional[int] = None,
                 control_fd: Optional[int] = None, ready_fd: Optional[int] = None,
                 clock: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time,
                 pause: Callable[[float], None] = time.sleep,
                 mono_ns: Callable[[], int] = time.monotonic_ns) -> None:
        self._s, self._backend, self._capture = s, backend, capture
        self._kernel_pid, self._control_fd, self._ready_fd = kernel_pid, control_fd, ready_fd
        self._clock, self._wall, self._pause, self._mono_ns = clock, wall, pause, mono_ns
        self._readings = Readings(s, backend, root=kernel_pid)
        self._started = clock()
        self._cadence = Cadence(s, self._started)
        self._signals = Signals()
        self._said = b""
        self.samples = 0
        self._publisher: Optional[Publisher] = None
        swapping = parse_swapping(s.state.get("swapping"))
        self._swapping = SwapWatch(swapping) if swapping else None

    def run(self) -> str:
        """Record until the kernel stops or exits; how it ended."""
        self._write({"kind": "session_start", "observer_pid": os.getpid(), "kernel_pid": self._kernel_pid,
                     "backend": self._backend.NAME, "python": sys.version.split()[0],
                     "settings": self._s.as_dict()})
        self._publisher = self._writer()
        # From the first sample on, a stop (SIGTERM) ends the session with a final sample: the
        # launcher may stop it the moment it is announced ready.
        try:
            self._sample("first")
            self._announce()
            ended = self._follow()
        except Stopped:
            self._sample("final")
            ended = "stopped"
        survivors = self._postmortem() if ended == "crashed" else []
        self._write({"kind": "session_end", "ended": ended, "samples": self.samples,
                     "survivors": survivors, "faults": dict(self._readings.faults.counts)})
        return ended

    def _write(self, row: Row) -> None:
        self._capture.write({"schema": SCHEMA, "t": round(self._wall(), 3), "mono_ns": self._mono_ns(), **row})

    def _sample(self, why: str) -> List[Row]:
        """One sample row; the JARVIS processes it found (the sampler aside)."""
        now = self._clock()
        row, faults, self._signals = self._readings.sample(now)
        alarms = self._alarms(row, now)                          # first: the verdict says what it asks
        for found in [*faults, *self._publish(row), *alarms]:
            self._write(found)
        self.samples += 1
        self._write({"kind": "sample", "seq": self.samples, "since_s": round(now - self._started, 3),
                     "why": why, **row})
        return [proc for proc in row.get("procs") or () if proc["pid"] != os.getpid()]

    def _writer(self) -> Optional[Publisher]:
        """The verdict's publisher, when the settings name a place for it and
        this backend can say which boot it is in (else a fault row: readers
        then find no verdict, and take the stale posture)."""
        if not (self._s.state and self._s.state_path):
            return None
        try:
            return Publisher(parse_state(self._s.state, self._s.calm_interval_s), self._s.state_path,
                             self._backend.boot_session())
        except Exception as exc:  # noqa: BLE001 -- recorded; the recording goes on without a verdict
            self._write(self._readings.faults.failed("verdict", exc) or {"kind": "fault", "reading": "verdict"})
            return None

    def _publish(self, row: Row) -> List[Row]:
        """Publish this sample's verdict; a fault row if that failed."""
        if self._publisher is None or "system" not in row:
            return []
        try:
            self._publisher.offer(row["system"], now_ns(), self._swapping.directives() if self._swapping else ())
            return []
        except Exception as exc:  # noqa: BLE001 -- one failed publish leaves the old verdict to expire
            return [found for found in (self._readings.faults.failed("verdict", exc),) if found]

    def _alarms(self, row: Row, now: float) -> List[Row]:
        """The swapping alarm's row when it turned on or off."""
        changed = self._swapping.observe(row["system"], now) if self._swapping and "system" in row else None
        return [changed] if changed else []

    def _announce(self) -> None:
        fd, self._ready_fd = self._ready_fd, None
        if fd is None:
            return
        try:
            os.write(fd, READY)
        except OSError:
            pass                                 # the launcher stopped waiting; it ends us
        finally:
            os.close(fd)

    def _schedule(self) -> Tuple[float, str]:
        now = self._clock()
        interval, why = self._cadence.next(now, self._signals)
        return now + interval, why

    def _follow(self) -> str:
        watch = self._backend.Watch(self._kernel_pid, self._control_fd)
        try:
            due, why = self._schedule()
            while True:
                events = watch.wait(max(0.0, due - self._clock()))
                if "readable" in events and self._told_to_stop(watch):
                    self._sample("final")
                    return "stopped"
                if "exit" in events:
                    return "crashed"
                if self._clock() >= due:
                    self._sample(why)
                    due, why = self._schedule()
        finally:
            watch.close()

    def _told_to_stop(self, watch: Any) -> bool:
        """Read the control pipe: each boot-stage MARK becomes a ``marker`` row;
        True once STOP has arrived. At its end (the kernel is gone or going)
        it is closed, and the exit decides. A backend whose watch reads the
        pipe itself (Windows: nothing there waits on a pipe) offers ``read``."""
        read = getattr(watch, "read", None) or (lambda size: os.read(self._control_fd, size))
        data = read(4096) if self._control_fd is not None else b""
        if not data and self._control_fd is not None:
            os.close(self._control_fd)
            self._control_fd = None
        lines, self._said = split_lines(self._said + data)
        stop = False
        for line in lines:
            found = parse_mark(line)
            if found is not None:
                self._write({"kind": "marker", "stage": found[0], "at_mono_ns": found[1]})
            stop = stop or line + b"\n" == STOP
        return stop

    def _postmortem(self) -> List[Dict[str, Any]]:
        deadline = self._clock() + self._s.postmortem_tail_s
        left: List[Row] = []
        try:
            while True:
                left = self._sample("postmortem")
                remaining = deadline - self._clock()
                if remaining <= 0:
                    break
                self._pause(min(self._s.burst_interval_s, remaining))
        except Stopped:
            pass
        return [{"pid": proc["pid"], "role": proc["role"], "footprint_mb": proc["footprint_mb"]} for proc in left]

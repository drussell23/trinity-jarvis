"""guide -- the second terminal: what to say and when, the phases, and each process's compressed memory.

It runs outside JARVIS on purpose: nothing it does is on the measured loop. macOS gives a process's
compressed memory only to a privileged reader; ``top`` is one, so once every ``compressed.every_s`` it
is asked for one reading (the observer itself starts no process, ever).
"""
from __future__ import annotations

import re
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional

from backend.core.measured_run import positive, section
from scripts.benchmarks.sight.settings import Refused

from . import runs

_UNIT = {"B": 1 / 1048576, "K": 1 / 1024, "M": 1.0, "G": 1024.0}
_LINE = re.compile(r"\s*(\d+)\S*\s+(\d+)([BKMG])\S*\s+(\d+)([BKMG])\S*\s+(.+?)\s*$")


def phases(profile: str) -> List[Dict[str, Any]]:
    found = section("profiles").get(profile)
    if not isinstance(found, list) or not found:
        raise Refused(f"measured_run.profiles.{profile} is not declared in the policy file")
    return [{"phase": str(p["phase"]), "seconds": positive(p, "seconds")["seconds"], "say": list(p.get("say") or ())}
            for p in found]


def parse_top(text: str) -> List[Dict[str, Any]]:
    """``top -stats pid,mem,cmprs,command`` as rows (MB); a line of another shape is not one."""
    found = [m.groups() for m in map(_LINE.match, text.splitlines()) if m]
    return [{"pid": int(pid), "mem_mb": round(int(mem) * _UNIT[a], 1), "compressed_mb": round(int(cmp) * _UNIT[b], 1),
             "command": name} for pid, mem, a, cmp, b, name in found]


def compressed(policy: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """The largest processes with their compressed memory; [] when ``top`` will not say."""
    bounds = positive(policy, "top", "timeout_s")
    argv = ["/usr/bin/top", "-l", "1", "-n", str(int(bounds["top"])), "-o", "mem", "-stats", "pid,mem,cmprs,command"]
    try:
        return parse_top(subprocess.run(argv, capture_output=True, text=True, timeout=bounds["timeout_s"]).stdout)
    except (OSError, subprocess.SubprocessError):
        return []


class Guide:
    """Walks *run* through its phases. *alive* and *booted* are asked, never assumed."""

    def __init__(self, run: Path, *, alive: Callable[[], bool], booted: Callable[[], bool],
                 say: Callable[[str], None] = print, clock: Callable[[], float] = time.monotonic,
                 rest: Callable[[float], None] = time.sleep) -> None:
        self.run, self._alive, self._booted, self._say = run, alive, booted, say
        self._clock, self._rest = clock, rest
        self._policy = section("compressed")
        self._every = positive(self._policy, "every_s")["every_s"]
        self._top_due = 0.0

    def _read(self) -> None:
        runs.add(self.run, "compressed", {"t": time.time(), "mono": time.monotonic(), "top": compressed(self._policy)})

    def _look(self) -> None:
        if self._clock() >= self._top_due:
            self._top_due = self._clock() + self._every
            self._read()

    def _phase(self, phase: Mapping[str, Any]) -> bool:
        """One phase to its end. False: JARVIS is gone."""
        began, lines = self._clock(), list(phase["say"])
        gap = phase["seconds"] / max(1, len(lines))
        runs.add(self.run, "phases", {"phase": phase["phase"], "t": time.time(), "mono": time.monotonic()})
        self._say(f"\n== {phase['phase']} ({phase['seconds']:.0f} s)" + ("" if lines else ": nothing to do, just wait"))
        while (spent := self._clock() - began) < phase["seconds"]:
            if lines and spent >= gap * (len(phase["say"]) - len(lines)):
                self._say(f"   NOW: {lines.pop(0)}")
            if phase["phase"] == "boot" and self._booted():
                break
            if not self._alive():
                return False
            self._look()
            self._rest(1.0)
        return True

    def walk(self, plan: List[Dict[str, Any]]) -> bool:
        """Every phase in order. However it ends -- the plan is over, JARVIS is gone, the operator
        stopped it -- a last reading of compressed memory and the end are written: a run cut short
        keeps what it recorded."""
        whole = False
        try:
            whole = all(self._phase(phase) for phase in plan)
        finally:
            self._read()
            runs.add(self.run, "phases", {"phase": "end", "t": time.time(), "mono": time.monotonic(), "whole": whole})
        return whole


class Alive:
    """Is JARVIS alive -- running AND working? Its process exists, and its
    event loop ticked within ``heartbeat.stale_s`` (the loop's own heartbeat,
    ``backend/core/loop_heartbeat``). A process that exists with a loop that
    stopped is not alive: the guide went on calling out phases to a kernel
    that had hung in its shutdown (2026-12-27). Before the loop's first tick
    (the kernel is still starting) the process alone answers. ``why`` says
    what was found the last time the answer was no."""

    def __init__(self, run: Path, exists: Callable[[], bool], *, process: str = "kernel",
                 clock: Callable[[], float] = time.monotonic) -> None:
        from backend.core import loop_heartbeat

        self._exists, self._clock, self.why = exists, clock, ""
        self._beat = loop_heartbeat.path_for(run, process)
        self._age = loop_heartbeat.age_s
        self._stale = positive(section("heartbeat"), "stale_s")["stale_s"]

    def __call__(self) -> bool:
        if not self._exists():
            self.why = "its process is gone"
            return False
        age = self._age(self._beat, self._clock)
        if age is not None and age > self._stale:
            self.why = (f"its process exists but its event loop has not run for {age:.0f} s "
                        f"(over heartbeat.stale_s = {self._stale:.0f} s)")
            return False
        return True


def booted(capture: Callable[[], Optional[Path]]) -> Callable[[], bool]:
    """Has the kernel marked ``complete`` in its capture? Reads only what was added since it was last asked."""
    at: Dict[str, int] = {}

    def ask() -> bool:
        path = capture()
        if path is None:
            return False
        with open(path, "rb") as file:
            file.seek(at.get(str(path), 0))
            new = file.read()
        whole = new[:new.rfind(b"\n") + 1]
        at[str(path)] = at.get(str(path), 0) + len(whole)
        return any(b'"marker"' in line and b'"complete"' in line for line in whole.splitlines())
    return ask

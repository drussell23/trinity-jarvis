"""Shared pieces for the memory observer's tests.

Every process these tests start, signal or kill is one they made
themselves (a Python sleeper); nothing else on the machine is touched.
Captures and locks go to the test's own folder."""
from __future__ import annotations

import dataclasses
import os
import stat
import subprocess
import sys
import time
from typing import Any, Dict, Iterator, List, Optional, Set

import pytest

from backend.core import policy_file
from backend.core.process_identity import pid_alive
from backend.core.sovereign_observer import launch
from backend.core.sovereign_observer.settings import Settings, parse

MARK = "sovereign_observer_test_kernel"


def policy_settings(tmp: Any, **changes: Any) -> Settings:
    """The real policy's settings, with this test's folders and *changes*."""
    s = parse(policy_file.section("memory_sovereign")["observer"],
              out_dir=str(tmp), lock_path=str(tmp / "observer.lock"),
              pause_files={"stall": str(tmp / "loop-stalls.jsonl"), "collection": str(tmp / "gc-pauses.jsonl")})
    return dataclasses.replace(s, **changes)


def quick(tmp: Any, **changes: Any) -> Settings:
    """Settings for a quick test: short cadence, a short tail, a test role."""
    base = dict(boot_burst_window_s=0.3, burst_interval_s=0.05, calm_interval_s=0.2, spike_hold_s=0.1,
                postmortem_tail_s=0.6, observer_ready_timeout_ms=5000.0, stop_wait_ms=5000.0,
                roles={"kernel": MARK}, readings=("procs", "system", "power", "libs", "context"))
    base.update(changes)
    return policy_settings(tmp, **base)


def sleeper(seconds: float = 60.0, *extra: str) -> "subprocess.Popen[bytes]":
    """A harmless process of the test's own: it sleeps."""
    return subprocess.Popen([sys.executable, "-c", f"import time; time.sleep({seconds})", *extra])


#: Whether a file's mode says who may read it. Windows keeps an access list instead; a file there
#: takes its folder's, and ``st_mode`` always reads 0666 (0777 for a folder).
MODES = os.name == "posix"


def private(path: Any, mode: int = 0o600) -> bool:
    """*path* is its owner's alone, where a mode can say so."""
    return not MODES or stat.S_IMODE(os.stat(path).st_mode) == mode


def gone(pid: int) -> bool:
    # Never os.kill(pid, 0): on Windows signal 0 is Ctrl+C, sent to the whole console.
    return not pid_alive(pid)


def wait_gone(pid: int, budget_s: float) -> bool:
    """Has *pid* exited within *budget_s*? (Its exit is the evidence asked for.)"""
    deadline = time.monotonic() + budget_s
    while time.monotonic() < deadline:
        if gone(pid):
            return True
        time.sleep(0.01)
    return gone(pid)


@pytest.fixture
def no_launch_state() -> Iterator[None]:
    """Each test starts with no observer recorded, and leaves none running."""
    launch._running.clear()
    yield
    proc = launch._running.get("proc")
    launch._running.clear()
    if proc is not None and proc.poll() is None:
        proc.kill()
        proc.wait()


class FakeUsage:
    def __init__(self, footprint: int = 0, **rest: Any) -> None:
        self.footprint = footprint
        self.resident = rest.get("resident", footprint)
        self.lifetime_max = rest.get("lifetime_max", footprint)
        self.cpu_ns = rest.get("cpu_ns", 0.0)
        self.pageins = rest.get("pageins", 0)
        self.wakeups = rest.get("wakeups", 0)
        self.read_bytes = rest.get("read_bytes", 0)
        self.written_bytes = rest.get("written_bytes", 0)


class FakeInfo:
    def __init__(self, pid: int, ppid: int, started_us: int, comm: str = "x") -> None:
        self.pid, self.ppid, self.started_us, self.comm = pid, ppid, started_us, comm


class FakeBackend:
    """A backend whose processes and readings the test sets."""
    NAME = "fake"

    def __init__(self) -> None:
        self.procs: Dict[int, Dict[str, Any]] = {}
        self.calls: Dict[str, int] = {}
        self.failing: Set[str] = set()
        self.memory_row: Dict[str, Any] = {"pressure_level": 1, "counters": {"pageins": 0, "pageouts": 0,
                                                                            "swapins": 0, "swapouts": 0}}
        self.watch: Optional[Any] = None
        self.touched: Set[int] = set()                 # every pid a per-process call named

    def add(self, pid: int, ppid: int, args: List[str], footprint_mb: float = 1.0, started: int = 0,
            exe: str = "") -> None:
        self.procs[pid] = {"info": FakeInfo(pid, ppid, started or pid), "args": args, "exe": exe,
                           "usage": FakeUsage(int(footprint_mb * 1024 * 1024))}

    def _count(self, name: str) -> None:
        self.calls[name] = self.calls.get(name, 0) + 1
        if name in self.failing:
            raise OSError(f"{name} failed")

    def all_pids(self) -> List[int]:
        self._count("all_pids")
        return list(self.procs) + [os.getpid()]

    def child_pids(self, pid: int) -> List[int]:
        self._count("child_pids")
        self.touched.add(pid)
        return [child for child, found in self.procs.items() if found["info"].ppid == pid]

    def info(self, pid: int) -> Optional[FakeInfo]:
        self._count("info")
        self.touched.add(pid)
        if pid == os.getpid():
            return FakeInfo(pid, os.getppid(), 1, "python")
        return self.procs[pid]["info"] if pid in self.procs else None

    def argv(self, pid: int) -> Optional[List[str]]:
        self.touched.add(pid)
        return self.procs[pid]["args"] if pid in self.procs else ["python", "observer"]

    def exe_path(self, pid: int) -> str:
        self._count("exe_path")
        self.touched.add(pid)
        return self.procs[pid]["exe"] if pid in self.procs else ""

    def usage(self, pid: int) -> Optional[FakeUsage]:
        self._count("usage")
        self.touched.add(pid)
        if pid == os.getpid():
            return FakeUsage(10 * 1024 * 1024)
        return self.procs[pid]["usage"] if pid in self.procs else None

    def threads(self, pid: int) -> Optional[List[Any]]:
        """The threads the test gave *pid* (``thread_rows``); none unless it did."""
        self._count("threads")
        self.touched.add(pid)
        if pid != os.getpid() and pid not in self.procs:
            return None
        return list(getattr(self, "thread_rows", {}).get(pid, ()))

    def memory(self) -> Dict[str, Any]:
        self._count("memory")
        return {**self.memory_row, "counters": dict(self.memory_row["counters"])}

    def power(self) -> Dict[str, Any]:
        self._count("power")
        return {"low_power": False, "thermal_state": 0}

    def mapped_files(self, pid: int, max_regions: int) -> Optional[Set[str]]:
        self._count("mapped_files")
        self.touched.add(pid)
        return {"/x/numpy/core.so", "/x/libsomething.dylib"} if pid in self.procs else None

    def Watch(self, kernel_pid: Optional[int], control_fd: Optional[int]) -> Any:  # noqa: N802 -- the backend's name
        assert self.watch is not None, "the test gives the watch"
        self.watch.opened(kernel_pid, control_fd)
        return self.watch

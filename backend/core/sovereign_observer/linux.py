"""linux -- the observer's Linux backend.

Every reading is a read of the kernel's own files (``/proc``, ``/sys``) or
one system call (``pidfd_open``), never a child process: the same rule as
``darwin``. Field names and units are the kernel's ABI (proc(5)), not
settings.

The interface is ``darwin``'s (``platform_backend``): ``all_pids``,
``child_pids``, ``info``, ``argv``, ``exe_path``, ``usage``, ``threads``,
``memory``, ``power``, ``mapped_files``, ``cpu_ticks``, ``boot_session``,
``Watch``. There is no ``gpu_memory``: Linux has no driver-neutral count of
the memory a GPU holds, so the verdict says ``null`` rather than a guess.

What differs from macOS, and why:

* **footprint** is ``RssAnon + VmSwap`` (``/proc/<pid>/status``): the memory
  only this process can give back, resident or swapped. macOS's
  ``phys_footprint`` counts the same pages (anonymous, plus compressed).
* **pressure_level** is ``None``: Linux has no kernel level like macOS's
  1/2/4. Its stall measure (PSI, ``/proc/pressure/memory``) is reported as
  it is (``psi_some_avg10``, ``psi_full_avg10``), never mapped onto levels
  this module would have to invent.
* **wakeups** are the process's context switches (voluntary and not): the
  nearest count Linux keeps per process.
"""
from __future__ import annotations

import os
import select
from pathlib import Path
from typing import Any, Dict, List, NamedTuple, Optional, Set

NAME = "linux"

#: The kernel's process and system files: a module setting so tests can point it at a tree.
PROC = Path("/proc")
SYS = Path("/sys")
_MB = 1024 * 1024
#: /proc/<pid>/stat, after the ``(comm)`` field: 0-based positions of what is read.
_PPID, _MAJFLT, _UTIME, _STIME, _STARTTIME = 1, 9, 11, 12, 19
_CPU_STATES = ("user", "nice", "system", "idle", "iowait", "irq", "softirq", "steal")

_cache: Dict[str, Any] = {}


class Info(NamedTuple):
    pid: int
    ppid: int
    started_us: int
    comm: str


class Usage(NamedTuple):
    footprint: int
    resident: int
    lifetime_max: int
    cpu_ns: float
    pageins: int
    wakeups: int
    read_bytes: int
    written_bytes: int


class Thread(NamedTuple):
    handle: int             # the thread's id: the same for as long as the thread lives
    cpu_ns: int             # user + system, in nanoseconds
    name: str               # what the thread called itself (prctl PR_SET_NAME); "" when unreadable


def _read(path: Path) -> Optional[str]:
    """*path*'s text; None when it cannot be read (gone, or not ours)."""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _tick_ns() -> float:
    """Nanoseconds per clock tick (``SC_CLK_TCK``): the unit of /proc CPU times."""
    if "tick_ns" not in _cache:
        _cache["tick_ns"] = 1e9 / os.sysconf("SC_CLK_TCK")
    return _cache["tick_ns"]


def parse_stat(text: str) -> Optional[List[str]]:
    """The fields of a ``stat`` line after ``(comm)``, and comm first: the
    name may hold spaces and parentheses, so it ends at the LAST ``)``."""
    open_at, close_at = text.find("("), text.rfind(")")
    if open_at < 0 or close_at < open_at:
        return None
    return [text[open_at + 1:close_at], *text[close_at + 1:].split()]


def parse_fields(text: str) -> Dict[str, int]:
    """``Name: value [kB]`` lines (status, meminfo, io, vmstat) as integers
    in the file's own unit; a ``kB`` value as bytes."""
    out: Dict[str, int] = {}
    for line in text.splitlines():
        name, _, rest = line.replace(":", " ", 1).partition(" ")
        words = rest.split()
        if name and words and words[0].isdigit():
            out[name] = int(words[0]) * (1024 if words[1:2] == ["kB"] else 1)
    return out


def _boot_epoch_s() -> int:
    """When the machine booted, in seconds since the epoch (``btime``)."""
    if "btime" not in _cache:
        text = _read(PROC / "stat") or ""
        _cache["btime"] = next((int(line.split()[1]) for line in text.splitlines() if line.startswith("btime ")), 0)
    return _cache["btime"]


def all_pids() -> List[int]:
    """Every process's id: the numbered folders of /proc."""
    return sorted(int(name) for name in os.listdir(PROC) if name.isdigit())


def child_pids(pid: int) -> List[int]:
    """The ids of *pid*'s children, from each of its threads' ``children``
    file; where the kernel keeps none, from every process's parent."""
    task = PROC / str(pid) / "task"
    try:
        tids = os.listdir(task)
    except OSError:
        return []
    found: Set[int] = set()
    for tid in tids:
        text = _read(task / tid / "children")
        if text is None:
            return [other for other in all_pids() if (got := info(other)) is not None and got.ppid == pid]
        found.update(int(word) for word in text.split())
    return sorted(found)


def info(pid: int) -> Optional[Info]:
    """Parent, start time and short name; None for a process that is gone."""
    fields = parse_stat(_read(PROC / str(pid) / "stat") or "")
    if fields is None or len(fields) <= _STARTTIME + 1:
        return None
    rest = fields[1:]
    started_us = _boot_epoch_s() * 1_000_000 + int(int(rest[_STARTTIME]) * _tick_ns() / 1000)
    return Info(pid, int(rest[_PPID]), started_us, fields[0])


def argv(pid: int) -> Optional[List[str]]:
    """The process's arguments; None when unreadable (gone, or a kernel thread)."""
    raw = _read(PROC / str(pid) / "cmdline")
    if not raw:
        return None
    return [part for part in raw.split("\0") if part]


def exe_path(pid: int) -> str:
    try:
        return os.readlink(PROC / str(pid) / "exe")
    except OSError:
        return ""


def usage(pid: int) -> Optional[Usage]:
    """Footprint, resident size, CPU, page-ins, context switches and disk;
    None when the process is gone or not ours (its ``io`` is unreadable)."""
    base = PROC / str(pid)
    stat, status, io = parse_stat(_read(base / "stat") or ""), _read(base / "status"), _read(base / "io")
    if stat is None or status is None or io is None or len(stat) <= _STIME + 1:
        return None
    rest, mem, disk = stat[1:], parse_fields(status), parse_fields(io)
    return Usage(footprint=mem.get("RssAnon", 0) + mem.get("VmSwap", 0), resident=mem.get("VmRSS", 0),
                 lifetime_max=mem.get("VmHWM", 0), cpu_ns=(int(rest[_UTIME]) + int(rest[_STIME])) * _tick_ns(),
                 pageins=int(rest[_MAJFLT]),
                 wakeups=mem.get("voluntary_ctxt_switches", 0) + mem.get("nonvoluntary_ctxt_switches", 0),
                 read_bytes=disk.get("read_bytes", 0), written_bytes=disk.get("write_bytes", 0))


def threads(pid: int) -> Optional[List[Thread]]:
    """Each thread of *pid*: its id, the CPU time it has used and its name.
    None for a process that is gone; a thread that ended meanwhile is left out."""
    task = PROC / str(pid) / "task"
    try:
        tids = sorted(int(t) for t in os.listdir(task) if t.isdigit())
    except OSError:
        return None
    found: List[Thread] = []
    for tid in tids:
        fields = parse_stat(_read(task / str(tid) / "stat") or "")
        if fields is None or len(fields) <= _STIME + 1:
            continue
        rest = fields[1:]
        found.append(Thread(tid, int((int(rest[_UTIME]) + int(rest[_STIME])) * _tick_ns()), fields[0]))
    return found


def _psi() -> Dict[str, Optional[float]]:
    """The share of the last 10 s some / all tasks stalled on memory (PSI);
    None where the kernel does not keep it."""
    out: Dict[str, Optional[float]] = {"psi_some_avg10": None, "psi_full_avg10": None}
    for line in (_read(PROC / "pressure" / "memory") or "").splitlines():
        kind, *pairs = line.split()
        values = dict(pair.split("=", 1) for pair in pairs if "=" in pair)
        if kind in ("some", "full") and "avg10" in values:
            out[f"psi_{kind}_avg10"] = float(values["avg10"])
    return out


def memory() -> Dict[str, Any]:
    """The machine's memory: sizes in MB, the kernel's available estimate,
    its stall measure and cumulative paging counters. ``compressor_mb`` is what
    zswap's compressed pool takes; None where the kernel keeps no such line."""
    info_ = parse_fields(_read(PROC / "meminfo") or "")
    vm = parse_fields(_read(PROC / "vmstat") or "")
    if "MemTotal" not in info_:
        raise OSError("/proc/meminfo has no MemTotal")
    mb = {name: round(info_.get(field, 0) / _MB, 1) for name, field in (
        ("free", "MemFree"), ("active", "Active"), ("inactive", "Inactive"), ("available", "MemAvailable"),
        ("cached", "Cached"), ("total", "MemTotal"), ("swap_total", "SwapTotal"))}
    swap_used = round((info_.get("SwapTotal", 0) - info_.get("SwapFree", 0)) / _MB, 1)
    return {**{f"{name}_mb": value for name, value in mb.items()}, "swap_used_mb": swap_used,
            "compressor_mb": round(info_["Zswap"] / _MB, 1) if "Zswap" in info_ else None,
            "pressure_level": None, "free_pct": int(100 * info_.get("MemAvailable", 0) / info_["MemTotal"]),
            **_psi(),
            "counters": {"pageins": vm.get("pgmajfault", 0), "pageouts": vm.get("pgpgout", 0),
                         "swapins": vm.get("pswpin", 0), "swapouts": vm.get("pswpout", 0)}}


def cpu_ticks() -> Dict[str, int]:
    """The whole machine's cumulative CPU ticks per state (``/proc/stat``'s
    ``cpu`` line); ``idle`` includes waiting on I/O, as macOS's does."""
    line = next((l for l in (_read(PROC / "stat") or "").splitlines() if l.startswith("cpu ")), "")
    ticks: Dict[str, int] = {state: int(word) for state, word in zip(_CPU_STATES, line.split()[1:])}
    if "idle" not in ticks:
        raise OSError("/proc/stat has no cpu line")
    ticks["idle"] += ticks.pop("iowait", 0)
    return ticks


def boot_session() -> str:
    """This boot's id (``/proc/sys/kernel/random/boot_id``): a new one at every boot."""
    return (_read(PROC / "sys" / "kernel" / "random" / "boot_id") or "").strip()


def power() -> Dict[str, Any]:
    """Whether the platform runs its low-power profile (ACPI ``platform_profile``);
    no thermal state is kept in a form that matches macOS's, so it is None."""
    profile = (_read(SYS / "firmware" / "acpi" / "platform_profile") or "").strip()
    return {"low_power": (profile == "low-power") if profile else None, "thermal_state": None}


def mapped_files(pid: int, max_regions: int) -> Optional[Set[str]]:
    """The files mapped into *pid* (libraries, model weights), from its
    ``maps``; None when it cannot be read. At most *max_regions* regions."""
    text = _read(PROC / str(pid) / "maps")
    if text is None:
        return None
    found: Set[str] = set()
    for line in text.splitlines()[:max_regions]:
        parts = line.split(None, 5)
        if len(parts) == 6 and parts[5].startswith("/"):
            found.add(parts[5].removesuffix(" (deleted)"))
    return found


class Watch:
    """Wakes for the kernel's exit (a ``pidfd``, readable when the process
    ends) and for the control pipe, through one ``poll``: no polling of
    either on a timer."""

    def __init__(self, kernel_pid: Optional[int], control_fd: Optional[int]) -> None:
        self._poll = select.poll()
        self._pidfd: Optional[int] = None
        self._control = control_fd
        self._gone = False
        if control_fd is not None:
            self._poll.register(control_fd, select.POLLIN)
        if kernel_pid is not None:
            try:
                pidfd: int = os.pidfd_open(kernel_pid)  # pyright: ignore[reportAttributeAccessIssue] -- Linux only
                self._pidfd = pidfd
                self._poll.register(pidfd, select.POLLIN)
            except ProcessLookupError:
                self._gone = True                   # already gone when we looked

    def wait(self, timeout_s: float) -> Set[str]:
        """What happened within *timeout_s*: ``exit``, ``readable``, or nothing."""
        if self._gone:
            self._gone = False
            return {"exit"}
        events = self._poll.poll(max(0.0, timeout_s) * 1000)
        for fd, mask in events:
            if mask & select.POLLNVAL:                  # closed by its reader at the pipe's end
                self._poll.unregister(fd)
        return {"exit" if fd == self._pidfd else "readable" for fd, mask in events if not mask & select.POLLNVAL}

    def close(self) -> None:
        if self._pidfd is not None:
            os.close(self._pidfd)
            self._pidfd = None

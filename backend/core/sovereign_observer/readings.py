"""readings -- what one sample holds, read through the OS backend.

``procs`` (every JARVIS process: footprint, resident size, lifetime peak,
CPU, page-ins, wake-ups, disk) runs at every sample and first. ``system``
(the machine's memory, swap, pressure, paging rates, load, free disk) and
``power`` (Low Power Mode, thermal state) run at every sample too; ``libs``
(the heavy library families each JARVIS process has mapped) and ``context``
(the largest other apps, by footprint) run every ``libs_interval_s`` /
``context_interval_s``; ``threads`` (the threads of each JARVIS process that
used at least ``thread_report_min_ms`` of CPU per second since the last such
reading, the ``thread_top`` busiest, by name) runs every
``threads_interval_s``; ``pauses`` (the freezes and long garbage collections those processes
wrote down since the last sample) runs at every sample. The profile picks which run at all
(``profiles``): a consumer build finds JARVIS's processes by asking only for
the kernel's descendants (``discovery: tree``) and never names, describes or
reads another process.

A reading that fails is recorded as a ``fault`` row (its first failure, then
at each doubling of its count) and the sample goes on without it.
"""
from __future__ import annotations

import os
import re
import shutil
from collections import defaultdict
from typing import Any, Callable, Dict, List, Optional, Tuple

from .cadence import Signals
from .pauses import Pauses
from .processes import SAMPLER, Rates, Roles, Table
from .settings import READINGS, Settings

Row = Dict[str, Any]
_MB = 1024 * 1024
_GB = 1024 * _MB
#: Readings that run on their own interval (the setting naming it).
_SLOW = {"libs": "libs_interval_s", "context": "context_interval_s", "threads": "threads_interval_s"}
_APP_BUNDLE = re.compile(r"/([^/]+)\.app/")


def _mb(size: float) -> float:
    return round(size / _MB, 1)


def app_name(path: str) -> str:
    """The app a process belongs to: its bundle, else its executable."""
    found = _APP_BUNDLE.search(path)
    return found.group(1) if found else (os.path.basename(path) or "?")


class Faults:
    def __init__(self) -> None:
        self.counts: Dict[str, int] = {}

    def failed(self, name: str, exc: BaseException) -> Optional[Row]:
        count = self.counts[name] = self.counts.get(name, 0) + 1
        if count & (count - 1):
            return None
        return {"kind": "fault", "reading": name, "count": count, "error": f"{type(exc).__name__}: {exc}"}


class Readings:
    def __init__(self, s: Settings, backend: Any, root: Optional[int] = None) -> None:
        self._s, self._backend = s, backend
        self.table, self.roles, self.rates = Table(backend, s.discovery, root), Roles(s.roles), Rates()
        self.thread_rates = Rates()
        self._families = [(name, re.compile(text)) for name, text in s.library_families.items()]
        self._due = {name: 0.0 for name in _SLOW}
        self.jarvis: Dict[int, str] = {}
        self.faults = Faults()
        self._pauses_of, self._named = Pauses(s.pause_files), {}  # type: Pauses, Dict[int, str]

    def sample(self, now: float) -> Tuple[Row, List[Row], Signals]:
        """(this sample's readings, fault rows, the cadence's signals)."""
        row: Row = {}
        faults: List[Row] = []
        for name in (name for name in READINGS if name in self._s.readings):
            if now < self._due.get(name, now):
                continue
            reader: Callable[[float], Any] = getattr(self, f"_{name}")
            try:
                row[name] = reader(now)
            except Exception as exc:  # noqa: BLE001 -- one reading's fault never ends the recording
                faults += [found for found in (self.faults.failed(name, exc),) if found]
            if name in _SLOW:
                self._due[name] = now + getattr(self._s, _SLOW[name])
        return row, faults, self._signals(row, now)

    def _signals(self, row: Row, now: float) -> Signals:
        system = row.get("system") or {}
        growth = None
        if "procs" in row:
            total = sum(proc["footprint_mb"] for proc in row["procs"] if proc["role"] != SAMPLER)
            growth = self.rates.of("jarvis", now, {"footprint_mb": total})["footprint_mb_per_s"]
        return Signals(system.get("pageins_per_s"), growth, system.get("pressure_level"))

    def _procs(self, now: float) -> List[Row]:
        table = self.table.refresh(self.jarvis)
        roles = self.roles.assign(table, self.table.added, os.getpid())
        rows = [found for pid, role in sorted(roles.items()) if (found := self._proc(pid, role, now))]
        self.jarvis = {proc["pid"]: proc["role"] for proc in rows}
        self.rates.keep([*self.jarvis, "system", "system_cpu", "jarvis"])
        return rows

    def _proc(self, pid: int, role: str, now: float) -> Optional[Row]:
        used = self._backend.usage(pid)
        if used is None:
            return None
        counters = {"cpu_ms": used.cpu_ns / 1e6, "pageins": used.pageins, "wakeups": used.wakeups,
                    "read_mb": used.read_bytes / _MB, "written_mb": used.written_bytes / _MB}
        return {"pid": pid, "role": role, "footprint_mb": _mb(used.footprint),
                "resident_mb": _mb(used.resident), "peak_footprint_mb": _mb(used.lifetime_max),
                **self.rates.of(pid, now, counters)}

    def _system(self, now: float) -> Row:
        found = dict(self._backend.memory())
        found.update(self.rates.of("system", now, found.pop("counters")))
        found["cpu_pct"] = self._cpu_pct(now)
        load = getattr(os, "getloadavg", None)            # Windows keeps no load average
        found["load"] = round(load()[0], 2) if load is not None else None
        found["disk_free_gb"] = round(shutil.disk_usage(self._s.out_dir or os.curdir).free / _GB, 1)
        gpu = getattr(self._backend, "gpu_memory", None)
        if gpu is not None:
            found.update(gpu())
        return found

    def _cpu_pct(self, now: float) -> Optional[float]:
        """The machine's CPU use since the last sample, 0-100 (all cores together);
        None on the first sample, or where the backend cannot count ticks."""
        ticks = getattr(self._backend, "cpu_ticks", None)
        if ticks is None:
            return None
        rates = self.rates.of("system_cpu", now, ticks())
        if None in rates.values():
            return None
        total = sum(rates.values())
        return round(100.0 * (total - rates["idle_per_s"]) / total, 1) if total > 0 else None

    def _power(self, now: float) -> Row:
        return dict(self._backend.power())

    def _libs(self, now: float) -> List[Row]:
        rows = []
        for pid, role in sorted(self.jarvis.items()):
            files = self._backend.mapped_files(pid, self._s.libs_max_regions)
            if files is None:
                continue
            families = [name for name, pattern in self._families if any(pattern.search(f) for f in files)]
            rows.append({"pid": pid, "role": role, "families": families, "mapped_files": len(files)})
        return rows

    def _threads(self, now: float) -> List[Row]:
        """The busiest threads of JARVIS's own processes since the last such
        reading: only JARVIS's (never another app's), only those at or above
        the policy's floor, the busiest first. A thread seen for the first
        time has no rate yet and is not reported."""
        rows: List[Row] = []
        seen: List[Tuple[int, int]] = []
        for pid, role in sorted(self.jarvis.items()):
            for thread in self._backend.threads(pid) or ():
                seen.append((pid, thread.handle))
                rate = self.thread_rates.of(seen[-1], now, {"cpu_ms": thread.cpu_ns / 1e6})["cpu_ms_per_s"]
                if rate is not None and rate >= self._s.thread_report_min_ms:
                    rows.append({"pid": pid, "role": role, "thread": thread.name or "(unnamed)",
                                 "cpu_ms_per_s": round(rate, 1)})
        self.thread_rates.keep(seen)
        rows.sort(key=lambda row: (-row["cpu_ms_per_s"], row["role"], row["thread"]))
        return rows[:self._s.thread_top]

    def _pauses(self, now: float) -> List[Row]:
        """A process that has ended keeps its name: its last freeze is read after it is gone."""
        self._named.update(self.jarvis)
        return self._pauses_of.read(self._named)

    def _context(self, now: float) -> List[Row]:
        apps: Dict[str, float] = defaultdict(float)
        for pid in list(self.table.known):
            used = None if pid in self.jarvis else self._backend.usage(pid)
            if used is not None:
                apps[app_name(self._backend.exe_path(pid))] += used.footprint
        top = sorted(apps.items(), key=lambda item: -item[1])[:self._s.context_top]
        return [{"app": name, "footprint_mb": _mb(size)} for name, size in top]

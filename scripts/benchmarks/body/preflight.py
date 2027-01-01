"""preflight -- is this machine clean enough that what is measured is JARVIS?

2026-12-25: 31 days up, 9.4 GB in swap with JARVIS off. A run begun there measures macOS paging the
last month's apps, and calls it JARVIS. :func:`read` takes the readings, :func:`judge` holds them to
``measured_run.preflight``: a refusal stops the run (``--allow-dirty`` starts it, marked), a warning is
written into it.
"""
from __future__ import annotations

import os
import subprocess
import time
from collections import defaultdict
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from backend.core.measured_run import positive, section
from scripts.benchmarks.sight import guards, host
from scripts.benchmarks.sight.settings import Refused

Reading = Dict[str, Any]


def _cpu_by_app(reader: Any, seconds: float) -> Dict[str, float]:
    """ms of CPU a second each app used over *seconds* (all its processes together)."""
    from backend.core.sovereign_observer.readings import app_name

    def used() -> Dict[int, float]:
        return {pid: found.cpu_ns for pid in reader.all_pids()
                if pid != os.getpid() and (found := reader.usage(pid)) is not None}
    before, began = used(), time.monotonic()
    time.sleep(seconds)
    after, spent = used(), time.monotonic() - began
    apps: Dict[str, float] = defaultdict(float)
    for pid in before.keys() & after.keys():
        apps[app_name(reader.exe_path(pid))] += (after[pid] - before[pid]) / 1e6 / spent
    return apps


def _seconds(spent: str) -> float:
    """``ps``'s cumulative CPU time (``[[dd-]hh:]mm:ss.cc``) in seconds."""
    days, _, clock = spent.rpartition("-")
    total = 0.0
    for part in clock.split(":"):
        total = total * 60 + float(part)
    return total + 86400 * int(days or 0)


def _service_cpu(names: Sequence[str]) -> Dict[str, float]:
    """CPU seconds each named service has used since it started (all its processes together), from
    ``ps``, which reads other users' processes. One that is not running, or not read, is left out."""
    try:
        listed = subprocess.run(["ps", "-Axo", "time=,comm="], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    used: Dict[str, float] = {}
    for spent, path in (line.split(None, 1) for line in listed.splitlines() if len(line.split(None, 1)) == 2):
        name = os.path.basename(path.strip())
        if name in names:
            used[name] = used.get(name, 0.0) + _seconds(spent)
    return used


def _watched(before: Mapping[str, float], after: Mapping[str, float], names: Sequence[str],
             seconds: float) -> Dict[str, Optional[int]]:
    """ms of CPU a second each watched service used between two looks; None: not seen in both."""
    return {name: round(max(0.0, after[name] - before[name]) * 1000 / seconds)
            if name in before and name in after else None for name in names}


def read(reader: Any, policy: Mapping[str, Any]) -> Reading:
    """The readings a clean start is judged by. Takes ``sample_s``; starts nothing, changes nothing."""
    from backend.core import host_power

    if reader is None:
        raise Refused("this OS has no memory reader yet: whether the machine is clean cannot be told")
    memory, pair = reader.memory(), host_power._pair()
    names = [str(name) for name in policy.get("watch") or ()]
    services, began = _service_cpu(names), time.monotonic()
    busy = _cpu_by_app(reader, positive(policy, "sample_s")["sample_s"])
    watched = _watched(services, _service_cpu(names), names, time.monotonic() - began)
    over = positive(policy.get("warn"), "cpu_ms_per_s", "apps_mb")
    return {"uptime_hours": round(time.clock_gettime(pair[0]) / 3600.0, 1) if pair else None,
            "swap_used_mb": memory["swap_used_mb"], "pressure_level": memory["pressure_level"],
            "free_pct": memory["free_pct"], "compressor_mb": memory["compressor_mb"],
            "load_per_cpu": round(os.getloadavg()[0] / (os.cpu_count() or 1), 2),
            "busy": {name: round(ms) for name, ms in sorted(busy.items(), key=lambda i: -i[1])
                     if ms >= over["cpu_ms_per_s"]},
            "watched": watched,
            "large": {a["name"]: a["footprint_mb"] for a in host.apps(reader, 50) if a["footprint_mb"] >= over["apps_mb"]},
            "beside": [list(one) for one in guards.running_beside(reader, patterns=policy.get("beside") or {})],
            "power": host.power(reader)}


_SAID = {"uptime_hours": "hours since this Mac was restarted", "swap_used_mb": "MB already in swap",
         "pressure_level": "memory pressure level (1 is normal)", "load_per_cpu": "load for each CPU core"}


def _over(reading: Reading, bounds: Mapping[str, Any], names: Tuple[str, ...]) -> Dict[str, str]:
    """Each of *names* at or over its bound, in words."""
    limits = positive(bounds, *names)
    return {name: f"{reading[name]:g} {_SAID[name]} (limit {limit:g})" for name, limit in limits.items()
            if reading.get(name) is not None and reading[name] >= limit}


def judge(reading: Reading, policy: Mapping[str, Any]) -> Tuple[List[str], List[str]]:
    """(why the run is refused, what to warn of). Both empty: a clean start."""
    refused = _over(reading, policy.get("refuse") or {}, ("swap_used_mb", "pressure_level", "load_per_cpu"))
    warned = _over(reading, policy.get("warn") or {}, ("uptime_hours", "swap_used_mb", "load_per_cpu"))
    refusals = list(refused.values()) + [f"{name} is running (pid {pid})" for name, pid in reading["beside"]]
    warnings = [said for name, said in warned.items() if name not in refused]
    spinning = positive(policy.get("warn"), "cpu_ms_per_s")["cpu_ms_per_s"]
    working = {**{name: ms for name, ms in (reading.get("watched") or {}).items() if ms is not None and ms >= spinning},
               **reading["busy"]}
    warnings += [f"{name} is using {ms} ms of CPU a second" for name, ms in working.items()]
    warnings += [f"{name} already holds {mb:.0f} MB" for name, mb in reading["large"].items()]
    if (reading.get("power") or {}).get("low_power"):
        warnings.append("Low Power Mode is on: everything runs slower")
    return refusals, warnings


def check() -> Dict[str, Any]:
    """The readings with their verdict: ``clean``, ``warned`` or ``refused``."""
    policy = section("preflight")
    reading = read(host.os_reader(), policy)
    refusals, warnings = judge(reading, policy)
    verdict = "refused" if refusals else "warned" if warnings else "clean"
    return {"verdict": verdict, "refusals": refusals, "warnings": warnings, "reading": reading}


def said(found: Mapping[str, Any]) -> str:
    lines = [f"Preflight: {found['verdict'].upper()}"]
    lines += [f"  STOP  {why}" for why in found["refusals"]] + [f"  note  {why}" for why in found["warnings"]]
    r = found["reading"]
    compressed = "not read" if r["compressor_mb"] is None else f"{r['compressor_mb']:g} MB"
    lines.append(f"  swap {r['swap_used_mb']:g} MB, compressed {compressed}, "
                 f"{r['free_pct']}% free, up {r['uptime_hours']} h, load/core {r['load_per_cpu']}")
    watched = [f"{name} {'not read' if ms is None else f'{ms} ms/s'}" for name, ms in (r.get("watched") or {}).items()]
    return "\n".join(lines + ([f"  watched services, CPU: {', '.join(watched)}"] if watched else []))

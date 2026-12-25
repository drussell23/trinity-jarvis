"""preflight -- is this machine clean enough that what is measured is JARVIS?

2026-12-25: 31 days up, 9.4 GB in swap with JARVIS off. A run begun there measures macOS paging the
last month's apps, and calls it JARVIS. :func:`read` takes the readings, :func:`judge` holds them to
``measured_run.preflight``: a refusal stops the run (``--allow-dirty`` starts it, marked), a warning is
written into it.
"""
from __future__ import annotations

import os
import time
from collections import defaultdict
from typing import Any, Dict, List, Mapping, Tuple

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


def read(reader: Any, policy: Mapping[str, Any]) -> Reading:
    """The readings a clean start is judged by. Takes ``sample_s``; starts nothing, changes nothing."""
    from backend.core import host_power

    if reader is None:
        raise Refused("this OS has no memory reader yet: whether the machine is clean cannot be told")
    memory, pair = reader.memory(), host_power._pair()
    busy = _cpu_by_app(reader, positive(policy, "sample_s")["sample_s"])
    over = positive(policy.get("warn"), "cpu_ms_per_s", "apps_mb")
    return {"uptime_hours": round(time.clock_gettime(pair[0]) / 3600.0, 1) if pair else None,
            "swap_used_mb": memory["swap_used_mb"], "pressure_level": memory["pressure_level"],
            "free_pct": memory["free_pct"], "compressor_mb": memory["compressor_mb"],
            "load_per_cpu": round(os.getloadavg()[0] / (os.cpu_count() or 1), 2),
            "busy": {name: round(ms) for name, ms in sorted(busy.items(), key=lambda i: -i[1])
                     if ms >= over["cpu_ms_per_s"]},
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
    warnings += [f"{name} is using {ms} ms of CPU a second" for name, ms in reading["busy"].items()]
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
    return "\n".join(lines + [f"  swap {r['swap_used_mb']:g} MB, compressed {r['compressor_mb']:g} MB, "
                              f"{r['free_pct']}% free, up {r['uptime_hours']} h, load/core {r['load_per_cpu']}"])

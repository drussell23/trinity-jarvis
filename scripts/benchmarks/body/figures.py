"""figures -- a run's files read into numbers: memory, growth, freezes, imports. Pure: rows in, dicts out."""
from __future__ import annotations

from collections import defaultdict
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .waterfall import spread

Row = Mapping[str, Any]
SAMPLER, TOTAL = "sampler", "JARVIS, all of it"
#: A stall mostly spent in garbage collection is the collector's, wherever the loop happened to stand.
GC_SHARE = 0.5


def sizes(sample: Row) -> Dict[str, float]:
    """MB per part of JARVIS in one sample (a role's children counted with it), and the total."""
    found: Dict[str, float] = defaultdict(float)
    for proc in sample.get("procs") or ():
        if proc["role"] != SAMPLER:
            found[proc["role"].split("/", 1)[0]] += proc["footprint_mb"]
            found[TOTAL] += proc["footprint_mb"]
    return found


def slope_per_hour(points: Sequence[Tuple[float, float]], min_minutes: float) -> Optional[float]:
    """MB an hour, by least squares over (seconds, MB); None over a stretch too short to say."""
    if len(points) < 3 or points[-1][0] - points[0][0] < min_minutes * 60.0:
        return None
    mean_x = sum(x for x, _ in points) / len(points)
    mean_y = sum(y for _, y in points) / len(points)
    spread_x = sum((x - mean_x) ** 2 for x, _ in points)
    return round(3600.0 * sum((x - mean_x) * (y - mean_y) for x, y in points) / spread_x, 1) if spread_x else None


def memory(samples: List[Row], growth: Mapping[str, float]) -> Dict[str, Dict[str, Any]]:
    """Per part: peak, median, last, and growth once settled. Samples after the kernel ended are left out."""
    series: Dict[str, List[Tuple[float, float]]] = defaultdict(list)
    alive = [s for s in samples if any(p["role"] == "kernel" for p in s.get("procs") or ())]
    for sample in alive:
        for name, mb in sizes(sample).items():
            series[name].append((float(sample["since_s"]), mb))
    out = {}
    for name, points in series.items():
        settled = [point for point in points if point[0] >= growth["after_boot_s"]]
        out[name] = {"peak_mb": round(max(mb for _, mb in points)), "p50_mb": round(spread(mb for _, mb in points)["p50"]),
                     "last_mb": round(points[-1][1]), "mb_per_hour": slope_per_hour(settled, growth["min_minutes"])}
    return dict(sorted(out.items(), key=lambda item: -item[1]["peak_mb"]))


def by_phase(samples: List[Row], phases: List[Row]) -> List[Dict[str, Any]]:
    """The median size of each part in each phase the guide marked."""
    out = []
    for here, after in zip(phases, phases[1:]):
        inside = [sizes(s) for s in samples if here["mono"] <= s["mono_ns"] / 1e9 < after["mono"] and s.get("procs")]
        parts = sorted({name for one in inside for name in one})
        out.append({"phase": here["phase"], "minutes": round((after["mono"] - here["mono"]) / 60.0, 1),
                    **{name: round(spread(one.get(name, 0.0) for one in inside)["p50"]) for name in parts}})
    return out


def _collected(stall: Row, pauses: Iterable[Row]) -> float:
    """ms of this stall that a collection of the same process was running (both stamped at their end)."""
    end, begin = stall["t"], stall["t"] - stall["ms"] / 1000.0
    return sum(max(0.0, min(end, p["t"]) - max(begin, p["t"] - p["ms"] / 1000.0)) * 1000.0
               for p in pauses if p["pid"] == stall["pid"])


def culprit(stall: Row, pauses: List[Row]) -> str:
    """What held the loop, in one name: a line of ours, the collector, or why there is no line."""
    if stall.get("waking"):
        return "(the Mac was waking from sleep)"
    if _collected(stall, pauses) >= GC_SHARE * stall["ms"]:
        return "(garbage collection)"
    if stall["held"] == "idle":
        return "(loop idle but not scheduled: paging, or another thread held Python)"
    if stall["held"] == "unseen":
        return "(no line could be seen: native code held Python, or the machine was too busy)"
    return stall.get("place") or f"library: {stall['at']}"


def freezes(stalls: List[Row], pauses: List[Row]) -> List[Dict[str, Any]]:
    """The culprits, the one that cost the most time first."""
    groups: Dict[Tuple[str, str], List[float]] = defaultdict(list)
    inside: Dict[Tuple[str, str], str] = {}
    for stall in stalls:
        key = (stall["process"], culprit(stall, pauses))
        groups[key].append(stall["ms"])
        inside[key] = stall.get("at") or ""
    rows = [{"process": process, "culprit": name, "count": len(ms), "total_ms": round(sum(ms)),
             "p95_ms": round(spread(ms)["p95"]), "max_ms": round(max(ms)), "last_inside": inside[(process, name)]}
            for (process, name), ms in groups.items()]
    return sorted(rows, key=lambda row: -row["total_ms"])


def imports(rows: List[Row], pid: int) -> List[Dict[str, Any]]:
    """What each top-level package cost the process *pid*: its modules' own time and memory, added up."""
    cost: Dict[str, List[float]] = defaultdict(lambda: [0.0, 0.0, 0])
    for row in rows:
        if row.get("kind") == "import" and row["pid"] == pid:
            one = cost[row["module"].split(".", 1)[0]]
            one[0] += row["self_ms"]
            one[1] += row["self_mb"] or 0.0
            one[2] += bool(row["shared"])
    found = [{"package": name, "mb": round(mb, 1), "ms": round(ms), "shared_rows": shared}
             for name, (ms, mb, shared) in cost.items()]
    return sorted(found, key=lambda row: (-row["mb"], -row["ms"]))

"""figures -- a run's files read into numbers: memory, growth, freezes, imports. Pure: rows in, dicts out."""
from __future__ import annotations

import math
from collections import defaultdict
from itertools import combinations
from statistics import median
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .waterfall import spread

Row = Mapping[str, Any]
SAMPLER, TOTAL = "sampler", "JARVIS, all of it"
END, UNMARKED = "end", "(the whole run: no guide marked a phase)"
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


def slope(points: Sequence[Tuple[float, float]]) -> Optional[float]:
    """y for each x, by least squares; None for fewer than three points, or points all at one x."""
    if len(points) < 3:
        return None
    mean_x = sum(x for x, _ in points) / len(points)
    mean_y = sum(y for _, y in points) / len(points)
    spread_x = sum((x - mean_x) ** 2 for x, _ in points)
    return sum((x - mean_x) * (y - mean_y) for x, y in points) / spread_x if spread_x else None


def settled_slope(points: Sequence[Tuple[float, float]]) -> Optional[float]:
    """y for each x as the median of the slopes between every two points (Theil-Sen): something
    that happens once, late -- a library imported at its first use -- moves few of those slopes,
    where least squares reads the step as growth. None for fewer than three points, or points all
    at one x."""
    slopes = [(y2 - y1) / (x2 - x1) for (x1, y1), (x2, y2) in combinations(points, 2) if x2 != x1]
    return median(slopes) if len(points) >= 3 and slopes else None


def evenly(points: Sequence[Tuple[float, float]], most: int) -> List[Tuple[float, float]]:
    """One reading for each of *most* equal slices of the time *points* span: the last one in the
    slice (a slice nothing was read in has none). The capture reads more often while something is
    happening, so a slope read from every reading would be that stretch's alone."""
    kept: Dict[int, Tuple[float, float]] = {}
    width = (points[-1][0] - points[0][0]) / most if points else 0.0
    for x, y in points:
        kept[min(most - 1, int((x - points[0][0]) / width)) if width else 0] = (x, y)
    return [kept[slot] for slot in sorted(kept)]


def settled_since(samples: Sequence[Row], whens: Sequence[float], bounds: Mapping[str, float]) -> float:
    """Seconds into the capture at which the run had settled: the boot over (``after_boot_s``) and
    the first ``settle_turns`` turns after it done -- what is loaded at its first use (a speech
    model, at the first thing said) is loaded by then. *whens*: when each turn began. With fewer
    turns than that, the end of the boot."""
    booted = [s for s in samples if s["since_s"] >= bounds["after_boot_s"]]
    later = sorted(when for when in whens if booted and when >= booted[0]["t"])[int(bounds["settle_turns"]):]
    return next((float(s["since_s"]) for s in booted if later and s["t"] >= later[0]), bounds["after_boot_s"])


def growth(points: Sequence[Tuple[float, float]], bounds: Mapping[str, float], settled: float) -> Dict[str, Optional[float]]:
    """(seconds, MB) as ``mb_per_hour`` -- the settled slope from *settled* on (:func:`settled_since`),
    read from ``max_points`` evenly spaced readings -- and ``warm_up_mb`` -- what it grew since the end
    of the boot that this slope does not account for: loaded once. Nones over a settled stretch
    shorter than ``min_minutes``."""
    booted = [point for point in points if point[0] >= bounds["after_boot_s"]]
    after = evenly([point for point in points if point[0] >= settled], int(bounds["max_points"]))
    long_enough = bool(after) and after[-1][0] - after[0][0] >= bounds["min_minutes"] * 60.0
    found = settled_slope(after) if long_enough else None
    if found is None:
        return {"warm_up_mb": None, "mb_per_hour": None}
    grew, span = after[-1][1] - booted[0][1], after[-1][0] - booted[0][0]
    return {"warm_up_mb": round(grew - found * span), "mb_per_hour": round(3600.0 * found, 1)}


def memory(samples: List[Row], bounds: Mapping[str, float], settled: Optional[float] = None) -> Dict[str, Dict[str, Any]]:
    """Per part: peak, median, last, and its growth (:func:`growth`) once *settled* -- seconds into
    the capture; the end of the boot when not given. Samples after the kernel ended are left out."""
    series: Dict[str, List[Tuple[float, float]]] = defaultdict(list)
    alive = [s for s in samples if any(p["role"] == "kernel" for p in s.get("procs") or ())]
    for sample in alive:
        for name, mb in sizes(sample).items():
            series[name].append((float(sample["since_s"]), mb))
    since, out = bounds["after_boot_s"] if settled is None else settled, {}
    for name, points in series.items():
        out[name] = {"peak_mb": round(max(mb for _, mb in points)), "p50_mb": round(spread(mb for _, mb in points)["p50"]),
                     "last_mb": round(points[-1][1]), **growth(points, bounds, since)}
    return dict(sorted(out.items(), key=lambda item: -item[1]["peak_mb"]))


def closed(samples: List[Row], phases: List[Row]) -> List[Row]:
    """*phases* with an end. The guide's own end is kept; a guide that was stopped early, or never
    run, left none, and then the last sample is the end -- and a run with no mark at all is one
    phase from its first sample -- so what was recorded is still told."""
    stamps = [s["mono_ns"] / 1e9 for s in samples if s.get("procs")]
    if not stamps or (phases and phases[-1]["phase"] == END):
        return list(phases)
    opened = list(phases) or [{"phase": UNMARKED, "mono": stamps[0]}]
    return [*opened, {"phase": END, "mono": math.nextafter(max(stamps[-1], opened[-1]["mono"]), math.inf)}]


def by_phase(samples: List[Row], phases: List[Row]) -> List[Dict[str, Any]]:
    """The median size of each part in each phase the guide marked (:func:`closed`)."""
    out, marks = [], closed(samples, phases)
    for here, after in zip(marks, marks[1:]):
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

"""report -- a capture read back as plain text:
``python -m backend.core.sovereign_observer report FILE``.

A figure that was not recorded is shown as "-", so nothing missing reads as
zero; a torn last line (an observer that was killed) is skipped.
"""
from __future__ import annotations

import json
import math
import sys
import time
from collections import defaultdict
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .processes import SAMPLER

Row = Dict[str, Any]


def load(path: str) -> List[Row]:
    rows: List[Row] = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and "kind" in row:
                rows.append(row)
    return rows


def samples(rows: Iterable[Row]) -> List[Row]:
    return [row for row in rows if row["kind"] == "sample"]


def quantile(values: Sequence[float], q: float) -> Optional[float]:
    """Nearest-rank quantile; None for no values."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, min(len(ordered), math.ceil(q * len(ordered))) - 1)]


def show(value: Any) -> str:
    if value is None:
        return "-"
    return f"{value:.1f}" if isinstance(value, float) else str(value)


def table(title: str, header: Sequence[str], body: Sequence[Sequence[Any]]) -> str:
    if not body:
        return f"\n{title}\n  nothing recorded\n"
    cells = [[show(cell) for cell in line] for line in body]
    widths = [max(len(head), *(len(line[i]) for line in cells)) for i, head in enumerate(header)]
    lines = [header, ["-" * width for width in widths], *cells]
    text = ["  " + "  ".join(cell.ljust(width) for cell, width in zip(line, widths)).rstrip() for line in lines]
    return "\n".join(["", title, *text, ""])


def _values(found: Iterable[Row], key: str) -> List[float]:
    return [float(row[key]) for row in found if isinstance(row.get(key), (int, float))]


def by_role(rows: List[Row]) -> str:
    groups: Dict[str, List[Row]] = defaultdict(list)
    for sample in samples(rows):
        for proc in sample.get("procs") or ():
            groups[proc["role"]].append(proc)
    body = []
    for role, found in groups.items():
        sizes = _values(found, "footprint_mb")
        body.append((role, max(sizes), sum(sizes) / len(sizes), sizes[-1], max(_values(found, "peak_footprint_mb")),
                     quantile(_values(found, "cpu_ms_per_s"), 0.5), max(_values(found, "pageins_per_s") or [0.0])))
    body.sort(key=lambda line: -line[1])
    return table("Each JARVIS process (MB; cpu is ms of CPU per second, median)",
                 ("role", "peak", "mean", "last", "lifetime peak", "cpu", "peak page-ins/s"), body)


def totals(rows: List[Row]) -> List[Tuple[float, float]]:
    """(seconds since start, JARVIS's total footprint) per sample, the sampler aside."""
    return [(sample["since_s"], sum(p["footprint_mb"] for p in sample["procs"] if p["role"] != SAMPLER))
            for sample in samples(rows) if "procs" in sample]


def system(rows: List[Row]) -> str:
    found = [sample["system"] for sample in samples(rows) if "system" in sample]
    if not found:
        return table("The machine", ("reading", "value"), [])
    pressured = 100 * sum(1 for row in found if (row.get("pressure_level") or 1) > 1) / len(found)
    body = [("least free memory %", min(_values(found, "free_pct"), default=None)),
            ("highest pressure level (1 normal, 2 warn, 4 critical)", max(_values(found, "pressure_level"), default=None)),
            ("share of samples under pressure %", pressured),
            ("most swap used MB", max(_values(found, "swap_used_mb"), default=None)),
            ("peak page-ins per second", max(_values(found, "pageins_per_s"), default=None)),
            ("peak swap-outs per second", max(_values(found, "swapouts_per_s"), default=None)),
            ("largest compressor MB", max(_values(found, "compressor_mb"), default=None)),
            ("least free disk GB", min(_values(found, "disk_free_gb"), default=None))]
    return table("The machine", ("reading", "value"), body)


def cadence(rows: List[Row]) -> str:
    counts: Dict[str, int] = defaultdict(int)
    for sample in samples(rows):
        counts[sample["why"]] += 1
    return table("Samples, by why they were taken", ("why", "samples"), sorted(counts.items()))


def libraries(rows: List[Row]) -> str:
    latest: Dict[Tuple[int, str], Row] = {}
    for sample in samples(rows):
        for found in sample.get("libs") or ():
            latest[(found["pid"], found["role"])] = found
    body = [(role, pid, ", ".join(found["families"]) or "none of the listed families", found["mapped_files"])
            for (pid, role), found in sorted(latest.items(), key=lambda item: item[0][1])]
    return table("Heavy libraries mapped, per process", ("role", "pid", "families", "mapped files"), body)


def other_apps(rows: List[Row]) -> str:
    peak: Dict[str, float] = defaultdict(float)
    for sample in samples(rows):
        for app in sample.get("context") or ():
            peak[app["app"]] = max(peak[app["app"]], app["footprint_mb"])
    body = sorted(peak.items(), key=lambda item: -item[1])
    return table("Other apps, for context (peak MB)", ("app", "peak"), body)


def ending(rows: List[Row]) -> str:
    ends = [row for row in rows if row["kind"] == "session_end"]
    if not ends:
        return "\nEnded: no end row (the observer was killed, or is still recording)\n"
    end = ends[-1]
    lines = [f"\nEnded: {end['ended']} after {end['samples']} samples"]
    lines += [f"  still running at the end: {s['role']} (pid {s['pid']}, {show(s['footprint_mb'])} MB)"
              for s in end.get("survivors") or ()]
    lines += [f"  reading '{name}' failed {count} time(s)" for name, count in sorted((end.get("faults") or {}).items())]
    faults = [row for row in rows if row["kind"] == "fault"]
    lines += [f"  last {row['reading']} fault: {row['error']}" for row in {r["reading"]: r for r in faults}.values()]
    return "\n".join(lines) + "\n"


def header(rows: List[Row], path: str) -> str:
    stamps = [row["t"] for row in rows if isinstance(row.get("t"), (int, float))]
    if not stamps:
        return f"{path}: no rows\n"
    began = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(min(stamps)))
    peak = max((size for _, size in totals(rows)), default=None)
    return (f"{path}\nbegan {began}, {(max(stamps) - min(stamps)) / 60:.1f} minutes, {len(rows)} rows\n"
            f"peak total JARVIS footprint: {show(peak)} MB\n")


def _kernel_mb(sample: Row) -> Optional[float]:
    found = [p["footprint_mb"] for p in sample["procs"] if p["role"] == "kernel"]
    return found[0] if found else None


def _first_after(found: List[Row], mono_ns: int) -> Optional[Row]:
    return next((row for row in found if row["mono_ns"] >= mono_ns), None)


def stages(rows: List[Row]) -> str:
    """Each boot stage the kernel marked: when it began (seconds from the
    first sample), the kernel's footprint then, and its growth until the
    next stage began (the last stage: until the capture ends). A marker with
    a colon is a fact about something else (``core.ov_standby``), not a stage."""
    marks = sorted((r for r in rows if r["kind"] == "marker" and ":" not in r["stage"]), key=lambda r: r["at_mono_ns"])
    found = sorted((r for r in samples(rows) if isinstance(r.get("mono_ns"), int)), key=lambda r: r["mono_ns"])
    if not found or not marks:                      # captures from before markers have neither
        return table("Boot stages (kernel MB)", ("stage", "began s", "kernel MB", "grew MB"), [])
    start, body = found[0]["mono_ns"], []
    for here, after in zip(marks, [*marks[1:], None]):
        begin = _first_after(found, here["at_mono_ns"])
        end = _first_after(found, after["at_mono_ns"]) if after else found[-1]
        at, then = (_kernel_mb(begin) if begin else None), (_kernel_mb(end) if end else None)
        grew = round(then - at, 1) if at is not None and then is not None else None
        body.append((here["stage"], round((here["at_mono_ns"] - start) / 1e9, 1), at, grew))
    return table("Boot stages (kernel MB)", ("stage", "began s", "kernel MB", "grew MB"), body)


def alarms(rows: List[Row]) -> str:
    """Each time the swapping alarm came on (``swap_watch``), and how long the swapping went on ("-": to the end)."""
    first, body = next((r["mono_ns"] for r in samples(rows) if isinstance(r.get("mono_ns"), int)), None), []
    changes = [r for r in rows if r["kind"] == "alarm"] if first is not None else []
    for here, after in zip(changes, [*changes[1:], {}]):
        if here["on"]:
            body.append((round((here["mono_ns"] - first) / 1e9, 1), after.get("lasted_s"),
                         here["swapouts_mb_s"], here["pressure_level"], "yes" if here.get("holds") else "no"))
    return table("Swapping alarms",
                 ("began s", "lasted s", "MB/s", "level", "new work held"), body)


def _started(rows: List[Row]) -> Optional[float]:
    """When the kernel marked its start-up as done (wall clock), or None."""
    return next((r["t"] for r in rows if r["kind"] == "marker" and r["stage"] == "complete"), None)


def pauses(rows: List[Row]) -> str:
    """The freezes and long garbage collections of each program (ms), and the longest that began after start-up."""
    title, started = "Freezes and long collections (ms)", _started(rows)
    read = [sample["pauses"] for sample in samples(rows) if "pauses" in sample]
    if not any(read):
        return f"\n{title}\n  {'none' if read else 'not recorded'}\n"
    found: Dict[Tuple[str, str], List[Row]] = defaultdict(list)
    for pause in (pause for some in read for pause in some):
        found[(pause["role"], pause["what"])].append(pause)
    body = []
    for (role, what), some in sorted(found.items()):
        late = [p["ms"] for p in some if started is not None and p["t"] - p["ms"] / 1000.0 >= started]
        each = [p["ms"] for p in some]
        body.append((role, what, len(each), quantile(each, 0.5), max(each), max(late, default=None)))
    return table(title, ("role", "what", "count", "median", "longest", "after start-up"), body)


def threads(rows: List[Row]) -> str:
    """Which threads used the CPU (ms of CPU per second): per (role, thread
    name), over the readings that reported it; every reading of the capture
    counts, so an idle capture gives the idle threads. A name several threads share (a pool's workers that
    were not named apart) is one line: their CPU added up, reading by reading."""
    seen: Dict[Tuple[str, str], List[float]] = defaultdict(list)
    readings = 0
    for sample in samples(rows):
        if "threads" not in sample:
            continue
        readings += 1
        together: Dict[Tuple[str, str], float] = defaultdict(float)
        for thread in sample["threads"] or ():
            together[(thread["role"], thread["thread"])] += thread["cpu_ms_per_s"]
        for key, used in together.items():
            seen[key].append(used)
    body = [(role, name, quantile(used, 0.5), max(used), f"{len(used)} of {readings}")
            for (role, name), used in seen.items()]
    body.sort(key=lambda line: (-line[3], line[0], line[1]))
    return table("Top idle threads (ms/s)",
                 ("role", "thread", "median", "peak", "readings"), body)


SECTIONS = (by_role, stages, system, alarms, pauses, cadence, threads, libraries, other_apps, ending)


def report(rows: List[Row], path: str) -> str:
    return header(rows, path) + "".join(section(rows) for section in SECTIONS)


def main(argv: List[str]) -> int:
    if len(argv) != 1:
        print("usage: python -m backend.core.sovereign_observer report FILE", file=sys.stderr)
        return 2
    print(report(load(argv[0]), argv[0]))
    return 0

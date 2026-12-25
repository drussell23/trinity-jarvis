"""report -- a measured run beside the baseline: where the memory, the freezes and the seconds went."""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from backend.core.measured_run import positive, section
from backend.core.sovereign_observer import report as observer
from scripts.benchmarks.sight.settings import Refused

from . import figures, runs, waterfall

Row = Dict[str, Any]


def _captures() -> Path:
    from backend.core import state_dirs

    return state_dirs.get().ensure("data", "memory", "observer")


def capture_of(kernel_pid: int, began: float) -> List[Path]:
    """The observer's capture files (its parts, in order) of the kernel *kernel_pid* begun at or after *began*."""
    from backend.core.sovereign_observer.capture import captures

    found = []
    for path in captures(str(_captures())):
        with open(path, encoding="utf-8") as lines:
            first = lines.readline()
        if f'"kernel_pid":{kernel_pid},' in first and Path(path).stat().st_mtime >= began:
            found.append(Path(path))
    return sorted(found)


def _turns() -> List[Row]:
    from backend.core import turn_trace

    return runs.rows(turn_trace.trace_path())


def _pauses(pid: int, began: float, ended: float) -> List[Row]:
    from backend.core import gc_timing

    return [r for r in runs.rows(gc_timing.default_path())
            if r.get("kind") == "pause" and began <= r["t"] <= ended and (not pid or r["pid"] == pid)]


def _when(turn: Row) -> float:
    return time.mktime(time.strptime(turn["at"], "%Y-%m-%dT%H:%M:%S"))


def _memory(rows: List[Row]) -> Row:
    growth = positive(section("growth"), "after_boot_s", "min_minutes")
    swap = [s["system"]["swap_used_mb"] for s in observer.samples(rows) if "system" in s]
    return {"memory": figures.memory(observer.samples(rows), growth),
            "swap_grew_mb": round(max(swap) - swap[0]) if swap else None}


def baseline() -> Optional[Row]:
    """The run every report is held against; None when its capture is no longer kept."""
    kept = section("baseline")
    path = _captures() / str(kept["capture"])
    if not path.is_file():
        return None
    turns = [t for t in _turns() if t.get("session") == kept["session"]]
    return {"name": kept["name"], **_memory(observer.load(str(path))), "voice": waterfall.voice(turns),
            "sight": waterfall.named(turns, waterfall.SIGHT), "stalls": dict(kept["stalls"])}


def measure(run: Path) -> Row:
    """Everything the run's files say, as numbers."""
    head = runs.head(run)
    parts = capture_of(head["pid"], head["began"])
    if not parts:
        raise Refused(f"no memory capture for this run's kernel (pid {head['pid']}): did JARVIS start?")
    rows = [row for part in parts for row in observer.load(str(part))]
    ended = max(row["t"] for row in rows if "t" in row)
    turns = [t for t in _turns() if head["began"] <= _when(t) <= ended]
    marked = runs.rows(run / "phases.jsonl")
    loop = runs.rows(run / "loop-stalls.jsonl")
    stalls = [row for row in loop if row["kind"] == "stall"]
    return {"name": run.name, "head": head, "rows": rows, **_memory(rows),
            "phases": figures.by_phase(observer.samples(rows), marked), "whole": bool(marked and marked[-1].get("whole")),
            "armed": sorted({r["process"] for r in loop if r["kind"] == "armed"}), "all_stalls": stalls,
            "freezes": figures.freezes(stalls, _pauses(0, head["began"], ended)),
            "gc": _pauses(head["pid"], head["began"], ended),
            "imports": figures.imports(runs.rows(run / "imports.jsonl"), head["pid"]),
            "voice": waterfall.voice(turns), "sight": waterfall.named(turns, waterfall.SIGHT),
            "stages": waterfall.named(turns), "turns": len(turns), "minutes": (ended - head["began"]) / 60.0,
            "compressed": runs.rows(run / "compressed.jsonl")}


# -- as text -----------------------------------------------------------------------------------------

def _table(title: str, rows: Sequence[Mapping[str, Any]], names: Sequence[str]) -> str:
    return observer.table(title, names, [[row.get(name, "") if row.get(name) is not None else "-" for name in names]
                                         for row in rows])


def _head(m: Row) -> str:
    found = m["head"]["preflight"]
    lines = [f"Run {m['name']} ({m['head']['profile']}), {m['minutes']:.1f} minutes, commit {m['head']['commit'][:10]}",
             f"Start: {found['verdict'].upper()}" + ("  ** DIRTY: do not use as a baseline **" if found["refusals"] else "")]
    lines += [f"  {why}" for why in [*found["refusals"], *found["warnings"]]]
    lines += [] if m["whole"] else ["  The guide did not reach the end of its phases."]
    return "\n".join(lines) + "\n"


def _beside_memory(m: Row, old: Optional[Row]) -> str:
    then = (old or {}).get("memory", {})
    rows = [{"part": name, **now, "baseline peak": then.get(name, {}).get("peak_mb")} for name, now in m["memory"].items()]
    return _table("Memory (MB, macOS physical footprint; growth is after boot)", rows,
                  ("part", "peak_mb", "p50_mb", "last_mb", "mb_per_hour", "baseline peak"))


def _spreads(title: str, now: Mapping[str, Row], then: Mapping[str, Row]) -> str:
    rows = [{"stage": name, **one, "baseline p50": then.get(name, {}).get("p50"), "baseline n": then.get(name, {}).get("n")}
            for name, one in now.items()]
    return _table(title, rows, ("stage", "n", "p50", "p95", "p99", "p99.9", "max", "baseline p50", "baseline n"))


def _stalls(m: Row, old: Optional[Row], top: int) -> str:
    then = (old or {}).get("stalls")
    text = _table("What froze JARVIS (most time first)", m["freezes"][:top],
                  ("process", "culprit", "count", "total_ms", "p95_ms", "max_ms", "last_inside"))
    text += f"  watched: {', '.join(m['armed']) or 'NOTHING: no loop was armed, so an empty table means nothing'}\n"
    if then and m["minutes"]:
        kernel = [s["ms"] for s in m["all_stalls"] if s["process"] == "kernel" and s["ms"] >= then["over_ms"]]
        text += (f"  kernel stalls over {then['over_ms']} ms: {len(kernel) / m['minutes']:.2f} a minute, worst "
                 f"{max(kernel, default=0):.0f} ms  (baseline {then['count'] / then['minutes']:.2f}, {then['worst_ms']} ms)\n")
    return text + f"  kernel collections over the record bound: {len(m['gc'])}, {sum(p['ms'] for p in m['gc']):.0f} ms\n"


def _compressed(m: Row, top: int) -> str:
    last = m["compressed"][-1]["top"] if m["compressed"] else []
    return _table("Compressed memory at the last reading (MB, all apps)", last[:top],
                  ("command", "pid", "mem_mb", "compressed_mb"))


def text(m: Row, old: Optional[Row]) -> str:
    top, then = int(positive(section("report"), "rows")["rows"]), old or {}
    names = ["phase", "minutes", *sorted({k for p in m["phases"] for k in p} - {"phase", "minutes"})]
    parts = [_head(m), _beside_memory(m, old), _table("Median memory in each phase (MB)", m["phases"], names),
             f"  swap grew by {m['swap_grew_mb']} MB during the run\n", observer.stages(m["rows"]),
             _table("Imports, by package (its own cost in the kernel)", m["imports"][:top],
                    ("package", "mb", "ms", "shared_rows")), _stalls(m, old, top),
             _spreads("Voice: where the seconds went (ms)", m["voice"], then.get("voice", {})),
             _spreads("Sight and action (ms)", m["sight"], then.get("sight", {})),
             _spreads("Every named stage of a turn, slowest first (ms)", dict(list(m["stages"].items())[:top]), {}),
             _compressed(m, top), observer.other_apps(m["rows"]), observer.threads(m["rows"])]
    return "".join(parts) + (f"\nBaseline: {old['name']}\n" if old else "\nBaseline: its capture is no longer kept\n")

"""memory_limits -- a memory recording held against the limits in the policy:
``python -m backend.core.memory_limits CAPTURE...``.

Step 10 of Memory Sovereign, report only: it says which part of JARVIS and O+V
went over its limit and changes nothing. A part is the sum of its processes'
charged memory (children included) in one sample. ``peak`` is its highest
sample, ``settled`` its median after start-up finished, over the samples it ran
in. What was not recorded is not judged: it never reads as within its limit.

``page_ins`` is the busiest WINDOW_S seconds after start-up, in pages read per
second: a part that keeps reading back code and models the system dropped.
It is not swapping. macOS counts swap for the whole machine only: in the
recorded swap storms these counts stayed at about 0. The first reading of a
process has no rate and is left out, so a helper gone within one sample is not seen.

``freeze`` and ``clean-up`` are the longest event-loop freeze and garbage
collection that began after start-up. The programs write them down themselves
(the kernel and O+V do); a part that never wrote one is not recorded, since
nothing tells "it never froze" from "it does not measure". A freeze the process
died in is not there either.
"""
from __future__ import annotations

import sys
from collections import deque
from typing import Any, Deque, Dict, Iterable, Iterator, List, Mapping, NamedTuple, Optional, Sequence, Tuple

from backend.core.sovereign_observer import report
from backend.core.sovereign_observer.processes import SAMPLER

SECTION = "memory_limits"
TOTAL = "total"
#: What the kernel marks when its start-up is done.
STARTED = "complete"
#: Measure -> how the report names it.
MEASURES = {"settled_mb": "settled MB", "peak_mb": "peak MB", "page_ins_per_s": "page-ins/s",
            "freeze_ms": "freeze ms", "collection_ms": "clean-up ms"}
#: Measure -> what the recorder calls such a pause.
PAUSES = {"freeze_ms": "stall", "collection_ms": "collection"}
#: Long enough that loading one file is not a storm (the swapping alarm averages over the same).
WINDOW_S = 15.0
OVER, WITHIN, NO_LIMIT, NOT_RECORDED = "OVER", "within", "no limit set", "not recorded"

Row = Dict[str, Any]


class Part(NamedTuple):
    name: str
    roles: Tuple[str, ...]
    limits: Mapping[str, Optional[float]]


class Finding(NamedTuple):
    part: str
    measure: str
    value: Optional[float]
    limit: Optional[float]
    verdict: str


def _limit(part: str, raw: Mapping[str, Any], measure: str) -> Optional[float]:
    value = raw.get(measure)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value < float("inf"):
        raise ValueError(f"{SECTION}.parts.{part}.{measure} is not a positive number")
    return float(value)


def _part(name: str, raw: Any) -> Part:
    if not isinstance(raw, Mapping):
        raise ValueError(f"{SECTION}.parts.{name} is not a mapping")
    unknown = set(raw) - {"roles", *MEASURES}
    if unknown:
        raise ValueError(f"{SECTION}.parts.{name} has unknown keys: {sorted(unknown)}")
    roles = raw.get("roles") or []
    if not isinstance(roles, list) or not all(isinstance(r, str) and r for r in roles) or bool(roles) == (name == TOTAL):
        raise ValueError(f"{SECTION}.parts.{name}.roles must list role names ({TOTAL} takes none)")
    return Part(name, tuple(roles), {m: _limit(name, raw, m) for m in MEASURES})


def parse(raw: Any) -> List[Part]:
    """The policy section, checked. Raises ValueError for anything it cannot hold a recording against."""
    parts = raw.get("parts") if isinstance(raw, Mapping) else None
    if not isinstance(parts, Mapping) or not parts:
        raise ValueError(f"{SECTION}.parts is missing from the policy")
    found = [_part(str(name), value) for name, value in parts.items()]
    roles = [role for part in found for role in part.roles]
    if len(roles) != len(set(roles)):
        raise ValueError(f"{SECTION}.parts names a role twice")
    return found


def _root(role: str) -> str:
    """``ov_engine/git`` is a child of ``ov_engine`` and is charged to it."""
    return role.split("/", 1)[0]


def _of(rows: Iterable[Row], part: Part) -> List[Row]:
    return [p for p in rows if (_root(p["role"]) in part.roles if part.roles else p["role"] != SAMPLER)]


def _processes(sample: Row, part: Part) -> List[Row]:
    return _of(sample["procs"], part)


def _charged(sample: Row, part: Part) -> Optional[float]:
    """The part's MB in one sample; None when it did not run, or a process of it could not be read."""
    sizes = [p.get("footprint_mb") for p in _processes(sample, part)]
    return None if not sizes or None in sizes else float(sum(sizes))


def _paged(sample: Row, before: Row, part: Part) -> Optional[float]:
    """The part's page-ins per second since the sample *before*; None when they are not known.
    A process new since then has no rate yet and is left out; any other without one is not counted here."""
    seen = {p["pid"] for p in before["procs"]}
    rates = [p.get("pageins_per_s") for p in _processes(sample, part)
             if p["pid"] in seen or p.get("pageins_per_s") is not None]
    return None if not rates or None in rates else float(sum(rates))


def _busiest(readings: Iterable[Tuple[float, Optional[float]]]) -> Optional[float]:
    """The highest average of (seconds, rate) readings over WINDOW_S; an unknown rate starts the window again."""
    window: Deque[Tuple[float, float]] = deque()
    best: Optional[float] = None
    for seconds, rate in readings:
        if rate is None:
            window.clear()
            continue
        window.append((seconds, rate))
        span = sum(s for s, _ in window)
        while span - window[0][0] >= WINDOW_S:
            span -= window.popleft()[0]
        if span >= WINDOW_S:
            average = sum(s * r for s, r in window) / span
            best = average if best is None else max(best, average)
    return best


def _page_ins(found: Sequence[Row], started: Optional[int], part: Part) -> Iterator[Tuple[float, Optional[float]]]:
    """(seconds, rate) for every sample whose whole interval lies after start-up."""
    for before, sample in zip(found, found[1:]):
        if started is not None and before["mono_ns"] >= started:
            yield (sample["mono_ns"] - before["mono_ns"]) / 1e9, _paged(sample, before, part)


def _started_wall(rows: Sequence[Row]) -> Optional[float]:
    """When start-up was done on the wall clock, which the pauses are written in; None when it never was."""
    done = next((r for r in rows if r["kind"] == "marker" and r.get("stage") == STARTED), None)
    return None if done is None else done["t"] - (done["mono_ns"] - done["at_mono_ns"]) / 1e9


def _longest_pauses(rows: Sequence[Row], part: Part) -> Dict[str, Optional[float]]:
    """The longest pause of each kind that began after start-up: 0 when a part that writes them had none."""
    started = _started_wall(rows)
    found = [p for s in report.samples(rows) for p in _of(s.get("pauses") or (), part)]
    if started is None or not found:
        return dict.fromkeys(PAUSES)
    late = [p for p in found if p["t"] - p["ms"] / 1000.0 >= started]
    return {m: float(max((p["ms"] for p in late if p["what"] == kind), default=0.0)) for m, kind in PAUSES.items()}


def _started_ns(rows: Sequence[Row]) -> Optional[int]:
    return next((r["at_mono_ns"] for r in rows if r["kind"] == "marker" and r.get("stage") == STARTED), None)


def measured(rows: Sequence[Row], part: Part) -> Dict[str, Optional[float]]:
    started = _started_ns(rows)
    found = [s for s in report.samples(rows) if "procs" in s]
    sizes = [(s["mono_ns"], mb) for s in found if (mb := _charged(s, part)) is not None]
    settled = [mb for at, mb in sizes if started is not None and at >= started]
    return {"settled_mb": report.quantile(settled, 0.5), "peak_mb": max((mb for _, mb in sizes), default=None),
            "page_ins_per_s": _busiest(_page_ins(found, started, part)), **_longest_pauses(rows, part)}


def _verdict(value: Optional[float], limit: Optional[float]) -> str:
    if value is None:
        return NOT_RECORDED
    if limit is None:
        return NO_LIMIT
    return OVER if value > limit else WITHIN


def check(rows: Sequence[Row], parts: Sequence[Part]) -> List[Finding]:
    out = []
    for part in parts:
        got = measured(rows, part)
        out += [Finding(part.name, m, got[m], part.limits[m], _verdict(got[m], part.limits[m])) for m in MEASURES]
    return out


def unlisted(rows: Sequence[Row], parts: Sequence[Part]) -> List[str]:
    """Recorded roles that belong to no part: they count in the total only."""
    known = {role for part in parts for role in part.roles} | {SAMPLER}
    return sorted({_root(p["role"]) for s in report.samples(rows) for p in s.get("procs") or ()} - known)


def text(path: str, rows: Sequence[Row], parts: Sequence[Part]) -> str:
    found = check(rows, parts)
    body = [(f.part, MEASURES[f.measure], f.value, f.limit, f.verdict) for f in found
            if (f.value, f.limit) != (None, None)]
    over = sum(f.verdict == OVER for f in found)
    unjudged = sum(f.verdict in (NOT_RECORDED, NO_LIMIT) for f in found)
    others = ", ".join(unlisted(rows, parts)) or "none"
    return (report.table(path, ("part", "measure", "recorded", "limit", "verdict"), body)
            + f"  {over} over, {unjudged} not judged (a measure with no figure and no limit is not listed). Counted in the total only: {others}.\n"
              "  Page-ins are files read back, not swapping, which is counted for the whole machine only.\n")


def main(argv: Sequence[str]) -> int:
    """0 whatever it finds (report only); 2 when it could not look."""
    from backend.core import policy_file
    if not argv:
        print(__doc__)
        return 2
    failed = 0
    try:
        parts = parse(policy_file.section(SECTION))
    except ValueError as exc:
        print(f"memory_limits: {exc}", file=sys.stderr)
        return 2
    for path in argv:
        try:
            rows = report.load(path)
        except OSError as exc:
            print(f"memory_limits: {exc}", file=sys.stderr)
            failed = 2
            continue
        print(text(path, rows, parts))
    return failed


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

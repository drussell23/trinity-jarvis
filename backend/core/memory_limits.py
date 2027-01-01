"""memory_limits -- a memory recording held against the limits in the policy:
``python -m backend.core.memory_limits CAPTURE...``.

Step 10 of Memory Sovereign, report only: it says which part of JARVIS and O+V
went over its limit and changes nothing. A part is the sum of its processes'
charged memory (children included) in one sample. ``peak`` is its highest
sample, ``settled`` its median after start-up finished, over the samples it ran
in. What was not recorded is not judged: it never reads as within its limit.
"""
from __future__ import annotations

import sys
from typing import Any, Dict, List, Mapping, NamedTuple, Optional, Sequence, Tuple

from backend.core.sovereign_observer import report
from backend.core.sovereign_observer.processes import SAMPLER

SECTION = "memory_limits"
TOTAL = "total"
#: What the kernel marks when its start-up is done.
STARTED = "complete"
MEASURES = ("settled_mb", "peak_mb")
OVER, WITHIN, NO_LIMIT, NOT_RECORDED = "OVER", "within", "no limit set", "not recorded"

Row = Dict[str, Any]


class Part(NamedTuple):
    name: str
    roles: Tuple[str, ...]
    limits: Mapping[str, Optional[float]]


class Finding(NamedTuple):
    part: str
    measure: str
    mb: Optional[float]
    limit_mb: Optional[float]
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


def _charged(sample: Row, part: Part) -> Optional[float]:
    """The part's MB in one sample; None when it did not run, or a process of it could not be read."""
    sizes = [p.get("footprint_mb") for p in sample["procs"]
             if (_root(p["role"]) in part.roles if part.roles else p["role"] != SAMPLER)]
    return None if not sizes or None in sizes else float(sum(sizes))


def _started_ns(rows: Sequence[Row]) -> Optional[int]:
    return next((r["at_mono_ns"] for r in rows if r["kind"] == "marker" and r.get("stage") == STARTED), None)


def measured(rows: Sequence[Row], part: Part) -> Dict[str, Optional[float]]:
    started = _started_ns(rows)
    found = [(s["mono_ns"], _charged(s, part)) for s in report.samples(rows) if "procs" in s]
    sizes = [(at, mb) for at, mb in found if mb is not None]
    settled = [mb for at, mb in sizes if started is not None and at >= started]
    return {"settled_mb": report.quantile(settled, 0.5), "peak_mb": max((mb for _, mb in sizes), default=None)}


def _verdict(mb: Optional[float], limit: Optional[float]) -> str:
    if mb is None:
        return NOT_RECORDED
    if limit is None:
        return NO_LIMIT
    return OVER if mb > limit else WITHIN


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
    body = [(f.part, f.measure[:-3], f.mb, f.limit_mb, f.verdict) for f in found]
    over = sum(f.verdict == OVER for f in found)
    unjudged = sum(f.verdict in (NOT_RECORDED, NO_LIMIT) for f in found)
    others = ", ".join(unlisted(rows, parts)) or "none"
    return (report.table(path, ("part", "measure", "MB", "limit", "verdict"), body)
            + f"  {over} over, {unjudged} not judged. Counted in the total only: {others}.\n")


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

#!/usr/bin/env python3
"""Every shard's results, per machine pool, as one summary (Markdown), merged files and one verdict.

    python ci/public/report.py RESULTS_FOLDER

Writes RESULTS_FOLDER/records/ (base-results-<pool>.json and setup.json, the record a run of
main leaves for later runs) and RESULTS_FOLDER/coverage.json, and prints
the summary. Exits 1 when a file failed in some pool and not on the base there
(``branch_only`` or ``changed``), or when a shard's results are missing; otherwise 0.

coverage.json says, for the run as a whole, which files no pool could judge: a file is
judged where it passed (or flaked) on the base's side, since only there can a branch's
failure show; a file every pool saw failing on main is masked everywhere. A pool's carried
files (plan.json ``carried``: failing on main in every pool, not run again) are masked too, and
their main records are kept in the pool's record so the next run still knows them.
"""
from __future__ import annotations

import collections
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

BLOCKING = ("branch_only", "changed")
JUDGEABLE = ("passed", "flake", "branch_only", "changed")


def setups(folder: Path) -> Dict[str, float]:
    """Each pool's median setup time, from its shards."""
    found: Dict[str, List[float]] = collections.defaultdict(list)
    for path in folder.glob("result-*.json"):
        shard = json.loads(path.read_text())
        if shard.get("setup_s") is not None:
            found[shard.get("pool", "linux")].append(shard["setup_s"])
    return {pool: sorted(times)[len(times) // 2] for pool, times in found.items()}


def merged(folder: Path) -> Dict[str, List[Dict[str, Any]]]:
    pools: Dict[str, List[Dict[str, Any]]] = collections.defaultdict(list)
    for path in sorted(folder.glob("result-*.json")):
        shard = json.loads(path.read_text())
        pools[shard.get("pool", "linux")] += shard["results"]
    return {pool: sorted(results, key=lambda result: result["file"]) for pool, results in sorted(pools.items())}


def listed(title: str, results: List[Dict[str, Any]], show: int) -> List[str]:
    lines = ["", f"#### {title} ({len(results)})", ""]
    lines += [f"- `{result['file']}`: exit {result['exit']}, {len(result['bad'])} test(s) named" for result in results[:show]]
    return lines + ([f"- ... and {len(results) - show} more"] if len(results) > show else [])


def section(pool: str, results: List[Dict[str, Any]], expected: int, show: int = 40) -> List[str]:
    verdicts = collections.Counter(result["verdict"] for result in results)
    minutes = sum(result["seconds"] + result.get("base_seconds", 0.0) for result in results) / 60
    lines = ["", f"### {pool}: {len(results)} of {expected} test files judged, {minutes:.0f} machine-minutes", ""]
    lines += [f"- {verdict}: {count}" for verdict, count in verdicts.most_common()]
    for verdict in BLOCKING + ("flake",):
        found = [result for result in results if result["verdict"] == verdict]
        lines += listed(verdict, found, show) if found else []
    slow = sorted(results, key=lambda result: -result["seconds"])[:5]
    return lines + ["", "Slowest: " + ", ".join(f"`{r['file']}` {r['seconds']:.0f} s" for r in slow)]


def coverage(pools: Dict[str, List[Dict[str, Any]]], planned: List[str],
             carried: Dict[str, List[Dict[str, Any]]]) -> Dict[str, Any]:
    judged = {result["file"] for results in pools.values() for result in results if result["verdict"] in JUDGEABLE}
    seen = {result["file"] for results in pools.values() for result in results}
    seen |= {result["file"] for results in carried.values() for result in results}
    return {"planned_files": len(planned), "files_with_results": len(seen),
            "missing_results": sorted(set(planned) - seen),
            "masked_everywhere": sorted(seen - judged),
            "by_pool": {pool: len(results) for pool, results in pools.items()}}


def main() -> int:
    folder = Path(sys.argv[1])
    pools = merged(folder)
    plan = json.loads((folder / "plan.json").read_text()) if (folder / "plan.json").is_file() else {"files": {}, "jobs": []}
    expected = collections.Counter(job["pool"] for job in plan["jobs"] for _ in plan["files"][job["shard"]])
    planned = sorted({path for files in plan["files"].values() for path in files})
    lines = ["## Test files by machine pool"]
    records = folder / "records"
    records.mkdir(exist_ok=True)
    carried = plan.get("carried", {})
    for pool, results in pools.items():
        # A file this run ran is recorded by this run; a carried one keeps main's earlier record.
        by_file = {**{result["file"]: result for result in carried.get(pool, [])},
                   **{result["file"]: result for result in results}}
        kept = [by_file[path] for path in sorted(by_file)]
        (records / f"base-results-{pool}.json").write_text(json.dumps(kept, indent=1))
        lines += section(pool, results, expected.get(pool, len(results)))
        lines += [f"- carried, not run (failing on main in every pool): {len(carried[pool])}"] if carried.get(pool) else []
    setup = setups(folder)
    (records / "setup.json").write_text(json.dumps(setup, indent=1))
    cover = coverage(pools, planned, carried)
    (folder / "coverage.json").write_text(json.dumps(cover, indent=1))
    lines += ["", "### Coverage", "", f"- planned files: {cover['planned_files']}, with results: {cover['files_with_results']}",
              f"- masked in every pool (failing on main wherever they ran): {len(cover['masked_everywhere'])}",
              f"- routing: `{json.dumps(plan.get('routing', {}))}`",
              f"- machines: `{json.dumps(plan.get('machines', {}))}`, predicted finish (s): `{json.dumps(plan.get('predicted_s', {}))}`",
              f"- measured setup (s, median): `{json.dumps(setup)}`"]
    print("\n".join(lines))
    short = any(len(results) != expected.get(pool, 0) for pool, results in pools.items()) or set(expected) - set(pools)
    return 1 if short or any(r["verdict"] in BLOCKING for results in pools.values() for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())

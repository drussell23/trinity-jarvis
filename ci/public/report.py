#!/usr/bin/env python3
"""Every shard's results as one summary (Markdown), one merged file and one verdict.

    python ci/public/report.py RESULTS_FOLDER

Writes RESULTS_FOLDER/merged.json and RESULTS_FOLDER/timings.json and prints the
summary. Exits 1 when a file failed here and not on the base (``branch_only``
or ``changed``), or when a shard's results are missing; otherwise 0. A run with
no base to compare against reports and exits 0.
"""
from __future__ import annotations

import collections
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

BLOCKING = ("branch_only", "changed")


def merged(folder: Path) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    for path in sorted(folder.glob("result-*.json")):
        results += json.loads(path.read_text())["results"]
    return sorted(results, key=lambda result: result["file"])


def listed(title: str, results: List[Dict[str, Any]], show: int) -> List[str]:
    lines = ["", f"### {title} ({len(results)})", ""]
    lines += [f"- `{result['file']}`: exit {result['exit']}, {len(result['bad'])} test(s) named" for result in results[:show]]
    return lines + ([f"- ... and {len(results) - show} more"] if len(results) > show else [])


def summary(results: List[Dict[str, Any]], expected: int, show: int = 40) -> str:
    verdicts = collections.Counter(result["verdict"] for result in results)
    minutes = sum(result["seconds"] + result.get("base_seconds", 0.0) for result in results) / 60
    lines = [f"## {len(results)} of {expected} test files judged, {minutes:.0f} machine-minutes", ""]
    lines += [f"- {verdict}: {count}" for verdict, count in verdicts.most_common()]
    for verdict in BLOCKING + ("flake",):
        found = [result for result in results if result["verdict"] == verdict]
        lines += listed(verdict, found, show) if found else []
    slow = sorted(results, key=lambda result: -result["seconds"])[:10]
    return "\n".join(lines + ["", "### Slowest files", ""] + [f"- `{r['file']}` {r['seconds']:.0f} s" for r in slow])


def main() -> int:
    folder = Path(sys.argv[1])
    results = merged(folder)
    plan = folder / "plan.json"
    expected = sum(len(files) for files in json.loads(plan.read_text())["files"].values()) if plan.is_file() else len(results)
    (folder / "merged.json").write_text(json.dumps(results, indent=1))
    (folder / "timings.json").write_text(json.dumps({result["file"]: result["seconds"] for result in results}, indent=1))
    print(summary(results, expected))
    blocked = any(result["verdict"] in BLOCKING for result in results) or len(results) != expected
    return 1 if blocked else 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Every shard's results as one summary (Markdown) and one merged file.

    python ci/public/report.py RESULTS_FOLDER

Writes RESULTS_FOLDER/merged.json and RESULTS_FOLDER/timings.json, prints the
summary, and exits 0: a comparison of two runs decides pass or fail, not one run.
"""
from __future__ import annotations

import collections
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

EXITS = {0: "passed", 1: "tests failed", 2: "interrupted or collection error", 3: "internal error", 4: "usage error",
         5: "no tests collected", -1: "timed out"}


def merged(folder: Path) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    for path in sorted(folder.glob("result-*.json")):
        results += json.loads(path.read_text())["results"]
    return sorted(results, key=lambda result: result["file"])


def summary(results: List[Dict[str, Any]], show: int = 40) -> str:
    kinds = collections.Counter(EXITS.get(result["exit"], f"exit {result['exit']}") for result in results)
    lines = [f"## {len(results)} test files, {sum(result['seconds'] for result in results) / 60:.0f} machine-minutes", ""]
    lines += [f"- {kind}: {count}" for kind, count in kinds.most_common()]
    slow = sorted(results, key=lambda result: -result["seconds"])[:10]
    lines += ["", "### Slowest files", ""] + [f"- `{result['file']}` {result['seconds']:.0f} s" for result in slow]
    bad = [result for result in results if result["exit"] != 0]
    lines += ["", f"### Files that did not pass ({len(bad)}; first {show})", ""]
    lines += [f"- `{result['file']}`: {EXITS.get(result['exit'], result['exit'])}, {len(result['bad'])} test(s) named"
              for result in bad[:show]]
    return "\n".join(lines)


def main() -> None:
    folder = Path(sys.argv[1])
    results = merged(folder)
    (folder / "merged.json").write_text(json.dumps(results, indent=1))
    (folder / "timings.json").write_text(json.dumps({result["file"]: result["seconds"] for result in results}, indent=1))
    print(summary(results))


if __name__ == "__main__":
    main()

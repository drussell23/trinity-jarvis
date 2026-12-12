#!/usr/bin/env python3
"""Split the test files into shards for the public test workflow.

    python ci/public/plan_shards.py --shards N [--timings FILE] [--only FILE] [--changed-against COMMIT]

Prints one JSON object: ``{"shards": [0, 1, ...], "files": {"0": [...], ...}}``.
With a timings file (``{"path": seconds}``, written by an earlier run) the files
are packed longest first onto the lightest shard; a file with no timing takes
the median. Without one every file weighs the same.
"""
from __future__ import annotations

import argparse
import json
import statistics
import subprocess
from pathlib import Path
from typing import Dict, List


def test_files() -> List[str]:
    """Every tracked test file, as pytest's own discovery names them."""
    listed = subprocess.run(["git", "ls-files", "tests", "test_*.py"], check=True, capture_output=True, text=True)
    return sorted(path for path in listed.stdout.splitlines()
                  if Path(path).name.startswith("test_") and path.endswith(".py"))


def changed_tests(ref: str) -> List[str]:
    """Test files this tree adds or changes against the tree at *ref*: a branch's own
    tests are always run, whether or not the listed set names them."""
    listed = subprocess.run(["git", "diff", "--name-only", "--diff-filter=AMR", ref, "HEAD", "--", "tests", "test_*.py"],
                            check=True, capture_output=True, text=True)
    return [path for path in listed.stdout.splitlines() if Path(path).name.startswith("test_") and path.endswith(".py")]


def weights(files: List[str], timings: Dict[str, float]) -> Dict[str, float]:
    known = [timings[path] for path in files if path in timings]
    usual = statistics.median(known) if known else 1.0
    return {path: float(timings.get(path, usual)) for path in files}


def pack(files: List[str], weight: Dict[str, float], shards: int) -> Dict[str, List[str]]:
    """Longest first, each onto the shard that is lightest so far."""
    loads = [0.0] * shards
    packed: Dict[str, List[str]] = {str(shard): [] for shard in range(shards)}
    for path in sorted(files, key=lambda path: (-weight[path], path)):
        lightest = loads.index(min(loads))
        packed[str(lightest)].append(path)
        loads[lightest] += weight[path]
    return packed


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--shards", type=int, required=True)
    parser.add_argument("--timings", default="")
    parser.add_argument("--only", default="", help="a file listing the test files to run, one per line")
    parser.add_argument("--changed-against", default="", help="a commit: test files changed against it are added")
    args = parser.parse_args()
    files = test_files()
    if args.only:
        wanted = set(Path(args.only).read_text().split())
        wanted |= set(changed_tests(args.changed_against)) if args.changed_against else set()
        files = [path for path in files if path in wanted]
    timings = json.loads(Path(args.timings).read_text()) if args.timings and Path(args.timings).is_file() else {}
    packed = pack(files, weights(files, timings), max(1, args.shards))
    print(json.dumps({"shards": [int(shard) for shard in packed if packed[shard]], "files": packed}))


if __name__ == "__main__":
    main()

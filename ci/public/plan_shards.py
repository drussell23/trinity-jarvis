#!/usr/bin/env python3
"""Split the test files into shards, per machine pool, for the public test workflow.

    python ci/public/plan_shards.py --only FILE [--changed-against COMMIT] [--records FOLDER]

Prints one JSON object::

    {"jobs": [{"shard": "linux-0", "pool": "linux", "runner": "ubuntu-latest"}, ...],
     "files": {"linux-0": [...], ...},
     "routing": {"macos": {"<reason>": <count>, ...}}}

Each pool in policy.json says which files it runs (``runs``):

    all               every listed file
    unjudged_by:POOL  the files POOL cannot judge: listed files that did not pass there on
                      main (failed, timed out, or skipped a test); any tracked test file whose
                      source declares a part POOL cannot make (``unjudged_markers``), listed
                      or not, since the list was drawn for POOL; and a branch's own added or
                      changed tests

POOL's main record (``<records>/base-results-<POOL>.json``) says what did not pass; with
no record only the markers and the branch's own tests decide. Within a pool the files
are packed longest first onto the lightest shard, by ``timings-<pool>.json`` when there
is one; a file with no timing takes the median.
"""
from __future__ import annotations

import argparse
import json
import statistics
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

HERE = Path(__file__).parent
POLICY = HERE / "policy.json"


def test_files() -> List[str]:
    """Every tracked test file, as pytest's own discovery names them."""
    listed = subprocess.run(["git", "ls-files", "tests", "test_*.py"], check=True, capture_output=True, text=True)
    return sorted(path for path in listed.stdout.splitlines()
                  if Path(path).name.startswith("test_") and path.endswith(".py"))


def changed_tests(ref: str) -> List[str]:
    """Test files this tree adds or changes against the tree at *ref*: a branch's own
    tests are always run, whether or not the listed set names them."""
    if not ref:
        return []
    listed = subprocess.run(["git", "diff", "--name-only", "--diff-filter=AMR", ref, "HEAD", "--", "tests", "test_*.py"],
                            check=True, capture_output=True, text=True)
    return [path for path in listed.stdout.splitlines() if Path(path).name.startswith("test_") and path.endswith(".py")]


def record(folder: str, pool: str) -> Optional[Dict[str, Dict[str, Any]]]:
    """*pool*'s results on main, by file; None when there is no record."""
    path = Path(folder or ".") / f"base-results-{pool}.json"
    if not path.is_file():
        return None
    return {result["file"]: result for result in json.loads(path.read_text())}


def unjudged(files: List[str], other: Optional[Dict[str, Dict[str, Any]]], markers: List[str],
             own: Set[str]) -> Dict[str, str]:
    """The files the other pool cannot judge, each with the reason."""
    reasons: Dict[str, str] = {}
    for path in files:
        result = (other or {}).get(path)
        if result is not None and result["exit"] != 0:
            reasons[path] = "did not pass on main"
        elif result is not None and result.get("skipped", 0):
            reasons[path] = "skipped tests on main"
        elif any(marker in (Path(path).read_text(errors="replace") if Path(path).is_file() else "") for marker in markers):
            reasons[path] = "declares a part it cannot make"
        elif path in own:
            reasons[path] = "the branch's own test"
    return reasons


def weights(files: List[str], timings: Dict[str, float]) -> Dict[str, float]:
    known = [timings[path] for path in files if path in timings]
    usual = statistics.median(known) if known else 1.0
    return {path: float(timings.get(path, usual)) for path in files}


def pack(files: List[str], weight: Dict[str, float], shards: int) -> List[List[str]]:
    """Longest first, each onto the shard that is lightest so far."""
    loads = [0.0] * shards
    packed: List[List[str]] = [[] for _ in range(shards)]
    for path in sorted(files, key=lambda path: (-weight[path], path)):
        lightest = loads.index(min(loads))
        packed[lightest].append(path)
        loads[lightest] += weight[path]
    return [shard for shard in packed if shard]


def pool_files(spec: Dict[str, Any], files: List[str], every: List[str], args: argparse.Namespace,
               policy: Dict[str, Any]) -> Dict[str, str]:
    """The files a pool runs, each with why: *files* is the listed set, *every* every tracked test file."""
    if spec["runs"] == "all":
        return {path: "listed" for path in files}
    other = spec["runs"].split(":", 1)[1]
    candidates = sorted(set(files) | {path for path in every if path not in files and marked(path, policy)})
    return unjudged(candidates, record(args.records, other), policy["unjudged_markers"],
                    set(changed_tests(args.changed_against)))


def marked(path: str, policy: Dict[str, Any]) -> bool:
    source = Path(path).read_text(errors="replace") if Path(path).is_file() else ""
    return any(marker in source for marker in policy["unjudged_markers"])


def plan(policy: Dict[str, Any], files: List[str], every: List[str], args: argparse.Namespace) -> Dict[str, Any]:
    jobs: List[Dict[str, str]] = []
    shards: Dict[str, List[str]] = {}
    routing: Dict[str, Dict[str, int]] = {}
    for name, spec in policy["pools"].items():
        chosen = pool_files(spec, files, every, args, policy)
        routing[name] = {why: list(chosen.values()).count(why) for why in sorted(set(chosen.values()))}
        timings_file = HERE / f"timings-{name}.json"
        timings = json.loads(timings_file.read_text()) if timings_file.is_file() else {}
        for index, shard in enumerate(pack(sorted(chosen), weights(sorted(chosen), timings), max(1, spec["shards"]))):
            key = f"{name}-{index}"
            jobs.append({"shard": key, "pool": name, "runner": spec["runner"]})
            shards[key] = shard
    return {"jobs": jobs, "files": shards, "routing": routing}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--only", default="", help="a file listing the test files to run, one per line")
    parser.add_argument("--changed-against", default="", help="a commit: test files changed against it are added")
    parser.add_argument("--records", default="", help="a folder holding base-results-<pool>.json from main")
    args = parser.parse_args()
    every = test_files()
    files = every
    if args.only:
        wanted = set(Path(args.only).read_text().split()) | set(changed_tests(args.changed_against))
        files = [path for path in every if path in wanted]
    print(json.dumps(plan(json.loads(POLICY.read_text()), files, every, args)))


if __name__ == "__main__":
    main()

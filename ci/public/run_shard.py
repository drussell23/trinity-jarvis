#!/usr/bin/env python3
"""Run one shard's test files, one pytest process per file, and judge each failure.

    python ci/public/run_shard.py --plan plan.json --shard N --out result-N.json [--base FOLDER]

Each worker runs in its own copy of the tree. A file that fails is run again and,
when a base tree is given, in the base tree on this same machine. The verdicts:

    passed        it passed
    flake         it failed, then passed when run again (also: in any later pair)
    pre_existing  the base fails too, with every failure this tree has: the same test
                  and the same kind of exception (by the base's own recorded run when
                  there is one, else by running it here)
    changed       the base fails too, but this tree has a failure the base does not
    branch_only   the base passes (or has no such file) and this tree fails every time,
                  through policy.json's settle_pairs further pairs of runs
    failed        it failed twice and there is no base to ask

The step itself always succeeds: the report job decides the run.
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional

POLICY = Path(__file__).with_name("policy.json")
# A failing test's signature: its id and the kind of exception, as pytest's short summary
# gives them ("FAILED tests/x.py::test_y - AssertionError: ..."). Two trees fail the same
# way only when the signatures match, not merely the file or the test.
BAD = re.compile(r"^(?:FAILED|ERROR) (\S+)(?: - ([A-Za-z_][\w.]*))?", re.M)
COLOUR = re.compile(r"\x1b\[[0-9;]*m")


def one(path: str, policy: Dict[str, Any], root: Path) -> Dict[str, Any]:
    """One file in its own pytest process, in the tree at *root*."""
    command = [sys.executable, "-m", "pytest", path, "-q", "-rfE", "-p", "no:cacheprovider",
               "--color=no", f"--timeout={policy['test_timeout_s']}"]
    started = time.monotonic()
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=policy["file_timeout_s"], cwd=root)
        code, output = done.returncode, COLOUR.sub("", done.stdout + done.stderr)
    except subprocess.TimeoutExpired as late:
        code, output = -1, COLOUR.sub("", str(late.stdout or ""))
    return {"file": path, "exit": code, "seconds": round(time.monotonic() - started, 2),
            "bad": sorted({f"{found.group(1)} - {found.group(2) or '?'}" for found in BAD.finditer(output)}),
            "tail": output[-1500:] if code else ""}


def against_base(first: Dict[str, Any], again: Dict[str, Any], base: Optional[Dict[str, Any]]) -> str:
    """The verdict for a file that failed twice, given what the base did."""
    if base is None or base["exit"] == 0:
        return "branch_only"
    new = (set(first["bad"]) | set(again["bad"])) - set(base["bad"])
    worse = base["exit"] != -1 and -1 in (first["exit"], again["exit"])
    return "changed" if new or worse else "pre_existing"


def settled(path: str, policy: Dict[str, Any], trees: "Trees", seen: List[Dict[str, Any]],
            base_seen: List[Dict[str, Any]]) -> str:
    """A failure the base does not seem to have, run in pairs until it is one thing or the other.

    Each pair is this tree, then the base. This tree passing once makes it a flake; the base
    showing every signature this tree showed makes it pre-existing; only a failure that
    survives every pair while the base never shows it is the branch's.
    """
    for _ in range(policy["settle_pairs"]):
        seen.append(one(path, policy, trees.head))
        if seen[-1]["exit"] == 0:
            return "flake"
        base_seen.append(one(path, policy, trees.base))
        ours = set().union(*(run["bad"] for run in seen))
        theirs = set().union(*(run["bad"] for run in base_seen))
        if ours <= theirs and any(run["exit"] != 0 for run in base_seen):
            return "pre_existing"
    return against_base(seen[0], seen[-1], base_seen[-1] if all(run["exit"] != 0 for run in base_seen) else None)


def judged(path: str, policy: Dict[str, Any], trees: "Trees", recorded: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """One file's result with its verdict."""
    first = one(path, policy, trees.head)
    if first["exit"] == 0:
        return {**first, "verdict": "passed"}
    known = recorded.get(path)
    if known and known["exit"] != 0 and against_base(first, first, known) == "pre_existing":
        return {**first, "verdict": "pre_existing", "judged_by": "recorded"}
    again = first if first["exit"] == -1 else one(path, policy, trees.head)      # a timeout is not waited for twice
    if again["exit"] == 0:
        return {**first, "verdict": "flake"}
    if trees.base is None:
        return {**first, "verdict": "failed"}
    if not (trees.base / path).is_file():
        return {**first, "verdict": "branch_only", "judged_by": "new file"}
    on_base = one(path, policy, trees.base)
    verdict = against_base(first, again, on_base)
    runs, base_runs = [first, again], [on_base]
    if verdict != "pre_existing" and first["exit"] != -1:
        verdict = settled(path, policy, trees, runs, base_runs)
    return {**first, "verdict": verdict, "judged_by": "run", "runs": len(runs), "base_runs": len(base_runs),
            "base_exit": on_base["exit"], "base_bad": sorted(set().union(*(run["bad"] for run in base_runs))),
            "base_seconds": round(sum(run["seconds"] for run in base_runs), 2)}


class Trees:
    """One worker's own copy of this tree and of the base tree.

    Test files run side by side, and a test may write state inside its tree (the suite's own
    guard reports a tree that changed under a test). A copy per worker keeps one file's
    writes out of another's sight, as the suite expects.
    """

    def __init__(self, head: Path, base: Optional[Path]) -> None:
        self.head, self.base = head, base

    @classmethod
    def copies(cls, count: int, head: Path, base: Optional[Path], into: Path) -> "queue.Queue[Trees]":
        ready: "queue.Queue[Trees]" = queue.Queue()
        for index in range(count):
            mine = [into / f"head-{index}", into / f"base-{index}" if base else None]
            for source, copy in zip((head, base), mine):
                if copy is not None:
                    subprocess.run(["cp", "-R", str(source), str(copy)], check=True)
            ready.put(cls(mine[0], mine[1]))
        return ready


def in_own_trees(path: str, policy: Dict[str, Any], ready: "queue.Queue[Trees]",
                 recorded: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    trees = ready.get()
    try:
        return judged(path, policy, trees, recorded)
    finally:
        ready.put(trees)


def recorded_results(location: str) -> Dict[str, Dict[str, Any]]:
    """What the base did in its own run, by file; nothing when there is no record."""
    path = Path(location) if location else None
    if not path or not path.is_file():
        return {}
    return {result["file"]: result for result in json.loads(path.read_text())}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--plan", required=True)
    parser.add_argument("--shard", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--base", default="", help="a folder holding the base tree, to judge failures against")
    parser.add_argument("--base-results", default="", help="the base's own recorded results (merged.json), if any")
    parser.add_argument("--work", required=True, help="an empty folder outside the workspace for the workers' tree copies")
    args = parser.parse_args()
    policy = json.loads(POLICY.read_text())
    base = Path(args.base).resolve() if args.base else None
    files: List[str] = json.loads(Path(args.plan).read_text())["files"][str(args.shard)]
    recorded = recorded_results(args.base_results) if base else {}
    workers = os.cpu_count() or 2
    ready = Trees.copies(workers, Path.cwd(), base, Path(args.work))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(lambda path: in_own_trees(path, policy, ready, recorded), files))
    Path(args.out).write_text(json.dumps({"shard": args.shard, "base": bool(base), "results": results}, indent=1))
    passed = sum(1 for result in results if result["verdict"] == "passed")
    print(f"shard {args.shard}: {passed}/{len(results)} files passed")


if __name__ == "__main__":
    main()

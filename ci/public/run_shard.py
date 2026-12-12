#!/usr/bin/env python3
"""Run one shard's test files, one pytest process per file, and judge each failure.

    python ci/public/run_shard.py --plan plan.json --shard N --out result-N.json [--base FOLDER]

A file that fails is run again here and, when a base tree is given, in the base
tree on this same machine. The verdicts:

    passed        it passed
    flake         it failed, then passed when run again
    pre_existing  the base fails too, with every failure this tree has: the same test
                  and the same kind of exception (by the base's own recorded run when
                  there is one, else by running it here)
    changed       the base fails too, but this tree has a failure the base does not
    branch_only   the base passes (or has no such file) and this tree fails twice
    failed        it failed twice and there is no base to ask

The step itself always succeeds: the report job decides the run.
"""
from __future__ import annotations

import argparse
import json
import os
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


def judged(path: str, policy: Dict[str, Any], head: Path, base: Optional[Path],
           recorded: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """One file's result with its verdict."""
    first = one(path, policy, head)
    if first["exit"] == 0:
        return {**first, "verdict": "passed"}
    known = recorded.get(path)
    if known and known["exit"] != 0 and against_base(first, first, known) == "pre_existing":
        return {**first, "verdict": "pre_existing", "judged_by": "recorded"}
    again = first if first["exit"] == -1 else one(path, policy, head)      # a timeout is not waited for twice
    if again["exit"] == 0:
        return {**first, "verdict": "flake"}
    if base is None:
        return {**first, "verdict": "failed"}
    on_base = one(path, policy, base) if (base / path).is_file() else None
    return {**first, "verdict": against_base(first, again, on_base), "judged_by": "run",
            "base_exit": on_base["exit"] if on_base else None, "base_bad": on_base["bad"] if on_base else [],
            "base_seconds": on_base["seconds"] if on_base else 0.0}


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
    args = parser.parse_args()
    policy = json.loads(POLICY.read_text())
    base = Path(args.base).resolve() if args.base else None
    files: List[str] = json.loads(Path(args.plan).read_text())["files"][str(args.shard)]
    recorded = recorded_results(args.base_results) if base else {}
    with ThreadPoolExecutor(max_workers=os.cpu_count() or 2) as pool:
        results = list(pool.map(lambda path: judged(path, policy, Path.cwd(), base, recorded), files))
    Path(args.out).write_text(json.dumps({"shard": args.shard, "base": bool(base), "results": results}, indent=1))
    passed = sum(1 for result in results if result["verdict"] == "passed")
    print(f"shard {args.shard}: {passed}/{len(results)} files passed")


if __name__ == "__main__":
    main()

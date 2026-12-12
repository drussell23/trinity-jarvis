#!/usr/bin/env python3
"""Run one shard's test files, one pytest process per file, and write what each did.

    python ci/public/run_shard.py --plan plan.json --shard N --out result-N.json

A file's result is its exit code, how long it took and the tests that failed or
errored (by id). The step itself always succeeds: the report job judges.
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
from typing import Any, Dict, List

POLICY = Path(__file__).with_name("policy.json")
BAD = re.compile(r"^(FAILED|ERROR) (\S+)", re.M)
COLOUR = re.compile(r"\x1b\[[0-9;]*m")


def one(path: str, policy: Dict[str, Any]) -> Dict[str, Any]:
    """One file in its own pytest process."""
    command = [sys.executable, "-m", "pytest", path, "-q", "-rfE", "-p", "no:cacheprovider",
               "--color=no", f"--timeout={policy['test_timeout_s']}"]
    started = time.monotonic()
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=policy["file_timeout_s"])
        code, output = done.returncode, COLOUR.sub("", done.stdout + done.stderr)
    except subprocess.TimeoutExpired as late:
        code, output = -1, str(late.stdout or "")
    return {"file": path, "exit": code, "seconds": round(time.monotonic() - started, 2),
            "bad": sorted({found.group(2) for found in BAD.finditer(output)}), "tail": output[-1500:] if code else ""}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--plan", required=True)
    parser.add_argument("--shard", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    policy = json.loads(POLICY.read_text())
    files: List[str] = json.loads(Path(args.plan).read_text())["files"][str(args.shard)]
    with ThreadPoolExecutor(max_workers=os.cpu_count() or 2) as pool:
        results = list(pool.map(lambda path: one(path, policy), files))
    Path(args.out).write_text(json.dumps({"shard": args.shard, "results": results}, indent=1))
    passed = sum(1 for result in results if result["exit"] == 0)
    print(f"shard {args.shard}: {passed}/{len(results)} files passed")


if __name__ == "__main__":
    main()

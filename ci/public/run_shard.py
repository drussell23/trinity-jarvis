#!/usr/bin/env python3
"""Run one shard's test files, one pytest process per file, and judge each failure.

    python ci/public/run_shard.py --plan plan.json --shard POOL-N --out result-POOL-N.json --head FOLDER [--base FOLDER]

Each worker runs in its own copy of the tree. A file that fails there, and that the
base's record does not explain, is judged in a new pair of copies (this tree and the
base tree, built the same way) that nothing else has run in. The verdicts:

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
import contextlib
import json
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

POLICY = Path(__file__).with_name("policy.json")
# A failing test's signature: its id and the kind of exception, as pytest's short summary
# gives them ("FAILED tests/x.py::test_y - AssertionError: ..."). Two trees fail the same
# way only when the signatures match, not merely the file or the test.
BAD = re.compile(r"^(?:FAILED|ERROR) (\S+)(?: - ([A-Za-z_][\w.]*))?", re.M)
# The whole short-summary line, message included, kept per failing test so a failure can be
# sorted by its cause without the file's full output (which is cut to its last part).
SAID = re.compile(r"^(?:FAILED|ERROR) (\S+)(?: - (.*))?$", re.M)
COLOUR = re.compile(r"\x1b\[[0-9;]*m")
SKIPPED = re.compile(r"(\d+) skipped")


# Runs pytest exactly as ``python -m pytest`` would, after arming faulthandler's watchdog thread:
# at the given second it writes every thread's stack to stderr and lets the process go on. No
# signal is involved, so nothing is aborted and no crash report is written; and it covers a hang
# outside any test (collection, teardown, interpreter exit), which pytest's own timeouts do not.
HANG_WATCH = ("import faulthandler, runpy, sys; faulthandler.dump_traceback_later(float(sys.argv.pop(1)), exit=False); "
              "sys.argv[0] = 'pytest'; runpy.run_module('pytest', run_name='__main__', alter_sys=True)")


def pytest_run(arguments: List[str], root: Path, env: Dict[str, str], policy: Dict[str, Any]) -> Tuple[int, str]:
    """pytest with *arguments*, in its own process group. Every thread's stack is written
    ``hang_dump_lead_s`` before ``file_timeout_s``; a file still running at the timeout is
    asked to stop (SIGTERM), then, after ``stop_grace_s``, stopped (SIGKILL). Exit -1 then."""
    dump_at = max(1.0, policy["file_timeout_s"] - policy["hang_dump_lead_s"])
    child = subprocess.Popen([sys.executable, "-c", HANG_WATCH, str(dump_at), *arguments], cwd=root, env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
    try:
        output, _ = child.communicate(timeout=policy["file_timeout_s"])
        return child.returncode, output
    except subprocess.TimeoutExpired:
        for stop in (signal.SIGTERM, signal.SIGKILL):
            os.killpg(child.pid, stop)
            try:
                output, _ = child.communicate(timeout=policy["stop_grace_s"])
                break
            except subprocess.TimeoutExpired:
                output = ""
        return -1, "--- still running at the file timeout (stacks above the marker) ---\n" + (output or "")


def one(path: str, policy: Dict[str, Any], root: Path) -> Dict[str, Any]:
    """One file in its own pytest process, in the tree at *root*, with its pool's environment."""
    arguments = [path, "-q", "-rfE", "-p", "no:cacheprovider", "--color=no", f"--timeout={policy['test_timeout_s']}"]
    started = time.monotonic()
    code, raw = pytest_run(arguments, root, {**os.environ, **policy["pool_env"]}, policy)
    output = COLOUR.sub("", raw)
    last = output.rstrip().splitlines()[-1] if output.strip() else ""
    return {"file": path, "exit": code, "seconds": round(time.monotonic() - started, 2),
            "bad": sorted({f"{found.group(1)} - {found.group(2) or '?'}" for found in BAD.finditer(output)}),
            "said": {found.group(1): (found.group(2) or "")[:policy["said_chars"]] for found in SAID.finditer(output)},
            "skipped": sum(int(found.group(1)) for found in SKIPPED.finditer(last)),
            "tail": output[-policy["tail_chars"]:] if code else ""}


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


def suspected(path: str, policy: Dict[str, Any], clean: "Trees", first: Dict[str, Any]) -> Dict[str, Any]:
    """The verdict for a file that failed and that the base's record does not explain.

    Every further run is in *clean*, a pair of trees nothing else has run in, so the two
    sides differ in their files and in nothing else; the first run, in a tree other files
    had already run in, only raised the suspicion and is not part of the judgement.
    """
    again = first if first["exit"] == -1 else one(path, policy, clean.head)      # a timeout is not waited for twice
    if again["exit"] == 0:
        return {"verdict": "flake"}
    if clean.base is None:
        return {"verdict": "failed"}
    if not (clean.base / path).is_file():
        return {"verdict": "branch_only", "judged_by": "new file"}
    on_base = one(path, policy, clean.base)
    verdict = against_base(again, again, on_base)
    runs, base_runs = [again], [on_base]
    if verdict != "pre_existing" and first["exit"] != -1:
        verdict = settled(path, policy, clean, runs, base_runs)
    return {"verdict": verdict, "judged_by": "run", "runs": len(runs), "base_runs": len(base_runs),
            "clean_bad": sorted(set().union(*(run["bad"] for run in runs))), "base_exit": on_base["exit"],
            "base_bad": sorted(set().union(*(run["bad"] for run in base_runs))),
            "base_seconds": round(sum(run["seconds"] for run in base_runs), 2)}


def judged(path: str, policy: Dict[str, Any], trees: "Trees", recorded: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """One file's result with its verdict."""
    first = one(path, policy, trees.head)
    if first["exit"] == 0:
        return {**first, "verdict": "passed"}
    known = recorded.get(path)
    if known and known["exit"] != 0 and against_base(first, first, known) == "pre_existing":
        return {**first, "verdict": "pre_existing", "judged_by": "recorded"}
    with trees.fresh() as clean:
        return {**first, **suspected(path, policy, clean, first)}


class Trees:
    """One worker's own copy of this tree and of the base tree, both built the same way.

    Test files run side by side, and a test may write state inside its tree (the suite's own
    guard reports a tree that changed under a test). A copy per worker keeps one file's
    writes out of another's sight, as the suite expects.
    """

    def __init__(self, sources: Tuple[Path, Optional[Path]], folder: Path) -> None:
        self.sources, self.folder = sources, folder
        self.head, self.base = folder / "head", folder / "base" if sources[1] else None
        folder.mkdir(parents=True, exist_ok=True)
        for source, copy in zip(sources, (self.head, self.base)):
            if copy is not None:
                subprocess.run(["cp", "-R", str(source), str(copy)], check=True)

    @contextlib.contextmanager
    def fresh(self) -> Iterator["Trees"]:
        """A new copy of both trees for judging one file, removed afterwards."""
        folder = Path(tempfile.mkdtemp(dir=self.folder))
        try:
            yield Trees(self.sources, folder / "pair")
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    @classmethod
    def copies(cls, count: int, sources: Tuple[Path, Optional[Path]], into: Path) -> "queue.Queue[Trees]":
        ready: "queue.Queue[Trees]" = queue.Queue()
        for index in range(count):
            ready.put(cls(sources, into / f"worker-{index}"))
        return ready


def in_own_trees(path: str, policy: Dict[str, Any], ready: "queue.Queue[Trees]",
                 recorded: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    trees = ready.get()
    began = time.monotonic()
    try:
        result = judged(path, policy, trees, recorded)
        # The file's whole time on its worker (readying its trees, starting it, its runs): over
        # the tests' wall time, how many files truly ran at once (report.py).
        return {**result, "file_wall_s": round(time.monotonic() - began, 2)}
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
    parser.add_argument("--head", required=True, help="a folder holding this tree, outside the workspace")
    parser.add_argument("--base", default="", help="a folder holding the base tree, to judge failures against")
    parser.add_argument("--base-results", default="", help="the base's own recorded results (merged.json), if any")
    parser.add_argument("--work", required=True, help="an empty folder outside the workspace for the workers' tree copies")
    args = parser.parse_args()
    pool = args.shard.rsplit("-", 1)[0]
    policy = json.loads(POLICY.read_text())
    policy["pool_env"] = policy["pools"][pool]["env"]
    base = Path(args.base).resolve() if args.base else None
    files: List[str] = json.loads(Path(args.plan).read_text())["files"][str(args.shard)]
    recorded = recorded_results(args.base_results) if base else {}
    workers = os.cpu_count() or 2
    ready = Trees.copies(workers, (Path(args.head).resolve(), base), Path(args.work))
    started = time.time()
    with ThreadPoolExecutor(max_workers=workers) as workers_pool:
        results = list(workers_pool.map(lambda path: in_own_trees(path, policy, ready, recorded), files))
    # Setup: from the job's start (JOB_STARTED, set by its first step) to its first test.
    began = float(os.environ.get("JOB_STARTED") or 0)
    setup_s = round(started - began, 1) if began else None
    # The tests' own wall time: with each file's whole time, how many files truly ran at once.
    tests_s = round(time.time() - started, 1)
    Path(args.out).write_text(json.dumps({"shard": args.shard, "pool": pool, "base": bool(base), "setup_s": setup_s,
                                          "tests_s": tests_s, "workers": workers,
                                          "results": [{**result, "pool": pool} for result in results]}, indent=1))
    passed = sum(1 for result in results if result["verdict"] == "passed")
    print(f"shard {args.shard}: {passed}/{len(results)} files passed")


if __name__ == "__main__":
    main()

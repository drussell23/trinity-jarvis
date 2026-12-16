#!/usr/bin/env python3
"""Split the test files into shards, per machine pool, for the public test workflow.

    python ci/public/plan_shards.py [--changed-against COMMIT] [--records FOLDER]

Prints one JSON object::

    {"jobs": [{"shard": "linux-0", "pool": "linux", "runner": "ubuntu-latest"}, ...],
     "files": {"linux-0": [...], ...},
     "routing": {"macos": {"<reason>": <count>, ...}}}

The files are every tracked test file (``git ls-files``, as pytest's own discovery names
them) except those whose source matches one of policy.json's ``excluded_sources``, each
declared with its reason; a branch's own added or changed tests are always among them.

Each pool in policy.json says which files it runs (``runs``):

    all               every eligible file
    unjudged_by:POOL  the files POOL cannot judge: eligible files that did not pass there on
                      main (failed, timed out, or skipped a test); any tracked test file whose
                      source declares a part POOL cannot make (``unjudged_markers``), listed
                      or not, since the list was drawn for POOL; and a branch's own added or
                      changed tests

POOL's main record (``<records>/base-results-<POOL>.json``) says what did not pass; with
no record only the markers and the branch's own tests decide. A file that failed on main in
POOL and in this pool too is carried, not run again: a branch's failure there could not be
judged in either pool. Its record is kept for main's next record (``carried`` counts the runs
it has gone unrun), and once that reaches the pool's ``recheck_after_runs`` it runs again, so a
file that comes to pass on this pool is noticed.

How many machines each pool gets is chosen per run, within GitHub's ceilings
(``concurrency``: all jobs at once, and per pool): the split whose predicted finish is
earliest, where a pool's finish is its setup time (measured by main's last run,
``<records>/setup.json``, else the pool's ``setup_s``) plus its slowest machine (longest
first onto the lightest shard, by main's recorded file times, else ``timings-<pool>.json``,
else another pool's time for the file, else the median; a machine runs ``cores`` files at
once). No machine is given less than
``min_shard_work_s`` of work, and of two splits that finish together the one with fewer
machines is taken, so a pool with little to do never holds slots another could use.
"""
from __future__ import annotations

import argparse
import itertools
import json
import re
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


def source(path: str) -> str:
    """A test file's text; empty when the tree does not hold it."""
    return Path(path).read_text(errors="replace") if Path(path).is_file() else ""


def eligible(every: List[str], own: Set[str], policy: Dict[str, Any]) -> List[str]:
    """Every tracked test file but those whose source a declared exclusion matches;
    a branch's own tests always run."""
    excluded = [re.compile(rule["pattern"]) for rule in policy["excluded_sources"]]
    return [path for path in every
            if path in own or not any(rule.search(source(path)) for rule in excluded)]


def changed_tests(ref: str) -> List[str]:
    """Test files this tree adds or changes against the tree at *ref*: a branch's own
    tests are always run, whether or not an exclusion matches them."""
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


CARRIED = "failed on main in both pools"


def carried(path: str, result: Optional[Dict[str, Any]], mine: Optional[Dict[str, Any]],
            own: Set[str], recheck: int) -> bool:
    """Both pools saw *path* failing on main, and this pool has not yet gone *recheck* runs
    without running it; a branch's own test always runs."""
    return (path not in own and result is not None and result["exit"] != 0
            and mine is not None and mine["exit"] != 0 and mine.get("carried", 0) < recheck)


def unjudged(files: List[str], other: Optional[Dict[str, Dict[str, Any]]], markers: List[str],
             own: Set[str], mine: Optional[Dict[str, Dict[str, Any]]] = None, recheck: int = 0) -> Dict[str, str]:
    """The files the other pool cannot judge, each with the reason; *mine* is this pool's own
    main record, which carries a file both pools saw failing (``CARRIED``)."""
    reasons: Dict[str, str] = {}
    for path in files:
        result = (other or {}).get(path)
        if carried(path, result, (mine or {}).get(path), own, recheck):
            reasons[path] = CARRIED
        elif result is not None and result["exit"] != 0:
            reasons[path] = "did not pass on main"
        elif result is not None and result.get("skipped", 0):
            reasons[path] = "skipped tests on main"
        elif any(marker in (Path(path).read_text(errors="replace") if Path(path).is_file() else "") for marker in markers):
            reasons[path] = "declares a part it cannot make"
        elif path in own:
            reasons[path] = "the branch's own test"
    return reasons


def file_times(name: str, folder: str) -> Dict[str, float]:
    """Seconds per file in pool *name*: main's last record, over the checked-in timings."""
    timings_file = HERE / f"timings-{name}.json"
    times = json.loads(timings_file.read_text()) if timings_file.is_file() else {}
    times.update({path: result["seconds"] for path, result in (record(folder, name) or {}).items()})
    return times


def setup_times(policy: Dict[str, Any], folder: str) -> Dict[str, float]:
    measured = Path(folder or ".") / "setup.json"
    found = json.loads(measured.read_text()) if measured.is_file() else {}
    return {name: float(found.get(name, spec["setup_s"])) for name, spec in policy["pools"].items()}


def finish(weight: Dict[str, float], machines: int, cores: int) -> float:
    """When the slowest of *machines* is done, each running *cores* files at once."""
    if not weight:
        return 0.0
    loads = [sum(weight[path] for path in shard) for shard in pack(sorted(weight), weight, machines)]
    return max(max(loads) / cores, max(weight.values()))


def ceiling(name: str, weight: Dict[str, float], policy: Dict[str, Any]) -> int:
    """The most machines pool *name* may take: its own ceiling, and no machine with less than
    ``min_shard_work_s`` of work (at least one when it has any file)."""
    if not weight:
        return 0
    limits = policy["concurrency"]
    spec = policy["pools"][name]
    useful = int(sum(weight.values()) / spec["cores"] // limits["min_shard_work_s"]) or 1
    return max(1, min(limits["max_jobs"].get(name, limits["max_total_jobs"]), useful, len(weight)))


def split(policy: Dict[str, Any], weights_by_pool: Dict[str, Dict[str, float]], setup: Dict[str, float]) -> Dict[str, int]:
    """Machines per pool, within the ceilings, that finish earliest (then: the fewest machines)."""
    names = list(weights_by_pool)
    best: Any = None
    for counts in itertools.product(*(range(1 if weights_by_pool[n] else 0, ceiling(n, weights_by_pool[n], policy) + 1)
                                      for n in names)):
        if sum(counts) > policy["concurrency"]["max_total_jobs"]:
            continue
        done = max((setup[n] + finish(weights_by_pool[n], k, policy["pools"][n]["cores"]) for n, k in zip(names, counts)
                    if k), default=0.0)
        if best is None or (round(done), sum(counts)) < best[0]:
            best = ((round(done), sum(counts)), dict(zip(names, counts)))
    return best[1] if best else {name: 0 for name in names}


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


def pool_files(name: str, spec: Dict[str, Any], files: List[str], every: List[str], args: argparse.Namespace,
               policy: Dict[str, Any]) -> Dict[str, str]:
    """The files a pool runs, each with why: *files* is the eligible set, *every* every tracked test file."""
    if spec["runs"] == "all":
        return {path: "eligible" for path in files}
    other = spec["runs"].split(":", 1)[1]
    candidates = sorted(set(files) | {path for path in every if path not in files and marked(path, policy)})
    return unjudged(candidates, record(args.records, other), policy["unjudged_markers"],
                    set(changed_tests(args.changed_against)), record(args.records, name),
                    spec.get("recheck_after_runs", 0))


def kept(chosen: Dict[str, Dict[str, str]], folder: str) -> Dict[str, List[Dict[str, Any]]]:
    """Each pool's carried files, as main's record of them with one more run gone unrun: main's
    next record keeps them (report.py)."""
    found: Dict[str, List[Dict[str, Any]]] = {}
    for name, picked in chosen.items():
        mine = record(folder, name) or {}
        found[name] = [{**mine[path], "carried": mine[path].get("carried", 0) + 1}
                       for path, why in sorted(picked.items()) if why == CARRIED]
    return found


def marked(path: str, policy: Dict[str, Any]) -> bool:
    text = source(path)
    return any(marker in text for marker in policy["unjudged_markers"])


def plan(policy: Dict[str, Any], files: List[str], every: List[str], args: argparse.Namespace) -> Dict[str, Any]:
    every_reason = {name: pool_files(name, spec, files, every, args, policy) for name, spec in policy["pools"].items()}
    chosen = {name: {path: why for path, why in picked.items() if why != CARRIED} for name, picked in every_reason.items()}
    # A file a pool has never timed is weighed by another pool's time for it, before the median.
    known = {name: file_times(name, args.records) for name in chosen}
    prior = {path: seconds for name in known for path, seconds in known[name].items()}
    weight = {name: weights(sorted(picked), {**prior, **known[name]}) for name, picked in chosen.items()}
    setup = setup_times(policy, args.records)
    machines = split(policy, weight, setup)
    jobs: List[Dict[str, str]] = []
    shards: Dict[str, List[str]] = {}
    for name, count in machines.items():
        for index, shard in enumerate(pack(sorted(weight[name]), weight[name], count) if count else []):
            jobs.append({"shard": f"{name}-{index}", "pool": name, "runner": policy["pools"][name]["runner"]})
            shards[f"{name}-{index}"] = shard
    routing = {name: {why: list(picked.values()).count(why) for why in sorted(set(picked.values()))}
               for name, picked in every_reason.items()}
    return {"jobs": jobs, "files": shards, "routing": routing, "machines": machines, "carried": kept(every_reason, args.records),
            "predicted_s": {name: round(setup[name] + finish(weight[name], count, policy["pools"][name]["cores"]))
                            for name, count in machines.items() if count}}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--changed-against", default="", help="a commit: test files changed against it are added")
    parser.add_argument("--records", default="", help="a folder holding base-results-<pool>.json from main")
    args = parser.parse_args()
    policy = json.loads(POLICY.read_text())
    every = test_files()
    files = eligible(every, set(changed_tests(args.changed_against)), policy)
    print(json.dumps(plan(policy, files, every, args)))


if __name__ == "__main__":
    main()

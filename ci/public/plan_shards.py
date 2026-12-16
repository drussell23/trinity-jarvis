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

A pool's machines must finish inside its job's time limit (``job_minutes``; the workflow reads
it from the plan), planned to ``plan_within`` of it. When even its most machines could not, the
files that must run there (a branch's own tests, files declaring a part the other pool cannot
make) still run, and of the rest those checked longest ago on this pool run first (never
checked before any checked; ``checked_run`` is the run that last recorded a file). The rest are
*deferred*: listed in the plan and the report as not judged this run, their records kept for
main's next record, so later runs of main take them in turn.

How many machines each pool gets is chosen per run, within GitHub's ceilings
(``concurrency``: all jobs at once, and per pool): the split whose predicted finish is
earliest, where a pool's finish is its setup time (measured by main's last run,
``<records>/setup.json``, else the pool's ``setup_s``) plus its slowest machine (longest
first onto the lightest shard, by main's recorded file times, else ``timings-<pool>.json``,
else another pool's time for the file, else the median; a machine runs ``cores`` files at
once). Each file also costs the pool's fixed time per file (starting it, readying its tree), and
a machine runs as many files at once as it has workers: both measured by main's last run
(``<records>/throughput.json``), else the pool's ``file_overhead_s`` and ``cores`` (seeded from
the job times of the first full-list run of main, 2026-12-15: 7 s a file on Linux, 21 on macOS). No machine is given less than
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
DEFERRED = "over the job's time limit: deferred"
MUST_RUN = ("declares a part it cannot make", "the branch's own test")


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
    """Each pool's carried and deferred files that have a record there, as main's record of them
    (a carried one with one more run gone unrun): main's next record keeps them (report.py)."""
    found: Dict[str, List[Dict[str, Any]]] = {}
    for name, picked in chosen.items():
        mine = record(folder, name) or {}
        found[name] = [{**mine[path], "carried": mine[path].get("carried", 0) + (why == CARRIED)}
                       for path, why in sorted(picked.items()) if why in (CARRIED, DEFERRED) and path in mine]
    return found


def throughput(policy: Dict[str, Any], folder: str) -> Dict[str, Dict[str, float]]:
    """Per pool: files a machine runs at once, and the fixed seconds each file costs besides its
    own run (measured by main's last run, else the pool's ``cores`` and ``file_overhead_s``)."""
    path = Path(folder or ".") / "throughput.json"
    found = json.loads(path.read_text()) if path.is_file() else {}
    return {name: {"workers": float(found.get(name, {}).get("workers", spec["cores"])),
                   "file_overhead_s": float(found.get(name, {}).get("file_overhead_s", spec["file_overhead_s"]))}
            for name, spec in policy["pools"].items()}


def priority(path: str, why: str, mine: Dict[str, Dict[str, Any]]) -> tuple:
    """Which of a pool's files run first when not all fit: those that must, then the ones never
    checked there, then the ones checked longest ago."""
    checked = mine.get(path)
    return (why not in MUST_RUN, checked is not None, (checked or {}).get("checked_run", 0), path)


def fitted(name: str, picked: Dict[str, str], weight: Dict[str, float], policy: Dict[str, Any],
           setup: float, folder: str) -> Dict[str, str]:
    """*picked* with the files its most machines cannot finish in the job's time limit deferred."""
    spec, limits = policy["pools"][name], policy["concurrency"]
    budget = spec["job_minutes"] * 60 * limits["plan_within"] - setup
    mine = record(folder, name) or {}
    order = sorted(picked, key=lambda path: priority(path, picked[path], mine))
    most = ceiling(name, weight, policy)
    fits = lambda count: finish({p: weight[p] for p in order[:count]}, most, spec["cores"]) <= budget
    low, high = sum(1 for path in order if picked[path] in MUST_RUN), len(order)
    if fits(high):
        return picked
    while low < high:                      # the longest prefix of *order* that fits
        middle = (low + high + 1) // 2
        low, high = (middle, high) if fits(middle) else (low, middle - 1)
    return {path: (picked[path] if index < low else DEFERRED) for index, path in enumerate(order)}


def marked(path: str, policy: Dict[str, Any]) -> bool:
    text = source(path)
    return any(marker in text for marker in policy["unjudged_markers"])


def weighed(policy: Dict[str, Any], every_reason: Dict[str, Dict[str, str]], folder: str,
            setup: Dict[str, float]) -> Dict[str, Dict[str, str]]:
    """Each pool's files to run, by reason, CARRIED dropped and what will not fit DEFERRED."""
    chosen = {name: {path: why for path, why in picked.items() if why != CARRIED} for name, picked in every_reason.items()}
    weight = file_weights(policy, chosen, folder)
    return {name: {**every_reason[name], **fitted(name, chosen[name], weight[name], policy, setup[name], folder)}
            for name in chosen}


def file_weights(policy: Dict[str, Any], chosen: Dict[str, Dict[str, str]], folder: str) -> Dict[str, Dict[str, float]]:
    """Seconds per file per pool, its fixed cost per file included. A file a pool has never timed
    is weighed by another pool's time for it, before the median."""
    known = {name: file_times(name, folder) for name in chosen}
    prior = {path: seconds for name in known for path, seconds in known[name].items()}
    cost = throughput(policy, folder)
    return {name: {path: seconds + cost[name]["file_overhead_s"]
                   for path, seconds in weights(sorted(picked), {**prior, **known[name]}).items()}
            for name, picked in chosen.items()}


def measured(policy: Dict[str, Any], folder: str) -> Dict[str, Any]:
    """*policy* with each pool's ``cores`` the workers main's last run measured."""
    cost = throughput(policy, folder)
    return {**policy, "pools": {name: {**spec, "cores": cost[name]["workers"]} for name, spec in policy["pools"].items()}}


def plan(policy: Dict[str, Any], files: List[str], every: List[str], args: argparse.Namespace) -> Dict[str, Any]:
    policy = measured(policy, args.records)
    every_reason = {name: pool_files(name, spec, files, every, args, policy) for name, spec in policy["pools"].items()}
    setup = setup_times(policy, args.records)
    every_reason = weighed(policy, every_reason, args.records, setup)
    chosen = {name: [path for path, why in picked.items() if why not in (CARRIED, DEFERRED)]
              for name, picked in every_reason.items()}
    weight = {name: {path: seconds for path, seconds in pool_weight.items() if path in chosen[name]}
              for name, pool_weight in file_weights(policy, every_reason, args.records).items()}
    machines = split(policy, weight, setup)
    jobs: List[Dict[str, str]] = []
    shards: Dict[str, List[str]] = {}
    for name, count in machines.items():
        for index, shard in enumerate(pack(sorted(weight[name]), weight[name], count) if count else []):
            jobs.append({"shard": f"{name}-{index}", "pool": name, "runner": policy["pools"][name]["runner"]})
            shards[f"{name}-{index}"] = shard
    routing = {name: {why: list(picked.values()).count(why) for why in sorted(set(picked.values()))}
               for name, picked in every_reason.items()}
    return {"jobs": jobs, "files": shards, "routing": routing, "machines": machines, "kept": kept(every_reason, args.records),
            "deferred": {name: sorted(path for path, why in picked.items() if why == DEFERRED)
                         for name, picked in every_reason.items()},
            "job_minutes": {name: spec["job_minutes"] for name, spec in policy["pools"].items()},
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

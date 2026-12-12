"""Reference solution for Exercise 13.5."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

TASKSET_SCHEMA = 1
SRC_ROOT = "backend/"
TEST_ROOT = "tests/"
LOG_FORMAT = "@@%H|%P|%cI|%(trailers:key=Op-ID,valueonly,separator=;)"
ARM_CONTROL = "control"
ARM_ADAPTER = "adapter"
ARMS = (ARM_CONTROL, ARM_ADAPTER)


@dataclass(frozen=True)
class Candidate:
    commit: str
    parent: str
    committed_at: str
    target: str
    tests: Tuple[str, ...]


def parse_log(text: str) -> List[Candidate]:
    out: List[Candidate] = []
    cur: Optional[Dict[str, Any]] = None

    def close() -> None:
        if cur and not cur["opid"] and len(cur["parents"]) == 1 and len(cur["src"]) == 1 \
                and not cur["other_src"] and cur["tests"]:
            out.append(Candidate(cur["sha"], cur["parents"][0], cur["at"], cur["src"][0],
                                 tuple(sorted(cur["tests"]))))

    for line in text.splitlines():
        if line.startswith("@@"):
            close()
            # Pad, so a header with missing fields still unpacks (an empty trailer field is
            # exactly what an unsigned commit prints).
            sha, parents, at, opid = (line[2:].split("|") + ["", "", "", ""])[:4]
            cur = {"sha": sha, "parents": parents.split(), "at": at, "opid": opid.strip(),
                   "src": [], "other_src": False, "tests": []}
            continue
        if cur is None or not line.strip():
            continue
        parts = line.split("\t")
        status, path = parts[0], parts[-1]          # a rename lists old and new; the new path counts
        name = path.rsplit("/", 1)[-1]
        if path.startswith(TEST_ROOT) and name.startswith("test_") and name.endswith(".py") \
                and status[:1] in ("A", "M"):
            cur["tests"].append(path)
        elif path.startswith(SRC_ROOT) and path.endswith(".py"):
            if status == "M" and len(parts) == 2:
                cur["src"].append(path)
            else:
                cur["other_src"] = True              # added, deleted, renamed, copied, retyped
    close()
    return out


def selection_key(c: Candidate) -> str:
    return hashlib.sha256(c.commit.encode()).hexdigest()


@dataclass(frozen=True)
class TestScore:
    total: int
    failed: int
    timed_out: bool = False
    note: str = ""

    @property
    def share(self) -> float:
        return 0.0 if self.total <= 0 else max(0.0, (self.total - self.failed) / self.total)


def triage(target_present: bool, before: TestScore, after: Optional[TestScore]) -> Tuple[str, Optional[float]]:
    if not target_present:
        return "target_absent_at_parent", None
    if before.total <= 0:
        return "hidden_tests_do_not_run", None
    if before.share >= 1.0:
        return "not_decisive_passes_before", None
    if after is None or after.total <= 0 or after.failed:
        return "not_decisive_fails_after", None
    return "kept", round(before.share, 6)


@dataclass
class Task:
    task_id: str
    commit: str
    parent: str
    committed_at: str
    target: str
    description: str
    prompt: str
    contract: str
    tests: Dict[str, str]
    before: float
    hidden_total: int

    def fingerprint_part(self) -> str:
        return hashlib.sha256(json.dumps(
            [self.task_id, self.prompt, self.contract, sorted(self.tests.items()), self.before],
            sort_keys=True).encode()).hexdigest()


def fingerprint(tasks: Sequence[Task]) -> str:
    h = hashlib.sha256(f"schema={TASKSET_SCHEMA}".encode())
    for t in sorted(tasks, key=lambda t: t.task_id):    # order-free: the set, not the file order
        h.update(t.fingerprint_part().encode())
    return h.hexdigest()


def verify_taskset(header: Dict[str, Any], tasks: Sequence[Task]) -> None:
    if fingerprint(tasks) != header.get("fingerprint"):
        raise ValueError("task set altered since it was built (fingerprint mismatch)")


def arm_refusal(arm: str, identity: Optional[Dict[str, Any]], *, organism_pid: Optional[int],
                cycle_running: bool, lease_state: str, expect_version: str = "",
                within_cycle: bool = False) -> Optional[str]:
    if arm not in ARMS:
        return "unknown_arm"
    if organism_pid is not None:
        return "organism_running"
    if cycle_running and not within_cycle:
        return "cycle_running"
    if lease_state != "serving":
        return "not_serving"
    if ((identity or {}).get("engine") or {}).get("name") != "J-Prime":
        return "engine_not_jprime"
    adapter = (identity or {}).get("adapter") or {}
    if adapter.get("error") or "source" not in adapter:
        return "adapter_unknown"
    version = str(adapter.get("version") or "")
    if arm == ARM_CONTROL and (version or adapter.get("source") != "no_adapter"):
        return "control_serves_adapter"
    if arm == ARM_ADAPTER and not version:
        return "adapter_arm_no_adapter"
    if expect_version and version != expect_version:
        return "version_mismatch"
    return None

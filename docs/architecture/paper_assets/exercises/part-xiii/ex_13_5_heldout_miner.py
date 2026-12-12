"""Exercise 13.5 — the held-out benchmark's instrument: mining, decisiveness, the frozen set, the arm check.

Reimplement the pure parts of ``backend/core/ouroboros/governance/observability/heldout_benchmark.py``
(jarvis 9d0399add4). Scoring (``gain``) and the paired comparison are Exercise 1.6 and are not
repeated here; git, snapshots, the test runner and the model are left out. Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-xiii -k ex_13_5
Use only the standard library.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

# Constants copied from heldout_benchmark.py:74, :82-83, :88-90, :133.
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
    """Candidates from ``git log --name-status --format=LOG_FORMAT`` (``parse_log``, :136-172).

    A header line starts with ``@@`` and holds ``sha|parents|committed_at|op_ids`` (pad a short
    header with empty fields; ``parents`` is space-separated; ``op_ids`` is stripped). Every other
    non-blank line after a header is ``status<TAB>path`` or, for a rename or copy,
    ``status<TAB>old<TAB>new``; the path is the LAST field. Classify each line:

    * a test: path under ``TEST_ROOT``, file name ``test_*.py``, status starting with A or M;
    * else a backend source: path under ``SRC_ROOT`` ending ``.py``. Status exactly ``M`` with two
      fields is a modified source; anything else (A, D, R…, C…, T) marks "other source touched";
    * anything else is ignored.

    A commit is kept when its op_ids field is empty, it has exactly one parent, exactly one
    modified source, no other source touched, and at least one test. Output in log order, tests
    sorted. Lines before the first header are ignored. O(total length).
    """
    raise NotImplementedError


def selection_key(c: Candidate) -> str:
    """``sha256(commit)`` as hex (:175-179): the order the pool is tried in."""
    raise NotImplementedError


@dataclass(frozen=True)
class TestScore:
    total: int
    failed: int
    timed_out: bool = False
    note: str = ""

    @property
    def share(self) -> float:
        """Share of hidden tests passing (:224-227): 0.0 when total <= 0, else
        max(0, (total - failed) / total)."""
        raise NotImplementedError


def triage(target_present: bool, before: TestScore, after: Optional[TestScore]) -> Tuple[str, Optional[float]]:
    """The decisiveness filter of ``_validate`` (:397-420), in its order.

    ``before`` is the hidden tests on the parent's source, ``after`` on the parent tree with only
    the target replaced by the commit's version (None if never run). Return
    ``("target_absent_at_parent", None)``, ``("hidden_tests_do_not_run", None)`` (before.total <= 0),
    ``("not_decisive_passes_before", None)`` (before.share >= 1), ``("not_decisive_fails_after",
    None)`` (after missing, after.total <= 0 or any after failure), else
    ``("kept", round(before.share, 6))``.
    """
    raise NotImplementedError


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
        """sha256 hex of ``json.dumps([task_id, prompt, contract, sorted(tests.items()), before],
        sort_keys=True)`` (:274-277). Note what is NOT hashed."""
        raise NotImplementedError


def fingerprint(tasks: Sequence[Task]) -> str:
    """``fingerprint`` (:280-286): start ``sha256(b"schema=1")``, then update with each task's
    ``fingerprint_part()`` (as ASCII) in task_id order; return the hex digest. O(n log n)."""
    raise NotImplementedError


def verify_taskset(header: Dict[str, Any], tasks: Sequence[Task]) -> None:
    """``load_taskset``'s check (:423-429): raise ValueError unless ``fingerprint(tasks)`` equals
    ``header["fingerprint"]``."""
    raise NotImplementedError


def arm_refusal(arm: str, identity: Optional[Dict[str, Any]], *, organism_pid: Optional[int],
                cycle_running: bool, lease_state: str, expect_version: str = "",
                within_cycle: bool = False) -> Optional[str]:
    """Why a held-out run must not start, as a code, or None (``arm_refusal``, :449-478).

    First match wins: ``unknown_arm`` (arm not in ARMS); ``organism_running`` (a pid is given);
    ``cycle_running`` (a cycle is running and the caller is not that cycle); ``not_serving``
    (lease_state != "serving"); ``engine_not_jprime`` (identity["engine"]["name"] != "J-Prime",
    with a missing identity or engine counting as different); ``adapter_unknown`` (the adapter
    record has an ``error`` or no ``source`` key); with ``version = str(adapter.get("version") or
    "")``: ``control_serves_adapter`` (control arm, and a version or a source other than
    "no_adapter"); ``adapter_arm_no_adapter`` (adapter arm, no version); ``version_mismatch``
    (expect_version given and different).
    """
    raise NotImplementedError

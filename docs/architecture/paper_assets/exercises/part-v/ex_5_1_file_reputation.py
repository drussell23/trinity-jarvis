"""Exercise 5.1 — MemoryEngine's per-file reputation store (§27.2).

Reimplement the part of ``MemoryEngine`` that turns ledger rows into per-file counters and
counters into a ``FileReputation``: the file extractor, the outcome classifier, the counter
update with co-failure pairs, the two write paths (the ledger path and the P0.4 path) and the
read path with its fragility formula.

Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-v -k ex_5_1
Use only the standard library.

A ledger row is modelled as a pair ``(state, data)``: ``state`` is the lower-case value of an
``OperationState`` (``"planned"``, ``"applying"``, ``"applied"``, ``"failed"``, ...) and ``data`` is
the row's payload dict, or None.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, NamedTuple, Optional, Sequence, Tuple

# _TERMINAL_STATES, memory_engine.py:61-68 (as OperationState values).
TERMINAL_STATES = frozenset({"applied", "failed", "rolled_back", "blocked"})
# The payload keys _extract_target_files reads, in order (memory_engine.py:183); "patch" is a dict
# whose keys are paths (memory_engine.py:190-193).
FILE_KEYS = ("target_files", "files", "changed_files", "patch_files")
PATCH_KEY = "patch"
# _fragility_score weights and saturation points (memory_engine.py:241-245).
W_FAILURE, W_BLAST, W_CHURN = 0.6, 0.25, 0.15
BLAST_SATURATION, CHURN_SATURATION = 10.0, 20.0
TOP_CO_FAILURES = 5


class Reputation(NamedTuple):
    """The fields of ``types.FileReputation`` (types.py:274-279)."""
    file_path: str
    change_count: int
    success_rate: float
    avg_blast_radius: int
    common_co_failures: Tuple[str, ...]
    fragility_score: float


Row = Tuple[str, Optional[Dict[str, Any]]]


def extract_target_files(rows: Sequence[Row]) -> Tuple[Any, ...]:
    """The files named anywhere in an op's history, first-seen order, duplicates removed.

    For every row (not only terminal ones), in row order: for each key of ``FILE_KEYS`` in order,
    a list or tuple value contributes ``str(f)`` for each truthy element, and a non-empty string
    value contributes itself; anything else under that key is ignored. Then, if ``data["patch"]``
    is a dict, each truthy key of it is contributed as is (not converted to str). A row whose data
    is None counts as an empty dict. Note: the singular key ``"target_file"`` is NOT read.
    O(total entries) time.
    """
    raise NotImplementedError


def classify(rows: Sequence[Row]) -> Optional[str]:
    """``"success_pattern"`` if the LAST terminal row is ``"applied"``, ``"failure_pattern"`` if it is
    any other terminal state, None if the history has no terminal row."""
    raise NotImplementedError


def fragility(change_count: int, success_count: int, failure_count: int, blast_total: int) -> float:
    """``_fragility_score``: 0.0 when success + failure == 0; otherwise
    0.6 * failure_rate + 0.25 * min(1, avg_blast / 10) + 0.15 * min(1, change_count / 20),
    where failure_rate and avg_blast are taken over success + failure, clamped to [0, 1]."""
    raise NotImplementedError


class ReputationStore:
    """The ``_file_stats`` dict of MemoryEngine and the methods that read and write it."""

    def __init__(self) -> None:
        raise NotImplementedError

    def update(self, files: Sequence[str], success: bool, blast_radius: int) -> None:
        """``_update_file_reputation``. For each entry of ``files`` (duplicates are NOT removed),
        create its counters if new, then add 1 to change_count, 1 to success_count or
        failure_count, and ``blast_radius`` to blast_total. Then, only on a failure with
        ``len(files) > 1``: for each file f and each other entry g with g != f, add 1 to f's
        co-failure count for g (a dict that remembers first-insertion order). O(k^2) for k files.
        """
        raise NotImplementedError

    def ingest(self, rows: Sequence[Row]) -> Optional[str]:
        """The counter half of ``ingest_outcome``. If ``classify(rows)`` is None, change nothing and
        return None. Otherwise update the counters of ``extract_target_files(rows)`` with
        success = (last terminal row is "applied") and blast radius = number of extracted files,
        and return the category. (An op whose rows name no file changes no counter.)"""
        raise NotImplementedError

    def record(self, files: Optional[Iterable[Any]], success: bool, blast_radius: Optional[int] = None) -> None:
        """``record_file_outcome``, the P0.4 path: files become ``tuple(str(f) for f in files if f)``
        (None counts as empty; duplicates are kept); return if that is empty; the blast radius
        defaults to ``len(files)``. Must never raise."""
        raise NotImplementedError

    def reputation(self, path: str) -> Reputation:
        """``get_file_reputation``. An unknown path gives (path, 0, 1.0, 0, (), 0.0). Otherwise:
        success_rate = success / (success + failure); avg_blast_radius = int(round(blast_total /
        total)) (Python's round, so halves go to the even integer); common_co_failures = the paths
        of the top five co-failure counts, highest first, ties in first-insertion order;
        fragility_score = ``fragility(...)``."""
        raise NotImplementedError

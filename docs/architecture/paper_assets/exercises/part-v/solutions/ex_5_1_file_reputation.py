"""Reference solution for Exercise 5.1."""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, NamedTuple, Optional, Sequence, Tuple

TERMINAL_STATES = frozenset({"applied", "failed", "rolled_back", "blocked"})
FILE_KEYS = ("target_files", "files", "changed_files", "patch_files")
PATCH_KEY = "patch"
W_FAILURE, W_BLAST, W_CHURN = 0.6, 0.25, 0.15
BLAST_SATURATION, CHURN_SATURATION = 10.0, 20.0
TOP_CO_FAILURES = 5


class Reputation(NamedTuple):
    file_path: str
    change_count: int
    success_rate: float
    avg_blast_radius: int
    common_co_failures: Tuple[str, ...]
    fragility_score: float


Row = Tuple[str, Optional[Dict[str, Any]]]


def extract_target_files(rows: Sequence[Row]) -> Tuple[Any, ...]:
    found: List[Any] = []
    for _state, data in rows:
        data = data or {}
        for key in FILE_KEYS:
            val = data.get(key)
            if isinstance(val, (list, tuple)):
                found.extend(str(f) for f in val if f)
            elif isinstance(val, str) and val:
                found.append(val)
        patch = data.get(PATCH_KEY, {})
        if isinstance(patch, dict):
            found.extend(f for f in patch.keys() if f)
    # A set for O(1) membership plus a list for order: O(n) dedup that keeps first-seen order.
    seen: set = set()
    unique: List[Any] = []
    for f in found:
        if f not in seen:
            seen.add(f)
            unique.append(f)
    return tuple(unique)


def _last_terminal(rows: Sequence[Row]) -> Optional[str]:
    last = None
    for state, _data in rows:
        if state in TERMINAL_STATES:
            last = state
    return last


def classify(rows: Sequence[Row]) -> Optional[str]:
    last = _last_terminal(rows)
    if last is None:
        return None
    return "success_pattern" if last == "applied" else "failure_pattern"


def fragility(change_count: int, success_count: int, failure_count: int, blast_total: int) -> float:
    total = success_count + failure_count
    if total == 0:
        return 0.0
    failure_rate = failure_count / total
    blast_factor = min(1.0, (blast_total / total) / BLAST_SATURATION)
    churn_factor = min(1.0, change_count / CHURN_SATURATION)
    score = failure_rate * W_FAILURE + blast_factor * W_BLAST + churn_factor * W_CHURN
    return max(0.0, min(1.0, score))


class ReputationStore:
    def __init__(self) -> None:
        # path -> counters; co_failures is a plain dict, so it remembers first-insertion order,
        # which is what the stable sort in reputation() falls back to on ties.
        self._stats: Dict[str, Dict[str, Any]] = {}

    def update(self, files: Sequence[str], success: bool, blast_radius: int) -> None:
        for f in files:
            s = self._stats.setdefault(f, {"change_count": 0, "success_count": 0,
                                           "failure_count": 0, "blast_total": 0, "co_failures": {}})
            s["change_count"] += 1
            s["success_count" if success else "failure_count"] += 1
            s["blast_total"] += blast_radius
        if not success and len(files) > 1:
            for f in files:
                co = self._stats[f]["co_failures"]
                for g in files:
                    if g != f:
                        co[g] = co.get(g, 0) + 1

    def ingest(self, rows: Sequence[Row]) -> Optional[str]:
        category = classify(rows)
        if category is None:
            return None
        files = extract_target_files(rows)
        self.update(files, _last_terminal(rows) == "applied", len(files))
        return category

    def record(self, files: Optional[Iterable[Any]], success: bool, blast_radius: Optional[int] = None) -> None:
        try:
            fs = tuple(str(f) for f in (files or ()) if f)
            if not fs:
                return
            br = int(blast_radius) if blast_radius is not None else len(fs)
            self.update(fs, bool(success), br)
        except Exception:  # the real seam swallows everything: learning never breaks an op
            pass

    def reputation(self, path: str) -> Reputation:
        s = self._stats.get(path)
        if s is None:
            return Reputation(path, 0, 1.0, 0, (), 0.0)
        total = s["success_count"] + s["failure_count"]
        rate = s["success_count"] / total if total else 1.0
        avg_blast = int(round(s["blast_total"] / total)) if total else 0
        ranked = sorted(s["co_failures"].items(), key=lambda kv: kv[1], reverse=True)  # stable
        top = tuple(p for p, _ in ranked[:TOP_CO_FAILURES])
        frag = fragility(s["change_count"], s["success_count"], s["failure_count"], s["blast_total"])
        return Reputation(path, s["change_count"], rate, avg_blast, top, frag)

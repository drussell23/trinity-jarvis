"""Reference solution for Exercise 11.5."""
from __future__ import annotations

import json
from typing import Any, Dict, Iterable, List, Optional, Tuple

HARD_MAX_SESSIONS = 3
APPLY_MODES = ("none", "single", "multi")

RECORD_FIELDS = (
    "session_id", "stop_reason", "duration_s",
    "stats_attempted", "stats_completed", "stats_failed", "stats_cancelled", "stats_queued",
    "cost_total", "cost_breakdown",
    "branch_commits", "branch_files_changed", "branch_insertions", "branch_deletions",
    "drift_ratio", "drift_status", "convergence_state",
    "last_apply_mode", "last_apply_files", "last_apply_op_id",
    "last_verify_tests_passed", "last_verify_tests_total", "last_commit_hash",
)


def clean(value: Any) -> str:
    return "" if value is None else str(value)


def _sub(raw: Dict[str, Any], key: str) -> Dict[str, Any]:
    v = raw.get(key, {}) or {}
    return v if isinstance(v, dict) else {}


def _opt_int(src: Dict[str, Any], key: str) -> Optional[int]:
    if key not in src:
        return None
    try:
        v = int(src[key])
    except (TypeError, ValueError, OverflowError):
        return None
    return v if v >= 0 else None


def normalise(raw: Any) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    if not isinstance(raw, dict):
        return None, ["not_a_dict"]
    missing: List[str] = []

    def get(key: str, default: Any = None) -> Any:
        if key not in raw:
            missing.append(key)
            return default
        return raw[key]

    stats = get("stats", {}) or {}
    if not isinstance(stats, dict):
        stats = {}
    branch, drift, ops = _sub(raw, "branch_stats"), _sub(raw, "strategic_drift"), _sub(raw, "ops_digest")
    try:
        drift_ratio = float(drift["ratio"]) if drift.get("ratio") is not None else None
    except (TypeError, ValueError):
        drift_ratio = None
    mode = ops.get("last_apply_mode")
    mode = clean(mode) if isinstance(mode, str) and clean(mode) in APPLY_MODES else None
    try:
        # The real code builds cost_breakdown OUTSIDE its try, so a non-numeric entry raises
        # out of a reader documented as never raising; here it is one more type mismatch.
        cb = tuple((clean(k), float(v or 0.0))
                   for k, v in sorted(_sub(raw, "cost_breakdown").items(), key=lambda kv: str(kv[0])))
        rec = {
            "session_id": clean(get("session_id", "")),
            "stop_reason": clean(get("stop_reason", "")),
            "duration_s": float(get("duration_s", 0.0) or 0.0),
            **{f"stats_{k}": int(stats.get(k, 0) or 0)
               for k in ("attempted", "completed", "failed", "cancelled", "queued")},
            "cost_total": float(raw.get("cost_total", 0.0) or 0.0),
            "cost_breakdown": cb,
            **{f"branch_{k}": int(branch.get(k, 0) or 0)
               for k in ("commits", "files_changed", "insertions", "deletions")},
            "drift_ratio": drift_ratio,
            "drift_status": clean(drift.get("status", "")),
            "convergence_state": clean(raw.get("convergence_state", "")),
            "last_apply_mode": mode,
            "last_apply_files": _opt_int(ops, "last_apply_files"),
            "last_apply_op_id": clean(ops.get("last_apply_op_id", "")),
            "last_verify_tests_passed": _opt_int(ops, "last_verify_tests_passed"),
            "last_verify_tests_total": _opt_int(ops, "last_verify_tests_total"),
            "last_commit_hash": clean(ops.get("last_commit_hash", "")),
        }
    except (TypeError, ValueError, OverflowError):
        return None, missing + ["type_mismatch"]
    if not rec["session_id"]:
        return None, missing + ["session_id_empty"]
    return rec, missing


def read_summary(text: Optional[str]) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    if text is None:
        return None, ["file_missing"]
    try:
        raw = json.loads(text)
    except ValueError:
        return None, ["parse_failed"]
    return normalise(raw)


def pick_dirs(entries: Iterable[Tuple[str, bool]], active: Optional[str], n: int) -> List[str]:
    entries = list(entries)
    if n <= 0:
        return []
    names = sorted((name for name, _ in entries if name.startswith("bt-")), reverse=True)
    has = {name: ok for name, ok in entries}
    keep = [d for d in names if not (active and d == active) and has[d]]
    return keep[:min(n, HARD_MAX_SESSIONS)]

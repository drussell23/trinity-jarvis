"""Reference solution for Exercise 1.2."""
# (No "from __future__ import annotations": the loader does not register modules, and dataclass needs real annotations then.)

import json
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

WAL_VERSION = 1
TERMINAL_STATUSES = frozenset({"acked", "dead_letter"})
DEFAULT_MAX_AGE_DAYS = 7


@dataclass
class WALEntry:
    lease_id: str
    envelope_dict: Dict[str, Any]
    status: str
    ts_monotonic: float
    ts_utc: str


def _records(path: Path):
    """Yield (stripped_line, record_or_None) for every non-blank line."""
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            s = line.strip()
            if not s:
                continue
            try:
                yield s, json.loads(s)
            except json.JSONDecodeError:
                yield s, None


class WAL:
    def __init__(self, path: Path, max_age_days: int = DEFAULT_MAX_AGE_DAYS) -> None:
        self._path = Path(path)
        self._max_age_days = max_age_days
        self._path.parent.mkdir(parents=True, exist_ok=True)

    def _write_line(self, record: Dict[str, Any]) -> bool:
        try:
            line = json.dumps(record, default=str)
        except (TypeError, ValueError):
            return False
        try:
            with self._path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
                f.flush()
                os.fsync(f.fileno())
            return True
        except OSError:
            return False

    def append(self, entry: WALEntry) -> bool:
        return self._write_line({
            "v": WAL_VERSION, "lease_id": entry.lease_id, "envelope": entry.envelope_dict,
            "status": entry.status, "ts_monotonic": entry.ts_monotonic, "ts_utc": entry.ts_utc,
        })

    def update_status(self, lease_id: str, status: str, *, ts_monotonic: float, ts_utc: str) -> None:
        if status not in TERMINAL_STATUSES:     # checked before any byte is written
            raise ValueError(f"status must be one of {sorted(TERMINAL_STATUSES)}, got {status!r}")
        self._write_line({"v": WAL_VERSION, "lease_id": lease_id, "status": status,
                          "ts_monotonic": ts_monotonic, "ts_utc": ts_utc, "_type": "status_update"})

    def pending_entries(self) -> List[WALEntry]:
        if not self._path.exists():
            return []
        entries: Dict[str, WALEntry] = {}      # dict order = first insertion = first envelope record
        overrides: Dict[str, str] = {}
        for _, rec in _records(self._path):
            if rec is None:
                continue
            lid = rec.get("lease_id", "")
            if not lid:
                continue
            if rec.get("_type") == "status_update":
                overrides[lid] = rec.get("status", "pending")
            elif "envelope" in rec:
                entries[lid] = WALEntry(lid, rec["envelope"], rec.get("status", "pending"),
                                        rec.get("ts_monotonic", 0.0), rec.get("ts_utc", ""))
        for lid, status in overrides.items():
            if lid in entries:
                entries[lid].status = status
        return [e for e in entries.values() if e.status == "pending"]

    def compact(self, *, now_utc: datetime, now_monotonic: float) -> int:
        if not self._path.exists():
            return 0
        max_age_s = self._max_age_days * 86400.0
        lines = list(_records(self._path))
        effective: Dict[str, str] = {}
        for _, rec in lines:
            if rec is None:
                continue
            lid = rec.get("lease_id", "")
            if not lid:
                continue
            if rec.get("_type") == "status_update":
                effective[lid] = rec.get("status", "pending")           # last status record wins
            elif "envelope" in rec:
                effective.setdefault(lid, rec.get("status", "pending"))  # else the first envelope's
        kept: List[str] = []
        removed = 0
        for s, rec in lines:
            if rec is None:
                removed += 1
                continue
            if effective.get(rec.get("lease_id", ""), "pending") == "pending":
                kept.append(s)                   # owed work is never compacted away
                continue
            age = self._age(rec, now_utc, now_monotonic)
            if age < max_age_s:
                kept.append(s)
            else:
                removed += 1
        tmp = self._path.with_suffix(".wal.tmp")
        with tmp.open("w", encoding="utf-8") as f:
            for s in kept:
                f.write(s + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self._path)              # atomic: old file or new file, never half
        return removed

    @staticmethod
    def _age(rec: Dict[str, Any], now_utc: datetime, now_monotonic: float) -> float:
        try:
            ts = datetime.fromisoformat(rec.get("ts_utc", "").replace("Z", "+00:00"))
            return (now_utc - ts).total_seconds()   # TypeError for a naive timestamp
        except (ValueError, TypeError, AttributeError):
            return now_monotonic - rec.get("ts_monotonic", now_monotonic)

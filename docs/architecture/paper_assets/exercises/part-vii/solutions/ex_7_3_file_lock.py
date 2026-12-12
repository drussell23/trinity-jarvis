"""Reference solution for Exercise 7.3."""

import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

DEFAULT_TTL_S = 300.0

PRIORITY_MAP = {
    "voice_human": 0, "roadmap": 0, "test_failure": 1, "backlog": 2, "swe_bench_pro": 2,
    "ai_miner": 3, "architecture": 3, "exploration": 4, "capability_gap": 5,
    "runtime_health": 6,
}
URGENCY_BOOST = {"critical": 3, "high": 1, "normal": 0, "low": -1}
UNMAPPED_BASE = 99

SOVEREIGN_SOURCES = frozenset({"voice_human", "cli_emergency", "human_override", "operator_chat"})
OPERATOR_ORIGIN_KEY = "operator_origin"


@dataclass
class Signal:
    name: str
    source: str = "backlog"
    urgency: str = "normal"
    submitted_at: float = 0.0
    evidence: Optional[Dict[str, Any]] = None


def file_key(path: Any, project_root: Any) -> str:
    try:
        s = str(path or "").strip()
        if not s:
            return ""
        p = Path(s)
        if p.is_absolute():
            try:
                root = Path(str(project_root)).resolve()
                return str(p.resolve().relative_to(root))
            except (ValueError, OSError):
                return str(p.resolve())          # outside the root: one absolute spelling
        return os.path.normpath(s)
    except Exception:  # noqa: BLE001
        return str(path or "")


def rearbitration_key(sig: Signal) -> Tuple[int, int, float]:
    source = str(getattr(sig, "source", "") or "")
    evidence = getattr(sig, "evidence", None)
    sovereign = source in SOVEREIGN_SOURCES or (
        isinstance(evidence, dict) and evidence.get(OPERATOR_ORIGIN_KEY) is True)
    tier = PRIORITY_MAP.get(source, UNMAPPED_BASE) - URGENCY_BOOST.get(
        str(getattr(sig, "urgency", "") or ""), 0)
    return (0 if sovereign else 1), tier, float(getattr(sig, "submitted_at", 0.0) or 0.0)


class FileLockRegistry:
    def __init__(self, ttl_s: float = DEFAULT_TTL_S,
                 is_live: Optional[Callable[[str], bool]] = None,
                 project_root: Any = ".",
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._ttl = float(ttl_s)
        self._is_live = is_live
        self._root = project_root
        self._clock = clock
        self._entries: Dict[str, Tuple[str, float]] = {}
        self._waiting: Dict[str, List[Signal]] = {}
        self._lock = threading.Lock()          # pure dict work inside: never awaits, never blocks long

    def snapshot(self) -> Dict[str, Tuple[str, float]]:
        with self._lock:
            return dict(self._entries)

    # -- the expiry test; the caller holds self._lock -------------------------------------------
    def _live(self, op_id: str) -> bool:
        try:
            return bool(self._is_live(op_id)) if callable(self._is_live) else False
        except Exception:  # noqa: BLE001 -- unknown liveness is "not live": only the TTL rules
            return False

    def _holder_locked(self, key: str, now: float) -> Optional[str]:
        entry = self._entries.get(key)
        if entry is None:
            return None
        holder, claimed_at = entry
        # Age first (cheap), liveness only for entries already past the TTL. Strictly greater.
        if now - claimed_at > self._ttl and not self._live(holder):
            current = self._entries.get(key)
            if current != entry:               # compare-and-delete: never remove a newer claim
                return current[0] if current is not None else None
            del self._entries[key]
            return None
        return holder

    def holder(self, path: Any) -> Optional[str]:
        key = file_key(path, self._root)
        if not key:
            return None
        now = self._clock()
        with self._lock:
            return self._holder_locked(key, now)

    def claim(self, op_id: str, files: Any) -> Optional[str]:
        try:
            keys = [k for k in (file_key(f, self._root) for f in (files or ())) if k]
            if not op_id or not keys:
                return None
            now = self._clock()                # one reading: one timestamp for the whole batch
            with self._lock:
                for k in keys:                 # read-only pass: leave before writing anything
                    h = self._holder_locked(k, now)
                    if h is not None and h != op_id:
                        return h
                for k in keys:                 # every file free or already ours: take them all
                    self._entries[k] = (op_id, now)
            return None
        except Exception:  # noqa: BLE001 -- fail-open, as the router does
            return None

    def wait_behind(self, holder: str, sig: Signal) -> None:
        self._waiting.setdefault(holder, []).append(sig)

    def waiters(self, holder: str) -> List[Signal]:
        return list(self._waiting.get(holder, []))

    def release(self, op_id: str) -> List[Signal]:
        if op_id:
            with self._lock:
                for k in [k for k, v in self._entries.items() if v[0] == op_id]:
                    cur = self._entries.get(k)
                    if cur is not None and cur[0] == op_id:   # identity re-checked under the lock
                        del self._entries[k]
        queued = self._waiting.pop(op_id, [])
        # sorted() compares keys only and is stable, so equal keys keep arrival order.
        return sorted(queued, key=rearbitration_key)

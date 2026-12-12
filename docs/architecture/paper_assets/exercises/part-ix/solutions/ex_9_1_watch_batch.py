"""Reference solution for Exercise 9.1."""
from __future__ import annotations

import fnmatch
import hashlib
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Dict, List, Optional, Tuple

CREATED, MODIFIED, DELETED, MOVED = "created", "modified", "deleted", "moved"

BRIDGE_PATTERNS = ["*.py", "*.json", "*.yaml", "*.yml"]
LEGACY_IGNORES = [
    "__pycache__/*", ".git/*", "*.pyc", "node_modules/*",
    "venv/*", ".venv/*", "*.egg-info/*", ".ouroboros/*",
    ".worktrees/*", "*.swp", "*.tmp", "*~",
]
DEEP_IGNORE_GLOBS = [
    "*/.worktrees/*", "*/__pycache__/*", "*/.git/*", "*/.ouroboros/*",
    "*/node_modules/*", "*/venv/*", "*/.venv/*", "*/*.egg-info/*",
]
BRIDGE_IGNORES = LEGACY_IGNORES + DEEP_IGNORE_GLOBS
DEBOUNCE_S = 0.3
MAX_BATCH = 10
DEDUP_TTL_S = 2.0
DEDUP_CACHE_SIZE = 1000
SENTINEL_BASENAME = "fs_watch_sentinel.json"


@dataclass
class FileEvent:
    kind: str
    path: str
    timestamp: float
    checksum: Optional[str] = None

    @property
    def event_id(self) -> str:
        # The watchdog handler never sets a checksum, so the timestamp makes every id unique.
        return f"{self.kind}:{self.path}:{self.checksum or self.timestamp}"


def should_process(path: str, patterns: List[str] = BRIDGE_PATTERNS,
                   ignore_patterns: List[str] = BRIDGE_IGNORES) -> bool:
    p = PurePosixPath(path)
    full, name = str(p), p.name
    for pat in ignore_patterns:
        if "/" in pat:
            if fnmatch.fnmatch(full, pat):        # whole path; fnmatch's * crosses "/"
                return False
        elif fnmatch.fnmatch(name, pat):
            return False
    if patterns:
        return any(fnmatch.fnmatch(name, pat) for pat in patterns)
    return True


class IdCache:
    def __init__(self, ttl_s: float = DEDUP_TTL_S, size: int = DEDUP_CACHE_SIZE) -> None:
        self.ttl_s = ttl_s
        self.size = size
        self._seen: "OrderedDict[str, float]" = OrderedDict()

    def is_duplicate(self, event_id: str, now: float) -> bool:
        seen = self._seen.get(event_id)
        if seen is not None and now - seen < self.ttl_s:
            return True
        self._seen[event_id] = now          # reassigning keeps the key's position: FIFO, not LRU
        while len(self._seen) > self.size:
            self._seen.popitem(last=False)
        return False

    def keys(self) -> List[str]:
        return list(self._seen)


def merge_batch(events: List[FileEvent], fix: bool = False) -> List[FileEvent]:
    by_path: Dict[str, FileEvent] = {}
    for ev in events:
        key = ev.path
        if ev.kind == DELETED:
            by_path[key] = ev
        elif ev.kind == CREATED:
            if key not in by_path:
                by_path[key] = ev
        else:
            existing = by_path.get(key)
            if existing is None or existing.kind != DELETED:
                by_path[key] = ev
    if not fix:
        return list(by_path.values())
    # The fix: a delete that is followed by anything else in the same batch is a replace.
    last: Dict[str, FileEvent] = {}
    deleted_then_more: Dict[str, bool] = {}
    for ev in events:
        if ev.kind == DELETED:
            deleted_then_more[ev.path] = False
        elif ev.path in deleted_then_more:
            deleted_then_more[ev.path] = True
        last[ev.path] = ev
    out = []
    for key, ev in by_path.items():
        if deleted_then_more.get(key):
            out.append(FileEvent(MODIFIED, key, last[key].timestamp))
        else:
            out.append(ev)
    return out


class ContentGate:
    def __init__(self) -> None:
        self.baseline: Dict[str, str] = {}

    def changed(self, path: str, content: Optional[bytes]) -> bool:
        if content is None:
            return True                       # missing file: assume changed, baseline untouched
        new = hashlib.md5(content).hexdigest()
        old = self.baseline.get(path)
        self.baseline[path] = new
        return not (old and old == new)


class Watcher:
    def __init__(self, fix: bool = False, patterns: List[str] = BRIDGE_PATTERNS,
                 ignore_patterns: List[str] = BRIDGE_IGNORES) -> None:
        self.fix = fix
        self.patterns = patterns
        self.ignore_patterns = ignore_patterns
        self.ids = IdCache()
        self.gate = ContentGate()
        self.disk: Dict[str, Optional[bytes]] = {}
        self.batch: List[FileEvent] = []
        self.deadline = 0.0
        self.published: List[Tuple[float, str, str]] = []

    def _flush(self, at: float) -> None:
        merged = merge_batch(self.batch, fix=self.fix)
        self.batch, self.deadline = [], 0.0
        for ev in merged:
            if ev.kind == MODIFIED and not self.gate.changed(ev.path, self.disk.get(ev.path)):
                continue
            if PurePosixPath(ev.path).name == SENTINEL_BASENAME:
                continue
            self.published.append((at, ev.kind, ev.path))

    def advance(self, t: float) -> None:
        if self.batch and t >= self.deadline:
            self._flush(self.deadline)

    def arrive(self, t: float, kind: str, path: str, content: Optional[bytes]) -> None:
        self.advance(t)                       # the wait's timeout fires before this event is read
        self.disk[path] = None if kind == DELETED else content
        if not should_process(path, self.patterns, self.ignore_patterns):
            return
        ev = FileEvent(kind, path, t)
        if self.ids.is_duplicate(ev.event_id, t):
            return
        self.batch.append(ev)
        if not self.deadline:
            self.deadline = t + DEBOUNCE_S    # fixed by the FIRST event, never pushed back
        if len(self.batch) >= MAX_BATCH:
            self._flush(t)

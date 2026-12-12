"""Reference solution for Exercise 9.3."""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from typing import Dict, List, Optional, Set, Tuple

BACKPRESSURE_EXEMPT = frozenset({"voice_human", "test_failure"})
ADMITTED_STATUSES = frozenset({"enqueued", "queued_behind", "pending_ack"})
BACKPRESSURE_THRESHOLD = 10
DEDUP_WINDOW_S = 600.0
VOICE_DEDUP_WINDOW_S = 300.0
DEDUP_PRUNE_THRESHOLD = 512


@dataclass(frozen=True)
class Env:
    source: str
    dedup_key: str
    causal_id: str
    target_files: Tuple[str, ...] = ()
    requires_human_ack: bool = False
    operator_authority: bool = False
    lease_id: str = ""
    idempotency_key: str = ""

    def with_lease(self, lease: str) -> "Env":
        return dataclasses.replace(self, lease_id=lease)


class DedupMap:
    def __init__(self, window_s: float = DEDUP_WINDOW_S, voice_window_s: float = VOICE_DEDUP_WINDOW_S,
                 prune_threshold: int = DEDUP_PRUNE_THRESHOLD) -> None:
        self.window_s = window_s
        self.voice_window_s = voice_window_s
        self.prune_threshold = prune_threshold
        self.times: Dict[str, float] = {}
        self.owner: Dict[str, str] = {}

    def window(self, source: str) -> float:
        return self.voice_window_s if source == "voice_human" else self.window_s

    def is_duplicate(self, env: Env, now: float) -> bool:
        w = self.window(env.source)
        if w <= 0.0:
            return False
        last = self.times.get(env.dedup_key)
        return last is not None and now - last < w

    def is_replay_duplicate(self, env: Env, lease: str, now: float) -> bool:
        # Only a registration by a DIFFERENT lease makes a replay a copy.
        return self.is_duplicate(env, now) and self.owner.get(env.dedup_key, "") != lease

    def prune(self, now: float) -> None:
        if len(self.times) < self.prune_threshold:
            return
        horizon = max(float(self.window_s), float(self.voice_window_s), 0.0)
        for k in [k for k, t in self.times.items() if now - t >= horizon]:
            del self.times[k]

    def register(self, env: Env, now: float) -> None:
        self.times[env.dedup_key] = now
        self.owner[env.dedup_key] = env.lease_id
        self.prune(now)
        if len(self.owner) > len(self.times):
            for k in [k for k in self.owner if k not in self.times]:
                del self.owner[k]


class Router:
    def __init__(self, dedup: Optional[DedupMap] = None, threshold: int = BACKPRESSURE_THRESHOLD,
                 fixed: bool = False) -> None:
        self.dedup = dedup if dedup is not None else DedupMap()
        self.threshold = threshold
        self.fixed = fixed
        self.pending_ack: Dict[str, Env] = {}
        self.files: Dict[str, str] = {}
        self.waiting: Dict[str, List[Env]] = {}
        self.queue: List[Env] = []
        self.wal: Dict[str, Tuple[Env, str]] = {}
        self._next_lease = 0
        # op id -> files THIS ingest newly took (the fixed variant); the real code keeps only op ids.
        self._taken: Dict[str, Set[str]] = {}

    # -- the file lock, reduced: every holder is live, keys are used as given --
    def _claim(self, op: str, files: Tuple[str, ...]) -> Optional[str]:
        for f in files:
            h = self.files.get(f)
            if h is not None and h != op:
                return h
        newly = {f for f in files if self.files.get(f) != op}
        for f in files:
            self.files[f] = op
        self._taken[op] = newly
        return None

    def _drop(self, op: str, only: Optional[Set[str]] = None) -> None:
        for f in [f for f, h in self.files.items() if h == op and (only is None or f in only)]:
            del self.files[f]

    def _settle(self, op: str, status: str) -> None:
        if op in self._taken:
            newly = self._taken.pop(op)
            if status != "enqueued":
                self._drop(op, newly if self.fixed else None)

    def ingest(self, env: Env, now: float, replayed_lease: str = "") -> str:
        status = ""
        try:
            status = self._ingest(env, now, replayed_lease)
            return status
        finally:
            self._settle(env.causal_id, status)

    def _ingest(self, env: Env, now: float, replayed_lease: str) -> str:
        dup = (self.dedup.is_replay_duplicate(env, replayed_lease, now) if replayed_lease
               else self.dedup.is_duplicate(env, now))
        if dup:
            return "deduplicated"
        if env.requires_human_ack:
            self.pending_ack[env.idempotency_key] = env      # memory only, no WAL row
            return "pending_ack"
        if env.target_files and env.causal_id:
            holder = self._claim(env.causal_id, env.target_files)
            if holder is not None:
                self.waiting.setdefault(holder, []).append(env)
                return "queued_behind"
        if (not replayed_lease and env.source not in BACKPRESSURE_EXEMPT
                and len(self.queue) >= self.threshold and not env.operator_authority):
            return "backpressure"
        if replayed_lease:
            env = env.with_lease(replayed_lease)
        else:
            self._next_lease += 1
            env = env.with_lease(f"L{self._next_lease}")
            self.wal[env.lease_id] = (env, "pending")        # durable before the put
        self.dedup.register(env, now)
        self.queue.append(env)
        return "enqueued"

    def ack(self, lease: str) -> None:
        if lease in self.wal:
            self.wal[lease] = (self.wal[lease][0], "acked")

    def pop(self) -> Env:
        return self.queue.pop(0)

    def readmit(self, env: Env, lease: str, now: float) -> str:
        status = self.ingest(env, now, replayed_lease=lease)
        if lease and status not in ADMITTED_STATUSES:
            self.ack(lease)
        return status

    def release(self, op: str, now: float) -> List[str]:
        self._drop(op)
        queued = self.waiting.pop(op, [])
        return [self.readmit(e, e.lease_id, now) for e in queued]

    def replay(self, now: float) -> List[str]:
        pending = [(lease, e) for lease, (e, st) in self.wal.items() if st == "pending"]
        out = []
        for lease, e in pending:
            if self.fixed:                                   # move, do not copy: take it out of any wait list
                for holder in self.waiting:
                    self.waiting[holder] = [w for w in self.waiting[holder] if w.lease_id != lease]
            out.append(self.readmit(e, lease, now))
        return out

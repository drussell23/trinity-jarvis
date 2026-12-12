"""Exercise 8.1 — reference solution. The coalescing window of Refinement 15 and the admission claim (§52.8, §52.13).

Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-viii -k ex_8_1
"""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

EXTERNAL_TELEMETRY_SOURCES = frozenset({"security_advisory"})
URGENCY_RANK = {"high": 0, "medium": 1, "low": 2}
DEFAULT_WINDOW_S = 30.0


@dataclass(frozen=True)
class Env:
    source: str
    description: str
    target_files: Tuple[str, ...]
    urgency: str = "normal"
    confidence: float = 0.5
    causal_id: str = ""
    idempotency_key: str = ""
    lease_id: str = ""
    evidence: Optional[dict] = field(default=None, compare=False)
    requires_human_ack: bool = False
    routing_override: str = ""


def coalesce_key(env: Env) -> str:
    if env.target_files:
        files = "|".join(sorted(env.target_files))        # order-independent: same set, same key
        if env.source in EXTERNAL_TELEMETRY_SOURCES:
            return f"src:{env.source}:{files}"             # outside data never shares a key
        return files
    sig = str((env.evidence or {}).get("signature", "")).strip()
    if sig:
        return f"sig:{env.source}:{sig}"
    return f"uniq:{env.idempotency_key}"                  # unique: never coalesces


def merge(envs: List[Env]) -> Tuple[Env, List[str]]:
    if not envs:
        raise ValueError("nothing to merge")
    if len(envs) == 1:
        return envs[0], []
    files: List[str] = []
    descs: List[str] = []
    best = "low"
    for e in envs:
        files.extend(e.target_files)
        descs.append(e.description)
        # "normal" and "critical" are not in the map, so they rank 2 like "low" and never win.
        if URGENCY_RANK.get(e.urgency, 2) < URGENCY_RANK.get(best, 2):
            best = e.urgency
    base = envs[0]
    merged = dataclasses.replace(
        base,
        description=" | ".join(descs),
        target_files=tuple(dict.fromkeys(files)),
        confidence=max(e.confidence for e in envs),
        urgency=best,
        requires_human_ack=any(e.requires_human_ack for e in envs),
        routing_override="",      # the real IntentEnvelope(...) call does not pass it
    )
    return merged, [e.lease_id for e in envs[1:]]


class Coalescer:
    def __init__(self, window_s: float = DEFAULT_WINDOW_S) -> None:
        self.window_s = window_s
        self.acked: List[str] = []
        # Two dicts, as in the router: the buffers and the first-arrival times. A dict keeps
        # insertion order, which is the order the flush visits keys.
        self._buffer: Dict[str, List[Env]] = {}
        self._first: Dict[str, float] = {}

    def pop(self, env: Env, now: float) -> List[Env]:
        if env.urgency == "high" or self.window_s <= 0:
            return [env]          # the real loop `continue`s here: no flush on this step
        key = coalesce_key(env)
        if key not in self._buffer:
            self._buffer[key] = []
            self._first[key] = now
        self._buffer[key].append(env)
        return self.idle(now)

    def idle(self, now: float) -> List[Env]:
        expired = [k for k, t in self._first.items() if now - t >= self.window_s]
        out: List[Env] = []
        for k in expired:
            envs = self._buffer.pop(k, [])
            self._first.pop(k, None)
            if not envs:
                continue
            merged, absorbed = merge(envs)
            self.acked.extend(absorbed)
            out.append(merged)
        return out

    def buffered(self) -> Dict[str, int]:
        return {k: len(v) for k, v in self._buffer.items()}


class Admission:
    def __init__(self) -> None:
        self._claims: Dict[str, str] = {}             # file -> holder op id
        self._waiters: Dict[str, List[Env]] = {}      # holder -> parked envelopes

    def admit(self, env: Env) -> str:
        op = env.causal_id
        if not env.target_files or not op:
            return "enqueued"
        # Read pass first, write pass second: all or nothing.
        for f in env.target_files:
            h = self._claims.get(f)
            if h is not None and h != op:
                self._waiters.setdefault(h, []).append(env)
                return "queued_behind"
        for f in env.target_files:
            self._claims[f] = op
        return "enqueued"

    def holder(self, path: str) -> Optional[str]:
        return self._claims.get(path)

    def release(self, op_id: str) -> List[Env]:
        for f in [f for f, h in self._claims.items() if h == op_id]:
            del self._claims[f]
        return self._waiters.pop(op_id, [])

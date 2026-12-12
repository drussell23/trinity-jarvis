"""Reference solution for Exercise 9.4."""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from typing import Any, Dict, List, Tuple

EXTERNAL_TELEMETRY_SOURCES = frozenset({"security_advisory"})
COALESCE_WINDOW_S = 30.0
URGENCY_RANK_AS_WRITTEN = {"high": 0, "medium": 1, "low": 2}
URGENCY_RANK_FIXED = {"critical": 0, "high": 1, "normal": 2, "low": 3}


@dataclass(frozen=True)
class Env:
    source: str
    description: str
    target_files: Tuple[str, ...]
    urgency: str
    confidence: float
    idempotency_key: str
    lease_id: str = ""
    evidence: Dict[str, Any] = field(default_factory=dict)
    requires_human_ack: bool = False
    routing_override: str = ""
    causal_id: str = ""
    submitted_at: float = 0.0


def coalesce_key(env: Env) -> str:
    if env.target_files:
        files = "|".join(sorted(env.target_files))
        if env.source in EXTERNAL_TELEMETRY_SOURCES:
            return f"src:{env.source}:{files}"
        return files
    sig = str((env.evidence or {}).get("signature", "")).strip()
    if sig:
        return f"sig:{env.source}:{sig}"
    return f"uniq:{env.idempotency_key}"          # never shares a key: each no-file signal is its own op


def merge(group: List[Env], fixed: bool = False) -> Tuple[Env, List[str]]:
    if len(group) == 1:
        return group[0], []
    files = tuple(dict.fromkeys(f for e in group for f in e.target_files))
    if fixed:
        best = min(group, key=lambda e: URGENCY_RANK_FIXED.get(e.urgency, 3)).urgency
    else:
        # As written: a table with no "critical" or "normal", starting from "low", and a strict
        # "<" against a default rank of 2 -- only "high" (or "medium") can ever win.
        best = "low"
        for e in group:
            if URGENCY_RANK_AS_WRITTEN.get(e.urgency, 2) < URGENCY_RANK_AS_WRITTEN.get(best, 2):
                best = e.urgency
    base = group[0]
    merged = dataclasses.replace(
        base,
        description=" | ".join(e.description for e in group),
        target_files=files,
        confidence=max(e.confidence for e in group),
        urgency=best,
        requires_human_ack=any(e.requires_human_ack for e in group),
        routing_override=base.routing_override if fixed else "",   # the real constructor call omits it
    )
    return merged, [e.lease_id for e in group[1:]]


class Coalescer:
    def __init__(self, window_s: float = COALESCE_WINDOW_S, fixed: bool = False) -> None:
        self.window_s = window_s
        self.fixed = fixed
        self.buffer: Dict[str, List[Env]] = {}
        self.opened: Dict[str, float] = {}
        self.acked: List[str] = []

    def _flush_expired(self, now: float) -> List[Env]:
        out = []
        for key in [k for k, t in self.opened.items() if now - t >= self.window_s]:
            group = self.buffer.pop(key, [])
            self.opened.pop(key, None)
            if group:
                merged, absorbed = merge(group, fixed=self.fixed)
                self.acked.extend(absorbed)
                out.append(merged)
        return out

    def on_pop(self, env: Env, now: float) -> List[Env]:
        if env.urgency == "high" or self.window_s <= 0:
            return [env]                            # dispatched at once; buffers are not flushed here
        key = coalesce_key(env)
        if key not in self.buffer:
            self.buffer[key] = []
            self.opened[key] = now                  # the window runs from the FIRST arrival
        self.buffer[key].append(env)
        return self._flush_expired(now)

    def on_idle(self, now: float) -> List[Env]:
        return self._flush_expired(now)

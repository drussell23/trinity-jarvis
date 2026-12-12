"""Reference solution for Exercise 5.3."""
from __future__ import annotations

import hashlib
from typing import Any, Dict, NamedTuple, Optional, Sequence, Set, Tuple

DREAM_IDLE_THRESHOLD_S = 300.0
DREAM_REENTRY_COOLDOWN_S = 60.0
DREAM_MAX_MINUTES = 120.0
LOOP_INTERVAL_S = 30.0
BACKOFF_BASE_S = 60.0
BACKOFF_MAX_S = 1800.0
BACKOFF_EXPONENT_CAP = 16

PROMPT_FAMILY_BY_INSIGHT = {
    "failure_pattern": "failure_repair",
    "file_fragility": "fragility_hardening",
    "success_pattern": "success_extension",
}
PROMPT_FAMILY_NEUTRAL = "general_improvement"
MODEL_CLASS_UNKNOWN = "unwired"

REASONS = {
    "flap_damping": "Flap damping cooldown: ...",
    "no_snapshot": "No health snapshot and no alternative inference backend",
    "prime_unhealthy": "Prime not healthy: status=...",
    "model_not_loaded": "Prime model not loaded",
    "user_active": "User active: idle ...",
    "vm_cold": "VM uptime too short: ... (VM may have been woken for dream, not by user warm traffic)",
    "resource_yield": "ResourceGovernor says yield — system under pressure",
    "budget": "Dream minutes budget exhausted: ...",
    "all_gates_passed": "all_gates_passed",
}


class GateInputs(NamedTuple):
    now: float
    last_user_return: float
    has_dw: bool
    has_claude: bool
    local_lane: bool
    snapshot: bool
    prime_status: str
    prime_model_loaded: bool
    prime_uptime_s: float
    idle_s: float
    should_yield: bool
    compute_minutes: float


def can_dream(g: GateInputs) -> Tuple[bool, str]:
    if g.last_user_return > 0.0 and g.now - g.last_user_return < DREAM_REENTRY_COOLDOWN_S:
        return False, "flap_damping"
    legacy = not (g.has_dw or g.has_claude or g.local_lane)
    if legacy:
        if not g.snapshot:
            return False, "no_snapshot"
        if g.prime_status != "healthy":
            return False, "prime_unhealthy"
        if not g.prime_model_loaded:
            return False, "model_not_loaded"
    if g.idle_s < DREAM_IDLE_THRESHOLD_S:
        return False, "user_active"
    if legacy:
        # Unreachable without a snapshot (gate 1 already refused), but the real code guards it.
        uptime = g.prime_uptime_s if g.snapshot else 0.0
        if uptime < DREAM_IDLE_THRESHOLD_S:
            return False, "vm_cold"
    if g.should_yield:
        return False, "resource_yield"
    if g.compute_minutes >= DREAM_MAX_MINUTES:
        return False, "budget"
    return True, "all_gates_passed"


def emits_dormant(reason_text: str) -> bool:
    low = reason_text.lower()
    return "prime" in low and "healthy" not in low


def exhaustion_cooldown(streak: int, base: float = BACKOFF_BASE_S, cap: float = BACKOFF_MAX_S) -> float:
    return min(cap, base * (2 ** min(streak - 1, BACKOFF_EXPONENT_CAP)))


def job_key(repo_sha: str, policy_hash: str, prompt_family: str, model_class: str) -> str:
    return hashlib.sha256(":".join((repo_sha, policy_hash, prompt_family, model_class)).encode()).hexdigest()


def prompt_family(insights: Sequence[Tuple[str, int, bool]]) -> str:
    # Top ten of ALL insights (stable sort, so ties keep store order); expiry is checked afterwards.
    top = sorted(insights, key=lambda t: t[1], reverse=True)[:10]
    for category, _evidence, expired in top:
        if expired:
            continue
        cat = str(category or "").strip().lower()
        if cat:
            return PROMPT_FAMILY_BY_INSIGHT.get(cat, cat)
    return PROMPT_FAMILY_NEUTRAL


def model_class(dw_model: Optional[str], claude_model: Optional[str]) -> str:
    for model, tier in ((dw_model, "dw"), (claude_model, "claude")):
        if model is None:
            continue
        m = str(model or "").strip()
        return f"{tier}:{m}" if m else tier   # the first wired provider decides, even with no model
    return MODEL_CLASS_UNKNOWN


class JobRegistry:
    def __init__(self) -> None:
        self._completed: Set[str] = set()
        self._blueprints: Dict[str, Tuple[str, str]] = {}
        self._interrupted: Dict[str, Dict[str, Any]] = {}   # insertion order = FIFO

    def is_completed(self, key: str, head: str, policy: str) -> bool:
        if key not in self._completed:
            return False
        bp = self._blueprints.get(key)
        if bp is None or bp != (head, policy):
            self._completed.discard(key)
            return False
        return True

    def store(self, key: str, repo_sha: str, policy_hash: str) -> None:
        self._blueprints[key] = (repo_sha, policy_hash)
        self._completed.add(key)

    def save_interrupted(self, key: str, candidate: Dict[str, Any]) -> None:
        self._interrupted[key] = candidate

    def pick(self, head: str, policy: str, family: str, mclass: str, repo: str = "jarvis") -> Optional[Dict[str, Any]]:
        if self._interrupted:
            key = next(iter(self._interrupted))
            return self._interrupted.pop(key)
        if not head or not policy:
            return None
        return {"repo": repo, "repo_sha": head, "policy_hash": policy,
                "prompt_family": family, "model_class": mclass}

    def completed(self) -> frozenset:
        return frozenset(self._completed)

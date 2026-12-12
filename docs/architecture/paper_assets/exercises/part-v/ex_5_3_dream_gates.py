"""Exercise 5.3 — DreamEngine's readiness gates, exhaustion back-off and job registry (§30.3).

Reimplement, without asyncio or a model, the decision logic of ``DreamEngine``: the ordered gate
chain of ``_can_dream``, the DREAM_DORMANT predicate of ``_dream_loop``, the exhaustion cooldown,
the four-axis job key, the two derived axes (prompt family and model class) and the registry of
completed, stored and interrupted jobs that ``_run_dream_job`` and ``_pick_candidate`` consult.

Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-v -k ex_5_3
Use only the standard library.
"""
from __future__ import annotations

from typing import Any, Dict, NamedTuple, Optional, Sequence, Tuple

# ConsciousnessConfig defaults (types.py:478-480) and dream_engine.py constants (L132, L135-149).
DREAM_IDLE_THRESHOLD_S = 300.0
DREAM_REENTRY_COOLDOWN_S = 60.0
DREAM_MAX_MINUTES = 120.0
LOOP_INTERVAL_S = 30.0
BACKOFF_BASE_S = 60.0
BACKOFF_MAX_S = 1800.0
BACKOFF_EXPONENT_CAP = 16

# _PROMPT_FAMILY_BY_INSIGHT and friends (dream_engine.py:111-120).
PROMPT_FAMILY_BY_INSIGHT = {
    "failure_pattern": "failure_repair",
    "file_fragility": "fragility_hardening",
    "success_pattern": "success_extension",
}
PROMPT_FAMILY_NEUTRAL = "general_improvement"
MODEL_CLASS_UNKNOWN = "unwired"

# The opening words of each refusal reason _can_dream returns (dream_engine.py:485-554); the real
# strings continue with numbers. The DREAM_DORMANT predicate is applied to these texts.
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
    now: float                     # monotonic now
    last_user_return: float        # monotonic time of the last preemption; 0.0 = never
    has_dw: bool
    has_claude: bool
    local_lane: bool
    snapshot: bool                 # does HealthCortex have a snapshot?
    prime_status: str              # snapshot.prime.status
    prime_model_loaded: bool       # bool(snapshot.prime.details.get("model_loaded"))
    prime_uptime_s: float          # snapshot.prime.details.get("uptime_s", 0)
    idle_s: float                  # activity_monitor.last_activity_s()
    should_yield: bool             # await resource_governor.should_yield()
    compute_minutes: float         # metrics.opportunistic_compute_minutes (never reset)


def can_dream(g: GateInputs) -> Tuple[bool, str]:
    """``_can_dream``: return (True, "all_gates_passed") or (False, code), code a key of REASONS.

    In order, first refusal wins:
      0. flap damping: last_user_return > 0 and now - last_user_return < 60 -> "flap_damping";
      1. if there is no alternative backend (no DW, no Claude, local lane off) — the legacy path —
         no snapshot -> "no_snapshot"; prime status != "healthy" -> "prime_unhealthy"; model not
         loaded -> "model_not_loaded";
      2. idle_s < 300 -> "user_active";
      3. legacy path only: prime uptime < 300 -> "vm_cold" (an absent snapshot counts as uptime 0);
      4. should_yield -> "resource_yield";
      5. compute_minutes >= 120 -> "budget".
    """
    raise NotImplementedError


def emits_dormant(reason_text: str) -> bool:
    """The loop's TC24 predicate (dream_engine.py:710): a refusal emits DREAM_DORMANT iff its reason
    text, lower-cased, contains "prime" and does not contain "healthy"."""
    raise NotImplementedError


def exhaustion_cooldown(streak: int, base: float = BACKOFF_BASE_S, cap: float = BACKOFF_MAX_S) -> float:
    """Seconds of cooldown after the ``streak``-th consecutive exhaustion (streak >= 1):
    min(cap, base * 2 ** min(streak - 1, 16))."""
    raise NotImplementedError


def job_key(repo_sha: str, policy_hash: str, prompt_family: str, model_class: str) -> str:
    """``compute_job_key`` (types.py:36-51): the SHA-256 hex digest of the four fields joined by ":"."""
    raise NotImplementedError


def prompt_family(insights: Sequence[Tuple[str, int, bool]]) -> str:
    """``_derive_prompt_family``. ``insights`` is MemoryEngine's insight list in store order, each as
    (category, evidence_count, expired). ``get_pattern_summary`` takes the top ten of ALL insights by
    evidence_count, highest first, with ties in store order (a stable sort); expired ones are not
    removed before the cut. Walk those ten in order, skip expired ones, and return the first
    non-empty ``category.strip().lower()``, mapped through PROMPT_FAMILY_BY_INSIGHT (an unmapped
    category passes through unchanged). Return PROMPT_FAMILY_NEUTRAL if there is none."""
    raise NotImplementedError


def model_class(dw_model: Optional[str], claude_model: Optional[str]) -> str:
    """``_derive_model_class``. None means the provider is not wired; a string is the provider's
    ``_model`` (possibly empty). The first wired provider in the order DW, Claude decides:
    ``"dw:<model>"`` / ``"claude:<model>"`` with the stripped model, or just ``"dw"`` / ``"claude"``
    if the stripped model is empty. With neither wired, MODEL_CLASS_UNKNOWN."""
    raise NotImplementedError


class JobRegistry:
    """The ``_completed_keys`` set, the ``_blueprints`` store (only each blueprint's repo_sha and
    policy_hash matter here) and the ``_interrupted_jobs`` dict of a DreamEngine."""

    def __init__(self) -> None:
        raise NotImplementedError

    def is_completed(self, key: str, head: str, policy: str) -> bool:
        """``_is_job_completed``: False if the key is not completed. If it is, but no blueprint is
        stored under it, or the stored blueprint is stale against (head, policy) (either field
        differs), REMOVE the key from the completed set and return False. Otherwise True."""
        raise NotImplementedError

    def store(self, key: str, repo_sha: str, policy_hash: str) -> None:
        """A parsed blueprint is stored under ``key`` (the blueprint id equals the job key) and the
        key is marked completed."""
        raise NotImplementedError

    def save_interrupted(self, key: str, candidate: Dict[str, Any]) -> None:
        """Remember a preempted candidate under its key (a later save for the same key replaces the
        candidate but keeps the key's original position)."""
        raise NotImplementedError

    def pick(self, head: str, policy: str, family: str, mclass: str, repo: str = "jarvis") -> Optional[Dict[str, Any]]:
        """``_pick_candidate``: if any interrupted job exists, remove and return the OLDEST one
        (FIFO by first save), unchanged. Otherwise, if head or policy is empty, None. Otherwise a
        new candidate ``{"repo", "repo_sha", "policy_hash", "prompt_family", "model_class"}``."""
        raise NotImplementedError

    def completed(self) -> frozenset:
        raise NotImplementedError

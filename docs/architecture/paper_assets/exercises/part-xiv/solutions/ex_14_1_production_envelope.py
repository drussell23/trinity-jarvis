"""Reference solution for Exercise 14.1."""
from __future__ import annotations

from typing import Dict, Iterable, List, Mapping, MutableMapping, Optional, Tuple

PIPELINE_WALL_FRACTION = 0.552
GEN_PIPELINE_FRACTION = 0.75
PROFILES: Dict[str, Tuple[int, int, float]] = {
    "soak": (9000, 1800, 0.50),
    "cockpit": (3600, 900, 0.50),
}
SAFETY_PINS = frozenset({"JARVIS_REMOTE_PUSH_AIRGAP", "JARVIS_ORANGE_PR_ENABLED"})

BUDGET_KEYS = (
    "JARVIS_PIPELINE_TIMEOUT_S",
    "JARVIS_GEN_TIMEOUT_STANDARD_S",
    "JARVIS_GENERATION_TIMEOUT_S",
    "JARVIS_BG_WORKER_OP_TIMEOUT_S",
    "OUROBOROS_OP_STALE_THRESHOLD_S",
    "OUROBOROS_OP_FORCE_CANCEL_S",
    "JARVIS_APPROVAL_DEADLINE_S",
)

RELATIONS = (
    "generation_within_pipeline",
    "worker_covers_pipeline",
    "approval_below_pipeline",
    "stale_above_generation",
    "force_cancel_above_stale",
)


def derive_budgets(wall_s: int) -> Dict[str, int]:
    pipeline = max(60, int(wall_s * PIPELINE_WALL_FRACTION))
    generation = max(30, int(pipeline * GEN_PIPELINE_FRACTION))
    approval = max(30, int(pipeline * 0.5))
    # The staleness threshold is a function of the largest phase budget, never a default.
    stale = max(1200, int(generation * 1.5))
    # Force-cancel sits above the threshold, or it would reap ops not yet called stale.
    force = int(stale * 1.25)
    return {"pipeline": pipeline, "generation": generation, "bg_worker": pipeline,
            "approval": approval, "stale_threshold": stale, "force_cancel": force}


def budget_env(profile: str = "soak", wall_s: Optional[int] = None) -> Dict[str, str]:
    key = (profile or "").strip().lower()
    if key not in PROFILES:
        key = "soak"                      # a typo must not stop boot (the real code warns)
    wall = int(wall_s if wall_s is not None else PROFILES[key][0])
    b = derive_budgets(wall)
    values = (b["pipeline"], b["generation"], b["generation"], b["bg_worker"],
              b["stale_threshold"], b["force_cancel"], b["approval"])
    return {k: str(v) for k, v in zip(BUDGET_KEYS, values)}


def hydrate(target: MutableMapping[str, str], values: Mapping[str, str]) -> Tuple[Dict[str, str], Tuple[str, ...]]:
    applied: Dict[str, str] = {}
    overridden: List[str] = []
    for name, value in values.items():
        if name in target and str(target[name]).strip() != "":
            overridden.append(name)        # operator intent wins, per name
            continue
        target[name] = value               # absent or blank: nobody has spoken for it
        applied[name] = value
    return applied, tuple(sorted(overridden))


def environ_for_tests(environ: Mapping[str, str], declared: Iterable[str],
                      pins: Mapping[str, str]) -> Dict[str, str]:
    names = set(declared)
    out = {k: v for k, v in environ.items() if k not in names}
    out.update(pins)                       # safety pins come back at their safe value
    return out


def _read(env: Mapping[str, str], name: str) -> Optional[float]:
    try:
        return float(env[name])
    except (KeyError, TypeError, ValueError):
        return None


def relation_violations(env: Mapping[str, str]) -> List[str]:
    p, g1, g2, w, s, f, a = (_read(env, k) for k in BUDGET_KEYS)
    checks = {
        "generation_within_pipeline": ((p, g1, g2), lambda: max(g1, g2) <= p),
        "worker_covers_pipeline": ((w, p), lambda: w >= p),
        "approval_below_pipeline": ((a, p), lambda: 0 < a < p),
        "stale_above_generation": ((s, g1, g2), lambda: s > max(g1, g2)),
        "force_cancel_above_stale": ((f, s), lambda: f == 0 or f > s),
    }
    out: List[str] = []
    for name in RELATIONS:
        inputs, holds = checks[name]
        if any(v is None for v in inputs):
            out.append(f"{name}:unreadable")
        elif not holds():
            out.append(name)
    return out

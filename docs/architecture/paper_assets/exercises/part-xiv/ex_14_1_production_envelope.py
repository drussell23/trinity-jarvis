"""Exercise 14.1 — the production envelope: one wall clock, every budget (§79.3, §93.12).

Source: ``backend/core/ouroboros/governance/production_envelope.py`` (jarvis ``9d0399add4``).
Fill in the five functions below. Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-xiv -k ex_14_1
Use only the standard library.
"""
from __future__ import annotations

from typing import Dict, Iterable, List, Mapping, MutableMapping, Tuple

# The two ratios (production_envelope.py:70, :73) and the per-profile session defaults (:76-79):
# profile -> (wall_s, idle_timeout_s, cost_cap_usd).
PIPELINE_WALL_FRACTION = 0.552
GEN_PIPELINE_FRACTION = 0.75
PROFILES: Dict[str, Tuple[int, int, float]] = {
    "soak": (9000, 1800, 0.50),
    "cockpit": (3600, 900, 0.50),
}
#: Kill-switches whose envelope value is the safe side (:107).
SAFETY_PINS = frozenset({"JARVIS_REMOTE_PUSH_AIRGAP", "JARVIS_ORANGE_PR_ENABLED"})

#: The env names the derived budgets are published under (:230-239, :365), in this order:
#: pipeline, generation (twice), worker, stale threshold, force-cancel, approval.
BUDGET_KEYS = (
    "JARVIS_PIPELINE_TIMEOUT_S",
    "JARVIS_GEN_TIMEOUT_STANDARD_S",
    "JARVIS_GENERATION_TIMEOUT_S",
    "JARVIS_BG_WORKER_OP_TIMEOUT_S",
    "OUROBOROS_OP_STALE_THRESHOLD_S",
    "OUROBOROS_OP_FORCE_CANCEL_S",
    "JARVIS_APPROVAL_DEADLINE_S",
)

#: The relations relation_violations checks, by name.
RELATIONS = (
    "generation_within_pipeline",   # both generation keys <= pipeline
    "worker_covers_pipeline",       # worker >= pipeline
    "approval_below_pipeline",      # 0 < approval < pipeline (<= 0 means "wait forever")
    "stale_above_generation",       # stale > largest generation key
    "force_cancel_above_stale",     # force == 0 (never cancel) or force > stale
)


def derive_budgets(wall_s: int) -> Dict[str, int]:
    """The budgets ``build`` derives from one wall clock (production_envelope.py:195-226).

    Returns a dict with exactly the keys ``pipeline``, ``generation``, ``bg_worker``,
    ``approval``, ``stale_threshold`` and ``force_cancel``:

        pipeline        = max(60, int(wall_s * PIPELINE_WALL_FRACTION))
        generation      = max(30, int(pipeline * GEN_PIPELINE_FRACTION))
        bg_worker       = pipeline
        approval        = max(30, int(pipeline * 0.5))
        stale_threshold = max(1200, int(generation * 1.5))
        force_cancel    = int(stale_threshold * 1.25)

    ``int`` truncates toward zero, exactly as the real code does (do the multiplications in
    floating point, in this order). O(1).
    """
    raise NotImplementedError


def budget_env(profile: str = "soak", wall_s: int | None = None) -> Dict[str, str]:
    """The budget part of ``build(profile, wall_s=...).as_env()``: BUDGET_KEYS -> string value.

    The profile is matched after ``strip().lower()``; an unknown (or empty) profile falls back
    to ``soak`` (:183-189). ``wall_s=None`` means the profile's default wall. Values are
    rendered as decimal integer strings (``str(int)``). Both generation keys carry the same
    value. O(1).
    """
    raise NotImplementedError


def hydrate(target: MutableMapping[str, str], values: Mapping[str, str]) -> Tuple[Dict[str, str], Tuple[str, ...]]:
    """Apply ``values`` to ``target`` with the envelope's setdefault rule (:440-446).

    For each name in ``values`` (in iteration order): if ``target`` already has the name with a
    value that is not blank after ``strip()``, leave it and record the name as overridden;
    otherwise (absent, or present but blank) set it and record it as applied.
    Returns ``(applied, overridden)``: ``applied`` maps each name set to its value,
    ``overridden`` is the sorted tuple of names left alone. O(len(values)).
    """
    raise NotImplementedError


def environ_for_tests(environ: Mapping[str, str], declared: Iterable[str],
                      pins: Mapping[str, str]) -> Dict[str, str]:
    """The environment a test subprocess should see (:475-496).

    Every name in ``declared`` is removed BY NAME, whoever set it; then every entry of ``pins``
    is written back with its safe value (re-pinned, never dropped). Everything else passes
    through. Returns a new dict; ``environ`` is not modified. O(len(environ) + len(pins)).
    """
    raise NotImplementedError


def relation_violations(env: Mapping[str, str]) -> List[str]:
    """Which of RELATIONS fail in an EFFECTIVE environment (after hydrate and any overrides).

    Read each budget in BUDGET_KEYS with ``float``. A relation is checked only when every value
    it reads is present and parses; otherwise it is reported as ``"<relation>:unreadable"``.
    Definitions (P pipeline, G1/G2 the two generation keys, W worker, S stale, F force, A
    approval):

        generation_within_pipeline   max(G1, G2) <= P
        worker_covers_pipeline       W >= P
        approval_below_pipeline      0 < A < P
        stale_above_generation       S > max(G1, G2)
        force_cancel_above_stale     F == 0 or F > S

    Returns the failing (or unreadable) relation names, in RELATIONS order; [] when all hold.
    O(1).
    """
    raise NotImplementedError

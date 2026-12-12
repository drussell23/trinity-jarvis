"""Route predicates — pure-data, dependency-free.

Slice 12AD seam closure: this module is the single canonical home for
**route-name set membership predicates** that previously lived inlined
in providers.py and adjacent modules. Centralising them means a
refactor that adds a new ``ProviderRoute`` value (e.g.
``WIRING_VALIDATION``) updates one place, not N.

Why this exists
---------------
Before Slice 12AD, two providers.py call sites (`ClaudeProvider` +
`PrimeProvider`) had identical inlined literals
``_route in ("background", "speculative")`` to decide whether to skip
Venom's multi-round tool loop. That duplication was:

  * a drift hazard — a new route added in :class:`ProviderRoute` could
    silently miss either site, leaving one provider in inconsistent
    skip-policy with the other;
  * impossible to test as a unit — the predicate was string-compared
    inside async generation paths;
  * impossible to enforce as a structural pin — AST searches for
    "route-skip policy" found tuple literals, not a named identifier.

This module replaces both literals with a single named ``frozenset`` +
``should_skip_venom_for_route()`` helper, exported with an ``__all__``
so an AST-pin can verify the providers.py call sites import from here
and the inline literals are gone.

Discipline
----------
* **NO imports from urgency_router** — to avoid circular-import risk
  during providers.py boot. Route names are tracked as bare strings;
  the value parity with :class:`ProviderRoute` is enforced by an
  AST pin in the spine tests, not by runtime import.
* **NO env-var reads of its own** — route taxonomy is a closed-set
  design decision; runtime knobs belong elsewhere (e.g. cost_governor's
  ``JARVIS_OP_COST_ROUTE_*`` factors). The ONE question this module
  delegates is economic — "is the active lane free?" — and it asks the
  resolver that already owns the answer (``candidate_generator.
  _free_lane_active``, with its credential re-read and its pins) rather
  than keeping a second opinion about money.
* **A skip carries its REASON as data.** ``background`` and
  ``speculative`` skip Venom to save MONEY; ``wiring_validation`` skips
  it because a no-op patch is the structurally-correct answer for a
  smoke fixture. Only the first reason dissolves on a lane whose
  marginal cost is zero — measured 2026-09-06 (bt-2026-09-06-074921):
  an exploration-trained local model answered a BACKGROUND op with a
  tool call, the route had skipped the loop by name alone, and the op
  was shed three times in three seconds on a $0 lane.
* **NEVER raises** — predicates accept any string, return bool.
* **frozenset, not set** — immutable; safe to share, safe to use
  as default for keyword args.

Manifesto compliance
--------------------
* §5 Intelligence-driven routing — set-membership over a closed
  taxonomy, not regex or LLM classification.
* §7 Absolute observability — named predicate is greppable; the
  AST pin enforces single-seam usage.
"""

from __future__ import annotations

import logging
from types import MappingProxyType
from typing import FrozenSet, Mapping, Optional

logger = logging.getLogger(__name__)

__all__ = [
    "COST_OPTIMIZED_ROUTES",
    "GEMMA_PROMPT_PRUNE_ROUTES",
    "VENOM_SKIP_REASONS",
    "VENOM_SKIP_ROUTES",
    "is_cost_optimized_route",
    "lane_is_free",
    "should_prune_prompt_for_route",
    "should_skip_venom_for_route",
]


# ---------------------------------------------------------------------------
# VENOM_SKIP_ROUTES — routes that structurally skip Venom tool loop
# ---------------------------------------------------------------------------
#
# Members (string-equal to ``ProviderRoute.<NAME>.value``):
#
#   * ``"background"``       — cost-optimized DW-only route; Claude is
#                              never invoked, so tool-loop is moot.
#   * ``"speculative"``      — fire-and-forget DW batch; no time budget
#                              for tool rounds.
#   * ``"wiring_validation"`` — Slice 12AD: smoke/wiring-validation
#                              fixtures with ``purpose=="wiring_validation"
#                              ∧ real_benchmark==False``. A no-op patch
#                              is the structurally-correct answer
#                              (trivially-passing test). Multi-round
#                              tool exploration would burn budget on a
#                              fixture that needs none.
#
# **EXCEPTION** (mirrored by callers): read-only ops keep the tool loop
# enabled regardless of route, because tool_executor refuses mutation
# tools under the read-only contract (cost-escalation impossible) and
# the loop is the only way read-only cartography ops produce useful
# output. Callers apply the read-only escape hatch around the
# predicate; this module stays route-only.

#: WHY each route skips the loop. ``cost``: the skip exists to save money
#: on a metered provider, and is void on a free lane. ``fixture``: the
#: skip is about what the op IS, not what it costs, and holds everywhere.
VENOM_SKIP_REASONS: Mapping[str, str] = MappingProxyType({
    "background": "cost",
    "speculative": "cost",
    "wiring_validation": "fixture",
})

#: The closed set, DERIVED from the reasons so the two can never disagree.
VENOM_SKIP_ROUTES: FrozenSet[str] = frozenset(VENOM_SKIP_REASONS)

#: Routes whose whole contract is frugality — the ones every cost-motivated
#: policy (Venom skip, swarm decline) asks about.
COST_OPTIMIZED_ROUTES: FrozenSet[str] = frozenset(
    route for route, why in VENOM_SKIP_REASONS.items() if why == "cost"
)


def is_cost_optimized_route(route: str) -> bool:
    """True iff ``route`` exists to spend as little as possible."""
    return route in COST_OPTIMIZED_ROUTES


def lane_is_free() -> bool:
    """Whether the active generation lane has ~zero marginal cost per op.

    Delegates to the ONE economic resolver (``candidate_generator.
    _free_lane_active``: local lane configured AND no paid credential,
    with the TTL-bounded ``.env`` re-read that lets a key added mid-run
    revoke the answer). The cheap master is consulted first so a host
    with no local lane never pays the generator's import for a question
    whose answer is already "no". NEVER raises — an unprovable answer is
    False, which preserves the cost-averse behaviour exactly.
    """
    try:
        from backend.core.ouroboros.governance.local_inference_director import (  # noqa: PLC0415
            local_prime_enabled,
        )
        if not local_prime_enabled():
            return False
        from backend.core.ouroboros.governance.candidate_generator import (  # noqa: PLC0415
            _free_lane_active,
        )
        return bool(_free_lane_active())
    except Exception:  # noqa: BLE001 — an unprovable answer is "not free"
        logger.debug("[route_predicates] lane economics unavailable", exc_info=True)
        return False


def should_skip_venom_for_route(
    route: str, *, lane_free: Optional[bool] = None,
) -> bool:
    """Whether Venom's multi-round tool loop is skipped for ``route``.

    The route's skip REASON decides how the answer is resolved: a
    ``fixture`` skip holds everywhere; a ``cost`` skip holds only while
    the active lane is metered, because on a free lane the skip saves
    nothing and forfeits exploration — and an exploration-trained model
    denied its loop answers with a tool call the loop is not there to run.

    ``lane_free`` lets a caller that already resolved the economics pass
    the answer in; unset, it is resolved through :func:`lane_is_free`.
    Accepts any string (including ``""``); only exact lowercase matches
    against the closed set can return True. NEVER raises.

    Callers are responsible for the read-only escape hatch:

        skip = should_skip_venom_for_route(route) and not is_read_only
    """
    why = VENOM_SKIP_REASONS.get(route)
    if why is None:
        return False
    if why != "cost":
        return True
    free = lane_is_free() if lane_free is None else bool(lane_free)
    return not free


# ---------------------------------------------------------------------------
# GEMMA_PROMPT_PRUNE_ROUTES — routes that route to Gemma 4 31B
# ---------------------------------------------------------------------------
#
# Members:
#
#   * ``"background"``  — DW-only route; runs on Gemma 4 31B which
#                         can't survive 11K-token prompts in a 180s
#                         budget. The BG prompt is pruned to goal +
#                         target file + output schema only.
#   * ``"speculative"`` — same model, same pruning rationale.
#
# **Deliberately does NOT include** ``"wiring_validation"`` — the
# Slice 12AD route bypasses Venom for cost (set-membership in
# :data:`VENOM_SKIP_ROUTES`) but the actual provider call still goes
# through the standard Claude path (single-chunk generation against
# the no-op-passes structural contract). No Gemma involvement → no
# prompt-size pruning needed. Separating this set from
# :data:`VENOM_SKIP_ROUTES` makes that distinction explicit and
# defends against future drift.

GEMMA_PROMPT_PRUNE_ROUTES: FrozenSet[str] = frozenset({
    "background",
    "speculative",
})


def should_prune_prompt_for_route(route: str) -> bool:
    """True iff the given route runs on a model whose context
    budget requires pruning the GENERATE prompt down to the
    goal + target file + output schema essentials.

    Currently: BACKGROUND + SPECULATIVE (Gemma 4 31B). Not
    WIRING_VALIDATION (routes through Claude, no pruning needed).

    Pure set-membership; NEVER raises.
    """
    return route in GEMMA_PROMPT_PRUNE_ROUTES

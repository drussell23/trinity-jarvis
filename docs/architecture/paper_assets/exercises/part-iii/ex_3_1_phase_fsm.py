"""Exercise 3.1 — closing the phase table and finding its cycles (§8.3).

The phase state machine of O+V is a hand-written table of FORWARD moves
(``op_context.py:165-225``). At import time every terminal phase is added to every
non-terminal phase's set (``_inject_terminal_reachability``, ``op_context.py:255``) and the
result is checked (``_verify_terminal_invariant``, ``op_context.py:268``). Here phases are
plain strings and tables are ``dict[str, set[str]]``.

Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-iii -k ex_3_1
Use only the standard library.
"""
from __future__ import annotations

from typing import Dict, FrozenSet, Iterable, List, Mapping, Optional, Set

# OperationPhase, in declaration order (op_context.py:135-154).
PHASES = (
    "CLASSIFY", "ROUTE", "CONTEXT_EXPANSION", "PLAN", "GENERATE", "GENERATE_RETRY",
    "VALIDATE", "VALIDATE_RETRY", "GATE", "APPROVE", "APPLY", "VERIFY", "VISUAL_VERIFY",
    "COMPLETE", "CANCELLED", "EXPIRED", "POSTMORTEM",
)

# TERMINAL_PHASES (op_context.py:227-232).
TERMINALS = frozenset({"COMPLETE", "CANCELLED", "EXPIRED", "POSTMORTEM"})

# PHASE_TRANSITIONS as written, before terminal injection (op_context.py:165-225).
FORWARD: Dict[str, Set[str]] = {
    "CLASSIFY": {"ROUTE"},
    "ROUTE": {"CONTEXT_EXPANSION", "PLAN", "GENERATE"},
    "CONTEXT_EXPANSION": {"PLAN", "GENERATE"},
    "PLAN": {"GENERATE"},
    "GENERATE": {"VALIDATE", "GENERATE_RETRY"},
    "GENERATE_RETRY": {"VALIDATE", "GENERATE_RETRY"},
    "VALIDATE": {"GATE", "VALIDATE_RETRY"},
    "VALIDATE_RETRY": {"GATE", "VALIDATE_RETRY"},
    "GATE": {"APPROVE", "APPLY"},
    "APPROVE": {"APPLY"},
    "APPLY": {"VERIFY"},
    "VERIFY": {"VISUAL_VERIFY"},
    "VISUAL_VERIFY": {"VALIDATE_RETRY"},
    "COMPLETE": set(),
    "CANCELLED": set(),
    "EXPIRED": set(),
    "POSTMORTEM": set(),
}


def close_table(forward: Mapping[str, Iterable[str]], terminals: Iterable[str]) -> Dict[str, Set[str]]:
    """Return a NEW table in which every non-terminal phase also allows every terminal.

    Terminal phases keep exactly the targets they had (normally none; ``verify_closed`` is what
    rejects a terminal with outgoing edges). The input must not be modified. The function is
    idempotent: ``close_table(close_table(t, T), T) == close_table(t, T)``.
    Time O(V * |T| + E).
    """
    raise NotImplementedError


def verify_closed(table: Mapping[str, Iterable[str]], terminals: Iterable[str]) -> None:
    """Raise ``ValueError`` unless the terminal-reachability invariant holds.

    The invariant (op_context.py:268-291): every terminal phase present as a key has no outgoing
    transition, and every non-terminal key allows every terminal. The message must name the
    offending phase. Return None when the table is closed.
    """
    raise NotImplementedError


def is_legal(table: Mapping[str, Iterable[str]], src: str, dst: str) -> bool:
    """True iff ``dst`` is in ``table[src]``. An unknown ``src`` allows nothing (the
    ``PHASE_TRANSITIONS.get(phase, set())`` of ``advance``, op_context.py:1618). O(1) for sets."""
    raise NotImplementedError


def cyclic_components(table: Mapping[str, Iterable[str]]) -> List[FrozenSet[str]]:
    """The strongly connected components of the table's graph that contain a cycle.

    A component counts when it has two or more phases, or one phase with a self-loop. Targets
    that are not keys are nodes with no outgoing edges. Return the components sorted by their
    sorted member lists. Must run in O(V + E) (Tarjan or Kosaraju; recursion is fine at this size).
    """
    raise NotImplementedError


def shortest_path(table: Mapping[str, Iterable[str]], src: str, dst: str,
                  avoid: Iterable[str] = ()) -> Optional[List[str]]:
    """The fewest-transition path from ``src`` to ``dst`` as a list of phases, both ends included.

    Phases in ``avoid`` may not be visited (``src`` and ``dst`` are never avoided). When several
    shortest paths exist, return the one found by breadth-first search that expands each phase's
    targets in ``PHASES`` order (names not in ``PHASES`` last, alphabetically). ``src == dst``
    gives ``[src]``. No path gives None. O(V + E).
    """
    raise NotImplementedError

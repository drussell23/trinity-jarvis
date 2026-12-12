"""Exercise 7.4 — the ExplorationLedger: diversity-weighted scoring, floors and the verdict (§47).

Reimplement the pure scoring module backend/core/ouroboros/governance/exploration_engine.py
(jarvis 9d0399add4): ``ExplorationLedger.from_records`` (:231), ``diversity_score`` (:268-332),
``categories_covered`` (:334), ``ExplorationFloors.from_env`` (:610) with ``_read_float_env`` /
``_read_int_env`` (:434-451), and ``evaluate_exploration`` (:749). Then add the one-line fix the
§47.6 walkthrough proposes, behind a keyword argument.

Left out: the adapted per-category weights and adapted required categories (both default off, so
every category weight is 1.0 here), ``output_bytes``, and the retry-feedback text.

Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-vii -k ex_7_4
Use only the standard library. (No ``from __future__ import annotations``: the test loader does not
register the module in ``sys.modules``, which ``dataclass`` needs for string annotations.)
"""
from dataclasses import dataclass
from typing import FrozenSet, Iterable, List, Mapping, Optional

# Categories are plain strings here; the real module uses a str Enum with these values.
COMPREHENSION, DISCOVERY, CALL_GRAPH, STRUCTURE, HISTORY = (
    "comprehension", "discovery", "call_graph", "structure", "history")

# exploration_engine.py:59-78 and :102-112.
TOOL_CATEGORY = {
    "read_file": COMPREHENSION,
    "list_dir": DISCOVERY, "search_code": DISCOVERY, "glob_files": DISCOVERY,
    "get_callers": CALL_GRAPH,
    "list_symbols": STRUCTURE,
    "git_blame": HISTORY, "git_log": HISTORY, "git_diff": HISTORY,
}
TOOL_WEIGHT = {
    "read_file": 1.0, "list_dir": 0.5, "search_code": 1.5, "glob_files": 0.5,
    "get_callers": 2.5, "list_symbols": 1.5, "git_blame": 2.0, "git_log": 1.5, "git_diff": 1.5,
}
DUPLICATE_WEIGHT_FACTOR = 0.0   # :117
BASE_SCORE_CAP = 15.0           # :128

# _DEFAULT_FLOORS, exploration_engine.py:374-431: (min_score, min_categories, required).
DEFAULT_FLOORS = {
    "trivial": (0.0, 0, frozenset()),
    "simple": (3.5, 2, frozenset()),
    "moderate": (8.0, 3, frozenset()),
    "complex": (10.0, 3, frozenset()),
    "architectural": (11.0, 4, frozenset({CALL_GRAPH, HISTORY})),
}


@dataclass(frozen=True)
class Call:
    tool_name: str
    arguments_hash: str
    succeeded: bool = True


@dataclass(frozen=True)
class Floors:
    complexity: str
    min_score: float
    min_categories: int
    required: FrozenSet[str] = frozenset()


@dataclass(frozen=True)
class Verdict:
    sufficient: bool
    score: float
    score_deficit: float
    covered: FrozenSet[str]
    missing: FrozenSet[str]
    category_deficit: int


def calls_from_records(records: Iterable[object]) -> List[Call]:
    """Duck-typed records -> calls, in order (``from_records``).

    Keep a record only if its ``tool_name`` attribute is a key of TOOL_CATEGORY (exact match; a
    missing attribute or None is dropped). ``status`` missing or None means success; otherwise take
    ``status.value`` if it has one, else ``str(status)``, and success means that string lower-cased
    equals ``"success"``. ``arguments_hash`` becomes ``str(hash or "")``. O(n).
    """
    raise NotImplementedError


def categories_covered(calls: Iterable[Call]) -> FrozenSet[str]:
    """Categories with at least one SUCCESSFUL call, counting each ``(tool, hash)`` key once
    among successful calls (a failed call followed by the same call succeeding still covers).
    Unknown tools never cover. O(n)."""
    raise NotImplementedError


def diversity_score(calls: Iterable[Call], *, score_failed_calls: bool = True) -> float:
    """``round(min(base, BASE_SCORE_CAP) * multiplier, 3)``.

    ``base`` sums TOOL_WEIGHT over calls in order, a call whose ``(tool, hash)`` key was already
    seen adding ``weight * DUPLICATE_WEIGHT_FACTOR``. With ``score_failed_calls=True`` (the code
    as shipped) failed calls are included in ``base`` and in ``seen``; with ``False`` (the proposed
    fix) failed calls are skipped entirely in this loop. ``multiplier`` is 0.0 if no category is
    covered, else ``1 + 0.5 * (n - 1)`` for ``n = len(categories_covered(calls))``. Unknown tools
    weigh 0. O(n).
    """
    raise NotImplementedError


def floors_for(complexity: Optional[str], env: Optional[Mapping[str, str]] = None) -> Floors:
    """``ExplorationFloors.from_env`` with *env* in place of ``os.environ`` (None means {}).

    Normalise ``(complexity or "").strip().lower()``; empty or not in DEFAULT_FLOORS becomes
    ``"moderate"``. Override ``min_score`` from ``JARVIS_EXPLORATION_MIN_SCORE_<C>`` with
    ``float(raw)`` and ``min_categories`` from ``JARVIS_EXPLORATION_MIN_CATEGORIES_<C>`` with
    ``int(raw)`` (``<C>`` is the normalised name upper-cased); a missing or empty value, or one that
    raises ValueError/TypeError, keeps the default. Required categories never come from env.
    """
    raise NotImplementedError


def evaluate(calls: Iterable[Call], floors: Floors, *, score_failed_calls: bool = True) -> Verdict:
    """All three conditions, every deficit reported (``evaluate_exploration``).

    ``sufficient = score >= min_score and len(covered) >= min_categories and not missing`` with
    ``missing = required - covered``; ``score_deficit = round(max(0, min_score - score), 3)``;
    ``category_deficit = max(0, min_categories - len(covered))``.
    """
    raise NotImplementedError

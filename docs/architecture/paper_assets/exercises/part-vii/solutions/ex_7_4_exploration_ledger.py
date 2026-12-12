"""Reference solution for Exercise 7.4."""
from dataclasses import dataclass
from typing import FrozenSet, Iterable, List, Mapping, Optional

COMPREHENSION, DISCOVERY, CALL_GRAPH, STRUCTURE, HISTORY = (
    "comprehension", "discovery", "call_graph", "structure", "history")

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
DUPLICATE_WEIGHT_FACTOR = 0.0
BASE_SCORE_CAP = 15.0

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
    out: List[Call] = []
    for rec in records or ():
        tool = getattr(rec, "tool_name", None)
        if not tool or tool not in TOOL_CATEGORY:     # renamed, unknown and mutator tools vanish
            continue
        status = getattr(rec, "status", None)
        if status is None:
            ok = True                                  # fails open; real records always carry one
        else:
            ok = str(getattr(status, "value", str(status))).lower() == "success"
        out.append(Call(tool, str(getattr(rec, "arguments_hash", "") or ""), ok))
    return out


def categories_covered(calls: Iterable[Call]) -> FrozenSet[str]:
    seen, cats = set(), set()
    for c in calls:
        if not c.succeeded or c.tool_name not in TOOL_CATEGORY:
            continue
        key = (c.tool_name, c.arguments_hash)
        if key in seen:
            continue
        seen.add(key)                                  # only successful keys are remembered here
        cats.add(TOOL_CATEGORY[c.tool_name])
    return frozenset(cats)


def diversity_score(calls: Iterable[Call], *, score_failed_calls: bool = True) -> float:
    calls = list(calls)
    seen, base = set(), 0.0
    for c in calls:
        if not score_failed_calls and not c.succeeded:
            continue                                   # the fix: failures earn nothing at all
        w = TOOL_WEIGHT.get(c.tool_name, 0.0)
        key = (c.tool_name, c.arguments_hash)
        if key in seen:
            base += w * DUPLICATE_WEIGHT_FACTOR
        else:
            seen.add(key)
            base += w
    base = min(base, BASE_SCORE_CAP)                   # the cap applies BEFORE the multiplier
    n = len(categories_covered(calls))
    mult = 0.0 if n == 0 else 1.0 + 0.5 * (n - 1)
    return round(base * mult, 3)


def _env_value(env: Mapping[str, str], name: str, default, parse):
    raw = env.get(name)
    if raw is None or raw == "":
        return parse(default)
    try:
        return parse(raw)
    except (TypeError, ValueError):
        return parse(default)


def floors_for(complexity: Optional[str], env: Optional[Mapping[str, str]] = None) -> Floors:
    env = env if env is not None else {}
    c = (complexity or "").strip().lower() or "moderate"
    if c not in DEFAULT_FLOORS:
        c = "moderate"
    score, cats, req = DEFAULT_FLOORS[c]
    return Floors(
        complexity=c,
        min_score=_env_value(env, f"JARVIS_EXPLORATION_MIN_SCORE_{c.upper()}", score, float),
        min_categories=_env_value(env, f"JARVIS_EXPLORATION_MIN_CATEGORIES_{c.upper()}", cats, int),
        required=req,                                  # structural: not tunable from env
    )


def evaluate(calls: Iterable[Call], floors: Floors, *, score_failed_calls: bool = True) -> Verdict:
    calls = list(calls)
    score = diversity_score(calls, score_failed_calls=score_failed_calls)
    covered = categories_covered(calls)
    missing = frozenset(floors.required) - covered
    return Verdict(
        sufficient=(score >= floors.min_score and len(covered) >= floors.min_categories
                    and not missing),
        score=score,
        score_deficit=round(max(0.0, floors.min_score - score), 3),
        covered=covered,
        missing=missing,
        category_deficit=max(0, floors.min_categories - len(covered)),
    )

"""summary -- a run read back: p50, p95 and p99 of every metric, and the counts.

    python -m scripts.benchmarks.sight summary RUN.jsonl [RUN.jsonl ...]
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from typing import Any, Dict, Iterable, List, Mapping, Sequence, Tuple

from . import rows

QUANTILES = (0.50, 0.95, 0.99)
Key = Tuple[int, str, str, str, str]


def _key(row: Mapping[str, Any]) -> Key:
    case = json.dumps(row.get("case") or {}, sort_keys=True, separators=(",", ":"))
    return (int(row.get("level", -1)), str(row.get("scenario", "")), case, str(row.get("provider_path", "")),
            str(row.get("what", "")))


def _numeric(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def groups(found: Iterable[Mapping[str, Any]]) -> Dict[Key, Dict[str, Any]]:
    """Per (level, scenario, case, provider path, what): each metric's values, the outcomes, the cost."""
    out: Dict[Key, Dict[str, Any]] = {}
    for row in rows.of_kind(found, "sample"):
        group = out.setdefault(_key(row), {"metrics": defaultdict(list), "outcomes": Counter(), "cost_usd": 0.0})
        group["outcomes"][str(row.get("outcome", ""))] += 1
        group["cost_usd"] += float(row.get("cost_usd") or 0.0)
        for name, value in (row.get("metrics") or {}).items():
            if _numeric(value):
                group["metrics"][name].append(float(value))
    return out


def lines(found: Sequence[Mapping[str, Any]]) -> List[List[Any]]:
    """One line per group and metric: where, what, n, p50, p95, p99."""
    from backend.core.sovereign_observer.report import quantile

    body: List[List[Any]] = []
    for key, group in sorted(groups(found).items()):
        level, scenario, case, path, what = key
        where = [f"L{level}", scenario, case if case != "{}" else "", path, what]
        outcomes = " ".join(f"{name}={count}" for name, count in sorted(group["outcomes"].items()))
        for name, values in sorted(group["metrics"].items()):
            body.append([*where, name, len(values), *(quantile(values, q) for q in QUANTILES), outcomes])
        if not group["metrics"]:
            body.append([*where, "-", sum(group["outcomes"].values()), None, None, None, outcomes])
    return body


def text(found: Sequence[Mapping[str, Any]], path: str = "") -> str:
    from backend.core.sovereign_observer.report import table

    ends = rows.of_kind(found, "end")
    ended = "no end row: the run was cut short"
    if ends:
        why = ends[-1].get("why")
        ended = f"{ends[-1].get('outcome')} ({why})" if why else str(ends[-1].get("outcome"))
    cost = sum(float(row.get("cost_usd") or 0.0) for row in rows.of_kind(found, "sample"))
    head = ["level", "scenario", "case", "path", "what", "metric", "n", "p50", "p95", "p99", "outcomes"]
    title = f"{path or 'run'}: ended {ended}; ${cost:.4f} spent"
    return table(title, head, lines(found))


def main(argv: List[str]) -> int:
    if not argv:
        print("usage: python -m scripts.benchmarks.sight summary RUN.jsonl [RUN.jsonl ...]")
        return 2
    for path in argv:
        print(text(rows.load(path), path))
    return 0

"""Reference solution for Exercise 14.6."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, FrozenSet, List, Mapping, Optional, Sequence, Set, Tuple

GENUINE_DRAW_KINDS = frozenset({"primary", "sibling", "unknown", ""})
CATEGORICAL_STATUSES = frozenset({"noop"})
FLAT_EPS = 1e-6

Row = Dict[str, Any]


def is_genuine_row(meta: Optional[Mapping[str, Any]], admit_categorical_retries: bool = True) -> bool:
    m = meta or {}
    kind = str(m.get("draw_kind", "") or "")
    if kind in GENUINE_DRAW_KINDS:
        return True
    if not admit_categorical_retries or kind != "retry":
        return False          # a repair answered a DIFFERENT prompt; no status can undo that
    # A retry re-answers the same prompt; only a categorical answer (a refusal) is not a near-twin.
    return str(m.get("candidate_status", "") or "") in CATEGORICAL_STATUSES


def schema_admits(meta: Optional[Mapping[str, Any]], accepted: Optional[FrozenSet[str]]) -> bool:
    if accepted is None:
        return True
    return str((meta or {}).get("output_schema") or "") in accepted


def apply_landing_label(row: Row, label: Optional[Mapping[str, Any]]) -> Row:
    if not label or not label.get("landed"):
        return row
    meta = dict(row.get("metadata") or {})
    meta["landed_commit"] = label.get("commit_sha", "")
    meta["landed"] = True
    meta["landing_surviving"] = bool(label.get("surviving"))
    out = dict(row)
    if label.get("surviving"):
        # Proven to be on the branch and still there: the strongest label the corpus can carry.
        out["outcome"] = "success"
        out["confidence"] = 1.0
        meta["should_train"] = True
        meta["verdict_source"] = "landing_provenance"
    out["metadata"] = meta
    return out


@dataclass
class ReadStats:
    malformed: int = 0
    held_out: int = 0
    off_contract: Dict[str, int] = field(default_factory=dict)


def read_corpus(
    files: Mapping[str, str],
    *,
    labels: Mapping[str, Mapping[str, Any]],
    accepted: Optional[FrozenSet[str]] = None,
    held_ops: FrozenSet[str] = frozenset(),
    held_prompts: FrozenSet[str] = frozenset(),
    trainable_only: bool = True,
    genuine_only: bool = True,
    admit_categorical_retries: bool = True,
) -> Tuple[List[Row], ReadStats]:
    stats = ReadStats()
    seen: Set[Tuple[str, str]] = set()
    out: List[Row] = []
    for name in sorted(n for n in files if n.endswith(".jsonl")):
        for line in files[name].splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                stats.malformed += 1          # counted, never silent
                continue
            if row.get("event_type") != "interaction":
                continue
            if not row.get("user_input") or not row.get("assistant_output"):
                continue
            # The label joins BEFORE the should_train filter: a landed, surviving row is trainable
            # whatever the recorder thought of it at the time.
            row = apply_landing_label(row, labels.get(str(row.get("event_id", ""))))
            meta = row.get("metadata") or {}
            if trainable_only and not meta.get("should_train", False):
                continue
            if genuine_only and not is_genuine_row(meta, admit_categorical_retries):
                continue
            if not schema_admits(meta, accepted):
                tag = str(meta.get("output_schema") or "") or "untagged"
                stats.off_contract[tag] = stats.off_contract.get(tag, 0) + 1
                continue
            op = str(meta.get("op_id", "") or "")
            if (held_ops and op in held_ops) or (held_prompts and hashlib.sha256(
                    str(row.get("user_input")).encode("utf-8")).hexdigest() in held_prompts):
                stats.held_out += 1          # every row of a verification task, siblings included
                continue
            key = (op, str(meta.get("candidate_hash", "") or ""))
            if key[1]:
                if key in seen:
                    continue
                seen.add(key)
            out.append(row)
    return out, stats


def is_flat(scores: Sequence[float]) -> bool:
    if len(scores) < 2:
        return True
    return (max(scores) - min(scores)) < FLAT_EPS


def analyse(
    rows: Sequence[Row],
    *,
    key: Callable[[str], str],
    score_group: Callable[[List[str], str], List[float]],
    min_group: int = 2,
    min_spread: float = 0.0,
) -> Dict[str, Any]:
    groups: Dict[str, List[Row]] = {}
    for row in rows:
        groups.setdefault(key(row.get("user_input")), []).append(row)
    below = 0
    trainable: List[str] = []
    excluded: List[str] = []
    for members in groups.values():
        prompt = str(members[0].get("user_input") or "")   # a real prompt, never the key
        if len(members) < max(2, min_group):
            below += 1
            continue
        scores = [float(s) for s in score_group([str(r.get("assistant_output") or "") for r in members], prompt)]
        span = (max(scores) - min(scores)) if scores else 0.0
        if is_flat(scores):
            excluded.append("flat")
        elif span < min_spread:
            excluded.append("below_min_spread")
        else:
            trainable.append(prompt)
    return {"rows": len(rows), "prompts": len(groups), "groups_below_min": below,
            "flat_groups": len(excluded), "trainable_groups": len(trainable),
            "trainable_prompts": trainable, "excluded_by": excluded}


def exit_code(report: Mapping[str, Any], min_groups: int = 1) -> int:
    return 0 if report["trainable_groups"] >= min_groups else 2

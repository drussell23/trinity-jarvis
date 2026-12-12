"""Exercise 14.6 — the GRPO corpus reader and the contrast gate (§93.11).

Source: ``reactor-core/reactor_core/training/grpo_pipeline.py:252-485`` (row predicates and
``iter_trajectory_rows``), ``reactor-core/scripts/grpo_preflight.py:163-338`` (``analyse`` and the
exit code) and ``reactor-core/reactor_core/training/grpo_reward.py:62, :114-120`` (Reactor ``ea646a6``).
Fill in the functions below. Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-xiv -k ex_14_6
Use only the standard library.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, FrozenSet, List, Mapping, Optional, Sequence, Tuple

#: grpo_pipeline.py:62 and :87; grpo_reward.py:62.
GENUINE_DRAW_KINDS = frozenset({"primary", "sibling", "unknown", ""})
CATEGORICAL_STATUSES = frozenset({"noop"})
FLAT_EPS = 1e-6

Row = Dict[str, Any]


def is_genuine_row(meta: Optional[Mapping[str, Any]], admit_categorical_retries: bool = True) -> bool:
    """Does the row answer the op's own GENERATE prompt? (grpo_pipeline.py:252-280)

    ``draw_kind`` (missing or None counts as ``""``) in GENUINE_DRAW_KINDS -> True. Otherwise,
    only when ``admit_categorical_retries`` is on: a ``retry`` whose ``candidate_status`` is in
    CATEGORICAL_STATUSES -> True. Everything else, ``repair`` at any status included -> False.
    ``meta`` None counts as ``{}``.
    """
    raise NotImplementedError


def schema_admits(meta: Optional[Mapping[str, Any]], accepted: Optional[FrozenSet[str]]) -> bool:
    """Was the row's prompt written under a contract still in force? (:294-312)

    ``accepted`` None: no filter, True. Otherwise ``str(meta.get("output_schema") or "")`` must be
    in ``accepted``; an untagged row is therefore excluded whenever a filter is set.
    """
    raise NotImplementedError


def apply_landing_label(row: Row, label: Optional[Mapping[str, Any]]) -> Row:
    """Join a git-proven landing label onto a row (:360-378). Pure: never mutates ``row``.

    No label, or a label whose ``landed`` is falsy: return ``row`` itself. Otherwise return a new
    row whose ``metadata`` is a copy with ``landed_commit`` (the label's ``commit_sha``, default
    ``""``), ``landed`` True and ``landing_surviving`` (bool of the label's ``surviving``). When the
    label says ``surviving``, the new row also gets ``outcome="success"``, ``confidence=1.0``, and
    its metadata ``should_train=True`` and ``verdict_source="landing_provenance"``.
    """
    raise NotImplementedError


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
    """``iter_trajectory_rows`` over an in-memory corpus (:381-485).

    ``files`` maps a file name to its text; only names ending in ``.jsonl`` are read, in sorted
    name order, line by line (each line stripped; blank lines skipped). For every line, in this
    order:

    1. not valid JSON -> ``stats.malformed += 1``, skip;
    2. ``event_type`` is not ``"interaction"``, or ``user_input`` / ``assistant_output`` is falsy
       -> skip silently;
    3. apply ``labels.get(str(row.get("event_id", "")))`` with ``apply_landing_label``;
    4. ``trainable_only`` and the metadata's ``should_train`` is falsy -> skip;
    5. ``genuine_only`` and not ``is_genuine_row`` -> skip;
    6. not ``schema_admits`` -> ``stats.off_contract[tag] += 1`` where tag is the row's
       ``output_schema`` or ``"untagged"``, skip;
    7. held out -> ``stats.held_out += 1``, skip. A row is held out when ``held_ops`` is non-empty
       and its metadata ``op_id`` (``str(... or "")``) is in it, or ``held_prompts`` is non-empty and
       the lower-case sha256 hex of ``str(user_input)`` (UTF-8) is in it;
    8. key ``(op_id, candidate_hash)`` (both ``str(... or "")``): when the hash is non-empty and the
       key was seen before, skip (first seen wins); otherwise remember it and emit the row.

    A missing ``metadata`` counts as ``{}``. Returns the emitted rows (after step 3, so a landed row
    carries its label) and the stats. O(total lines).
    """
    raise NotImplementedError


def is_flat(scores: Sequence[float]) -> bool:
    """The trainer's flat-group predicate (grpo_reward.py:114-120): fewer than two scores, or
    ``max - min < FLAT_EPS``."""
    raise NotImplementedError


def analyse(
    rows: Sequence[Row],
    *,
    key: Callable[[str], str],
    score_group: Callable[[List[str], str], List[float]],
    min_group: int = 2,
    min_spread: float = 0.0,
) -> Dict[str, Any]:
    """The corpus gate (grpo_preflight.py:163-283), minus its report decoration.

    Group the rows by ``key(row["user_input"])`` in order of first appearance. For each group:
    its prompt is the FIRST row's ``user_input``; a group with fewer than ``max(2, min_group)``
    rows counts in ``groups_below_min`` and is not scored. Otherwise score it once with
    ``score_group([assistant_output of each row], prompt)``; it is excluded as ``"flat"`` when
    ``is_flat(scores)``, else as ``"below_min_spread"`` when ``max - min < min_spread``; otherwise it
    is trainable. Return a dict with:

        rows               number of rows
        prompts            number of groups
        groups_below_min   int
        flat_groups        number of excluded groups (either reason)
        trainable_groups   int
        trainable_prompts  the trainable groups' prompts, in group order
        excluded_by        the excluded groups' reasons, in group order

    O(rows) plus one ``score_group`` call per scored group.
    """
    raise NotImplementedError


def exit_code(report: Mapping[str, Any], min_groups: int = 1) -> int:
    """The gate's answer (:332-338): 0 when ``trainable_groups >= min_groups``, else 2
    ("I looked and the answer is no", which a caller must be able to tell from 1, "I broke")."""
    raise NotImplementedError

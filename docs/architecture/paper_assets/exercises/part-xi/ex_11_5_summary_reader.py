"""Exercise 11.5 — reading summary.json back: schema drift, defaults and a reader that never raises (§61.1).

The next session reads the last few ``.ouroboros/sessions/bt-*/summary.json`` files through
``governance/last_session_summary.py`` and normalises each into a flat, typed ``SessionRecord``.
v1 files (no ``schema_version``), v2 files, partial summaries and hand-edited files must all degrade
to defaults instead of raising. Rebuild the normaliser and the directory picker.

Simplification: the real reader passes every string through ``sanitize_for_log`` and
``redact_secrets`` (control characters, secrets, length cap). Here ``clean`` only stringifies.

Fill in the functions. Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-xi -k ex_11_5
Use only the standard library.
"""
from __future__ import annotations

import json
from typing import Any, Dict, Iterable, List, Optional, Tuple

HARD_MAX_SESSIONS = 3                      # last_session_summary.py:49
APPLY_MODES = ("none", "single", "multi")  # last_session_summary.py:309

#: The SessionRecord fields (last_session_summary.py:126-176), the keys of a normalised record.
RECORD_FIELDS = (
    "session_id", "stop_reason", "duration_s",
    "stats_attempted", "stats_completed", "stats_failed", "stats_cancelled", "stats_queued",
    "cost_total", "cost_breakdown",
    "branch_commits", "branch_files_changed", "branch_insertions", "branch_deletions",
    "drift_ratio", "drift_status", "convergence_state",
    "last_apply_mode", "last_apply_files", "last_apply_op_id",
    "last_verify_tests_passed", "last_verify_tests_total", "last_commit_hash",
)


def clean(value: Any) -> str:
    """None -> ""; anything else -> ``str(value)``."""
    raise NotImplementedError


def normalise(raw: Any) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """``_parse_summary_impl`` after ``json.loads`` (last_session_summary.py:241-351). Never raises.

    Returns ``(record, missing)``; ``record`` is a dict with exactly the ``RECORD_FIELDS`` keys.
      * ``raw`` not a dict -> ``(None, ["not_a_dict"])``.
      * ``missing`` names the keys that are ABSENT (not merely null), in the order they are read:
        ``stats`` first, then ``session_id``, ``stop_reason``, ``duration_s``.
      * Sub-dicts ``stats``, ``cost_breakdown``, ``branch_stats``, ``strategic_drift``, ``ops_digest``:
        a null or non-dict value counts as ``{}``.
      * Strings: ``clean`` of the value (default ""). Floats: ``float(v or 0.0)``. Counters:
        ``int(v or 0)`` (so 3.9 -> 3, "3" -> 3, "3.5" fails).
      * ``cost_breakdown`` becomes a tuple of ``(clean(provider), float(usd or 0.0))`` sorted by
        provider name, and is converted before the other fields.
      * ``drift_ratio``: ``float(ratio)`` unless it is null or absent; unconvertible -> None.
      * ``last_apply_mode``: the cleaned value if it is a str in ``APPLY_MODES``, else None.
      * ``last_apply_files`` / ``last_verify_tests_*``: None if absent, unconvertible or negative.
      * Any conversion failure (TypeError, ValueError, OverflowError) -> ``(None, missing + ["type_mismatch"])``.
        The real reader raises on a non-numeric ``cost_breakdown`` entry and on ``int(inf)``;
        yours must not.
      * An empty ``session_id`` -> ``(None, missing + ["session_id_empty"])``.
    """
    raise NotImplementedError


def read_summary(text: Optional[str]) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """The file layer: None (no file) -> ``(None, ["file_missing"])``; invalid JSON, including a
    summary truncated by a kill mid-write -> ``(None, ["parse_failed"])``; else ``normalise``."""
    raise NotImplementedError


def pick_dirs(entries: Iterable[Tuple[str, bool]], active: Optional[str], n: int) -> List[str]:
    """Which session directories the next session reads (``_lex_max_session_dirs_worker`` plus the
    cap in ``_load_ungated``, last_session_summary.py:471-500 and :663-666).

    ``entries`` are ``(directory name, has summary.json)``. ``n <= 0`` -> ``[]``. Otherwise keep names
    starting with ``bt-``, sort them in descending lexicographic order, drop ``active`` (the running
    session) and those without a summary, and return the first ``min(n, HARD_MAX_SESSIONS)``.
    """
    raise NotImplementedError

"""Exercise 8.3 — the stale-file guard of Refinement 14, as it runs today (§52.7, §52.13).

Fill in the functions below. Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-viii -k ex_8_3
Use only the standard library.

The real code, at jarvis ``9d0399add4``:
  * ``backend/core/ouroboros/governance/state_drift.py`` — the flags (:33-54), ``should_block_apply``
    (:57-72), ``file_sha256`` (:75-88), ``detect_drift`` (:91-122), ``build_realignment_feedback``
    (:125-145);
  * ``phase_runners/generate_runner.py:660-707`` — GENERATE entry: re-alignment of a resumed op,
    then the snapshot;
  * ``phase_runners/slice4b_runner.py:596-646`` — the pre-APPLY check and its two ledger rows.

A flag argument ``*_raw`` is the raw environment value (None when the variable is unset).
Left out: logging, the LiveWork re-check after a wait (``orchestrator.py:13504-13510``), the
outcome publication, and the try/except around imports.
"""
from __future__ import annotations

from pathlib import Path
from typing import List, Optional, Sequence, Tuple

STATE_CONTEXT_DRIFTED = "CONTEXT_DRIFTED"
STATE_DRIFT_UNRECONCILED = "state_drift_unreconciled"
TRUTHY = ("1", "true", "yes", "on")

Hashes = Tuple[Tuple[str, str], ...]


def flag_enabled(raw: Optional[str]) -> bool:
    """Both gates (JARVIS_STATE_DRIFT_RECONCILE_ENABLED, JARVIS_STATE_DRIFT_VERIFY_ENABLED): default
    ``"true"`` when unset; otherwise true iff ``raw.strip().lower()`` is in ``TRUTHY``."""
    raise NotImplementedError


def file_sha256(path) -> Optional[str]:
    """Hex SHA-256 of the file's bytes, or None if it cannot be read (missing, a directory, or any
    error). Never raises."""
    raise NotImplementedError


def snapshot(root: Path, targets: Sequence[str]) -> Hashes:
    """The GENERATE-time snapshot: for each target in order, ``(target, sha256 of root/target)``,
    or ``(target, "")`` when reading raises OSError (a file that does not exist yet). O(total bytes)."""
    raise NotImplementedError


def detect_drift(prior: Optional[Sequence[Tuple[str, str]]], root) -> List[str]:
    """The targets whose current hash differs from the baseline, in baseline order.

    Returns [] if ``prior`` is empty/None or ``root`` is None. An entry that does not unpack into
    two values is skipped. An empty baseline is skipped (a new file). A file that cannot be read
    now is skipped (a deletion is "a different failure class"). Never raises.
    """
    raise NotImplementedError


def should_block_apply(prior, root, verify_raw: Optional[str] = None) -> Tuple[bool, List[str]]:
    """``(block, drifted)``: ``drifted = detect_drift(...)``; ``block`` is true iff there is drift
    and the verify gate is on."""
    raise NotImplementedError


def build_realignment_feedback(stale_files: Sequence[str]) -> str:
    """The RE-ALIGNMENT text, character for character as in ``state_drift.py:125-145``; "" when no
    non-empty file name is given. (The text is long; copy it from the real module.)"""
    raise NotImplementedError


def generate_entry(prior: Hashes, root: Path, targets: Sequence[str],
                   reconcile_raw: Optional[str] = None) -> Tuple[str, Hashes]:
    """GENERATE entry, ``generate_runner.py:660-707``: return ``(realignment_text, new_hashes)``.

    If ``prior`` is non-empty and the reconcile gate is on, the text is the re-alignment feedback for
    ``detect_drift(prior, root)`` ("" when nothing drifted); otherwise "". Then the snapshot of
    ``targets`` is taken. If the snapshot is empty (no targets), the prior hashes are kept;
    otherwise they are replaced.
    """
    raise NotImplementedError


def apply_gate(hashes: Hashes, root: Path, verify_raw: Optional[str] = None
               ) -> Tuple[str, List[Tuple[str, dict]]]:
    """Pre-APPLY, ``slice4b_runner.py:603-646``: return ``(outcome, ledger_rows)``.

    No hashes: ``("proceed", [])``. Otherwise compute ``(block, stale)``. If ``stale`` is
    non-empty, write ``("APPLYING", {"event": "stale_exploration_detected", "stale_files": stale})``.
    If ``block``, also write ``("FAILED", {"reason": STATE_DRIFT_UNRECONCILED, "stale_files": stale})``
    and return ``"postmortem"``; else ``"proceed"``.
    """
    raise NotImplementedError

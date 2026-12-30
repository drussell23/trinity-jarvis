"""ready_landings - verified landings staged for promotion, operator stamping, and restart apply.

Decouples **recording a verified landing** on its accumulation branch from
**fast-forwarding local ``main``** (which cannot move under a live JARVIS kernel
or without an operator stamp for unallowlisted production code):

  * ``auto_promotable``         — test-only regression landings (not ``runtime_defect``)
                                  or non-protected production paths covered by
                                  ``landing_promotion.auto_apply_allowlist``;
  * ``pending_operator_stamp``  — verified non-protected production fixes waiting for
                                  ``/landings approve <sha>`` (``landing_apply approve``);
  * ``operator_approved_ready`` — stamped by the operator, ready for ``landing_apply``
                                  or ``promote_landing`` to fast-forward onto ``target``.

One append-only file under ``.jarvis/ready_landings.jsonl``, written under
``cross_process_jsonl`` flock. :func:`records` and :func:`pending` return the
landings that are **ready to apply** (``auto_promotable`` and
``operator_approved_ready``), preserving backwards-compatibility with existing
callers; :func:`all_records` and :func:`awaiting_stamp` surface landings waiting
for an operator stamp.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import json
import logging
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger("Ouroboros.ReadyLandings")

SCHEMA = "ready_landing.1"
_RELATIVE = (".jarvis", "ready_landings.jsonl")

AUTO_PROMOTABLE = "auto_promotable"
PENDING_OPERATOR_STAMP = "pending_operator_stamp"
OPERATOR_APPROVED_READY = "operator_approved_ready"
READY_STATES: Tuple[str, ...] = (AUTO_PROMOTABLE, OPERATOR_APPROVED_READY)
VALID_STATES: Tuple[str, ...] = (
    AUTO_PROMOTABLE,
    PENDING_OPERATOR_STAMP,
    OPERATOR_APPROVED_READY,
)


def ledger_path(repo_root: Any) -> Path:
    return Path(str(repo_root)).joinpath(*_RELATIVE)


def keep(
    repo_root: Any,
    *,
    sha: str,
    target: str,
    branch: str,
    why: str,
    state: str = AUTO_PROMOTABLE,
    files: Sequence[str] = (),
    clock: Callable[[], float] = time.time,
) -> bool:
    """Write the landing *sha* down in the ledger. True when written.

    A landing a sense proposed is written down with what that sense saw
    (``sense_provenance``: the record its commit's trailers name and verify),
    so the held improvement says, before it runs, what it is to be judged on.

    Blocking (a file lock, git): call it off the event loop. NEVER raises.
    """
    try:
        from backend.core.ouroboros.governance.cross_process_jsonl import flock_append_line

        norm_state = state if state in VALID_STATES else AUTO_PROMOTABLE
        payload: Dict[str, Any] = {
            "schema": SCHEMA,
            "sha": str(sha),
            "target": str(target),
            "branch": str(branch),
            "why": str(why)[:300],
            "state": norm_state,
            "at": round(clock(), 3),
        }
        if files:
            payload["files"] = [str(f) for f in list(files)[:32] if str(f)]
        from backend.core.ouroboros.governance import sense_provenance
        found = sense_provenance.from_commit(repo_root, sha)
        if found is not None:
            payload[sense_provenance.EVIDENCE_KEY] = found.as_dict()
        return bool(flock_append_line(ledger_path(repo_root), json.dumps(payload)))
    except Exception:  # noqa: BLE001 -- the landing is still held; only its note is missing
        logger.warning("[ReadyLandings] %s could not be written down as ready", str(sha)[:12], exc_info=True)
        return False


def all_records(repo_root: Any) -> List[Dict[str, Any]]:
    """Every landing written down (including ``pending_operator_stamp``), oldest
    first, one per sha. An ``operator_stamp`` event upgrades an existing landing
    to ``operator_approved_ready`` while keeping its original ``at`` timestamp.
    NEVER raises.
    """
    seen: Dict[str, Dict[str, Any]] = {}
    try:
        with open(ledger_path(repo_root), encoding="utf-8") as fh:
            for line in fh:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict) or row.get("schema") != SCHEMA:
                    continue
                sha = str(row.get("sha") or "").strip()
                if not sha:
                    continue
                if row.get("event") == "operator_stamp":
                    if sha in seen:
                        updated = dict(seen[sha])
                        updated["state"] = OPERATOR_APPROVED_READY
                        updated["approved_by"] = str(row.get("approved_by") or "operator")
                        updated["approved_at"] = row.get("approved_at", row.get("at"))
                        if row.get("target") and not updated.get("target"):
                            updated["target"] = str(row["target"])
                        if row.get("branch") and not updated.get("branch"):
                            updated["branch"] = str(row["branch"])
                        seen[sha] = updated
                    else:
                        seen[sha] = {
                            "schema": SCHEMA,
                            "sha": sha,
                            "target": str(row.get("target") or ""),
                            "branch": str(row.get("branch") or ""),
                            "why": str(row.get("why") or "approved by operator")[:300],
                            "state": OPERATOR_APPROVED_READY,
                            "approved_by": str(row.get("approved_by") or "operator"),
                            "approved_at": row.get("approved_at", row.get("at")),
                            "at": row.get("at", row.get("approved_at", 0.0)),
                        }
                    continue

                norm = dict(row)
                if norm.get("state") not in VALID_STATES:
                    norm["state"] = AUTO_PROMOTABLE
                if sha not in seen:
                    seen[sha] = norm
                elif (
                    seen[sha].get("state") == PENDING_OPERATOR_STAMP
                    and norm.get("state") in READY_STATES
                ):
                    upgraded = dict(seen[sha])
                    upgraded["state"] = norm["state"]
                    seen[sha] = upgraded
    except OSError:
        return []
    return list(seen.values())


def records(repo_root: Any) -> List[Dict[str, Any]]:
    """Every READY landing (``auto_promotable`` or ``operator_approved_ready``),
    oldest first, one per sha. NEVER raises."""
    return [
        row
        for row in all_records(repo_root)
        if row.get("state", AUTO_PROMOTABLE) in READY_STATES
    ]


def pending(repo_root: Any, reached: Callable[[str, str], Optional[bool]]) -> List[Dict[str, Any]]:
    """The ready landings still waiting to reach their target, less those set
    aside because they broke a boot (``landing_quarantine``)."""
    from backend.core.ouroboros.governance import landing_quarantine
    rows = [
        row
        for row in records(repo_root)
        if reached(str(row["sha"]), str(row.get("target") or "")) is not True
    ]
    held = landing_quarantine.why_held(repo_root, [str(row["sha"]) for row in rows], reached)
    return [row for row in rows if str(row["sha"]) not in held]


def awaiting_stamp(
    repo_root: Any,
    reached: Optional[Callable[[str, str], Optional[bool]]] = None,
) -> List[Dict[str, Any]]:
    """Landings in ``pending_operator_stamp`` still waiting for ``/landings approve <sha>``."""
    rows = [
        row
        for row in all_records(repo_root)
        if row.get("state") == PENDING_OPERATOR_STAMP
    ]
    if reached is None:
        return rows
    return [
        row
        for row in rows
        if reached(str(row["sha"]), str(row.get("target") or "")) is not True
    ]


def is_approved(repo_root: Any, sha: str) -> bool:
    """True iff *sha* carries an ``operator_approved_ready`` stamp in this repo."""
    needle = str(sha or "").strip()
    if not needle:
        return False
    for row in all_records(repo_root):
        if str(row.get("sha") or "") == needle and row.get("state") == OPERATOR_APPROVED_READY:
            return True
    return False


def _resolve_sha_for_approval(repo_root: Path, sha_or_prefix: str) -> Tuple[str, str, str]:
    """Resolve *sha_or_prefix* to ``(full_sha, target, branch)`` or ``("", "", why_failed)``."""
    needle = str(sha_or_prefix or "").strip()
    if len(needle) < 7 or any(ch not in "0123456789abcdefABCDEF" for ch in needle):
        return "", "", "provide at least 7 hex characters of the commit SHA"

    low = needle.lower()
    matches = [r for r in all_records(repo_root) if str(r.get("sha") or "").lower().startswith(low)]
    if len(matches) > 1:
        return "", "", f"ambiguous SHA prefix {needle!r} matches {len(matches)} recorded landings"
    if len(matches) == 1:
        row = matches[0]
        return str(row["sha"]), str(row.get("target") or ""), str(row.get("branch") or "")

    # Fallback: resolve directly in git if the commit exists in repo_root.
    done = subprocess.run(
        ["git", "rev-parse", "--verify", f"{needle}^{{commit}}"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
    )
    if done.returncode != 0:
        return "", "", f"commit {needle!r} not found in ready_landings or git"
    full_sha = done.stdout.strip()
    return full_sha, "main", ""


def approve(
    repo_root: Any,
    sha_or_prefix: str,
    *,
    approved_by: str = "operator",
    target: str = "",
    branch: str = "",
    clock: Callable[[], float] = time.time,
) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    """Stamp *sha_or_prefix* as ``operator_approved_ready``. NEVER raises."""
    try:
        from backend.core.ouroboros.governance.cross_process_jsonl import flock_append_line

        root = Path(str(repo_root))
        full_sha, rec_target, rec_branch = _resolve_sha_for_approval(root, sha_or_prefix)
        if not full_sha:
            return False, rec_branch, None

        now = round(clock(), 3)
        event_row = {
            "schema": SCHEMA,
            "event": "operator_stamp",
            "sha": full_sha,
            "target": str(target or rec_target or "main"),
            "branch": str(branch or rec_branch),
            "state": OPERATOR_APPROVED_READY,
            "approved_by": str(approved_by or "operator")[:80],
            "approved_at": now,
            "at": now,
        }
        if not flock_append_line(ledger_path(root), json.dumps(event_row)):
            return False, "could not write operator stamp to ready_landings.jsonl", None
        stamped = next((r for r in all_records(root) if r.get("sha") == full_sha), event_row)
        return True, f"approved {full_sha[:12]} for {stamped.get('target') or 'main'}", stamped
    except Exception as exc:  # noqa: BLE001
        logger.warning("[ReadyLandings] approve failed for %r", sha_or_prefix, exc_info=True)
        return False, f"{type(exc).__name__}: {exc}", None


__all__ = [
    "AUTO_PROMOTABLE",
    "OPERATOR_APPROVED_READY",
    "PENDING_OPERATOR_STAMP",
    "READY_STATES",
    "SCHEMA",
    "VALID_STATES",
    "all_records",
    "approve",
    "awaiting_stamp",
    "is_approved",
    "keep",
    "ledger_path",
    "pending",
    "records",
]

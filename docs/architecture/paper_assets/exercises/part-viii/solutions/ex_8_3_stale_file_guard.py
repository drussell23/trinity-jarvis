"""Exercise 8.3 — reference solution. The stale-file guard of Refinement 14 (§52.7, §52.13).

Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-viii -k ex_8_3
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

STATE_CONTEXT_DRIFTED = "CONTEXT_DRIFTED"
STATE_DRIFT_UNRECONCILED = "state_drift_unreconciled"
TRUTHY = ("1", "true", "yes", "on")

Hashes = Tuple[Tuple[str, str], ...]


def flag_enabled(raw: Optional[str]) -> bool:
    return ("true" if raw is None else raw).strip().lower() in TRUTHY


def file_sha256(path) -> Optional[str]:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except Exception:  # noqa: BLE001 — missing, directory, permission, bad type: all "unknown"
        return None


def snapshot(root: Path, targets: Sequence[str]) -> Hashes:
    out = []
    for t in targets:
        try:
            out.append((t, hashlib.sha256((Path(root) / t).read_bytes()).hexdigest()))
        except OSError:
            out.append((t, ""))        # does not exist yet: the baseline is "no file"
    return tuple(out)


def detect_drift(prior: Optional[Sequence[Tuple[str, str]]], root) -> List[str]:
    drifted: List[str] = []
    if not prior or root is None:
        return drifted
    try:
        base = Path(root)
    except (TypeError, ValueError):
        return drifted
    for entry in prior:
        try:
            rel, baseline = entry
        except (TypeError, ValueError):
            continue
        if not baseline:
            continue               # new at GENERATE: nothing to compare (a blind spot, Exercise 8.4)
        cur = file_sha256(base / rel)
        if cur is None:
            continue               # deleted or unreadable: fail open
        if cur != baseline:
            drifted.append(rel)
    return drifted


def should_block_apply(prior, root, verify_raw: Optional[str] = None) -> Tuple[bool, List[str]]:
    drifted = detect_drift(prior, root)
    # Detection and decision are separate values: log-only mode is the same path with the flag off.
    return bool(drifted) and flag_enabled(verify_raw), drifted


def build_realignment_feedback(stale_files: Sequence[str]) -> str:
    files = [f for f in (stale_files or []) if f]
    if not files:
        return ""
    listing = "\n".join(f"  - {f}" for f in files)
    return (
        "## STATE=CONTEXT_DRIFTED -- mandatory re-alignment\n"
        "The following target file(s) were modified on disk AFTER your prior "
        "exploration (a concurrent human override or another operation patched "
        "them). Your earlier reading of them is STALE:\n"
        f"{listing}\n"
        "Before generating any patch you MUST call read_file on each drifted "
        "file above and re-derive your change against its CURRENT contents. "
        "Do NOT reuse line numbers, anchors, or content from your prior pass -- "
        "they have drifted and a blind patch will corrupt the file."
    )


def generate_entry(prior: Hashes, root: Path, targets: Sequence[str],
                   reconcile_raw: Optional[str] = None) -> Tuple[str, Hashes]:
    text = ""
    if prior and flag_enabled(reconcile_raw):
        text = build_realignment_feedback(detect_drift(prior, root))
    new = snapshot(root, targets)
    # The re-snapshot overwrites the preserved baseline: after this line the APPLY check compares
    # against the disk as it is NOW, not as it was when the op was first generated.
    return text, (new if new else tuple(prior))


def apply_gate(hashes: Hashes, root: Path, verify_raw: Optional[str] = None
               ) -> Tuple[str, List[Tuple[str, dict]]]:
    rows: List[Tuple[str, dict]] = []
    if not hashes:
        return "proceed", rows
    block, stale = should_block_apply(hashes, root, verify_raw)
    if stale:
        rows.append(("APPLYING", {"event": "stale_exploration_detected", "stale_files": stale}))
    if block:
        rows.append(("FAILED", {"reason": STATE_DRIFT_UNRECONCILED, "stale_files": stale}))
        return "postmortem", rows
    return "proceed", rows

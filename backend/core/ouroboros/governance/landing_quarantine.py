"""landing_quarantine -- a landing that broke a boot is set aside until the operator approves it again.

North Star design, section 3.6. The boot witness (``core.landing_boot_watch``) puts the code
back when a kernel dies on what a restart applied; the landings stayed "ready", so the next
restart applied them again: a crash loop with one rollback per lap. Now they are SET ASIDE:

* by the witness's verdict on the last batch (``rolled_back``; and ``rollback_refused``, which
  counts once the code is off its target), or by the operator's own ``landing_apply rollback``;
* every landing of the batch, since which one broke the boot is not known (the bisect of the
  design's 3.1 is not built);
* and every landing BUILT ON one: landings stack on one branch, so a later one contains it.

``/landings approve <sha>`` given AFTER the failure lets that landing, and what it contains,
be tried again. A set-aside landing that has reached its target some other way holds nothing.

The record is in the state directories (0600), outside the working tree, so no reset and no
checkout erases it. One that cannot be read holds EVERY landing, and says which file it is.
Blocking (files, git): call it off the event loop.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from backend.core import state_dirs as _sd

Reached = Callable[[str, str], Optional[bool]]


def path() -> Path:
    return _sd.get().data_dir / "ouroboros" / "landing_quarantine.json"


def _stored() -> Dict[str, Dict[str, Any]]:
    """The record. Raises ``OSError``/``ValueError`` when there is one and it cannot be read."""
    try:
        found = json.loads(path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(found, dict) or not all(isinstance(r, dict) and "at" in r for r in found.values()):
        raise ValueError("not a quarantine record")
    return found


def _rows(shas: Sequence[Any], target: str, at: float, why: str) -> Dict[str, Dict[str, Any]]:
    return {str(sha): {"at": float(at), "target": target, "why": why, "batch": len(shas)} for sha in shas}


def _from_witness(root: Any) -> Dict[str, Dict[str, Any]]:
    """What the witness's last verdict sets aside in the checkout *root*."""
    from backend.core import landing_boot_watch as watch
    from backend.core import restart_landings

    found = watch.read_record(restart_landings.record_path()) or {}
    if found.get("verdict") not in (watch.ROLLED_BACK, watch.REFUSED):
        return {}
    if os.path.realpath(str(found.get("root") or "")) != os.path.realpath(str(root)):
        return {}
    return _rows(found.get("applied") or (), str(found.get("target") or ""), found.get("judged_at") or 0.0,
                 "JARVIS did not start on it")


def _keep(rows: Mapping[str, Dict[str, Any]]) -> None:
    if rows:
        _sd.atomic_update_json(path(), lambda old: {**(old if isinstance(old, dict) else {}), **rows})


def _unwritten(root: Any, stored: Mapping[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """What the witness's verdict says that *stored* does not: the newest failure counts."""
    return {sha: row for sha, row in _from_witness(root).items()
            if stored.get(sha, {}).get("at", -1.0) < row["at"]}


def learn(root: Any) -> None:
    """Write the witness's last verdict down, before the next batch replaces it.
    Raises when it cannot: nothing may then be applied."""
    _keep(_unwritten(root, _stored()))


def taken_back(shas: Sequence[Any], target: str, *, clock: Callable[[], float] = time.time) -> None:
    """The operator put *target* back to before *shas* were applied."""
    _stored()                                       # an unreadable record is never overwritten
    _keep(_rows(shas, target, clock(), "taken back by the operator"))


def _standing(root: Any, reached: Reached, stamps: Mapping[str, float]) -> Dict[str, Dict[str, Any]]:
    """The set-aside landings that still count: not approved since, not on their target."""
    stored = _stored()
    found = {**stored, **_unwritten(root, stored)}
    return {sha: row for sha, row in found.items()
            if stamps.get(sha, 0.0) <= row["at"] and reached(sha, str(row.get("target") or "")) is not True}


def _stamps(root: Any) -> Dict[str, float]:
    from backend.core.ouroboros.governance import ready_landings
    return {str(r["sha"]): float(r.get("approved_at") or 0.0) for r in ready_landings.all_records(root)}


def why_held(root: Any, shas: Sequence[str], reached: Reached) -> Dict[str, str]:
    """Of *shas*, those that may not be applied, each with why."""
    try:
        stamps = _stamps(root)
        standing = _standing(root, reached, stamps)
    except (OSError, ValueError, TypeError) as exc:
        return {sha: f"what broke a boot cannot be read ({path()}: {type(exc).__name__})" for sha in shas}
    held: Dict[str, str] = {}
    for sha in shas:
        for bad, row in standing.items():
            if stamps.get(sha, 0.0) > row["at"]:
                continue                            # approved knowing of this failure
            if sha == bad:
                held[sha] = str(row.get("why") or "set aside")
                break
            if reached(bad, sha) is not False:
                held[sha] = f"built on {bad[:12]}, which is set aside"
    return held


def set_aside(root: Any, reached: Reached) -> List[Tuple[Dict[str, Any], str]]:
    """The ready landings that are held here, oldest first, each with why."""
    from backend.core.ouroboros.governance import ready_landings
    rows = [r for r in ready_landings.records(root)
            if reached(str(r["sha"]), str(r.get("target") or "")) is not True]
    held = why_held(root, [str(r["sha"]) for r in rows], reached)
    return [(r, held[str(r["sha"])]) for r in rows if str(r["sha"]) in held]


__all__ = ["learn", "path", "set_aside", "taken_back", "why_held"]

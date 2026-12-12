"""Slice 123 Phase 1 — Boot-Recovery Provenance Quarantine.

On boot the GovernedLoopService replays orphaned APPLIED ops from the durable
ledger. Ops that lack provenance (`target_file` / `rollback_hash`) cannot be
safely rolled back, so they are escalated to `manual_intervention_required`
(correct fail-safe). But historically those unvouched ops *stay in the ledger
and re-surface on every boot*, flooding the intake (observed: 81 in one boot)
and starving fresh, Layer-4-eligible work.

This module adds an automated triage step: when an op trips
`boot_recovery_missing_provenance`, its raw payload is migrated to an isolated
`.jarvis/quarantine/` directory and recorded, so the escalation still happens
(auditability preserved) but the cruft is sequestered out of the hot path
instead of re-clogging it.

Design invariants:
  • NEVER raises — quarantine is best-effort; a write failure must not break the
    recovery loop (the op still escalates exactly as before).
  • ADDITIVE — does not replace the existing escalation/postmortem; it sequesters
    the payload alongside it. Default-off (§33.1); byte-identical when disabled.
  • No deletion of source-of-truth — the ledger entry is untouched here; the
    quarantine dir is a SIDE record the operator can inspect or purge.

Master switch: ``JARVIS_BOOT_RECOVERY_QUARANTINE_ENABLED`` (default **false**).

PRIVATE, COUNTED, BOUNDED (2026-11-29)
--------------------------------------
* A quarantined payload is a raw ledger entry: it is kept like every other
  private state -- the folder ``0700``, each record written to a ``0600``
  temporary file and put in place by ``os.replace`` (never half a record, never
  readable by another user).
* It is not a graveyard: :func:`count` is what the cockpit's header shows.
* It is bounded: more than ``quarantine_max_per_window`` new records inside
  ``quarantine_window_s`` (the run's posture, ``core.autonomy_posture``) is a
  STORM -- something is producing unrollbackable work faster than a person can
  look at it. :func:`storm` says so; while it does, the promoter holds every
  landing for the operator (``main_promoter``), and :func:`first_word_of_storm`
  is true exactly once per window, across restarts, so the operator is told
  once. With no bound declared there is no breaker: nothing is assumed.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

_ENV_MASTER = "JARVIS_BOOT_RECOVERY_QUARANTINE_ENABLED"
_ENV_DIR = "JARVIS_QUARANTINE_DIR"
_DEFAULT_DIR = ".jarvis/quarantine"
#: Where the one word of a storm is remembered (not a record: never counted).
STORM_MARK = "storm.told"


def quarantine_enabled() -> bool:
    return os.getenv(_ENV_MASTER, "false").strip().lower() in ("1", "true", "yes", "on")


def quarantine_dir() -> Path:
    return Path(os.getenv(_ENV_DIR, _DEFAULT_DIR))


def _safe_op_id(op_id: str) -> str:
    # Filename hygiene — keep it filesystem-safe without losing identity.
    return "".join(c if (c.isalnum() or c in "-_.") else "_" for c in str(op_id))[:120]


def quarantine_op(
    op_id: str,
    payload: Dict[str, Any],
    reason: str,
    *,
    now: Optional[float] = None,
) -> Optional[str]:
    """Migrate one unvouched recovery op's raw payload to the quarantine dir.

    Returns the written path, or ``None`` if quarantine is disabled or the write
    fails (logged). NEVER raises — the caller's recovery escalation proceeds
    regardless.
    """
    if not quarantine_enabled():
        return None
    try:
        ts = now if now is not None else time.time()
        d = _private_dir()
        path = d / f"{int(ts)}_{_safe_op_id(op_id)}.json"
        record = {
            "op_id": op_id,
            "reason": reason,
            "quarantined_at": ts,
            "schema_version": "quarantine.1",
            "payload": _jsonable(payload),
        }
        _put(path, json.dumps(record, indent=2, default=str))
        logger.warning(
            "[BootRecoveryQuarantine] op=%s reason=%s → sequestered at %s "
            "(escalation still emitted; payload off the hot path)",
            op_id, reason, path,
        )
        return str(path)
    except Exception as exc:  # noqa: BLE001 - best-effort; never break recovery
        logger.debug("[BootRecoveryQuarantine] quarantine swallowed for op=%s: %s", op_id, exc)
        return None


def _private_dir() -> Path:
    """The quarantine folder, made if need be, private to this user."""
    d = quarantine_dir()
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    return d


def _put(path: Path, text: str) -> None:
    """Write *text* to a private temporary file beside *path* and put it in
    place whole. Raises ``OSError``."""
    handle, temporary = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".part")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(text)
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _records() -> List[Path]:
    d = quarantine_dir()
    return sorted(d.glob("*.json"), key=lambda p: p.name) if d.is_dir() else []


def count() -> int:
    """How many records are in quarantine now (the cockpit's header shows
    it). NEVER raises: a folder that cannot be listed counts as none."""
    try:
        return len(_records())
    except Exception:  # noqa: BLE001
        return 0


def recent(window_s: float, *, now: Optional[float] = None) -> int:
    """How many records were quarantined in the last *window_s* seconds (by
    the time in each record's own name). NEVER raises."""
    since = (time.time() if now is None else now) - float(window_s)
    found = 0
    try:
        for path in _records():
            stamp = path.name.split("_", 1)[0]
            if stamp.isdigit() and int(stamp) >= since:
                found += 1
    except Exception:  # noqa: BLE001
        return 0
    return found


def _bound() -> Optional["tuple[int, float]"]:
    """``(max, window_s)`` from this run's posture, or None when either is
    not declared: no bound, no breaker."""
    from backend.core import autonomy_posture
    posture = autonomy_posture.current()
    most, window = posture.get("quarantine_max_per_window"), posture.get("quarantine_window_s")
    if most is None or window is None or window <= 0:
        return None
    return int(most), float(window)


def storm(*, now: Optional[float] = None) -> str:
    """Why autonomous landings are paused, or "": more records were
    quarantined inside the posture's window than it allows. NEVER raises
    (a bound that cannot be read is no breaker; said in the debug log)."""
    try:
        bound = _bound()
        if bound is None:
            return ""
        most, window = bound
        fresh = recent(window, now=now)
        if fresh <= most:
            return ""
        return (f"{fresh} unrollbackable operations were quarantined in the last {window:g} s "
                f"(more than {most}): autonomous landings are paused until the operator has looked "
                f"({quarantine_dir()})")
    except Exception:  # noqa: BLE001
        logger.debug("[BootRecoveryQuarantine] storm not judged", exc_info=True)
        return ""


def first_word_of_storm(*, now: Optional[float] = None) -> bool:
    """True exactly once per window while :func:`storm` holds -- remembered
    in the quarantine folder, so a restart does not say it again. NEVER raises."""
    try:
        bound = _bound()
        if bound is None or not storm(now=now):
            return False
        at = time.time() if now is None else now
        mark = _private_dir() / STORM_MARK
        try:
            told = float(mark.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            told = None
        if told is not None and at - told <= bound[1]:
            return False
        _put(mark, repr(at))
        return True
    except Exception:  # noqa: BLE001
        logger.debug("[BootRecoveryQuarantine] storm not marked", exc_info=True)
        return False


def _jsonable(obj: Any) -> Any:
    """Best-effort coerce to a JSON-serializable shape (the payload may hold
    enums / dataclasses); falls back to repr."""
    try:
        json.dumps(obj)
        return obj
    except (TypeError, ValueError):
        if isinstance(obj, dict):
            return {str(k): _jsonable(v) for k, v in obj.items()}
        if isinstance(obj, (list, tuple)):
            return [_jsonable(v) for v in obj]
        return repr(obj)


def list_quarantined(limit: int = 100) -> List[Dict[str, Any]]:
    """Read-only: recent quarantined op records (for observability)."""
    out: List[Dict[str, Any]] = []
    try:
        d = quarantine_dir()
        if not d.exists():
            return out
        files = sorted(d.glob("*.json"), key=lambda p: p.name, reverse=True)[:limit]
        for f in files:
            try:
                out.append(json.loads(f.read_text(encoding="utf-8")))
            except Exception:  # noqa: BLE001
                out.append({"file": f.name, "error": "unreadable"})
    except Exception as exc:  # noqa: BLE001
        logger.debug("[BootRecoveryQuarantine] list swallowed: %s", exc)
    return out


__all__ = ["STORM_MARK", "count", "first_word_of_storm", "list_quarantined", "quarantine_dir", "quarantine_enabled",
           "quarantine_op", "recent", "storm"]

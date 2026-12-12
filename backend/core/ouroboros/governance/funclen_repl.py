"""``/funclen`` -- functions over the policy's length limit, and the boot watchdog.

The measurement is ``function_length`` (the one owner); this module only
mounts it. Declaring ``dispatch_funclen_command`` makes ``/funclen`` typeable
through the naming cage, and declaring ``RATCHET`` makes the ratchet's boot
watchdog run it -- so a function that grew past its entry, or a new one over
the limit, landed by anyone (O+V's own landings included), is said at boot and
becomes an ``AuditDriftSensor`` finding.

The watchdog never runs the full 100 s scan: it reads only files changed
since the baseline was last tightened, and says so when that cannot be told.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Tuple

from backend.core.ouroboros.governance import audit_ratchet as _ratchet
from backend.core.ouroboros.governance import function_length as _fl

FUNCLEN_REPL_SCHEMA_VERSION: str = "funclen_repl.1"

__verb_help__ = {
    "funclen": "functions over the length limit: new, grown, or a baseline left loose",
}

_HELP = (
    "/funclen -- no function longer than engineering.max_function_lines\n"
    "\n"
    "  /funclen          what the boot watchdog last saw against its accepted floor\n"
    "  /funclen check    check the files changed since the baseline, now\n"
    "  /funclen accept   accept the current findings as the watchdog's floor\n"
    "  /funclen help     this text\n"
    "\n"
    "The baseline itself only shrinks: python -m\n"
    "backend.core.ouroboros.governance.function_length --tighten\n"
)


def _root() -> Path:
    return Path(os.environ.get("JARVIS_PROJECT_ROOT", ".")).resolve()


async def _audit() -> Any:
    """The one seam: off the loop, never a full scan."""
    return await _fl.check_async(_root())


def _findings(reading: Any) -> Dict[str, Tuple[str, ...]]:
    """What the ratchet compares: functions new over the limit, and grown ones."""
    return {"new": tuple(sorted(reading.new)), "grew": tuple(sorted(reading.grew))}


#: Declared, therefore mounted (``audit_ratchet.registered_ratchets``).
RATCHET = _ratchet.AuditRatchet(_ratchet.Instrument(
    name="funclen",
    run=_audit,
    findings=_findings,
    scanned=lambda r: r.scanned,
    baseline_filename="funclen_watchdog_floor.json",
))


@dataclass(frozen=True)
class FuncLenReplDispatchResult:
    ok: bool
    text: str
    matched: bool = True
    schema_version: str = FUNCLEN_REPL_SCHEMA_VERSION


async def _check_text() -> FuncLenReplDispatchResult:
    try:
        reading = await _audit()
    except Exception as exc:  # noqa: BLE001 -- said, never raised into the REPL
        return FuncLenReplDispatchResult(ok=False, text=f"check unavailable: {type(exc).__name__}: {exc}")
    return FuncLenReplDispatchResult(ok=reading.ok, text="\n".join(_fl.render(reading, cap=12)))


async def _drift_text() -> FuncLenReplDispatchResult:
    drift = await RATCHET.drift()
    if drift.error:
        return FuncLenReplDispatchResult(ok=False, text=f"check unavailable: {drift.error}")
    if not drift.baseline_exists:
        return FuncLenReplDispatchResult(ok=True, text="no floor accepted yet: `/funclen accept` pins it")
    if not drift.regressed:
        return FuncLenReplDispatchResult(ok=True, text=f"unchanged ({drift.scanned} changed file(s) checked)")
    rows = [f"new {bucket}: {key}" for bucket, keys in drift.new.items() for key in keys]
    return FuncLenReplDispatchResult(ok=False, text="\n".join(rows))


async def dispatch_funclen_command(line: str) -> FuncLenReplDispatchResult:
    """``/funclen [check|accept|help]``. NEVER raises."""
    tokens = (line or "").strip().lstrip("/").split()
    sub = tokens[1].lower() if len(tokens) > 1 else ""
    if sub in ("help", "-h", "--help"):
        return FuncLenReplDispatchResult(ok=True, text=_HELP)
    if sub == "check":
        return await _check_text()
    if sub == "accept":
        payload = await RATCHET.accept()
        if "error" in payload:
            return FuncLenReplDispatchResult(ok=False, text=f"could not accept: {payload['error']}")
        return FuncLenReplDispatchResult(ok=True, text="floor accepted; the watchdog reports only what changes")
    if sub in ("", "drift"):
        return await _drift_text()
    return FuncLenReplDispatchResult(ok=False, text=_HELP, matched=False)

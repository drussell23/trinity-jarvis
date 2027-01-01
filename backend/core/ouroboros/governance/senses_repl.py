"""``/senses`` — what O+V's sense sensors are doing with what JARVIS's senses show.

Auto-discovered by the REPL dispatch registry (``dispatch_senses_command``),
so it works in the ``ov`` cockpit and on an attached session alike.

  /senses            the mode IN FORCE (``senses.mode`` in the policy file:
                     observe | propose | act; a declared act is capped at
                     propose until an owner scope is verified, and said so)
                     and, per sense: declared, enabled, its last pass, how
                     many systematic findings, what was proposed
  /senses findings   each finding of the last pass, as the sense describes it
                     (its shape and counts; never the user's words)
  /senses shadow     what each sense would have proposed while it may only
                     observe, against the bar for proposing (``senses.shadow``)
  /senses effects    post-landing sequential proof-of-effect cohorts grouped
                     by sense
  /senses calibration per-microphone voiceprint calibration status (structure
                     and counts only; never spoken words)

The mode is the operator's, in the policy file; this verb only reads.
"""
from __future__ import annotations

try:
    from backend.core import state_dirs as _sd
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs as _sd  # type: ignore[no-redef]

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence


@dataclass(frozen=True)
class SensesDispatchResult:
    ok: bool
    text: str


def _ago(at: Any, now: float) -> str:
    if not isinstance(at, (int, float)):
        return "no pass yet"
    seconds = max(0, int(now - at))
    hours, minutes = seconds // 3600, (seconds % 3600) // 60
    return f"last pass {hours} h {minutes} min ago" if hours else (
        f"last pass {minutes} min ago" if minutes else f"last pass {seconds} s ago")


def _mode_line(found_mode: str, capped: str) -> str:
    """The mode in force and, when the declared mode is capped, why."""
    if capped:
        return f"senses: mode {found_mode} ({capped})"
    return f"senses: mode {found_mode}" + (
        "" if found_mode != "observe" else " (findings are reported; nothing is proposed)")


def render(statuses: List[Dict[str, Any]], found_mode: str, *, findings: bool, now: float,
           declared: Sequence[str] = (), refused: Optional[Dict[str, str]] = None,
           problems: Sequence[str] = (), capped: str = "") -> str:
    """The mode in force (*capped*: why the declared one is not, when it is
    not), then every DECLARED sense (``sense_registry``), whether or not its
    sensor runs in this process, then any running sensor the registry does
    not declare, then each declaration that does not hold."""
    lines = [_mode_line(found_mode, capped)]
    by_sense = {str(st["sense"]): st for st in statuses}
    order = list(declared) + sorted(name for name in by_sense if name not in declared)
    if not order:
        lines.append("  no sense is declared and no sense sensor is running in this process")
    for name in order:
        st = by_sense.get(name)
        note = f"; findings only ({(refused or {})[name]})" if name in (refused or {}) else ""
        note += "" if name in declared else "; NOT declared (senses.declared)"
        if st is None:
            lines.append(f"  {name}: declared; its sensor is not running in this process{note}")
            continue
        state = "not in the policy" if not st["declared"] else ("enabled" if st["enabled"] else "switched off")
        lines.append(f"  {name}: {state}; {_ago(st['last_pass'], now)}; "
                     f"{len(st['findings'])} finding(s); {len(st['proposed'])} proposed{note}")
        if findings:
            lines.extend(f"    {f['fingerprint']}  {f['said']}" for f in st["findings"])
    lines.extend(f"  not declared as written: {why}" for why in problems)
    return "\n".join(lines)


def render_effects(*, poe_override_dir: Optional[Path] = None, now: Optional[float] = None) -> str:
    from backend.core.ouroboros.governance import proof_of_effect

    ts = time.time() if now is None else float(now)
    rows = list(proof_of_effect.cohorts(override_dir=poe_override_dir).values())
    if not rows:
        return "senses effects: no landed sense cohorts tracked yet"
    by_sense: Dict[str, List[proof_of_effect.EffectCohort]] = {}
    for c in rows:
        by_sense.setdefault(c.sense, []).append(c)
    lines = [f"senses effects: {len(rows)} cohort(s) across {len(by_sense)} sense(s)"]
    for sname in sorted(by_sense):
        lines.append(f"  {sname}:")
        for c in by_sense[sname]:
            stale = " [stale_unexposed]" if c.is_stale_unexposed(now=ts) else ""
            lines.append(
                f"    {c.sha[:12]}  {c.state}{stale}  "
                f"k/N={c.failures}/{c.exposures} sessions={len(c.sessions)} llr={c.llr:+.2f}"
            )
    return "\n".join(lines)


def render_calibration(*, ledger_override: Optional[Path] = None) -> str:
    """Summarize voiceprint calibration readiness per microphone channel without user words."""
    if ledger_override is not None:
        path = Path(ledger_override)
    else:
        path = _sd.get().data_dir / "voiceprint" / "voiceprint_ledger.jsonl"

    if not path.exists():
        return "senses calibration: no voiceprint ledger present yet"

    prints: Dict[str, Dict[str, Any]] = {}
    impostor_count = 0
    try:
        with open(path, encoding="utf-8") as fh:
            for raw in fh:
                try:
                    row = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(row, dict):
                    continue
                kind = str(row.get("event") or row.get("kind") or "")
                channel = str(row.get("channel") or row.get("mic_profile") or row.get("device") or "")
                if "impostor" in kind:
                    impostor_count += 1
                    continue
                if channel:
                    entry = prints.setdefault(channel, {"calibrated": False, "version": None})
                    if row.get("calibrated") is True or row.get("threshold") is not None or kind == "calibration":
                        entry["calibrated"] = True
                    if row.get("version") is not None:
                        entry["version"] = row.get("version")
    except OSError as exc:
        return f"senses calibration: ledger unreadable ({type(exc).__name__})"

    lines = [f"senses calibration: {len(prints)} channel(s), {impostor_count} impostor sample(s)"]
    for ch in sorted(prints):
        info = prints[ch]
        ver = f" v{info['version']}" if info["version"] is not None else ""
        cal = "calibrated" if info["calibrated"] else "uncalibrated"
        lines.append(f"  {ch}{ver}: {cal}")
    return "\n".join(lines)


def _dependency_audit() -> str:
    """The last dependency security scan, as it ended (clean / advisories_found
    / degraded) -- a scan that could not run is said, never shown as clean."""
    try:
        from backend.core.ouroboros.governance.intake.sensors import security_audit
        return security_audit.describe(security_audit.load_state())
    except Exception as exc:  # noqa: BLE001
        return f"dependency security audit: unknown ({type(exc).__name__})"


def _web_research() -> str:
    """Each search backend's health from the governed-research canary: a
    scraper whose page stopped parsing, or that rate-limited, says so here
    (degraded, and for how long it rests) instead of reading as an empty web."""
    try:
        from backend.core.ouroboros.governance.web_research import policy
        from backend.core.ouroboros.governance.web_research.canary import canary
        found = policy.settings()
        if found is None:
            return "web research: off (policy web_research is off or does not hold)"
        return "\n".join(canary().lines(list(found.backend_order)))
    except Exception as exc:  # noqa: BLE001
        return f"web research: unknown ({type(exc).__name__})"


def dispatch_senses_command(
    line: str,
    *,
    poe_override_dir: Optional[Path] = None,
    calibration_ledger_override: Optional[Path] = None,
) -> SensesDispatchResult:
    """Show what the sense sensors found and proposed, and the mode they run in."""
    parts = str(line or "").strip().lstrip("/").split()
    sub = parts[1].lower() if len(parts) > 1 else ""
    if sub not in ("", "findings", "shadow", "effects", "calibration"):
        return SensesDispatchResult(False, "usage: /senses [findings | shadow | effects | calibration]")
    try:
        if sub == "shadow":
            from backend.core.ouroboros.governance import sense_shadow
            return SensesDispatchResult(True, sense_shadow.render())
        if sub == "effects":
            return SensesDispatchResult(True, render_effects(poe_override_dir=poe_override_dir))
        if sub == "calibration":
            return SensesDispatchResult(True, render_calibration(ledger_override=calibration_ledger_override))
        from backend.core.ouroboros.governance import sense_registry
        from backend.core.ouroboros.governance.intake.sensors import sense_sensor
        statuses = [s.status() for s in sense_sensor.live()]
        text = render(statuses, sense_sensor.mode(), findings=sub == "findings", now=time.time(),
                      declared=sense_registry.ids(), refused=sense_registry.intake_refuses(),
                      problems=sense_registry.problems(), capped=sense_sensor.capped())
        tail = f"{_dependency_audit()}\n{_web_research()}"
        return SensesDispatchResult(True, f"{text}\n{tail}" if text else tail)
    except Exception as exc:  # noqa: BLE001
        return SensesDispatchResult(False, f"/senses failed: {type(exc).__name__}: {exc}")

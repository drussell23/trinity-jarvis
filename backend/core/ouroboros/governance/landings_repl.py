"""``/landings`` — inspect staged landings, stamp operator approvals, and view proof-of-effect graduation.

  /landings                 staged landings (awaiting stamp vs ready to apply),
                            last known good commit, quarantine count, and
                            proof-of-effect summary
  /landings status          synonym for ``/landings``
  /landings approve <sha>   stamp a ``pending_operator_stamp`` commit as
                            ``operator_approved_ready`` (>= 7 hex chars)
  /landings effects         per-cohort sequential Wald SPRT & Beta-Binomial
                            post-landing exposure status
"""
from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional


@dataclass(frozen=True)
class LandingsDispatchResult:
    ok: bool
    text: str
    matched: bool = True


def _resolve_repo_root(override: Optional[Any] = None) -> Path:
    if override is not None:
        return Path(os.path.realpath(str(override)))
    env_root = (os.environ.get("JARVIS_REPO_PATH") or "").strip()
    if env_root:
        return Path(os.path.realpath(env_root))
    return Path(os.path.realpath(os.getcwd()))


def _set_aside_lines(root: Path, reached: Any) -> List[str]:
    """The landings held because a start failed on them, each with why."""
    from backend.core.ouroboros.governance import landing_quarantine

    held = landing_quarantine.set_aside(root, reached)
    if not held:
        return []
    return ["  set aside after a failed start (/landings approve <sha> to try one again):"] + [
        f"    {str(row['sha'])[:12]} -> {row.get('target') or 'main'}  {why}" for row, why in held]


def _render_status_sync(
    root: Path,
    *,
    poe_override_dir: Optional[Path] = None,
    now: Optional[float] = None,
) -> str:
    from backend.core.ouroboros.governance import (
        landing_apply,
        proof_of_effect,
        quarantine_retention,
        ready_landings,
    )

    ts = time.time() if now is None else float(now)
    reached = landing_apply._reached(root)
    ready_rows = ready_landings.pending(root, reached)
    unstamped_rows = ready_landings.awaiting_stamp(root, reached)
    lkg = landing_apply.last_known_good(root) or {}
    lkg_sha = str(lkg.get("sha") or "")
    quarantined = quarantine_retention.said()

    all_cohorts = list(proof_of_effect.cohorts(override_dir=poe_override_dir).values())
    pending_c = [c for c in all_cohorts if c.state == proof_of_effect.PENDING_EXPOSURE]
    graduated_c = [c for c in all_cohorts if c.state == proof_of_effect.GRADUATED_EFFECTIVE]
    regressed_c = [c for c in all_cohorts if c.state == proof_of_effect.REGRESSION_DETECTED]
    stale_c = [c for c in pending_c if c.is_stale_unexposed(now=ts)]

    header_bits = [
        f"{len(ready_rows)} ready to apply",
        f"{len(unstamped_rows)} awaiting stamp",
        f"last_known_good {lkg_sha[:12] if lkg_sha else 'none'}",
    ]
    if quarantined:
        header_bits.append(quarantined)
    lines: List[str] = ["landings: " + "; ".join(header_bits)] + _set_aside_lines(root, reached)

    if unstamped_rows:
        lines.append("  awaiting operator stamp (/landings approve <sha>):")
        for row in unstamped_rows:
            sha12 = str(row.get("sha") or "")[:12]
            target = str(row.get("target") or "main")
            files = ", ".join((row.get("files") or [])[:3])
            why = str(row.get("why") or "")[:100]
            file_note = f" [{files}]" if files else ""
            lines.append(f"    {sha12} -> {target}{file_note}  {why}".rstrip())

    if ready_rows:
        lines.append("  ready for pre-exec apply on next restart:")
        for row in ready_rows:
            sha12 = str(row.get("sha") or "")[:12]
            state = str(row.get("state") or ready_landings.AUTO_PROMOTABLE)
            target = str(row.get("target") or "main")
            why = str(row.get("why") or "")[:90]
            lines.append(f"    {sha12} ({state}) -> {target}  {why}".rstrip())

    if all_cohorts:
        stale_note = f", {len(stale_c)} stale_unexposed" if stale_c else ""
        lines.append(
            f"  proof_of_effect: {len(pending_c)} pending_exposure{stale_note}, "
            f"{len(graduated_c)} graduated_effective, {len(regressed_c)} regression_detected"
        )
    else:
        lines.append("  proof_of_effect: no tracked sense cohorts yet")

    return "\n".join(lines)


def _render_effects_sync(
    *,
    poe_override_dir: Optional[Path] = None,
    now: Optional[float] = None,
) -> str:
    from backend.core.ouroboros.governance import proof_of_effect

    ts = time.time() if now is None else float(now)
    pol = proof_of_effect.policy()
    rows = list(proof_of_effect.cohorts(override_dir=poe_override_dir).values())
    if not rows:
        return "landings effects: no proof-of-effect cohorts recorded yet"

    lines = [
        f"landings effects: {len(rows)} cohort(s) "
        f"(min_exposures={pol.min_exposures}, min_sessions={pol.min_distinct_sessions}, "
        f"wald=[{pol.lower_wald_bound:.2f}, +{pol.upper_wald_bound:.2f}])"
    ]
    for c in rows:
        stale = " [STALE_UNEXPOSED]" if c.is_stale_unexposed(now=ts, cfg=pol) else ""
        subj = ", ".join(f"{k}={v}" for k, v in sorted(c.subject.items())) or "global"
        rem = f" remediation={c.remediation_routed}" if c.remediation_routed else ""
        lines.append(
            f"  {c.sha[:12]}  [{c.sense}:{subj}]  {c.state}{stale}  "
            f"k/N={c.failures}/{c.exposures} sessions={len(c.sessions)} "
            f"llr={c.llr:+.2f} p_hat={c.posterior_mean:.2%}{rem}  ({c.reason})"
        )
    return "\n".join(lines)


async def dispatch_landings_command(
    line: str,
    *,
    repo_root: Optional[Any] = None,
    poe_override_dir: Optional[Path] = None,
) -> LandingsDispatchResult:
    """Show staged landings, approve pending commits for promotion, and inspect post-landing proof-of-effect status."""
    parts = str(line or "").strip().lstrip("/").split()
    sub = parts[1].lower() if len(parts) > 1 else "status"

    if sub in ("", "status"):
        if len(parts) > 2:
            return LandingsDispatchResult(False, "usage: /landings [status | effects | approve <sha>]")
        try:
            root = _resolve_repo_root(repo_root)
            text = await asyncio.to_thread(
                _render_status_sync, root, poe_override_dir=poe_override_dir
            )
            return LandingsDispatchResult(True, text)
        except Exception as exc:  # noqa: BLE001
            return LandingsDispatchResult(False, f"/landings failed: {type(exc).__name__}: {exc}")

    if sub == "effects":
        if len(parts) > 2:
            return LandingsDispatchResult(False, "usage: /landings [status | effects | approve <sha>]")
        try:
            text = await asyncio.to_thread(
                _render_effects_sync, poe_override_dir=poe_override_dir
            )
            return LandingsDispatchResult(True, text)
        except Exception as exc:  # noqa: BLE001
            return LandingsDispatchResult(False, f"/landings effects failed: {type(exc).__name__}: {exc}")

    if sub == "approve":
        if len(parts) != 3:
            return LandingsDispatchResult(False, "usage: /landings approve <sha>")
        sha_arg = parts[2].strip()
        try:
            from backend.core.ouroboros.governance import landing_apply
            root = _resolve_repo_root(repo_root)
            report = await asyncio.to_thread(
                landing_apply.approve_landing,
                root,
                sha_arg,
                approved_by="cockpit_operator",
            )
            return LandingsDispatchResult(report.ok, report.said)
        except Exception as exc:  # noqa: BLE001
            return LandingsDispatchResult(False, f"/landings approve failed: {type(exc).__name__}: {exc}")

    return LandingsDispatchResult(False, "usage: /landings [status | effects | approve <sha>]")


__all__ = ["LandingsDispatchResult", "dispatch_landings_command"]

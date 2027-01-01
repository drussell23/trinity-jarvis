"""landing_apply - apply the landings that waited for the kernel, and take them back if they must be.

``main_promoter`` holds a landing while a JARVIS kernel runs from the
target's checkout (``ready_landings``). This is the other half: once NO
kernel holds the checkout, the ready landings are promoted -- each through
the same ``promote_landing`` as any other (the person-review rule, the
protected zones and the covering tests all still decide) -- and before the
first one moves anything the commit the target was on is written down as the
LAST KNOWN GOOD (``.jarvis/last_known_good.json``).

:func:`roll_back` returns the target to that commit, for a kernel that will
not start on what was applied. It is deliberately narrow:

* only while NO kernel holds the checkout;
* only if the target is still exactly where the apply left it (anything
  committed since is someone's work, and is not thrown away);
* with ``git reset --keep``: the operator's uncommitted files are kept, and
  git refuses rather than overwrite one the rollback would touch.

Nothing here runs by itself: :func:`apply_ready` and :func:`roll_back` are
called by whoever restarts the kernel (and by ``python -m ...landing_apply``
for the operator). Blocking; NEVER raises.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger("Ouroboros.LandingApply")

SCHEMA = "last_known_good.1"
_RELATIVE = (".jarvis", "last_known_good.json")


@dataclass
class Report:
    """What an apply or a rollback did, in words a person can read."""
    ok: bool
    said: str
    applied: List[str] = field(default_factory=list)
    waiting: List[Tuple[str, str]] = field(default_factory=list)      # (sha, why it still waits)
    last_known_good: str = ""


def _git(root: Path, *args: str) -> Tuple[int, str]:
    done = subprocess.run(["git", *args], cwd=str(root), capture_output=True, text=True)
    return done.returncode, (done.stdout if done.returncode == 0 else done.stderr).strip()


def record_path(repo_root: Any) -> Path:
    return Path(str(repo_root)).joinpath(*_RELATIVE)


def last_known_good(repo_root: Any) -> Optional[Dict[str, Any]]:
    """The record of the last apply, or None (none kept, or unreadable)."""
    try:
        row = json.loads(record_path(repo_root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return row if isinstance(row, dict) and row.get("schema") == SCHEMA and row.get("sha") else None


def _write_record(repo_root: Any, row: Dict[str, Any]) -> None:
    path = record_path(repo_root)        # beside the ready ledger: its folder exists when anything waits
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(row), encoding="utf-8")
    os.replace(tmp, path)


def _kernel_holds(root: Path) -> str:
    """Why the checkout may not be moved ("" when it may). Unknown holds."""
    try:
        from backend.core import kernel_checkout
        holder = kernel_checkout.running_from(root)
    except Exception as exc:  # noqa: BLE001
        return f"whether a JARVIS kernel runs from this checkout could not be told ({type(exc).__name__})"
    return holder.said() if holder is not None else ""


def _reached(root: Path) -> Callable[[str, str], Optional[bool]]:
    def reached(sha: str, target: str) -> Optional[bool]:
        if not target:
            return None
        code, _ = _git(root, "merge-base", "--is-ancestor", sha, target)
        return True if code == 0 else (False if code == 1 else None)
    return reached


def _waiting(root: Path) -> Tuple[List[Dict[str, Any]], str]:
    """The landings to apply, and what to say of those set aside. What broke
    the last boot is written down first (``landing_quarantine``): when that
    cannot be done, this raises and nothing is applied."""
    from backend.core.ouroboros.governance import boot_repair, landing_quarantine, ready_landings
    landing_quarantine.learn(root)
    boot_repair.note(root)
    return ready_landings.pending(root, _reached(root)), _aside(root)


def _aside(root: Path) -> str:
    from backend.core.ouroboros.governance import landing_quarantine
    n = len(landing_quarantine.set_aside(root, _reached(root)))
    return f"; {n} set aside after a failed start (/landings)" if n else ""


def _take_back(root: Path, record: Dict[str, Any]) -> Tuple[bool, str]:
    """Move the target back, and set aside what that took off it. The way
    back itself is the boot witness's (core.landing_boot_watch: one function,
    standard library only, so the witness can run it without importing the
    code it is judging)."""
    from backend.core import landing_boot_watch
    from backend.core.ouroboros.governance import landing_quarantine
    good, target, tip = str(record["sha"]), str(record.get("target") or ""), str(record.get("tip") or "")
    _, now = _git(root, "rev-parse", "--verify", f"refs/heads/{target}")
    done, said = landing_boot_watch.roll_back_to(root, target=target, good=good, tip=tip, git=_git)
    if done and now != good:
        landing_quarantine.taken_back(record.get("applied") or [], target)
        said += f", {landing_boot_watch.SET_ASIDE}"
    return done, said


def apply_ready(repo_root: Any, *, promote: Optional[Callable[[str], Any]] = None,
                clock: Callable[[], float] = time.time) -> Report:
    """Promote every ready landing, oldest first, while no kernel holds the
    checkout. The commit the target was on is recorded as last known good
    before the first one is attempted. A landing that is refused stays
    ready, with why."""
    root = Path(os.path.realpath(str(repo_root)))
    try:
        held = _kernel_holds(root)
        if held:
            return Report(False, f"nothing applied: {held}")
        waiting, aside = _waiting(root)
        if not waiting:
            return Report(True, "no landing is waiting" + aside)
        targets = {str(row.get("target") or "") for row in waiting}
        if len(targets) != 1 or "" in targets:
            return Report(False, f"nothing applied: the waiting landings name {sorted(targets)} as targets, not one")
        target = targets.pop()
        code, before = _git(root, "rev-parse", "--verify", f"refs/heads/{target}")
        if code != 0:
            return Report(False, f"nothing applied: the target {target!r} cannot be read ({before[:120]})")
        _write_record(root, {"schema": SCHEMA, "sha": before, "target": target, "at": round(clock(), 3),
                             "applied": [], "tip": before})
        run = promote if promote is not None else _promote
        report = Report(True, "", last_known_good=before)
        for row in waiting:
            sha = str(row["sha"])
            state, detail = run(sha)
            if state == "promoted":
                report.applied.append(sha)
            else:
                report.waiting.append((sha, f"{state}: {detail}"[:240]))
        code, tip = _git(root, "rev-parse", "--verify", f"refs/heads/{target}")
        _write_record(root, {"schema": SCHEMA, "sha": before, "target": target, "at": round(clock(), 3),
                             "applied": list(report.applied), "tip": tip if code == 0 else before})
        report.said = (f"{len(report.applied)} landing(s) applied onto {target}"
                       + (f", {len(report.waiting)} still waiting" if report.waiting else "")
                       + f"; last known good {before[:12]}")
        return report
    except Exception as exc:  # noqa: BLE001
        logger.warning("[LandingApply] apply failed", exc_info=True)
        return Report(False, f"apply failed: {type(exc).__name__}: {exc}")


def _promote(sha: str) -> Tuple[str, str]:
    """One landing through the promoter itself: ``(state, detail)``.

    ``landing_apply`` IS an explicit apply invocation once no kernel holds the
    checkout, so ``JARVIS_ACCUMULATION_PROMOTION_ENABLED`` is enabled for the
    duration of the promotion call if not already set in the shell.
    """
    from backend.core.ouroboros.governance.main_promoter import promote_landing
    prev = os.environ.get("JARVIS_ACCUMULATION_PROMOTION_ENABLED")
    os.environ["JARVIS_ACCUMULATION_PROMOTION_ENABLED"] = "true"
    try:
        outcome = asyncio.run(promote_landing(sha, at_restart=True))
    finally:
        if prev is None:
            os.environ.pop("JARVIS_ACCUMULATION_PROMOTION_ENABLED", None)
        else:
            os.environ["JARVIS_ACCUMULATION_PROMOTION_ENABLED"] = prev
    verdict = outcome.verdict
    return ("promoted" if getattr(verdict, "promoted", False) else str(getattr(verdict, "state", "") or "refused"),
            str(getattr(verdict, "detail", "") or ""))


def roll_back(repo_root: Any) -> Report:
    """Return the target to its last known good commit (module docstring's
    three conditions). What was applied is still on its accumulation branch,
    set aside until the operator approves it again (``landing_quarantine``)."""
    root = Path(os.path.realpath(str(repo_root)))
    try:
        held = _kernel_holds(root)
        if held:
            return Report(False, f"not rolled back: {held}")
        record = last_known_good(root)
        if record is None:
            return Report(False, "not rolled back: no last known good commit is recorded")
        done, said = _take_back(root, record)
        if not done:
            return Report(False, f"not rolled back: {said}")
        logger.warning("[LandingApply] %s", said)
        return Report(True, said, last_known_good=str(record["sha"]))
    except Exception as exc:  # noqa: BLE001
        logger.warning("[LandingApply] rollback failed", exc_info=True)
        return Report(False, f"rollback failed: {type(exc).__name__}: {exc}")


def approve_landing(repo_root: Any, sha_or_prefix: str, *, approved_by: str = "operator") -> Report:
    """Stamp *sha_or_prefix* as ``operator_approved_ready`` in ``ready_landings``. NEVER raises."""
    root = Path(os.path.realpath(str(repo_root)))
    try:
        from backend.core.ouroboros.governance import ready_landings
        ok, msg, _row = ready_landings.approve(root, sha_or_prefix, approved_by=approved_by)
        return Report(ok, msg if ok else f"not approved: {msg}")
    except Exception as exc:  # noqa: BLE001
        return Report(False, f"approve failed: {type(exc).__name__}: {exc}")


def status(repo_root: Any) -> Report:
    """How many landings wait, and the last known good commit. NEVER raises."""
    root = Path(os.path.realpath(str(repo_root)))
    try:
        from backend.core.ouroboros.governance import ready_landings
        reached = _reached(root)
        waiting = ready_landings.pending(root, reached)
        unstamped = ready_landings.awaiting_stamp(root, reached)
        record = last_known_good(root) or {}
        said = f"{len(waiting)} landing(s) waiting for the kernel to stop"
        if unstamped:
            said += f"; {len(unstamped)} awaiting operator stamp"
        said += _aside(root)
        report = Report(True, said, last_known_good=str(record.get("sha") or ""))
        report.waiting = [(str(r["sha"]), str(r.get("why") or "")) for r in waiting]
        return report
    except Exception as exc:  # noqa: BLE001
        return Report(False, f"status failed: {type(exc).__name__}: {exc}")


def main(argv: Optional[List[str]] = None) -> int:
    """``python -m backend.core.ouroboros.governance.landing_apply {status|apply|rollback|approve <sha>} [repo]``."""
    args = list(sys.argv[1:] if argv is None else argv)
    verb = args[0] if args else "status"
    if verb == "approve":
        if len(args) < 2:
            print("usage: landing_apply {status|apply|rollback|approve <sha>} [repo]")
            return 2
        sha_arg = args[1]
        root = args[2] if len(args) > 2 else os.getcwd()
        report = approve_landing(root, sha_arg)
        print(report.said)
        return 0 if report.ok else 1
    root = args[1] if len(args) > 1 else os.getcwd()
    actions = {"status": status, "apply": apply_ready, "rollback": roll_back}
    if verb not in actions:
        print("usage: landing_apply {status|apply|rollback|approve <sha>} [repo]")
        return 2
    report = actions[verb](root)
    print(report.said)
    for sha in report.applied:
        print(f"  applied  {sha[:12]}")
    for sha, why in report.waiting:
        print(f"  waiting  {sha[:12]}  {why}")
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())


__all__ = ["Report", "SCHEMA", "apply_ready", "approve_landing", "last_known_good", "record_path", "roll_back", "status"]

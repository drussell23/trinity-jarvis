"""Continuous local promotion: every verified landing fast-forwards the
operator's branch, or says exactly why it could not.

## Where it listens

Both commit paths (the inline orchestrator and its Slice4b twin) already
announce a landing the same way: a CommProtocol ``HEARTBEAT`` with
``phase="commit"`` and the ``commit_hash``. Observing that one announcement
promotes every landing, whichever path produced it, and adds nothing to
either path — the same shape :mod:`landed_metrics` uses for the scoreboard.

## Why a single background worker

Promotion verifies before it moves anything, and verifying runs the covering
tests (``accumulation_promotion_gate._check_coverage``, minutes at worst).
``send`` is awaited by the CommProtocol for every message, so it only
enqueues. And the target is ONE ref: two concurrent fast-forwards would race
for it, so promotions run one at a time, in landing order.

## What it will not do

Push. The GitHub decision stays with the operator (``remote_push_guard`` is
air-gapped by default and the AutoCommitter refuses protected branches); a
promotion only reports how far the local branch is ahead of its remote so
the operator can make that call.

Master: ``JARVIS_ACCUMULATION_PROMOTION_ENABLED`` (the gate's own flag).
Target: ``JARVIS_ACCUMULATION_PROMOTION_TARGET``, else the remote's default
branch (``refs/remotes/origin/HEAD``) — derived, never assumed.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Deque, List, Optional, Sequence, Set, Tuple

logger = logging.getLogger("Ouroboros.MainPromoter")

#: The announcement both commit paths make after a successful AutoCommit.
COMMIT_PHASE = "commit"
#: The events this module emits back onto the CommProtocol.
PROMOTION_SUCCESS = "promotion_success"
PROMOTION_REFUSED = "promotion_refused"

_ENV_TARGET = "JARVIS_ACCUMULATION_PROMOTION_TARGET"
#: How many landing shas to remember for de-duplication. A re-emitted
#: heartbeat must not promote twice; the window only has to outlive a retry.
_SEEN_WINDOW = 256


# ---------------------------------------------------------------------------
# The record the cockpit reads
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PromotionSnapshot:
    total: int = 0
    target: str = ""
    sha: str = ""
    #: Commits the local target is ahead of its remote; None = no remote
    #: tracking ref to compare against.
    unpushed: Optional[int] = None
    #: "promoted", or the refusal state ("diverged", "refused", …).
    state: str = ""
    detail: str = ""
    at: float = 0.0


class PromotionRecord:
    """Thread-safe last-promotion record. Readers (the status line, ~2 Hz)
    take a lock for a few field reads and never touch git."""

    def __init__(self, *, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._snap = PromotionSnapshot()

    def record(self, *, promoted: bool, target: str, sha: str, state: str,
               detail: str = "", unpushed: Optional[int] = None) -> None:
        with self._lock:
            total = self._snap.total + (1 if promoted else 0)
            self._snap = PromotionSnapshot(
                total=total, target=target, sha=sha,
                unpushed=unpushed if promoted else self._snap.unpushed,
                state="promoted" if promoted else state,
                detail=detail, at=self._clock(),
            )

    def snapshot(self) -> PromotionSnapshot:
        with self._lock:
            return self._snap


_record: Optional[PromotionRecord] = None
_record_lock = threading.Lock()


def get_promotion_record() -> PromotionRecord:
    global _record
    if _record is None:
        with _record_lock:
            if _record is None:
                _record = PromotionRecord()
    return _record


def reset_for_tests() -> None:
    global _record
    with _record_lock:
        _record = None


def render_promotion(snap: Any) -> str:
    """The ONE formatter for the cockpit token. ``""`` until something
    happened. ``main ← 06b35c990f · 3 unpushed`` after a promotion;
    ``main ✗ diverged — rebase`` when the last one was refused."""
    try:
        state = str(getattr(snap, "state", "") or "")
        if not state:
            return ""
        target = str(getattr(snap, "target", "") or "?")
        sha = str(getattr(snap, "sha", "") or "")[:10]
        if state == "promoted":
            unpushed = getattr(snap, "unpushed", None)
            tail = "" if unpushed is None else (
                " · pushed" if unpushed == 0 else f" · {int(unpushed)} unpushed"
            )
            return f"{target} ← {sha}{tail}"
        if state == "diverged":
            return f"{target} ✗ diverged — rebase"
        return f"{target} ✗ {state}"
    except Exception:  # noqa: BLE001
        return ""


# ---------------------------------------------------------------------------
# Resolving one landing
# ---------------------------------------------------------------------------


def _manager(repo_root: Optional[Path] = None) -> Any:
    from backend.core.ouroboros.governance.worktree_manager import (  # noqa: PLC0415
        WorktreeManager,
    )
    root = repo_root
    if root is None:
        from backend.core.ouroboros.governance.execution_context import (  # noqa: PLC0415
            authoritative_repo_root,
        )
        root = authoritative_repo_root(
            os.environ.get("JARVIS_PROJECT_ROOT") or os.getcwd(),
        )
    return WorktreeManager(repo_root=Path(root))


async def resolve_target_branch(mgr: Any) -> str:
    """The operator's branch to promote onto. The env override first, else
    the remote's declared default branch. ``""`` when neither answers — no
    promotion is safer than a guessed target."""
    explicit = (os.environ.get(_ENV_TARGET, "") or "").strip()
    if explicit:
        return explicit
    rc, out, _ = await mgr._run_git_rc(
        mgr._repo_root,
        ["symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"],
    )
    name = out.strip() if rc == 0 else ""
    return name.split("/", 1)[1] if "/" in name else ""


async def resolve_source_branch(mgr: Any, sha: str) -> Tuple[str, str]:
    """``(branch, reason)``. The session workspace branch that holds
    ``sha``, found from git: the commit's own ``Session:`` trailer names the
    session, and exactly one branch under that session's prefix must
    contain it. The branch name's nonce is never re-derived — another boot
    may have minted it."""
    from backend.core.ouroboros.governance.accumulation_promotion_gate import (  # noqa: PLC0415
        commit_session,
    )
    from backend.core.ouroboros.governance.autonomous_workspace import (  # noqa: PLC0415
        workspace_branch_prefix,
    )
    rc, msg, _ = await mgr._run_git_rc(mgr._repo_root, ["log", "-1", "--format=%B", sha])
    session = commit_session(msg) if rc == 0 else ""
    if not session:
        return "", "no Session trailer on the commit"
    prefix = workspace_branch_prefix(session)
    rc, out, _ = await mgr._run_git_rc(
        mgr._repo_root,
        ["for-each-ref", "--format=%(refname:short)", "--contains", sha,
         "refs/heads/%s*" % prefix],
    )
    branches = [b.strip() for b in out.splitlines() if b.strip()] if rc == 0 else []
    if len(branches) != 1:
        return "", "%d branch(es) under %s contain it" % (len(branches), prefix)
    return branches[0], ""


async def _unpushed(mgr: Any, target: str) -> Optional[int]:
    rc, out, _ = await mgr._run_git_rc(
        mgr._repo_root,
        ["rev-list", "--count", "refs/remotes/origin/%s..refs/heads/%s" % (target, target)],
    )
    try:
        return int(out.strip()) if rc == 0 else None
    except ValueError:
        return None


@dataclass(frozen=True)
class LandingPromotion:
    """What happened to one landing, with everything the event carries."""
    verdict: Any
    sha: str
    target: str = ""
    source_branch: str = ""
    unpushed: Optional[int] = None


def _kind_requires_production(kind: str) -> bool:
    try:
        from backend.core import policy_file
        spec = (policy_file.section("ouroboros_goal_kinds") or {}).get(kind) or {}
        return isinstance(spec, dict) and spec.get("requires_production_change") is True
    except Exception:  # noqa: BLE001 -- unread: held to the stricter rule
        return True


def _auto_apply_allowlist() -> Tuple[str, ...]:
    """Non-protected module globs eligible for automatic promotion without an
    operator stamp (``landing_promotion.auto_apply_allowlist`` in policy).
    Protected zones are ALWAYS checked first and can never be allowlisted here.
    """
    try:
        from backend.core import policy_file
        raw = policy_file.section("landing_promotion") or {}
        items = raw.get("auto_apply_allowlist") or () if isinstance(raw, dict) else ()
        return tuple(str(p).strip() for p in items if str(p).strip())
    except Exception:  # noqa: BLE001
        return ()


def _all_allowlisted(production_paths: Tuple[str, ...] | list, allowlist: Tuple[str, ...]) -> bool:
    if not production_paths or not allowlist:
        return False
    from backend.core.ouroboros.governance import protected_zones as zones
    compiled = [zones._glob(pat) for pat in allowlist]
    for path in production_paths:
        folded = str(path).replace("\\", "/").strip("/").casefold()
        if not any(rx.match(folded) for rx in compiled):
            return False
    return True


def _checkout_root_or_none(mgr: Any) -> Optional[Path]:
    raw = getattr(mgr, "_repo_root", None) or getattr(mgr, "repo_root", None)
    return Path(raw) if raw is not None else None


async def _changed_files(root: Path, base: str, sha: str) -> Tuple[List[str], List[str]]:
    """``(every file the change touches, those it deletes)``. A rename is a
    deletion and a new file: both names are asked about. Raises when git
    cannot say (the caller holds the landing)."""
    from backend.core.ouroboros.governance import protected_zones as zones
    out: List[List[str]] = []
    for only in ((), ("--diff-filter=D",)):
        code, names, _ = await zones._git(root, "diff", "--no-renames", "--name-only", *only, "-z", base, sha)
        if code != 0:
            raise RuntimeError("the landing's change could not be read")
        out.append([n for n in names.decode(errors="replace").split("\0") if n])
    return out[0], out[1]


def _held_by_what_it_changes(changed: Sequence[str], deleted: Sequence[str] = (), *, this_repo: bool,
                             stamped: bool) -> Optional[Tuple[str, str]]:
    """Why a person has to see a landing of these files, or None. What the
    engine may land by itself needs nobody (``self_landing``); the rest, and
    any deletion, needs the operator's stamp or the allowlist."""
    from backend.core.ouroboros.governance import protected_zones as zones
    from backend.core.ouroboros.governance import self_landing
    if this_repo and (stamped or not deleted and self_landing.lands_by_itself(changed)):
        return None
    production = zones.is_production_code(changed)
    if this_repo and production and _all_allowlisted(production, _auto_apply_allowlist()):
        return None
    if deleted:
        return "needs_human_review", "a deleted file is reviewed by a person: " + ", ".join(deleted[:8])
    if production:
        return "needs_human_review", ("this code is reviewed by a person, never promoted by the "
                                      "engine: " + ", ".join((self_landing.needs_a_person(changed) or production)[:8]))
    if not this_repo:
        # A sibling's repository: its ratchet tests do not run there,
        # so nothing of it -- not even tests -- is promoted unseen.
        return "needs_human_review", "a sibling repository's landing is reviewed by a person"
    return "needs_human_review", ("a test that guards something is reviewed by a person: "
                                  + ", ".join(self_landing.needs_a_person(changed)[:8]))


async def _held_by_its_goal(root: Path, base: str, sha: str) -> Optional[Tuple[str, str]]:
    """A landing without production code whose goal was a runtime defect is held."""
    from backend.core.ouroboros.governance import protected_zones as zones
    code, log, _ = await zones._git(root, "log", "--format=%B%x00", f"{base}..{sha}")
    kinds = {line.split(":", 1)[1].strip() for line in log.decode(errors="replace").splitlines()
             if line.startswith(zones.GOAL_KIND_TRAILER + ":")}
    if any(_kind_requires_production(k) for k in kinds):
        return "needs_production_fix", ("a runtime defect is not fixed by tests alone: the landing "
                                        "changes no production code")
    return None


async def _held_for_a_person(mgr: Any, target: str, sha: str) -> Optional[Tuple[str, str]]:
    """Why the landing *sha* may not be promoted onto *target* without a
    person (``(state, detail)``), or None. Read in a checkout of exactly the
    landing; a change that cannot be read is held."""
    from backend.core.ouroboros.governance import protected_zones as zones
    from backend.core.ouroboros.governance import ready_landings, self_landing

    try:
        checkout_root = _checkout_root_or_none(mgr)
        async with mgr.detached_checkout(sha) as root:
            code, out, _ = await zones._git(Path(root), "merge-base", target, sha)
            base = out.decode().strip() if code == 0 and out.strip() else f"{sha}^"
            # Protected zones and ratchet guards ALWAYS stand first: neither an
            # allowlist nor an operator landing stamp can bypass them.
            stopped = await zones.gate_change(Path(root), base, sha, python=sys.executable)
            if stopped:
                return "protected_zone_refused", "; ".join(stopped)
            # A storm of unrollbackable leftovers (boot_recovery_quarantine): the
            # engine is producing work it cannot undo faster than a person can
            # look, so nothing more lands by itself. A landing the operator has
            # stamped is theirs to land.
            from backend.core.ouroboros.governance import boot_recovery_quarantine
            storm = boot_recovery_quarantine.storm()
            if storm and not (checkout_root is not None and ready_landings.is_approved(checkout_root, sha)):
                return "needs_human_review", storm
            changed, deleted = await _changed_files(Path(root), base, sha)
            this_repo = zones.holds_this_manifest(Path(root))
            stamped = this_repo and checkout_root is not None and ready_landings.is_approved(checkout_root, sha)
            held = _held_by_what_it_changes(changed, deleted, this_repo=this_repo, stamped=stamped)
            if held or self_landing.changes_code(changed):
                return held
            return await _held_by_its_goal(Path(root), base, sha)
    except Exception as exc:  # noqa: BLE001 -- unread: held
        return "unreadable_change", f"{exc!r}"[:200]
    return None


#: The verdict state of a landing set aside, or built on one that is (``landing_quarantine``).
HELD_FAILED_BOOT = "held_failed_boot"


async def _held_for_a_failed_boot(mgr: Any, target: str, sha: str, branch: str) -> Optional[Tuple[str, str]]:
    """``(state, why)`` when *sha* broke a boot or contains a landing that did,
    else None. It is written down as ready, so approving it is enough."""
    from backend.core.ouroboros.governance import landing_apply, landing_quarantine, ready_landings
    root = _checkout_root_or_none(mgr)
    if root is None:
        return None
    held = await asyncio.to_thread(landing_quarantine.why_held, root, [sha], landing_apply._reached(root))
    if sha not in held:
        return None
    if not any(row["sha"] == sha for row in await asyncio.to_thread(ready_landings.all_records, root)):
        await asyncio.to_thread(ready_landings.keep, root, sha=sha, target=target, branch=branch, why=held[sha])
    return HELD_FAILED_BOOT, held[sha]


#: The verdict state of a landing held because a kernel runs from the target's checkout.
HELD_KERNEL_RUNNING = "held_kernel_running"


def _checkout_root(mgr: Any) -> Path:
    """The primary checkout the manager works on (where the target branch is checked out)."""
    return Path(getattr(mgr, "_repo_root", None) or getattr(mgr, "repo_root"))


async def _kernel_holding(mgr: Any) -> str:
    """Why the target's checkout may not be moved now ("" when it may): a
    JARVIS kernel is running from it (``core.kernel_checkout``). A check that
    cannot be made holds too -- a landing is held, never risked."""
    try:
        from backend.core import kernel_checkout  # noqa: PLC0415
        holder = await asyncio.to_thread(kernel_checkout.running_from, _checkout_root(mgr))
    except Exception as exc:  # noqa: BLE001
        return f"whether a JARVIS kernel runs from this checkout could not be told ({type(exc).__name__})"
    return f"{holder.said()}: applied when it stops" if holder is not None else ""


async def _waits_for_a_restart(mgr: Any, target: str, sha: str, at_restart: bool) -> str:
    """Why a change of the files JARVIS starts with waits for the next restart
    ("" when it need not): only a restart watches the start on it and puts it
    back (``core.restart_landings``)."""
    from backend.core.ouroboros.governance import self_landing
    if at_restart:
        return ""
    root = _checkout_root(mgr)
    from backend.core.ouroboros.governance import protected_zones as zones
    code, out, _ = await zones._git(root, "merge-base", target, sha)
    base = out.decode().strip() if code == 0 and out.strip() else f"{sha}^"
    changed, _deleted = await _changed_files(root, base, sha)
    files = self_landing.startup_files(changed)
    return f"JARVIS starts with {files[0]}: applied at the next restart, which is watched" if files else ""


async def promote_landing(sha: str, *, manager: Any = None, at_restart: bool = False) -> LandingPromotion:
    """Verify ``sha`` and fast-forward the target onto it. NEVER raises.
    *at_restart*: asked by an apply (``landing_apply``), not while the engine works."""
    from backend.core.ouroboros.governance.accumulation_promotion_gate import (  # noqa: PLC0415
        PromotionVerdict, promote_accumulation_commit,
    )
    try:
        mgr = manager if manager is not None else _manager()
        target = await resolve_target_branch(mgr)
        if not target:
            return LandingPromotion(PromotionVerdict(
                False, "no_target", (sha,),
                detail=f"set {_ENV_TARGET} or give origin a HEAD",
            ), sha)
        branch, why = await resolve_source_branch(mgr, sha)
        if not branch:
            return LandingPromotion(PromotionVerdict(
                False, "no_source_branch", (sha,), detail=why,
            ), sha, target)
        # Never past a person: the landing's change, as git records it, against
        # the protected zones and the ratchet tests; and production code is
        # never promoted by the engine itself -- it waits for review.
        stopped = await _held_for_a_person(mgr, target, sha) or await _held_for_a_failed_boot(mgr, target, sha, branch)
        if stopped:
            if stopped[0] == "needs_human_review":
                root_for_ledger = _checkout_root_or_none(mgr)
                if root_for_ledger is not None:
                    from backend.core.ouroboros.governance import ready_landings  # noqa: PLC0415
                    await asyncio.to_thread(
                        ready_landings.keep,
                        root_for_ledger,
                        sha=sha,
                        target=target,
                        branch=branch,
                        why=stopped[1],
                        state=ready_landings.PENDING_OPERATOR_STAMP,
                    )
            return LandingPromotion(PromotionVerdict(False, stopped[0], (sha,), detail=stopped[1][:400]),
                                    sha, target, branch)
        # Never under a running kernel: the target is the branch JARVIS has
        # checked out, and a fast-forward there changes the code of a kernel
        # that is running from it. The landing stays on its branch, written
        # down as ready (ready_landings); it is applied when the kernel stops.
        holder = await _kernel_holding(mgr) or await _waits_for_a_restart(mgr, target, sha, at_restart)
        if holder:
            from backend.core.ouroboros.governance import ready_landings  # noqa: PLC0415
            await asyncio.to_thread(ready_landings.keep, _checkout_root(mgr), sha=sha, target=target,
                                    branch=branch, why=holder)
            return LandingPromotion(PromotionVerdict(False, HELD_KERNEL_RUNNING, (sha,), detail=holder[:400]),
                                    sha, target, branch)
        # Verify in a checkout of EXACTLY the landing. A fast-forward makes
        # the target's tree identical to it, so this is the post-promotion
        # state; the target's live checkout is the pre-promotion state and
        # lacks the tests a test-synthesis landing adds.
        async with mgr.detached_checkout(sha) as root:
            verdict = await promote_accumulation_commit(
                sha=sha, branch=branch, repo_root=root, manager=mgr,
                target_branch=target,
                # THIS interpreter: the gate's default `python3` resolves to
                # the host's system Python, which has no pytest here — every
                # coverage check would refuse with "could not run tests".
                python_bin=sys.executable,
            )
        unpushed = await _unpushed(mgr, target) if verdict.promoted else None
        return LandingPromotion(verdict, sha, target, branch, unpushed)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[MainPromoter] %s promotion aborted: %r", sha[:12], exc)
        return LandingPromotion(PromotionVerdict(
            False, "aborted", (sha,), detail=f"{exc!r}"[:200],
        ), sha)


def _hold_recording_enabled() -> bool:
    """True when promotion onto local ``main`` is explicitly held off
    (``JARVIS_ACCUMULATION_PROMOTION_ENABLED=false``, as ``ov_sibling`` sets
    under a running kernel) or ``JARVIS_HOLD_LANDINGS_ONLY=true``.

    When the env is completely unset (unit-test default), returns False so the
    transport remains inert unless explicitly armed.
    """
    hold_only = (os.environ.get("JARVIS_HOLD_LANDINGS_ONLY", "") or "").strip().lower()
    if hold_only in ("1", "true", "yes", "on"):
        return True
    raw = (os.environ.get("JARVIS_ACCUMULATION_PROMOTION_ENABLED", "") or "").strip().lower()
    return raw in ("0", "false", "no", "off")


async def record_commit_landing(sha: str, *, manager: Any = None) -> str:
    """Record a verified landing in ``ready_landings.jsonl`` WITHOUT moving ``target``.

    Solves the ``PROMOTION_ENV="false"`` short-circuit: when ``ov_sibling`` holds
    promotion off because a live kernel owns the checkout, landings are still
    classified and persisted as ``auto_promotable`` or ``pending_operator_stamp``.
    NEVER raises.
    """
    from backend.core.ouroboros.governance import ready_landings  # noqa: PLC0415

    try:
        mgr = manager if manager is not None else _manager()
        root = _checkout_root_or_none(mgr)
        if root is None:
            return "no_checkout_root"
        target = await resolve_target_branch(mgr)
        if not target:
            return "no_target"
        branch, _why = await resolve_source_branch(mgr, sha)
        if not branch:
            return "no_source_branch"
        stopped = await _held_for_a_person(mgr, target, sha)
        if stopped is None:
            holder = await _kernel_holding(mgr)
            reason = holder or "promotion held off (JARVIS_ACCUMULATION_PROMOTION_ENABLED=false)"
            await asyncio.to_thread(
                ready_landings.keep,
                root,
                sha=sha,
                target=target,
                branch=branch,
                why=reason,
                state=ready_landings.AUTO_PROMOTABLE,
            )
            return ready_landings.AUTO_PROMOTABLE
        if stopped[0] == "needs_human_review":
            await asyncio.to_thread(
                ready_landings.keep,
                root,
                sha=sha,
                target=target,
                branch=branch,
                why=stopped[1],
                state=ready_landings.PENDING_OPERATOR_STAMP,
            )
            return ready_landings.PENDING_OPERATOR_STAMP
        return str(stopped[0])
    except Exception as exc:  # noqa: BLE001
        logger.debug("[MainPromoter] %s hold-record degraded: %r", str(sha)[:12], exc)
        return "aborted"


# ---------------------------------------------------------------------------
# The CommProtocol seam
# ---------------------------------------------------------------------------


class MainPromotionTransport:
    """Observes landings; promotes each one on a single background worker (or
    records it in ``ready_landings`` when promotion is held off); announces the
    outcome. ``send`` only enqueues. NEVER raises."""

    def __init__(
        self,
        *,
        promote: Optional[Callable[[str], Awaitable[LandingPromotion]]] = None,
        record_held: Optional[Callable[[str], Awaitable[str]]] = None,
        record: Optional[PromotionRecord] = None,
        manager: Any = None,
    ) -> None:
        #: ONE repository handle for promotion and pruning, resolved lazily
        #: (the transport is built before the loop knows its project root).
        self._manager_obj = manager
        self._promote = promote or (
            lambda sha: promote_landing(sha, manager=self._mgr())
        )
        self._record_held = record_held or (
            lambda sha: record_commit_landing(sha, manager=self._mgr())
        )
        self._record = record
        self._comm: Any = None
        self._seen: Deque[str] = deque(maxlen=_SEEN_WINDOW)
        self._seen_set: Set[str] = set()
        self._queue: Optional["asyncio.Queue[Tuple[str, str, str]]"] = None
        self._worker: Optional["asyncio.Task[None]"] = None
        self._loop: Any = None
        #: Live landing-provenance passes this transport started; owned here
        #: so they end with the transport rather than outliving its loop.
        self._label_tasks: Set["asyncio.Task[Any]"] = set()

    def bind(self, comm: Any) -> None:
        """The protocol to announce outcomes on (built after its transports)."""
        self._comm = comm

    def _mgr(self) -> Any:
        if self._manager_obj is None:
            self._manager_obj = _manager()
        return self._manager_obj

    def _rec(self) -> PromotionRecord:
        return self._record if self._record is not None else get_promotion_record()

    async def send(self, msg: Any) -> None:
        try:
            if getattr(getattr(msg, "msg_type", None), "value", "") != "HEARTBEAT":
                return
            payload = getattr(msg, "payload", None) or {}
            if payload.get("phase") != COMMIT_PHASE:
                return
            sha = str(payload.get("commit_hash") or "").strip()
            if not sha or sha in self._seen_set:
                return
            from backend.core.ouroboros.governance.accumulation_promotion_gate import (  # noqa: PLC0415
                gate_enabled,
            )
            if gate_enabled():
                mode = "promote"
            elif _hold_recording_enabled():
                mode = "hold"
            else:
                return
            if len(self._seen) == self._seen.maxlen:
                self._seen_set.discard(self._seen[0])
            self._seen.append(sha)
            self._seen_set.add(sha)
            self._ensure_worker().put_nowait((str(getattr(msg, "op_id", "") or ""), sha, mode))
        except Exception:  # noqa: BLE001 — observing a landing never stops it
            logger.debug("[MainPromoter] enqueue degraded", exc_info=True)

    def _ensure_worker(self) -> "asyncio.Queue[Tuple[str, str, str]]":
        """One queue + worker per running loop. An asyncio.Queue binds to the
        loop that first waits on it; reusing one from a dead loop is how a
        consumer spins (the GapSignalBus defect)."""
        loop = asyncio.get_running_loop()
        if self._queue is None or self._loop is not loop or (
            self._worker is not None and self._worker.done()
        ):
            pending = []
            if self._queue is not None:
                while not self._queue.empty():
                    pending.append(self._queue.get_nowait())
            self._loop = loop
            self._queue = asyncio.Queue()
            for item in pending:
                self._queue.put_nowait(item)
            self._worker = loop.create_task(self._drain(), name="main-promoter")
        return self._queue

    async def _drain(self) -> None:
        queue = self._queue
        assert queue is not None
        while True:
            op_id, sha, mode = await queue.get()
            try:
                if mode == "hold":
                    state = await self._record_held(sha)
                    self._rec().record(
                        promoted=False, target="", sha=sha, state=state,
                        detail="recorded in ready_landings while promotion is held",
                    )
                else:
                    await self._promote_one(op_id, sha)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.warning("[MainPromoter] %s promotion faulted", sha[:12],
                               exc_info=True)
            finally:
                queue.task_done()

    async def _promote_one(self, op_id: str, sha: str) -> None:
        outcome = await self._promote(sha)
        verdict = outcome.verdict
        promoted = bool(getattr(verdict, "promoted", False))
        state = str(getattr(verdict, "state", "") or "")
        detail = str(getattr(verdict, "detail", "") or "")
        self._rec().record(
            promoted=promoted, target=outcome.target, sha=sha, state=state,
            detail=detail, unpushed=outcome.unpushed,
        )
        if promoted:
            logger.warning(
                "[MainPromoter] %s ← %s (%s). Local only — `git push` is "
                "your call; %s.",
                outcome.target, sha[:12], getattr(verdict, "branch_disposition", ""),
                "no remote to compare" if outcome.unpushed is None
                else f"{outcome.unpushed} commit(s) not on origin",
            )
            await self._sweep_merged(outcome.target)
            # The landing is now git truth on the target: label the corpus
            # rows whose candidate it is (proven by content hash, never by
            # op membership alone). Fire-and-forget; never delays promotion.
            from backend.core.ouroboros.governance.observability.landing_provenance import (  # noqa: PLC0415
                schedule_live_label,
            )
            task = schedule_live_label(sha)
            if task is not None:
                self._label_tasks.add(task)
                task.add_done_callback(self._label_tasks.discard)
            # A sense-born landing is judged from when it RUNS, not from when it
            # moved here: proof_of_effect.open_running_cohorts opens its cohort
            # once a kernel boots on it, whichever way it reached the checkout.
        await self._announce(op_id, outcome, promoted, state, detail)

    async def _sweep_merged(self, target: str) -> None:
        """Prune every session branch the target now contains — including
        earlier sessions' branches that were still checked out when their own
        promotion ran. The one safe deletion rule decides each."""
        try:
            from backend.core.ouroboros.governance.autonomous_workspace import (  # noqa: PLC0415
                WORKSPACE_BRANCH_ROOT,
            )
            got = await self._mgr().prune_merged_branches(
                WORKSPACE_BRANCH_ROOT, into=target,
            )
            deleted = sorted(b for b, d in got.items() if d == "deleted")
            if deleted:
                logger.info("[MainPromoter] pruned %d merged session branch(es): %s",
                            len(deleted), ", ".join(deleted[:4]))
        except Exception:  # noqa: BLE001
            logger.debug("[MainPromoter] merged-branch sweep degraded", exc_info=True)

    async def _announce(self, op_id: str, outcome: LandingPromotion,
                        promoted: bool, state: str, detail: str) -> None:
        comm = self._comm
        if comm is None:
            return
        try:
            await comm.emit_heartbeat(
                op_id=op_id,
                phase=PROMOTION_SUCCESS if promoted else PROMOTION_REFUSED,
                progress_pct=100.0,
                commit=outcome.sha,
                target_branch=outcome.target,
                source_branch=outcome.source_branch,
                landed_shas=list(getattr(outcome.verdict, "landed_shas", ()) or ()),
                unpushed=outcome.unpushed,
                branch_disposition=getattr(outcome.verdict, "branch_disposition", ""),
                state=state,
                detail=detail[:300],
            )
        except Exception:  # noqa: BLE001
            logger.debug("[MainPromoter] announce degraded", exc_info=True)

    async def aclose(self) -> None:
        """Cancel the worker. A queued landing is not lost: its branch is
        never deleted unmerged, so it remains promotable by hand. Pending
        provenance passes are cancelled too -- their labels are re-derived from
        git by the next full pass, so nothing is lost by stopping them."""
        worker, self._worker = self._worker, None
        pending = [t for t in (worker, *self._label_tasks) if t is not None and not t.done()]
        for t in pending:
            t.cancel()
        for t in pending:
            try:
                await t
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass


__all__ = [
    "COMMIT_PHASE",
    "LandingPromotion",
    "MainPromotionTransport",
    "PROMOTION_REFUSED",
    "PROMOTION_SUCCESS",
    "PromotionRecord",
    "PromotionSnapshot",
    "get_promotion_record",
    "promote_landing",
    "record_commit_landing",
    "render_promotion",
    "reset_for_tests",
    "resolve_source_branch",
    "resolve_target_branch",
]

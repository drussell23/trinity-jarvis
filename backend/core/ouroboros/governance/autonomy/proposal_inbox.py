"""Proposal inbox — model-proposed work, sanctioned the way signed goals are.

The organism has three producers of work it thought of itself: the Epistemic
Planner (north-star gaps), the DreamEngine (blueprints, through the conception
bridge) and the IntentDiscoverySensor. Each routed its proposals into the
intake router with ``requires_human_ack=True``, where they parked in
``pending_ack`` -- and in an unattended organism, parked forever (the bridge
even counted ``pending_ack`` as routed and never offered them again).

The operator's decision (2026-10-09): such work counts as sanctioned the same
way a signed roadmap goal does. "The same way" is the whole design. There is
no second sanction path here:

* a producer deposits a :class:`Proposal` (:func:`route_proposal`);
* active sibling git worktrees (``git worktree list``) and active slice claims
  in ``ov-work-queue.md`` are arbitrated (:func:`active_claimed_paths`): a
  proposal targeting a file an operator/agent worktree is actively editing is
  persisted in the inbox and returned as ``deferred_active_claim``
  (:data:`DEFERRED_ACTIVE_CLAIM`), withheld from :func:`pending` while claimed,
  and automatically released once the sibling worktree lands and closes;
* Goal Discovery reads the inbox as one more SOURCE of ``DiscoveredWork``
  (``kind="model_proposal"``), so every refusal the cage already applies to
  discovered work applies unchanged;
* the Sentinel signs the chosen work through ``synthesize_and_sign``.

With ``JARVIS_AUTONOMOUS_PROPOSAL_SANCTION_ENABLED`` off, :func:`route_proposal`
takes the legacy human-ack route, unchanged.

Durable (one JSONL file, cross-process locked), bounded, deduplicated and
expiring. NEVER raises.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
import time
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

logger = logging.getLogger("Ouroboros.ProposalInbox")

_ENV_SANCTION = "JARVIS_AUTONOMOUS_PROPOSAL_SANCTION_ENABLED"
_ENV_PATH = "JARVIS_PROPOSAL_INBOX_PATH"
_ENV_TTL_S = "JARVIS_PROPOSAL_TTL_S"
_ENV_MAX = "JARVIS_PROPOSAL_INBOX_MAX"
_ENV_WORK_QUEUE = "JARVIS_WORK_QUEUE_FILE"
_DEFAULT_TTL_S = 86400.0
_DEFAULT_MAX = 64

#: Results that mean "the proposal is in the organism's hands".
INBOXED = "inboxed"
DUPLICATE = "duplicate"
DEFERRED_ACTIVE_CLAIM = "deferred_active_claim"
#: A capability goal whose safety contract does not hold (``capability_contract``).
CAPABILITY_CONTRACT_REFUSED = "refused_capability_contract"

_IGNORING_WORKTREE_PREFIXES = (
    "refs/heads/ouroboros/auto/",
    "refs/heads/ouroboros/battle-test/",
)
_PATH_TOKEN_RE = re.compile(
    r"(?:`|\b)((?:backend|tests|scripts|JARVIS-Apple|frontend)/[A-Za-z0-9_./-]+\.[A-Za-z0-9]+)"
    r"|(?:`|\b)([A-Za-z0-9_]+\.(?:py|yaml|yml|swift))(?:`|\b)"
)


def sanction_enabled() -> bool:
    raw = (os.environ.get(_ENV_SANCTION, "") or "").strip().lower()
    return raw in ("1", "true", "yes", "on")


def _positive(env: str, default: float) -> float:
    try:
        value = float(os.environ.get(env, "") or default)
    except ValueError:
        return default
    return value if value > 0 else default


def ttl_s() -> float:
    return _positive(_ENV_TTL_S, _DEFAULT_TTL_S)


def max_entries() -> int:
    return int(_positive(_ENV_MAX, _DEFAULT_MAX))


def inbox_path(repo_root: Any) -> Path:
    raw = (os.environ.get(_ENV_PATH, "") or "").strip()
    return Path(raw) if raw else Path(repo_root) / ".jarvis" / "autonomy" / "proposal_inbox.jsonl"


def _resolved(path: Path) -> Path:
    try:
        from backend.core.ouroboros.governance.workspace_resolver import resolve_durable_path
        return Path(resolve_durable_path(path))
    except Exception:  # noqa: BLE001
        return path


@dataclass(frozen=True)
class Proposal:
    """One unit of model-proposed work and the evidence it was made from."""

    producer: str                     # intent_discovery | epistemic_planner | dream_engine | ...
    target_file: str
    description: str
    rationale: str = ""
    score: float = 0.5                # the producer's grounded value, 0..1
    evidence: Dict[str, Any] = field(default_factory=dict)
    created_unix: float = 0.0
    #: What the proposal is about, when its producer can name it apart from the
    #: words (a sense's finding, ``sense_provenance.named``): those words carry
    #: counts that grow while the work stays the same.
    finding: str = ""

    @property
    def key(self) -> str:
        """Same target + same task = same proposal, whoever proposed it. The
        task is the named finding, or else what the description says."""
        task = f"finding:{self.finding}" if self.finding else " ".join(self.description.split()).lower()
        basis = f"{self.target_file.strip()}\n{task}"
        return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]


def _discover_work_queue_files() -> List[Path]:
    explicit = (os.environ.get(_ENV_WORK_QUEUE, "") or "").strip()
    if explicit:
        p = Path(explicit).expanduser()
        return [p] if p.is_file() else []
    out: List[Path] = []
    try:
        claude_projects = Path.home() / ".claude" / "projects"
        if claude_projects.is_dir():
            for candidate in claude_projects.glob("*/memory/ov-work-queue.md"):
                if candidate.is_file():
                    out.append(candidate)
    except OSError:
        pass
    return out


def _index_unique_basenames(repo_root: Path, names: Iterable[str]) -> Dict[str, str]:
    wanted = {n for n in names if n and "/" not in n}
    if not wanted:
        return {}
    found: Dict[str, List[str]] = {n: [] for n in wanted}
    for sub in ("backend", "tests", "scripts"):
        base = repo_root / sub
        if not base.is_dir():
            continue
        try:
            for path in base.rglob("*"):
                if path.name in found and path.is_file():
                    found[path.name].append(path.relative_to(repo_root).as_posix())
        except OSError:
            continue
    return {k: v[0] for k, v in found.items() if len(v) == 1}


def _claims_from_worktrees(repo_root: Path) -> Dict[str, str]:
    claims: Dict[str, str] = {}
    try:
        root_real = repo_root.resolve()
        proc = subprocess.run(
            ["git", "-C", str(root_real), "worktree", "list", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=5.0,
        )
        if proc.returncode != 0:
            return claims
    except Exception:  # noqa: BLE001
        return claims

    entries: List[Dict[str, str]] = []
    cur: Dict[str, str] = {}
    for line in proc.stdout.splitlines():
        if not line.strip():
            if cur:
                entries.append(cur)
                cur = {}
            continue
        key, _, val = line.partition(" ")
        cur[key.strip()] = val.strip()
    if cur:
        entries.append(cur)

    for entry in entries:
        wt_raw = entry.get("worktree", "")
        if not wt_raw:
            continue
        try:
            wt_path = Path(wt_raw).resolve()
        except OSError:
            continue
        if wt_path == root_real or not wt_path.is_dir():
            continue
        wt_name = wt_path.name
        if wt_name.startswith(("promote-verify-", "main-cmp")) or wt_name.endswith("-main"):
            continue
        branch_ref = entry.get("branch", "")
        if "detached" in entry and not branch_ref:
            continue
        if any(branch_ref.startswith(p) for p in _IGNORING_WORKTREE_PREFIXES):
            continue
        label = f"worktree:{branch_ref.replace('refs/heads/', '') or wt_name}"

        # 1. Dirty / staged / untracked paths inside the sibling worktree
        try:
            st = subprocess.run(
                ["git", "-C", str(wt_path), "status", "--porcelain", "-z"],
                capture_output=True,
                timeout=3.0,
            )
            if st.returncode == 0 and st.stdout:
                for rec in st.stdout.decode("utf-8", errors="replace").split("\0"):
                    if len(rec) > 3:
                        rel = rec[3:].strip().replace("\\", "/")
                        if rel:
                            claims.setdefault(rel, label)
        except Exception:  # noqa: BLE001
            pass

        # 2. Committed paths on the sibling branch ahead of main / origin/main
        for base_ref in ("origin/main", "main"):
            try:
                df = subprocess.run(
                    ["git", "-C", str(wt_path), "diff", "--name-only", "-z", f"{base_ref}...HEAD"],
                    capture_output=True,
                    timeout=3.0,
                )
                if df.returncode == 0:
                    for rel in df.stdout.decode("utf-8", errors="replace").split("\0"):
                        cleaned = rel.strip().replace("\\", "/")
                        if cleaned:
                            claims.setdefault(cleaned, label)
                    break
            except Exception:  # noqa: BLE001
                continue
    return claims


def _claims_from_work_queue(repo_root: Path, queue_files: Sequence[Path]) -> Dict[str, str]:
    claims: Dict[str, str] = {}
    bare_tokens: List[tuple[str, str]] = []
    for qfile in queue_files:
        try:
            lines = qfile.read_text(encoding="utf-8", errors="replace").splitlines()[-60:]
        except OSError:
            continue
        active_holder = ""
        for raw_line in lines:
            stripped = raw_line.strip()
            upper = stripped.upper()
            if stripped.startswith("- 202") or stripped.startswith("## 202"):
                # New top-level entry: active only if CLAIMING / OPEN / BUILT (and not MERGED/SUPERSEDED)
                if ("MERGED" in upper and "OPEN" not in upper and "CLAIMING" not in upper) or "SUPERSEDED" in upper:
                    active_holder = ""
                elif any(tok in upper for tok in ("CLAIMING", "BUILT IN", "PR #", "OPEN (")):
                    active_holder = "work_queue:active"
                else:
                    active_holder = ""
            if not active_holder:
                continue
            if stripped.lower().startswith("- explicitly not touching"):
                continue
            for m in _PATH_TOKEN_RE.finditer(stripped):
                rel_match, bare_match = m.group(1), m.group(2)
                if rel_match:
                    claims.setdefault(rel_match.strip("/"), active_holder)
                elif bare_match:
                    bare_tokens.append((bare_match, active_holder))

    if bare_tokens:
        resolved_bares = _index_unique_basenames(repo_root, [b for b, _ in bare_tokens])
        for bare, holder in bare_tokens:
            if bare in resolved_bares:
                claims.setdefault(resolved_bares[bare], holder)
    return claims


def active_claimed_paths(
    repo_root: Any,
    *,
    work_queue_files: Optional[Sequence[Path]] = None,
) -> Dict[str, str]:
    """Return ``{repo_relative_path: holder_reason}`` for files actively owned by
    sibling worktrees or active ``ov-work-queue.md`` slice claims. NEVER raises."""
    try:
        if repo_root is None:
            return {}
        root = Path(str(repo_root))
        if not root.is_dir():
            return {}
        claims = _claims_from_worktrees(root)
        qfiles = list(work_queue_files) if work_queue_files is not None else _discover_work_queue_files()
        if qfiles:
            for path, holder in _claims_from_work_queue(root, qfiles).items():
                claims.setdefault(path, holder)
        return claims
    except Exception:  # noqa: BLE001
        logger.debug("[ProposalInbox] active claim scan degraded", exc_info=True)
        return {}


def _read(path: Path) -> List[Proposal]:
    out: List[Proposal] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        return out
    for line in lines:
        try:
            raw = json.loads(line)
            out.append(Proposal(**{k: raw[k] for k in raw if k in Proposal.__dataclass_fields__}))
        except Exception:  # noqa: BLE001 -- one bad line never poisons the inbox
            continue
    return out


def _live(items: Sequence[Proposal], now: float) -> List[Proposal]:
    """Unexpired, newest first, one per key, bounded."""
    horizon = now - ttl_s()
    seen: Dict[str, Proposal] = {}
    for p in sorted(items, key=lambda p: -p.created_unix):
        if p.created_unix >= horizon and p.key not in seen:
            seen[p.key] = p
    return list(seen.values())[: max_entries()]


def pending(
    repo_root: Any,
    *,
    now: Optional[float] = None,
    include_claimed: bool = False,
    work_queue_files: Optional[Sequence[Path]] = None,
) -> List[Proposal]:
    """The proposals still awaiting the organism's decision.

    Proposals whose ``target_file`` is currently claimed by an active sibling
    worktree or ``ov-work-queue.md`` slice are dynamically deferred (withheld
    until the claim clears) unless ``include_claimed=True``.
    """
    items = _live(_read(_resolved(inbox_path(repo_root))), now if now is not None else time.time())
    if include_claimed or not items:
        return items
    claims = active_claimed_paths(repo_root, work_queue_files=work_queue_files)
    if not claims:
        return items
    ready: List[Proposal] = []
    for p in items:
        norm = p.target_file.replace("\\", "/").strip("/")
        holder = claims.get(norm)
        if holder:
            logger.info(
                "[ProposalInbox] %s: deferring %s (held by %s)",
                DEFERRED_ACTIVE_CLAIM,
                norm,
                holder,
            )
            continue
        ready.append(p)
    return ready


def _is_governance(target: str) -> bool:
    from backend.core.ouroboros.governance.autonomy.goal_discovery import _is_governance as rule
    return rule(target)


def _as_held(proposal: Proposal, target: str, evidence: Dict[str, Any], when: float) -> Proposal:
    """*proposal* as the inbox keeps it: tidied, its score within 0..1, dated."""
    return replace(
        proposal, target_file=target, description=proposal.description.strip(),
        rationale=(proposal.rationale or "").strip(), score=max(0.0, min(1.0, float(proposal.score))),
        evidence=evidence, created_unix=when)


def submit(
    proposal: Proposal,
    repo_root: Any,
    *,
    now: Optional[float] = None,
    work_queue_files: Optional[Sequence[Path]] = None,
) -> str:
    """Deposit *proposal*. Returns ``inboxed``, ``deferred_active_claim``,
    ``duplicate``, or a ``refused_*`` reason."""
    try:
        target = (proposal.target_file or "").replace("\\", "/").strip().strip("/")
        if not target:
            return "refused_unscoped"
        if not (proposal.description or "").strip():
            return "refused_empty"
        if _is_governance(target):
            return "refused_governance"
        when = now if now is not None else time.time()
        claims = active_claimed_paths(repo_root, work_queue_files=work_queue_files)
        holder = claims.get(target, "")
        ev = dict(proposal.evidence or {})
        if holder:
            ev["deferred_by"] = holder
        item = _as_held(proposal, target, ev, when)
        path = _resolved(inbox_path(repo_root))
        from backend.core.ouroboros.governance.cross_process_jsonl import flock_critical_section
        with flock_critical_section(path) as locked:
            if not locked:
                return "refused_lock_timeout"
            current = _live(_read(path), when)
            if any(p.key == item.key for p in current):
                return DUPLICATE
            kept = [item] + current
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_text(
                "".join(json.dumps(asdict(p), sort_keys=True) + "\n"
                        for p in kept[: max_entries()]),
                encoding="utf-8",
            )
            os.replace(tmp, path)
        if holder:
            logger.info(
                "[ProposalInbox] %s proposed %s -> %s (%s): %s",
                item.producer,
                target,
                DEFERRED_ACTIVE_CLAIM,
                holder,
                item.description[:140],
            )
            return DEFERRED_ACTIVE_CLAIM
        logger.info(
            "[ProposalInbox] %s proposed %s (score=%.2f): %s",
            item.producer, target, item.score, item.description[:160],
        )
        return INBOXED
    except Exception:  # noqa: BLE001
        logger.debug("[ProposalInbox] submit degraded", exc_info=True)
        return "refused_error"


async def route_proposal(
    *,
    router: Any,
    repo_root: Any,
    proposal: Proposal,
    envelope_factory: Any,
) -> str:
    """THE routing decision for every producer of model-proposed work.

    A capability goal (new behaviour, ``capability_contract``) enters neither
    the inbox nor intake without its safety contract holding: refused here,
    said, and recorded as evidence like any other disposition."""
    import asyncio
    envelope = envelope_factory()
    from backend.core.ouroboros.governance import capability_contract
    why = await asyncio.to_thread(
        capability_contract.refusal, envelope.source, envelope.evidence, envelope.target_files,
        requires_human_ack=bool(envelope.requires_human_ack), repo_root=repo_root)
    if why:
        logger.warning("[ProposalInbox] %s's capability goal on %s refused: %s",
                       proposal.producer, proposal.target_file, why)
        result = CAPABILITY_CONTRACT_REFUSED
    elif sanction_enabled() and repo_root is not None:
        result = await asyncio.to_thread(submit, proposal, repo_root)
    else:
        result = str(await router.ingest(envelope))
    from backend.core.ouroboros.governance.proof_of_work import emit_evidence
    emit_evidence(
        f"proposal:{proposal.producer}", result,
        detail=f"{proposal.target_file}: {proposal.description[:120]}",
    )
    return result


__all__ = [
    "CAPABILITY_CONTRACT_REFUSED",
    "DEFERRED_ACTIVE_CLAIM",
    "DUPLICATE",
    "INBOXED",
    "Proposal",
    "active_claimed_paths",
    "inbox_path",
    "max_entries",
    "pending",
    "route_proposal",
    "sanction_enabled",
    "submit",
    "ttl_s",
]

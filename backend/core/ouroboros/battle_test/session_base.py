"""Session base — the organism boots from the operator's branch, as it is now.

Why this exists (2026-10-20)
----------------------------
A session runs the code in the execution clone's working tree, and
``BranchManager.create_branch`` cuts its accumulation branch from whatever
HEAD is. Nothing ever moved HEAD back: every session ended still checked out
on its own ``ouroboros/battle-test/<ts>`` branch, so the next boot branched
from the LAST SESSION'S starting point. The clone's reflog shows every
"back to main" between sessions was a manual checkout. And nothing brought
the operator's pushed work in either: local ``main`` moved only by autonomous
promotions, so a fix pushed from the authoring tree reached a session only
when someone merged it into the clone by hand (2026-10-19: the cockpit
governance view stayed dark through a restart for exactly this reason).

What it does, once per boot, after the singleton/single-flight guards (no
other organism owns this tree) and before the organism's code is imported:

1. **Integrate.** Fetch the target's upstream (bounded, never prompts). If
   the remote is ahead, the target fast-forwards. If both moved -- the normal
   state: autonomous landings are never pushed by the organism -- the two are
   merged with ``merge-tree`` (no working tree, no conflict state) into one
   merge commit, so no landing SHA is rewritten. A conflicting merge is
   REFUSED: the local branch stays exactly as it was and the conflicted paths
   are reported, because guessing a resolution in unattended code is how
   operator work gets lost.
2. **Position.** Check the target out, so the session branch is cut from it.

Every move is a compare-and-swap on the ref it was measured against, and
nothing happens to a dirty tree, a tree mid-merge/rebase, a linked worktree
(``devtest`` and other operator worktrees choose their own base), or a target
checked out in another worktree. Every outcome -- including "nothing to do"
and every refusal -- comes back as a :class:`Settlement` the boot prints;
NEVER raises.

The caller re-executes the process when the tree changed, so EVERY module
loads from the settled tree, not only those imported after this ran.

Target branch: ``main_promoter.resolve_target_branch`` -- the same branch
promotion lands on, so the organism boots from where its landings go.
"""
from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Tuple

logger = logging.getLogger("Ouroboros.SessionBase")

_ENV_ENABLED = "JARVIS_SESSION_BASE_ENABLED"
_ENV_FETCH_TIMEOUT = "JARVIS_SESSION_BASE_FETCH_TIMEOUT_S"
#: Set on the re-executed process: the base was settled at this sha, so the
#: new image reports instead of settling again (and can never loop).
ENV_SETTLED = "JARVIS_SESSION_BASE_SETTLED"
#: Never wait on a credential prompt or an ssh host-key question at boot.
_NONINTERACTIVE = {"GIT_TERMINAL_PROMPT": "0", "GIT_SSH_COMMAND": "ssh -o BatchMode=yes"}
#: Paths inside the git dir that mean an operation is mid-flight.
_IN_PROGRESS = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "BISECT_LOG",
                "rebase-merge", "rebase-apply")


def enabled() -> bool:
    return os.environ.get(_ENV_ENABLED, "true").strip().lower() not in (
        "0", "false", "no", "off",
    )


def _fetch_timeout_s() -> float:
    try:
        return max(1.0, float(os.environ.get(_ENV_FETCH_TIMEOUT, "30")))
    except ValueError:
        return 30.0


@dataclass(frozen=True)
class Settlement:
    """What the boot did to the tree, and why."""

    state: str                      # settled | unchanged | refused | skipped
    target: str = ""
    head_before: str = ""
    head_after: str = ""
    integrated: int = 0             # upstream commits brought into the target
    merge_commit: str = ""
    notes: Tuple[str, ...] = field(default_factory=tuple)

    @property
    def tree_changed(self) -> bool:
        return bool(self.head_before and self.head_after
                    and self.head_before != self.head_after)

    def describe(self) -> str:
        where = self.target or "?"
        head = f"{self.head_after[:10]}" if self.head_after else "?"
        parts = [f"session base: {self.state} — {where} @ {head}"]
        if self.integrated:
            how = f"merged as {self.merge_commit[:10]}" if self.merge_commit else "fast-forward"
            parts.append(f"{self.integrated} upstream commit(s) ({how})")
        parts.extend(self.notes)
        return "; ".join(parts)


class _Git:
    """The WorktreeManager runner, bound to one tree."""

    def __init__(self, mgr, root: Path) -> None:
        self._mgr, self._root = mgr, root

    async def __call__(self, *args: str, timeout_s: Optional[float] = None,
                       ) -> Tuple[int, str, str]:
        rc, out, err = await self._mgr._run_git_rc_ex(
            self._root, list(args), extra_env=_NONINTERACTIVE, timeout_s=timeout_s,
        )
        return rc, out.strip(), err.strip()

    async def sha(self, ref: str) -> str:
        rc, out, _ = await self("rev-parse", "--verify", "--quiet", ref + "^{commit}")
        return out if rc == 0 else ""

    async def is_ancestor(self, a: str, b: str) -> bool:
        return (await self("merge-base", "--is-ancestor", a, b))[0] == 0


async def _upstream(git: _Git, target: str) -> Tuple[str, str]:
    """``(remote, remote-tracking ref)`` of *target*, e.g. ``("origin",
    "refs/remotes/origin/main")``; empty when it tracks nothing."""
    rc, ref, _ = await git("rev-parse", "--symbolic-full-name", f"{target}@{{upstream}}")
    if rc != 0 or not ref.startswith("refs/remotes/"):
        return "", ""
    rc, remote, _ = await git("config", "--get", f"branch.{target}.remote")
    return (remote if rc == 0 else ref.split("/")[2]), ref


async def _integrate(git: _Git, target: str, notes: list, *, here: bool,
                     ) -> Tuple[int, str]:
    """Bring the target's upstream into ``refs/heads/<target>``. Returns
    ``(commits integrated, merge commit or "")``; appends why to *notes*.

    *here*: the target is checked out in this (clean) tree, so the ref and
    the files move together (``merge --ff-only``); otherwise the ref alone
    moves by compare-and-swap."""
    remote, tracking = await _upstream(git, target)
    if not remote:
        notes.append(f"{target} tracks no upstream; booting from the local branch")
        return 0, ""
    branch = tracking.split("/", 3)[3]
    rc, _, err = await git("fetch", "--quiet", "--no-tags", remote,
                           f"+refs/heads/{branch}:{tracking}",
                           timeout_s=_fetch_timeout_s())
    if rc != 0:
        notes.append(f"{remote} unreachable ({(err or 'rc %d' % rc)[:120]}); "
                     "booting from the local branch")
    local, upstream = await git.sha(f"refs/heads/{target}"), await git.sha(tracking)
    if not local or not upstream or await git.is_ancestor(upstream, local):
        return 0, ""
    rc, count, _ = await git("rev-list", "--count", f"{local}..{upstream}")
    behind = int(count) if rc == 0 and count.isdigit() else 0
    if await git.is_ancestor(local, upstream):
        new, merge = upstream, ""
    else:
        rc, out, _ = await git("merge-tree", "--write-tree", "--name-only",
                               "--no-messages", local, upstream)
        if rc != 0:
            paths = [p for p in out.splitlines()[1:] if p.strip()]
            notes.append(
                f"{remote}/{branch} ({behind} commit(s)) conflicts with local "
                f"{target} in {', '.join(paths[:5]) or 'unknown paths'}"
                f"{' …' if len(paths) > 5 else ''}; NOT merged -- resolve by hand"
            )
            return 0, ""
        tree = out.splitlines()[0].strip()
        rc, new, err = await git(
            "commit-tree", tree, "-p", local, "-p", upstream, "-m",
            f"Merge {remote}/{branch} into {target}: session base\n\n"
            f"{behind} operator commit(s) brought in at boot so the session "
            f"runs them; local {target} kept every landing as it was.",
        )
        if rc != 0:
            notes.append(f"merge commit failed: {err[:120]}")
            return 0, ""
        merge = new
    if here:
        rc, _, err = await git("merge", "--ff-only", "--quiet", new)
    else:
        rc, _, err = await git("update-ref", "-m", f"ouroboros: session base from {remote}/{branch}",
                               f"refs/heads/{target}", new, local)
    if rc != 0:
        notes.append(f"{target} moved while settling ({err[:120]}); left as it is")
        return 0, ""
    return behind, merge


async def settle(repo_root: Path) -> Settlement:
    """Integrate and check out the session base in *repo_root*. NEVER raises."""
    try:
        if not enabled():
            return Settlement("skipped", notes=(f"{_ENV_ENABLED} is off",))
        from backend.core.ouroboros.governance.main_promoter import (  # noqa: PLC0415
            resolve_target_branch,
        )
        from backend.core.ouroboros.governance.worktree_manager import (  # noqa: PLC0415
            WorktreeManager,
        )
        mgr = WorktreeManager(repo_root=Path(repo_root))
        git = _Git(mgr, Path(repo_root))
        before = await git.sha("HEAD")
        rc, git_dir, _ = await git("rev-parse", "--absolute-git-dir")
        rc2, common, _ = await git("rev-parse", "--path-format=absolute", "--git-common-dir")
        if rc or rc2:
            return Settlement("skipped", head_before=before, head_after=before,
                              notes=("not a git checkout",))
        if Path(git_dir) != Path(common):
            return Settlement("skipped", head_before=before, head_after=before,
                              notes=("linked worktree: it keeps its own base",))
        target = await resolve_target_branch(mgr)
        if not target:
            return Settlement("skipped", head_before=before, head_after=before,
                              notes=("no target branch (set JARVIS_ACCUMULATION_"
                                     "PROMOTION_TARGET or give origin a HEAD)",))
        busy = [p for p in _IN_PROGRESS if (Path(git_dir) / p).exists()]
        if busy:
            return Settlement("refused", target, before, before,
                              notes=(f"a git operation is in progress ({busy[0]})",))
        _, dirty, _ = await git("status", "--porcelain")
        if dirty:
            return Settlement("refused", target, before, before, notes=(
                f"working tree is dirty ({len(dirty.splitlines())} path(s)); "
                "booting from it unchanged",))
        checked_out = (await mgr.branch_checkouts()).get(target)
        if checked_out and Path(checked_out).resolve() != Path(repo_root).resolve():
            return Settlement("refused", target, before, before, notes=(
                f"{target} is checked out at {checked_out}",))

        notes: list = []
        rc, current, _ = await git("symbolic-ref", "--quiet", "--short", "HEAD")
        current = current if rc == 0 else ""
        integrated, merge = await _integrate(git, target, notes, here=current == target)
        if current != target:
            rc, _, err = await git("checkout", "--quiet", target)
            if rc != 0:
                notes.append(f"checkout of {target} failed: {err[:120]}")
            else:
                notes.append(f"left {current or 'detached HEAD'} for {target}")
        after = await git.sha("HEAD")
        state = "settled" if after != before else "unchanged"
        return Settlement(state, target, before, after, integrated, merge, tuple(notes))
    except Exception as exc:  # noqa: BLE001
        logger.debug("[SessionBase] settle faulted", exc_info=True)
        return Settlement("skipped", notes=(f"fault: {exc!r}"[:160],))


__all__ = ["ENV_SETTLED", "Settlement", "enabled", "settle"]

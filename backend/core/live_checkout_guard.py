"""live_checkout_guard - git does not move the checkout a live kernel runs from.

``git pull`` under a running JARVIS (2026-11-29, #71176) changed the code of
a live process: modules it imported afterwards came from the new commit,
the ones already loaded from the old. The git hook (``git_mutex_hook``, on
``reference-transaction``, in its ``prepared`` phase -- the one point at
which git still aborts the whole transaction) asks :func:`refusal` before
any ref moves.

REFUSED, while the kernel recorded in ``kernel_runtime_identity`` is live:

* ``HEAD`` of the kernel's own checkout (same git dir), when the commit it
  would leave checked out differs from the one checked out now -- switch,
  checkout, detach, reset, rebase, merge, commit, pull;
* the branch that checkout has checked out (and the branch the kernel
  started on), from ANY worktree, when it would name a different commit --
  ``git branch -f``, ``update-ref``, a fetch into it, a push to ``.``.

ALLOWED: every other ref (``refs/remotes/*`` -- ``git fetch`` --,
``refs/tags/*``, ``refs/stash``, other branches, ``ORIG_HEAD`` and the
like), any other worktree's ``HEAD``, an update that leaves the commit where
it is (``git stash`` rewrites its branch to the same commit), and git run
by the kernel itself or a process it started (its own decision).

What git reports as the OLD value is not trusted (it is zero when the
caller did not check it): the current value is read from git's files
(``git_head``).

``JARVIS_ALLOW_LIVE_CHECKOUT_MOVE=1`` lets one command through: it is said
on stderr and appended to a private audit log (:func:`audit_path`). Once
the checkout has moved, the kernel's ``code_drift`` says so.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

try:
    from backend.core import state_dirs as _sd
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs as _sd  # type: ignore[no-redef]

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, List, Mapping, Optional, Sequence

OVERRIDE_ENV = "JARVIS_ALLOW_LIVE_CHECKOUT_MOVE"
AUDIT_NAME = "live_checkout_overrides.jsonl"
#: A ref git deletes is "updated" to this.
_ZERO = frozenset({"0" * 40, "0" * 64})


@dataclass(frozen=True)
class Update:
    """One line of a reference transaction: ``<old> <new> <ref>``."""
    old: str
    new: str
    ref: str


def parse(lines: Iterable[str]) -> List[Update]:
    """The updates a reference transaction lists on its stdin."""
    found: List[Update] = []
    for line in lines:
        parts = line.strip().split(" ", 2)
        if len(parts) == 3:
            found.append(Update(*parts))
    return found


def git_dir_here(env: Optional[Mapping[str, str]] = None, cwd: Optional[Any] = None) -> Path:
    """The git dir of the repository a hook runs in: ``$GIT_DIR`` when git
    set it (a linked worktree), else the ``.git`` of the hook's working
    directory (git runs a hook from the worktree's root)."""
    from backend.core import git_head
    env = os.environ if env is None else env
    named = (env.get("GIT_DIR") or "").strip()
    base = Path(cwd) if cwd is not None else Path.cwd()
    if named:
        path = Path(named)
        return Path(os.path.realpath(path if path.is_absolute() else base / path))
    return git_head.git_dir_of(base)


def _resulting(git_dir: Path, new: str) -> Optional[str]:
    """The commit a ref would name after it is set to *new* (a commit, or
    ``ref:<target>`` for a symbolic HEAD); None for a deletion or an unborn
    target."""
    from backend.core import git_head
    if new.startswith("ref:"):
        return git_head.read_ref(git_dir, new[len("ref:"):].strip())
    return None if new in _ZERO else new


def refusal(updates: Sequence[Update], git_dir: Any, identity: Any) -> Optional[str]:
    """Why these *updates*, made in the repository of *git_dir*, would move
    the code of the live kernel *identity* -- or None (module docstring).
    Raises ``git_head.GitHeadError`` when the current refs cannot be read."""
    from backend.core import git_head
    here = Path(os.path.realpath(str(git_dir)))
    live_dir = Path(identity.git_dir)
    live_head = git_head.head(live_dir)
    branches = {ref for ref in (live_head.ref, identity.boot_branch_ref) if ref}
    for update in updates:
        if update.ref == "HEAD":
            if here != live_dir:
                continue
            after = _resulting(here, update.new)
            if after != live_head.sha:
                to = after[:10] if after else "no commit"
                return f"it would move HEAD of {identity.checkout_root} from {live_head.said()} to {to}"
        elif update.ref in branches:
            now = git_head.read_ref(live_dir, update.ref)
            after = None if update.new in _ZERO else update.new
            if after != now:
                name = update.ref[len("refs/heads/"):] if update.ref.startswith("refs/heads/") else update.ref
                what = "delete" if after is None else f"move it to {after[:10]}"
                return f"{identity.checkout_root} has branch {name} checked out, and this would {what}"
    return None


def _started_by(identity: Any, pid: Optional[int] = None) -> bool:
    """Is this process the live kernel, or one it started?"""
    from backend.core import process_identity
    return process_identity.descends_from(os.getpid() if pid is None else pid, int(identity.pid))


def audit_path() -> Path:
    return _sd.get().runtime_dir / AUDIT_NAME


def _audit(identity: Any, updates: Sequence[Update], why: str, target: Optional[Path] = None) -> None:
    """One line per override, appended to a private log. NEVER raises."""
    where = target or audit_path()
    line = json.dumps({"at": time.time(), "kernel_pid": int(identity.pid), "run": identity.run,
                       "cwd": os.getcwd(), "refs": [u.ref for u in updates], "why": why}) + "\n"
    try:
        where.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(where), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, line.encode("utf-8"))
        finally:
            os.close(fd)
    except OSError:
        pass


@dataclass(frozen=True)
class Verdict:
    block: bool
    said: str = ""          # for stderr ("" when there is nothing to say)
    degraded: bool = False  # the check itself failed (allowed; JARVIS_GIT_HOOK_STRICT refuses)


def _override(env: Mapping[str, str]) -> bool:
    return (env.get(OVERRIDE_ENV) or "").strip().lower() in ("1", "true", "yes", "on")


def banner(identity: Any, why: str) -> str:
    return (
        "\n"
        "# LIVE CHECKOUT -- operation refused\n"
        f"  {identity.said()}.\n"
        f"  Refused because {why}: that would change the code under a running process\n"
        "  (modules it imports later would come from a different commit).\n"
        "\n"
        "  Stop JARVIS first, then run the command again.\n"
        f"  Override for one command: {OVERRIDE_ENV}=1 git ...\n"
        "  (git fetch, other branches and other worktrees are never refused.)\n"
    )


def decide(lines: Iterable[str], *, env: Optional[Mapping[str, str]] = None, cwd: Optional[Any] = None,
           identity_target: Optional[Any] = None, audit_target: Optional[Path] = None) -> Verdict:
    """The hook's verdict on one reference transaction, whose update *lines*
    (its stdin) are read only when a live kernel is recorded. An error is
    never a refusal (git must not be bricked by this check): it is said and
    allowed."""
    env = os.environ if env is None else env
    from backend.core import kernel_runtime_identity as kri
    updates: List[Update] = []
    try:
        identity = kri.read_live(identity_target)
        if identity is None or _started_by(identity):
            return Verdict(False)
        updates = parse(lines)
        if not updates:
            return Verdict(False)
        why = refusal(updates, git_dir_here(env, cwd), identity)
    except Exception as exc:  # noqa: BLE001 -- fail open, loudly
        return Verdict(False, f"[live-checkout] could not tell whether this moves a live kernel's code "
                              f"({type(exc).__name__}: {exc}) -- allowing", degraded=True)
    if why is None:
        return Verdict(False)
    if _override(env):
        _audit(identity, updates, why, audit_target)
        return Verdict(False, f"[live-checkout] {OVERRIDE_ENV} set: allowing although {why} "
                              f"({identity.said()}); restart JARVIS to run the new code")
    return Verdict(True, banner(identity, why))


__all__ = ["AUDIT_NAME", "OVERRIDE_ENV", "Update", "Verdict", "audit_path", "banner", "decide", "git_dir_here",
           "parse", "refusal"]

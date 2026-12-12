"""git_head - what a checkout has checked out, read from its files (no ``git`` process).

A running kernel asks this while it runs (``code_drift``), and the git hook
asks it inside a ref transaction (``live_checkout_guard``). Spawning
``git rev-parse`` for either costs a process each time (a spawn from the
kernel has frozen its event loop for 370-640 ms); the answer is three small
files:

* ``<git dir>/HEAD`` -- ``ref: refs/heads/<branch>``, or a commit (detached);
* the ref itself, loose -- ``<common dir>/refs/heads/<branch>`` -- or, once
  ``git gc`` has packed it, its line in ``<common dir>/packed-refs``;
* in a linked worktree the git dir is ``.git/worktrees/<name>`` (named by
  the worktree's ``.git`` FILE), and branches live in the COMMON dir it
  names in ``commondir``.

A repository on the reftable ref store (``extensions.refStorage``) keeps
refs in no such files: :class:`GitHeadError` says so, and the caller treats
the checkout as one it cannot read -- it never guesses.

Python 3.9+, ``from __future__ import annotations``. Pure apart from reading
files; NEVER spawns a process.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Union

#: A commit name as git writes it in a ref (SHA-1 or SHA-256).
_SHA = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")
#: How many symbolic refs are followed before the chain is called a loop.
_MAX_SYMBOLIC = 5

PathLike = Union[str, "os.PathLike[str]"]


class GitHeadError(RuntimeError):
    """The checkout's HEAD cannot be read from its files."""


@dataclass(frozen=True)
class Head:
    """What a checkout has checked out."""
    #: The commit, or None on a branch with no commit yet.
    sha: Optional[str]
    #: ``refs/heads/<branch>``, or None when HEAD is detached.
    ref: Optional[str]

    def said(self) -> str:
        where = self.ref[len("refs/heads/"):] if self.ref and self.ref.startswith("refs/heads/") else self.ref
        commit = self.sha[:10] if self.sha else "no commit"
        return f"{commit} ({where})" if where else f"{commit} (detached)"


def git_dir_of(worktree: PathLike) -> Path:
    """The git dir of the checkout at *worktree*: its ``.git`` folder, or the
    folder its ``.git`` file names (a linked worktree). Raises
    :class:`GitHeadError` when it has neither."""
    dot_git = Path(worktree) / ".git"
    if dot_git.is_dir():
        return Path(os.path.realpath(dot_git))
    try:
        text = dot_git.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise GitHeadError(f"{worktree} is not a git checkout ({exc.strerror or exc})") from exc
    if not text.startswith("gitdir:"):
        raise GitHeadError(f"{dot_git} names no git dir")
    named = Path(text[len("gitdir:"):].strip())
    if not named.is_absolute():
        named = Path(worktree) / named
    return Path(os.path.realpath(named))


def common_dir(git_dir: PathLike) -> Path:
    """Where *git_dir*'s branches live: itself, or (a linked worktree's git
    dir) the folder its ``commondir`` file names."""
    git_dir = Path(git_dir)
    try:
        named = (git_dir / "commondir").read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return Path(os.path.realpath(git_dir))
    except OSError as exc:
        raise GitHeadError(f"{git_dir}/commondir cannot be read ({exc.strerror or exc})") from exc
    path = Path(named)
    if not path.is_absolute():
        path = git_dir / path
    return Path(os.path.realpath(path))


def _refuse_reftable(common: Path) -> None:
    try:
        config = (common / "config").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return
    if re.search(r"(?im)^\s*refstorage\s*=\s*reftable\s*$", config):
        raise GitHeadError(f"{common} keeps its refs in reftable: they cannot be read from files")


def _packed(common: Path, ref: str) -> Optional[str]:
    try:
        lines = (common / "packed-refs").read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise GitHeadError(f"{common}/packed-refs cannot be read ({exc.strerror or exc})") from exc
    for line in lines:
        if not line or line[0] in "#^":
            continue
        sha, _, name = line.partition(" ")
        if name.strip() == ref and _SHA.match(sha):
            return sha
    return None


def _per_worktree(ref: str) -> bool:
    """Refs git keeps in each worktree's own git dir, not the common one."""
    return ref.startswith(("refs/bisect/", "refs/worktree/", "refs/rewritten/")) or "/" not in ref


def read_ref(git_dir: PathLike, ref: str) -> Optional[str]:
    """The commit *ref* names in the repository of *git_dir* (following a
    symbolic ref), or None when there is no such ref. Raises
    :class:`GitHeadError` when it cannot be read."""
    git_dir = Path(git_dir)
    common = common_dir(git_dir)
    _refuse_reftable(common)
    for _ in range(_MAX_SYMBOLIC):
        home = git_dir if _per_worktree(ref) else common
        try:
            text = (home / ref).read_text(encoding="utf-8").strip()
        except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
            return _packed(common, ref)
        except OSError as exc:
            raise GitHeadError(f"{home / ref} cannot be read ({exc.strerror or exc})") from exc
        if text.startswith("ref:"):
            ref = text[len("ref:"):].strip()
            continue
        if _SHA.match(text):
            return text
        raise GitHeadError(f"{home / ref} holds no commit name")
    raise GitHeadError(f"{ref}: more than {_MAX_SYMBOLIC} symbolic refs in a row")


def head(git_dir: PathLike) -> Head:
    """What the checkout of *git_dir* has checked out. Raises
    :class:`GitHeadError` when it cannot be read."""
    git_dir = Path(git_dir)
    try:
        text = (git_dir / "HEAD").read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise GitHeadError(f"{git_dir}/HEAD cannot be read ({exc.strerror or exc})") from exc
    if text.startswith("ref:"):
        ref = text[len("ref:"):].strip()
        return Head(read_ref(git_dir, ref), ref)
    if _SHA.match(text):
        return Head(text, None)
    raise GitHeadError(f"{git_dir}/HEAD holds neither a ref nor a commit")


def ref_files(git_dir: PathLike) -> "list[Path]":
    """The files whose change can move what *git_dir* has checked out: its
    HEAD, the branch HEAD names (loose), and packed-refs. For a watcher
    (``file_watch``): a change is a prompt to read :func:`head` again."""
    git_dir = Path(git_dir)
    common = common_dir(git_dir)
    files = [git_dir / "HEAD", common / "packed-refs"]
    try:
        text = (git_dir / "HEAD").read_text(encoding="utf-8").strip()
    except OSError:
        return files
    if text.startswith("ref:"):
        ref = text[len("ref:"):].strip()
        files.append((git_dir if _per_worktree(ref) else common) / ref)
    return files


__all__ = ["GitHeadError", "Head", "common_dir", "git_dir_of", "head", "read_ref", "ref_files"]

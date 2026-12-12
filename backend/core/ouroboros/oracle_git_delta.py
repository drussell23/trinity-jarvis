"""oracle_git_delta - which files the code graph must look at again, asked of git.

The graph is persistent: every indexed file's nodes and edges are in the
store with the hash of the content they were built from
(``oracle_persistence``; ``TheOracle._file_hashes``). What was NOT persistent
is the knowledge of what has changed since: every refresh -- at each load,
and every few minutes after -- found the changed files by reading and hashing
every source file in the repository (about 29,000), to discover that three of
them differ.

git already knows. So the store keeps a STAMP per repository -- the commit
the graph was last brought up to, and the paths that differed from that
commit at the time -- and a refresh asks git three questions instead of
reading the tree:

* what changed between the stamp's commit and HEAD (``git diff``);
* what differs from HEAD right now, tracked or not (``git status``);
* what differed from the stamp's commit THEN (the stamp's own ``dirty``:
  a file that was edited when the graph was built and has since been put
  back is clean in both answers above, and still must be looked at).

The union is the CANDIDATES, and nothing more: each candidate is then read
and its content hash compared exactly as before, so git only narrows where
to look -- the hash stays the one judge of "changed". A path git reports as
a directory (an untracked or embedded repository it does not look inside) is
handed back as a directory for the caller to walk, just that subtree.

WHEN GIT IS NOT ASKED (:func:`delta` returns ``(None, why)`` and the caller
scans the whole tree, as before): there is no stamp yet; this is not a git
work tree; the stamp's commit is not in this repository any more (a rewritten
history, another clone); git fails. And on the policy's own cadence
(``oracle_cache.full_scan_every_s``) the whole tree is read regardless: the
full scan remains the authority, the delta is how it is avoided between
times. (git does not report files it ignores; the full scan does see them.)

The stamp is taken BEFORE a scan starts and written only when the scan
completes: a file that changes while the scan runs is a difference from the
stamp, so the next refresh looks at it.

Pure but for the git calls (the one async helper the governance code already
uses) and the policy read. NEVER raises but for a cancellation.
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

VERSION = 1


def stamp_key(repo: str) -> str:
    """Where *repo*'s stamp is kept in the store's metadata."""
    return f"git_stamp:{repo}"


@dataclass(frozen=True)
class Stamp:
    """What the graph of one repository was last brought up to."""

    head: str                    # the commit
    dirty: Tuple[str, ...]       # repo-relative paths that differed from it then
    at: float                    # time.time() of that scan's start
    full_at: float               # time.time() of the last scan that read the whole tree

    def encode(self) -> str:
        return json.dumps({"v": VERSION, "head": self.head, "dirty": list(self.dirty), "at": self.at,
                           "full_at": self.full_at}, separators=(",", ":"))

    @staticmethod
    def decode(raw: Any) -> Optional["Stamp"]:
        """The stamp *raw* holds, or None: none, another version, or not one."""
        try:
            found = json.loads(raw)
            if found["v"] != VERSION or isinstance(found["v"], bool):
                return None
            head = str(found["head"]).strip()
            dirty = tuple(str(p) for p in found["dirty"])
            if not head or isinstance(found["dirty"], (str, bytes)):
                return None
            return Stamp(head, dirty, float(found["at"]), float(found["full_at"]))
        except Exception:  # noqa: BLE001
            return None


def policy() -> Optional[Dict[str, Any]]:
    """``oracle_cache`` from the policy file, checked whole; None when it is
    absent or does not hold (said): the whole tree is then scanned, as before."""
    try:
        from backend.core import policy_file
        found = policy_file.section("oracle_cache")
        if not found:
            return None
        if not isinstance(found["git_delta"], bool):
            raise ValueError("git_delta is true or false")
        out = {"git_delta": found["git_delta"], "full_scan_every_s": float(found["full_scan_every_s"]),
               "orphan_tmp_min_age_s": float(found["orphan_tmp_min_age_s"])}
        if out["full_scan_every_s"] <= 0 or out["orphan_tmp_min_age_s"] <= 0:
            raise ValueError("full_scan_every_s and orphan_tmp_min_age_s are above zero")
        return out
    except Exception as exc:  # noqa: BLE001
        logger.warning("[OracleGitDelta] oracle_cache in the policy does not hold (%s: %s): the whole tree is scanned",
                       type(exc).__name__, exc)
        return None


async def _git(root: Path, *args: str) -> Tuple[int, bytes]:
    from backend.core.ouroboros.governance import protected_zones
    code, out, _err = await protected_zones._git(Path(root), *args)
    return code, out


def _names(out: bytes, *, status: bool) -> List[str]:
    """The paths of a ``-z`` listing: ``git diff --name-only -z`` (one path
    per entry) or ``git status --porcelain=v1 -z`` (``XY path``)."""
    names: List[str] = []
    for entry in out.split(b"\0"):
        if not entry:
            continue
        text = entry.decode("utf-8", "surrogateescape")
        if status:
            if len(text) < 4 or text[2] != " ":
                continue
            text = text[3:]
        names.append(text)
    return names


async def head(root: Path) -> str:
    """The commit *root* is at ("" when it is not a git work tree or has none)."""
    try:
        code, out = await _git(root, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
        return out.decode().strip() if code == 0 else ""
    except OSError:
        return ""


async def dirty(root: Path) -> Optional[List[str]]:
    """Every path that differs from HEAD now -- modified, staged, deleted or
    untracked (a directory git does not look inside ends with ``/``). None
    when git cannot say."""
    try:
        code, out = await _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames")
    except OSError:
        return None
    return sorted(set(_names(out, status=True))) if code == 0 else None


async def stamp(root: Path, *, full_at: float, now: Optional[float] = None) -> Optional[Stamp]:
    """The stamp of *root* as it is now, or None when git cannot give one."""
    at = time.time() if now is None else now
    commit = await head(root)
    if not commit:
        return None
    differing = await dirty(root)
    if differing is None:
        return None
    return Stamp(commit, tuple(differing), at, full_at)


async def delta(root: Path, since: Stamp) -> Tuple[Optional[Tuple[str, ...]], str]:
    """The repo-relative paths to look at again since *since*: ``(paths,
    "")``. Or ``(None, why)`` when git cannot narrow it (module docstring)."""
    try:
        commit = await head(root)
        if not commit:
            return None, "this is not a git work tree (or it has no commit)"
        candidates = set(since.dirty)
        if commit != since.head:
            code, _ = await _git(root, "cat-file", "-e", f"{since.head}^{{commit}}")
            if code != 0:
                return None, f"the commit the graph was built at ({since.head[:12]}) is not in this repository"
            code, out = await _git(root, "diff", "--name-only", "-z", "--no-renames", since.head, commit)
            if code != 0:
                return None, "git could not compare the graph's commit with HEAD"
            candidates.update(_names(out, status=False))
        differing = await dirty(root)
        if differing is None:
            return None, "git could not report the working tree"
        candidates.update(differing)
        return tuple(sorted(candidates)), ""
    except OSError as exc:
        return None, f"git could not be run ({type(exc).__name__})"


__all__ = ["Stamp", "VERSION", "delta", "dirty", "head", "policy", "stamp", "stamp_key"]

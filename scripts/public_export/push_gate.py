"""The firewall in front of a public repository: every commit a push would send, through the export's gates.

Seated in the shared pre-push hook (``scripts/hooks/pre_push_gate.py``) and in the Iron Gate's
commit path. A push whose remote is one of the policy's ``repos.<name>.target`` is refused when any
commit it sends holds

* a finding of any content gate (a secret, a home folder or personal mail address, a refused blob:
  a database, a pickle, a file over ``blobs.max_bytes``), less the reviewed allowlist;
* a path the export keeps private (``export.drop``, the repository's own drop, an unnamed
  workflow) other than the public repository's own files (``export.overlay``, ``export.manifest``);

and it is refused, whatever it holds, when the policy cannot be read. Each tip is judged whole; each
commit before it, on the paths it changed (its history leaves with it). Output is rules and paths,
never content. A push to any other remote is not this gate's.

    python3 -m scripts.public_export.push_gate --root <checkout> --url <remote url> --commits <rev-list args>
    python3 -m scripts.public_export.push_gate --root <checkout> --index

``--index`` is the commit seat (the Iron Gate's pre-commit dispatcher): in a checkout with a
public remote, the staged changes are judged before the commit exists, through an unreferenced
commit object built from the index (no ref, branch or worktree file is touched).

Exit 0: not a public remote, or every commit passed. 1: refused. 2: unable to judge (refused too).
"""
from __future__ import annotations

import argparse
import fnmatch
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from scripts.public_export import allowlist, audit, policy as policy_file, tree


def public_name(policy: Dict[str, Any], url: str) -> Optional[str]:
    """The policy's name for the public repository at *url*, or None. Case is ignored, as GitHub does."""
    where = url.strip().rstrip("/").lower().removesuffix(".git")
    for name, repo in (policy.get("repos") or {}).items():
        target = str((repo or {}).get("target") or "").strip().lower()
        if target and (where.endswith("/" + target) or where.endswith(":" + target)):
            return str(name)
    return None


def public_own(policy: Dict[str, Any]) -> List[str]:
    """The globs of the public repository's own files: its CI and the export's manifest."""
    export = policy_file.section(policy, "export", ("overlay", "manifest"))
    return [*map(str, export["overlay"]), str(export["manifest"])]


def _owned(path: str, own: Sequence[str]) -> bool:
    return any(fnmatch.fnmatchcase(path, glob) for glob in own)


def commits(root: str, revs: Sequence[str]) -> List[str]:
    done = subprocess.run(["git", "-C", root, "rev-list", "--topo-order", *revs], capture_output=True, text=True)
    if done.returncode != 0:
        raise RuntimeError(f"rev-list failed: {done.stderr.strip()[:200]}")
    return [sha for sha in done.stdout.split() if sha]


def changed(root: str, sha: str) -> Optional[List[str]]:
    """The paths *sha* adds or changes against its first parent; None for a root commit (judge it whole)."""
    parents = subprocess.run(["git", "-C", root, "rev-list", "--parents", "-n1", sha],
                             capture_output=True, text=True, check=True).stdout.split()[1:]
    if not parents:
        return None
    listed = subprocess.run(["git", "-C", root, "diff-tree", "-r", "-z", "--no-renames", "--diff-filter=AMT",
                             "--name-only", parents[0], sha], capture_output=True, check=True).stdout
    return [p.decode("utf-8", "surrogateescape") for p in listed.split(b"\0") if p]


def problems(root: str, name: str, sha: str, gates: audit.Gates, own: Sequence[str],
             paths: Optional[List[str]]) -> List[str]:
    """What stops commit *sha* leaving: one line per finding or private path, rules and paths only."""
    report = audit.audit(name, root, sha, gates, paths=paths)
    said = [finding.render() for finding in report.findings]
    # The public repository's own files that the audit left behind unread; the rest it has read.
    unread = {path for path in report.left_paths if _owned(path, own)}
    entries = [e for e in tree.at_commit(root, sha) if e.path in unread]
    texts = dict(tree.contents(root, [e.blob for e in entries]))
    found = []
    for entry in entries:
        data = texts.get(entry.blob, b"")
        found += gates.text(entry.path, data.decode("utf-8", "replace"))
    said += [finding.render() for finding in allowlist.split(found, gates.allowed)[0]]
    said += [f"{path}: kept private by the export policy" for path in report.left_paths if path not in unread]
    return said


def judge(root: str, name: str, policy: Dict[str, Any], revs: Sequence[str], tips: Sequence[str]) -> List[str]:
    """Every problem in every commit *revs* selects; tips judged whole, the rest on what they changed."""
    gates = audit.Gates(policy, name)
    own = public_own(policy)
    said: List[str] = []
    for sha in commits(root, revs):
        paths = None if sha in tips else changed(root, sha)
        said += [f"{sha[:10]} {line}" for line in problems(root, name, sha, gates, own, paths)]
    return said


def _git(root: str, *args: str) -> str:
    return subprocess.run(["git", "-C", root, *args], capture_output=True, text=True, check=True).stdout.strip()


def public_remote(root: str, policy: Dict[str, Any]) -> Optional[str]:
    """The policy's name for a public repository any remote of *root* points at (fetch or push), or None."""
    for remote in _git(root, "remote").split():
        for url in _git(root, "remote", "get-url", "--all", remote).splitlines() + \
                _git(root, "remote", "get-url", "--push", "--all", remote).splitlines():
            name = public_name(policy, url)
            if name:
                return name
    return None


def staged_probe(root: str) -> tuple:
    """An unreferenced commit holding the index on HEAD, and the paths it changes."""
    tree_sha = _git(root, "write-tree")
    head = subprocess.run(["git", "-C", root, "rev-parse", "--verify", "-q", "HEAD"], capture_output=True, text=True)
    parents = ["-p", head.stdout.strip()] if head.returncode == 0 else []
    probe = _git(root, "-c", "user.name=probe", "-c", "user.email=probe@invalid", "commit-tree", tree_sha,
                 *parents, "-m", "staged changes, judged before commit")
    return probe, changed(root, probe)


def parse(argv: Optional[Sequence[str]]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--root", required=True)
    parser.add_argument("--url")
    parser.add_argument("--index", action="store_true")
    parser.add_argument("--commits", nargs=argparse.REMAINDER, default=[])
    args = parser.parse_args(argv)
    if args.index == bool(args.url and args.commits):
        parser.error("give one of: --index; --url with --commits")
    return args


def said_for(args: argparse.Namespace) -> List[str]:
    """The problems this push or this commit would carry out; [] when no public repository is involved."""
    policy = policy_file.load(Path(args.root) / "config" / "public_export_policy.yaml")
    tips = [r for r in args.commits[:1] if not r.startswith("^")]
    name = public_remote(args.root, policy) if args.index else public_name(policy, args.url)
    if name is None:
        return []
    if args.index:
        probe, paths = staged_probe(args.root)
        return problems(args.root, name, probe, audit.Gates(policy, name), public_own(policy), paths)
    return judge(args.root, name, policy, args.commits, tips)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse(argv)
    try:
        said = said_for(args)
    except (policy_file.PolicyError, RuntimeError, OSError, LookupError, subprocess.CalledProcessError) as exc:
        print(f"[public gate] cannot judge this push, refused: {exc}", file=sys.stderr)
        return 2
    for line in said[:50]:
        print(f"[public gate] {line}", file=sys.stderr)
    if said:
        print(f"[public gate] {len(said)} problem(s): push to a public repository refused", file=sys.stderr)
    return 1 if said else 0


if __name__ == "__main__":
    sys.exit(main())

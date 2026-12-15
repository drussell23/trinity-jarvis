"""Write an audited tree into the public repository: one commit, built in a worktree of its own.

The commit is made in an ephemeral worktree of the public clone, checked out at
the public branch it builds on and removed in ``finally``. Nothing of another
export, and nothing left uncommitted in the clone, can reach it: the worktree
starts from a commit, and the files written into it come from git objects of the
private commit the audit judged, never from a folder on disk.

What the public repository keeps of its own (its CI, ``export.overlay``) is
carried from the commit the export builds on and put through the same text
gates. The manifest at ``export.manifest`` says which private commits the
public one holds, so a reader of the public repository's results can bind them
back (the parity ledger does).
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import subprocess
import contextlib
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from scripts.public_export import allowlist, audit, personal, policy as policy_file, target, tree
from scripts.public_export.findings import Finding

MANIFEST_SCHEMA = "public_export_manifest.v1"
EXPORT_KEYS = ("drop", "overlay", "manifest", "public_main", "author", "test_files")


class ExportRefused(RuntimeError):
    """The export cannot be made as asked; nothing was written or pushed."""


@dataclass(frozen=True)
class Request:
    name: str                       #: the repository's name in the policy
    source: str                     #: the private repository on this machine
    main_sha: str                   #: the private main the export holds or builds on
    branch_sha: Optional[str]       #: a private branch to export onto main's snapshot; None exports main
    clone: str                      #: a clone of the public repository on this machine
    public_branch: str              #: the public branch the commit goes to
    #: a public commit the operator names as holding main_sha, for a public main made before
    #: exports carried a manifest; a branch then builds on it (None: the manifest decides)
    attested_base: Optional[str] = None
    #: for the first snapshot of an emptied public repository: a commit held in the clone whose
    #: own files (export.overlay) the snapshot carries; the snapshot then has no parent
    first_from: Optional[str] = None


def git(repo: str, *args: str, data: Optional[bytes] = None) -> str:
    done = subprocess.run(["git", "-C", repo, *args], input=data, capture_output=True, check=False)
    if done.returncode != 0:
        raise ExportRefused(f"git {args[0]} failed in {Path(repo).name}: {done.stderr.decode(errors='replace').strip()[:300]}")
    return done.stdout.decode(errors="replace").strip()


def settings(policy: Dict[str, Any]) -> Dict[str, Any]:
    return policy_file.section(policy, "export", EXPORT_KEYS)


def manifest(request: Request, report: audit.Report, policy_bytes: bytes, tests: List[str]) -> Dict[str, Any]:
    """What the public commit holds and where it came from. Commits and counts only."""
    return {"schema": MANIFEST_SCHEMA, "repo": request.name, "main_sha": request.main_sha,
            "branch_sha": request.branch_sha, "attested_base": request.attested_base,
            "first_from": request.first_from,
            "exported_sha": report.commit,
            "policy_sha256": hashlib.sha256(policy_bytes).hexdigest(), "files": len(report.kept),
            "dropped": dict(sorted(report.dropped.items())), "allowed_findings": report.allowed,
            "dropped_test_files": sorted(path for path in report.left_paths
                                         if any(fnmatch.fnmatchcase(path, glob) for glob in tests))}


def published_manifest(clone: str, ref: str, location: str) -> Dict[str, Any]:
    """The manifest of the public commit *ref*; refused when it has none."""
    try:
        return json.loads(git(clone, "show", f"{ref}:{location}"))
    except (ExportRefused, ValueError) as exc:
        raise ExportRefused(f"{ref} carries no readable {location}: export main first") from exc


def check_base(request: Request, export: Dict[str, Any]) -> str:
    """The public commit this export builds on. A branch builds on the public
    main that holds exactly the private main it was compared against."""
    base = f"origin/{export['public_main']}"
    if request.branch_sha is None:
        if request.attested_base:
            raise ExportRefused("a named public base is for a comparison branch, never for main")
        return first_base(request, export) if request.first_from else base
    if request.first_from:
        raise ExportRefused("a first snapshot is of main, never of a comparison branch")
    if request.attested_base:
        return attested(request, base, str(export["manifest"]))
    held = published_manifest(request.clone, base, str(export["manifest"]))
    if held.get("main_sha") != request.main_sha or held.get("branch_sha") is not None:
        raise ExportRefused(f"public {export['public_main']} holds main {str(held.get('main_sha'))[:10]}, "
                            f"not {request.main_sha[:10]}: export that main first")
    return base


def first_base(request: Request, export: Dict[str, Any]) -> str:
    """Where a first snapshot takes the public repository's own files from, accepted only
    while the public repository has no main: a first snapshot never replaces a history."""
    if git(request.clone, "ls-remote", "origin", f"refs/heads/{export['public_main']}"):
        raise ExportRefused(f"public {export['public_main']} exists: a first snapshot is only "
                            "for an emptied public repository")
    return git(request.clone, "rev-parse", "--verify", f"{request.first_from}^{{commit}}")


def check_clone(request: Request, target: Optional[str]) -> None:
    """The clone is the policy's public repository, and the branch is new or main."""
    if not target:
        raise ExportRefused(f"the policy names no public repository for {request.name}")
    url = git(request.clone, "remote", "get-url", "origin")
    if not url.rstrip("/").removesuffix(".git").endswith(target):
        raise ExportRefused(f"the clone's origin is not {target}")
    git(request.clone, "fetch", "--quiet", "--prune", "origin")


def overlay_paths(worktree: str, globs: List[str]) -> List[str]:
    tracked = git(worktree, "ls-files", "-z").split("\0")
    return [path for path in tracked if path and any(fnmatch.fnmatchcase(path, glob) for glob in globs)]


def overlay_findings(worktree: str, paths: List[str], gates: audit.Gates) -> List[Finding]:
    """The public repository's own files, read through the same text gates."""
    found: List[Finding] = []
    for path in paths:
        found += gates.text(path, (Path(worktree) / path).read_text(encoding="utf-8"))
    standing, _ = allowlist.split(found, gates.allowed)
    return standing


def missing_actions(worktree: str, gates: audit.Gates) -> List[str]:
    """Local actions an exported workflow calls that the built tree does not hold."""
    root = Path(worktree)
    called = {folder for path in gates.workflows.allowed if (root / path).is_file()
              for folder in gates.workflows.local_actions((root / path).read_text(encoding="utf-8"))}
    return sorted(folder for folder in called
                  if not any((root / folder / name).is_file() for name in ("action.yml", "action.yaml")))


def write_tree(worktree: str, source: str, report: audit.Report, keep: List[str]) -> set:
    """The worktree holds exactly the audited files and the kept overlay; returns their paths."""
    wanted = {entry.path for entry in report.kept} | set(keep)
    stale = [path for path in git(worktree, "ls-files", "-z").split("\0") if path and path not in wanted]
    if stale:
        git(worktree, "rm", "-q", "--", *stale)
    by_blob = {entry.blob: entry for entry in report.kept}
    for blob, data in tree.contents(source, list(by_blob)):
        for entry in (e for e in report.kept if e.blob == blob):
            place = Path(worktree) / entry.path
            place.parent.mkdir(parents=True, exist_ok=True)
            if entry.mode == "120000":
                place.unlink(missing_ok=True)
                os.symlink(data.decode("utf-8", "surrogateescape"), place)
                continue
            place.write_bytes(data)
            place.chmod(0o755 if entry.mode == "100755" else 0o644)
    return wanted


def stage(worktree: str, wanted: set) -> None:
    """Stage exactly *wanted*, whatever an ignore file says: a file the private repository
    tracks against its own ``.gitignore`` is still part of the snapshot. Refused unless the
    index then holds every wanted path and nothing else."""
    git(worktree, "add", "--force", "--pathspec-from-file=-", "--pathspec-file-nul",
        data="\0".join(sorted(wanted)).encode())
    staged = {path for path in git(worktree, "ls-files", "-z").split("\0") if path}
    if staged != wanted:
        missing, extra = sorted(wanted - staged), sorted(staged - wanted)
        raise ExportRefused(f"the public commit would not hold what was audited: {len(missing)} missing "
                            f"({', '.join(missing[:3])}), {len(extra)} extra ({', '.join(extra[:3])})")


def commit(worktree: str, export: Dict[str, Any], message: str, parentless: bool = False) -> Optional[str]:
    """Commit what was staged; None when the public branch already holds it. A parentless
    commit (a first snapshot) carries none of the history its worktree started from."""
    if not git(worktree, "status", "--porcelain"):
        return None
    author = export["author"]
    who = ("-c", f"user.name={author['name']}", "-c", f"user.email={author['email']}")
    if not parentless:
        git(worktree, *who, "commit", "-q", "-m", message)
        return git(worktree, "rev-parse", "HEAD")
    made = git(worktree, *who, "commit-tree", git(worktree, "write-tree"), "-m", message)
    git(worktree, "update-ref", "--no-deref", "HEAD", made)
    return made


def push(request: Request, worktree: str, export: Dict[str, Any]) -> None:
    """Main only moves forward; a comparison branch is never overwritten."""
    remote = git(request.clone, "ls-remote", "origin", f"refs/heads/{request.public_branch}")
    if request.public_branch != export["public_main"] and remote:
        raise ExportRefused(f"public branch {request.public_branch} exists: name a new one")
    git(worktree, "push", "--quiet", "origin", f"HEAD:refs/heads/{request.public_branch}")


@contextlib.contextmanager
def in_worktree(clone: str, base: str) -> Iterator[str]:
    """An ephemeral worktree of *clone* at *base*, removed however the export ends."""
    path = tempfile.mkdtemp(prefix="public-export-")
    try:
        git(clone, "worktree", "add", "--quiet", "--detach", path, base)
        yield path
    finally:
        subprocess.run(["git", "-C", clone, "worktree", "remove", "--force", path], capture_output=True, check=False)
        subprocess.run(["git", "-C", clone, "worktree", "prune"], capture_output=True, check=False)


def message(request: Request) -> str:
    if request.branch_sha is None:
        first = ", first snapshot (no history)" if request.first_from else ""
        return f"chore(snapshot): {request.name} main at {request.main_sha[:10]}{first}"
    return f"cmp: {request.name} {request.branch_sha[:10]} on main {request.main_sha[:10]}"


def attested(request: Request, base: str, location: str) -> str:
    """The public commit the operator named, accepted only while public main has no
    manifest (a main made before exports carried one) and only from main's own history."""
    try:
        published_manifest(request.clone, base, location)
    except ExportRefused:
        named = git(request.clone, "rev-parse", "--verify", f"{request.attested_base}^{{commit}}")
        done = subprocess.run(["git", "-C", request.clone, "merge-base", "--is-ancestor", named, base],
                              capture_output=True, check=False)
        if done.returncode != 0:
            raise ExportRefused(f"{named[:10]} is not on public {base}: name one of its commits")
        return named
    raise ExportRefused(f"public {base} carries a manifest: build on it, not on a named commit")


def judged(request: Request, gates: audit.Gates) -> audit.Report:
    """The private commit's audit; refused unless it is clean, and a branch
    must stand on the main it is exported onto."""
    if request.branch_sha is not None:
        done = subprocess.run(["git", "-C", request.source, "merge-base", "--is-ancestor",
                               request.main_sha, request.branch_sha], capture_output=True, check=False)
        if done.returncode != 0:
            raise ExportRefused(f"{request.branch_sha[:10]} does not stand on main {request.main_sha[:10]}: rebase it")
    report = audit.audit(request.name, request.source, request.branch_sha or request.main_sha, gates)
    if not report.clean:
        raise ExportRefused(f"{len(report.findings)} finding(s) stand at {report.commit[:10]}: see --audit-only")
    return report


def build(request: Request, worktree: str, report: audit.Report, gates: audit.Gates, made: Dict[str, Any]) -> Optional[str]:
    """The public commit, in *worktree*: the tree, the kept overlay, the manifest."""
    export = made["export"]
    keep = overlay_paths(worktree, [str(glob) for glob in export["overlay"]])
    standing = overlay_findings(worktree, keep, gates)
    if standing:
        raise ExportRefused(f"the public repository's own files hold {len(standing)} finding(s): "
                            + ", ".join(sorted({f.render() for f in standing})[:5]))
    wanted = write_tree(worktree, request.source, report, keep + [str(export["manifest"])])
    if missing_actions(worktree, gates):
        raise ExportRefused("a workflow calls a local action the public commit would not hold: "
                            + ", ".join(missing_actions(worktree, gates)) + " (name it in export.overlay)")
    body = manifest(request, report, made["policy_bytes"], [str(glob) for glob in export["test_files"]])
    (Path(worktree) / str(export["manifest"])).write_text(json.dumps(body, indent=1, sort_keys=True) + "\n")
    stage(worktree, wanted)
    return commit(worktree, export, message(request), parentless=request.first_from is not None)


def export(request: Request, policy: Dict[str, Any], policy_bytes: bytes, *, publish: bool,
           guard: Optional[target.Gate] = None) -> Dict[str, Any]:
    """Audit, build and (with *publish*) push one public commit. Refused whole
    or done whole: nothing is pushed unless every gate passed."""
    made = {"export": settings(policy), "policy_bytes": policy_bytes}
    declared = policy_file.section(policy, "repos", (request.name,))[request.name]
    check_clone(request, declared.get("target"))
    base = check_base(request, made["export"])
    gates = audit.Gates(policy, request.name)
    if publish:
        personal.required(gates.pii.personal)
    report = judged(request, gates)
    with in_worktree(request.clone, base) as worktree:
        sha = build(request, worktree, report, gates, made)
        if sha and publish:
            at_target = (guard or target.Gate(policy)).check(declared.get("target"))
            if at_target:
                raise ExportRefused("the public repository is not safe to push to: "
                                    + ", ".join(f.render() for f in at_target))
            push(request, worktree, made["export"])
    return {"public_commit": sha, "public_branch": request.public_branch, "pushed": bool(sha and publish),
            "exported_sha": report.commit, "files": len(report.kept), "allowed": report.allowed}

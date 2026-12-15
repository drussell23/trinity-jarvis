#!/usr/bin/env python3
"""Audit a repository's tree for a public, history-free snapshot, and export it.

    python scripts/export_public_snapshot.py --audit-only --repo NAME=FOLDER [--repo ...] [--ref REF]
        [--propose-allowlist FILE]
    python scripts/export_public_snapshot.py --repo NAME=FOLDER --clone PUBLIC_CLONE --main SHA
        [--branch SHA --as PUBLIC_BRANCH [--onto PUBLIC_SHA] | --first-from PUBLIC_SHA] [--push]

Each NAME is one the policy declares (``config/public_export_policy.yaml``);
FOLDER is where that repository is on this machine (a checkout or a bare one).

``--audit-only`` puts the tree at the policy's ref (or ``--ref``) through the
gates and writes nothing but the report; ``--propose-allowlist`` also writes
the standing findings' fingerprints for a person to review. Exit 0 only when
every tree is clean.

Without it, the private main (or a branch standing on it) is audited and, when
clean, built into one commit of the public clone in a worktree of its own;
``--push`` sends it. Nothing is pushed unless every gate passed. A branch builds
on the public main whose manifest holds ``--main``; ``--onto`` names that public
commit instead, only while public main has no manifest (one made before exports
carried it), and the branch's manifest records the name.

``--first-from`` makes the first snapshot of an emptied public repository (one
deleted and made again, so no old commit stays reachable): main only, refused
while the public repository has any main, and one commit with no parent that
carries the public repository's own files from the named commit, which the clone
still holds.
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.public_export import allowlist, audit, policy as policy_file, report, snapshot, target  # noqa: E402

CLEAN, FINDINGS, REFUSED = 0, 1, 2


def arguments(argv: Optional[List[str]]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--audit-only", action="store_true")
    parser.add_argument("--repo", action="append", default=[], metavar="NAME=FOLDER")
    parser.add_argument("--policy", default=str(policy_file.LOCATION))
    parser.add_argument("--ref", default="", help="audit this commit instead of the policy's ref")
    parser.add_argument("--json", default="", help="also write the whole report here")
    parser.add_argument("--show", type=int, default=10, help="files listed per rule")
    parser.add_argument("--propose-allowlist", default="", metavar="FILE",
                        help="write the standing findings' fingerprints here, for review")
    parser.add_argument("--clone", default="", help="a clone of the public repository")
    parser.add_argument("--main", default="", help="the private main commit")
    parser.add_argument("--branch", default="", help="a private branch commit to export onto main's snapshot")
    parser.add_argument("--as", dest="public_branch", default="", help="the public branch a --branch export goes to")
    parser.add_argument("--onto", default="", metavar="PUBLIC_SHA",
                        help="the public commit holding --main, when public main has no manifest (--branch only)")
    parser.add_argument("--first-from", default="", metavar="PUBLIC_SHA",
                        help="the first snapshot of an emptied public repository: main only, no parent, "
                             "its own files from this commit of the clone")
    parser.add_argument("--push", action="store_true", help="push the public commit")
    return parser.parse_args(argv)


def named(pairs: List[str], declared: Dict[str, Dict]) -> List[Tuple[str, str]]:
    """``NAME=FOLDER`` pairs, each NAME one the policy declares."""
    found = [tuple(pair.split("=", 1)) for pair in pairs]
    unknown = [pair[0] for pair in found if len(pair) != 2 or pair[0] not in declared]
    if unknown or not found:
        raise policy_file.PolicyError(f"--repo names a repository the policy declares, as NAME=FOLDER: {unknown or 'none given'}")
    return found  # type: ignore[return-value]


def run_audit(args: argparse.Namespace) -> int:
    policy = policy_file.load(Path(args.policy))
    declared = policy_file.section(policy, "repos", ())
    guard = target.Gate(policy)
    told, standing, clean = [], [], True
    for name, folder in named(args.repo, declared):
        seen = audit.audit(name, folder, args.ref or str(declared[name]["ref"]), audit.Gates(policy, name))
        at_target = guard.check(declared[name].get("target"))
        print(report.as_text(seen, at_target, args.show))
        told.append(report.as_data(seen, at_target))
        standing += seen.findings
        clean = clean and seen.clean
    if args.json:
        Path(args.json).write_text(json.dumps(told, indent=1))
    if args.propose_allowlist:
        Path(args.propose_allowlist).write_text(allowlist.proposal(standing))
    return CLEAN if clean else FINDINGS


def request_of(args: argparse.Namespace, source: Tuple[str, str]) -> snapshot.Request:
    """The export asked for, with every commit named in full."""
    if not (args.clone and args.main) or bool(args.branch) != bool(args.public_branch):
        raise snapshot.ExportRefused("an export names --clone and --main, and --branch only with --as")
    name, folder = source
    main = snapshot.git(folder, "rev-parse", "--verify", f"{args.main}^{{commit}}")
    branch = snapshot.git(folder, "rev-parse", "--verify", f"{args.branch}^{{commit}}") if args.branch else None
    onto, first = (snapshot.git(args.clone, "rev-parse", "--verify", f"{named}^{{commit}}") if named else None
                   for named in (args.onto, args.first_from))
    return snapshot.Request(name, folder, main, branch, args.clone, args.public_branch or "", onto, first)


def run_export(args: argparse.Namespace) -> int:
    location = Path(args.policy)
    policy = policy_file.load(location)
    pairs = named(args.repo, policy_file.section(policy, "repos", ()))
    if len(pairs) != 1:
        raise snapshot.ExportRefused("an export names exactly one --repo")
    request = request_of(args, pairs[0])
    if not request.public_branch:
        request = dataclasses.replace(request, public_branch=str(snapshot.settings(policy)["public_main"]))
    done = snapshot.export(request, policy, location.read_bytes(), publish=args.push)
    print(json.dumps(done, indent=1))
    return CLEAN


def main(argv: Optional[List[str]] = None) -> int:
    args = arguments(argv)
    try:
        return run_audit(args) if args.audit_only else run_export(args)
    except (policy_file.PolicyError, snapshot.ExportRefused, OSError, LookupError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return REFUSED


if __name__ == "__main__":
    sys.exit(main())

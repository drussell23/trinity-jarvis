"""One tree put through the content gates: what would leave, and what stops it."""
from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field
from typing import Any, Collection, Dict, List, Optional

from scripts.public_export import allowlist, blobs, pii, policy as policy_file, secret_scan, tree, workflows
from scripts.public_export.findings import Finding


@dataclass
class Report:
    """What an audit of one tree saw. Counts and paths, never content."""

    name: str
    commit: str
    entries: int = 0
    kinds: Dict[str, int] = field(default_factory=dict)
    dropped: Dict[str, int] = field(default_factory=dict)       #: files left behind, by the rule that left them
    binaries: List[str] = field(default_factory=list)           #: shipped unread: for a person to look at
    kept: List[tree.Entry] = field(default_factory=list)        #: what the snapshot would hold
    left_paths: List[str] = field(default_factory=list)         #: every path left behind, by any rule
    findings: List[Finding] = field(default_factory=list)
    allowed: int = 0                                            #: findings a reviewed allowlist entry covers
    stale_allowances: int = 0                                   #: allowlist entries this tree no longer needs

    @property
    def clean(self) -> bool:
        return not self.findings


class Gates:
    """Every content gate, made once from one policy."""

    def __init__(self, policy: Dict[str, Any], name: str) -> None:
        repo = policy_file.section(policy, "repos", (name,))[name]
        self.drop = [str(glob) for glob in policy_file.section(policy, "export", ("drop",))["drop"]]
        self.drop += [str(glob) for glob in (repo.get("drop") or [])]
        #: binaries the repository tracks on purpose (tracking.accepted): left behind, never shipped
        self.kept_private = dict(policy_file.section(policy, "tracking", ("accepted",))["accepted"] or {})
        self.allowed = allowlist.declared(policy)
        self.blobs = blobs.Gate(policy)
        self.secrets = secret_scan.Gate(policy)
        self.pii = pii.Gate(policy)
        self.workflows = workflows.Gate(policy)

    def left_behind(self, path: str) -> str:
        """The rule that keeps *path* out of the snapshot, or ``""``."""
        if self.workflows.stripped(path):
            return "workflow not named by the policy"
        return next((f"export.drop {glob}" for glob in self.drop if fnmatch.fnmatchcase(path, glob)), "")

    def text(self, path: str, text: str) -> List[Finding]:
        """Every finding in one text file, each with its line's fingerprint."""
        found = self.secrets.scan(path, text) + self.pii.scan(path, text)
        found += self.workflows.lint(path, text) \
            if path.startswith(self.workflows.folder) or self.workflows.is_action(path) else []
        return allowlist.stamped(found, text)


def audit(name: str, repo: str, ref: str, gates: Gates, paths: Optional[Collection[str]] = None) -> Report:
    """The tree at *ref* of *repo*, judged file by file; only *paths* of it when given."""
    report = Report(name, tree.commit_of(repo, ref))
    kept = []
    for entry in tree.at_commit(repo, ref):
        if paths is not None and entry.path not in paths:
            continue
        report.entries += 1
        rule = gates.left_behind(entry.path)
        if rule:
            report.dropped[rule] = report.dropped.get(rule, 0) + 1
            report.left_paths.append(entry.path)
        else:
            kept.append(entry)
    for entry, size, data in blobs.read(repo, kept, gates.blobs.max_bytes):
        kind, finding = gates.blobs.judge(entry, size, data)
        if finding and gates.kept_private.get(entry.path) == finding.rule:
            report.dropped["tracking.accepted"] = report.dropped.get("tracking.accepted", 0) + 1
            report.left_paths.append(entry.path)
            continue
        report.kept.append(entry)
        report.kinds[kind] = report.kinds.get(kind, 0) + 1
        report.findings += [allowlist.whole_file(finding, entry.blob)] if finding else []
        if kind == blobs.TEXT:
            report.findings += gates.text(entry.path, data.decode("utf-8"))
        elif not finding and kind != "link":
            report.binaries.append(entry.path)
    return settle(report, gates.allowed)


def settle(report: Report, allowed: Dict[str, str]) -> Report:
    """*report* with the reviewed findings set aside and counted."""
    standing, used = allowlist.split(report.findings, allowed)
    report.allowed = len(report.findings) - len(standing)
    report.stale_allowances = len(set(allowed) - used)
    report.findings = standing
    return report

"""An audit said in words and as data. Rules, paths and counts; no content."""
from __future__ import annotations

import collections
from typing import Any, Dict, List

from scripts.public_export.audit import Report
from scripts.public_export.findings import Finding


def grouped(findings: List[Finding]) -> Dict[str, List[Finding]]:
    """Findings by ``gate/rule``, most numerous first."""
    groups: Dict[str, List[Finding]] = collections.defaultdict(list)
    for finding in findings:
        groups[f"{finding.gate}/{finding.rule}"].append(finding)
    return dict(sorted(groups.items(), key=lambda group: (-len(group[1]), group[0])))


def as_data(report: Report, target: List[Finding]) -> Dict[str, Any]:
    return {"name": report.name, "commit": report.commit, "entries": report.entries, "kinds": report.kinds,
            "dropped": report.dropped, "binaries": sorted(report.binaries), "clean": report.clean,
            "allowed": report.allowed, "stale_allowances": report.stale_allowances,
            "personal_names": report.personal_names,
            "findings": [finding.__dict__ for finding in report.findings],
            "target": [finding.__dict__ for finding in target]}


def _group_lines(rule: str, found: List[Finding], show: int) -> List[str]:
    files = collections.Counter(finding.path for finding in found)
    lines = [f"  {rule}: {len(found)} in {len(files)} file(s)"]
    lines += [f"    {path} ({count})" for path, count in files.most_common(show)]
    return lines + ([f"    ... and {len(files) - show} more file(s)"] if len(files) > show else [])


def as_text(report: Report, target: List[Finding], show: int) -> str:
    """One repository's audit, for a person."""
    lines = [f"== {report.name} at {report.commit[:10]}: {'CLEAN' if report.clean else f'{len(report.findings)} FINDING(S)'}",
             f"  files: {report.entries}; left behind: {sum(report.dropped.values())}; kinds kept: "
             + ", ".join(f"{kind} {count}" for kind, count in sorted(report.kinds.items()))]
    lines += [f"  left behind by {rule}: {count}" for rule, count in sorted(report.dropped.items())]
    lines.append(f"  binary files that would ship unread: {len(report.binaries)}")
    lines.append(f"  allowed by a reviewed line: {report.allowed}; allowlist entries no longer needed: {report.stale_allowances}")
    if not report.personal_names:
        lines.append("  the operator's own names were NOT looked for: the personal pattern file is not there")
    for rule, found in grouped(report.findings).items():
        lines += _group_lines(rule, found, show)
    lines += [f"  target: {finding.rule}" + (f" ({finding.note})" if finding.note else "") for finding in target]
    return "\n".join(lines)

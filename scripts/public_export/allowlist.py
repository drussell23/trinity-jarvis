"""Findings a person reviewed and allowed, each by the exact line it stands on.

An entry is ``sha256:`` and ``sha256(gate/rule, path, the line with its
whitespace collapsed)`` in hex: the hash says which line was reviewed without
the policy holding the line, and its label says it is a hash -- so the gate,
reading the policy itself, sees a digest and not a random run. The
same line moved within its file stays allowed; the line changed in any other way
(a real key pasted beside a test's fake one) is a new finding. Never a path or a
rule on its own: an allowance is for one reviewed line, not for whatever comes
to stand in a file later.
"""
from __future__ import annotations

import dataclasses
import hashlib
from typing import Any, Dict, List, Sequence, Set, Tuple

from scripts.public_export import policy as policy_file
from scripts.public_export.findings import Finding

SECTION = "allowed_findings"
DIGEST_LENGTH = 64
SCHEME = "sha256:"


def fingerprint(finding: Finding, line_text: str) -> str:
    """The hash that names *finding* on the line it stands on."""
    normalized = " ".join(line_text.split())
    named = f"{finding.gate}/{finding.rule}\n{finding.path}\n{normalized}"
    return SCHEME + hashlib.sha256(named.encode("utf-8", "surrogateescape")).hexdigest()


def line_of(text: str, line: int) -> str:
    """Line *line* (1-based) of *text*; ``""`` for a finding about the whole file."""
    lines = text.splitlines()
    return lines[line - 1] if 0 < line <= len(lines) else ""


def stamped(findings: Sequence[Finding], text: str) -> List[Finding]:
    """*findings* in one file's *text*, each carrying its fingerprint."""
    return [dataclasses.replace(f, digest=fingerprint(f, line_of(text, f.line))) for f in findings]


def whole_file(finding: Finding, blob: str) -> Finding:
    """*finding* about a whole file, fingerprinted by the file's exact content
    (its git blob id): the allowance ends the moment the file changes."""
    return dataclasses.replace(finding, digest=fingerprint(finding, blob))


def is_fingerprint(key: str) -> bool:
    """``sha256:`` and 64 lowercase hex characters."""
    digest = key[len(SCHEME):] if key.startswith(SCHEME) else ""
    return len(digest) == DIGEST_LENGTH and all(c in "0123456789abcdef" for c in digest)


def declared(policy: Dict[str, Any]) -> Dict[str, str]:
    """The policy's allowed fingerprints, each with the reason a person gave."""
    entries = policy.get(SECTION) or {}
    if not isinstance(entries, dict):
        raise policy_file.PolicyError(f"{SECTION} maps a fingerprint to the reason it was allowed")
    bad = [key for key, why in entries.items() if not is_fingerprint(str(key)) or not str(why).strip()]
    if bad:
        raise policy_file.PolicyError(f"{SECTION}: {len(bad)} entr(ies) are not a sha256 with a reason")
    return {str(key): str(why) for key, why in entries.items()}


def split(findings: Sequence[Finding], allowed: Dict[str, str]) -> Tuple[List[Finding], Set[str]]:
    """The findings still standing, and the allowed fingerprints this tree used."""
    used = {f.digest for f in findings if f.digest in allowed}
    return [f for f in findings if f.digest not in allowed], used


def proposal(findings: Sequence[Finding]) -> str:
    """YAML entries for *findings*, for a person to review before any is added.
    Each names the rule and the place, never the text."""
    rows = sorted({(f.digest, f"{f.gate}/{f.rule} {f.path}:{f.line}") for f in findings if f.digest})
    return "".join(f'  "{digest}": "REVIEW {where}"\n' for digest, where in rows)

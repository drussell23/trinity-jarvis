"""Gate 3: a person's machine and mailbox in text.

A home folder that names its user, an address at a personal mail provider, and
the operator's own names. The first two patterns are the policy's; the names are
read from a file kept out of every repository (:mod:`personal`). A finding carries
the rule and the line, never the name or the address.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from scripts.public_export import personal as personal_file, policy as policy_file
from scripts.public_export.findings import Finding
from scripts.public_export.secret_scan import Lines, compiled

GATE = "pii"
KEYS = ("patterns", "mail", "personal_mail_domains")


def path_starts(path: str) -> List[str]:
    """A tracked path read from each of its folders as a path's start: a home
    folder committed as folders (``Users/dave/x``, ``docs/Users/dave/x``) shows
    up wherever it begins."""
    parts = path.split("/")
    return ["/" + "/".join(parts[at:]) for at in range(len(parts))]


class Gate:
    """The policy's ``pii`` section, ready to read text."""

    def __init__(self, policy: Dict[str, Any], personal: Optional[personal_file.Personal] = None) -> None:
        declared = policy_file.section(policy, GATE, KEYS)
        if not isinstance(declared["patterns"], dict):
            raise policy_file.PolicyError("pii.patterns maps a rule's name to its pattern")
        self.rules = dict(zip(declared["patterns"], compiled(list(declared["patterns"].values()))))
        #: the operator's names; None reads the file the policy names
        self.personal = personal if personal is not None else personal_file.load(policy)
        clash = set(self.rules) & set(self.personal.rules)
        if clash:
            raise policy_file.PolicyError(f"{self.personal.where} reuses the policy's rule name(s) {sorted(clash)}")
        self.rules.update(self.personal.rules)
        self.mail, = compiled([declared["mail"]])
        if "domain" not in self.mail.groupindex:
            raise policy_file.PolicyError("pii.mail captures `domain`")
        self.mail_domains = {str(domain).lower() for domain in declared["personal_mail_domains"]}

    def _mail(self, path: str, text: str, lines: Lines) -> List[Finding]:
        return [Finding(GATE, "personal_mail", path, lines.at(found.start()))
                for found in self.mail.finditer(text) if found.group("domain").lower() in self.mail_domains]

    def _in_path(self, rule: str, pattern: "re.Pattern[str]", path: str) -> bool:
        """A policy rule starts a path from one of its folders; a name may stand anywhere in it."""
        if rule in self.personal.rules:
            return bool(pattern.search(path))
        return any(pattern.match(start) for start in path_starts(path))

    def scan(self, path: str, text: str) -> List[Finding]:
        """Every finding in one file's text and in its own path, in line order."""
        lines = Lines(text)
        found = [Finding(GATE, rule, path, lines.at(match.start()))
                 for rule, pattern in self.rules.items() for match in pattern.finditer(text)]
        found += [Finding(GATE, rule, path, note="in the path") for rule, pattern in self.rules.items()
                  if self._in_path(rule, pattern, path)]
        return sorted(found + self._mail(path, text, lines), key=lambda finding: (finding.line, finding.rule))

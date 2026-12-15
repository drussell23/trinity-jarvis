"""Gate 5: the public repository itself holds nothing a stranger's run could use.

Asked of GitHub through the ``gh`` client: every count the policy names is
zero (secrets of each kind, environments), and every setting the policy names
has its declared value. An answer that cannot be read is a finding.
"""
from __future__ import annotations

import json
import subprocess
from typing import Any, Callable, Dict, List, Optional

from scripts.public_export import policy as policy_file
from scripts.public_export.findings import Finding

GATE = "target"
KEYS = ("none_of", "settings")
Ask = Callable[[str], Any]


def ask_github(endpoint: str) -> Any:
    """GitHub's answer to one read. Raises when there is none."""
    told = subprocess.run(["gh", "api", endpoint], check=True, capture_output=True, timeout=60)
    return json.loads(told.stdout)


class Gate:
    """The policy's ``target`` section, ready to ask about a repository."""

    def __init__(self, policy: Dict[str, Any], ask: Ask = ask_github) -> None:
        declared = policy_file.section(policy, GATE, KEYS)
        self.none_of = list(declared["none_of"])
        self.settings = list(declared["settings"])
        self.ask = ask

    def _read(self, repo: str, check: Dict[str, Any], field: str) -> Any:
        return self.ask(str(check["endpoint"]).format(repo=repo))[check[field]]

    def _one(self, repo: str, check: Dict[str, Any], field: str, wanted: Any, rule: str) -> Optional[Finding]:
        try:
            found = self._read(repo, check, field)
        except Exception as exc:  # noqa: BLE001 -- fail closed: an unanswered question is not a pass
            return Finding(GATE, "unanswered", repo, note=f"{check.get('name')}: {type(exc).__name__}")
        return None if found == wanted else Finding(GATE, rule, repo, note=f"{check['name']} is {found!r}")

    def check(self, repo: Optional[str]) -> List[Finding]:
        """What stands between *repo* and a push. No repository named: that."""
        if not repo:
            return [Finding(GATE, "no_target_declared", "")]
        found = [self._one(repo, check, "count", 0, "not_zero") for check in self.none_of]
        found += [self._one(repo, check, "field", check.get("equals"), "setting_not_as_declared") for check in self.settings]
        return [finding for finding in found if finding]

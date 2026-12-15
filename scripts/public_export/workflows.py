"""Gate 4: which workflows leave, and what one may do.

Only a workflow the policy names by its exact path is exported; every other
file in the workflows folder is stripped. A named workflow is read as data and
held to the policy: its triggers, its permissions, where it runs, every action
pinned to a commit, and no text the policy forbids (a secret's name, above all).
"""
from __future__ import annotations

import fnmatch
from typing import Any, Dict, Iterator, List

from backend.core import policy_file as yaml_file
from scripts.public_export import policy as policy_file
from scripts.public_export.findings import Finding
from scripts.public_export.secret_scan import Lines, compiled

GATE = "workflows"
KEYS = ("folder", "allowed", "actions", "triggers", "permissions", "job_permissions", "runners",
        "runner_expressions", "action_pin", "local_action", "forbidden")
TRIGGER_KEYS = ("on", True)          #: YAML 1.1 reads a bare ``on`` as the boolean


def triggers(workflow: Dict[Any, Any]) -> List[str]:
    """The events a workflow runs on, however it writes them."""
    declared = next((workflow[key] for key in TRIGGER_KEYS if key in workflow), None)
    if isinstance(declared, str):
        return [declared]
    return [str(event) for event in declared] if isinstance(declared, (list, dict)) else []


def uses(workflow: Dict[Any, Any]) -> Iterator[str]:
    """Every action or reusable workflow a workflow calls."""
    for job in (workflow.get("jobs") or {}).values():
        if isinstance(job, dict) and "uses" in job:
            yield str(job["uses"])
        for step in (job.get("steps") or []) if isinstance(job, dict) else []:
            if isinstance(step, dict) and "uses" in step:
                yield str(step["uses"])


def action_uses(action: Dict[Any, Any]) -> Iterator[str]:
    """Every action a composite action's own steps call."""
    runs = action.get("runs") if isinstance(action.get("runs"), dict) else {}
    for step in runs.get("steps") or []:
        if isinstance(step, dict) and "uses" in step:
            yield str(step["uses"])


def read(text: str) -> Any:
    """The YAML document, or the exception's type name when it cannot be read."""
    try:
        return yaml_file.parse_strict(text)
    except Exception as exc:  # noqa: BLE001 -- fail closed: an unread file is reported
        return type(exc).__name__


class Gate:
    """The policy's ``workflows`` section, ready to judge files."""

    def __init__(self, policy: Dict[str, Any]) -> None:
        declared = policy_file.section(policy, GATE, KEYS)
        self.folder = str(declared["folder"])
        self.allowed = {str(path) for path in declared["allowed"]}
        self.actions = [str(glob) for glob in declared["actions"]]
        self.triggers = {str(event) for event in declared["triggers"]}
        self.permissions = dict(declared["permissions"])
        self.job_permissions = dict(declared["job_permissions"])
        self.runners = {str(runner) for runner in declared["runners"]}
        self.runner_expressions = compiled(list(declared["runner_expressions"]))
        self.pin, self.local = compiled([declared["action_pin"], declared["local_action"]])
        self.forbidden = dict(zip(declared["forbidden"], compiled(list(declared["forbidden"].values()))))

    def stripped(self, path: str) -> bool:
        """Whether *path* is a workflow file the export leaves behind."""
        return path.startswith(self.folder) and path not in self.allowed

    def is_action(self, path: str) -> bool:
        """Whether *path* is a local action a workflow may call (``workflows.actions``)."""
        return any(fnmatch.fnmatchcase(path, glob) for glob in self.actions)

    def local_actions(self, text: str) -> List[str]:
        """The folders of the local actions a workflow calls (``uses: ./folder``)."""
        workflow = read(text)
        return sorted({used[2:].rstrip("/") for used in (uses(workflow) if isinstance(workflow, dict) else [])
                       if self.local.search(used)})

    def _unpinned(self, path: str, called: Iterator[str]) -> List[Finding]:
        return [Finding(GATE, "action_not_pinned", path, note=used.split("@")[0])
                for used in called if not (self.pin.search(used) or self.local.search(used))]

    def runs_where_allowed(self, runs_on: Any) -> bool:
        """A runner the policy names, or an expression it names (its value is chosen at run
        time; the target gate's self_hosted_runners check keeps that GitHub-hosted)."""
        return isinstance(runs_on, str) and (runs_on in self.runners or any(
            pattern.fullmatch(runs_on.strip()) for pattern in self.runner_expressions))

    def _jobs(self, path: str, workflow: Dict[Any, Any]) -> List[Finding]:
        found = []
        for name, job in (workflow.get("jobs") or {}).items():
            job = job if isinstance(job, dict) else {}
            wider = {k: v for k, v in (job.get("permissions") or {}).items() if v != "none" and self.job_permissions.get(k) != v} \
                if isinstance(job.get("permissions", {}), dict) else {"all": job["permissions"]}
            if wider:
                found.append(Finding(GATE, "job_widens_permissions", path, note=f"job {name}"))
            runs_on = job.get("runs-on")
            if "uses" not in job and not self.runs_where_allowed(runs_on):
                found.append(Finding(GATE, "runner_not_allowed", path, note=f"job {name}"))
        return found

    def _shape(self, path: str, workflow: Dict[Any, Any]) -> List[Finding]:
        found = [Finding(GATE, "trigger_not_allowed", path, note=event)
                 for event in triggers(workflow) if event not in self.triggers]
        if not triggers(workflow):
            found.append(Finding(GATE, "no_trigger_read", path))
        if workflow.get("permissions") != self.permissions:
            found.append(Finding(GATE, "permissions_not_as_declared", path))
        return found + self._unpinned(path, uses(workflow)) + self._jobs(path, workflow)

    def lint(self, path: str, text: str) -> List[Finding]:
        """What is wrong with one exported workflow or local action. One that
        cannot be read as a mapping is a finding, not a pass. A local action is
        held to the same forbidden text and pins; it has no triggers or jobs."""
        lines = Lines(text)
        found = [Finding(GATE, rule, path, lines.at(match.start()))
                 for rule, pattern in self.forbidden.items() for match in pattern.finditer(text)]
        document = read(text)
        if not isinstance(document, dict):
            return found + [Finding(GATE, "unreadable", path, note=document if isinstance(document, str) else "not a mapping")]
        if self.is_action(path):
            return found + self._unpinned(path, action_uses(document))
        return found + self._shape(path, document)

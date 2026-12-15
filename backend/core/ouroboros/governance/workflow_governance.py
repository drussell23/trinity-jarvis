"""workflow_governance -- every GitHub workflow meets the policy's security and anti-storm rules; old debt only shrinks.

WHY
---
The private repository's audit (2026-12-12) found workflows that could hurt
it or flood it: one triggered by ``pull_request_target`` with a write token;
203 actions referenced by a movable tag; 13 files with no ``permissions``; a
repository secret kept alive for five bots that never ran; two jobs that
looped past 40,000 runs; a schedule that queued for 24 hours 3,113 times on
a self-hosted runner nobody had registered. Each is a property of a file, so
each is checked where the file is changed, not found by an audit later.

THE RULES (``ci.workflow_governance`` in the policy; nothing here is a value)
-------------------------------------------------------------------------------
* ``forbidden_trigger``  a trigger the policy forbids (``pull_request_target``);
* ``top_permissions``    the file's ``permissions`` missing, or wider than the
                         policy's allowed forms (write scopes go on the job);
* ``unpinned_action``    an action or reusable workflow not pinned to a full
                         commit (a local path is the repository's own);
* ``stray_file``         a copy left beside the workflows (``.bak`` and kin);
* ``retired_secret``     a secret the policy retired, read by a workflow;
* ``model_id``           a model named in a workflow: the policy's model
                         catalogue (``paid_model_prices``) is the one place;
* ``self_hosted``        a job on a self-hosted runner the policy does not register;
* ``job_timeout``        a job with no ``timeout-minutes``, or one over the ceiling;
* ``concurrency``        a workflow started by pushes, PRs or a schedule with
                         no ``concurrency`` group;
* ``cron_floor``         a schedule more frequent than the floor;
* ``bot_guard``          a job that can write, started by an event a bot can
                         cause, without the policy's bot-actor guard.

THE RATCHET
-----------
Files already breaking a rule are listed in ``workflow_governance_baseline.json``
(one entry per file and rule, with the count then). A new break, or a count
that grew, fails; an entry above what the file now has fails as loose until
``--tighten`` lowers it -- the comparison and the tightening are
``function_length``'s own, with a limit of 0.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from backend.core.ouroboros.governance import function_length as _ratchet

SCHEMA = "workflow_governance.1"
BASELINE_NAME = "workflow_governance_baseline.json"
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/:-]*")


@dataclass(frozen=True)
class Rules:
    """The policy's rules (``ci.workflow_governance``)."""
    workflows_dir: str
    workflow_suffixes: Tuple[str, ...]
    stray_suffixes: Tuple[str, ...]
    forbidden_triggers: Tuple[str, ...]
    top_permissions_allowed: Tuple[Any, ...]
    pin_pattern: str
    unpinned_exempt_prefixes: Tuple[str, ...]
    retired_secrets: Tuple[str, ...]
    model_id_prefixes: Tuple[str, ...]
    self_hosted_labels_registered: Tuple[str, ...]
    timeout_minutes_ceiling: int
    concurrency_required_on: Tuple[str, ...]
    cron_min_interval_minutes: int
    bot_events: Tuple[str, ...]
    write_scopes: Tuple[str, ...]
    bot_guard: str


_LISTS = ("workflow_suffixes", "stray_suffixes", "forbidden_triggers", "unpinned_exempt_prefixes",
          "retired_secrets", "self_hosted_labels_registered", "concurrency_required_on", "bot_events",
          "write_scopes")
_TEXTS = ("workflows_dir", "pin_pattern", "bot_guard")
_COUNTS = ("timeout_minutes_ceiling", "cron_min_interval_minutes")


def _field(section: Dict[str, Any], name: str) -> Any:
    """One value of the section, checked for its kind. Raises ``ValueError``."""
    value = section.get(name)
    if name in _LISTS and (not isinstance(value, list) or not all(isinstance(v, str) for v in value)):
        raise ValueError(f"ci.workflow_governance.{name} is not a list of strings in the policy")
    if name in _TEXTS and (not isinstance(value, str) or not value):
        raise ValueError(f"ci.workflow_governance.{name} is not a non-empty string in the policy")
    if name in _COUNTS and (isinstance(value, bool) or not isinstance(value, int) or value < 1):
        raise ValueError(f"ci.workflow_governance.{name} is not a positive whole number in the policy")
    return tuple(value) if isinstance(value, list) else value


def model_id_prefixes(providers: Dict[str, Any]) -> Tuple[str, ...]:
    """What a model's name starts with, per provider of the policy's catalogue:
    the leading part its models share, cut at a separator (a provider with one
    model: that model's whole name)."""
    out = []
    for provider in providers.values():
        names = sorted((provider or {}).get("models") or {})
        if not names:
            continue
        shared = names[0] if len(names) == 1 else _cut(_common(names))
        if shared:
            out.append(shared)
    return tuple(sorted(set(out)))


def _common(names: Sequence[str]) -> str:
    first, last = min(names), max(names)
    n = 0
    while n < min(len(first), len(last)) and first[n] == last[n]:
        n += 1
    return first[:n]


def _cut(prefix: str) -> str:
    """*prefix* up to and including its last separator ('' when it has none)."""
    at = max(prefix.rfind("-"), prefix.rfind("/"))
    return prefix[:at + 1] if at > 0 else ""


def rules() -> Rules:
    """The policy's rules. Raises ``ValueError`` when the policy does not give
    them: a check that cannot read its rules has nothing to enforce, and says so."""
    from backend.core import policy_file
    section = (policy_file.section("ci") or {}).get("workflow_governance")
    if not isinstance(section, dict):
        raise ValueError("ci.workflow_governance is not in the policy")
    allowed = section.get("top_permissions_allowed")
    if not isinstance(allowed, list) or not allowed:
        raise ValueError("ci.workflow_governance.top_permissions_allowed is not a non-empty list in the policy")
    values = {name: _field(section, name) for name in _LISTS + _TEXTS + _COUNTS}
    catalogue = (policy_file.section("paid_model_prices") or {}).get("providers")
    if not isinstance(catalogue, dict) or not catalogue:
        raise ValueError("paid_model_prices.providers (the model catalogue) is not in the policy")
    return Rules(top_permissions_allowed=tuple(allowed), model_id_prefixes=model_id_prefixes(catalogue), **values)


# -- reading one workflow ---------------------------------------------------------------------

def triggers(doc: Dict[Any, Any]) -> Dict[str, Any]:
    """The workflow's ``on``, as a mapping (YAML reads a bare ``on`` as True)."""
    on = doc.get("on", doc.get(True))
    if isinstance(on, str):
        return {on: None}
    if isinstance(on, list):
        return {str(t): None for t in on}
    return {str(k): v for k, v in on.items()} if isinstance(on, dict) else {}


def jobs(doc: Dict[Any, Any]) -> List[Dict[str, Any]]:
    found = doc.get("jobs")
    return [j for j in found.values() if isinstance(j, dict)] if isinstance(found, dict) else []


def _uses(job: Dict[str, Any]) -> Iterable[str]:
    if isinstance(job.get("uses"), str):
        yield job["uses"]
    for step in job.get("steps") or []:
        if isinstance(step, dict) and isinstance(step.get("uses"), str):
            yield step["uses"]


def unpinned(doc: Dict[Any, Any], r: Rules) -> int:
    pin = re.compile(r.pin_pattern)
    refs = [u for job in jobs(doc) for u in _uses(job) if not u.startswith(r.unpinned_exempt_prefixes)]
    return sum(1 for ref in refs if "@" not in ref or not pin.match(ref.rsplit("@", 1)[1]))


def _labels(job: Dict[str, Any]) -> List[str]:
    runs_on = job.get("runs-on")
    if isinstance(runs_on, dict):
        runs_on = runs_on.get("labels")
    if isinstance(runs_on, str):
        return [runs_on.split("#")[0].strip()]
    return [str(x) for x in runs_on] if isinstance(runs_on, list) else []


def self_hosted(doc: Dict[Any, Any], r: Rules) -> int:
    """Jobs on a self-hosted runner with a label the policy does not register."""
    registered = set(r.self_hosted_labels_registered)
    return sum(1 for job in jobs(doc)
               if "self-hosted" in _labels(job) and not set(_labels(job)) <= registered | {"self-hosted"}
               or "self-hosted" in _labels(job) and not registered)


def job_timeout(doc: Dict[Any, Any], r: Rules) -> int:
    """Jobs that run steps without a ``timeout-minutes`` at or under the ceiling
    (a job that calls a reusable workflow has its own jobs' limits)."""
    def bounded(job: Dict[str, Any]) -> bool:
        value = job.get("timeout-minutes")
        return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 < value <= r.timeout_minutes_ceiling
    return sum(1 for job in jobs(doc) if "uses" not in job and not bounded(job))


def concurrency(doc: Dict[Any, Any], r: Rules) -> int:
    started = set(triggers(doc)) & set(r.concurrency_required_on)
    grouped = bool(doc.get("concurrency")) or (bool(jobs(doc)) and all(j.get("concurrency") for j in jobs(doc)))
    return 1 if started and not grouped else 0


def cron_minutes(cron: str) -> int:
    """The shortest gap, in minutes, between two runs of *cron* (its minute and
    hour fields; the others only make it rarer)."""
    fields = cron.split()
    minute, hour = (fields + ["*", "*"])[:2]
    per_hour = _gap(minute, 60)
    if per_hour < 60:
        return per_hour
    return 60 * _gap(hour, 24)


def _gap(field_: str, span: int) -> int:
    """The shortest gap between the values one cron field takes in *span*."""
    values = set()
    for part in field_.split(","):
        base, _, step = part.partition("/")
        lo, _, hi = base.partition("-")
        start = 0 if base in ("*", "") else int(lo)
        end = span - 1 if base in ("*", "") else int(hi or (lo if not step else span - 1))
        values.update(range(start, end + 1, int(step) if step else 1))
    ordered = sorted(values)
    gaps = [b - a for a, b in zip(ordered, ordered[1:])] + [span - ordered[-1] + ordered[0]]
    return min(gaps)


def cron_floor(doc: Dict[Any, Any], r: Rules) -> int:
    schedule = triggers(doc).get("schedule") or []
    crons = [e.get("cron", "") for e in schedule if isinstance(e, dict)]
    return sum(1 for c in crons if cron_minutes(str(c)) < r.cron_min_interval_minutes)


def _writes(perms: Any, r: Rules) -> bool:
    if isinstance(perms, str):
        return perms == "write-all"
    return isinstance(perms, dict) and any(perms.get(scope) == "write" for scope in r.write_scopes)


def bot_guard(doc: Dict[Any, Any], r: Rules) -> int:
    """Jobs that can write, in a workflow a bot's event can start, whose ``if``
    lacks the policy's guard: the shape of a loop."""
    if not set(triggers(doc)) & set(r.bot_events):
        return 0
    top = doc.get("permissions")
    return sum(1 for job in jobs(doc)
               if _writes(job.get("permissions", top), r) and r.bot_guard not in str(job.get("if") or ""))


def top_permissions(doc: Dict[Any, Any], r: Rules) -> int:
    return 0 if "permissions" in doc and doc["permissions"] in r.top_permissions_allowed else 1


def text_counts(text: str, r: Rules) -> Dict[str, int]:
    """What the file's text says, whatever its structure: retired secrets and model names."""
    secrets = sum(len(re.findall(rf"secrets\.{re.escape(name)}\b", text)) for name in r.retired_secrets)
    models = sum(1 for token in _TOKEN.findall(text) for p in r.model_id_prefixes
                 if token.startswith(p) and len(token) > len(p))
    return {"retired_secret": secrets, "model_id": models}


def measure(path: str, text: str, r: Rules) -> Dict[str, int]:
    """Every rule's count for one workflow, keyed ``path::rule`` (only those above 0).
    A file YAML cannot read counts once as ``unreadable``."""
    import yaml
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError:
        doc = None
    if not isinstance(doc, dict):
        return {f"{path}::unreadable": 1}
    counts = {"forbidden_trigger": len(set(triggers(doc)) & set(r.forbidden_triggers)),
              "top_permissions": top_permissions(doc, r), "unpinned_action": unpinned(doc, r),
              "self_hosted": self_hosted(doc, r), "job_timeout": job_timeout(doc, r),
              "concurrency": concurrency(doc, r), "cron_floor": cron_floor(doc, r),
              "bot_guard": bot_guard(doc, r), **text_counts(text, r)}
    return {f"{path}::{rule}": n for rule, n in counts.items() if n}


# -- the repository, the baseline, the check --------------------------------------------------

def measure_repo(root: Path, r: Rules) -> Dict[str, Dict[str, int]]:
    """Each file in the workflows folder (GitHub reads that folder only, not
    below it): a workflow measured, a stray copy counted."""
    out: Dict[str, Dict[str, int]] = {}
    folder = root / r.workflows_dir
    for entry in sorted(folder.iterdir()) if folder.is_dir() else ():
        rel = f"{r.workflows_dir}/{entry.name}"
        if entry.is_file() and entry.name.endswith(r.stray_suffixes):
            out[rel] = {f"{rel}::stray_file": 1}
        elif entry.is_file() and entry.name.endswith(r.workflow_suffixes):
            out[rel] = measure(rel, entry.read_text(encoding="utf-8"), r)
    return out


def baseline_path(root: Path) -> Path:
    return root / _ratchet.HOME / BASELINE_NAME


def load_baseline(path: Path) -> _ratchet.Baseline:
    """Raises when the file is missing or not a baseline: the check fails closed."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema") != SCHEMA or not isinstance(data.get("breaks"), dict):
        raise ValueError(f"{path} is not a {SCHEMA} baseline")
    return _ratchet.Baseline(0, {str(k): int(v) for k, v in data["breaks"].items()})


def save_baseline(base: _ratchet.Baseline, path: Path) -> None:
    payload = {"schema": SCHEMA, "breaks": dict(sorted(base.functions.items()))}
    path.write_text(json.dumps(payload, indent=0) + "\n", encoding="utf-8")


def check(root: Path, r: Rules, base: _ratchet.Baseline) -> _ratchet.Reading:
    """Every workflow against the baseline: new and grown breaks, loose entries
    (one naming a file that is gone included)."""
    reading = _ratchet.Reading(scope="every workflow")
    measured = measure_repo(root, r)
    for path in sorted(set(measured) | {k.split("::", 1)[0] for k in base.functions}):
        _ratchet.judge_file(path, measured.get(path, {}), base, 0, reading)
    reading.scanned = len(measured)
    return reading


def main(argv: Optional[Sequence[str]] = None) -> int:
    """``python -m backend.core.ouroboros.governance.workflow_governance [--tighten | --record]``."""
    parser = argparse.ArgumentParser(description="workflow governance: check the workflows, or move the baseline down")
    parser.add_argument("--tighten", action="store_true", help="lower loose entries to what the files have now")
    parser.add_argument("--record", action="store_true", help="write the first baseline: every break today")
    args = parser.parse_args(argv)
    root, r = Path(_ratchet.__file__).resolve().parents[4], rules()
    path = baseline_path(root)
    if args.record:
        save_baseline(_ratchet.Baseline(0, {k: v for m in measure_repo(root, r).values() for k, v in m.items()}), path)
        return 0
    base = load_baseline(path)
    reading = check(root, r, base)
    if args.tighten and reading.loose:
        _ratchet.tighten(base, reading)
        save_baseline(base, path)
        reading = check(root, r, base)
    print("\n".join(_ratchet.render(reading, 50)))
    return 0 if reading.ok else 1


if __name__ == "__main__":
    sys.exit(main())

"""
promise_sense - what JARVIS says it goes on doing, against what its turns left running: the promise sense.

The runtime keeps a verdict for each settled command's turn
(``backend.core.promise_audit``): whether what JARVIS said promised that it
goes on doing something after the reply, or will do or tell something later
on its own; which actions the turn's steps ran (and which failed); and
whether any of them goes on after the turn -- by the action's own declaration
(``ActionContract.continues``), never a guess. This sense READS that ledger
through its own reader (``promise_audit.records``: counts, action names and
flags -- never a word) and finds what RECURS ACROSS RUNS, on the one engine
(``sense_sensor``):

* **unbacked** -- a promise no step of its turn keeps: keyed by what was
  promised (``ongoing`` / ``later``), the actions the turn ran, and those
  that failed. "Promised to go on, ran only look_at_screen" is one defect
  wherever it recurs; "promised to go on, its watch failed" is another.

A promise whose turn's steps are not known (``backed`` None: no trace, or
one kept before steps were recorded) is evidence of nothing, and so is a
verdict without a run id. Each promise weighs one: the rank is how often
JARVIS said what nothing then did.

What it PROPOSES is nothing, like its sibling senses: a finding is reported
(``/senses``, the log) in every mode; a proposal needs a target and a
declared class of goal, which arrive with the sibling O+V.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from backend.core.ouroboros.governance.intake.sensors.sense_sensor import Sense, SenseCluster, clustered

logger = logging.getLogger("Ouroboros.PromiseSense")

UNBACKED = "unbacked"


def policy() -> Optional[Dict[str, Any]]:
    """``promise_sense``, validated; None when it does not hold (the sense finds nothing, said)."""
    try:
        from backend.core import policy_file
        found = policy_file.section("promise_sense")
        out = {"enabled": bool(found["enabled"]), "poll_interval_s": float(found["poll_interval_s"]),
               "min_sessions": int(found["min_sessions"]), "min_recurrence": int(found["min_recurrence"]),
               "max_proposals": int(found["max_proposals"])}
        if (out["poll_interval_s"] <= 0 or out["min_sessions"] < 1 or out["min_recurrence"] < 1
                or out["max_proposals"] < 1):
            raise ValueError("a positive interval, minimums and cap")
        return out
    except Exception as exc:  # noqa: BLE001
        logger.warning("[PromiseSense] promise_sense is not in the policy (%s): nothing is found", exc)
        return None


def _entries(record: Mapping[str, Any]) -> Iterable[Tuple[Tuple[Any, ...], float, Any]]:
    if record.get("backed") is not False or not str(record.get("session") or ""):
        return
    ran = tuple(sorted(str(a) for a in record.get("acted") or ()))
    failed = tuple(sorted(str(a) for a in record.get("failed") or ()))
    for kind, count in sorted((record.get("promised") or {}).items()):
        if isinstance(count, int) and count > 0:
            yield ((UNBACKED, str(kind), ran, failed), float(count), record.get("turn_id"))


def clusters(records: Sequence[Any], found: Mapping[str, Any]) -> List[SenseCluster]:
    """The promises nothing kept, recurring across runs, most often first."""
    return clustered(records, _entries, min_sessions=found["min_sessions"],
                     min_recurrence=found["min_recurrence"])


_SAID = {"ongoing": "it was still at something after its reply", "later": "it would do or tell something later"}


def describe(cluster: SenseCluster) -> str:
    _, kind, ran, failed = cluster.key
    times = f"{cluster.recurrence} times in {len(cluster.sessions)} runs"
    did = f"the turn ran {', '.join(ran)}" if ran else "the turn ran nothing"
    broke = f" ({', '.join(failed)} failed)" if failed else ""
    return (f"promise: JARVIS said {_SAID.get(kind, kind)}, and {did}{broke} -- nothing that goes on after "
            f"the turn: {times}")


class PromiseSense(Sense):
    """The promise ledger, as the engine's declaration: findings only (module docstring)."""

    name = "promise"
    source = "promise_sense"
    proposes = False

    def policy(self) -> Optional[Dict[str, Any]]:
        return policy()

    def read(self) -> Sequence[Any]:
        from backend.core import promise_audit
        return promise_audit.records()

    def watch(self) -> Sequence[Any]:
        from backend.core import promise_audit
        return (promise_audit.ledger_path(),)

    def clusters(self, records: Sequence[Any], found: Mapping[str, Any]) -> List[SenseCluster]:
        return clusters(records, found)

    def describe(self, cluster: SenseCluster) -> str:
        return describe(cluster)

    def proposal(self, cluster: SenseCluster, found: Mapping[str, Any]) -> Any:
        return None                          # a promise finding is reported, not yet proposed (module docstring)


__all__ = ["PromiseSense", "UNBACKED", "clusters", "describe", "policy"]

"""
hands_sense - what JARVIS's hands show to be systematic (Senses -> O+V, the hands).

The kernel's hands keep a ledger of every operation they close in an app
(``backend.core.hands_ledger``: structure only -- the operation, its outcome,
the control's Accessibility role, the app's bundle identifier, whose display,
how long its effect took to show, and the code that carried it out; never a
word that was said, typed, read or named). This sense reads it in O+V's own
process, woken by the file changing, under ``senses.mode`` like every sense.

It replaces ``CUExecutionSensor`` for the hands: that one was called from
inside the kernel, kept the user's goal text and a contact's name in a
journal read once at boot, and proposed outside ``senses.mode``.

WHAT IS A FINDING
-----------------
A record counts only when it is one the ledger could have written
(``hands_ledger.structural``: its run's name included). What recurs is clustered by
``(defect, app, operation, control role, display)``:

* **failed** / **unverified** / **undone** -- the operation's outcome, each
  weighed by the policy's ``weights`` (a defect it does not name weighs
  nothing: a refusal is the hands' own rule working);
* **menu_trapped** -- it opened a menu instead of doing what it was for;
* **slow** -- its effect showed, but late against the hands' OWN median for
  that operation in that app on that display (never a fixed budget), weighed
  by the seconds over it.

A cluster counts past ``min_sessions`` separate runs and ``min_recurrence``
times (``sense_sensor.clustered``).

WHERE IT IS
-----------
Each record names the code that carried the operation out (``judged_in``).
A cluster proposes against the place its records name most
(``sense_sensor.fix_target``): no place, a file that is not there, or one in
a protected zone is reported and NOT proposed. Every proposal asks a person
to acknowledge it.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from backend.core.ouroboros.governance import sense_baseline
from backend.core.ouroboros.governance.intake.sensors.sense_sensor import (
    PlacedCluster,
    Sense,
    SenseCluster,
    clustered,
    fix_target,
    saturating_score,
    split_place,
)

logger = logging.getLogger("Ouroboros.HandsSense")

MENU_TRAPPED, SLOW = "menu_trapped", "slow"
SOURCE = PRODUCER = "hands_sense"
SECTION = "hands_sense"
#: What a record without an app or a control role is clustered under.
UNKNOWN = "-"

#: The repository this code runs from: a place the ledger names is relative to it.
_REPO = Path(__file__).resolve().parents[6]


def defects() -> Tuple[str, ...]:
    """Every defect the policy may weigh: the ledger's outcomes that are not
    an operation done and seen, and a menu opened instead."""
    from backend.core import hands_ledger
    return tuple(o for o in hands_ledger.outcomes() if o != "done") + (MENU_TRAPPED,)


def policy() -> Optional[Dict[str, Any]]:
    """``hands_sense``, validated; None when it does not hold (the sense finds nothing, said)."""
    try:
        from backend.core import policy_file
        found = policy_file.section(SECTION)
        enabled = found["enabled"]
        if not isinstance(enabled, bool):
            raise ValueError("enabled is true or false")
        out = {"enabled": enabled, "poll_interval_s": float(found["poll_interval_s"]),
               "min_sessions": int(found["min_sessions"]), "min_recurrence": int(found["min_recurrence"]),
               "max_proposals": int(found["max_proposals"]), "slow_factor": float(found["slow_factor"]),
               "slow_excess_s": float(found["slow_excess_s"]),
               "baseline_min_samples": int(found["baseline_min_samples"])}
        if (out["poll_interval_s"] <= 0 or out["min_sessions"] < 1 or out["min_recurrence"] < 1
                or out["max_proposals"] < 1 or out["slow_factor"] <= 1 or out["slow_excess_s"] < 0
                or out["baseline_min_samples"] < 2):
            raise ValueError("positive interval, minimums and cap; slow_factor above 1; a baseline of 2 samples or more")
        declared = found["weights"]
        if not isinstance(declared, Mapping) or not declared:
            raise ValueError("weights names no defect")
        known, weights = defects(), {}
        for name, value in declared.items():
            if name not in known:
                raise ValueError(f"weights names {name!r}, not one of {', '.join(known)}")
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value < float("inf"):
                raise ValueError(f"the weight of {name} is not a number of zero or more")
            weights[str(name)] = float(value)
        out["weights"] = weights
        return out
    except Exception as exc:  # noqa: BLE001
        logger.warning("[HandsSense] %s does not hold (%s: %s): nothing is found", SECTION, type(exc).__name__, exc)
        return None


def counted(records: Sequence[Any]) -> List[Mapping[str, Any]]:
    """The records that count: written by the ledger (its fields, each of
    its vocabulary or shape -- its run's name among them). Anything else is
    no evidence."""
    from backend.core import hands_ledger
    return [r for r in records if hands_ledger.structural(r)]


def _where(record: Mapping[str, Any]) -> Tuple[str, str, str]:
    """The app, the operation and the display a record is of."""
    return str(record["app_bundle_id"] or UNKNOWN), str(record["action_kind"]), str(record["display_scope"])


def baselines(records: Sequence[Mapping[str, Any]],
              min_samples: int) -> Dict[Tuple[str, str, str], sense_baseline.Usual]:
    """What is usual (``sense_baseline``: the median time in ms an
    operation's effect took to show, and its spread) for each operation in
    each app on each display -- only those seen done at least *min_samples*
    times: the hands' own recent history."""
    return sense_baseline.learn(((_where(r), r["settle_ms"]) for r in records
                                 if r["outcome"] == "done" and r["settle_ms"] is not None), min_samples)


def _entries(found: Mapping[str, Any], usual: Mapping[Tuple[str, str, str], sense_baseline.Usual]) -> Any:
    weights, rule = found["weights"], sense_baseline.Rule.of(found)

    def entries(record: Mapping[str, Any]) -> Iterable[Tuple[Tuple[Any, ...], float, Any]]:
        app, action, scope = _where(record)
        role = str(record["ax_role"] or UNKNOWN)
        place = record["judged_in"]
        defect = MENU_TRAPPED if record["menu_trapped"] else record["outcome"]
        if defect != "done":
            yield ((defect, app, action, role, scope), weights.get(defect, 0.0), place)
            return
        excess = None if record["settle_ms"] is None else sense_baseline.excess_s(
            float(record["settle_ms"]), usual.get((app, action, scope)), rule)
        if excess is not None:
            yield ((SLOW, app, action, role, scope), excess, place)
    return entries


def clusters(records: Sequence[Any], found: Mapping[str, Any]) -> List[PlacedCluster]:
    """What recurs in the kept operations, best (heaviest) first."""
    kept = counted(records)
    usual = baselines(kept, found["baseline_min_samples"])
    return clustered(kept, _entries(found, usual), min_sessions=found["min_sessions"],
                     min_recurrence=found["min_recurrence"], make=PlacedCluster)


def _what(cluster: SenseCluster) -> str:
    """The operation a cluster is of, in words made only of its key."""
    _defect, app, action, role, scope = cluster.key
    on = "" if role == UNKNOWN else f" on {role}"
    inside = "an app it could not name" if app == UNKNOWN else app
    from backend.core import hands_ledger
    return f"{action}{on} in {inside} on {'my own display' if scope == hands_ledger.GHOST else 'the screen'}"


#: How each defect is said, after the operation it is of.
_SAID = {
    "failed": "failed",
    "unverified": "showed no effect in the window",
    "undone": "was undone by the hands",
    "refused": "was refused",
    MENU_TRAPPED: "opened a menu instead",
}


def describe(cluster: SenseCluster) -> str:
    times = f"{cluster.recurrence} times in {len(cluster.sessions)} runs"
    defect = cluster.key[0]
    if defect == SLOW:
        return f"hands: {_what(cluster)} slow against its own median, {cluster.weight:.1f} s over it in all: {times}"
    return f"hands: {_what(cluster)} {_SAID.get(defect, defect)}: {times}"


def described(cluster: SenseCluster) -> str:
    """:func:`describe`, and where the code is when the records say."""
    place = getattr(cluster, "place", "")
    return describe(cluster) + (f" (in {place})" if place else "")


#: The class of goal for each defect: what to do about it, in the file that holds it.
_GOALS = {
    "failed": ("The hands keep failing at one operation: {said}. Find why in {function} ({path}) -- the control's "
               "precondition, the way it is addressed, what the app answers -- and fix that cause. Add a "
               "regression test with a stand-in app that reproduces the failure."),
    "unverified": ("The hands do an operation and then see no effect of it: {said}. Find in {function} ({path}) "
                   "whether the evidence looked for is wrong for this kind of control or the operation does "
                   "nothing there, and fix that cause. Add a regression test with a stand-in window."),
    "undone": ("The hands keep undoing their own operation: {said}. Find in {function} ({path}) why what was "
               "written did not hold and had to be taken back, and fix that cause. Add a regression test."),
    "refused": ("The hands keep refusing one operation by their own rule: {said}. Find in {function} ({path}) "
                "whether the rule is asked of an operation it was not meant for, and fix that cause without "
                "weakening the rule. Add a regression test."),
    MENU_TRAPPED: ("An operation of the hands keeps opening a menu instead of doing what it is for: {said}. Find "
                   "in {function} ({path}) which action is sent to this kind of control and send the one that "
                   "does the operation. Add a regression test that would fail if a menu opened again."),
    SLOW: ("An operation of the hands is slow to show its effect against its OWN median: {said}. Find what "
           "{function} ({path}) waits on -- a read repeated too coarsely, evidence that appears elsewhere first "
           "-- and fix that cause. Add a regression test that would fail if it waited on it again."),
}


def goal(cluster: SenseCluster, path: str) -> str:
    """What the proposal asks for (:data:`_GOALS`), from the cluster's structure only."""
    _path, function = split_place(getattr(cluster, "place", ""))
    return _GOALS[cluster.key[0]].format(said=describe(cluster), path=path, function=function or "it")


class HandsSense(Sense):
    """The hands' ledger, as the engine's declaration (module docstring)."""

    name = "hands"
    source = SOURCE

    def policy(self) -> Optional[Dict[str, Any]]:
        return policy()

    def read(self) -> Sequence[Any]:
        from backend.core import hands_ledger
        return hands_ledger.records()

    def watch(self) -> Sequence[Any]:
        from backend.core import hands_ledger
        return (hands_ledger.ledger_path(),)

    def clusters(self, records: Sequence[Any], found: Mapping[str, Any]) -> List[SenseCluster]:
        return clusters(records, found)

    def describe(self, cluster: SenseCluster) -> str:
        return described(cluster)

    def proposal(self, cluster: SenseCluster, found: Mapping[str, Any]) -> Any:
        """The fix, against the file the ledger names (module docstring);
        None -- reported, not proposed -- when there is none it may target."""
        path, why_not = fix_target(cluster, _REPO)
        if not path:
            logger.info("[HandsSense] reported, not proposed (%s): %s", why_not, list(cluster.key))
            return None
        from backend.core.ouroboros.governance.autonomy.proposal_inbox import Proposal
        # Half at the least evidence the policy accepts (its minimum
        # recurrence, one failure or one second each), nearer one with more.
        return Proposal(
            producer=PRODUCER, target_file=path, description=goal(cluster, path),
            rationale=f"{cluster.recurrence} operations in {len(cluster.sessions)} separate runs",
            score=saturating_score(cluster.rank, float(found["min_recurrence"])),
            evidence={"fingerprint": cluster.fingerprint, "source": SOURCE, "kind": cluster.key[0],
                      "key": [str(k) for k in cluster.key], "place": getattr(cluster, "place", ""),
                      "places": dict(getattr(cluster, "places", {}) or {}),
                      "recurrence": cluster.recurrence, "sessions": len(cluster.sessions),
                      "weight": round(cluster.weight, 3)})

    def envelope(self, proposal: Any, repo: str) -> Any:
        from backend.core.ouroboros.governance.intake.intent_envelope import make_envelope
        return make_envelope(source=SOURCE, description=proposal.description, target_files=(proposal.target_file,),
                             repo=repo, confidence=proposal.score, urgency="low",
                             evidence=dict(proposal.evidence), requires_human_ack=True)


__all__ = ["HandsSense", "MENU_TRAPPED", "PRODUCER", "SECTION", "SLOW", "SOURCE", "UNKNOWN", "baselines", "clusters",
           "counted", "defects", "describe", "described", "goal", "policy"]

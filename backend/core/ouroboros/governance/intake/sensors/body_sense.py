"""
body_sense - what the turn trace shows to be systematic: the body's sense (Senses -> O+V, step 4).

JARVIS already keeps where each spoken turn's time went (``core.turn_trace``:
one record per turn, written by the trace's own writer). This sense READS
those records through the trace's own reader (``turn_trace.records``:
structure only -- stage names, times, statuses, what was late and where the
turn was parked; never the words, the speech figures or a stage's
attributes; only what was appended since its last pass is read from disk,
``core.ledger_cursor``) and finds what RECURS ACROSS RUNS, on the one engine
(``sense_sensor``):

* **unnamed** -- a stretch of a turn no stage accounts for (the trace's own
  ``unattributed``), keyed by where it sits: inside which stage, after and
  before which;
* **failed** -- a stage that ended in an error or a timeout, keyed by the
  stage and how it ended;
* **late** -- a milestone past its deadline (the trace's watchdog), keyed by
  the milestone and the function the turn was parked in (its line number is
  left out: an edit moves it);
* **slow** -- a stage that took the policy's ``slow_factor`` times its OWN
  median over the records read, and at least ``slow_excess_s`` more -- a
  rolling baseline from the system's own history, never a fixed budget; a
  stage seen fewer than ``baseline_min_samples`` times has no baseline.
  Only a stage with NOTHING INSIDE IT: one that holds others is a heading
  (``turn_trace.unattributed``'s rule), as long as what the user asked for
  -- on the real trace the whole-turn heading was the top "slow" finding.

A record without a run id (kept before runs were named) is evidence of no
particular run, and counts for nothing.

Each finding's weight is seconds lost (or one per failure or late
milestone), so the rank is the time a defect costs.

WHERE IT IS (North Star Wave 3)
-------------------------------
A proposal needs the file to change, and the trace says it: each stage
records the code that OPENED it (``turn_trace.opened_in``: ``path in
function``, as the running code says it -- for a stage named at run time as
for a literal), and a late milestone records where the turn was parked. A
cluster keeps every place its records name (:class:`BodyCluster`) and
proposes against the one named most:

* **slow** / **failed** -- the stage's own opener;
* **unnamed** -- the opener of the stage the stretch sits inside (the time
  is that code's, between the stages it opens); a stretch of the turn itself
  has no one owner and is reported only;
* **late** -- the function the turn was parked in.

A cluster with no place (records kept before stages named their opener),
a place outside the repository, a file that is not there, or a file in a
protected zone (``protected_zones``: refused here and again at the gates)
is reported and NOT proposed. Every proposal asks a person to acknowledge
it: a fix to production code is never promoted by the engine itself.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import logging
import re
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

logger = logging.getLogger("Ouroboros.BodySense")

UNNAMED, FAILED, LATE, SLOW, STALLED = "unnamed", "failed", "late", "slow", "stalled"
SOURCE = PRODUCER = "body_sense"

#: The repository this code runs from: a place the trace names is relative to it.
_REPO = Path(__file__).resolve().parents[6]


#: A body finding, with every place its records name (the engine's own: a sense that
#: names the code its findings are in shares it).
BodyCluster = PlacedCluster


#: ``path:line in function`` (``turn_trace.parked_at``) -> its line number.
_LINE = re.compile(r":\d+(?= in )")


def policy() -> Optional[Dict[str, Any]]:
    """``body_sense``, validated; None when it does not hold (the sense finds nothing, said)."""
    try:
        from backend.core import policy_file
        found = policy_file.section("body_sense")
        out = {"enabled": bool(found["enabled"]), "poll_interval_s": float(found["poll_interval_s"]),
               "min_sessions": int(found["min_sessions"]), "min_recurrence": int(found["min_recurrence"]),
               "max_proposals": int(found["max_proposals"]), "slow_factor": float(found["slow_factor"]),
               "slow_excess_s": float(found["slow_excess_s"]),
               "baseline_min_samples": int(found["baseline_min_samples"])}
        if (out["poll_interval_s"] <= 0 or out["min_sessions"] < 1 or out["min_recurrence"] < 1
                or out["max_proposals"] < 1 or out["slow_factor"] <= 1 or out["slow_excess_s"] < 0
                or out["baseline_min_samples"] < 2):
            raise ValueError("positive interval, minimums and cap; slow_factor above 1; a baseline of 2 samples or more")
        return out
    except Exception as exc:  # noqa: BLE001
        logger.warning("[BodySense] body_sense is not in the policy (%s): nothing is found", exc)
        return None


def leaves(record: Mapping[str, Any]) -> List[Mapping[str, Any]]:
    """The stages of *record* KNOWN to have no stage opened under them: a
    stage kept without its id (before parents were recorded) may hold
    others, and is not taken for a leaf."""
    spans = [s for s in record.get("spans") or () if isinstance(s, Mapping)]
    holders = {s.get("parent") for s in spans if s.get("parent")}
    return [s for s in spans if s.get("id") and s.get("id") not in holders]


def _durations(records: Sequence[Any]) -> Iterable[Tuple[str, Any]]:
    """Each leaf stage's duration (ms) in *records*, by the stage's name."""
    for record in records:
        if isinstance(record, Mapping):
            for span in leaves(record):
                if "name" in span and "ms" in span:
                    yield str(span["name"]), span["ms"]


def baselines(records: Sequence[Any], min_samples: int) -> Dict[str, sense_baseline.Usual]:
    """What is usual for each leaf stage over *records* (``sense_baseline``:
    its median duration in ms, and spread) -- only stages seen at least
    *min_samples* times: the system's own recent history."""
    return sense_baseline.learn(_durations(records), min_samples)


def where_parked(parked: Any) -> str:
    """Where a turn was parked, without its line number."""
    return _LINE.sub("", str(parked or "-"))


def _stall(record: Mapping[str, Any]) -> Iterable[Tuple[Tuple[Any, ...], float, Any]]:
    """A kept loop stall (``core.stall_ledger``): seconds the loop was gone,
    keyed by where -- the loop thread's code, or the code that asked for a
    child whose creation held it -- by why, and by the program for a spawn.
    One whose place is not known is evidence of no particular code and
    counts for nothing."""
    from backend.core import stall_ledger
    if stall_ledger.structural(record) and record["stalled_in"]:
        yield ((STALLED, record["stalled_in"], record["cause"], record["program"] or ""), float(record["lag_s"]),
               record["stalled_in"])


def _entries(found: Mapping[str, Any], usual: Mapping[str, sense_baseline.Usual]) -> Any:
    rule = sense_baseline.Rule.of(found)

    def entries(record: Mapping[str, Any]) -> Iterable[Tuple[Tuple[Any, ...], float, Any]]:
        if not record.get("session"):
            return
        if "lag_s" in record:                                   # a loop stall, not a turn
            yield from _stall(record)
            return
        leaf_ids = {id(s) for s in leaves(record)}
        opener = {str(s.get("name")): str(s.get("opened_in") or "") for s in record.get("spans") or ()
                  if isinstance(s, Mapping) and s.get("opened_in")}
        for gap in record.get("unattributed") or ():
            try:
                yield ((UNNAMED, str(gap["in"]), str(gap["after"]), str(gap["before"])), float(gap["ms"]) / 1000.0,
                       opener.get(str(gap["in"])) or None)
            except (KeyError, TypeError, ValueError):
                continue
        for span in record.get("spans") or ():
            if not isinstance(span, Mapping):
                continue
            try:
                name, ms, status = str(span["name"]), float(span["ms"]), str(span.get("status") or "ok")
            except (KeyError, TypeError, ValueError):
                continue
            owner = str(span.get("opened_in") or "") or None
            if status not in ("ok", "unset"):
                yield ((FAILED, name, status), 1.0, owner)
            excess = sense_baseline.excess_s(ms, usual.get(name) if id(span) in leaf_ids else None, rule)
            if excess is not None:
                yield ((SLOW, name), excess, owner)
        for late in record.get("late") or ():
            if not isinstance(late, Mapping):
                continue
            parked = where_parked(late.get("parked_at"))
            for milestone in late.get("late") or ():
                yield ((LATE, str(milestone), parked), 1.0, parked if " in " in parked else None)
    return entries


def clusters(records: Sequence[Any], found: Mapping[str, Any]) -> List[BodyCluster]:
    """What recurs in the kept turns, best (most seconds lost) first."""
    usual = baselines(records, found["baseline_min_samples"])
    return clustered(records, _entries(found, usual), min_sessions=found["min_sessions"],
                     min_recurrence=found["min_recurrence"], make=BodyCluster)


def describe(cluster: SenseCluster) -> str:
    kind = cluster.key[0]
    times = f"{cluster.recurrence} times in {len(cluster.sessions)} runs"
    if kind == UNNAMED:
        _, inside, after, before = cluster.key
        return (f"body: {cluster.weight:.1f} s of {inside} with no name, after {after}, before {before}: {times}")
    if kind == FAILED:
        return f"body: stage {cluster.key[1]} ended in {cluster.key[2]}: {times}"
    if kind == LATE:
        return f"body: {cluster.key[1]} late, the turn parked at {cluster.key[2]}: {times}"
    if kind == STALLED:
        from backend.core import stall_ledger
        if cluster.key[2] == stall_ledger.SPAWN:
            return f"body: starting {cluster.key[3] or 'a child'} kept the event loop waiting, {cluster.weight:.1f} s in all: {times}"
        return f"body: the event loop blocked, {cluster.weight:.1f} s in all: {times}"
    return f"body: stage {cluster.key[1]} slow against its own median, {cluster.weight:.1f} s over it in all: {times}"


def described(cluster: SenseCluster) -> str:
    """:func:`describe`, and where the code is when the records say."""
    place = getattr(cluster, "place", "")
    return describe(cluster) + (f" (in {place})" if place else "")


def target(cluster: SenseCluster, *, repo: Path = _REPO) -> Tuple[str, str]:
    """``(repo-relative file, "")`` a proposal may target, or ``("", why not)`` (``sense_sensor.fix_target``)."""
    return fix_target(cluster, repo)


#: The class of goal for each kind of finding: what to do about it, in the file that holds it.
_GOALS = {
    SLOW: ("Turn stage {stage} is slow against its OWN median: {said}. Find what holds it in {function} "
           "({path}) -- blocking work on the event loop, an awaited write that could be backgrounded, a lock, "
           "a cold start -- and fix that cause. Add a regression test that would fail if the stage went back "
           "to waiting on it."),
    FAILED: ("Turn stage {stage} keeps ending in {status}: {said}. Find why in {function} ({path}) and fix the "
             "cause, so it ends well or fails as the turn needs it to. Add a regression test that reproduces "
             "the {status}."),
    LATE: ("Turn milestone {stage} keeps arriving late, with the turn parked in {function} ({path}): {said}. "
           "Find what that function waits on and remove the wait from the turn's path. Add a regression test "
           "that would fail if the milestone waited on it again."),
    "spawned": ("Starting the child process {program} from {function} ({path}) keeps the event loop waiting: "
                "{said}. Find why its creation holds the loop -- forked from the loop thread, a large process "
                "forked while swapped, a synchronous wait on it -- and start it off the loop (spawn_seam, "
                "bounded_subprocess.run_bounded_async) or avoid starting it at all. Add a regression test that "
                "fails if the loop waits on its creation again."),
    STALLED: ("The event loop is blocked in {function} ({path}): {said}. Code there runs synchronously on the "
              "loop thread -- file or disk I/O, an import, a subprocess or a lock wait, CPU work -- and nothing "
              "else in JARVIS can run meanwhile. Find what it does that blocks, move that off the loop "
              "(asyncio.to_thread, async_offload) or make it non-blocking, and add a regression test that fails "
              "if it runs on the loop thread again."),
    UNNAMED: ("Time inside turn stage {stage} goes to code no stage names (after {after}, before {before}): "
              "{said}. Name that work in {function} ({path}) as a stage (turn_trace.span) so it is measured, "
              "and fix it if it does not belong on the turn's path. Add a test that pins the new stage."),
}


def goal(cluster: SenseCluster, path: str) -> str:
    """What the proposal asks for (:data:`_GOALS`), from the cluster's structure only."""
    kind = cluster.key[0]
    _path, function = split_place(getattr(cluster, "place", ""))
    fields = {"stage": cluster.key[1], "said": describe(cluster), "path": path, "function": function or "it",
              "status": cluster.key[2] if kind == FAILED else "",
              "after": cluster.key[2] if kind == UNNAMED else "", "before": cluster.key[3] if kind == UNNAMED else "",
              "program": cluster.key[3] if kind == STALLED else ""}
    if kind == STALLED:
        from backend.core import stall_ledger
        if cluster.key[2] == stall_ledger.SPAWN:
            return _GOALS["spawned"].format(**fields)
    return _GOALS[kind].format(**fields)


class BodySense(Sense):
    """The turn trace, as the engine's declaration (module docstring)."""

    name = "body"
    source = "body_sense"

    def __init__(self) -> None:
        #: The kept turns as this sense last read them (``turn_trace.kept_turns``,
        #: made at the first read, off the loop): a pass reads only what was
        #: appended to the trace since the one before. A slow stage is judged
        #: against its median over ALL the kept turns, so every one is needed on
        #: every pass: they are held here, in memory, and are never more than the
        #: trace's ring holds (its two files).
        self._turns: Any = None

    def policy(self) -> Optional[Dict[str, Any]]:
        return policy()

    def read(self) -> Sequence[Any]:
        """The turn trace's records and the loop stalls kept beside them (a
        ledger written whole, read again only when its file is another)."""
        from backend.core import stall_ledger, turn_trace
        if self._turns is None:
            self._turns = turn_trace.kept_turns()
        return [*turn_trace.records(kept=self._turns), *stall_ledger.records()]

    def watch(self) -> Sequence[Any]:
        from backend.core import stall_ledger, turn_trace
        return (turn_trace.trace_path(), stall_ledger.ledger_path())

    def clusters(self, records: Sequence[Any], found: Mapping[str, Any]) -> List[SenseCluster]:
        return clusters(records, found)

    def describe(self, cluster: SenseCluster) -> str:
        return described(cluster)

    def proposal(self, cluster: SenseCluster, found: Mapping[str, Any]) -> Any:
        """The fix, against the file the trace names (module docstring); None
        -- reported, not proposed -- when there is none it may target."""
        path, why_not = target(cluster)
        if not path:
            logger.info("[BodySense] reported, not proposed (%s): %s", why_not, list(cluster.key))
            return None
        from backend.core.ouroboros.governance.autonomy.proposal_inbox import Proposal
        # Half at the least evidence the policy accepts (its minimum
        # recurrence, one second or one failure each), nearer one with more.
        floor = float(found["min_recurrence"])
        return Proposal(
            producer=PRODUCER, target_file=path, description=goal(cluster, path),
            rationale=(f"{cluster.weight:.1f} lost over {cluster.recurrence} "
                       f"{'stalls' if cluster.key[0] == STALLED else 'turns'} in {len(cluster.sessions)} separate runs"),
            score=saturating_score(cluster.rank, floor),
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


__all__ = ["BodyCluster", "BodySense", "FAILED", "LATE", "PRODUCER", "SLOW", "SOURCE", "STALLED", "UNNAMED", "baselines",
           "clusters", "describe", "described", "goal", "leaves", "policy", "split_place", "target", "where_parked"]

"""
MishearingSensor - systematic mishearings, from the owner's own outcome ledger, proposed as regression tests (D-4.5 B1).

The voice runtime keeps how each unsure hearing turned out
(``backend.voice.hearing_outcomes``: Tier A from the confirm-back's answer,
Tier B implicit corrections). This sensor READS that ledger -- it never
writes it, and nothing of the voice runtime imports O+V -- and looks for a
mishearing that is SYSTEMATIC, not a fluke:

* **Clustered by structure**: (confusion class, heard pattern, wake junction,
  mic profile, SNR band) -- the confusion class is the pair's kind
  (substitution / split / merge) and whether it is numeric; the heard pattern
  is the heard span's words. The meant words are carried, not keyed (one
  mishearing corrected two ways is one defect).
* **Ranked** by recurrence x severity: each outcome's weight is the policy's
  (``mishearing_sensor.weights``: a verified correction weighs most, an
  unanswered confirm-back nothing).
* **Gated** on the policy's ``min_sessions`` (separate runs of JARVIS) and
  ``min_recurrence``, so one noisy evening never becomes a goal.

Each pass also replays the lattice's lock bar on the same ledger and files
what it proves as a report for the operator (``hearing_policy_replay``, B3).

What it proposes is ONE class of goal: a regression test of the recognition
path built from the cluster's hearing. The fixture keeps the hearing's exact
structure (per word: confidence, lock state, junction, alternatives count) and
its words -- only when every word is public (``public_vocabulary``: JARVIS's
own declared words and the host dictionary's never-capitalised words), no
word is written as a name (``asr_context``'s own rule), and nothing of it was
redacted. A mishearing of a name stays in the private ledger. (Bias entries
become a runtime source, never a goal; policy thresholds are proven offline
and reported to the operator -- D-4.5 B2, B3.)

The proposal goes through the ONE route every producer of model-proposed
work takes (``proposal_inbox.route_proposal``): the inbox (deduplicated,
expiring) and Goal Discovery's gate -- the governance floor, cooldown,
git-settled goals, open pull requests -- then the one signer. Its target is
the cluster's own test file (``mishearing_sensor.test_dir`` +
``test_<fingerprint>.py``), so one landed regression test settles that
cluster and no other. NEVER raises from its loop.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from backend.core.ouroboros.governance.intake.sensors.sense_sensor import (
    Sense, SenseCluster, clustered, saturating_score,
)

logger = logging.getLogger("Ouroboros.MishearingSensor")

SOURCE = "hearing_calibration"
PRODUCER = "mishearing_sensor"


def policy() -> Optional[Dict[str, Any]]:
    """``mishearing_sensor``, validated; None when it does not hold (the sensor proposes nothing)."""
    try:
        from backend.core import policy_file
        found = policy_file.section("mishearing_sensor")
        weights = {str(k): float(v) for k, v in dict(found["weights"]).items()}
        out = {"enabled": bool(found["enabled"]), "poll_interval_s": float(found["poll_interval_s"]),
               "min_sessions": int(found["min_sessions"]), "min_recurrence": int(found["min_recurrence"]),
               "max_proposals": int(found["max_proposals"]), "test_dir": str(found["test_dir"]).strip("/"),
               "weights": weights}
        from backend.voice import hearing_outcomes as ho
        unknown = set(weights) - set(ho.TIER_A) - {ho.IMPLICIT_CORRECTION}
        if unknown:
            raise ValueError(f"not an outcome label: {sorted(unknown)}")
        if any(w < 0 for w in weights.values()) or not any(w > 0 for w in weights.values()):
            raise ValueError("weights are not negative, and one is positive")
        if (out["poll_interval_s"] <= 0 or out["min_sessions"] < 1 or out["min_recurrence"] < 1
                or out["max_proposals"] < 1 or not out["test_dir"] or ".." in Path(out["test_dir"]).parts):
            raise ValueError("positive interval, minimums and cap; a test_dir inside the repository")
        return out
    except Exception as exc:  # noqa: BLE001
        logger.warning("[MishearingSensor] mishearing_sensor is not in the policy (%s): nothing is proposed", exc)
        return None


@dataclass
class Cluster(SenseCluster):
    """One systematic mishearing: its structural key and the evidence for it
    (``sense_sensor.SenseCluster``, with what was meant each time)."""

    meant: Dict[str, int] = field(default_factory=dict)

    def carry(self, carried: Any) -> None:
        self.meant[carried] = self.meant.get(carried, 0) + 1

    def describe(self) -> str:
        kind, heard, junction, mic, snr = self.key
        meant = max(self.meant, key=lambda m: (self.meant[m], m)) if self.meant else ""
        return (f'"{heard}" heard where "{meant}" was meant ({kind}{", at the wake-word junction" if junction else ""};'
                f" {mic or 'unknown mic'}, SNR {snr}): {self.recurrence} times in {len(self.sessions)} runs")


def confusion_class(pair: Mapping[str, Any]) -> str:
    return f"{pair.get('kind', '')}{'+numeric' if pair.get('numeric') else ''}"


def _entries(found: Mapping[str, Any]) -> Any:
    """Each confusion of a record as ``(key, weight, what was meant)`` -- none
    for a redacted record, a weightless outcome, or a pair that confuses nothing."""
    def entries(record: Mapping[str, Any]) -> Any:
        if record.get("redacted"):
            return
        weight = found["weights"].get(str(record.get("outcome")), 0.0)     # weightless: dropped by the engine
        for pair in record.get("pairs") or ():
            if not isinstance(pair, Mapping):
                continue
            heard = " ".join(str(pair.get("heard") or "").lower().split())
            meant = " ".join(str(pair.get("meant") or "").lower().split())
            if not meant or heard == meant:
                continue
            yield ((confusion_class(pair), heard, bool(pair.get("wake_junction")),
                    str(record.get("mic_profile") or ""), str(record.get("snr_band") or "unknown")), weight, meant)
    return entries


def clusters(records: Sequence[Mapping[str, Any]], found: Mapping[str, Any]) -> List[Cluster]:
    """The ledger's mishearings, clustered and weighed, best first -- the
    ones past the policy's minimums only (``sense_sensor.clustered``)."""
    return clustered(records, _entries(found), min_sessions=found["min_sessions"],
                     min_recurrence=found["min_recurrence"], make=Cluster)


def fixture(cluster: Cluster) -> Optional[Dict[str, Any]]:
    """The regression fixture for *cluster*: its most recent record's
    hearing, exactly -- or None when any word of it may say something about
    the person (not public, written as a name)."""
    from backend.voice import public_vocabulary
    from backend.voice.asr_context import names_in

    record = max(cluster.records, key=lambda r: float(r.get("at") or 0.0))
    words = [str(w) for w in record.get("words") or ()]
    texts = [str(record.get(k) or "") for k in ("heard", "reading", "meant")] + words \
        + [str(p.get(k) or "") for p in record.get("pairs") or () for k in ("heard", "meant")]
    vocabulary = public_vocabulary.words()
    if not words or not public_vocabulary.all_public(texts, vocabulary) or any(names_in(t) for t in texts if t):
        return None
    lattice = [dict(slot, word=word) for slot, word in zip(record.get("lattice") or (), words)]
    return {"schema": "mishearing_fixture.1", "heard": record.get("heard", ""), "meant": record.get("meant", ""),
            "outcome": record.get("outcome", ""), "pairs": list(record.get("pairs") or ()), "lattice": lattice,
            "cluster": {"confusion_class": cluster.key[0], "heard": cluster.key[1],
                        "wake_junction": cluster.key[2], "mic_profile": cluster.key[3], "snr_band": cluster.key[4],
                        "recurrence": cluster.recurrence, "sessions": len(cluster.sessions)}}


#: The kind of a finding that is not a mishearing: a bias weight in force on
#: a list it was never measured with (``asr_bias_calibration``).
STALE_CALIBRATION = "stale_calibration"


def stale_calibrations() -> List[Cluster]:
    """One finding per microphone and state whose bias weight fell back to
    the safe one because no calibration covers the list in use
    (``asr_bias_calibration.note_drift``) -- until a calibration filed SINCE
    measures that state for that microphone. Blocking; NEVER raises."""
    try:
        from types import SimpleNamespace

        from backend.voice import asr_bias_calibration as cal
        from backend.voice import hearing_outcomes
        found: Dict[Tuple[str, str], Cluster] = {}
        latest: Dict[Tuple[str, str], Mapping[str, Any]] = {}
        for record in cal.drift_records():
            profile, state = str(record.get("profile") or ""), str(record.get("state") or "")
            # The profile is "<the input's stable key>|<transport>|<rate>": kept as every
            # finding keeps a microphone -- its transport and a hash, never its name.
            key, _, rest = profile.partition("|")
            mic = hearing_outcomes.mic_profile(SimpleNamespace(key=key, transport=rest.partition("|")[0]))
            cluster = found.setdefault((profile, state), Cluster((STALE_CALIBRATION, mic, state)))
            cluster.recurrence += 1
            cluster.weight = 1.0
            cluster.sessions.add(str(record.get("session") or ""))
            cluster.records.append(record)
            latest[(profile, state)] = record
        measured = cal.records()
        out = []
        for (profile, state), cluster in found.items():
            since = str(latest[(profile, state)].get("at") or "")
            if any(str(r.get("profile") or "") == profile and state in (r.get("lists") or {})
                   and str(r.get("at") or "") > since for r in measured):
                continue                                  # measured since: no longer stale
            out.append(cluster)
        return out
    except Exception:  # noqa: BLE001 -- a finding that cannot be read is not reported
        logger.debug("[MishearingSensor] stale calibrations not read", exc_info=True)
        return []


def describe_stale(cluster: SenseCluster) -> str:
    _kind, mic, state = cluster.key
    last = cluster.records[-1] if cluster.records else {}
    return (f"hearing: the recogniser's bias weight for {mic or 'this microphone'} ({state or 'its list'}) was never "
            f"measured on the list in use ({last.get('live_size', '?')} phrases; the nearest calibration measured "
            f"{last.get('calibrated_size', 0)}): the safe weight {last.get('weight', '?')} is in force until "
            "`python -m backend.voice.wake_calibration bench --record` is run")


class HearingSense(Sense):
    """The hearing of words, as the engine's declaration: the outcome ledger,
    clustered mishearings, a regression test per cluster, the lock bar's replay after each pass."""

    name = "hearing"
    source = SOURCE

    def policy(self) -> Optional[Dict[str, Any]]:
        return policy()

    def read(self) -> Sequence[Any]:
        from backend.voice import hearing_outcomes
        return hearing_outcomes.records()

    def watch(self) -> Sequence[Any]:
        from backend.voice import asr_bias_calibration, hearing_outcomes
        return (hearing_outcomes.ledger_path(), asr_bias_calibration.drift_path())

    def clusters(self, records: Sequence[Any], found: Mapping[str, Any]) -> List[SenseCluster]:
        return [*clusters(records, found), *stale_calibrations()]  # type: ignore[list-item]

    def describe(self, cluster: SenseCluster) -> str:
        if cluster.key[:1] == (STALE_CALIBRATION,):
            return describe_stale(cluster)
        # The heard and meant words are the user's: a finding says its shape, never them.
        kind, _heard, junction, mic, snr = cluster.key
        return (f"hearing: a {kind} mishearing{' at the wake-word junction' if junction else ''} "
                f"({mic or 'unknown mic'}, SNR {snr}): {cluster.recurrence} times in {len(cluster.sessions)} runs")

    def proposal(self, cluster: SenseCluster, found: Mapping[str, Any]) -> Any:
        if cluster.key[:1] == (STALE_CALIBRATION,):
            return None                                   # the operator's to measure: no code change is proposed
        data = fixture(cluster)  # type: ignore[arg-type]
        return None if data is None else self.proposal_with(cluster, data, found)

    def proposal_with(self, cluster: SenseCluster, data: Dict[str, Any], found: Mapping[str, Any]) -> Any:
        """The proposal for *cluster* given its fixture *data*."""
        from backend.core.ouroboros.governance.autonomy.proposal_inbox import Proposal
        # Grounded and saturating: half at the policy's least evidence (its
        # minimum recurrence at the heaviest weight), nearer one with more.
        floor = float(found["min_recurrence"]) * max(found["weights"].values())
        return Proposal(
            producer=PRODUCER, target_file=f"{found['test_dir']}/test_{cluster.fingerprint}.py",
            description=("Add a regression test for a systematic mishearing: " + cluster.describe()  # type: ignore[attr-defined]
                         + ". The fixture (in this proposal's evidence) is the hearing exactly as recorded; the "
                         "test drives it through the recognition path it went wrong in (hypothesis_lattice, "
                         "contextual_arbiter.check, second_hearing) and states what should now hold."),
            rationale=f"rank {cluster.rank:.2f} (recurrence x severity) over {len(cluster.sessions)} separate runs",
            score=saturating_score(cluster.rank, floor),
            evidence={"fixture": data, "fingerprint": cluster.fingerprint, "source": SOURCE})

    def envelope(self, proposal: Any, repo: str) -> Any:
        from backend.core.ouroboros.governance.intake.intent_envelope import make_envelope
        return make_envelope(source=SOURCE, description=proposal.description, target_files=(proposal.target_file,),
                             repo=repo, confidence=proposal.score, urgency="low",
                             evidence=dict(proposal.evidence), requires_human_ack=True)

    def after(self, records: Sequence[Any]) -> None:
        # The lattice's lock bar, replayed on the same ledger: a proven,
        # bounded change is REPORTED to the operator, never applied (B3).
        from backend.core.ouroboros.governance import hearing_policy_replay
        hearing_policy_replay.file_report(hearing_policy_replay.replay(records))


__all__ = ["Cluster", "HearingSense", "PRODUCER", "SOURCE", "STALE_CALIBRATION", "clusters", "confusion_class",
           "describe_stale", "fixture", "policy", "stale_calibrations"]

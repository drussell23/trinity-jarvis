"""sense_provenance - what a sense saw, carried from its proposal to the code that runs.

A sense proposes a fix for something it saw recur (``sense_sensor``). For
proof of effect to judge that fix, the commit that lands it has to say which
sense, which finding and how often the finding occurred before. Nothing carried
that: the proposal's evidence stopped at the goal it became, no commit named a
sense, and proof of effect opened a cohort only for a commit with a ``Sense:``
trailer that nothing wrote, and only on one of the two ways a landing reaches
``main``.

One immutable record, :class:`SenseProvenance`, is made where the proposal is
made (the engine knows the sense, the cluster and the pass's records), and
follows the work:

* **proposal** -- :func:`stamp` writes the record down (a private ``0600``
  ledger beside proof of effect's) and puts it in the proposal's evidence;
* **commit** -- :func:`for_commit` finds it again, from the op's evidence or,
  for a sanctioned proposal that became a signed goal, by that goal's id, and
  the committer writes :meth:`SenseProvenance.trailer_lines`
  (``Sense-Id``, ``Sense-Fingerprint``, ``Goal-Id``, ``Sense-Provenance``:
  the record's digest);
* **landing** -- :func:`from_commit` reads a commit's trailers and returns the
  record whose digest the commit names (a record that does not hash to it is
  refused: tampered or not this commit's). ``ready_landings`` keeps a copy
  beside the held landing, and proof of effect opens its cohort from it once
  the code is RUNNING (``proof_of_effect.open_running_cohorts``).

The baseline is measured exactly as proof of effect will count afterwards: an
exposure is a record of the pass with a session, a failure is one of those in
the cluster. Structure only: ids, counts, file paths -- never a word of the
user's. NEVER raises.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, Mapping, Optional, Sequence, Tuple

logger = logging.getLogger("Ouroboros.SenseProvenance")

SCHEMA = "sense_provenance.1"
LEDGER_FILENAME = "sense_provenance.jsonl"
#: The key of a proposal's (and so an op's intake) evidence that carries the record.
EVIDENCE_KEY = "sense_provenance"

SENSE_ID_TRAILER = "Sense-Id"
FINGERPRINT_TRAILER = "Sense-Fingerprint"
GOAL_ID_TRAILER = "Goal-Id"
DIGEST_TRAILER = "Sense-Provenance"
TRAILERS = (SENSE_ID_TRAILER, FINGERPRINT_TRAILER, GOAL_ID_TRAILER, DIGEST_TRAILER)


@dataclass(frozen=True)
class SenseProvenance:
    """What one sense saw, when it proposed one piece of work."""

    sense_id: str
    cluster_fingerprint: str
    goal_id: str
    baseline_defect_rate: float
    baseline_exposure_count: int
    target_files: Tuple[str, ...]
    capability_contract_hash: str

    def body(self) -> Dict[str, Any]:
        out = dataclasses.asdict(self)
        out["target_files"] = list(self.target_files)
        return out

    @property
    def digest(self) -> str:
        """The record's identity: a hash of every field, so no field can change unseen."""
        blob = json.dumps({"schema": SCHEMA, **self.body()}, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:32]

    def as_dict(self) -> Dict[str, Any]:
        return {"schema": SCHEMA, **self.body(), "digest": self.digest}

    def trailer_lines(self) -> Tuple[str, ...]:
        return (f"{SENSE_ID_TRAILER}: {self.sense_id}",
                f"{FINGERPRINT_TRAILER}: {self.cluster_fingerprint}",
                f"{GOAL_ID_TRAILER}: {self.goal_id}",
                f"{DIGEST_TRAILER}: {self.digest}")


def from_mapping(raw: Any) -> Optional[SenseProvenance]:
    """The record *raw* holds, or None: not one, a sense that is not declared,
    or a digest it does not hash to (a record changed after it was made)."""
    try:
        if not isinstance(raw, Mapping) or raw.get("schema") != SCHEMA:
            return None
        from backend.core.ouroboros.governance import sense_registry
        declared = sense_registry.entry(raw.get("sense_id"))
        if declared is None or declared.id != raw.get("sense_id"):
            return None
        record = SenseProvenance(
            sense_id=declared.id,
            cluster_fingerprint=str(raw["cluster_fingerprint"]),
            goal_id=str(raw["goal_id"]),
            baseline_defect_rate=float(raw["baseline_defect_rate"]),
            baseline_exposure_count=int(raw["baseline_exposure_count"]),
            target_files=tuple(str(f) for f in raw["target_files"]),
            capability_contract_hash=str(raw["capability_contract_hash"]),
        )
        if raw.get("digest") != record.digest:
            return None
        return record
    except Exception:  # noqa: BLE001
        return None


# ------------------------------------------------------------------ made where the proposal is made
def baseline(records: Sequence[Any], cluster: Any) -> Tuple[float, int]:
    """``(defect rate, exposures)`` of *cluster* in the pass's *records*, counted
    as proof of effect counts after the landing: an exposure is a record with a
    session; a failure is such a record in the cluster."""
    exposed = [r for r in records or () if isinstance(r, Mapping) and str(r.get("session") or "").strip()]
    if not exposed:
        return 0.0, 0
    ids = {id(r) for r in getattr(cluster, "records", None) or ()}
    failed = sum(1 for r in exposed if id(r) in ids)
    return failed / len(exposed), len(exposed)


def contract_hash(envelope: Any) -> str:
    """A hash of what the sense declared about the work it proposed: its source,
    target files, whether a person acknowledges it, and its urgency."""
    declared = {"source": str(getattr(envelope, "source", "")),
                "target_files": sorted(str(f) for f in getattr(envelope, "target_files", ()) or ()),
                "requires_human_ack": bool(getattr(envelope, "requires_human_ack", False)),
                "urgency": str(getattr(envelope, "urgency", ""))}
    blob = json.dumps(declared, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:32]


def goal_id_of(proposal: Any) -> str:
    """The id the work of *proposal* has as a goal (Goal Discovery's own derivation)."""
    from backend.core.ouroboros.governance.autonomy.goal_discovery import model_proposal_work
    return model_proposal_work(proposal).goal_id


def named(proposal: Any, *, sense_id: str, cluster: Any, override_dir: Optional[Path] = None) -> Any:
    """*proposal*, named for the finding it is about, so the finding is one
    piece of work however often it recurs: its description counts the
    occurrences, and was a new proposal and a new goal each time they grew.

    A goal that landed is never selected again, so the name changes when a fix
    for the finding is judged not to have worked: the finding may then be
    proposed once more. While a fix is still being judged, or once it held, the
    name stays. Blocking (it reads proof of effect's ledger)."""
    from backend.core.ouroboros.governance import proof_of_effect
    fingerprint = str(getattr(cluster, "fingerprint", ""))
    failed = proof_of_effect.failed_fixes(str(sense_id), fingerprint, override_dir=override_dir)
    return dataclasses.replace(proposal, finding=":".join((str(sense_id), fingerprint, *failed)))


def _ledger(override_dir: Optional[Path]) -> Path:
    from backend.core.ouroboros.governance import proof_of_effect
    return proof_of_effect.ledger_path(override_dir, name=LEDGER_FILENAME)


def stamp(proposal: Any, *, sense_id: str, cluster: Any, records: Sequence[Any], envelope: Any,
          override_dir: Optional[Path] = None) -> Any:
    """*proposal*, :func:`named`, with its provenance in its evidence, written down first.
    Unwritable: the proposal as it was, unnamed too (it still goes; it is only
    unprovable, and a fixed name whose fix is never judged would never change), said. Blocking. NEVER raises."""
    try:
        kept = named(proposal, sense_id=sense_id, cluster=cluster, override_dir=override_dir)
        rate, exposures = baseline(records, cluster)
        record = SenseProvenance(
            sense_id=str(sense_id), cluster_fingerprint=str(getattr(cluster, "fingerprint", "")),
            goal_id=goal_id_of(kept), baseline_defect_rate=round(rate, 6),
            baseline_exposure_count=int(exposures),
            target_files=tuple(str(f) for f in getattr(envelope, "target_files", ()) or ()),
            capability_contract_hash=contract_hash(envelope))
        from backend.core.ouroboros.governance import proof_of_effect
        if not proof_of_effect._append_event(record.as_dict(), override_dir=override_dir, name=LEDGER_FILENAME):
            raise OSError("the provenance ledger could not be written")
        return dataclasses.replace(kept, evidence={**dict(kept.evidence or {}), EVIDENCE_KEY: record.as_dict()})
    except Exception as exc:  # noqa: BLE001
        logger.warning("[SenseProvenance] %s's proposal carries no provenance (%s: %s): its landing cannot be "
                       "judged by proof of effect", sense_id, type(exc).__name__, exc)
        return proposal


# ------------------------------------------------------------------ found again at the commit
def _records(override_dir: Optional[Path]) -> Iterable[SenseProvenance]:
    try:
        lines = _ledger(override_dir).read_text(encoding="utf-8").splitlines()
    except OSError:
        return ()
    out = []
    for line in lines:
        try:
            found = from_mapping(json.loads(line))
        except ValueError:
            continue
        if found is not None:
            out.append(found)
    return out


def by_goal(goal_id: str, *, override_dir: Optional[Path] = None) -> Optional[SenseProvenance]:
    """The latest record for the work *goal_id*, or None."""
    want = str(goal_id or "").strip()
    found = [r for r in _records(override_dir) if want and r.goal_id == want]
    return found[-1] if found else None


def by_digest(digest: str, *, override_dir: Optional[Path] = None) -> Optional[SenseProvenance]:
    want = str(digest or "").strip()
    return next((r for r in _records(override_dir) if want and r.digest == want), None)


def for_commit(evidence_json: str, roadmap_goal_id: str = "", *,
               override_dir: Optional[Path] = None) -> Optional[SenseProvenance]:
    """The provenance of the op about to be committed: from its intake evidence
    (a proposal routed straight to intake), else by the signed goal it became
    (a sanctioned proposal). NEVER raises."""
    try:
        evidence = json.loads(evidence_json or "{}")
        carried = from_mapping(evidence.get(EVIDENCE_KEY)) if isinstance(evidence, Mapping) else None
        if carried is not None:
            return carried
        return by_goal(roadmap_goal_id, override_dir=override_dir) if roadmap_goal_id else None
    except Exception:  # noqa: BLE001
        return None


# ------------------------------------------------------------------ read back from a landed commit
def trailers_of(message: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for line in str(message or "").splitlines():
        key, sep, value = line.partition(":")
        if sep and key.strip() in TRAILERS:
            out[key.strip()] = value.strip()
    return out


def from_commit(repo_root: Any, sha: str, *, override_dir: Optional[Path] = None) -> Optional[SenseProvenance]:
    """The provenance commit *sha* names, or None: no trailers, a digest no
    record hashes to, or trailers that disagree with that record. Blocking
    (git). NEVER raises."""
    try:
        done = subprocess.run(["git", "show", "-s", "--format=%B", str(sha)], cwd=str(repo_root),
                              capture_output=True, text=True)
        if done.returncode != 0:
            return None
        said = trailers_of(done.stdout)
        record = by_digest(said.get(DIGEST_TRAILER, ""), override_dir=override_dir)
        if record is None:
            if said:
                logger.warning("[SenseProvenance] %s names provenance %r that no record hashes to: not judged",
                               str(sha)[:12], said.get(DIGEST_TRAILER, ""))
            return None
        if (said.get(SENSE_ID_TRAILER), said.get(FINGERPRINT_TRAILER), said.get(GOAL_ID_TRAILER)) != (
                record.sense_id, record.cluster_fingerprint, record.goal_id):
            logger.warning("[SenseProvenance] %s's trailers disagree with the record they name: not judged",
                           str(sha)[:12])
            return None
        return record
    except Exception:  # noqa: BLE001
        logger.debug("[SenseProvenance] %s unread", str(sha)[:12], exc_info=True)
        return None


__all__ = ["DIGEST_TRAILER", "EVIDENCE_KEY", "FINGERPRINT_TRAILER", "GOAL_ID_TRAILER", "LEDGER_FILENAME", "SCHEMA",
           "SENSE_ID_TRAILER", "SenseProvenance", "TRAILERS", "baseline", "by_digest", "by_goal", "contract_hash",
           "for_commit", "from_commit", "from_mapping", "goal_id_of", "named", "stamp", "trailers_of"]

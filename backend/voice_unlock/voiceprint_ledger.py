"""
voiceprint_ledger - every version of every voiceprint, per capture channel, append-only.

WHY A LEDGER
------------
``speaker_profiles`` holds ONE embedding per speaker (``speaker_name`` is
UNIQUE, ``voiceprint_embedding`` one blob) and nothing about where it came
from: no channel, no model, no date it was measured, no previous value. Every
writer of that column overwrote it in place, so the print the owner failed
against on 2026-11-08 (``conf=0.57``, raw-tap audio) could not be traced to
the audio path it was enrolled through, and nothing could be undone.

A voiceprint is only comparable with audio captured the way its enrollment
audio was. The browser path (WebRTC DSP, compressed) and the Mac audio
daemon's raw tap (one physical microphone channel, P.56-normalised) are
different channels; a print from one scores the other low. So prints are
kept PER CHANNEL, and every change to one is a record here:

    enroll           the operator enrolled this channel (the ANCHOR)
    ace              adaptive continuous enrollment moved the template
    rollback         the template was put back to the anchor
    legacy_snapshot  the ``speaker_profiles`` print, copied before anything
                     replaced it (restorable)

and the evidence the thresholds are derived from (no template):

    impostor_set     other voices' embeddings, scored against a channel
    adversarial_set  LABELLED evidence for one speaker's voiceprint: the
                     owner live, recordings of the owner played into the
                     microphone, and other people -- each row with the
                     microphone it came through (``CaptureDevice``) and
                     the SNR it was measured at (the AdversarialEvaluator)
    calibration      the thresholds derived from the scores

The ledger is the ONLY source of truth for voiceprints, and the version
store and the audit trail at once (event sourcing): the active template of a
channel is whatever replaying the records gives, so the two can never
disagree. Verification never reads the file: it reads
:class:`VoiceprintProjection`, the in-memory materialised view, built at
start and advanced by every append. Every mutation is appended by the one
mutation pipeline (``backend.voice_unlock.adaptive_enrollment``); a test
pins that nothing else writes a voiceprint. It is append-only (``voiceprint_ledger.1``) and hash-chained: each
line carries the SHA-256 of the line before it. A broken chain is read up to
the break and refused for writing -- a template is never derived from records
that may have been edited, and nothing is appended after them.

The channel is the capture path's client id (``Utterance.client``: the
daemon's is ``jarvis-audiod``), never a list kept here.

Files live in ``JARVIS_VOICEPRINT_DIR`` (default: ``<JARVIS_DATA_DIR>/voiceprint``,
the data dir that holds the learning database), 0700; files 0600. Writes take
an exclusive ``flock`` on the ledger, so the backend (ACE, enrollment) and the
operator's CLI (rollback) can append concurrently. Readers re-read only when
the file changed (inode, size, mtime).

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

import numpy as np

logger = logging.getLogger("JARVIS.VoiceprintLedger")

SCHEMA = "voiceprint_ledger.1"
LEDGER_NAME = "voiceprint_ledger.jsonl"

EVENT_ENROLL = "enroll"
EVENT_ACE = "ace"
EVENT_ROLLBACK = "rollback"
EVENT_LEGACY_SNAPSHOT = "legacy_snapshot"
#: Evidence events (no template): non-owner embeddings scored against a
#: channel's templates, and the decision thresholds derived from the scores.
EVENT_IMPOSTORS = "impostor_set"
EVENT_CALIBRATION = "calibration"
EVENT_ADVERSARIAL = "adversarial_set"
_TEMPLATE_EVENTS = (EVENT_ENROLL, EVENT_ACE, EVENT_ROLLBACK, EVENT_LEGACY_SNAPSHOT)
_EVIDENCE_EVENTS = (EVENT_IMPOSTORS, EVENT_CALIBRATION, EVENT_ADVERSARIAL)

#: What one row of an adversarial set is evidence of.
ADV_GENUINE_LIVE = "genuine_live"    # the owner, live, through the microphone
ADV_REPLAY = "replay"                # a recording of the owner, played into the microphone
ADV_HUMAN = "human_impostor"         # another person
ADVERSARIAL_KINDS = (ADV_GENUINE_LIVE, ADV_REPLAY, ADV_HUMAN)
#: Where a row's audio came from: through the daemon's microphone, or a file
#: the operator supplied (which never crossed this microphone or room).
ADV_ORIGINS = ("live", "file", "synthetic")


def validate_adversarial_rows(rows: Any, n: int) -> List[Dict[str, Any]]:
    """The labels of an adversarial set, one per embedding, checked. Raises
    ValueError naming the first row that is not evidence of anything."""
    if not isinstance(rows, list) or len(rows) != n:
        raise ValueError(f"an adversarial set needs one label row per embedding ({n}), "
                         f"got {len(rows) if isinstance(rows, list) else type(rows).__name__}")
    out: List[Dict[str, Any]] = []
    for i, r in enumerate(rows):
        if not isinstance(r, dict):
            raise ValueError(f"row {i}: not a mapping")
        kind = r.get("kind")
        if kind not in ADVERSARIAL_KINDS:
            raise ValueError(f"row {i}: kind {kind!r} is not one of {ADVERSARIAL_KINDS}")
        if r.get("origin") not in ADV_ORIGINS:
            raise ValueError(f"row {i}: origin {r.get('origin')!r} is not one of {ADV_ORIGINS}")
        if not str(r.get("device_key") or ""):
            raise ValueError(f"row {i}: no device_key (the microphone is part of what is measured)")
        snr = r.get("snr_db")
        if not isinstance(snr, (int, float)) or isinstance(snr, bool) or not np.isfinite(snr):
            raise ValueError(f"row {i}: snr_db {snr!r} is not a measured number")
        if kind == ADV_HUMAN and not str(r.get("person") or ""):
            raise ValueError(f"row {i}: a human impostor row names the person (a label, not a name)")
        if kind == ADV_REPLAY and not str(r.get("source") or ""):
            raise ValueError(f"row {i}: a replay row names what played it")
        out.append(dict(r))
    return out
_EVENTS = _TEMPLATE_EVENTS + _EVIDENCE_EVENTS
#: The speaker an impostor set belongs to: none (it is scored against every
#: template of its channel).
ANY_SPEAKER = "*"

#: The channel the ``speaker_profiles`` row's own print is recorded under: a
#: print whose capture path was never recorded. Not a capture client.
LEGACY_CHANNEL = "speaker_profiles"


def _inherit_preparation(event: str, provenance: Optional[Dict[str, Any]], state: Any) -> Dict[str, Any]:
    """A learned update or a rollback is the SAME print: it keeps the
    preparation its anchor was enrolled with (``voice_preparation``), unless
    it says its own. Every other event records what it was given."""
    out = dict(provenance or {})
    if event in (EVENT_ACE, EVENT_ROLLBACK) and "preprocessing" not in out and state is not None:
        stamp = (getattr(state.anchor, "provenance", None) or {}).get("preprocessing")
        if stamp is not None:
            out["preprocessing"] = stamp
    return out


def with_client(lookup: Callable[[str], List[Any]], channel: str) -> List[Any]:
    """What is recorded for *channel*, then for its capture client: evidence
    recorded without a microphone (impostor voices rendered in memory, the
    operator's recording files) tests every microphone of that client alike;
    what came through one microphone stays that microphone's."""
    from backend.core.command_identity import channel_client

    client = channel_client(channel)
    return list(lookup(channel)) + (list(lookup(client)) if client != channel else [])


def impostors_of(sets: Dict[str, List[Tuple[np.ndarray, Dict[str, Any]]]],
                 channel: str, preparation: Any = None) -> List[Tuple[np.ndarray, Dict[str, Any]]]:
    """Other voices scored against *channel* (:func:`with_client`), only those
    prepared as *preparation* when it is given (``voice_preparation``)."""
    from backend.voice_unlock.voice_preparation import prepared_like

    return [s for s in with_client(lambda ch: sets.get(ch, []), channel) if prepared_like(s[1], preparation)]


def adversarial_of(sets: Dict[Tuple[str, str], List["AdversarialSet"]], speaker: str, channel: str,
                   preparation: Any = None) -> List["AdversarialSet"]:
    """*speaker*'s labelled evidence on *channel* (:func:`with_client`), only
    the sets prepared as *preparation* when it is given."""
    from backend.voice_unlock.voice_preparation import prepared_like

    return [s for s in with_client(lambda ch: sets.get((speaker, ch), []), channel)
            if prepared_like(s.provenance, preparation)]


class LedgerIntegrityError(RuntimeError):
    """The hash chain is broken: nothing may be derived from, or appended after, the break."""


class StaleParentError(RuntimeError):
    """The template moved since the caller read it; its update was computed from an old one."""


def voiceprint_dir() -> Path:
    """``JARVIS_VOICEPRINT_DIR``, else ``voiceprint`` beside the learning
    database's directory (``speaker_profile_store``'s own resolver: one
    data-dir contract)."""
    raw = (os.environ.get("JARVIS_VOICEPRINT_DIR") or "").strip()
    if raw:
        return Path(os.path.expanduser(raw))
    from backend.intelligence.speaker_profile_store import _get_default_db_path

    return Path(_get_default_db_path()).parent.parent / "voiceprint"


def ensure_private_dir(path: Path) -> Path:
    """Create *path* 0700 (tightening it if it exists). Returns it."""
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        if path.stat().st_mode & 0o077:
            os.chmod(path, 0o700)
    except OSError:
        logger.warning("[VoiceprintLedger] could not restrict %s to 0700", path)
    return path


def ledger_path() -> Path:
    return voiceprint_dir() / LEDGER_NAME


def encode_embedding(embedding: Any) -> Tuple[str, int, str]:
    """(base64 of float32 LE bytes, dimension, digest) of *embedding*."""
    v = np.asarray(embedding, dtype="<f4").reshape(-1)
    if v.size == 0 or not np.all(np.isfinite(v)):
        raise ValueError("an embedding must be non-empty and finite")
    raw = v.tobytes()
    return base64.b64encode(raw).decode("ascii"), int(v.size), hashlib.sha256(raw).hexdigest()[:16]


def decode_embedding(b64: str, dim: int) -> np.ndarray:
    v = np.frombuffer(base64.b64decode(b64), dtype="<f4").astype(np.float32)
    if v.size != int(dim):
        raise ValueError(f"embedding has {v.size} values, record says {dim}")
    return v


def _decode_matrix(rec: Dict[str, Any]) -> np.ndarray:
    """The embeddings of an evidence record (rows x dim; empty for a calibration)."""
    rows = rec.get("embeddings") or []
    dim = int(rec.get("dim") or 0)
    if not rows:
        return np.zeros((0, dim), dtype=np.float32)
    return np.stack([decode_embedding(r, dim) for r in rows])


def embedding_digest(embedding: Any) -> str:
    return encode_embedding(embedding)[2]


def cosine(a: Any, b: Any) -> float:
    a = np.asarray(a, dtype=np.float64).reshape(-1)
    b = np.asarray(b, dtype=np.float64).reshape(-1)
    na, nb = float(np.linalg.norm(a)), float(np.linalg.norm(b))
    if a.shape != b.shape or na < 1e-12 or nb < 1e-12:
        return 0.0
    return float(np.clip(np.dot(a, b) / (na * nb), -1.0, 1.0))


def _line_hash(line: str) -> str:
    return hashlib.sha256(line.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Version:
    """One recorded template of one channel."""

    seq: int
    event: str
    speaker: str
    channel: str
    embedding: np.ndarray = field(repr=False, compare=False)
    digest: str
    at: float
    anchor_seq: int
    parent_seq: Optional[int]
    provenance: Dict[str, Any] = field(default_factory=dict, compare=False)
    stats: Dict[str, Any] = field(default_factory=dict, compare=False)

    @property
    def dimension(self) -> int:
        return int(self.embedding.size)


@dataclass
class ChannelState:
    """A channel's anchor and current template, from replaying the ledger."""

    speaker: str
    channel: str
    anchor: Version
    active: Version
    #: ACE updates since the anchor was enrolled (a rollback resets nothing:
    #: the count is what the template has absorbed since the operator spoke).
    updates_since_anchor: int = 0
    last_update_at: Optional[float] = None
    #: The fused scores of the samples ACE accepted since the anchor.
    accepted_scores: List[float] = field(default_factory=list)
    #: Their raw cosine to the template they taught: genuine-speaker scores
    #: that accrue for calibration (``voiceprint_calibration``).
    genuine_ace: List[float] = field(default_factory=list)

    @property
    def drift(self) -> float:
        """Cosine distance of the template from the anchor."""
        return 1.0 - cosine(self.active.embedding, self.anchor.embedding)


@dataclass
class AdversarialSet:
    """One recorded adversarial batch: embeddings and one label row each
    (``validate_adversarial_rows``)."""

    seq: int
    embeddings: np.ndarray = field(repr=False)
    rows: List[Dict[str, Any]] = field(default_factory=list)
    provenance: Dict[str, Any] = field(default_factory=dict)

    def of_kind(self, kind: str) -> Tuple[np.ndarray, List[Dict[str, Any]]]:
        """The embeddings and rows of one kind."""
        idx = [i for i, r in enumerate(self.rows) if r.get("kind") == kind]
        return self.embeddings[idx] if idx else self.embeddings[:0], [self.rows[i] for i in idx]


class _Projector:
    """Replays the ledger one line at a time, verifying the chain as it goes.

    The same code builds the full state the writer checks under its lock and
    the in-memory projection the verifier reads; the projection feeds it only
    the bytes appended since it last looked."""

    def __init__(self, path: Any, *, keep_history: bool = True) -> None:
        self.path = path
        self.keep_history = keep_history
        self.records: List[Dict[str, Any]] = []
        self.versions: Dict[int, Version] = {}
        self.channels: Dict[Tuple[str, str], ChannelState] = {}
        self.legacy: Dict[str, Version] = {}
        self.nonces: set = set()
        #: channel -> list of (embeddings matrix, provenance) impostor sets
        self.impostors: Dict[str, List[Tuple[np.ndarray, Dict[str, Any]]]] = {}
        #: (speaker, channel) -> latest calibration record
        self.calibrations: Dict[Tuple[str, str], Dict[str, Any]] = {}
        #: (speaker, channel) -> labelled adversarial evidence, in ledger order
        self.adversarial: Dict[Tuple[str, str], List["AdversarialSet"]] = {}
        self.last_hash = ""
        self.last_seq = 0
        self.broken_at: Optional[int] = None
        #: The line hash of every applied record, in order (the anchor judges them).
        self.hashes: List[str] = []
        #: The anchor's verdict on what was applied (``voiceprint_anchor.judge``).
        self.anchor: Any = None

    def feed(self, line: str) -> bool:
        """Apply one line. False (and the chain marked broken) if it does not verify.

        A well-formed record whose ``prev`` is not the hash of the record
        before it says ONE of the two was edited, and the chain cannot say
        which: the break is placed at the EARLIER one (``broken_at`` <=
        ``last_seq``), which has already been applied, so the caller replays
        the prefix before it (:func:`_project`). A malformed record is itself
        the break; the record before it stands."""
        if self.broken_at is not None:
            return False
        try:
            rec = json.loads(line)
            formed = (isinstance(rec, dict) and rec.get("schema") == SCHEMA
                      and int(rec.get("seq", -1)) == self.last_seq + 1 and rec.get("event") in _EVENTS)
            if formed and self.last_seq > 0 and rec.get("prev") != self.last_hash:
                self.broken_at = self.last_seq
                logger.error("[VoiceprintLedger] record %d does not chain to record %d: either may have "
                             "been edited, so neither, nor anything after them, is used (%s)",
                             self.last_seq + 1, self.last_seq, self.path)
                return False
            ok = formed and rec.get("prev") == self.last_hash
            if ok and rec["event"] in _EVIDENCE_EVENTS:
                matrix = _decode_matrix(rec)
                if rec["event"] == EVENT_ADVERSARIAL:
                    # The reader checks the labels too: a set it cannot read
                    # as evidence is a malformed record, not a partial one.
                    validate_adversarial_rows((rec.get("provenance") or {}).get("rows"), int(matrix.shape[0]))
                if self.keep_history:
                    self.records.append(rec)
                self.last_hash, self.last_seq = _line_hash(line), int(rec["seq"])
                self.hashes.append(self.last_hash)
                if rec["event"] == EVENT_IMPOSTORS:
                    self.impostors.setdefault(str(rec["channel"]), []).append(
                        (matrix, dict(rec.get("provenance") or {})))
                elif rec["event"] == EVENT_ADVERSARIAL:
                    prov = dict(rec.get("provenance") or {})
                    if prov.get("grant"):                  # a capture session's grant is spent
                        self.nonces.add(str(prov["grant"]))
                    self.adversarial.setdefault((str(rec["speaker"]), str(rec["channel"])), []).append(
                        AdversarialSet(seq=int(rec["seq"]), embeddings=matrix,
                                       rows=list(prov.pop("rows", []) or []), provenance=prov))
                else:
                    self.calibrations[(str(rec["speaker"]), str(rec["channel"]))] = rec
                return True
            v = VoiceprintLedger._version_of(rec) if ok else None
        except (ValueError, KeyError, TypeError) as exc:
            ok, v = False, None
            logger.error("[VoiceprintLedger] unreadable record %d (%s)", self.last_seq + 1, exc)
        if not ok or v is None:
            self.broken_at = self.last_seq + 1
            logger.error("[VoiceprintLedger] chain broken at record %d of %s: nothing at or "
                         "after it is used, and nothing will be appended", self.broken_at, self.path)
            return False
        if self.keep_history:
            self.records.append(rec)
            self.versions[v.seq] = v
        self.last_hash, self.last_seq = _line_hash(line), v.seq
        self.hashes.append(self.last_hash)
        nonce = (rec.get("provenance") or {}).get("grant")
        if nonce:
            self.nonces.add(str(nonce))
        key = (v.speaker, v.channel)
        if v.event == EVENT_LEGACY_SNAPSHOT:
            self.legacy[v.speaker] = v
        elif v.event == EVENT_ENROLL:
            self.channels[key] = ChannelState(v.speaker, v.channel, anchor=v, active=v)
        elif key in self.channels:
            st = self.channels[key]
            st.active = v
            if v.event == EVENT_ACE:
                st.updates_since_anchor += 1
                st.last_update_at = v.at
                score = v.stats.get("score")
                if isinstance(score, (int, float)):
                    st.accepted_scores.append(float(score))
                g = v.stats.get("sample_cos_template")
                if isinstance(g, (int, float)):
                    st.genuine_ace.append(float(g))
        return True


def _replay_prefix(path: Any, lines: List[str], upto: int, *, keep_history: bool) -> _Projector:
    """Records 1..*upto* only."""
    pj = _Projector(path, keep_history=keep_history)
    for line in lines[:upto]:
        if not pj.feed(line):
            break
    return pj


def _project(path: Any, lines: Iterable[str], *, keep_history: bool) -> _Projector:
    """The one replay the writer, the projection's rebuild and its incremental
    refresh share. Two checks, in order:

    1. the hash chain: if the break falls on a record already applied (see
       :meth:`_Projector.feed`), only the records before it are kept;
    2. the anchor (``voiceprint_anchor``): the head signed in the Secure
       Enclave and kept in the Keychain. A truncated or rewritten ledger,
       one never anchored, or one whose anchor cannot be read, keeps
       NOTHING; records past the signed head are not kept.

    Whatever is not kept is the break (``broken_at``): not used, and nothing
    is appended after it."""
    from backend.voice_unlock import voiceprint_anchor as va

    lines = [ln for ln in lines if ln.strip()]
    pj = _Projector(path, keep_history=keep_history)
    for line in lines:
        if not pj.feed(line):
            break
    verdict = va.verdict_for(path, pj.hashes)
    if pj.broken_at is not None and pj.broken_at <= pj.last_seq:
        # The last applied record is in doubt: it or the next was edited.
        # The anchor can say which -- the head it signed IS that record -- and
        # then the next record is the edit; otherwise neither is kept.
        if verdict.kind == va.ANCHORED:
            pj.broken_at = pj.last_seq + 1
        else:
            at = pj.broken_at
            pj = _replay_prefix(path, lines, at - 1, keep_history=keep_history)
            pj.broken_at = at
            verdict = va.verdict_for(path, pj.hashes)
    if verdict.trusted < pj.last_seq:
        chain_break = pj.broken_at
        pj = _replay_prefix(path, lines, verdict.trusted, keep_history=keep_history)
        pj.broken_at = min(x for x in (chain_break, verdict.trusted + 1) if x is not None)
    elif not verdict.ok and pj.broken_at is None and lines:
        pj.broken_at = verdict.trusted + 1
    _say_verdict(path, verdict)
    pj.anchor = verdict
    return pj


#: The last verdict said per ledger path: a verdict is logged when it CHANGES.
#: An unvouched ledger is re-judged on every refresh while it waits for the
#: operator; saying so each time would bury everything else in the log.
_SAID: Dict[str, Tuple[str, int, str]] = {}
_SAID_LOCK = threading.Lock()


def _say_verdict(path: Any, verdict: Any) -> None:
    key = (str(verdict.kind), int(verdict.trusted), str(verdict.reason))
    with _SAID_LOCK:
        if _SAID.get(str(path)) == key:
            return
        before = _SAID.get(str(path))
        _SAID[str(path)] = key
    if not verdict.ok:
        logger.error("[VoiceprintLedger] anchor: %s -- %s (%s)", verdict.kind, verdict.reason, path)
    elif before is not None:
        logger.info("[VoiceprintLedger] anchor: %s -- %s (%s)", verdict.kind, verdict.reason, path)


class VoiceprintLedger:
    """Read and append the voiceprint ledger. Thread-safe; cross-process via flock.

    Its readers read the FILE: they are for the operator's command, the
    writer's own checks and tests. Verification reads
    :class:`VoiceprintProjection`, which never touches the file on the path
    of a command."""

    def __init__(self, path: Optional[Path] = None, *, clock: Any = time.time) -> None:
        self._path = Path(path) if path is not None else None
        self._clock = clock
        self._lock = threading.RLock()
        self._key: Optional[Tuple[int, int, int]] = None
        self._replay: Optional[_Projector] = None

    @property
    def path(self) -> Path:
        return self._path if self._path is not None else ledger_path()

    # -- reading ----------------------------------------------------------

    def _stat_key(self) -> Optional[Tuple[int, int, int]]:
        try:
            st = self.path.stat()
        except FileNotFoundError:
            return None
        return (st.st_ino, st.st_size, st.st_mtime_ns)

    def _state(self) -> _Projector:
        with self._lock:
            key = self._stat_key()
            if self._replay is None or key != self._key:
                self._replay = self._replay_lines(self._read_lines())
                self._key = key
            return self._replay

    def _read_lines(self) -> List[str]:
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                return [ln.rstrip("\n") for ln in fh if ln.strip()]
        except FileNotFoundError:
            return []

    def _replay_lines(self, lines: Iterable[str]) -> _Projector:
        return _project(self.path, lines, keep_history=True)

    @staticmethod
    def _version_of(rec: Dict[str, Any]) -> Version:
        emb = decode_embedding(rec["embedding"], int(rec["dim"]))
        if encode_embedding(emb)[2] != rec["digest"]:
            raise ValueError("embedding digest does not match")
        return Version(
            seq=int(rec["seq"]), event=str(rec["event"]), speaker=str(rec["speaker"]),
            channel=str(rec["channel"]), embedding=emb, digest=str(rec["digest"]),
            at=float(rec["at"]), anchor_seq=int(rec.get("anchor") or rec["seq"]),
            parent_seq=(int(rec["parent"]) if rec.get("parent") is not None else None),
            provenance=dict(rec.get("provenance") or {}), stats=dict(rec.get("stats") or {}))

    def records(self) -> List[Dict[str, Any]]:
        return list(self._state().records)

    def anchor_verdict(self) -> Any:
        """The anchor's verdict on this ledger (``voiceprint_anchor.Verdict``)."""
        return self._state().anchor

    def chain_records(self) -> List[Dict[str, Any]]:
        """The records the hash chain alone verifies, WITHOUT the anchor's
        judgement: what the operator reviews before adopting a head
        (``enroll_voiceprint anchor adopt``). Never used to compare a voice."""
        pj = _Projector(self.path)
        for line in (ln for ln in self._read_lines() if ln.strip()):
            if not pj.feed(line):
                break
        if pj.broken_at is not None and pj.broken_at <= pj.last_seq:
            return pj.records[: pj.broken_at - 1]
        return pj.records

    def chain_head(self) -> Optional[Tuple[int, str]]:
        """(seq, line hash) of the last record of :meth:`chain_records`."""
        recs = self.chain_records()
        if not recs:
            return None
        n = len(recs)
        pj = _Projector(self.path)
        for line in (ln for ln in self._read_lines() if ln.strip()):
            if pj.last_seq >= n or not pj.feed(line):
                break
        return (pj.last_seq, pj.last_hash) if pj.last_seq == n else None

    def broken_at(self) -> Optional[int]:
        return self._state().broken_at

    def channel(self, speaker: str, channel: str) -> Optional[ChannelState]:
        return self._state().channels.get((speaker, channel))

    def channels(self, speaker: Optional[str] = None) -> List[ChannelState]:
        return [s for (sp, _), s in sorted(self._state().channels.items())
                if speaker is None or sp == speaker]

    def active(self, speaker: str, channel: str) -> Optional[Version]:
        st = self.channel(speaker, channel)
        return st.active if st is not None else None

    def legacy_snapshot(self, speaker: str) -> Optional[Version]:
        return self._state().legacy.get(speaker)

    def version(self, seq: int) -> Optional[Version]:
        return self._state().versions.get(int(seq))

    def nonce_used(self, nonce: str) -> bool:
        return bool(nonce) and nonce in self._state().nonces

    def impostors(self, channel: str, preparation: Any = None) -> List[Tuple[np.ndarray, Dict[str, Any]]]:
        return impostors_of(self._state().impostors, channel, preparation)

    def calibration(self, speaker: str, channel: str) -> Optional[Dict[str, Any]]:
        return self._state().calibrations.get((speaker, channel))

    def adversarial(self, speaker: str, channel: str, preparation: Any = None) -> List[AdversarialSet]:
        return adversarial_of(self._state().adversarial, speaker, channel, preparation)

    # -- writing ----------------------------------------------------------

    def append(self, event: str, *, speaker: str, channel: str, embedding: Any,
               provenance: Optional[Dict[str, Any]] = None, stats: Optional[Dict[str, Any]] = None,
               expect_parent: Optional[int] = None) -> Version:
        """Append one version. Raises :class:`LedgerIntegrityError` on a broken
        chain, :class:`StaleParentError` when *expect_parent* is no longer the
        channel's active version, ValueError on a malformed request."""
        if event not in _TEMPLATE_EVENTS:
            raise ValueError(f"unknown ledger event {event!r}")
        if not speaker or not channel:
            raise ValueError("a version needs a speaker and a channel")
        b64, dim, digest = encode_embedding(embedding)

        def build(state: _Projector, seq: int) -> Dict[str, Any]:
            st = state.channels.get((speaker, channel))
            if event in (EVENT_ACE, EVENT_ROLLBACK) and st is None:
                raise ValueError(f"{event} needs an enrolled anchor for {speaker!r} on {channel!r}")
            if expect_parent is not None and (st is None or st.active.seq != expect_parent):
                raise StaleParentError(
                    f"template of {channel!r} is now version "
                    f"{st.active.seq if st else None}, not {expect_parent}")
            return {
                "event": event, "speaker": speaker, "channel": channel,
                "anchor": (seq if event in (EVENT_ENROLL, EVENT_LEGACY_SNAPSHOT) else st.anchor.seq),
                "parent": (st.active.seq if st is not None and event != EVENT_LEGACY_SNAPSHOT else None),
                "dim": dim, "digest": digest, "embedding": b64,
                "provenance": _inherit_preparation(event, provenance, st), "stats": stats or {},
            }

        rec = self._append(build)
        logger.info("[VoiceprintLedger] %s %s/%s -> version %d (digest %s)", event, speaker, channel,
                    rec["seq"], digest)
        return self._version_of(rec)

    def append_evidence(self, event: str, *, speaker: str, channel: str,
                        embeddings: Any = None, provenance: Optional[Dict[str, Any]] = None,
                        stats: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Append an evidence event (impostor embeddings, labelled adversarial
        evidence, or a calibration). Same chain, same lock, same integrity
        rules as a template version. An adversarial set carries its label rows
        as ``provenance["rows"]``, one per embedding, and belongs to one
        speaker (whose voiceprint it tests)."""
        if event not in _EVIDENCE_EVENTS:
            raise ValueError(f"unknown evidence event {event!r}")
        if not speaker or not channel:
            raise ValueError("evidence needs a speaker (or ANY_SPEAKER) and a channel")
        if event == EVENT_ADVERSARIAL:
            if speaker == ANY_SPEAKER:
                raise ValueError("an adversarial set tests one speaker's voiceprint: name the speaker")
            n = len(embeddings) if embeddings is not None else 0
            provenance = {**(provenance or {}),
                          "rows": validate_adversarial_rows((provenance or {}).get("rows"), n)}
        rows: List[str] = []
        dim = 0
        if embeddings is not None:
            for e in embeddings:
                b64, d, _ = encode_embedding(e)
                if dim and d != dim:
                    raise ValueError("an impostor set holds embeddings of one dimension")
                dim = d
                rows.append(b64)
            if not rows:
                raise ValueError("an impostor set needs at least one embedding")

        def build(state: _Projector, seq: int) -> Dict[str, Any]:
            return {"event": event, "speaker": speaker, "channel": channel, "dim": dim,
                    "embeddings": rows, "provenance": provenance or {}, "stats": stats or {}}

        rec = self._append(build)
        logger.info("[VoiceprintLedger] %s %s/%s -> record %d (%d embedding(s))", event, speaker,
                    channel, rec["seq"], len(rows))
        return rec

    def _append(self, build: Any) -> Dict[str, Any]:
        import fcntl

        with self._lock:
            ensure_private_dir(self.path.parent)
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                with open(fd, "r+", encoding="utf-8", closefd=False) as fh:
                    fh.seek(0)
                    state = self._replay_lines([ln.rstrip("\n") for ln in fh if ln.strip()])
                if state.broken_at is not None:
                    why = (f"anchor {state.anchor.kind}: {state.anchor.reason}"
                           if state.anchor is not None and not state.anchor.ok else "hash chain broken")
                    raise LedgerIntegrityError(f"{self.path}: record {state.broken_at} on is not trusted ({why})")
                seq = state.last_seq + 1
                rec = {"schema": SCHEMA, "seq": seq, "prev": state.last_hash,
                       "at": float(self._clock()), **build(state, seq)}
                line = json.dumps(rec, sort_keys=True, separators=(",", ":"), default=_jsonable)
                # Signed BEFORE it exists (voiceprint_anchor): a record on disk
                # is always covered, and a crash is told apart from a deletion.
                from backend.voice_unlock import voiceprint_anchor as va

                lid, digest = va.ledger_id(self.path), _line_hash(line)
                try:
                    va.intend(lid, seq, digest)
                except (va.AnchorUnavailable, va.AnchorRefused) as exc:
                    raise LedgerIntegrityError(f"{self.path}: record {seq} not anchored, not written: {exc}") from exc
                os.write(fd, (line + "\n").encode("utf-8"))
                os.fsync(fd)
                try:
                    va.confirm(lid, seq, digest)
                except Exception as exc:  # noqa: BLE001 -- intended + written is anchored; said
                    logger.error("[VoiceprintLedger] record %d written, its anchor not confirmed: %s", seq, exc)
            finally:
                os.close(fd)
            self._key = None
        return rec

    def rollback(self, speaker: str, channel: str, *, reason: str, by: str) -> Version:
        """Put *channel*'s template back to its operator-enrolled anchor."""
        st = self.channel(speaker, channel)
        if st is None:
            raise ValueError(f"no enrolled anchor for {speaker!r} on {channel!r}")
        return self.append(EVENT_ROLLBACK, speaker=speaker, channel=channel,
                           embedding=st.anchor.embedding,
                           provenance={"reason": reason, "by": by, "restores": st.anchor.seq},
                           stats={"drift_before": round(st.drift, 6)},
                           expect_parent=st.active.seq)


def adoption_marker(ledger: Path) -> Path:
    """The file ``enroll_voiceprint anchor adopt`` writes beside the ledger
    after an adopt. The anchor itself is a Keychain item -- no file to watch
    -- so this is how another process's adopt reaches a follower's file
    watch. A PROMPT to judge the ledger again, never trust itself: the
    verdict is still read from the anchor."""
    return ledger.with_name(ledger.name + ".adopted")


def note_adoption(ledger: Path, seq: int) -> None:
    """Write :func:`adoption_marker` (atomically, readable by this user only)."""
    marker = adoption_marker(ledger)
    ensure_private_dir(marker.parent)
    tmp = marker.with_name(marker.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump({"seq": int(seq), "at": time.time()}, fh)
    os.replace(tmp, marker)


def projection_refresh_s() -> float:
    """How often the projection looks for appends made by another process
    (the operator's ``rollback``) -- ONLY where the system cannot say when
    the file changes (no kqueue: :mod:`backend.core.file_watch`). In-process
    appends are projected at once."""
    raw = (os.environ.get("JARVIS_VOICEPRINT_PROJECTION_REFRESH_S") or "").strip()
    try:
        v = float(raw) if raw else 1.0
        if 0.01 <= v <= 3600.0:
            return v
    except ValueError:
        pass
    logger.warning("[VoiceprintLedger] invalid JARVIS_VOICEPRINT_PROJECTION_REFRESH_S=%r; using 1.0", raw)
    return 1.0


class VoiceprintProjection:
    """The ledger's active state, materialised in memory: what verification reads.

    Event-sourced: the ledger is the only source of truth, and this is a
    projection of it -- per (speaker, channel) the anchor and current
    template (with the enrollment statistics the update bounds are derived
    from), the ``speaker_profiles`` print's genesis copy, and the grant
    nonces used. Its readers (:meth:`template` and the rest) touch only
    memory: no file is opened, stat'ed or parsed on the path of a command.

    * :meth:`start` builds it (in a worker thread) and then follows the file:
      an append made by this process is projected by :meth:`refresh` right
      after it is written; one made by another process (the operator's
      command), or an anchor it adopted (:func:`adoption_marker`), when the
      kernel says the file changed (kqueue, :mod:`backend.core.file_watch`)
      -- nothing is looked at in between. Without kqueue: every
      :func:`projection_refresh_s`.
    * :meth:`refresh` reads only the bytes appended since the last look and
      feeds them through the same chain verification as a full replay; a
      replaced or shortened file is rebuilt from scratch.
    * A record that does not verify stops the projection there: everything
      before it is served, :attr:`broken_at` says where it broke, and the
      writer refuses to append (:class:`LedgerIntegrityError`).
    * Missing or empty ledger: an empty, READY projection (nothing enrolled).
    * Each refresh projects into a copy and swaps it in whole, so a reader
      never sees a half-applied event.
    """

    def __init__(self, ledger: Optional[VoiceprintLedger] = None) -> None:
        self._ledger = ledger
        self._view: Optional[_Projector] = None
        self._key: Optional[Tuple[int, int, int]] = None
        self._offset = 0
        self._lock = threading.Lock()
        self._task: Optional[Any] = None
        #: What the last rebuild found (logged when it changes).
        self._built: Optional[Tuple[int, int, Optional[int]]] = None

    @property
    def ledger(self) -> VoiceprintLedger:
        return self._ledger if self._ledger is not None else get_voiceprint_ledger()

    @property
    def ready(self) -> bool:
        return self._view is not None

    @property
    def broken_at(self) -> Optional[int]:
        v = self._view
        return v.broken_at if v is not None else None

    @property
    def anchor_verdict(self) -> Any:
        v = self._view
        return v.anchor if v is not None else None

    # -- building (never on the command path) ---------------------------

    def rebuild(self) -> None:
        path = self.ledger.path
        with self._lock:
            key = self.ledger._stat_key()
            try:
                data = path.read_bytes()
            except FileNotFoundError:
                data = b""
            end = data.rfind(b"\n") + 1
            view = _project(path, data[:end].decode("utf-8", "replace").split("\n"), keep_history=False)
            self._view, self._key, self._offset = view, key, end
        summary = (len(view.channels), len(view.legacy), view.broken_at)
        if summary != self._built:
            self._built = summary
            logger.info("[VoiceprintLedger] projection built: %d channel template(s), %d stored-print "
                        "copy(ies)%s", len(view.channels), len(view.legacy),
                        f"; NOT USED from record {view.broken_at}" if view.broken_at else "")

    def refresh(self) -> bool:
        """Project whatever was appended since the last look. True if anything changed."""
        import copy

        with self._lock:
            key = self.ledger._stat_key()
            # A view the anchor did not vouch for is judged again each look:
            # the operator's `anchor adopt` (another process) leaves the
            # ledger file unchanged.
            unvouched = self._view is not None and self._view.anchor is not None and not self._view.anchor.ok
            if self._view is not None and key == self._key and not unvouched:
                return False
            whole = (unvouched or self._view is None or key is None or self._key is None
                     or key[0] != self._key[0] or key[1] < self._offset)
        if whole:
            self.rebuild()
            return True
        with self._lock:
            try:
                with open(self.ledger.path, "rb") as fh:
                    fh.seek(self._offset)
                    data = fh.read()
            except FileNotFoundError:
                data = b""
            end = data.rfind(b"\n") + 1
            view = copy.deepcopy(self._view)
            for line in data[:end].decode("utf-8", "replace").split("\n"):
                if line.strip() and not view.feed(line):
                    break
            # An applied record in doubt (see _Projector.feed), or records the
            # anchor does not cover: project the whole ledger again.
            from backend.voice_unlock import voiceprint_anchor as va

            suspect = view.broken_at is not None and view.broken_at <= view.last_seq
            if not suspect and end:
                verdict = va.verdict_for(self.ledger.path, view.hashes)
                suspect = not verdict.ok or verdict.trusted < view.last_seq
                view.anchor = verdict
            if not suspect:
                self._view, self._offset = view, self._offset + end
                self._key = key if end == len(data) else None   # a partial line: look again
        if suspect:
            self.rebuild()
        return True

    async def start(self) -> None:
        """Build the projection (off the loop) and follow the ledger. Idempotent. NEVER raises."""
        import asyncio

        try:
            loop = asyncio.get_running_loop()
            if self._view is None:
                await loop.run_in_executor(None, self.rebuild)
            if self._task is None or self._task.done():
                self._task = loop.create_task(self._follow())
        except Exception as exc:  # noqa: BLE001 -- unready is reported, not raised
            logger.error("[VoiceprintLedger] projection could not be built: %s: %s",
                         type(exc).__name__, exc)

    async def _follow(self) -> None:
        import asyncio

        from backend.core import file_watch

        loop = asyncio.get_running_loop()
        if not file_watch.available():
            while True:                                 # no kqueue: the timed look
                await asyncio.sleep(projection_refresh_s())
                await self._look(loop, None)
        path = self.ledger.path
        watch = await loop.run_in_executor(None, file_watch.FileWatch, (path, adoption_marker(path)))
        woken = asyncio.Event()
        loop.add_reader(watch.fileno(), woken.set)
        try:
            # What was appended after the projection was built and before the
            # watch was armed is in no event: looked at once, now.
            await self._look(loop, watch)
            while True:
                await woken.wait()
                woken.clear()                           # before the events are taken: a later one wakes again
                await self._look(loop, watch)
        finally:
            loop.remove_reader(watch.fileno())
            watch.close()

    async def _look(self, loop: Any, watch: Any) -> None:
        """Take the watch's events (re-arming it) and project what changed --
        one worker-thread hop, only when something may have."""
        def look() -> None:
            if watch is not None:
                watch.drain()
            self.refresh()
        try:
            await loop.run_in_executor(None, look)
        except Exception:  # noqa: BLE001 -- keep following; the next change looks again
            logger.debug("[VoiceprintLedger] projection refresh failed", exc_info=True)

    def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    # -- reading (memory only) --------------------------------------------

    def channel(self, speaker: str, channel: str) -> Optional[ChannelState]:
        v = self._view
        return v.channels.get((speaker, channel)) if v is not None else None

    def channels(self, speaker: Optional[str] = None) -> List[ChannelState]:
        v = self._view
        if v is None:
            return []
        return [s for (sp, _), s in sorted(v.channels.items()) if speaker is None or sp == speaker]

    def legacy(self, speaker: str) -> Optional[Version]:
        """The ``speaker_profiles`` print as the ledger holds it: its enrolled
        anchor's current template if it was enrolled, else its genesis copy."""
        v = self._view
        if v is None:
            return None
        st = v.channels.get((speaker, LEGACY_CHANNEL))
        return st.active if st is not None else v.legacy.get(speaker)

    def template(self, speaker: str, channel: str = "") -> Optional[Version]:
        """What an utterance from *channel* is compared with: that channel's
        template, else the stored print's. A MICROPHONE's channel
        (``client@profile``, ``command_identity.voiceprint_channel``) has only
        its own: the stored print names no microphone, and comparing a voice
        through one microphone with another's print is what scored the owner
        low (2026-11-28). None: not enrolled (or not built)."""
        from backend.core.command_identity import CHANNEL_DEVICE_SEPARATOR

        st = self.channel(speaker, channel) if channel else None
        if st is not None:
            return st.active
        return None if CHANNEL_DEVICE_SEPARATOR in (channel or "") else self.legacy(speaker)

    def speakers(self) -> List[str]:
        v = self._view
        if v is None:
            return []
        return sorted({sp for sp, _ in v.channels} | set(v.legacy))

    def nonce_used(self, nonce: str) -> bool:
        v = self._view
        return bool(nonce) and v is not None and nonce in v.nonces

    def impostors(self, channel: str, preparation: Any = None) -> List[Tuple[np.ndarray, Dict[str, Any]]]:
        v = self._view
        return impostors_of(v.impostors, channel, preparation) if v is not None else []

    def calibration(self, speaker: str, channel: str) -> Optional[Dict[str, Any]]:
        """The latest calibration of *speaker*'s template on *channel* (memory only)."""
        v = self._view
        return v.calibrations.get((speaker, channel)) if v is not None else None

    def adversarial(self, speaker: str, channel: str, preparation: Any = None) -> List[AdversarialSet]:
        """*speaker*'s labelled adversarial evidence on *channel* (memory only)."""
        v = self._view
        return adversarial_of(v.adversarial, speaker, channel, preparation) if v is not None else []


def _jsonable(obj: Any) -> Any:
    if isinstance(obj, (np.floating, np.integer)):
        return obj.item()
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    return str(obj)


_LEDGER: Optional[VoiceprintLedger] = None


def get_voiceprint_ledger() -> VoiceprintLedger:
    """The process's ledger reader (its path is resolved on every use, so the
    configured directory is always the one read)."""
    global _LEDGER
    if _LEDGER is None:
        _LEDGER = VoiceprintLedger()
    return _LEDGER


_PROJECTION: Optional[VoiceprintProjection] = None


def get_voiceprint_projection() -> VoiceprintProjection:
    global _PROJECTION
    if _PROJECTION is None:
        _PROJECTION = VoiceprintProjection()
    return _PROJECTION


def reset_voiceprint_ledger() -> None:
    """Testing seam (the ledger reader and its projection)."""
    global _LEDGER, _PROJECTION
    if _PROJECTION is not None:
        _PROJECTION.stop()
    _LEDGER = None
    _PROJECTION = None


__all__ = [
    "ADVERSARIAL_KINDS", "ADV_GENUINE_LIVE", "ADV_HUMAN", "ADV_ORIGINS", "ADV_REPLAY", "AdversarialSet",
    "EVENT_ADVERSARIAL", "validate_adversarial_rows",
    "ANY_SPEAKER", "ChannelState", "EVENT_ACE", "EVENT_CALIBRATION", "EVENT_IMPOSTORS", "EVENT_ENROLL", "EVENT_LEGACY_SNAPSHOT", "EVENT_ROLLBACK",
    "LEGACY_CHANNEL", "LedgerIntegrityError", "SCHEMA", "StaleParentError", "Version",
    "VoiceprintLedger", "VoiceprintProjection", "cosine", "get_voiceprint_projection",
    "projection_refresh_s", "decode_embedding", "embedding_digest", "encode_embedding",
    "ensure_private_dir", "get_voiceprint_ledger", "ledger_path", "reset_voiceprint_ledger",
    "voiceprint_dir",
]

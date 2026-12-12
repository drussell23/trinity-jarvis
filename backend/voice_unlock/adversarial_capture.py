"""
adversarial_capture - labelled evidence for the AdversarialEvaluator, captured live or from files.

WHAT IT GATHERS
---------------
Three kinds of evidence about one speaker's voiceprint (``voiceprint_ledger``
``adversarial_set`` rows):

* ``genuine_live``    the owner, live, through the microphone, in whatever
                      noise the room has -- what the identity threshold must
                      pass and the liveness test must call live;
* ``replay``          recordings of the owner played INTO the microphone (a
                      phone's speaker, a laptop's) -- the hard negatives an
                      identity threshold cannot reject, and the liveness
                      test must;
* ``human_impostor``  another person -- live through the microphone, or from
                      recordings (``origin: file``) that never crossed this
                      microphone or room and say so.

Each row is the clip's ECAPA embedding (the verifier's own path:
``voiceprint_calibration.embed_gate_wav``), the microphone it came through
(``CaptureDevice``), and what its signal measures (``pad_features``: SNR,
Cepstral Peak Prominence, effective band, spectral shape, clipping, crest).
No audio is kept, anywhere: the measures are taken while the clip is in
memory, which is why they are taken now and not when the evaluator fits.

LIVE CAPTURE
------------
The operator runs ``enroll_voiceprint adversarial capture --kind ...`` at the
Mac. It writes the enrollment grant with ``purpose: adversarial`` and the
session's labels (``raw_tap_enrollment``: the same private one-time grant,
the same trust boundary), renewed while the command runs. While it lives,
every turn the daemon reports is a sample of that kind instead of a command
(the voice loop asks this module, after enrollment, before anything else).
Rows accumulate in a private session file; nothing reaches the ledger until
the operator, ending the command, says to keep them -- then the command
appends them as ONE anchored ``adversarial_set`` and the grant's nonce is
spent. Discarded, expired or abandoned, the session file is removed.

A turn that continues another (the speaker paused and went on) carries the
other's words but only its own audio (the daemon cuts the resumption's voice
sample from where the speaker went on), so it is a row of its own beside the
other's, as in enrollment. A turn with JARVIS's
own voice in it is refused (nothing is spoken during a session).

FILES
-----
``enroll_voiceprint adversarial ingest DIR``: ``DIR/human/<person>/*`` are
recordings of other people, ``DIR/noise/<condition>/*`` rooms with nobody
talking. Any format the verifier's converter decodes. The command copies them
into the impostor inbox; the backend (its model warm) decodes, splits each
recording into utterances (``pad_features.utterances``), and records each as
a human row. Noise beds are mixed into every utterance, in memory, at the
SNRs the owner's own live captures were measured at -- the noise conditions
the identity threshold must hold in -- one augmented row per (utterance,
noise bed). With no live capture yet there are no SNRs to match, and the
mixing waits (the beds are kept only as long as the batch).

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

from backend.voice_unlock.voiceprint_ledger import (
    ADV_GENUINE_LIVE, ADV_HUMAN, ADV_REPLAY, EVENT_ADVERSARIAL, decode_embedding, encode_embedding,
    ensure_private_dir, get_voiceprint_ledger, get_voiceprint_projection, validate_adversarial_rows,
    voiceprint_dir,
)

logger = logging.getLogger("JARVIS.AdversarialCapture")

SESSION_SCHEMA = "adversarial_capture_session.1"
SESSION_DIR = "adversarial_capture"
KIND_ADVERSARIAL_FILES = "adversarial_files"
#: The command's words for the kinds, and what each must name.
KINDS = {"genuine": ADV_GENUINE_LIVE, "replay": ADV_REPLAY, "human": ADV_HUMAN}
FILE_KINDS = ("human", "noise")


def session_dir() -> Path:
    return voiceprint_dir() / SESSION_DIR


def session_path(nonce: str) -> Path:
    return session_dir() / f"{nonce}.jsonl"


def labels_for(kind: str, *, source: str = "", person: str = "", note: str = "") -> Dict[str, str]:
    """The labels a capture grant carries, checked: what the rows will say."""
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {sorted(KINDS)}")
    if KINDS[kind] == ADV_REPLAY and not source.strip():
        raise ValueError("a replay session names what plays the recordings (--source)")
    if KINDS[kind] == ADV_HUMAN and not person.strip():
        raise ValueError("a human session names the person by a label, not their name (--person)")
    out = {"kind": KINDS[kind]}
    if source.strip():
        out["source"] = source.strip()
    if person.strip():
        out["person"] = person.strip()
    if note.strip():
        out["note"] = note.strip()
    return out


def current_view(view: Any = None) -> Any:
    """*view*, else the process's ledger projection brought up to date. In
    the backend a follower keeps it current; in the operator's command
    nothing does -- it is built on first use and re-read after the command's
    own appends -- so every default-view reader here asks this (a stat when
    nothing changed)."""
    if view is not None:
        return view
    v = get_voiceprint_projection()
    v.refresh()
    return v


def owner_on(channel: str, speaker: str = "") -> Optional[str]:
    """The speaker whose voiceprint the evidence tests: the one named, else
    the one operator-enrolled on *channel* (the ledger's projection)."""
    from backend.core.command_identity import channel_selects

    view = current_view()
    states = [s for s in view.channels() if channel_selects(channel, s.channel) and (not speaker or s.speaker == speaker)]
    return states[0].speaker if states else None


# ---------------------------------------------------------------------------
# The session file (backend writes, the operator's command keeps or discards)
# ---------------------------------------------------------------------------


def _append_line(path: Path, obj: Dict[str, Any]) -> None:
    ensure_private_dir(path.parent)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(fd, (json.dumps(obj, sort_keys=True, default=str) + "\n").encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)


def read_session(nonce: str) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
    """(header, rows) of a session, in the order written. A row whose turn
    continues another stands beside it: its audio is the resumption's own,
    not the earlier turn's again. Unreadable lines are skipped -- the file is
    append-only and a torn last line is a crash mid-write."""
    header: Optional[Dict[str, Any]] = None
    rows: Dict[str, Dict[str, Any]] = {}
    try:
        with open(session_path(nonce), "r", encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except FileNotFoundError:
        return None, []
    for line in lines:
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if rec.get("type") == "session" and rec.get("schema") == SESSION_SCHEMA:
            header = rec
        elif rec.get("type") == "row":
            rows[str(rec.get("utterance_id") or len(rows))] = rec
    return header, list(rows.values())


def keep(nonce: str, *, ledger: Any = None) -> Dict[str, Any]:
    """Append the session's rows as one anchored adversarial set and remove
    the file. Raises ValueError (nothing kept, the file left for another try)
    when there is nothing to keep or the evidence does not validate."""
    header, rows = read_session(nonce)
    if header is None:
        raise ValueError("no such capture session")
    if not rows:
        raise ValueError("the session took no sample")
    # Each live row, then the synthetic replays made from it (same line:
    # a continuation that replaces the row replaces them too).
    entries = [e for r in rows for e in [r, *(r.get("synthetic") or [])]]
    embeddings = [decode_embedding(e["embedding"], int(e["dim"])) for e in entries]
    labels = [e["row"] for e in entries]
    validate_adversarial_rows(labels, len(embeddings))
    book = ledger if ledger is not None else get_voiceprint_ledger()
    rec = book.append_evidence(EVENT_ADVERSARIAL, speaker=str(header["speaker"]), channel=str(header["channel"]),
                               embeddings=embeddings,
                               provenance={"grant": nonce, "origin": "live", "session": header.get("labels") or {},
                                           "started_at": header.get("at"), "rows": labels,
                                           **({"preprocessing": header["preprocessing"]}
                                              if isinstance(header.get("preprocessing"), dict) else {})})
    discard(nonce)
    _recalibrate(str(header["speaker"]), str(header["channel"]), ledger)
    return rec


def _recalibrate(speaker: str, channel: str, ledger: Any = None) -> None:
    """New evidence: re-derive (the identity evaluation is part of it)."""
    from backend.voice_unlock.voiceprint_calibration import recalibrate

    recalibrate(speaker, channel, ledger=ledger)


def discard(nonce: str) -> bool:
    try:
        session_path(nonce).unlink()
        return True
    except FileNotFoundError:
        return False


def sweep(live_nonce: str = "") -> List[str]:
    """Remove session files no live grant owns (a crash, a killed command).
    Returns the nonces removed."""
    gone: List[str] = []
    try:
        for p in session_dir().glob("*.jsonl"):
            if p.stem != live_nonce:
                p.unlink(missing_ok=True)
                gone.append(p.stem)
    except FileNotFoundError:
        pass
    return gone


# ---------------------------------------------------------------------------
# A live capture session: ONE lifecycle, whichever front end runs it
# ---------------------------------------------------------------------------
#
# The operator starts a session at the Mac -- ``enroll_voiceprint adversarial
# capture`` in a terminal, or the capture key in JARVIS's own terminal
# (``console_capture``) -- and only the operator, at that keyboard, keeps what
# it took. Both drive this object, so what may open a session, how it is kept
# alive and how it ends cannot drift between them.


class CaptureRefused(Exception):
    """A session that may not open, and why (said to the operator as is)."""


class CaptureLabelsInvalid(CaptureRefused, ValueError):
    """Refused because the request does not say what is captured (a usage
    error: the CLI's exit 2, not a state of the world)."""


def capture_target(channel: str, speaker: str = "") -> Tuple[str, str]:
    """(speaker, channel) a session records evidence for, or CaptureRefused:
    the ledger is not trusted (evidence would rest on it), or nobody is
    operator-enrolled on *channel* (the evidence would test no voiceprint)."""
    v = get_voiceprint_ledger().anchor_verdict()
    if v is not None and not v.ok:
        raise CaptureRefused(f"the voiceprint ledger is not trusted ({v.kind}: {v.reason}); evidence cannot be "
                             f"recorded (see `enroll_voiceprint anchor`)")
    owner = owner_on(channel, speaker)
    if owner is None:
        raise CaptureRefused(f"no operator-enrolled voiceprint on {channel}: enroll first")
    return owner, channel


def describe_labels(labels: Dict[str, str]) -> str:
    """What a session's samples are, as the operator is told."""
    return {ADV_GENUINE_LIVE: "you, speaking naturally",
            ADV_REPLAY: f"recordings of you played through {labels.get('source')}",
            ADV_HUMAN: f"{labels.get('person')} speaking"}[labels["kind"]]


def evidence_lines(speaker: str, channel: str, view: Any = None, preparation: Any = None) -> List[str]:
    """The evidence recorded for *speaker* on *channel*, one line per kind.
    With *preparation* (the print's), only what is prepared that way is
    listed as its evidence; what is recorded but prepared otherwise is
    named on one line as NOT counting for it, so a capture just kept never
    reads as "none yet"."""
    s = summary(speaker, channel, view, preparation)
    other: Dict[Tuple[str, str], int] = {}
    if preparation is not None:
        from backend.voice_unlock import voice_preparation as vp
        for st in current_view(view).adversarial(speaker, channel):
            if not vp.prepared_like(st.provenance, preparation):
                p = vp.of_provenance(st.provenance)
                key = p.key if p is not None else "an unknown preparation"
                for r in st.rows:
                    k = (key, str(r.get("kind")))
                    other[k] = other.get(k, 0) + 1
    aside = ([f"  not counted for this print (prepared as {preparation.key}): "
              + "; ".join(f"{kind} {n} row(s) prepared as {key}" for (key, kind), n in sorted(other.items()))]
             if other else [])
    if not s:
        return [f"adversarial evidence for {speaker} on {channel}: none yet"] + aside
    out = [f"adversarial evidence for {speaker} on {channel}:"]
    for kind, d in sorted(s.items()):
        extra = [f"{len(d['people'])} people" if d["people"] else "",
                 f"via {', '.join(d['sources'])}" if d["sources"] else "",
                 f"SNR {d['snr_db'][0]}..{d['snr_db'][1]} dB" if d["snr_db"] else "",
                 f"from {', '.join(d['origins'])}", f"devices {', '.join(d['devices'])}" if d["devices"] else ""]
        out.append(f"  {kind:<15} {d['rows']:>4} row(s)  " + "; ".join(x for x in extra if x))
    return out + aside


def session_poll_s() -> float:
    """How often a running session renews its grant and reads its progress
    (``JARVIS_VOICE_ENROLL_CLI_POLL_MS``: one setting for every front end)."""
    from backend.voice.voiceprint_enrollment import _env_float

    return _env_float("JARVIS_VOICE_ENROLL_CLI_POLL_MS", 200.0, 10.0, 5000.0) / 1000.0


class CaptureSession:
    """One operator-started capture: its grant (raw_tap_enrollment, purpose
    adversarial, bound to the operator's terminal), its progress, its end.

    Blocking file I/O throughout: run it off any event loop."""

    def __init__(self, grant: Any, labels: Dict[str, str]) -> None:
        self.grant = grant
        self.labels = dict(labels)
        self._offset = 0
        self.count = 0
        self.closed = False

    @property
    def speaker(self) -> str:
        return str(self.grant.speaker)

    @property
    def channel(self) -> str:
        return str(self.grant.channel)

    @classmethod
    def open(cls, *, kind: str, channel: str, tty: str, speaker: str = "", source: str = "",
             person: str = "", note: str = "") -> "CaptureSession":
        """Issue the session's grant. CaptureRefused (nothing opened): labels
        that do not say what is captured, no voiceprint to test, an untrusted
        ledger, or another operator session already open."""
        from backend.voice_unlock import raw_tap_enrollment as rte

        try:
            labels = labels_for(kind, source=source, person=person, note=note)
        except ValueError as exc:
            raise CaptureLabelsInvalid(str(exc)) from None
        owner, channel = capture_target(channel, speaker)
        live, _why = rte.read_grant()
        if live is not None:
            raise CaptureRefused(f"another session ({live.purpose}) is open until "
                                 f"{time.strftime('%H:%M:%S', time.localtime(live.expires_at))}; finish it first")
        sweep()
        return cls(rte.issue_grant(channel=channel, speaker=owner, tty=tty, purpose=rte.PURPOSE_ADVERSARIAL,
                                   labels=labels), labels)

    def progress(self) -> List[Dict[str, Any]]:
        """What the backend reported since the last call (samples taken or
        refused, a failure); the running count follows it."""
        from backend.voice_unlock.raw_tap_enrollment import read_progress

        records, self._offset = read_progress(self.grant.nonce, self._offset)
        for rec in records:
            self.count = int(rec.get("count") or self.count)
        return records

    def renew(self) -> bool:
        """Keep the session open one more idle period. False: its grant was
        withdrawn or replaced -- the session is over and keeps nothing."""
        from backend.voice_unlock.raw_tap_enrollment import renew_grant

        renewed = renew_grant(self.grant)
        if renewed is None:
            return False
        self.grant = renewed
        return True

    def close(self) -> None:
        """No more samples: the grant is revoked (idempotent)."""
        from backend.voice_unlock.raw_tap_enrollment import revoke_grant

        if not self.closed:
            revoke_grant(self.grant.nonce)
            self.closed = True

    def rows(self) -> List[Dict[str, Any]]:
        return read_session(self.grant.nonce)[1]

    def keep(self) -> Dict[str, Any]:
        """Append the samples as one anchored adversarial set (and re-derive
        the calibration). Only the operator's own answer calls this."""
        self.close()
        return keep(self.grant.nonce)

    def discard(self) -> None:
        self.close()
        discard(self.grant.nonce)


# ---------------------------------------------------------------------------
# One clip -> one row (shared by live turns and files)
# ---------------------------------------------------------------------------


async def _synthetic_replays(kind: str, x: np.ndarray, rate: int, basis: str, live_row: Dict[str, Any],
                             svc: Any, preparation: Any) -> List[Dict[str, Any]]:
    """For an owner's live capture: its synthetic replays (``replay_synthesis``),
    each measured and embedded the way a captured clip is, as
    ``origin: synthetic`` replay rows on the same device. They bootstrap
    the liveness verdict ACE learns on, and nothing else. Never raises: a
    failure costs the bootstrap rows, not the live sample."""
    if kind != ADV_GENUINE_LIVE:
        return []
    try:
        from backend.voice_unlock import pad_features, replay_synthesis as rs
        from backend.voice_unlock.voiceprint_calibration import embed_through_the_gate_path

        out: List[Dict[str, Any]] = []
        device = {"key": live_row.get("device_key"), "uid": live_row.get("device_uid", ""),
                  "name": live_row.get("device", ""), "transport": live_row.get("transport", "")}
        loop = asyncio.get_running_loop()
        for prof, y in await loop.run_in_executor(None, rs.replays_of, x, rate):
            feats = await loop.run_in_executor(None, lambda y=y: pad_features.measure(y, rate, basis=basis))
            if not feats.get("speech_frames") or not isinstance(feats.get("snr_db"), (int, float)):
                continue
            emb = await embed_through_the_gate_path(np.asarray(y, dtype="<f4").tobytes(), rate, svc,
                                                    preparation=preparation)
            if emb is None:
                continue
            b64, dim, _ = encode_embedding(emb)
            row = make_row(ADV_REPLAY, origin=rs.ORIGIN, device=device, features=feats,
                           labels={"source": f"{rs.ORIGIN}:{prof.name}"},
                           synthesis={"schema": rs.SCHEMA, **prof.as_dict()})
            out.append({"embedding": b64, "dim": dim, "row": row})
        return out
    except Exception as exc:  # noqa: BLE001
        logger.warning("[AdversarialCapture] synthetic replays not made: %s: %s", type(exc).__name__, exc)
        return []


async def _service() -> Any:
    from backend.hud.voice_identity import get_voice_identity

    return await get_voice_identity().service()


def make_row(kind: str, *, origin: str, device: Any, features: Dict[str, Any],
             labels: Dict[str, str], **extra: Any) -> Dict[str, Any]:
    dev = device.as_dict() if hasattr(device, "as_dict") else dict(device or {})
    row = {"kind": kind, "origin": origin, "device_key": dev.get("key") or "", "device_uid": dev.get("uid", ""),
           "device": dev.get("name", ""), "transport": dev.get("transport", ""),
           "snr_db": features.get("snr_db"), "features": features}
    for k in ("source", "person", "note"):
        if labels.get(k):
            row[k] = labels[k]
    row.update(extra)
    return row


#: The device key of a recording supplied as a file: no microphone of this Mac.
FILE_DEVICE = {"key": "file", "name": "operator-supplied recording", "uid": "", "transport": "file"}


# ---------------------------------------------------------------------------
# Live capture: the voice loop's turn taker while a capture grant lives
# ---------------------------------------------------------------------------


class AdversarialCapture:
    """Takes the daemon's turns as labelled evidence while an adversarial
    grant is live (``raw_tap_enrollment.PURPOSE_ADVERSARIAL``)."""

    def __init__(self) -> None:
        self._nonce = ""
        #: The open session's preparation (``voice_preparation``), fixed when it began.
        self._prep: Any = None
        self._count = 0
        #: Turns are taken in the order they arrive (asyncio.Lock is FIFO):
        #: the voice loop handles turns concurrently, and the rows are
        #: written in the order the turns were spoken.
        self._order: Optional[Tuple[Any, asyncio.Lock]] = None      # (its event loop, the lock)

    def pending(self) -> bool:
        from backend.voice_unlock.raw_tap_enrollment import grant_path

        try:
            return grant_path().exists() or bool(self._nonce)
        except Exception:  # noqa: BLE001
            return False

    async def handle_turn(self, utterance: Any, transcript: str, *, device: str = "", utterance_id: str = "",
                          continues: str = "", raw: Optional[Tuple[bytes, int]] = None) -> bool:
        """True: the turn was this session's (a sample, kept or refused); it
        is not a command. NEVER raises."""
        try:
            running = asyncio.get_running_loop()
            if self._order is None or self._order[0] is not running:
                self._order = (running, asyncio.Lock())
            async with self._order[1]:
                return await self._handle(utterance, transcript, utterance_id, continues, raw)
        except Exception as exc:  # noqa: BLE001 -- a fault is said; the loop goes on
            logger.exception("[AdversarialCapture] turn failed: %s", exc)
            if self._nonce:
                from backend.voice_unlock.raw_tap_enrollment import append_progress

                append_progress(self._nonce, "refused", f"internal error: {type(exc).__name__}")
                return True
            return False

    async def _handle(self, utterance: Any, transcript: str, utterance_id: str, continues: str,
                      raw: Optional[Tuple[bytes, int]]) -> bool:
        from backend.voice_unlock import raw_tap_enrollment as rte

        # The grant names the capture client; the evidence is the microphone's
        # (command_identity.voiceprint_channel), tested against that microphone's print.
        from backend.core.command_identity import channel_client, voiceprint_channel
        channel = voiceprint_channel(utterance)
        grant, why = rte.read_grant()
        if grant is None or grant.purpose != rte.PURPOSE_ADVERSARIAL or grant.channel != channel_client(channel):
            if self._nonce:
                logger.info("[AdversarialCapture] session %s ended (%s)", self._nonce[:8], why or "other session")
                self._nonce, self._count = "", 0
            return False
        say = lambda event, text, **kw: rte.append_progress(grant.nonce, event, text, **kw)  # noqa: E731
        if self._nonce != grant.nonce:
            speaker = owner_on(channel, grant.speaker)
            if speaker is None:
                say("failed", f"no operator-enrolled voiceprint on {channel}: enroll first")
                rte.revoke_grant(grant.nonce)
                return True
            self._nonce, self._count = grant.nonce, 0
            from backend.voice_unlock import voice_preparation as vp
            self._prep = vp.current()                      # the session's one preparation, recorded with it
            _append_line(session_path(grant.nonce), {"type": "session", "schema": SESSION_SCHEMA,
                                                     "preprocessing": self._prep.stamp(),
                                                     "nonce": grant.nonce, "speaker": speaker, "channel": channel,
                                                     "labels": grant.labels, "at": time.time()})
            say("begin", f"Capturing {grant.labels.get('kind')} evidence for {speaker}'s voiceprint.")
        kind = grant.labels.get("kind", "")
        if getattr(utterance, "contaminated", False):
            say("refused", "My own voice was in that one, so it is not evidence of anything.",
                transcript=transcript[:120])
            return True
        wav = getattr(utterance, "audio", None)
        if not wav:
            say("refused", "That turn reached me without its audio.", transcript=transcript[:120])
            return True
        from backend.voice_unlock import pad_features
        from backend.voice_unlock.voiceprint_calibration import embed_gate_wav

        x, rate, basis = pad_features.turn_floats(raw, wav)
        features = pad_features.measure(x, rate, basis=basis)
        if not features.get("speech_frames"):
            say("refused", "I heard no speech in that one.", transcript=transcript[:120])
            return True
        svc = await _service()
        emb = await embed_gate_wav(wav, svc, preparation=self._prep,
                                   spans=getattr(utterance, "voiced_spans", None)) if svc is not None else None
        if emb is None:
            say("refused", "My voice model could not read that one.", transcript=transcript[:120])
            return True
        row = make_row(kind, origin="live", device=getattr(utterance, "device", None) or {"key": f"name:{channel}"},
                       features=features, labels=grant.labels)
        b64, dim, _ = encode_embedding(emb)
        synthetic = await _synthetic_replays(kind, x, rate, basis, row, svc, self._prep) if svc is not None else []
        _append_line(session_path(grant.nonce), {"type": "row", "utterance_id": utterance_id,
                                                 "continues": continues, "embedding": b64, "dim": dim, "row": row,
                                                 "synthetic": synthetic})
        _, rows = read_session(grant.nonce)
        self._count = len(rows)
        snr = features.get("snr_db")
        say("sample", f"Got it: {self._count} sample(s)" + (f", SNR {snr:.1f} dB" if isinstance(snr, float) else "")
            + (f"; {len(synthetic)} synthetic replay(s) made from it" if synthetic else "") + ".",
            count=self._count, snr_db=snr, synthetic=len(synthetic), transcript=transcript[:120])
        return True


_CAPTURE: Optional[AdversarialCapture] = None


def get_adversarial_capture() -> AdversarialCapture:
    global _CAPTURE
    if _CAPTURE is None:
        _CAPTURE = AdversarialCapture()
    return _CAPTURE


def reset_adversarial_capture() -> None:
    """Testing seam."""
    global _CAPTURE
    _CAPTURE = None


# ---------------------------------------------------------------------------
# Files: queued by the command, embedded by the backend's inbox follower
# ---------------------------------------------------------------------------


def collect_files(root: Path) -> List[Tuple[str, str, Path]]:
    """(kind, label, path) for every file under ``root/human/<person>/`` and
    ``root/noise/<condition>/``. Raises ValueError for any other layout."""
    out: List[Tuple[str, str, Path]] = []
    if not root.is_dir():
        raise ValueError(f"{root} is not a directory")
    for top in sorted(p for p in root.iterdir() if not p.name.startswith(".")):
        if not top.is_dir() or top.name not in FILE_KINDS:
            raise ValueError(f"{top}: expected only {'/ and '.join(FILE_KINDS)}/ here")
        for label_dir in sorted(p for p in top.iterdir() if not p.name.startswith(".")):
            if not label_dir.is_dir():
                raise ValueError(f"{label_dir}: put files in {top.name}/<label>/, one folder per "
                                 f"{'person' if top.name == 'human' else 'condition'}")
            for f in sorted(p for p in label_dir.rglob("*") if p.is_file() and not p.name.startswith(".")):
                out.append((top.name, label_dir.name, f))
    if not any(k == "human" for k, _, _ in out):
        raise ValueError("no recordings of other people (human/<person>/...)")
    return out


def queue_files(root: Path, *, channel: str, speaker: str) -> Tuple[Path, int]:
    """Copy the recordings into a new impostor-inbox batch (the operator's
    originals are untouched) for the backend to embed."""
    from backend.voice_unlock.voiceprint_calibration import queue_batch

    found = collect_files(root)
    staging = ensure_private_dir(voiceprint_dir() / ".adversarial_staging") / f"{os.getpid()}-{time.time_ns()}"
    staging.mkdir(mode=0o700)
    files: Dict[str, Path] = {}
    items: List[Dict[str, Any]] = []
    try:
        for i, (kind, label, src) in enumerate(found):
            name = f"{i:05d}{src.suffix.lower()}"
            shutil.copy2(src, staging / name)
            files[name] = staging / name
            items.append({"file": name, "kind": kind, "label": label})
        batch = queue_batch(channel=channel, basis="operator recordings (adversarial)", items=items, files=files,
                            extra={"kind": KIND_ADVERSARIAL_FILES, "speaker": speaker})
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return batch, len(items)


async def _decode(path: Path) -> Tuple[np.ndarray, int]:
    """Any format the verifier's converter decodes -> mono float at the
    verifier's rate (``AudioFormatConverter``: the same decoding as a sample)."""
    from backend.voice.audio_format_converter import AudioFormatConverter

    conv = AudioFormatConverter()
    pcm = await conv.ensure_pcm_format_async(path.read_bytes())
    if isinstance(pcm, tuple):
        pcm = pcm[0]
    if not pcm:
        raise ValueError(f"{path.name}: could not be decoded")
    return np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0, int(conv.config.target_sample_rate)


def genuine_snrs(speaker: str, channel: str, view: Any = None) -> List[float]:
    """The SNRs the owner's live captures were measured at, in capture order.
    *view*: the projection (default) or a ledger -- both answer ``adversarial``."""
    v = current_view(view)
    out: List[float] = []
    for s in v.adversarial(speaker, channel):
        _, rows = s.of_kind(ADV_GENUINE_LIVE)
        out.extend(float(r["snr_db"]) for r in rows if isinstance(r.get("snr_db"), (int, float)))
    return out


def mix_at_snr(speech: np.ndarray, noise: np.ndarray, snr_db: float, rate: int, offset: int = 0) -> np.ndarray:
    """*speech* with *noise* (looped from *offset*) added so the speech frames'
    power stands *snr_db* above it; scaled down as a whole if the sum would
    clip (that keeps the SNR and adds no flat tops)."""
    from backend.voice.voiceprint_enrollment import frame_classes

    n = speech.size
    reps = int(np.ceil((offset + n) / max(1, noise.size)))
    bed = np.tile(noise, max(1, reps))[offset: offset + n].astype(np.float64)
    energies, loud = frame_classes(speech, max(1, rate // 20))
    ps = float(np.mean(energies[loud])) if loud.any() else float(np.mean(speech.astype(np.float64) ** 2))
    pn = float(np.mean(bed ** 2))
    if pn <= 0 or ps <= 0:
        return speech.copy()
    mixed = speech.astype(np.float64) + bed * np.sqrt(ps / (pn * 10 ** (snr_db / 10.0)))
    peak = float(np.max(np.abs(mixed)))
    if peak >= 1.0:
        # Strictly below full scale in float32 (the format it is used in).
        mixed = mixed / peak * float(np.nextafter(np.float32(1.0), np.float32(0.0)))
    return mixed.astype(np.float32)


async def ingest_files_batch(batch: Path, spec: Dict[str, Any], svc: Any, book: Any, *,
                             preparation: Any = None) -> int:
    """Embed a queued file batch into one adversarial set, prepared by
    *preparation* (default the policy's current) and recorded with it.
    Returns rows recorded."""
    from backend.voice_unlock import voice_preparation as vp
    prep = preparation or vp.current()
    from backend.audio.mac_voice_loop import verifier_min_s
    from backend.voice_unlock import pad_features
    from backend.voice_unlock.voiceprint_calibration import embed_through_the_gate_path

    speaker, channel = str(spec.get("speaker") or ""), str(spec["channel"])
    if not speaker:
        raise ValueError("the batch names no speaker whose voiceprint it tests")
    humans: List[Tuple[str, np.ndarray, int]] = []
    beds: List[Tuple[str, np.ndarray]] = []
    for item in spec.get("items") or []:
        try:
            x, rate = await _decode(batch / str(item["file"]))
        except Exception as exc:  # noqa: BLE001 -- one bad file is skipped, said
            logger.warning("[AdversarialCapture] %s/%s skipped: %s", item.get("kind"), item.get("label"), exc)
            continue
        if item.get("kind") == "noise":
            beds.append((str(item["label"]), x))
            continue
        for a, b in pad_features.utterances(x, rate, min_s=verifier_min_s()):
            humans.append((str(item["label"]), x[a:b], rate))
    targets = genuine_snrs(speaker, channel, book)
    if beds and not targets:
        logger.info("[AdversarialCapture] %d noise bed(s) not mixed: no live capture of the owner yet, so "
                    "no SNR to match (capture --kind genuine first)", len(beds))
    embs: List[np.ndarray] = []
    rows: List[Dict[str, Any]] = []
    k = 0

    async def add(clip: np.ndarray, rate: int, person: str, **extra: Any) -> None:
        emb = await embed_through_the_gate_path(clip.astype("<f4").tobytes(), rate, svc, preparation=prep)
        if emb is None:
            return
        feats = pad_features.measure(clip, rate, basis="file")
        embs.append(emb)
        rows.append(make_row(ADV_HUMAN, origin="file", device=FILE_DEVICE, features=feats,
                             labels={"person": person}, **extra))

    for person, clip, rate in humans:
        await add(clip, rate, person)
        if targets:
            for bed_label, bed in beds:
                target = targets[k % len(targets)]
                mixed = mix_at_snr(clip, bed, target, rate, offset=(k * clip.size) % max(1, bed.size))
                k += 1
                await add(mixed, rate, person, augmented={"noise": bed_label, "target_snr_db": target})
    if not embs:
        logger.warning("[AdversarialCapture] batch %s: no utterance long enough to embed", batch.name)
        return 0
    import asyncio

    await asyncio.get_running_loop().run_in_executor(None, lambda: book.append_evidence(
        EVENT_ADVERSARIAL, speaker=speaker, channel=channel, embeddings=embs,
        provenance={"origin": "file", "batch": batch.name, "requested_at": spec.get("created_at"),
                    "noise_beds": sorted({b for b, _ in beds}), "rows": rows, "preprocessing": prep.stamp()}))
    logger.info("[AdversarialCapture] batch %s: %d human row(s) recorded (%d augmented with noise)",
                batch.name, len(rows), sum(1 for r in rows if r.get("augmented")))
    await asyncio.get_running_loop().run_in_executor(None, lambda: _recalibrate(speaker, channel, book))
    return len(rows)


# ---------------------------------------------------------------------------
# What has been gathered
# ---------------------------------------------------------------------------


def summary(speaker: str, channel: str, view: Any = None, preparation: Any = None) -> Dict[str, Any]:
    """Counts per kind: rows, people, sources, devices, SNR range, origins --
    of the sets prepared as *preparation* when it is given (what counts for a
    print prepared that way: ``voice_preparation``)."""
    v = current_view(view)
    out: Dict[str, Dict[str, Any]] = {}
    for s in v.adversarial(speaker, channel, preparation=preparation):
        for r in s.rows:
            k = out.setdefault(str(r.get("kind")), {"rows": 0, "people": set(), "sources": set(),
                                                    "devices": set(), "origins": set(), "snr": []})
            k["rows"] += 1
            if r.get("person"):
                k["people"].add(r["person"])
            if r.get("source"):
                k["sources"].add(r["source"])
            k["devices"].add(r.get("device") or r.get("device_key"))
            k["origins"].add(r.get("origin"))
            if isinstance(r.get("snr_db"), (int, float)):
                k["snr"].append(float(r["snr_db"]))
    return {kind: {"rows": d["rows"], "people": sorted(d["people"]), "sources": sorted(d["sources"]),
                   "devices": sorted(x for x in d["devices"] if x), "origins": sorted(x for x in d["origins"] if x),
                   "snr_db": [round(min(d["snr"]), 1), round(max(d["snr"]), 1)] if d["snr"] else None}
            for kind, d in out.items()}


__all__ = ["AdversarialCapture", "CaptureLabelsInvalid", "CaptureRefused", "CaptureSession", "FILE_DEVICE", "FILE_KINDS", "KINDS",
           "KIND_ADVERSARIAL_FILES", "SESSION_SCHEMA", "capture_target", "collect_files", "describe_labels", "discard",
           "evidence_lines", "session_poll_s", "genuine_snrs", "get_adversarial_capture", "ingest_files_batch", "keep",
           "labels_for", "make_row", "mix_at_snr", "owner_on", "queue_files", "read_session",
           "reset_adversarial_capture", "session_path", "summary", "sweep"]

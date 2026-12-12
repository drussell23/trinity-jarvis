"""
raw_tap_enrollment - the operator enrolls their voiceprint through the audio daemon's raw tap.

THE AUTHORITY
-------------
When the voice no longer verifies, it cannot be what authorises replacing
the print it fails against. The authority is the logged-in operator at the
Mac running ``python -m backend.voice_unlock.enroll_voiceprint enroll``: it
writes a GRANT -- ``<voiceprint dir>/enrollment_grant.json``, created 0600
in a 0700 directory, by this uid, naming a one-time nonce and an expiry
(``JARVIS_VOICE_ENROLL_IDLE_S``, the enrollment's own idle limit). The
backend honours a grant only if it is owned by the backend's own uid, is
readable by nobody else, has not expired, and its nonce has never been used
(the ledger records the nonce of every enrollment). That is the same trust
boundary as the daemon's channel key and socket: this user, on this Mac.

THE SAMPLES
-----------
While a grant is live, every turn the daemon reports (``turn_end``) is a
sample instead of a command -- the voice loop asks :meth:`RawTapEnrollment.pending`
before anything else. The audio is the turn's ``voice_sample``: the raw tap,
level-normalised and converted exactly as the voice gate receives it
(``mac_voice_loop.biometric_audio``), so the print is built from the same
signal it will be compared with. The enrollment desk
(``backend.voice.voiceprint_enrollment``) judges each one with the
verifier's own decoder and ECAPA extractor; an echo-contaminated sample is
refused, as is one too short for the verifier or of too low a quality.

Progress is appended to ``<voiceprint dir>/enrollment_progress.jsonl``
(keyed by the grant's nonce) for the command to show. Nothing is spoken:
JARVIS talking during an enrollment would put its own voice into the next
sample. Removing the grant (Ctrl-C in the command) ends the session and
keeps nothing.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import stat
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from backend.voice_unlock.voiceprint_ledger import (
    ensure_private_dir, get_voiceprint_ledger, get_voiceprint_projection, voiceprint_dir,
)

logger = logging.getLogger("JARVIS.RawTapEnrollment")

GRANT_SCHEMA = "voiceprint_enrollment_grant.1"
#: What a grant authorises the next turns to be. One grant file, so one
#: session at a time owns the turns: an enrollment or an adversarial capture
#: (``adversarial_capture``), never both. A grant without a purpose is an
#: enrollment (every grant written before purposes existed).
PURPOSE_ENROLL = "enroll"
PURPOSE_ADVERSARIAL = "adversarial"
PURPOSES = (PURPOSE_ENROLL, PURPOSE_ADVERSARIAL)
#: A grant label: "1" starts the print afresh, discarding what an earlier
#: unfinished run kept (``enrollment_staging``).
LABEL_FRESH = "fresh"
PROGRESS_SCHEMA = "voiceprint_enrollment_progress.1"
GRANT_NAME = "enrollment_grant.json"
PROGRESS_NAME = "enrollment_progress.jsonl"


def grant_path() -> Path:
    return voiceprint_dir() / GRANT_NAME


def progress_path() -> Path:
    return voiceprint_dir() / PROGRESS_NAME


@dataclass(frozen=True)
class Grant:
    nonce: str
    channel: str
    speaker: str
    issued_at: float
    expires_at: float
    uid: int
    tty: str
    purpose: str = PURPOSE_ENROLL
    #: What the session's turns are (an adversarial capture's kind, source,
    #: person label): the operator's statement, recorded with the evidence.
    labels: Dict[str, str] = field(default_factory=dict)

    def expired(self, now: Optional[float] = None) -> bool:
        return (now if now is not None else time.time()) >= self.expires_at


def issue_grant(*, channel: str, speaker: str = "", ttl_s: Optional[float] = None,
                tty: str = "", purpose: str = PURPOSE_ENROLL,
                labels: Optional[Dict[str, str]] = None) -> Grant:
    """Write a grant (the operator's command does this). Atomic, 0600."""
    from backend.voice.voiceprint_enrollment import idle_seconds

    if purpose not in PURPOSES:
        raise ValueError(f"unknown grant purpose {purpose!r}")
    now = time.time()
    g = Grant(nonce=secrets.token_hex(16), channel=channel, speaker=speaker, issued_at=now,
              expires_at=now + (ttl_s if ttl_s is not None else idle_seconds()),
              uid=os.getuid(), tty=tty, purpose=purpose, labels=dict(labels or {}))
    _write_grant(g)
    return g


def renew_grant(g: Grant, ttl_s: Optional[float] = None) -> Optional[Grant]:
    """Extend a live grant (same nonce): the operator's command does this
    while it runs, so a session lasts while the operator is at it and ends
    one idle period after the command stops. None if the grant on disk is no
    longer *g* (withdrawn, replaced, used)."""
    from backend.voice.voiceprint_enrollment import idle_seconds

    cur, _why = read_grant()
    if cur is None or cur.nonce != g.nonce:
        return None
    from dataclasses import replace

    renewed = replace(cur, expires_at=time.time() + (ttl_s if ttl_s is not None else idle_seconds()))
    _write_grant(renewed)
    return renewed


def _write_grant(g: Grant) -> None:
    d = ensure_private_dir(voiceprint_dir())
    tmp = d / f".{GRANT_NAME}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, json.dumps({"schema": GRANT_SCHEMA, **g.__dict__}).encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, grant_path())


def revoke_grant(nonce: str = "") -> bool:
    """Remove the grant (only *nonce*'s, when given). True if one was removed."""
    path = grant_path()
    try:
        if nonce:
            with open(path, "r", encoding="utf-8") as fh:
                if json.load(fh).get("nonce") != nonce:
                    return False
        path.unlink()
        return True
    except (FileNotFoundError, ValueError, OSError):
        return False


def read_grant() -> Tuple[Optional[Grant], str]:
    """The live grant, or (None, why not). Never trusts a file it should not."""
    path = grant_path()
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return None, "no grant"
    if st.st_uid != os.getuid():
        return None, f"grant owned by uid {st.st_uid}, not {os.getuid()}"
    if stat.S_IMODE(st.st_mode) & 0o077:
        return None, f"grant is readable by others (mode {stat.S_IMODE(st.st_mode):o})"
    try:
        dst = os.stat(path.parent)
        if dst.st_uid != os.getuid() or stat.S_IMODE(dst.st_mode) & 0o077:
            return None, "grant directory is not private to this user"
        with open(path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        if raw.get("schema") != GRANT_SCHEMA:
            return None, f"unknown grant schema {raw.get('schema')!r}"
        g = Grant(nonce=str(raw["nonce"]), channel=str(raw["channel"]),
                  speaker=str(raw.get("speaker") or ""), issued_at=float(raw["issued_at"]),
                  expires_at=float(raw["expires_at"]), uid=int(raw["uid"]),
                  tty=str(raw.get("tty") or ""), purpose=str(raw.get("purpose") or PURPOSE_ENROLL),
                  labels={str(k): str(v) for k, v in dict(raw.get("labels") or {}).items()})
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return None, f"unreadable grant ({type(exc).__name__})"
    if g.uid != os.getuid() or len(g.nonce) < 32:
        return None, "grant does not belong to this user"
    if g.purpose not in PURPOSES:
        return None, f"unknown grant purpose {g.purpose!r}"
    if g.expired():
        return None, "grant expired"
    view = get_voiceprint_projection()
    if (view.nonce_used(g.nonce) if view.ready else get_voiceprint_ledger().nonce_used(g.nonce)):
        return None, "grant already used"
    return g, ""


def append_progress(nonce: str, event: str, text: str = "", **extra: Any) -> None:
    """One progress record for the operator's command. NEVER raises."""
    try:
        ensure_private_dir(voiceprint_dir())
        fd = os.open(progress_path(), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, (json.dumps({"schema": PROGRESS_SCHEMA, "nonce": nonce, "at": time.time(),
                                      "event": event, "text": text, **extra},
                                     sort_keys=True, default=str) + "\n").encode("utf-8"))
        finally:
            os.close(fd)
    except Exception:  # noqa: BLE001 -- progress is a courtesy, the ledger is the record
        logger.debug("[RawTapEnroll] progress not written", exc_info=True)


def read_progress(nonce: str, offset: int = 0) -> Tuple[List[Dict[str, Any]], int]:
    """Progress records of *nonce* after byte *offset*; returns (records, new offset)."""
    try:
        with open(progress_path(), "rb") as fh:
            fh.seek(offset)
            data = fh.read()
    except FileNotFoundError:
        return [], offset
    end = data.rfind(b"\n") + 1
    out = []
    for line in data[:end].splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict) and rec.get("nonce") == nonce:
            out.append(rec)
    return out, offset + end


def wav_rate(wav: Optional[bytes]) -> Optional[int]:
    """The sample rate a WAV says it holds, or None."""
    if not wav:
        return None
    try:
        import io
        import wave

        with wave.open(io.BytesIO(wav), "rb") as w:
            return int(w.getframerate())
    except Exception:  # noqa: BLE001
        return None


def capture_provenance(*, channel: str, device: str, sample_rate: Optional[int],
                       capture_device: Any = None) -> Dict[str, Any]:
    """How the daemon's raw-tap samples were captured and prepared (stored with the print).
    *capture_device*: the utterance's ``CaptureDevice`` -- its UID and
    transport are the acoustic domain the print was enrolled in."""
    from backend.audio import mac_voice_loop as mvl

    dev = capture_device.as_dict() if capture_device is not None else {}
    return {
        "channel": channel,
        "tap": "raw",
        "raw_channel": os.environ.get("JARVIS_AUDIOD_RAW_CHANNEL") or "daemon default",
        "device": device or dev.get("name") or "unknown",
        "device_uid": dev.get("uid", ""),
        "device_transport": dev.get("transport", ""),
        "device_key": dev.get("key", ""),
        "device_rate": dev.get("rate", 0),
        "device_profile": dev.get("profile", ""),
        "sample_rate": sample_rate,
        "normalisation": {"method": "ITU-T P.56 active speech level (mac_voice_loop.active_level_gain)",
                          "target_dbov": mvl.target_level_dbov(), "format": "pcm_s16le wav"},
        "verifier_min_s": mvl.verifier_min_s(),
        "created_at": time.time(),
    }


class RawTapEnrollment:
    """Bridges the voice loop's turns to the enrollment desk while a grant is live."""

    def __init__(self, desk: Any = None) -> None:
        self._desk = desk
        self._nonce = ""          # the grant the desk's session belongs to
        self._refused_logged = ""
        #: One turn at a time: a turn heard while the previous one is still
        #: being judged -- or its print stored, which takes seconds -- waits
        #: for it, so it can never see the session half-ended and begin
        #: another from the stage being committed (2026-11-29, 20:38:51).
        self._turns = asyncio.Lock()
        #: The grant whose session the last handled turn ended ("" = none).
        self._ended = ""

    def desk(self) -> Any:
        if self._desk is None:
            from backend.voice.voiceprint_enrollment import get_enrollment_desk
            self._desk = get_enrollment_desk()
        return self._desk

    def pending(self) -> bool:
        """Is there a grant (or a session) to give the next turn to? A stat
        and a small read; NEVER raises."""
        try:
            return grant_path().exists() or bool(self._nonce)
        except Exception:  # noqa: BLE001
            return False

    async def handle_turn(self, utterance: Any, transcript: str, *, device: str = "",
                          utterance_id: str = "", continues: str = "") -> bool:
        """Take this turn as an enrollment sample if a grant is live for its
        channel. True: consumed (it is not a command). NEVER raises.
        *continues*: the turn this one resumed (its words include that
        turn's; its voice sample is the resumption's own -- see
        ``VoiceEnrollmentDesk.offer``)."""
        arrived_in = self._nonce                    # the session live when this turn was heard
        async with self._turns:
            if arrived_in and self._ended == arrived_in:
                # Spoken to the enrollment while the turn before it ended the
                # session (the print being stored): it belongs to the
                # enrollment, never to the command path, and starts nothing.
                # (Turns take the lock in the order heard, so no later
                # session can have begun before this one is handled.)
                logger.info("[RawTapEnroll] a turn heard while grant %s was finishing: not a command, not a sample",
                            arrived_in[:8])
                return True
            try:
                return await self._handle(utterance, transcript, device, utterance_id, continues)
            except Exception as exc:  # noqa: BLE001 -- a fault ends the session, never the loop
                logger.exception("[RawTapEnroll] enrollment turn failed: %s", exc)
                if self._nonce:
                    append_progress(self._nonce, "failed", f"internal error: {type(exc).__name__}")
                    self._end(self._nonce, consumed=False)
                return False

    async def _handle(self, utterance: Any, transcript: str, device: str,
                      utterance_id: str = "", continues: str = "") -> bool:
        # The grant and the session belong to the capture CLIENT; the print to
        # the microphone the turn came through (command_identity.voiceprint_channel):
        # enrolling a microphone is speaking through it.
        from backend.core.command_identity import voiceprint_channel
        client = str(getattr(utterance, "client", "") or "")
        channel = voiceprint_channel(utterance)
        grant, why = read_grant()
        desk = self.desk()
        if grant is not None and grant.purpose != PURPOSE_ENROLL:
            grant, why = None, f"{grant.purpose} session"     # another session owns the turns
        if grant is None or grant.channel != client:
            if self._nonce:                                   # withdrawn, expired, or used
                logger.info("[RawTapEnroll] grant %s ended (%s): session dropped, nothing kept",
                            self._nonce[:8], why or "other channel")
                desk.cancel(client)
                self._nonce = ""
            elif grant is None and why not in ("no grant",) and not why.endswith(" session") \
                    and why != self._refused_logged:
                self._refused_logged = why
                logger.warning("[RawTapEnroll] ignoring an enrollment grant: %s", why)
            return False
        active = desk.active(client)
        if active is not None and getattr(active, "channel", channel) != channel:
            # Another microphone: one print is never made of two. What the
            # first one heard is dropped, and the session begins again here.
            logger.info("[RawTapEnroll] the microphone changed (%s -> %s): enrollment begins again on it",
                        getattr(active, "channel", "-"), channel)
            desk.cancel(client)
            active = None
        if self._nonce != grant.nonce or active is None:
            reply = await desk.begin_authorized(
                client, grant=grant.nonce, channel=channel, speaker=grant.speaker or None,
                fresh=grant.labels.get(LABEL_FRESH) == "1",
                provenance=capture_provenance(channel=channel, device=device,
                                              sample_rate=wav_rate(getattr(utterance, "audio", None)),
                                              capture_device=getattr(utterance, "device", None)))
            self._nonce = grant.nonce
            append_progress(grant.nonce, "begin", reply.text, progress=round(float(reply.progress), 4))
        reply = await desk.offer(client, getattr(utterance, "audio", None), transcript,
                                 spans=getattr(utterance, "voiced_spans", None),
                                 contaminated=bool(getattr(utterance, "contaminated", False)),
                                 utterance_id=utterance_id, continues=continues)
        event = ("enrolled" if reply.enrolled else "stopped") if reply.done else "sample"
        append_progress(grant.nonce, event, reply.text, progress=round(float(reply.progress), 4),
                        transcript=transcript[:120], verdict=reply.verdict, code=reply.code)
        if reply.done:
            self._end(grant.nonce, consumed=reply.enrolled)
        return True

    def _end(self, nonce: str, *, consumed: bool) -> None:
        revoke_grant(nonce)
        self._nonce = ""
        self._ended = nonce
        logger.info("[RawTapEnroll] grant %s %s", nonce[:8],
                    "used: voiceprint stored" if consumed else "ended without a voiceprint")


_ENROLL: Optional[RawTapEnrollment] = None


def get_raw_tap_enrollment() -> RawTapEnrollment:
    global _ENROLL
    if _ENROLL is None:
        _ENROLL = RawTapEnrollment()
    return _ENROLL


def reset_raw_tap_enrollment() -> None:
    """Testing seam."""
    global _ENROLL
    _ENROLL = None


def controlling_tty() -> str:
    try:
        return os.ttyname(sys.stdin.fileno())
    except (OSError, ValueError, AttributeError):
        return ""


__all__ = ["Grant", "LABEL_FRESH", "RawTapEnrollment", "append_progress", "capture_provenance", "controlling_tty",
           "get_raw_tap_enrollment", "grant_path", "issue_grant", "progress_path", "read_grant",
           "read_progress", "reset_raw_tap_enrollment", "revoke_grant"]

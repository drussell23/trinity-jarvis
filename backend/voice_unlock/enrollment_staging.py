"""enrollment_staging - an unfinished operator enrollment, kept so the next run carries on.

WHY THIS EXISTS
---------------
An operator enrollment that ended before it had heard enough (its grant ran
out, the command was stopped, the Bluetooth link dropped, a run of faults)
threw away every sample it had accepted: on 2026-11-29 an AirPods enrollment
lost 71% and a second one 59%. The samples were good; only the session ended.

WHAT IS KEPT, AND WHERE
-----------------------
One file per (speaker, capture channel, preparation) under
``<voiceprint dir>/enroll_staging/``, private to the user (0600 in a 0700
directory), written whole to a temporary file and renamed into place. It
holds each accepted sample's EMBEDDING and its measures (quality, seconds of
speech, the words, the turn id) -- never audio. It also records the speaker
model that made the embeddings: embeddings of two models are never mixed,
so a stage made by another model is discarded, not resumed.

A stage older than its policy TTL (``voice_enrollment.staging_ttl_s``) is
discarded when found. The stage is removed when its voiceprint is stored,
and when the operator asks for a fresh start (``enroll --fresh``). A file
that is not private to this user, or that cannot be read, is never trusted.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import stat
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

logger = logging.getLogger(__name__)

SCHEMA = "enrollment_staging.1"
DIR_NAME = "enroll_staging"


def staging_dir() -> Path:
    from backend.voice_unlock.voiceprint_ledger import voiceprint_dir

    return voiceprint_dir() / DIR_NAME


def stage_key(speaker: str, channel: str, preparation_hash: str) -> str:
    """The stage's name: which print it is the beginning of. The words of
    neither the speaker nor the channel appear in it."""
    raw = json.dumps([speaker, channel, preparation_hash], separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def stage_path(key: str) -> Path:
    return staging_dir() / f"{key}.json"


@dataclass
class StagedSample:
    embedding: List[float]
    quality: float
    voiced_s: float
    transcript: str = ""
    utterance_id: str = ""


@dataclass
class Stage:
    key: str
    speaker: str
    channel: str
    preparation: str
    model: Dict[str, Any]
    samples: List[StagedSample] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def expired(self, ttl_s: float, now: Optional[float] = None) -> bool:
        return ((now if now is not None else time.time()) - self.updated_at) > ttl_s


def save(stage: Stage) -> bool:
    """Write *stage* whole, privately, atomically. False (logged) on failure;
    NEVER raises -- a stage is a convenience, the ledger is the record."""
    try:
        from backend.voice_unlock.voiceprint_ledger import ensure_private_dir

        d = ensure_private_dir(staging_dir())
        stage.updated_at = time.time()
        body = json.dumps({"schema": SCHEMA, "key": stage.key, "speaker": stage.speaker,
                           "channel": stage.channel, "preparation": stage.preparation,
                           "model": stage.model, "created_at": stage.created_at,
                           "updated_at": stage.updated_at,
                           "samples": [s.__dict__ for s in stage.samples]},
                          sort_keys=True).encode("utf-8")
        tmp = d / f".{stage.key}.{os.getpid()}.{time.monotonic_ns()}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            try:
                os.write(fd, body)
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(tmp, stage_path(stage.key))
        except BaseException:
            try:
                os.unlink(tmp)                       # never a stray half-written stage beside it
            except OSError:
                pass
            raise
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("[EnrollStaging] could not keep the enrollment's progress (%s)", type(exc).__name__)
        return False


def discard(key: str) -> bool:
    """Remove the stage *key*. True if one was removed. NEVER raises."""
    try:
        stage_path(key).unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError as exc:
        logger.warning("[EnrollStaging] could not remove a stage (%s)", type(exc).__name__)
        return False


def _private(path: Path) -> bool:
    st = os.stat(path)
    dst = os.stat(path.parent)
    uid = os.getuid()
    return (st.st_uid == uid and dst.st_uid == uid
            and not stat.S_IMODE(st.st_mode) & 0o077 and not stat.S_IMODE(dst.st_mode) & 0o077)


def _well_formed(samples: Sequence[StagedSample]) -> bool:
    """Every embedding the same non-zero length and finite; every measure
    finite and not negative. One that is not would corrupt the print."""
    if not samples:
        return True
    dim = len(samples[0].embedding)
    return dim > 0 and all(
        len(s.embedding) == dim and all(math.isfinite(x) for x in s.embedding)
        and math.isfinite(s.quality) and math.isfinite(s.voiced_s) and s.voiced_s >= 0 and s.quality >= 0
        for s in samples)


def load(key: str, *, ttl_s: float, model: Dict[str, Any], speaker: str, channel: str,
         preparation: str) -> Optional[Stage]:
    """The stage *key* to carry on from, or None. A stage that is expired,
    made by another speaker model, for another print, or not readable as
    this schema is discarded (and said why); one not private to this user is
    left where it is and not trusted. NEVER raises."""
    path = stage_path(key)
    try:
        if not path.exists():
            return None
        if not _private(path):
            logger.warning("[EnrollStaging] a stage that is not private to this user was not used")
            return None
        raw = json.loads(path.read_text(encoding="utf-8"))
        if raw.get("schema") != SCHEMA or raw.get("key") != key:
            why = "another schema"
        elif (raw.get("speaker"), raw.get("channel"), raw.get("preparation")) != (speaker, channel, preparation):
            why = "another print"
        elif dict(raw.get("model") or {}) != dict(model):
            why = "another speaker model"
        else:
            stage = Stage(key=key, speaker=speaker, channel=channel, preparation=preparation,
                          model=dict(model), created_at=float(raw["created_at"]),
                          updated_at=float(raw["updated_at"]),
                          samples=[StagedSample(embedding=[float(x) for x in s["embedding"]],
                                                quality=float(s["quality"]), voiced_s=float(s["voiced_s"]),
                                                transcript=str(s.get("transcript") or ""),
                                                utterance_id=str(s.get("utterance_id") or ""))
                                   for s in raw.get("samples") or []])
            if not _well_formed(stage.samples):
                why = "malformed samples"
            elif not stage.expired(ttl_s):
                return stage
            else:
                why = "expired"
    except Exception as exc:  # noqa: BLE001 -- unreadable: never resumed
        why = f"unreadable ({type(exc).__name__})"
    logger.info("[EnrollStaging] an earlier enrollment's progress was discarded: %s", why)
    discard(key)
    return None


def staged(samples: Sequence[Any]) -> List[StagedSample]:
    """The desk's samples as they are kept (embedding and measures, no audio)."""
    return [StagedSample(embedding=[float(x) for x in s.embedding], quality=float(s.quality),
                         voiced_s=float(s.voiced_s), transcript=str(s.transcript or ""),
                         utterance_id=str(s.utterance_id or "")) for s in samples]


__all__ = ["SCHEMA", "Stage", "StagedSample", "discard", "load", "save", "stage_key", "stage_path",
           "staged", "staging_dir"]

"""
voiceprint_calibration - the decision thresholds, derived per capture channel from measured scores.

WHAT IS MEASURED
----------------
The score is the raw ECAPA-TDNN cosine between an utterance and its
channel's template. A threshold on it means something only against two
distributions measured on THAT channel and template:

* GENUINE -- the owner's own scores: each enrollment sample against the
  mean of the others (leave-one-out, recorded with the anchor), plus every
  sample ACE accepted, against the template it taught;
* IMPOSTOR -- other voices through the same path: the same P.56 level
  normalisation, 16-bit conversion, decoder and ECAPA extractor
  (``ingest_impostor_inbox``), scored against the current template. The
  set the operator can make without anyone else in the room is the Mac's
  own installed system voices (``jarvis-audiod voices --json --all``) saying
  the owner's own enrollment phrases, rendered IN MEMORY by the audio
  daemon (``jarvis-audiod render-voices``: ``AVSpeechSynthesizer.write``,
  the path Daniel uses) and streamed over a pipe; each clip is embedded as it
  arrives and only the embedding is kept. System-voice audio never touches a
  file -- the macOS SLA (§2F) forbids recording system voices -- and never a
  speaker. Recordings of real other people can be added (``--wav``: the
  operator's own files).

THE LIMITATION, STATED
----------------------
Synthetic voices are a WEAK impostor model: they are not human, they do not
pass through the microphone or the room, and a family member or a recording
of the owner is far closer to the owner than any of them. A threshold that
meets the target false-accept rate on them is an upper bound on how lenient
the threshold may be, not a measured FAR against people. ``status`` and the
docs say so with every figure (``impostor_basis``).

HOW A THRESHOLD IS CHOSEN
-------------------------
Per assurance level -- ``read`` (the gate's SPEAKER, and the verifier's own
``verified``) and ``act`` (LIVE_SPEAKER, and the bar ACE derives from) --
from a configured target false-accept rate (``JARVIS_VOICE_TARGET_FAR_READ``
/ ``_ACT``): the lowest threshold at which no more than that fraction of
impostor scores pass. The false-reject rate that leaves on the genuine
scores, the EER and its threshold, and a 95 % upper bound on the FAR are
reported beside it. The uncertain band ("say it again") starts at the EER
threshold.

A level is UNCALIBRATED -- and refuses, with a spoken reason -- when there
are fewer genuine scores than an enrollment needs (``min_samples()``), fewer
impostor scores than ``JARVIS_VBIA_MIN_IMPOSTORS`` (``biometric_calibration``),
or too few to resolve the target at all (fewer than 1/target). No number is
invented to fill the gap.

Each derivation is a ledger event (``calibration``), projected in memory
like the templates; it is re-derived whenever enrollment, ACE, a rollback or
a new impostor set changes the data. The static ``VBI_*_THRESHOLD`` /
``VOICE_VERIFICATION_THRESHOLD`` / ``JARVIS_VOICE_MIN_CONFIDENCE`` numbers no
longer decide anything; set explicitly, each is an OPERATOR OVERRIDE of the
mark it names, logged as such and shown in status.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from backend.voice_unlock.voiceprint_ledger import (
    ANY_SPEAKER, EVENT_CALIBRATION, EVENT_IMPOSTORS, cosine, get_voiceprint_ledger,
    get_voiceprint_projection, voiceprint_dir,
)

logger = logging.getLogger("JARVIS.VoiceprintCalibration")

LEVEL_READ = "read"
LEVEL_ACT = "act"
LEVELS = (LEVEL_READ, LEVEL_ACT)
STATE_CALIBRATED = "calibrated"
STATE_PARTIAL = "partial"            # one level calibrated, the other not
STATE_UNCALIBRATED = "uncalibrated"
STATE_OVERRIDE = "override"
INBOX_NAME = "impostor_inbox"
KIND_SYSTEM_VOICES = "system_voices"
SYSTEM_VOICES_BASIS = ("synthetic: macOS system voices rendered in memory by jarvis-audiod "
                       "(AVSpeechSynthesizer.write), 16 kHz, P.56-normalised; no audio stored")
MANIFEST_SCHEMA = "voiceprint_impostor_batch.1"

#: Environment variables that, when SET, are operator overrides of a mark.
OVERRIDES = {
    LEVEL_READ: ("VBI_BORDERLINE_THRESHOLD", "VOICE_VERIFICATION_THRESHOLD"),
    LEVEL_ACT: ("VBI_CONFIDENT_THRESHOLD",),
    "ask_from": ("VBI_REJECTION_THRESHOLD",),
}

SYNTHETIC_LIMITATION = (
    "impostors are synthetic system voices rendered offline: not human, not through the "
    "microphone or room; a person (or a recording of the owner) is closer than any of them, "
    "so the FAR is measured against a weak impostor model")


def _env_float(name: str, default: float, lo: float, hi: float) -> float:
    from backend.voice.voiceprint_enrollment import _env_float as env

    return env(name, default, lo, hi)


def target_far(level: str) -> float:
    """The false-accept rate each level is calibrated to, on the impostor scores."""
    if level == LEVEL_ACT:
        return _env_float("JARVIS_VOICE_TARGET_FAR_ACT", 0.002, 1e-6, 0.5)
    return _env_float("JARVIS_VOICE_TARGET_FAR_READ", 0.01, 1e-6, 0.5)


def max_frr(level: str) -> Optional[float]:
    """The false-reject rate the owner may see at each level, or None where the
    operator has set none. ``JARVIS_VOICE_MAX_FRR_ACT`` defaults to the operator's
    2026-11-09 decision (5 %); ``JARVIS_VOICE_MAX_FRR_READ`` has no default. It is
    a readiness criterion only: no threshold is moved by it."""
    if level == LEVEL_ACT:
        return _env_float("JARVIS_VOICE_MAX_FRR_ACT", 0.05, 1e-4, 1.0)
    if not (os.environ.get("JARVIS_VOICE_MAX_FRR_READ") or "").strip():
        return None
    return _env_float("JARVIS_VOICE_MAX_FRR_READ", 0.05, 1e-4, 1.0)


def min_genuine() -> int:
    from backend.voice.voiceprint_enrollment import min_samples

    return min_samples()


def min_impostors() -> int:
    from backend.voice_unlock.biometric_calibration import min_impostor_trials

    return min_impostor_trials()


# ---------------------------------------------------------------------------
# The derivation (pure)
# ---------------------------------------------------------------------------


def _wilson_upper(k: int, n: int, z: float = 1.959963984540054) -> float:
    """95 % upper bound of a binomial rate (Wilson score; 3/n at k=0 is close)."""
    if n <= 0:
        return 1.0
    p = k / n
    den = 1 + z * z / n
    centre = p + z * z / (2 * n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return min(1.0, (centre + half) / den)


def threshold_for_far(impostor: Sequence[float], target: float) -> Optional[float]:
    """The lowest threshold at which at most *target* of *impostor* scores pass
    (score >= threshold), or None if the scores cannot resolve *target*."""
    n = len(impostor)
    if n == 0 or n < math.ceil(1.0 / target):
        return None
    s = sorted((float(x) for x in impostor), reverse=True)
    k = int(math.floor(target * n))          # false accepts allowed
    return float(np.nextafter(s[k], np.inf)) if k < n else float("-inf")


def rates(genuine: Sequence[float], impostor: Sequence[float], t: float) -> Tuple[float, float]:
    """(FAR, FRR) at threshold *t* (accept when score >= t)."""
    far = sum(1 for x in impostor if x >= t) / len(impostor) if impostor else float("nan")
    frr = sum(1 for x in genuine if x < t) / len(genuine) if genuine else float("nan")
    return far, frr


def equal_error(genuine: Sequence[float], impostor: Sequence[float]) -> Tuple[float, float]:
    """(EER, its threshold), sweeping every observed score."""
    best = (float("inf"), 0.0, 0.0)
    for t in sorted(set(float(x) for x in list(genuine) + list(impostor))):
        far, frr = rates(genuine, impostor, t)
        gap = abs(far - frr)
        if gap < best[0]:
            best = (gap, (far + frr) / 2.0, t)
    return best[1], best[2]


def derive(genuine: Sequence[float], impostor: Sequence[float]) -> Dict[str, Any]:
    """Thresholds per level from the two score distributions. Pure."""
    genuine, impostor = [float(x) for x in genuine], [float(x) for x in impostor]
    out: Dict[str, Any] = {"n_genuine": len(genuine), "n_impostor": len(impostor), "levels": {}}
    enough_gen, enough_imp = len(genuine) >= min_genuine(), len(impostor) >= min_impostors()
    if genuine and impostor:
        eer, eer_t = equal_error(genuine, impostor)
        out.update(eer=round(eer, 6), eer_threshold=float(eer_t))
    for level in LEVELS:
        tgt = target_far(level)
        lv: Dict[str, Any] = {"target_far": tgt, "threshold": None}
        t = threshold_for_far(impostor, tgt)
        if not enough_gen:
            lv["reason"] = f"{len(genuine)} genuine score(s); an enrollment needs {min_genuine()}"
        elif not enough_imp:
            lv["reason"] = f"{len(impostor)} impostor score(s); at least {min_impostors()} are needed"
        elif t is None:
            lv["reason"] = (f"{len(impostor)} impostor scores cannot resolve a false-accept rate of "
                            f"{tgt:g} (needs {math.ceil(1.0 / tgt)})")
        else:
            far, frr = rates(genuine, impostor, t)
            fa = sum(1 for x in impostor if x >= t)
            lv.update(threshold=float(t), far=round(far, 6), frr=round(frr, 6),
                      far_upper95=round(_wilson_upper(fa, len(impostor)), 6))
        out["levels"][level] = lv
    read_t = out["levels"][LEVEL_READ]["threshold"]
    if read_t is not None and "eer_threshold" in out:
        out["ask_from"] = float(min(out["eer_threshold"], read_t))
    calibrated = [lv["threshold"] is not None for lv in out["levels"].values()]
    out["state"] = (STATE_CALIBRATED if all(calibrated) else
                    STATE_PARTIAL if any(calibrated) else STATE_UNCALIBRATED)
    return out


# ---------------------------------------------------------------------------
# The data, from the ledger's projection
# ---------------------------------------------------------------------------


def genuine_scores(state: Any) -> List[float]:
    """The owner's scores on this channel: enrollment leave-one-out + ACE-accepted."""
    if state is None:
        return []
    base = list((state.anchor.stats or {}).get("genuine_scores") or [])
    return [float(x) for x in base] + [float(x) for x in getattr(state, "genuine_ace", [])]


def impostor_scores(view: Any, channel: str, template: Any) -> Tuple[List[float], List[str]]:
    """Every impostor embedding of *channel* prepared as *template* was
    (``voice_preparation``) scored against it, and their bases. A template
    prepared by a preparation this build does not know has none."""
    from backend.voice_unlock import voice_preparation as vp

    scores: List[float] = []
    bases: List[str] = []
    prep = vp.of_template(template)
    if prep is None:
        return scores, bases
    for matrix, prov in view.impostors(channel, prep):
        if matrix.size == 0 or matrix.shape[1] != template.embedding.size:
            continue
        scores.extend(cosine(row, template.embedding) for row in matrix)
        bases.append(str(prov.get("basis") or "unknown"))
    return scores, sorted(set(bases))


def recalibrate(speaker: str, channel: str, *, ledger: Any = None, view: Any = None) -> Optional[Dict[str, Any]]:
    """Derive *speaker*'s thresholds on *channel* from the current data and
    record them (``calibration`` event) if anything changed. NEVER raises."""
    try:
        book = ledger if ledger is not None else get_voiceprint_ledger()
        if view is None:
            from backend.voice_unlock.voiceprint_ledger import VoiceprintProjection

            view = get_voiceprint_projection() if ledger is None else VoiceprintProjection(book)
        view.refresh()
        state = view.channel(speaker, channel)
        if state is None:
            return None
        gen = genuine_scores(state)
        imp, bases = impostor_scores(view, channel, state.active)
        result = derive(gen, imp)
        result.update(template_seq=state.active.seq, impostor_basis=bases,
                      limitation=SYNTHETIC_LIMITATION if any("synthetic" in b for b in bases) else "",
                      identity=identity_report(state, view, channel, gen),
                      liveness=liveness_report(state, view, channel))
        last = view.calibration(speaker, channel)
        if last is not None and _same(last.get("stats") or {}, result):
            return last
        rec = book.append_evidence(EVENT_CALIBRATION, speaker=speaker, channel=channel,
                                   stats={**result, "genuine": [round(x, 6) for x in gen]})
        view.refresh()
        logger.info("[Calibration] %s on %s: %s (read %s, act %s; %d genuine, %d impostor)",
                    speaker, channel, result["state"], result["levels"][LEVEL_READ]["threshold"],
                    result["levels"][LEVEL_ACT]["threshold"], len(gen), len(imp))
        return rec
    except Exception as exc:  # noqa: BLE001 -- uncalibrated is the safe state
        logger.error("[Calibration] could not derive %s/%s: %s: %s", speaker, channel,
                     type(exc).__name__, exc)
        return None


def identity_report(state: Any, view: Any, channel: str, genuine: Sequence[float]) -> Optional[Dict[str, Any]]:
    """The AdversarialEvaluator's identity evaluation (``identity_evaluator``:
    per-device mapping onto the root template, SNR-conditional thresholds,
    false-reject curves) over the labelled evidence, beside the derivation
    above. None when there is no labelled evidence yet. NEVER raises."""
    try:
        from backend.voice_unlock import identity_evaluator as ie

        from backend.voice_unlock import voice_preparation as vp

        prep = vp.of_template(state.active)
        if prep is None:
            return None
        # Embeddings compared with the print: only those prepared as it was.
        sets = view.adversarial(state.speaker, channel, prep)
        if not sets:
            return None
        synthetic, ids = [], []
        for n, (matrix, prov) in enumerate(view.impostors(channel, prep)):
            if not matrix.size or matrix.shape[1] != state.active.embedding.size:
                continue
            items = prov.get("items") or []
            for i, row in enumerate(matrix):
                synthetic.append(row)
                # Which voice (or person) each clip is: the cascade's pairs.
                who = (items[i].get("voice") or items[i].get("name")) if i < len(items) else None
                ids.append(f"{n}:{who}" if who else f"{n}:clip{i}")
        evals = ie.evaluate(state, sets, synthetic, {lv: target_far(lv) for lv in LEVELS},
                            enrollment_genuine=genuine, synthetic_ids=ids)
        return ie.report(evals)
    except Exception as exc:  # noqa: BLE001 -- the derivation above stands without it
        logger.error("[Calibration] identity evaluation failed: %s: %s", type(exc).__name__, exc)
        return None


def liveness_report(state: Any, view: Any, channel: str) -> Optional[Dict[str, Any]]:
    """The AdversarialEvaluator's liveness evaluation (``liveness_evaluator``:
    the live-versus-replay log-likelihood ratio per device and basis, its
    SNR-continuous thresholds, the owner's false-reject rate and the
    leave-one-source-out check), from physical replays, and the learning
    bootstrap from synthetic ones. What liveness is judged with. None
    when there is no labelled evidence yet. NEVER raises."""
    try:
        from backend.voice_unlock import liveness_evaluator as le

        sets = view.adversarial(state.speaker, channel)
        if not sets:
            return None
        targets = {lv: target_far(lv) for lv in LEVELS}
        return le.report(le.evaluate(sets, targets), targets,
                         bootstrap=le.evaluate(sets, targets, replay_origins=("synthetic",)))
    except Exception as exc:  # noqa: BLE001 -- without it liveness is unconfirmed, never assumed
        logger.error("[Calibration] liveness evaluation failed: %s: %s", type(exc).__name__, exc)
        return None


def _same(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    keys = ("template_seq", "n_genuine", "n_impostor", "levels", "state", "identity", "liveness")
    return all(a.get(k) == b.get(k) for k in keys)


def recalibrate_channel(channel: str, **kw: Any) -> List[str]:
    """Re-derive every enrolled print *channel* names (a new impostor set):
    the channel itself, and -- for a bare capture client -- every microphone
    of it (``command_identity.channel_selects``). Evidence recorded without a
    microphone (system voices rendered in memory, recording files) is filed
    under the client and is read by each of its microphones' prints
    (``voiceprint_ledger.with_client``), so each of those must be re-derived
    when it arrives. Returns the channels re-derived."""
    from backend.core.command_identity import channel_selects

    view = kw.get("view") or get_voiceprint_projection()
    view.refresh()
    done: List[str] = []
    for st in view.channels():
        if channel_selects(channel, st.channel):
            recalibrate(st.speaker, st.channel, **kw)
            done.append(st.channel)
    return done


# ---------------------------------------------------------------------------
# The marks the verifier, the gate, VBIA and ACE use (memory only)
# ---------------------------------------------------------------------------


_LOGGED_OVERRIDES: set = set()


def _override(names: Sequence[str]) -> Optional[Tuple[str, float]]:
    for name in names:
        raw = (os.environ.get(name) or "").strip()
        if not raw:
            continue
        try:
            v = float(raw)
        except ValueError:
            logger.error("[Calibration] %s=%r is not a number: ignored", name, raw)
            continue
        if (name, raw) not in _LOGGED_OVERRIDES:
            _LOGGED_OVERRIDES.add((name, raw))
            logger.warning("[Calibration] OPERATOR OVERRIDE %s=%s replaces the derived mark", name, raw)
        return name, v
    return None


@dataclass(frozen=True)
class Marks:
    """The thresholds for one speaker's template on one channel."""

    speaker: str
    channel: str
    state: str
    read: Optional[float]
    act: Optional[float]
    ask_from: Optional[float]
    reasons: Dict[str, str] = field(default_factory=dict)
    overrides: Dict[str, str] = field(default_factory=dict)
    calibration: Dict[str, Any] = field(default_factory=dict)

    def pass_at(self, level: str) -> Optional[float]:
        return self.act if level == LEVEL_ACT else self.read

    def reason(self, level: str) -> str:
        return self.reasons.get(level) or self.reasons.get("all") or ""

    def as_dict(self) -> Dict[str, Any]:
        c = self.calibration
        return {"speaker": self.speaker, "channel": self.channel, "state": self.state,
                "read": self.read, "act": self.act, "ask_from": self.ask_from,
                "reasons": dict(self.reasons), "overrides": dict(self.overrides),
                "eer": c.get("eer"), "n_genuine": c.get("n_genuine"), "n_impostor": c.get("n_impostor"),
                "impostor_basis": c.get("impostor_basis"), "limitation": c.get("limitation", ""),
                "calibration_seq": c.get("seq"), "template_seq": c.get("template_seq")}


def marks_for(speaker: str, channel: str, *, view: Any = None) -> Marks:
    """*speaker*'s marks on *channel*: the latest calibration, with any operator
    override applied. Memory only. NEVER raises."""
    try:
        v = view if view is not None else get_voiceprint_projection()
        rec = v.calibration(speaker, channel) if v.ready else None
    except Exception:  # noqa: BLE001
        rec = None
    stats = dict((rec or {}).get("stats") or {})
    if rec:
        stats["seq"] = rec.get("seq")
    levels = stats.get("levels") or {}
    read = (levels.get(LEVEL_READ) or {}).get("threshold")
    act = (levels.get(LEVEL_ACT) or {}).get("threshold")
    ask = stats.get("ask_from")
    reasons: Dict[str, str] = {}
    if rec is None:
        reasons["all"] = (f"the voice check on {channel or 'this channel'} is not calibrated: enroll "
                          "(enroll_voiceprint enroll) and score impostors (enroll_voiceprint impostors)")
    else:
        for lv in LEVELS:
            if (levels.get(lv) or {}).get("threshold") is None:
                reasons[lv] = (levels.get(lv) or {}).get("reason") or "not calibrated"
    overrides: Dict[str, str] = {}
    for key in (LEVEL_READ, LEVEL_ACT, "ask_from"):
        o = _override(OVERRIDES[key])
        if o is not None:
            overrides[key] = f"{o[0]}={o[1]}"
            if key == LEVEL_READ:
                read = o[1]
            elif key == LEVEL_ACT:
                act = o[1]
            else:
                ask = o[1]
            reasons.pop(key, None)
    if overrides and (read is not None or act is not None):
        reasons.pop("all", None)
    if ask is None and read is not None:
        ask = read
    state = (STATE_OVERRIDE if overrides else stats.get("state") or STATE_UNCALIBRATED)
    if read is None and act is None:
        state = STATE_UNCALIBRATED
    return Marks(speaker=speaker, channel=channel, state=state, read=read, act=act, ask_from=ask,
                 reasons=reasons, overrides=overrides, calibration=stats)


def marks_in_context(speaker: str, channel: Optional[str] = None) -> Marks:
    """Marks for the template an utterance from *channel* (default: the
    command in context's client) is compared with."""
    if channel is None:
        from backend.core.command_identity import command_utterance

        utt = command_utterance.get()
        from backend.core.command_identity import voiceprint_channel
        channel = voiceprint_channel(utt) if utt is not None else ""
    view = get_voiceprint_projection()
    t = view.template(speaker, channel or "") if view.ready else None
    return marks_for(speaker, t.channel if t is not None else (channel or ""))


def liveness_in_context(speaker: str, channel: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """The liveness evaluation (``liveness_report``) recorded with the
    calibration of the template an utterance from *channel* (default: the
    command in context's) is compared with; None when there is none."""
    return (marks_in_context(speaker, channel).calibration or {}).get("liveness")


# ---------------------------------------------------------------------------
# Impostors: the operator's renders, embedded by the backend's own extractor
# ---------------------------------------------------------------------------


def inbox_dir() -> Path:
    return voiceprint_dir() / INBOX_NAME


def wav_float32(path: Path) -> Tuple[bytes, int]:
    """16-bit PCM WAV -> (float32 LE bytes, rate)."""
    import struct
    import wave

    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2 or w.getnchannels() != 1:
            raise ValueError(f"{path.name}: needs 16-bit mono")
        rate, frames = w.getframerate(), w.readframes(w.getnframes())
    n = len(frames) // 2
    ints = struct.unpack(f"<{n}h", frames[: n * 2])
    return struct.pack(f"<{n}f", *(x / 32768.0 for x in ints)), rate


async def embed_gate_wav(wav: bytes, svc: Any, *, preparation: Any,
                         spans: Any = None) -> Optional[np.ndarray]:
    """A clip ALREADY in the gate's form (the P.56-normalised 16-bit WAV a
    raw-tap turn arrives as: ``Utterance.audio``), prepared by *preparation*
    (``voice_preparation``: named by every caller, which records it with
    what it embeds -- never a default) with the capture's *spans* when it has
    them, through the verifier's decoder and its ECAPA extractor -- the tail
    every voiceprint comparison shares. None when it cannot be prepared."""
    from backend.voice_unlock import voice_preparation as vp

    wav = vp.prepare(preparation, wav, spans)
    if wav is None:
        return None
    pcm = await svc._convert_audio_for_verification(wav)
    emb = await svc._extract_speaker_embedding(pcm) if pcm else None
    if emb is None:
        return None
    return np.asarray(emb.detach().cpu().numpy() if hasattr(emb, "detach") else emb,
                      dtype=np.float32).reshape(-1)


async def embed_through_the_gate_path(f32: bytes, rate: int, svc: Any, *,
                                      preparation: Any) -> Optional[np.ndarray]:
    """A clip (raw float32 PCM) through exactly what a raw-tap sample goes
    through: P.56 level normalisation and 16-bit conversion
    (``mac_voice_loop``), then :func:`embed_gate_wav` (no capture spans: a
    rendered voice or a file)."""
    from backend.audio.mac_voice_loop import pcm_f32le_to_wav16

    return await embed_gate_wav(pcm_f32le_to_wav16(f32, rate, normalise=True), svc, preparation=preparation)


async def read_voice_stream(reader: Any) -> Any:
    """Parse ``jarvis-audiod render-voices`` output: yields (header, float32
    bytes) per clip, (header, b"") for an error line, and stops at ``done``."""
    while True:
        line = await reader.readline()
        if not line:
            return
        header = json.loads(line)
        if header.get("done"):
            return
        n = int(header.get("samples") or 0)
        body = await reader.readexactly(n * 4) if n else b""
        yield header, body


async def _stream_synthetic(spec: Dict[str, Any], svc: Any,
                            preparation: Any) -> Tuple[List[np.ndarray], List[Dict[str, Any]]]:
    """Have the audio daemon render the requested voices in memory and embed
    each clip as it arrives. The audio exists only in this function's locals."""
    from backend.audio.mac_audio_daemon import daemon_binary

    exe = daemon_binary()
    if exe is None:
        raise RuntimeError("jarvis-audiod is not built (swift build in JARVIS-Apple/JARVISKit)")
    proc = await asyncio.create_subprocess_exec(
        str(exe), "render-voices", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL)
    proc.stdin.write(json.dumps({"voices": spec["voices"], "phrases": spec["phrases"]}).encode("utf-8"))
    await proc.stdin.drain()
    proc.stdin.close()
    embs: List[np.ndarray] = []
    items: List[Dict[str, Any]] = []
    try:
        async for header, body in read_voice_stream(proc.stdout):
            if header.get("error") or not body:
                logger.warning("[Calibration] %s not rendered: %s", header.get("voice"), header.get("error"))
                continue
            e = await embed_through_the_gate_path(body, int(header.get("rate") or 16000), svc,
                                                  preparation=preparation)
            del body
            if e is not None:
                embs.append(e)
                items.append({"voice": header.get("voice"), "name": header.get("name"),
                              "language": header.get("language"), "phrase": header.get("phrase")})
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        await proc.wait()
    requested = len(spec.get("voices") or []) * len(spec.get("phrases") or [])
    voices = {it.get("voice") for it in items}
    # The daemon renders only the requested voices macOS has installed (the
    # rest are not reported one by one): say how much of the request it was.
    logger.info("[Calibration] system voices: %d clip(s) embedded of %d requested, from %d of %d voice(s)",
                len(embs), requested, len(voices), len(spec.get("voices") or []))
    return embs, items


async def ingest_impostor_inbox(*, svc: Any = None, ledger: Any = None) -> int:
    """Embed every queued impostor batch -- a request for system voices
    (rendered in memory by the daemon) or the operator's recordings -- record
    the embeddings, re-derive. Returns the number recorded. NEVER raises."""
    root = inbox_dir()
    if not root.is_dir():
        return 0
    if svc is None:
        from backend.hud.voice_identity import get_voice_identity

        svc = await get_voice_identity().service()
        if svc is None:
            return 0
    book = ledger if ledger is not None else get_voiceprint_ledger()
    from backend.voice_unlock import voice_preparation as vp
    prep = vp.current()                     # one preparation for the whole ingest, and recorded with it
    total = 0
    for batch in sorted(p for p in root.iterdir() if p.is_dir()):
        manifest = batch / "manifest.json"
        if not manifest.exists():
            continue                                   # still being written
        try:
            spec = json.loads(manifest.read_text())
            if spec.get("schema") != MANIFEST_SCHEMA:
                raise ValueError(f"unknown manifest schema {spec.get('schema')!r}")
            from backend.voice_unlock.adversarial_capture import KIND_ADVERSARIAL_FILES, ingest_files_batch

            if spec.get("kind") == KIND_ADVERSARIAL_FILES:
                # Labelled evidence for the AdversarialEvaluator (its own event,
                # not an impostor set): recorded there; nothing to re-derive here.
                total += await ingest_files_batch(batch, spec, svc, book, preparation=prep)
                shutil.rmtree(batch, ignore_errors=True)
                continue
            if spec.get("kind") == KIND_SYSTEM_VOICES:
                embs, items = await _stream_synthetic(spec, svc, prep)
            else:
                embs, items = [], []
                for item in spec.get("items") or []:
                    try:
                        f32, rate = wav_float32(batch / str(item["file"]))
                        e = await embed_through_the_gate_path(f32, rate, svc, preparation=prep)
                    except Exception as exc:  # noqa: BLE001 -- one bad clip is skipped, said
                        logger.warning("[Calibration] impostor clip %s skipped: %s", item.get("file"), exc)
                        continue
                    if e is not None:
                        embs.append(e)
                        items.append({k: item[k] for k in item if k != "file"})
            if embs:
                await asyncio.get_running_loop().run_in_executor(None, lambda: book.append_evidence(
                    EVENT_IMPOSTORS, speaker=ANY_SPEAKER, channel=str(spec["channel"]), embeddings=embs,
                    provenance={"basis": str(spec.get("basis") or "unknown"), "items": items,
                                "batch": batch.name, "requested_at": spec.get("created_at"),
                                "processing": "P.56 normalisation, 16-bit, verifier decoder, ECAPA",
                                "preprocessing": prep.stamp()}))
                total += len(embs)
                if ledger is None:
                    # Re-deriving appends a calibration record: anchored, so
                    # an enclave signature and two Keychain writes -- off the loop.
                    channel = str(spec["channel"])
                    await asyncio.get_running_loop().run_in_executor(None, lambda: recalibrate_channel(channel))
            shutil.rmtree(batch, ignore_errors=True)
        except Exception as exc:  # noqa: BLE001
            logger.error("[Calibration] impostor batch %s refused: %s", batch.name, exc)
            shutil.rmtree(batch, ignore_errors=True)
    return total


_INBOX_TASK: Optional[asyncio.Task] = None


async def start() -> None:
    """Follow the impostor inbox in the background (boot). Idempotent. NEVER raises."""
    global _INBOX_TASK
    try:
        if _INBOX_TASK is None or _INBOX_TASK.done():
            _INBOX_TASK = asyncio.get_running_loop().create_task(_follow_inbox())
    except Exception:  # noqa: BLE001
        logger.debug("[Calibration] inbox follower not started", exc_info=True)


def _survey_inbox(root: Path) -> Tuple[bool, List[Path]]:
    """One look at the inbox: (a batch is ready -- its manifest is written --,
    the manifests still awaited). Blocking filesystem reads: off the loop."""
    if not root.is_dir():
        return False, []
    ready, awaited = False, []
    for batch in root.iterdir():
        if batch.is_dir():
            manifest = batch / "manifest.json"
            if manifest.exists():
                ready = True
            else:
                awaited.append(manifest)
    return ready, awaited


async def _follow_inbox() -> None:
    """Ingest each batch as soon as its manifest is written -- told by the
    kernel (``backend.core.file_watch``: the inbox, and each batch still
    awaiting its manifest, which is written last and inside the batch, so the
    inbox alone would never say it), never by looking on a timer. Every look
    at the filesystem is off the event loop. Without kqueue: a timed look,
    every ``projection_refresh_s``."""
    from backend.core import file_watch
    from backend.voice_unlock.voiceprint_ledger import projection_refresh_s

    loop = asyncio.get_running_loop()
    root = inbox_dir()
    if not file_watch.available():
        while True:
            await asyncio.sleep(projection_refresh_s())
            await _inbox_pass(loop, root, None)
    watch = await loop.run_in_executor(None, file_watch.FileWatch, (root,))
    woken = asyncio.Event()
    loop.add_reader(watch.fileno(), woken.set)
    try:
        await _inbox_pass(loop, root, watch)            # what was queued before the watch was armed
        while True:
            await woken.wait()
            woken.clear()                               # before the events are taken: a later one wakes again
            await _inbox_pass(loop, root, watch)
    finally:
        loop.remove_reader(watch.fileno())
        watch.close()


async def _inbox_pass(loop: Any, root: Path, watch: Any) -> None:
    """Take the watch's events, look at the inbox (off the loop), follow the
    batches still awaited, and ingest when one is ready."""
    def survey() -> bool:
        if watch is not None:
            watch.drain()
        ready, awaited = _survey_inbox(root)
        if watch is not None:
            watch.set_paths((root, *awaited))
        return ready
    try:
        if await loop.run_in_executor(None, survey):
            await ingest_impostor_inbox()
    except Exception:  # noqa: BLE001 -- keep following; the next change looks again
        logger.debug("[Calibration] inbox pass failed", exc_info=True)


# ---------------------------------------------------------------------------
# The operator's request (system voices are rendered in memory by the daemon)
# ---------------------------------------------------------------------------


def installed_voices(run: Any = None) -> List[Dict[str, str]]:
    """Every installed system voice, from the audio daemon (``voices --json --all``)."""
    import subprocess

    from backend.audio.mac_audio_daemon import daemon_binary

    exe = daemon_binary()
    if exe is None:
        raise RuntimeError("jarvis-audiod is not built (swift build in JARVIS-Apple/JARVISKit)")
    out = (run or subprocess.run)([str(exe), "voices", "--json", "--all"], capture_output=True, text=True).stdout
    return [v for v in (json.loads(out or "{}").get("all") or []) if v.get("identifier")]


def queue_request(*, channel: str, voices: Sequence[str], phrases: Sequence[str]) -> Path:
    """Queue a system-voice render for the backend: identifiers and phrases,
    no audio (the daemon renders in memory when the backend asks)."""
    return queue_batch(channel=channel, basis=SYSTEM_VOICES_BASIS, items=[], files={},
                       extra={"kind": KIND_SYSTEM_VOICES, "voices": list(voices), "phrases": list(phrases)})


def queue_batch(*, channel: str, basis: str, items: List[Dict[str, Any]], files: Dict[str, Path],
                extra: Optional[Dict[str, Any]] = None) -> Path:
    """Move the operator's converted recordings into a new inbox batch with its
    manifest (written last, so a half-written batch is never read)."""
    from backend.voice_unlock.voiceprint_ledger import ensure_private_dir

    batch = ensure_private_dir(inbox_dir()) / f"batch-{int(time.time() * 1000)}-{os.getpid()}"
    batch.mkdir(mode=0o700)
    for name, src in files.items():
        shutil.move(str(src), str(batch / name))
    tmp = batch / ".manifest.tmp"
    tmp.write_text(json.dumps({"schema": MANIFEST_SCHEMA, "channel": channel, "basis": basis,
                               "created_at": time.time(), "items": items, **(extra or {})}))
    os.replace(tmp, batch / "manifest.json")
    return batch


__all__ = ["LEVELS", "LEVEL_ACT", "LEVEL_READ", "Marks", "SYNTHETIC_LIMITATION", "derive",
           "embed_gate_wav", "embed_through_the_gate_path", "equal_error", "genuine_scores", "impostor_scores", "ingest_impostor_inbox",
           "installed_voices", "marks_for", "marks_in_context", "max_frr", "queue_batch", "queue_request", "rates",
           "read_voice_stream", "recalibrate", "recalibrate_channel", "start", "target_far",
           "threshold_for_far"]

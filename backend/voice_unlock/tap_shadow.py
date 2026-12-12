"""
tap_shadow - the owner's voiceprint as the ECHO-CANCELLED tap hears it.

A barge-in's onset is heard through the processed tap (echo cancellation,
noise suppression, gain control): the only tap on which the user is not
buried under JARVIS's own voice while he talks. The voiceprint was enrolled
on the RAW tap. A voiceprint is only comparable with audio captured the way
its enrollment audio was (``SpeakerVerificationService.voiceprint_template``),
so the fast speaker match on an onset compared the owner's processed voice
with a template of his raw voice, and scored him low.

WHAT A SHADOW IS, AND IS NOT
----------------------------
The canceller's effect on a voice cannot be applied to a voiceprint: an
ECAPA embedding is the output of a deep non-linear network, and there is no
operation that takes "filter H applied to the audio" to the embedding. Nor
can the enrollment be replayed through the canceller -- its audio was never
stored (the ledger holds embeddings only, on purpose). What CAN be measured
is where the tap moves this speaker in embedding space, the way
``identity_evaluator.DeviceMap`` measures where another microphone does: the
same speaker through both paths isolates the move.

Every turn the daemon ends carries both taps' audio. When the RAW tap's
audio verifies against the immutable root at the ACT mark -- the stricter
derived threshold, the one that guards actions -- the turn's PROCESSED
embedding is the owner's voice through the canceller, labelled by the root
itself. The shadow is the direction of those embeddings: the root template
translated by the tap's shift (root + (mean processed - root), renormalised
-- ``DeviceMap`` with the tap as its "device").

    * memory only: never written to the ledger, gone with the process;
    * the root never moves, and nothing but the root admits a turn to it;
    * bound to one template version, channel and microphone: any of them
      changing starts it over;
    * used ONLY for utterances that say they came through the processed tap
      (``Utterance.tap``) -- a barge-in's onset -- whose verdict only stops
      JARVIS speaking; the turn itself is still judged in full on the raw
      tap by ``voice_gate``;
    * until it holds enough turns (``JARVIS_VOICE_TAP_SHADOW_MIN_TURNS``)
      there is none, and the match says it compared with the root.

The marks compared with are the channel's own: like the device mapping, this
assumes impostors are moved by the tap as the owner is. It is not measured
(there is no impostor audio through the canceller); it can only cost a pause.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import logging
import os
from collections import deque
from dataclasses import dataclass
from typing import Any, Deque, Dict, Optional

import numpy as np

logger = logging.getLogger(__name__)

#: ``Utterance.tap`` of audio heard through the echo-cancelled tap.
TAP_PROCESSED = "processed"
#: ``verify_speaker``'s ``voiceprint_tap`` when the shadow was compared with.
COMPARED_SHADOW = "processed_shadow"


def shadow_enabled() -> bool:
    """``JARVIS_VOICE_TAP_SHADOW_ENABLED`` (default on)."""
    return (os.environ.get("JARVIS_VOICE_TAP_SHADOW_ENABLED", "") or "true").strip().lower() not in (
        "0", "false", "no", "off")


def min_turns() -> int:
    """Verified turns a shadow needs before it is compared with
    (``JARVIS_VOICE_TAP_SHADOW_MIN_TURNS``, default 3: fewer is the content
    of those sentences more than the tap)."""
    from backend.voice_unlock.adaptive_enrollment import _env_float

    return int(_env_float("JARVIS_VOICE_TAP_SHADOW_MIN_TURNS", 3, 1, 10000))


def memory() -> int:
    """Turns it remembers: the adaptive enrollment's own memory
    (``JARVIS_VOICE_ACE_MEMORY``), so both follow the voice at one rate."""
    from backend.voice_unlock.adaptive_enrollment import ace_memory

    return ace_memory()


@dataclass(frozen=True)
class ShadowKey:
    """What a shadow is a shadow OF: one version of one channel's template,
    through one microphone."""

    speaker: str
    channel: str
    version: int
    device: str


class TapShadow:
    """The processed-tap embeddings of turns the root verified, for one key."""

    def __init__(self) -> None:
        self._key: Optional[ShadowKey] = None
        self._embs: Deque[np.ndarray] = deque()
        self.taught = 0
        self.refused: Dict[str, int] = {}
        self.compared = 0

    def observe(self, key: ShadowKey, embedding: Any) -> int:
        """One verified turn's processed-tap embedding. Returns how many it holds."""
        from backend.voice_unlock.identity_evaluator import _unit

        if key != self._key:
            if self._key is not None:
                logger.info("[TapShadow] %s changed -> %s: starting over", self._key, key)
            self._key, self._embs = key, deque()
        self._embs.append(_unit(embedding))
        while len(self._embs) > memory():
            self._embs.popleft()
        self.taught += 1
        return len(self._embs)

    def refuse(self, why: str) -> str:
        self.refused[why] = self.refused.get(why, 0) + 1
        return why

    def shadow(self, key: ShadowKey, template: Any) -> Optional[np.ndarray]:
        """The root *template* as the processed tap hears it, or None when
        there is no shadow of *key* yet."""
        if not shadow_enabled() or key != self._key or len(self._embs) < min_turns():
            return None
        from backend.voice_unlock.identity_evaluator import DeviceMap, _unit

        root = _unit(template)
        tap = DeviceMap(key=f"tap:{TAP_PROCESSED}", name=TAP_PROCESSED,
                        shift=np.mean(list(self._embs), axis=0) - root, n_owner=len(self._embs))
        return _unit(root + tap.shift)

    def status(self) -> Dict[str, Any]:
        return {"enabled": shadow_enabled(), "turns": len(self._embs), "min_turns": min_turns(),
                "ready": self._key is not None and len(self._embs) >= min_turns(),
                "of": None if self._key is None else {"speaker": self._key.speaker, "channel": self._key.channel,
                                                      "version": self._key.version, "device": self._key.device},
                "taught": self.taught, "refused": dict(self.refused), "compared": self.compared}


_SHADOW: Optional[TapShadow] = None
#: A turn is being scored (single flight; a flag, not a lock: the loop is one thread).
_teaching = False


def get_tap_shadow() -> TapShadow:
    global _SHADOW
    if _SHADOW is None:
        _SHADOW = TapShadow()
    return _SHADOW


def reset_tap_shadow() -> None:
    """Testing seam."""
    global _SHADOW, _teaching
    _SHADOW = None
    _teaching = False


def _device_key(utterance: Any) -> str:
    dev = getattr(utterance, "device", None)
    return str(getattr(dev, "key", "") or "")


def for_context(template: Any) -> Optional[np.ndarray]:
    """The shadow of *template* (a ledger ``Version``) for the utterance in
    context, when that utterance came through the processed tap and a shadow
    of exactly this template, channel and microphone exists. NEVER raises."""
    try:
        from backend.core.command_identity import command_utterance

        utt = command_utterance.get()
        if utt is None or getattr(utt, "tap", "") != TAP_PROCESSED:
            return None
        book = get_tap_shadow()
        vec = book.shadow(ShadowKey(str(template.speaker), str(template.channel), int(template.seq),
                                    _device_key(utt)), template.embedding)
        if vec is not None:
            book.compared += 1
        return vec
    except Exception:  # noqa: BLE001 -- no shadow: the root is compared with
        logger.debug("[TapShadow] lookup failed", exc_info=True)
        return None


async def teach(raw_utterance: Any, processed_wav: Optional[bytes], *, identity: Any = None) -> str:
    """A turn ended with both taps' audio: if its RAW audio is the owner's at
    the act mark, its PROCESSED embedding teaches the shadow. Off the command
    path; one at a time (a turn arriving while one is being scored is passed
    over -- there will be others). Returns what happened. NEVER raises."""
    global _teaching
    book = get_tap_shadow()
    try:
        if not shadow_enabled():
            return book.refuse("disabled")
        raw = getattr(raw_utterance, "audio", None)
        if not raw or not processed_wav:
            return book.refuse("no_audio")
        if getattr(raw_utterance, "contaminated", False):
            return book.refuse("raw_contaminated")
        if _teaching:
            return book.refuse("busy")
        _teaching = True
        try:
            from backend.hud.voice_identity import Readiness, Verdict, get_voice_identity
            from backend.voice_unlock.voiceprint_calibration import LEVEL_ACT

            voice = identity or get_voice_identity()
            if getattr(voice, "readiness", None) is not Readiness.READY:
                return book.refuse("verifier_not_ready")
            owner = voice.enrolled_speaker()
            svc = getattr(voice, "_service", None)
            if not owner or svc is None:
                return book.refuse("nobody_enrolled")
            # The raw audio's ONE identification -- the turn's own check of it
            # (voice_gate.identified), never a second verification.
            from backend.core.voice_gate import identified
            ident = await identified(raw, utterance=raw_utterance, identity=voice)
            act = (getattr(ident, "marks", None) or {}).get(LEVEL_ACT)
            conf = float(getattr(ident, "confidence", 0.0) or 0.0)
            template = getattr(ident, "template", None) or {}
            version = template.get("version")
            if act is None or version is None:
                return book.refuse("uncalibrated")
            if str(getattr(ident, "verdict", "")) != Verdict.VERIFIED.value or conf < float(act):
                return book.refuse("not_the_owner_at_act")
            # Prepared as the template it shadows (voice_preparation), with no
            # capture spans: the onset it is compared with has none either.
            from backend.voice_unlock import voice_preparation as vp
            stamp = template.get("preprocessing")
            prep = vp.PREPARATIONS.get(str(stamp)) if stamp else vp.WHOLE_CLIP
            prepared = vp.prepare(prep, processed_wav)
            if prepared is None:
                return book.refuse("not_prepared")
            pcm = await svc._convert_audio_for_verification(prepared) if prep != vp.WHOLE_CLIP else processed_wav
            emb = await svc._extract_speaker_embedding(pcm) if pcm else None
            if emb is None:
                return book.refuse("no_embedding")
            vec = np.asarray(emb.detach().cpu().numpy() if hasattr(emb, "detach") else emb,
                             dtype=np.float32).reshape(-1)
            key = ShadowKey(str(owner), str(template.get("channel") or ""), int(version),
                            _device_key(raw_utterance))
            n = book.observe(key, vec)
            logger.info("[TapShadow] turn verified on the raw tap at %.2f >= %.2f: processed tap learned "
                        "(%d turn(s), compared with from %d) for %s v%s", conf, float(act), n, min_turns(),
                        key.channel, key.version)
            return "taught"
        finally:
            _teaching = False
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 -- learning must never touch a turn
        logger.debug("[TapShadow] teach failed", exc_info=True)
        return book.refuse(f"fault:{type(exc).__name__}")


__all__ = ["COMPARED_SHADOW", "ShadowKey", "TAP_PROCESSED", "TapShadow", "for_context", "get_tap_shadow",
           "min_turns", "reset_tap_shadow", "shadow_enabled", "teach"]

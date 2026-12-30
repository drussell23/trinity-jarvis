"""
voice_gate - how sure JARVIS must be of WHO is speaking before it does what
a voice asked.

Identity used to guard three things -- unlocking the screen, the HUD's
consent, O+V elevation -- and nothing else. Anyone within reach of the
microphone, or a recording played near it, could have JARVIS read the
owner's mail aloud, send a message, or open and operate apps. This is the
one place every command passes through before anything is carried out
(``UnifiedCommandProcessor._execute_command_pipeline``, right after the
Mind's classification), and it decides from what the command will DO:

    Assurance.NONE          conversation, a public answer: nothing personal is
                            read and nothing changes -- no check
    Assurance.SPEAKER       the owner's own data is read: the owner must be the
                            one speaking
    Assurance.LIVE_SPEAKER  something changes (a message sent, an app opened or
                            operated, an agent's task): the owner, with
                            higher confidence, and a live voice -- not a
                            recording or a synthesis
    Assurance.OWN_FLOW      unlocking: its own verification decides, unchanged

What a command will do is read from facts that already exist: the Mind's
classification (``intent_classifier``: intent, the capability it chose,
several steps, screen operation) and what that capability does to the user's
world, declared once beside it (``agent_bindings`` ``effect``; silence is
"acts"). Nothing is re-derived from the words.

The marks are DERIVED, per capture channel and template, from measured
scores (``backend.voice_unlock.voiceprint_calibration``): the owner's genuine
scores and impostor scores through the same path, each level's mark chosen to
meet a configured target false-accept rate. The verifier decided with the
same marks (``Identification.marks``); this gate never uses another number:

    SPEAKER passes at      the "read" mark (JARVIS_VOICE_TARGET_FAR_READ)
    LIVE_SPEAKER passes at the "act" mark (JARVIS_VOICE_TARGET_FAR_ACT) and the
                           liveness check finding the voice live: its
                           live-versus-replay log-likelihood ratio at or
                           above the threshold at its SNR, both fitted to
                           the owner's own live and replay captures
                           (``liveness_evaluator``); no evidence covering
                           the clip is "could not be confirmed"
    below the pass mark but at or above the EER threshold: uncertain --
                           JARVIS asks the user to say it again, and does
                           nothing
    no mark (UNCALIBRATED): refused, aloud, with what to do (enroll and
                           calibrate) -- there is no number to pass
    the wait for a verdict VBI_FULL_VERIFY_TIMEOUT

The confidence compared is the raw ECAPA-TDNN cosine between the utterance
and its channel's template (``verify_speaker``): nothing is added to it.
``VBI_BORDERLINE_THRESHOLD`` / ``VBI_CONFIDENT_THRESHOLD`` /
``VBI_REJECTION_THRESHOLD``, when set, are logged operator overrides of the
derived marks. A voice the verifier rejected is never accepted here.

What is checked is the command's own utterance (``command_identity``), only
for a command that was SPOKEN. A typed command has no voice to check: it comes
from the operator's own page or keyboard (the REST route is loopback-only),
which is the trust boundary for typed input; who is SPEAKING is a fact about
audio. A spoken command whose audio did not arrive is still spoken: it is
judged with no audio, and anything above NONE refuses.

Every refusal says why, aloud, in words that say what to do; conversation
keeps working whatever the verifier's state (NONE never consults it); an
action-level command fails closed when the verifier is not ready, has no
voiceprint, times out or cannot look. Verifying never blocks the event loop
(the verifier offloads its own work) and is stopped with the command
(``command_cancel``) -- a stopped check is never a pass. Each decision is
logged once: level, verdict, score, the mark it needed, liveness, the
reason, and an 8-character digest of the sample -- never audio or an
embedding.

The voiceprint compared is the one enrolled for the utterance's capture
channel (``Utterance.client``) when that channel has one
(``SpeakerVerificationService.channel_voiceprint``), else the stored
profile's. A sample this gate PASSES at ``LIVE_SPEAKER`` with liveness
confirmed is handed, off the command path, to Adaptive Continuous Enrollment
(``backend.voice_unlock.adaptive_enrollment``), which alone may move that
channel's template, within bounds, audited; nothing below that bar ever
teaches it.

``JARVIS_VOICE_GATE_MODE``: ``enforce`` acts on the decision; ``observe``
(the default) makes and logs every decision but lets the command proceed, so
the operator can see what enforcing would do on this machine before turning
it on; ``off`` skips it. A value that is none of these enforces: a typo must
not open a security gate.

WHO SPOKE, ONCE PER UTTERANCE -- AND WHAT NO MODE LETS THROUGH
--------------------------------------------------------------
Observe exists because LIVENESS is not yet proven on every microphone, not
because a voice the verifier rejected might be the owner. 2026-11-25 22:29:
television speech in the follow-up window ("she messages she must", score
-0.00, rejected) was answered and opened Messages, because observe let the
rejected speaker proceed and the window skipped the addressee check. So each
spoken turn's speaker has a STANDING (:class:`Standing`), read from the same
derived marks the verifier decides with -- no other number:

    VERIFIED_OWNER        the verifier matched it at or above the "read" mark
    CONFIRMED_REJECTED    the verifier rejected it below the "ask again" mark
                          (the EER threshold) -- the same "clear non-match"
                          a barge-in is dropped on
    UNCERTAIN_OR_MISSING  anything else: no audio, JARVIS's own voice in it,
                          a score between the marks, no mark, a timeout

and two rules hold in EVERY mode (``GateDecision.binding``):

* a CONFIRMED_REJECTED voice never passes above NONE -- nothing it asks for
  is read or done;
* an UNCERTAIN_OR_MISSING voice never acts (``LIVE_SPEAKER``): JARVIS asks
  the user to say it again; and a turn nobody addressed (the follow-up window
  waived the wake word) passes nothing above NONE unless the owner was
  verified.

The speaker is identified ONCE per utterance (:class:`SpeakerCheck`, begun
when the turn is accepted, while the brains think): every check of that
utterance at any level reuses it, so the voice is never embedded twice. What
the voice loop does with the whole TURN -- go on, ask again, or drop it in
silence -- is the policy file's ``voice_gate.turns`` table
(:func:`turn_rule`).
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import dataclasses
import enum
import hashlib
import logging
import os
import threading
import time
import weakref
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterator, Optional, Tuple

from backend.core.module_identity import unify as _unify_module_identity

_unify_module_identity(__name__)

logger = logging.getLogger(__name__)

MODE_OFF = "off"
MODE_OBSERVE = "observe"
MODE_ENFORCE = "enforce"
_MODES = (MODE_OFF, MODE_OBSERVE, MODE_ENFORCE)
_DEFAULT_MODE = MODE_OBSERVE


def gate_mode() -> str:
    """``JARVIS_VOICE_GATE_MODE``, read fresh. Unset: observe. Anything that
    is not a mode: enforce (logged), never a silently open gate."""
    raw = (os.getenv("JARVIS_VOICE_GATE_MODE", "") or "").strip().lower()
    if not raw:
        return _DEFAULT_MODE
    if raw in _MODES:
        return raw
    logger.warning("[VoiceGate] invalid JARVIS_VOICE_GATE_MODE=%r; enforcing", raw)
    return MODE_ENFORCE


class Assurance(str, enum.Enum):
    """How sure JARVIS must be of who is speaking (weakest first)."""

    NONE = "none"
    SPEAKER = "speaker"
    LIVE_SPEAKER = "live_speaker"
    OWN_FLOW = "own_flow"

    @property
    def rank(self) -> int:
        return _RANK[self]


_RANK = {Assurance.NONE: 0, Assurance.SPEAKER: 1, Assurance.LIVE_SPEAKER: 2,
         Assurance.OWN_FLOW: 3}


def _assurance_for_effect(effect: str) -> Assurance:
    from backend.core import agent_bindings as ab

    return {
        ab.EFFECT_NONE: Assurance.NONE,
        ab.EFFECT_READS_PERSONAL: Assurance.SPEAKER,
    }.get(effect, Assurance.LIVE_SPEAKER)


@dataclass(frozen=True)
class Requirement:
    """What a command needs, and why (for the log and the operator)."""

    level: Assurance
    why: str
    #: Learning the user's voice: allowed when nobody is enrolled yet -- the
    #: check it would need compares against the voiceprint it creates.
    bootstrap: bool = False


def required_assurance(classification: Any, *, own_flow: bool = False) -> Requirement:
    """The assurance a command needs, from what it will do.

    *classification* is the IntentClassifier's result for the command (None
    when there is none); *own_flow* says the command is one whose own flow
    verifies the speaker (unlocking).
    """
    if own_flow:
        return Requirement(Assurance.OWN_FLOW, "unlocking: verified by its own flow")
    if classification is None or not getattr(classification, "decided_by_mind", False):
        return Requirement(Assurance.LIVE_SPEAKER,
                           "the Mind did not classify it: routes that act on keywords may run")
    from backend.core import agent_bindings as ab
    from backend.core.intent_classifier import CommandIntent

    if classification.intent == CommandIntent.QUERY:
        return Requirement(Assurance.NONE, "answered from the Mind's own knowledge")
    if classification.steps:
        return Requirement(Assurance.LIVE_SPEAKER,
                           f"{len(classification.steps)} requests, each decided as it runs")
    if classification.answers_by_looking:
        return _requirement_for_effect(ab.effect_of_route("look"), "a look at the screen",
                                       requires_vision=classification.requires_vision)
    return requirement_for_capability(classification.capability,
                                      requires_vision=classification.requires_vision)


def requirement_for_capability(capability: str, *, requires_vision: bool = False) -> Requirement:
    """The assurance running one *capability* needs -- its declared effect
    (``agent_bindings``; undeclared or unknown is "acts"), raised to acting
    when it operates the screen. The per-step question a task of several
    steps asks before each step (``voice_deep_brain``)."""
    from backend.core import agent_bindings as ab

    return _requirement_for_effect(ab.effect_of(capability),
                                   f"capability {capability or '(none named)'}",
                                   requires_vision=requires_vision)


def _requirement_for_effect(effect: str, what: str, *, requires_vision: bool) -> Requirement:
    from backend.core import agent_bindings as ab

    if requires_vision:
        effect = ab.strongest_effect([effect, ab.EFFECT_ACTS])
        what += ", operating the screen"
    return Requirement(_assurance_for_effect(effect), f"{what}: {effect}",
                       bootstrap=effect == ab.EFFECT_ENROLLS)


def calibration_level(level: Assurance) -> str:
    """The calibration level (``voiceprint_calibration.LEVELS``) an assurance
    is decided at: its marks, and its owner-refused cap."""
    from backend.voice_unlock.voiceprint_calibration import LEVEL_ACT, LEVEL_READ
    return LEVEL_ACT if level is Assurance.LIVE_SPEAKER else LEVEL_READ


def thresholds(level: Assurance, marks: Any) -> Tuple[Optional[float], Optional[float]]:
    """``(pass_at, ask_again_from)`` for *level* from the derived *marks*
    (``voiceprint_calibration.Marks`` or its ``as_dict``); ``pass_at`` None
    means uncalibrated."""
    get = marks.get if isinstance(marks, dict) else (lambda k, d=None: getattr(marks, k, d))
    pass_at = get(calibration_level(level))
    ask = get("ask_from")
    if pass_at is None:
        return None, None
    return float(pass_at), float(ask if ask is not None and ask <= pass_at else pass_at)


def _marks_of(ident: Any, utterance: Any, voice: Any) -> Dict[str, Any]:
    """The marks the verifier decided with; else the channel's, looked up the same way."""
    m = getattr(ident, "marks", None)
    if m:
        return dict(m)
    from backend.voice_unlock.voiceprint_calibration import marks_in_context

    speaker = getattr(ident, "speaker", "") or (voice.enrolled_speaker() if voice is not None else "") or ""
    from backend.core.command_identity import voiceprint_channel
    channel = voiceprint_channel(utterance) if utterance is not None else None
    return marks_in_context(str(speaker), channel).as_dict()


def _verify_timeout_s() -> float:
    from backend.voice_unlock.voice_biometric_intelligence import vbi_config

    return float(vbi_config().full_verify_timeout)


# Said when the gate itself refuses or asks; a refusal that comes from the
# verifier is said in ITS words (``voice_identity._SPOKEN``).
_ASK_AGAIN = "I'm not quite sure that was you. Please say that again so I can check."
#: Said for a whole turn whose speaker was not let through, though they named
#: JARVIS (``turn_rule``: ``ask_again``) -- the same words.
ASK_AGAIN = _ASK_AGAIN
_NOT_LIVE = "That sounded like a recording rather than you speaking, so I haven't done it."
_LIVENESS_UNKNOWN = "I couldn't confirm it's really you speaking, so I haven't done it."
_TOO_SLOW = "Checking your voice took too long, so I haven't done it. Please try again."
#: Said when the sample held too little clear speech to check (never "not you").
NOT_ENOUGH_SPEECH = "I didn't catch enough clear speech to check it was you. Please say that again."
#: The same, for a confirm-back: a longer reply carries enough voice to check.
NOT_ENOUGH_SPEECH_CONFIRM = "I didn't catch enough clear speech to check it was you. Say \"yes, go ahead\"."
_UNCALIBRATED = ("My voice check isn't calibrated for this microphone yet, so I haven't done it. "
                 "Run enroll voiceprint at the Mac to enroll and calibrate it.")

OUTCOME_PASS = "pass"
OUTCOME_CONFIRM = "confirm"
OUTCOME_REFUSE = "refuse"
OUTCOME_NOT_APPLICABLE = "not_applicable"


class Standing(str, enum.Enum):
    """Who spoke this utterance, as the verifier's answer and the derived
    marks say (see the module docstring)."""

    VERIFIED_OWNER = "verified_owner"
    UNCERTAIN_OR_MISSING = "uncertain_or_missing"
    CONFIRMED_REJECTED = "confirmed_rejected"
    #: Not judged: too little clear speech in the sample. Never "not you",
    #: never a voice that can grant anything (``hearing_confirm``).
    INSUFFICIENT_SPEECH = "insufficient_speech"


def standing_of(ident: Any, marks: Any) -> Standing:
    """The standing of the verifier's answer *ident* under *marks* -- the
    "read" mark and the "ask again" mark (:func:`thresholds`), nothing else.
    No answer, an answer that is neither a match nor a non-match, or no mark
    to judge it by: UNCERTAIN_OR_MISSING."""
    from backend.hud.voice_identity import Verdict

    verdict = str(getattr(ident, "verdict", "") or "")
    if verdict == Verdict.INSUFFICIENT_SPEECH.value:
        return Standing.INSUFFICIENT_SPEECH
    conf = float(getattr(ident, "confidence", 0.0) or 0.0)
    read_at, ask_from = thresholds(Assurance.SPEAKER, marks if marks is not None else {})
    if read_at is None:
        return Standing.UNCERTAIN_OR_MISSING
    if verdict == Verdict.VERIFIED.value and conf >= read_at:
        return Standing.VERIFIED_OWNER
    if verdict == Verdict.REJECTED.value and ask_from is not None and conf < ask_from:
        return Standing.CONFIRMED_REJECTED
    return Standing.UNCERTAIN_OR_MISSING


def _addressed(utterance: Any) -> bool:
    """Was the turn said TO an assistant (its name, or a client where speaking
    is itself the address)? Only the voice loop's follow-up window marks a
    turn unaddressed (``Utterance.addressed`` False)."""
    return getattr(utterance, "addressed", None) is not False


def _binding(standing: Standing, level: "Assurance", addressed: bool) -> bool:
    """Does the decision hold in every mode? (The two rules of the module
    docstring.) Conversation (NONE) is never bound here: what a turn may SAY
    is :func:`turn_rule`'s, decided for the whole turn."""
    above_conversation = level in (Assurance.SPEAKER, Assurance.LIVE_SPEAKER)
    rejected = standing is Standing.CONFIRMED_REJECTED
    uncertain = standing in (Standing.UNCERTAIN_OR_MISSING, Standing.INSUFFICIENT_SPEECH)
    return above_conversation and (rejected or (uncertain and (level is Assurance.LIVE_SPEAKER or not addressed)))


@dataclass(frozen=True)
class SpeakerResult:
    """The one identification of an utterance (:class:`SpeakerCheck`)."""

    standing: Standing
    #: The verifier's answer, or None when it gave none (no audio, timeout).
    identification: Any = field(default=None, repr=False)
    reason: str = ""
    timed_out: bool = False


class SpeakerCheck:
    """Who spoke ONE utterance, asked once -- begun when the turn is accepted
    (:meth:`begin`), awaited by whatever needs it: the voice loop's turn rule,
    and every :meth:`VoiceGate.admit` of that utterance (one embedding,
    however many levels are asked). NEVER raises from :meth:`result`."""

    def __init__(self, utterance: Any, task: "Optional[asyncio.Future[SpeakerResult]]",
                 settled: Optional[SpeakerResult] = None, flight: Optional[_Flight] = None) -> None:
        self.utterance = utterance
        self._task = task
        self._settled = settled
        #: Its audio's identification, held while this check lives: any other
        #: ask of the same audio meanwhile (the tap shadow, consent) shares it.
        self._flight = flight

    @classmethod
    def begin(cls, utterance: Any, *, identity: Any = None) -> "SpeakerCheck":
        """Start identifying *utterance* now, in its own task. A gate that is
        off, or a sample holding JARVIS's own voice (whatever the verifier
        made of it, it is not only the speaker), is settled at once,
        UNCERTAIN_OR_MISSING. A turn whose audio never arrived is asked like
        any other: the verifier's own answer says so (``no_audio``)."""
        if gate_mode() == MODE_OFF:
            return cls(utterance, None, SpeakerResult(Standing.UNCERTAIN_OR_MISSING, reason="gate off"))
        if getattr(utterance, "contaminated", False):
            return cls(utterance, None, SpeakerResult(Standing.UNCERTAIN_OR_MISSING,
                                                      reason="JARVIS's own voice is in the sample"))
        from backend.hud.voice_identity import get_voice_identity

        voice = identity or get_voice_identity()
        flight = _flight(getattr(utterance, "audio", None), utterance, voice)
        return cls(utterance, asyncio.ensure_future(_identify_once(utterance, flight)), flight=flight)

    def for_utterance(self, utterance: Any) -> "SpeakerCheck":
        """The same identification, for *utterance*: the turn's own object,
        built from the same audio once its words are known (a gate matches a
        check to its utterance by identity). Nothing is identified again."""
        return SpeakerCheck(utterance, self._task, self._settled, self._flight)

    @property
    def done(self) -> bool:
        return self._settled is not None or (self._task is not None and self._task.done())

    def when_answered(self, tell: Callable[[float], None]) -> None:
        """*tell* the moment (monotonic) this voice was identified, once it is
        -- which may be before this was asked. Never for a check settled
        without asking the verifier, nor for one that was stopped."""
        flight = self._flight
        if flight is None:
            return

        def answered(task: "asyncio.Future[Any]") -> None:
            if not task.cancelled() and flight.answered_at is not None:
                tell(flight.answered_at)
        flight.task.add_done_callback(answered)

    async def result(self) -> SpeakerResult:
        """The identification, once it is made. A cancellation of the CALLER
        passes through; the check itself goes on for its other readers."""
        if self._settled is not None:
            return self._settled
        assert self._task is not None
        try:
            return await asyncio.shield(self._task)
        except asyncio.CancelledError:
            if self._task.cancelled():
                return SpeakerResult(Standing.UNCERTAIN_OR_MISSING, reason="the check was stopped")
            raise

    def cancel(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()


#: Each voice sample being identified, by (its audio's sha256, the verifier):
#: the ONE identification of that audio, whoever asks for it -- the turn's
#: check, a gate decision, the consent bridge, the tap shadow. Held weakly: a
#: flight lives exactly as long as someone waits on it, so nothing here is
#: sized or expired by a number. Keyed by the audio, not the turn id: the
#: check begins when the sample arrives, before the turn has one.
_FLIGHTS: "weakref.WeakValueDictionary[Tuple[str, int], _Flight]" = weakref.WeakValueDictionary()


class _Flight:
    """One identification and who is waiting on it. The last waiter to go
    (stopped, timed out) before it is answered stops it: a turn that was
    stopped stops its check, as when each asked alone."""

    __slots__ = ("task", "voice", "waiting", "answered_at", "__weakref__")

    def __init__(self, task: "asyncio.Task", voice: Any) -> None:
        self.task = task
        self.voice = voice
        self.waiting = 0
        #: When it was answered (monotonic); None while under way.
        self.answered_at: Optional[float] = None
        task.add_done_callback(self._answered)

    def _answered(self, _task: "asyncio.Task") -> None:
        self.answered_at = time.monotonic()


def audio_digest(audio: Any) -> str:
    """The full sha256 of a voice sample ("" for none, or not bytes): what makes two asks one."""
    if not isinstance(audio, (bytes, bytearray, memoryview)) or not audio:
        return ""
    return hashlib.sha256(audio).hexdigest()


def _flight(audio: Optional[bytes], utterance: Any, voice: Any) -> _Flight:
    """The identification of *audio* by *voice* under way or answered (while
    something holds it), else one begun now. Needs a running loop."""
    loop = asyncio.get_running_loop()
    digest = audio_digest(audio)
    key = (digest, id(voice))
    flight = _FLIGHTS.get(key) if digest else None
    if flight is None or flight.task.get_loop() is not loop or flight.task.cancelled():
        flight = _Flight(loop.create_task(_ask(voice, audio, utterance)), voice)
        _FLIGHTS[key] = flight
    return flight


async def identified(audio: Optional[bytes], *, utterance: Any = None, identity: Any = None) -> Any:
    """The verifier's answer for *audio*, asked ONCE however many ask: every
    caller for the same audio and verifier -- while one is under way, or its
    utterance's :class:`SpeakerCheck` still holds the answer -- gets the same
    identification (:data:`_FLIGHTS`); the last one to stop waiting before it
    is answered stops it. *utterance* is the one it is judged as (its capture
    channel picks the voiceprint). The ONLY place a voice is identified on a
    live path (``test_one_voice_check_per_utterance``). Raises what the
    verifier raised."""
    from backend.hud.voice_identity import get_voice_identity

    return await _waited(_flight(audio, utterance, identity or get_voice_identity()))


async def _waited(flight: _Flight) -> Any:
    flight.waiting += 1
    try:
        return await asyncio.shield(flight.task)
    finally:
        flight.waiting -= 1
        if flight.waiting == 0 and not flight.task.done():
            flight.task.cancel()


class Shortfall(str, enum.Enum):
    """Why a sample holds too little clear speech to verify (closed)."""

    #: Less voice than the verifier works from (``verifier_min_s``).
    TOO_SHORT = "too_short"
    #: The capture heard no voice in it at all.
    MOSTLY_SILENCE = "mostly_silence"


@dataclass(frozen=True)
class SpeechQuality:
    """How much clear speech a sample holds, from the capture's own voiced
    spans and the sample's acoustics (``Utterance.voiced_spans`` /
    ``sample_acoustics``). The SNR is reported, never gated on (operator
    2026-11-28: no SNR bar until a calibrated pass mark exists)."""

    voiced_ms: float
    sample_ms: float
    snr_db: Optional[float] = None
    shortfall: Optional[Shortfall] = None

    @property
    def voiced_fraction(self) -> float:
        return self.voiced_ms / self.sample_ms if self.sample_ms else 0.0

    def as_dict(self) -> Dict[str, Any]:
        return {"voiced_ms": round(self.voiced_ms, 1), "sample_ms": round(self.sample_ms, 1),
                "voiced_fraction": round(self.voiced_fraction, 4), "snr_db": self.snr_db,
                "shortfall": self.shortfall.value if self.shortfall else None}


def speech_quality(utterance: Any) -> Optional[SpeechQuality]:
    """The clear speech in *utterance*'s sample, or None when the capture did
    not say where the voice was (no spans: an older daemon, a relayed
    sample) or the audio is not a WAV -- the verifier then judges it as
    before. Too short: less voice than the verifier works from
    (``mac_voice_loop.verifier_min_s``, its one definition). NEVER raises."""
    # No spans (None), or audio that is not a WAV: reading them raises below,
    # and the sample is unjudged -- never a shortfall.
    try:
        import io
        import wave

        spans = getattr(utterance, "voiced_spans", None)
        with wave.open(io.BytesIO(bytes(getattr(utterance, "audio", None)))) as w:
            rate, frames = w.getframerate(), w.getnframes()
        from backend.audio.mac_voice_loop import verifier_min_s

        # The spans are the capture's own, each end after its start (mac_voice_loop.voiced_spans).
        voiced_ms = sum(int(b) - int(a) for a, b in spans) / rate * 1000.0
        snr = (getattr(utterance, "sample_acoustics", None) or {}).get("snr_db")
        shortfall = (Shortfall.MOSTLY_SILENCE if voiced_ms <= 0
                     else Shortfall.TOO_SHORT if voiced_ms < verifier_min_s() * 1000.0 else None)
        return SpeechQuality(voiced_ms, frames / rate * 1000.0,
                             float(snr) if isinstance(snr, (int, float)) else None, shortfall)
    except Exception:  # noqa: BLE001 -- unjudged: the verifier judges it as before
        logger.debug("[VoiceGate] speech quality not read", exc_info=True)
        return None


async def _ask(voice: Any, audio: Optional[bytes], utterance: Any) -> Any:
    """The verifier's answer for *audio* -- unless its sample holds too little
    clear speech, which is said without running the embedding at all
    (``INSUFFICIENT_SPEECH``: never "not you"). The sample's speech is on
    the answer either way (``Identification.speech``)."""
    import dataclasses

    from backend.hud.voice_identity import _SPOKEN, Identification, Verdict

    tag = audio_digest(audio)[:8]           # the log's sample tag (sha256[:8]) from the one digest
    quality = speech_quality(utterance)
    speech = quality.as_dict() if quality is not None else {}
    if quality is not None and quality.shortfall is not None:
        logger.info("[VoiceGate] sample=%s not verified: %s (%.0f ms voiced of %.0f ms)", tag or "-",
                    quality.shortfall.value, quality.voiced_ms, quality.sample_ms)
        return Identification(verdict=Verdict.INSUFFICIENT_SPEECH.value, sample=tag, speech=speech,
                              spoken_reason=_SPOKEN.get(Verdict.INSUFFICIENT_SPEECH.value, ""),
                              detail=f"{quality.shortfall.value}: {quality.voiced_ms:.0f} ms voiced "
                                     f"of {quality.sample_ms:.0f} ms")
    with _in_context(utterance):
        ident = await voice.identify(audio, sample=tag)
    if speech and dataclasses.is_dataclass(ident):
        ident = dataclasses.replace(ident, speech=speech)
    return ident


async def _identify_once(utterance: Any, flight: _Flight) -> SpeakerResult:
    """The verifier's one answer for *utterance* (its audio's *flight*), and
    its standing. NEVER raises except ``CancelledError``: a fault is
    UNCERTAIN_OR_MISSING."""
    try:
        try:
            ident = await asyncio.wait_for(_waited(flight), timeout=_verify_timeout_s())
        except asyncio.TimeoutError:
            return SpeakerResult(Standing.UNCERTAIN_OR_MISSING,
                                 reason=f"verification exceeded {_verify_timeout_s():.1f}s", timed_out=True)
        standing = standing_of(ident, _marks_of(ident, utterance, flight.voice))
        if str(getattr(ident, "verdict", "")) == "not_enrolled":
            unenrolled = unenrolled_microphone(utterance, flight.voice)
            if unenrolled:
                say_unenrolled_microphone(utterance, unenrolled)
        said = (f"{ident.verdict}: {ident.detail}" if standing is Standing.INSUFFICIENT_SPEECH
                else f"{ident.verdict} at {float(ident.confidence or 0.0):.2f}")
        return SpeakerResult(standing, ident, said)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 -- a fault is never a standing better than uncertain
        logger.debug("[VoiceGate] speaker check failed", exc_info=True)
        return SpeakerResult(Standing.UNCERTAIN_OR_MISSING, reason=f"check fault: {type(exc).__name__}: {exc}")


#: The speaker check of the utterance in this context (:func:`speaker_scope`).
_SPEAKER_CHECK: "contextvars.ContextVar[Optional[SpeakerCheck]]" = contextvars.ContextVar(
    "jarvis_speaker_check", default=None)


@contextlib.contextmanager
def speaker_scope(check: Optional[SpeakerCheck]) -> Iterator[None]:
    """Every gate decision in this context reuses *check* for its utterance."""
    token = _SPEAKER_CHECK.set(check)
    try:
        yield
    finally:
        _SPEAKER_CHECK.reset(token)


def current_speaker_check() -> Optional[SpeakerCheck]:
    return _SPEAKER_CHECK.get()


# -- what the voice loop does with a whole turn -------------------------------
TURN_PROCEED = "proceed"
TURN_ASK_AGAIN = "ask_again"
TURN_DROP = "drop"
_TURN_ACTIONS = (TURN_PROCEED, TURN_ASK_AGAIN, TURN_DROP)
_ROWS = ("addressed", "unaddressed")

#: Each (row, standing) whose policy entry was missing or invalid, said once.
_RULE_PROBLEMS: set = set()


def _closed(standing: Standing, addressed: bool) -> str:
    """The rule when the policy does not give one: closed. The owner, verified,
    goes on; anyone else is asked again when they named JARVIS, and is not
    heard when they did not."""
    if standing is Standing.VERIFIED_OWNER:
        return TURN_PROCEED
    return TURN_ASK_AGAIN if addressed else TURN_DROP


def turn_rule(standing: Standing, *, addressed: bool) -> Tuple[str, str]:
    """``(action, why)`` for a spoken turn whose speaker has *standing*:
    ``proceed``, ``ask_again`` (no answer, no action: the user is asked to
    say it again) or ``drop`` (nothing is done or said). From the policy
    file's ``voice_gate.turns.<addressed|unaddressed>.<standing>``; a missing
    file, row or entry, or a value that is none of the three, is
    :func:`_closed` (said once). NEVER raises."""
    row = _ROWS[0] if addressed else _ROWS[1]
    try:
        from backend.core import policy_file

        table = (policy_file.section("voice_gate") or {}).get("turns") or {}
        raw = str(((table.get(row) or {}) if isinstance(table, dict) else {}).get(standing.value) or "")
        action = raw.strip().lower()
        if action in _TURN_ACTIONS:
            return action, f"voice_gate.turns.{row}.{standing.value} = {action}"
        problem = f"voice_gate.turns.{row}.{standing.value} is {raw!r}, not one of {', '.join(_TURN_ACTIONS)}"
    except Exception as exc:  # noqa: BLE001 -- an unreadable policy is a closed one
        problem = f"the policy file could not be read ({type(exc).__name__}: {exc})"
    closed = _closed(standing, addressed)
    if (row, standing.value, problem) not in _RULE_PROBLEMS:
        _RULE_PROBLEMS.add((row, standing.value, problem))
        logger.warning("[VoiceGate] %s: the turn rule is closed (%s)", problem, closed)
    return closed, f"closed: {problem}"


@dataclass
class GateDecision:
    """What the gate decided for one command."""

    level: Assurance
    outcome: str
    reason: str
    mode: str = _DEFAULT_MODE
    spoken: str = ""
    verdict: str = ""
    confidence: float = 0.0
    pass_at: float = 0.0
    liveness: str = ""
    #: Whether ACE may learn from the sample although the command's own
    #: liveness check could not confirm it: the learning bootstrap's verdict
    #: (``liveness_evaluator.FOR_LEARNING``), "" when not asked. Never a
    #: reason for the command to proceed.
    learning_liveness: str = ""
    sample: str = ""
    #: The verifier's answer, kept so a later, stricter question about the
    #: same utterance is answered from it instead of verifying it twice.
    identification: Any = field(default=None, repr=False)
    #: Who spoke (:class:`Standing`), "" when the gate did not ask.
    standing: str = ""
    #: The decision holds whatever the mode: a rejected voice never passes
    #: above NONE, an uncertain one never acts (module docstring).
    binding: bool = False

    @property
    def applies(self) -> bool:
        """A spoken command the gate judged."""
        return self.outcome != OUTCOME_NOT_APPLICABLE

    @property
    def enforced(self) -> bool:
        return self.applies and (self.mode == MODE_ENFORCE or self.binding)

    @property
    def proceed(self) -> bool:
        """May the command go on? Always, unless enforced and not passed."""
        return not self.enforced or self.outcome == OUTCOME_PASS

    @property
    def answer_only(self) -> bool:
        """Admitted for less than acting: a route that would act (one the
        Mind's decision did not choose) must ask again at that level first."""
        return self.enforced and self.level.rank < Assurance.LIVE_SPEAKER.rank

    def reply(self, command_text: str = "") -> Dict[str, Any]:
        """The command's answer when it may not proceed: said aloud."""
        return {
            "success": False,
            "response": self.spoken,
            "command_type": "VOICE_GATE",
            "source": "voice_gate",
            "original_command": command_text,
            "voice_gate": {"level": self.level.value, "outcome": self.outcome,
                           "reason": self.reason, "verdict": self.verdict},
        }


class VoiceGate:
    """Decides, for a spoken command, whether it is the owner speaking."""

    def __init__(self, identity: Any = None) -> None:
        self._identity = identity

    def _voice(self) -> Any:
        if self._identity is None:
            from backend.hud.voice_identity import get_voice_identity
            return get_voice_identity()
        return self._identity

    async def admit(self, requirement: Requirement, *, utterance: Any = None,
                    prior: Optional[GateDecision] = None) -> GateDecision:
        """Judge the command in this context at *requirement*.

        NEVER raises, except :class:`~backend.core.command_cancel.CommandInterrupted`
        (the command was stopped while its voice was being checked: never a
        pass) and ``CancelledError``. An internal fault refuses.
        """
        from backend.core.command_cancel import CommandInterrupted

        mode = gate_mode()
        level = requirement.level
        try:
            if utterance is None:
                from backend.core.command_identity import command_utterance
                utterance = command_utterance.get()
            if mode == MODE_OFF:
                return self._not_applicable(level, "gate off", mode)
            if utterance is None or not getattr(utterance, "spoken", False):
                return self._not_applicable(level, "typed: no voice to check", mode)
            if level is Assurance.OWN_FLOW:
                return self._not_applicable(level, requirement.why, mode)
            from backend.core import turn_trace
            async with turn_trace.span("voice_gate", level=level.value) as stage:
                decision = await self._judge(requirement, utterance, mode, prior)
                turn_trace.annotate(stage, outcome=decision.outcome, verdict=decision.verdict)
        except (CommandInterrupted, asyncio.CancelledError):
            raise
        except Exception as exc:  # noqa: BLE001 -- a fault is never a pass
            decision = GateDecision(level, OUTCOME_REFUSE, f"gate fault: {type(exc).__name__}: {exc}",
                                    mode=mode, spoken=_LIVENESS_UNKNOWN)
            if level is Assurance.NONE:
                decision.outcome = OUTCOME_PASS
        self._log(decision, requirement)
        return decision

    @staticmethod
    def _not_applicable(level: Assurance, reason: str, mode: str) -> GateDecision:
        return GateDecision(level, OUTCOME_NOT_APPLICABLE, reason, mode=mode)

    async def _judge(self, requirement: Requirement, utterance: Any, mode: str,
                     prior: Optional[GateDecision]) -> GateDecision:
        from backend.hud.voice_identity import Verdict, sample_digest

        level = requirement.level
        audio = getattr(utterance, "audio", None)
        sample = sample_digest(audio)
        if level is Assurance.NONE:
            return GateDecision(level, OUTCOME_PASS, requirement.why, mode=mode, sample=sample)
        if getattr(utterance, "contaminated", False):
            # JARVIS's own voice is in the sample (the user spoke over Daniel).
            # The cause is the echo, so it is handled at the cause: the
            # utterance is UNCERTAIN and the user is asked to say it again --
            # after playback, since the request queues behind whatever is
            # still playing. The bar is never lowered to let it through, and
            # such a sample never seeds a voiceprint (checked before the
            # enrolment bootstrap below).
            standing = Standing.UNCERTAIN_OR_MISSING
            return GateDecision(
                level, OUTCOME_CONFIRM,
                f"echo-contaminated sample: {utterance.contamination:.2f} >= cut-off "
                f"{utterance.contamination_cutoff:.2f} ({utterance.contamination_basis or 'unknown'} basis)",
                mode=mode, spoken=_ASK_AGAIN, verdict="contaminated", sample=sample,
                standing=standing.value, binding=_binding(standing, level, _addressed(utterance)))
        voice = self._voice()
        if requirement.bootstrap and voice.enrolled_speaker() == "":
            return GateDecision(level, OUTCOME_PASS,
                                "nobody is enrolled: learning the voice is how enrolment begins",
                                mode=mode, sample=sample)

        ident = prior.identification if prior is not None else None
        if ident is None:
            from backend.core.command_cancel import race

            # The utterance's one check: the turn's (begun when it was
            # accepted), or one begun now -- which shares any identification
            # of the same audio already under way (:func:`identified`).
            shared = current_speaker_check()
            if shared is None or shared.utterance is not utterance:
                shared = SpeakerCheck.begin(utterance, identity=voice)
            result = await race(shared.result())
            if result.identification is None:
                return GateDecision(
                    level, OUTCOME_REFUSE, result.reason or "no identification", mode=mode,
                    spoken=_TOO_SLOW if result.timed_out else _LIVENESS_UNKNOWN,
                    verdict="timeout" if result.timed_out else "-", sample=sample,
                    standing=result.standing.value,
                    binding=_binding(result.standing, level, _addressed(utterance)))
            ident = result.identification

        marks = _marks_of(ident, utterance, voice)
        pass_at, ask_from = thresholds(level, marks)
        standing = standing_of(ident, marks)
        binding = _binding(standing, level, _addressed(utterance))

        def decided(outcome: str, reason: str, spoken: str = "", liveness: str = "") -> GateDecision:
            return GateDecision(level, outcome, reason, mode=mode, spoken=spoken,
                                verdict=str(ident.verdict), confidence=float(ident.confidence or 0.0),
                                pass_at=pass_at, liveness=liveness, sample=sample,
                                identification=ident, standing=standing.value, binding=binding)

        verdict = str(ident.verdict)
        conf = float(ident.confidence or 0.0)
        if verdict == Verdict.INSUFFICIENT_SPEECH.value:
            # Fails closed at every level above NONE: nothing is done, and no
            # one is told it was not them -- they are asked again.
            return decided(OUTCOME_REFUSE, f"not enough clear speech: {ident.detail or '-'}", NOT_ENOUGH_SPEECH)
        if verdict == Verdict.UNCALIBRATED.value or (
                pass_at is None and verdict in (Verdict.VERIFIED.value, Verdict.REJECTED.value)):
            reasons = marks.get("reasons") or {}
            why = reasons.get("act" if level is Assurance.LIVE_SPEAKER else "read") or reasons.get("all") or "-"
            pass_at = 0.0
            return decided(OUTCOME_REFUSE, f"uncalibrated ({marks.get('state', '-')}): {why}",
                           _UNCALIBRATED)
        if verdict == Verdict.VERIFIED.value and pass_at is not None and conf >= pass_at:
            if level is not Assurance.LIVE_SPEAKER:
                return decided(OUTCOME_PASS, f"verified {conf:.2f} >= {pass_at:.2f}")
            with _in_context(utterance):
                live, why = await voice.liveness(audio, speaker=ident.speaker, confidence=conf)
            from backend.voice_unlock.voice_biometric_intelligence import (
                PHYSICS_AUTHENTIC, PHYSICS_SPOOFED,
            )
            if live == PHYSICS_AUTHENTIC:
                passed = decided(OUTCOME_PASS, f"verified {conf:.2f} >= {pass_at:.2f}, live",
                                 liveness=live)
                _teach(utterance, passed)
                return passed
            if live == PHYSICS_SPOOFED:
                return decided(OUTCOME_REFUSE, f"not a live voice: {why or live}", _NOT_LIVE, live)
            refused = decided(OUTCOME_REFUSE, f"liveness could not be confirmed: {why or live}",
                              _LIVENESS_UNKNOWN, live)
            _learn_on_bootstrap(voice, audio, utterance, refused)
            return refused
        if verdict in (Verdict.VERIFIED.value, Verdict.REJECTED.value) and ask_from is not None \
                and conf >= ask_from:
            return decided(OUTCOME_CONFIRM,
                           f"{verdict} at {conf:.2f}: uncertain (ask again from {ask_from:.2f}, "
                           f"pass at {pass_at:.2f})", _ASK_AGAIN)
        return decided(OUTCOME_REFUSE, f"{verdict}: {ident.detail or '-'}",
                       ident.spoken_reason or _LIVENESS_UNKNOWN)

    @staticmethod
    def _log(decision: GateDecision, requirement: Requirement) -> None:
        from backend.core.command_identity import command_request_id

        acting = ("enforced" + (" (binding in every mode)" if decision.binding and decision.mode != MODE_ENFORCE
                                else "")) if decision.enforced else (
            "observed (proceeds)" if decision.applies else "not applied")
        logger.info(
            "[VoiceGate] request=%s level=%s outcome=%s %s verdict=%s conf=%.2f need=%s "
            "liveness=%s standing=%s sample=%s mode=%s because %s; %s",
            command_request_id.get() or "-", decision.level.value, decision.outcome, acting,
            decision.verdict or "-", decision.confidence,
            "-" if decision.pass_at is None else f"{decision.pass_at:.2f}",
            decision.liveness or "-", decision.standing or "-", decision.sample or "-", decision.mode,
            requirement.why, decision.reason)


def _in_context(utterance: Any) -> Any:
    """The verifier picks the voiceprint of the utterance's capture channel
    from the command context; make sure the utterance judged is the one there."""
    import contextlib

    from backend.core.command_identity import command_utterance, utterance_scope

    if utterance is None or command_utterance.get() is utterance:
        return contextlib.nullcontext()
    return utterance_scope(utterance)


def _teaches(utterance: Any) -> bool:
    """May this utterance teach the voiceprint? Never one taken without its
    name on the addressee verdict (``Utterance.rescued``): a turn rescued
    from room speech proves who spoke, not that the sample is the owner's
    voice at its truest -- it is judged, never learned from."""
    return not getattr(utterance, "rescued", "")


def _teach(utterance: Any, decision: GateDecision) -> None:
    """Hand an acting-level, live PASS to Adaptive Continuous Enrollment. It
    only schedules; a failure here never touches the command."""
    if not _teaches(utterance):
        return
    try:
        from backend.voice_unlock.adaptive_enrollment import get_adaptive_enrollment

        get_adaptive_enrollment().consider(utterance, decision)
    except Exception:  # noqa: BLE001
        logger.debug("[VoiceGate] adaptive enrollment unavailable", exc_info=True)


_LEARNING_TASKS: set = set()

#: (speaker, channel, microphone) -> the learning verdict last said for it.
_LEARNING_SAID: Dict[Tuple[str, str, str], str] = {}
_LEARNING_LOCK = threading.Lock()


def say_learning_state(speaker: str, channel: str, device_key: str, verdict: str, why: str) -> None:
    """Say whether the voiceprint can learn through this channel and
    microphone -- when that CHANGES, not at every command. A per-sample INFO
    line was the only sign that ACE had learned nothing in two boots
    (2026-11-15: no liveness evidence through the raw tap); a change is said
    once, in the log and the terminal's narrative, with what would let it
    learn. Keyed by the microphone too: a new one is a new question. The boot
    asks it before the first command (:func:`remind_learning_state`), so the
    first command does not say it again. NEVER raises."""
    try:
        from backend.voice_unlock.voice_biometric_intelligence import PHYSICS_AUTHENTIC

        key = (speaker, channel, device_key)
        with _LEARNING_LOCK:
            changed = _LEARNING_SAID.get(key) != verdict
            _LEARNING_SAID[key] = verdict
        if not changed:
            return
        if verdict == PHYSICS_AUTHENTIC:
            text = f"voice learning is on through {channel}: your voiceprint follows your voice ({why})"
        else:
            text = f"voice learning is waiting through {channel}: {why}"
        logger.info("[VoiceGate] %s", text)
        from backend.core.console_view import narrate
        narrate(text, "note")
    except Exception:  # noqa: BLE001 -- saying it must never touch learning or a command
        logger.debug("[VoiceGate] learning state not said", exc_info=True)


#: Each microphone channel already told it has no voiceprint (this process).
_UNENROLLED_SAID: set = set()


def unenrolled_microphone(utterance: Any, identity: Any = None, projection: Any = None) -> str:
    """*utterance*'s microphone channel when the enrolled owner has NO
    voiceprint on it, from a trusted, built ledger; "" otherwise -- no
    microphone said, nobody enrolled, an untrusted or unbuilt ledger (where
    nothing is enrolled anywhere, and a missing print proves nothing).
    NEVER raises."""
    try:
        from backend.core.command_identity import CHANNEL_DEVICE_SEPARATOR, voiceprint_channel
        from backend.hud.voice_identity import get_voice_identity
        from backend.voice_unlock.voiceprint_ledger import get_voiceprint_projection

        channel = voiceprint_channel(utterance)
        if CHANNEL_DEVICE_SEPARATOR not in channel:
            return ""
        owner = (identity or get_voice_identity()).enrolled_speaker()
        if not owner:
            return ""
        view = projection or get_voiceprint_projection()
        verdict = view.anchor_verdict
        if not view.ready or view.broken_at is not None or (verdict is not None and not verdict.ok):
            return ""
        return channel if view.template(owner, channel) is None else ""
    except Exception:  # noqa: BLE001 -- unknown is never "unenrolled"
        logger.debug("[VoiceGate] microphone enrollment not read", exc_info=True)
        return ""


def say_unenrolled_microphone(utterance: Any, channel: str) -> None:
    """Said ONCE per microphone (log and the terminal's narrative): it has no
    voiceprint, what still works, and how to enroll it (operator decision
    2026-11-28). NEVER raises."""
    try:
        with _LEARNING_LOCK:
            if channel in _UNENROLLED_SAID:
                return
            _UNENROLLED_SAID.add(channel)
        dev = getattr(utterance, "device", None)
        name = str(getattr(dev, "name", "") or "") or "this microphone"
        text = (f"{name} has no voiceprint yet ({channel}): everyday commands work; an approval takes its spoken "
                f"code alone; to enroll it, run `python -m backend.voice_unlock.enroll_voiceprint enroll` "
                f"and speak through it")
        logger.info("[VoiceGate] %s", text)
        from backend.core.console_view import narrate
        narrate(text, "note")
    except Exception:  # noqa: BLE001
        logger.debug("[VoiceGate] unenrolled microphone not said", exc_info=True)


def remind_learning_state(channel: str, device: Any) -> None:
    """Before the first command: can the voiceprint learn through *channel*'s
    microphone *device* (the voice loop's, as the daemon reports it)? Said
    once per microphone (:func:`say_learning_state`). Nobody to learn for --
    no operator-enrolled voiceprint, an untrusted ledger -- is said as
    such. Blocking (the ledger is a file): call it off the event loop.
    NEVER raises."""
    try:
        from backend.voice_unlock.adversarial_capture import CaptureRefused, capture_target
        from backend.voice_unlock.liveness_evaluator import learning_readiness
        from backend.voice_unlock.voice_biometric_intelligence import PHYSICS_AUTHENTIC, PHYSICS_UNAVAILABLE
        from backend.voice_unlock.voiceprint_calibration import liveness_in_context

        device_key = str(getattr(device, "key", "") or "")
        try:
            speaker, channel = capture_target(channel)
        except CaptureRefused as exc:
            say_learning_state("", channel, device_key, PHYSICS_UNAVAILABLE, str(exc))
            return
        ready, why = learning_readiness(liveness_in_context(speaker, channel), device_key,
                                        str(getattr(device, "name", "") or ""))
        say_learning_state(speaker, channel, device_key, PHYSICS_AUTHENTIC if ready else PHYSICS_UNAVAILABLE, why)
    except Exception:  # noqa: BLE001
        logger.debug("[VoiceGate] learning state not reminded", exc_info=True)


def _learn_on_bootstrap(voice: Any, audio: Optional[bytes], utterance: Any, decision: GateDecision) -> None:
    """The command's liveness was unconfirmed although its identity passed
    at the acting level: ask, in the background, whether ACE may learn from
    the sample anyway (``VoiceIdentity.learning_liveness``: the synthetic
    bootstrap where there is no physical model), and hand it over only on
    "authentic". The command's decision is already made and never changes.
    NEVER raises."""
    if not _teaches(utterance):
        return
    learn = getattr(voice, "learning_liveness", None)
    ident = decision.identification
    if not callable(learn) or ident is None:
        return

    async def go() -> None:
        try:
            from backend.voice_unlock.voice_biometric_intelligence import PHYSICS_AUTHENTIC

            with _in_context(utterance):
                verdict, why = await learn(audio, speaker=ident.speaker)
            logger.debug("[VoiceGate] learning liveness for sample %s: %s (%s)", decision.sample or "-", verdict, why)
            dev = getattr(utterance, "device", None)
            from backend.core.command_identity import voiceprint_channel
            say_learning_state(ident.speaker, voiceprint_channel(utterance) or "-",
                               str(getattr(dev, "key", "") or ""), verdict, why)
            if verdict == PHYSICS_AUTHENTIC:
                import dataclasses

                _teach(utterance, dataclasses.replace(decision, learning_liveness=verdict))
        except Exception:  # noqa: BLE001 -- learning must never touch a command
            logger.debug("[VoiceGate] learning liveness failed", exc_info=True)

    try:
        t = asyncio.ensure_future(go())
        _LEARNING_TASKS.add(t)
        t.add_done_callback(_LEARNING_TASKS.discard)
    except Exception:  # noqa: BLE001
        logger.debug("[VoiceGate] could not schedule learning liveness", exc_info=True)


BARGE_IN_LEVELS = (Assurance.SPEAKER.value, Assurance.LIVE_SPEAKER.value)


def barge_in_level() -> Assurance:
    """``JARVIS_VOICE_GATE_BARGE_IN_LEVEL``: the bar at which speech that
    talked over JARVIS counts as the owner's (``speaker`` by default --
    VBI's borderline mark; ``live_speaker`` for the confident mark). An
    invalid value is the stricter level, logged."""
    raw = (os.getenv("JARVIS_VOICE_GATE_BARGE_IN_LEVEL", "") or "").strip().lower()
    if not raw:
        return Assurance.SPEAKER
    if raw in BARGE_IN_LEVELS:
        return Assurance(raw)
    logger.warning("[VoiceGate] invalid JARVIS_VOICE_GATE_BARGE_IN_LEVEL=%r; using live_speaker", raw)
    return Assurance.LIVE_SPEAKER


@dataclass
class BargeInVerdict:
    """Whether speech that talked over JARVIS was its owner's.

    It decides ONE thing: whether that speech becomes a new turn. JARVIS
    has already stopped speaking (stopping is safe and reversible), and a
    turn that goes on is still checked in full by :meth:`VoiceGate.admit`
    before it does anything -- so only a CLEAR non-match drops the speech.

    A non-match is clear only where the onset's own record shows it
    (``onset_record``): ``measured`` is what the match found, ``owner``
    what may be acted on. 2026-11-30: 38 of 42 onset rejections were the
    owner."""

    owner: Optional[bool]          # True: the owner; False: clearly someone else; None: unknown
    reason: str
    confidence: float = 0.0
    level: str = ""
    mode: str = _DEFAULT_MODE
    elapsed_s: float = 0.0
    measured: Optional[bool] = None   # what the match itself found, before its record was asked

    @property
    def drop_turn(self) -> bool:
        return self.owner is False and self.mode == MODE_ENFORCE


async def _rejection_as_recorded(verdict: BargeInVerdict, utterance: Any, level: Assurance) -> BargeInVerdict:
    """An onset rejection, as its channel's record lets it stand: clear, or
    advisory (``owner`` None, the reason saying why). Off the loop; an
    unreadable record is advisory."""
    from backend.core import onset_record
    from backend.core.async_offload import call_off_loop
    from backend.core.command_identity import voiceprint_channel
    channel = voiceprint_channel(utterance) if utterance is not None else ""
    try:
        standing = await call_off_loop(onset_record.rejection_standing, channel, calibration_level(level))
    except Exception as exc:  # noqa: BLE001
        standing = onset_record.Standing(False, f"record not asked ({type(exc).__name__})")
    if standing.decisive:
        return verdict
    return dataclasses.replace(verdict, owner=None, reason=f"{verdict.reason}; advisory -- {standing.said}")


async def barge_in_match(audio: Optional[bytes], *, identity: Any = None,
                         utterance: Any = None) -> BargeInVerdict:
    """The fast speaker match on a barge-in's onset (the echo-cancelled tap).
    NEVER raises (a fault is "unknown": the full check still runs later).

    *utterance* says where the onset was captured (its client and
    microphone). The verifier compares a voice with the voiceprint enrolled
    for its capture channel and decides with that channel's marks
    (``SpeakerVerificationService.voiceprint_template``), both read from the
    utterance in context -- and an onset arrives BEFORE any command exists,
    so without it the match was made against no channel at all and could
    never find the owner. The match runs as that utterance."""
    import time as _time
    t0 = _time.monotonic()
    mode = gate_mode()
    level = barge_in_level()
    if mode == MODE_OFF:
        return BargeInVerdict(None, "gate off", level=level.value, mode=mode)
    try:
        from backend.hud.voice_identity import Verdict, get_voice_identity
        voice = identity or get_voice_identity()
        ident = await asyncio.wait_for(identified(audio, utterance=utterance, identity=voice),
                                       timeout=_verify_timeout_s())
        verdict, conf = str(ident.verdict), float(ident.confidence or 0.0)
        marks = _marks_of(ident, utterance, voice)
        pass_at, ask_from = thresholds(level, marks)
        if pass_at is None:
            out = BargeInVerdict(None, f"{verdict} at {conf:.2f}: uncalibrated, not decisive", conf,
                                 level.value, mode)
        elif verdict == Verdict.VERIFIED.value and conf >= pass_at:
            out = BargeInVerdict(True, f"verified {conf:.2f} >= {pass_at:.2f}", conf, level.value, mode,
                                 measured=True)
        elif standing_of(ident, marks) is Standing.CONFIRMED_REJECTED:
            out = await _rejection_as_recorded(
                BargeInVerdict(False, f"rejected {conf:.2f} < {ask_from:.2f}", conf, level.value, mode,
                               measured=False), utterance, level)
        else:
            out = BargeInVerdict(None, f"{verdict} at {conf:.2f}: not decisive", conf, level.value, mode)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        out = BargeInVerdict(None, f"match fault: {type(exc).__name__}: {exc}", level=level.value, mode=mode)
    out.elapsed_s = _time.monotonic() - t0
    logger.info("[VoiceGate] barge-in owner=%s level=%s mode=%s channel=%s %s (%.0f ms)", out.owner, out.level,
                mode, getattr(utterance, "client", None) or "-", out.reason, out.elapsed_s * 1000)
    return out


_GATE: Optional[VoiceGate] = None


def get_voice_gate() -> VoiceGate:
    global _GATE
    if _GATE is None:
        _GATE = VoiceGate()
    return _GATE


def reset_voice_gate() -> None:
    """Testing seam."""
    global _GATE
    _GATE = None


async def admit_command(classification: Any, *, own_flow: bool = False) -> GateDecision:
    """The chokepoint: the decision for the command in this context."""
    return await get_voice_gate().admit(required_assurance(classification, own_flow=own_flow))


async def escalate(decision: GateDecision, level: Assurance, why: str) -> GateDecision:
    """Ask again, at *level*, about the same utterance (a route the Mind's
    decision did not choose is about to act). Reuses the verifier's answer."""
    if not decision.applies or decision.level.rank >= level.rank:
        return decision
    return await get_voice_gate().admit(Requirement(level, why), prior=decision)


__all__ = ["Assurance", "BargeInVerdict", "GateDecision", "SpeakerCheck", "SpeakerResult", "Standing",
           "NOT_ENOUGH_SPEECH", "NOT_ENOUGH_SPEECH_CONFIRM", "say_unenrolled_microphone", "unenrolled_microphone", "Shortfall", "SpeechQuality", "speech_quality", "audio_digest", "identified",
           "ASK_AGAIN", "TURN_ASK_AGAIN", "TURN_DROP", "TURN_PROCEED", "current_speaker_check", "speaker_scope",
           "standing_of", "turn_rule", "barge_in_level", "barge_in_match", "MODE_ENFORCE", "MODE_OBSERVE", "MODE_OFF",
           "OUTCOME_CONFIRM", "OUTCOME_NOT_APPLICABLE", "OUTCOME_PASS", "OUTCOME_REFUSE",
           "Requirement", "VoiceGate", "admit_command", "escalate", "gate_mode",
           "get_voice_gate", "required_assurance", "requirement_for_capability",
           "reset_voice_gate", "thresholds"]

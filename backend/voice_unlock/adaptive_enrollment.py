"""
adaptive_enrollment - THE voiceprint mutation pipeline, and Adaptive Continuous
Enrollment (ACE): the owner's voiceprint follows the owner's voice, only from
commands that proved it was the owner.

ONE WRITER
----------
Every change to a voiceprint goes through this module: learned updates
(:meth:`AdaptiveEnrollment.submit`, from any source, judged by the guards
below), operator-authorised enrollment (:func:`enroll_anchor`), the stored
print's genesis copy (:func:`import_stored_print`), rollback
(:func:`rollback`), and the projection of a print into ``speaker_profiles``
(:func:`write_profile_store`, the only caller of
``update_speaker_embedding``). Each is a ledger append
(``voiceprint_ledger``), then the in-memory projection advances. The sources
that used to write the print themselves -- the passive sentry's evolution,
incremental learning, human-feedback retraining, the legacy recognition
engines, migrations -- submit here and are refused for the evidence they do
not have. ``tests/voice/test_voiceprint_single_writer.py`` fails if any code
writes a voiceprint anywhere else.

WHAT MAY TEACH THE PRINT
------------------------
A sample teaches the template only when ALL of these hold; any one failing
is a refusal, logged with its reason:

* the voice gate judged it at the acting level (``Assurance.LIVE_SPEAKER``)
  and EITHER passed it with the liveness check finding it ``authentic``
  (``liveness_evaluator``, fitted to the operator's own live and physical
  replay captures) OR found its identity through the acting mark with the
  command's liveness merely unconfirmed -- never "not live" -- and the
  learning bootstrap (``VoiceIdentity.learning_liveness``: synthetic
  replays, only where the microphone has no physical model) finding it
  ``authentic``. The hook is called from exactly those two places in
  ``voice_gate``; nothing else calls it;
* it is not echo-contaminated (``Utterance.contaminated``);
* its channel (``Utterance.client``) has an OPERATOR-ENROLLED anchor in the
  voiceprint ledger. A channel with no anchor of its own (the browser, the
  barge-in tap) never moves anything, so a browser sample can never drift
  the raw-tap print;
* it is not borderline: its score is at least ``pass_at + band``, where
  ``pass_at`` is the gate's own acting mark and ``band`` the spread
  (standard deviation) of this channel's authenticated scores -- measured,
  from the scores seen and those the ledger accepted; until
  ``min_samples()`` of them exist, the owner's own spread at enrollment;
* in the model's space it is as close to the anchor as the owner's own
  enrollment samples were: ``cos(sample, anchor) >= mean - k*std`` of the
  enrollment samples' similarity to their anchor (``k`` =
  ``JARVIS_VOICE_ACE_SIGMA``);
* the channel's last update was at least ``JARVIS_VOICE_ACE_MIN_INTERVAL_S``
  ago (rate limit), and this exact sample has not taught it already.

HOW FAR IT MAY MOVE
-------------------
The update is the existing EMA law (``biometric_evolution.blend_profile``),
``t' = (1-a) t + a x`` with ``x`` scaled to the template's norm. Its weight
is the running mean's own, ``a = 1/(n+1)`` for a template that is the mean of
``n`` samples (the anchor's enrollment samples plus every accepted update),
never below ``1/JARVIS_VOICE_ACE_MEMORY`` so it keeps adapting. Two bounds,
both checked on the RESULT, refuse an update rather than clamp it:

* per update: the template may turn by at most ``a`` times the angle of the
  furthest sample enrollment would accept -- what one genuine sample at the
  edge would do;
* cumulative: it stays within ``JARVIS_VOICE_ACE_MAX_DRIFT`` cosine distance
  of the anchor -- by default the distance of a typical enrollment sample
  from the anchor, the furthest a genuine change of voice or microphone
  plausibly moves a mean.

Every accepted update is a ledger record (``voiceprint_ledger``: score,
similarity to anchor and to the previous template, weight, bounds), and
``python -m backend.voice_unlock.enroll_voiceprint rollback`` puts the
template back to the anchor.

OFF THE COMMAND PATH
--------------------
:meth:`AdaptiveEnrollment.consider` only schedules: the embedding, the
checks and the ledger write run in a background task (the file write in a
worker thread), so a command never waits for learning, and a failure in
learning never touches a command. NEVER raises.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import collections
import logging
import math
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Deque, Dict, List, Optional, Tuple

import numpy as np

from backend.voice_unlock.voiceprint_ledger import (
    EVENT_ACE, ChannelState, StaleParentError, cosine, embedding_digest, get_voiceprint_ledger,
)

logger = logging.getLogger("JARVIS.ACE")


def _env_float(name: str, default: float, lo: float, hi: float) -> float:
    from backend.voice.voiceprint_enrollment import _env_float as env

    return env(name, default, lo, hi)


def ace_enabled() -> bool:
    """``JARVIS_VOICE_ACE_ENABLED`` (default on: it can only act on a channel
    the operator enrolled)."""
    return (os.environ.get("JARVIS_VOICE_ACE_ENABLED", "") or "true").strip().lower() not in (
        "0", "false", "no", "off")


def ace_sigma() -> float:
    """How many standard deviations below the enrollment samples' mean
    similarity to the anchor a sample may sit and still teach."""
    return _env_float("JARVIS_VOICE_ACE_SIGMA", 2.0, 0.0, 6.0)


def ace_min_interval_s() -> float:
    """Shortest time between two updates of one channel."""
    return _env_float("JARVIS_VOICE_ACE_MIN_INTERVAL_S", 300.0, 0.0, 7 * 86400.0)


def ace_memory() -> int:
    """Samples the template remembers at least: the EMA weight never falls below 1/this."""
    return int(_env_float("JARVIS_VOICE_ACE_MEMORY", 50, 2, 100000))


def ace_max_drift() -> Optional[float]:
    """``JARVIS_VOICE_ACE_MAX_DRIFT``: cosine distance from the anchor the
    template may reach. Unset: derived from the enrollment (see module doc)."""
    raw = (os.environ.get("JARVIS_VOICE_ACE_MAX_DRIFT") or "").strip()
    if not raw:
        return None
    try:
        v = float(raw)
        if 0.0 < v < 2.0:
            return v
    except ValueError:
        pass
    logger.warning("[ACE] invalid JARVIS_VOICE_ACE_MAX_DRIFT=%r; deriving it from the enrollment", raw)
    return None


@dataclass(frozen=True)
class Bounds:
    """What one channel's next update must satisfy, all derived."""

    pass_at: float
    band: float
    band_basis: str
    floor_cos: float
    alpha: float
    max_step_angle: float
    max_drift: float
    drift_basis: str

    @property
    def min_score(self) -> float:
        return self.pass_at + self.band

    def as_dict(self) -> Dict[str, Any]:
        return {"pass_at": round(self.pass_at, 6), "band": round(self.band, 6),
                "band_basis": self.band_basis, "min_score": round(self.min_score, 6),
                "floor_cos": round(self.floor_cos, 6), "alpha": round(self.alpha, 6),
                "max_step_angle": round(self.max_step_angle, 6),
                "max_drift": round(self.max_drift, 6), "drift_basis": self.drift_basis}


def derive_bounds(state: ChannelState, observed: List[float], pass_at: float,
                  min_observations: int) -> Optional[Bounds]:
    """The bounds for *state*'s next update, or None when its anchor carries
    no enrollment statistics to derive them from (fail closed)."""
    s = state.anchor.stats or {}
    try:
        mu = float(s["sample_to_anchor_mean"])
        sd = float(s["sample_to_anchor_std"])
        pair_sd = float(s["pairwise_std"])
        n_anchor = int(s["samples"])
    except (KeyError, TypeError, ValueError):
        return None
    if not (-1.0 <= mu <= 1.0) or sd < 0.0 or n_anchor < 1:
        return None
    if len(observed) >= min_observations:
        band, basis = float(np.std(observed)), f"observed({len(observed)})"
    else:
        band, basis = pair_sd, "enrollment_spread"
    floor_cos = max(-1.0, min(1.0, mu - ace_sigma() * sd))
    n = n_anchor + state.updates_since_anchor
    alpha = max(1.0 / (n + 1.0), 1.0 / ace_memory())
    configured = ace_max_drift()
    max_drift = configured if configured is not None else max(0.0, 1.0 - mu)
    return Bounds(pass_at=float(pass_at), band=band, band_basis=basis, floor_cos=floor_cos,
                  alpha=alpha, max_step_angle=alpha * math.acos(floor_cos),
                  max_drift=max_drift,
                  drift_basis="configured" if configured is not None else "enrollment")


@dataclass
class Outcome:
    """What ACE did with one sample (for the log, the tests and status)."""

    accepted: bool
    reason: str
    channel: str = ""
    sample: str = ""
    version: Optional[int] = None
    stats: Dict[str, Any] = field(default_factory=dict)


def _angle(a: Any, b: Any) -> float:
    return math.acos(max(-1.0, min(1.0, cosine(a, b))))


def plan_update(state: ChannelState, x: np.ndarray, score: float,
                bounds: Bounds) -> Tuple[Optional[np.ndarray], str, Dict[str, Any]]:
    """The updated template for sample embedding *x*, or (None, why). Pure."""
    from backend.core.ouroboros.governance.comms.duplex.biometric_evolution import blend_profile

    t = np.asarray(state.active.embedding, dtype=np.float32).reshape(-1)
    anchor = np.asarray(state.anchor.embedding, dtype=np.float32).reshape(-1)
    x = np.asarray(x, dtype=np.float32).reshape(-1)
    stats: Dict[str, Any] = {"score": round(float(score), 6), "bounds": bounds.as_dict()}
    if x.shape != t.shape:
        return None, f"dimension {x.size} does not match the template's {t.size} (model changed?)", stats
    nx = float(np.linalg.norm(x))
    if not np.all(np.isfinite(x)) or nx < 1e-12:
        return None, "the sample embedding is empty or not finite", stats
    cos_anchor = cosine(x, anchor)
    stats["sample_cos_anchor"] = round(cos_anchor, 6)
    stats["sample_cos_template"] = round(cosine(x, t), 6)
    if cos_anchor < bounds.floor_cos:
        return None, (f"sample is {cos_anchor:.3f} from the anchor, below the enrollment floor "
                      f"{bounds.floor_cos:.3f}"), stats
    new = blend_profile(t, x * (float(np.linalg.norm(t)) / nx), alpha=bounds.alpha)
    if new is None:
        return None, "the EMA blend was refused (shape or non-finite)", stats
    step, drift = _angle(new, t), 1.0 - cosine(new, anchor)
    stats.update(step_angle=round(step, 6), drift=round(drift, 6),
                 cos_to_prev=round(cosine(new, t), 6), cos_to_anchor=round(1.0 - drift, 6))
    if step > bounds.max_step_angle * (1.0 + 1e-9):
        return None, f"step {step:.4f} rad exceeds the per-update bound {bounds.max_step_angle:.4f}", stats
    if drift > bounds.max_drift:
        return None, (f"template would sit {drift:.4f} from the anchor, beyond the drift bound "
                      f"{bounds.max_drift:.4f}"), stats
    return new, "accepted", stats


@dataclass(frozen=True)
class Evidence:
    """What vouches for a sample that asks to teach a voiceprint.

    Every source of a proposed update states this; the pipeline judges it the
    same way whatever the source. Only the voice gate can supply a passing
    set (an acting-level PASS, liveness authentic, contamination measured
    clean, on an anchored channel); every other caller (the passive sentry,
    incremental learning, the legacy engines) is refused for what it lacks,
    by name."""

    source: str
    speaker: str
    channel: str = ""
    score: float = 0.0
    sample: str = ""
    level: str = ""
    outcome: str = ""
    liveness: str = ""
    #: The learning-bootstrap verdict when the command's own liveness was
    #: unconfirmed (``GateDecision.learning_liveness``), the identity
    #: verdict, and the acting mark it was judged against.
    learning_liveness: str = ""
    verdict: str = ""
    pass_at: float = 0.0
    #: None = not measured (refused: an unmeasured sample is not clean).
    contaminated: Optional[bool] = None


def evidence_of(utterance: Any, decision: Any) -> Evidence:
    """The voice gate's evidence for the sample it just judged."""
    from backend.core.command_identity import voiceprint_channel

    ident = getattr(decision, "identification", None)
    level = getattr(decision, "level", None)
    return Evidence(
        source="voice_gate", speaker=str(getattr(ident, "speaker", "") or ""),
        channel=voiceprint_channel(utterance),
        score=float(getattr(decision, "confidence", 0.0) or 0.0),
        sample=str(getattr(decision, "sample", "") or ""),
        level=str(getattr(level, "value", level) or ""), outcome=str(getattr(decision, "outcome", "") or ""),
        liveness=str(getattr(decision, "liveness", "") or ""),
        learning_liveness=str(getattr(decision, "learning_liveness", "") or ""),
        verdict=str(getattr(decision, "verdict", "") or ""),
        pass_at=float(getattr(decision, "pass_at", 0.0) or 0.0),
        contaminated=(bool(getattr(utterance, "contaminated", True))
                      if getattr(utterance, "audio", None) else None))


class AdaptiveEnrollment:
    """THE voiceprint mutation pipeline. One per process.

    Learned updates enter through :meth:`submit` / :meth:`submit_sync`
    (guards, then ledger append, then projection); the voice gate's hook is
    :meth:`consider`. Enrollment, the genesis copy of the stored print,
    rollback and the ``speaker_profiles`` projection are this module's
    :func:`enroll_anchor`, :func:`import_stored_print`, :func:`rollback` and
    :func:`write_profile_store`. Nothing else writes a voiceprint
    (``tests/voice/test_voiceprint_single_writer.py``)."""

    def __init__(self, *, ledger: Any = None, projection: Any = None, identity: Any = None,
                 clock: Any = time.time) -> None:
        from backend.voice_unlock.voiceprint_ledger import VoiceprintProjection

        self._ledger = ledger
        self._projection = projection if projection is not None else (
            VoiceprintProjection(ledger) if ledger is not None else None)
        self._identity = identity
        self._clock = clock
        self._observed: Dict[Tuple[str, str], Deque[float]] = {}
        self._seen: "collections.OrderedDict[str, None]" = collections.OrderedDict()
        self._locks: Dict[Tuple[str, str], asyncio.Lock] = {}
        self._sync_lock = threading.RLock()
        self._tasks: set = set()
        self.outcomes: Deque[Outcome] = collections.deque(maxlen=64)

    def _book(self) -> Any:
        return self._ledger if self._ledger is not None else get_voiceprint_ledger()

    def _view(self) -> Any:
        from backend.voice_unlock.voiceprint_ledger import get_voiceprint_projection

        view = self._projection if self._projection is not None else get_voiceprint_projection()
        if not view.ready:
            view.refresh()            # learning is off the command path: build it here if needed
        return view

    def _voice(self) -> Any:
        if self._identity is None:
            from backend.hud.voice_identity import get_voice_identity
            return get_voice_identity()
        return self._identity

    # -- the gate's hook --------------------------------------------------

    def consider(self, utterance: Any, decision: Any) -> None:
        """Called by the voice gate when it PASSED a sample at the acting
        level with liveness confirmed, or when the learning bootstrap
        confirmed one whose command liveness was unconfirmed (see the module
        docstring). Schedules learning; the guards decide. NEVER raises."""
        try:
            if not ace_enabled():
                return
            t = asyncio.ensure_future(self.learn(utterance, decision))
            self._tasks.add(t)
            t.add_done_callback(self._tasks.discard)
        except Exception:  # noqa: BLE001 -- learning must never touch a command
            logger.debug("[ACE] could not schedule", exc_info=True)

    async def drain(self) -> None:
        """Wait for scheduled learning (tests, shutdown)."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def learn(self, utterance: Any, decision: Any) -> Outcome:
        """Judge the gate's sample, embed it with the verifier's own extractor,
        and submit it. NEVER raises."""
        ev = evidence_of(utterance, decision)
        try:
            with self._sync_lock:
                screened = self._screen(ev)
            if isinstance(screened, Outcome):
                return self._done(screened)
            svc = await self._voice().service()
            if svc is None:
                return self._done(self._no(ev, "verifier not loaded"))
            # Prepared as the print it would update (voice_preparation): a
            # sample prepared another way would pull the print away from itself.
            from backend.voice_unlock import voice_preparation as vp
            state, _bounds = screened
            prep = vp.of_template(state.active)
            audio = vp.prepare(prep, utterance.audio, getattr(utterance, "voiced_spans", None))
            if audio is None:
                return self._done(self._no(ev, "not prepared as its print" if prep is None else "no voice to learn"))
            pcm = await svc._convert_audio_for_verification(audio)
            emb = await svc._extract_speaker_embedding(pcm) if pcm else None
            if emb is None:
                return self._done(self._no(ev, "no embedding from the verifier's own extractor"))
            x = np.asarray(emb.detach().cpu().numpy() if hasattr(emb, "detach") else emb,
                           dtype=np.float32).reshape(-1)
            return await self.submit(x, ev, _screened=screened)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            return self._done(self._no(ev, f"fault: {type(exc).__name__}: {exc}"))

    # -- the pipeline -----------------------------------------------------

    async def submit(self, embedding: Any, evidence: Evidence, *, _screened: Any = None) -> Outcome:
        """Submit one proposed update (off the loop: guards + append run in a worker)."""
        key = (evidence.speaker, evidence.channel)
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            return await asyncio.get_running_loop().run_in_executor(
                None, lambda: self.submit_sync(embedding, evidence, _screened=_screened))

    def submit_sync(self, embedding: Any, evidence: Evidence, *, _screened: Any = None) -> Outcome:
        """Every guard, then the ledger append, then the projection. NEVER raises."""
        try:
            with self._sync_lock:
                screened = _screened if _screened is not None else self._screen(evidence)
                if isinstance(screened, Outcome):
                    return self._done(screened)
                state, bounds = screened
                view = self._view()
                state = view.channel(evidence.speaker, evidence.channel) or state
                x = np.asarray(embedding, dtype=np.float32).reshape(-1)
                new, why, stats = plan_update(state, x, evidence.score, bounds)
                if new is None:
                    return self._done(self._no(evidence, why, **stats))
                stats["sample_digest"] = evidence.sample
                try:
                    v = self._book().append(
                        EVENT_ACE, speaker=evidence.speaker, channel=evidence.channel, embedding=new,
                        provenance={"source": evidence.source, "level": evidence.level,
                                    "liveness": evidence.liveness,
                                    "learning_liveness": evidence.learning_liveness, "sample_embedding": embedding_digest(x)},
                        stats=stats, expect_parent=state.active.seq)
                except StaleParentError as exc:
                    return self._done(self._no(evidence, f"template moved meanwhile ({exc}); this "
                                                         f"sample is not re-applied", **stats))
                view.refresh()
                from backend.voice_unlock.voiceprint_calibration import recalibrate

                recalibrate(evidence.speaker, evidence.channel, ledger=self._ledger,
                            view=view if self._ledger is not None else None)
                return self._done(Outcome(True, "accepted", evidence.channel, evidence.sample,
                                          version=v.seq, stats=stats))
        except Exception as exc:  # noqa: BLE001
            return self._done(self._no(evidence, f"fault: {type(exc).__name__}: {exc}"))

    def _screen(self, ev: Evidence) -> Any:
        """The guards that need no embedding: an :class:`Outcome` (refused) or (state, bounds)."""
        from backend.core.voice_gate import Assurance, OUTCOME_PASS
        from backend.voice_unlock.voice_biometric_intelligence import PHYSICS_AUTHENTIC
        from backend.voice.voiceprint_enrollment import min_samples

        from backend.hud.voice_identity import Verdict
        from backend.voice_unlock.voice_biometric_intelligence import PHYSICS_SPOOFED

        if ev.level != Assurance.LIVE_SPEAKER.value:
            return self._no(ev, f"not judged by the voice gate at the acting level (source {ev.source})")
        passed = ev.outcome == OUTCOME_PASS and ev.liveness == PHYSICS_AUTHENTIC
        # The command's liveness unconfirmed (never "not live"), the identity
        # through the acting mark, and the learning bootstrap saying live.
        bootstrapped = (ev.learning_liveness == PHYSICS_AUTHENTIC and ev.liveness != PHYSICS_SPOOFED
                        and ev.verdict == Verdict.VERIFIED.value and ev.pass_at > 0 and ev.score >= ev.pass_at)
        if not passed and not bootstrapped:
            if ev.outcome == OUTCOME_PASS or ev.learning_liveness:
                return self._no(ev, f"liveness {ev.liveness or 'unknown'}"
                                    + (f" (learning: {ev.learning_liveness})" if ev.learning_liveness else "")
                                    + ", not authentic")
            return self._no(ev, f"not passed by the voice gate at the acting level (source {ev.source})")
        if ev.contaminated is not False:
            return self._no(ev, "echo-contaminated or not measured")
        if not ev.channel or not ev.speaker:
            return self._no(ev, "no channel or speaker")
        # Once per sample, whatever is decided: a task of several steps passes
        # the same utterance at the acting level once per step.
        if ev.sample and ev.sample in self._seen:
            return self._no(ev, "this sample was already considered")
        self._remember(ev.sample)
        state = self._view().channel(ev.speaker, ev.channel)
        if state is None:
            return self._no(ev, "no operator-enrolled anchor on this channel")
        key = (ev.speaker, ev.channel)
        observed = self._observed.get(key)
        if observed is None:
            observed = self._observed[key] = collections.deque(state.accepted_scores, maxlen=ace_memory())
        prior = list(observed)
        observed.append(ev.score)
        from backend.voice_unlock.voiceprint_calibration import LEVEL_ACT, marks_for

        marks = marks_for(ev.speaker, ev.channel, view=self._view())
        pass_at = marks.pass_at(LEVEL_ACT)
        if pass_at is None:
            return self._no(ev, f"uncalibrated for acting: {marks.reason(LEVEL_ACT)}")
        bounds = derive_bounds(state, prior, pass_at, min_samples())
        if bounds is None:
            return self._no(ev, "the anchor carries no enrollment statistics: nothing to bound an update by")
        if ev.score < bounds.min_score:
            return self._no(ev, f"borderline: {ev.score:.3f} < {bounds.pass_at:.3f} + band "
                                f"{bounds.band:.3f} ({bounds.band_basis})", bounds=bounds.as_dict())
        since = state.last_update_at if state.last_update_at is not None else state.anchor.at
        wait = ace_min_interval_s() - (self._clock() - since)
        if wait > 0:
            return self._no(ev, f"rate-limited: next update in {wait:.0f}s")
        return state, bounds

    @staticmethod
    def _no(ev: Evidence, why: str, **stats: Any) -> Outcome:
        return Outcome(False, why, ev.channel, ev.sample, stats=stats)

    def _done(self, out: Outcome) -> Outcome:
        self.outcomes.append(out)
        logger.info("[ACE] %s channel=%s sample=%s: %s%s", "UPDATED" if out.accepted else "kept",
                    out.channel or "-", out.sample or "-", out.reason,
                    f" (version {out.version})" if out.version is not None else "")
        return out

    def _remember(self, sample: str) -> None:
        if not sample:
            return
        self._seen[sample] = None
        while len(self._seen) > ace_memory():
            self._seen.popitem(last=False)


# ---------------------------------------------------------------------------
# The other mutations: enrollment, the stored print's genesis copy, rollback,
# and the projection of a print into ``speaker_profiles``.
# ---------------------------------------------------------------------------

#: Who may enroll an anchor: the operator at the Mac (the grant), the
#: operator's own terminal command, a voice that verified as the owner
#: (replacing their own print), or the first voice when nobody is enrolled.
AUTHORIZATIONS = ("operator_grant", "operator_cli", "verified_owner", "first_enrollment")


def _projection_after_write() -> None:
    from backend.voice_unlock.voiceprint_ledger import get_voiceprint_projection

    view = get_voiceprint_projection()
    if view.ready:
        view.refresh()


async def write_profile_store(db: Any, *, speaker_id: int, embedding: Any, confidence: float,
                              is_primary_user: bool = True) -> None:
    """Project a ledger version into ``speaker_profiles`` -- the ONLY place a
    voiceprint is written to the profile store. Readers that are not the
    verifier (enrollment lookups, replicas) see the row; the verifier reads
    the ledger's projection."""
    if not await db.update_speaker_embedding(
            speaker_id=speaker_id, embedding=np.asarray(embedding, dtype=np.float32).tobytes(),
            confidence=float(confidence), is_primary_user=is_primary_user):
        raise RuntimeError("the learning database refused the voiceprint")


async def import_stored_print(speaker: str, embedding: Any, *, speaker_id: Optional[int] = None,
                              ledger: Any = None) -> Optional[Any]:
    """Make the ledger hold the ``speaker_profiles`` print it does not yet
    know (its genesis copy, ``legacy_snapshot``), so the stored print is
    restorable and the verifier serves it from the projection. A print the
    ledger already holds (same digest) is not appended again."""
    from backend.voice_unlock.voiceprint_ledger import (
        EVENT_LEGACY_SNAPSHOT, LEGACY_CHANNEL,
    )

    book = ledger if ledger is not None else get_voiceprint_ledger()
    digest = embedding_digest(embedding)

    def _held() -> Any:
        # Reading the ledger replays its file and asks the anchor (a
        # subprocess, a Keychain read): off the event loop, like the append
        # below. It ran ON the loop at every profile load (stall captures,
        # 2026-11-10: the loop thread in voiceprint_anchor._run_binary).
        return book.legacy_snapshot(speaker), book.channel(speaker, LEGACY_CHANNEL)

    known, held = await asyncio.get_running_loop().run_in_executor(None, _held)
    if digest in {v.digest for v in (known, held.active if held else None) if v is not None}:
        return None
    v = await asyncio.get_running_loop().run_in_executor(None, lambda: book.append(
        EVENT_LEGACY_SNAPSHOT, speaker=speaker, channel=LEGACY_CHANNEL, embedding=embedding,
        provenance={"source": "speaker_profiles", "speaker_id": speaker_id, "capture": "not recorded"}))
    if ledger is None:
        _projection_after_write()
    return v


async def enroll_anchor(*, speaker: str, channel: str, embedding: Any, authorization: str,
                        db: Any, speaker_id: int, stored_print: Any = None, confidence: float = 0.0,
                        provenance: Optional[Dict[str, Any]] = None,
                        stats: Optional[Dict[str, Any]] = None) -> Any:
    """Record an operator-authorised print as *channel*'s anchor.

    The stored print is copied to the ledger first (restorable). Without a
    channel (the web app's or the terminal's enrollment), or with no stored
    print yet, the anchor is also projected into ``speaker_profiles``."""
    from backend.voice_unlock.voiceprint_ledger import EVENT_ENROLL, LEGACY_CHANNEL

    if authorization not in AUTHORIZATIONS:
        raise PermissionError(f"enrollment needs one of {AUTHORIZATIONS}, not {authorization!r}")
    if stored_print is not None:
        await import_stored_print(speaker, stored_print, speaker_id=speaker_id)
    if not channel or stored_print is None:
        await write_profile_store(db, speaker_id=speaker_id, embedding=embedding, confidence=confidence)
    book = get_voiceprint_ledger()
    v = await asyncio.get_running_loop().run_in_executor(None, lambda: book.append(
        EVENT_ENROLL, speaker=speaker, channel=channel or LEGACY_CHANNEL, embedding=embedding,
        provenance={**(provenance or {}), "authorization": authorization}, stats=stats or {}))
    _projection_after_write()
    from backend.voice_unlock.voiceprint_calibration import recalibrate

    await asyncio.get_running_loop().run_in_executor(
        None, lambda: recalibrate(speaker, channel or LEGACY_CHANNEL))
    return v


def rollback(speaker: str, channel: str, *, reason: str, by: str, ledger: Any = None) -> Any:
    """Put *channel*'s template back to its anchor (the operator's command)."""
    book = ledger if ledger is not None else get_voiceprint_ledger()
    v = book.rollback(speaker, channel, reason=reason, by=by)
    if ledger is None:
        _projection_after_write()
    from backend.voice_unlock.voiceprint_calibration import recalibrate

    recalibrate(speaker, channel, ledger=ledger)
    return v


def submit_sync(embedding: Any, evidence: Evidence) -> Outcome:
    """Module-level entry for callers outside the gate (sync)."""
    return get_adaptive_enrollment().submit_sync(embedding, evidence)


async def submit(embedding: Any, evidence: Evidence) -> Outcome:
    """Module-level entry for callers outside the gate (async)."""
    return await get_adaptive_enrollment().submit(embedding, evidence)


_ACE: Optional[AdaptiveEnrollment] = None


def get_adaptive_enrollment() -> AdaptiveEnrollment:
    global _ACE
    if _ACE is None:
        _ACE = AdaptiveEnrollment()
    return _ACE


def reset_adaptive_enrollment() -> None:
    """Testing seam."""
    global _ACE
    _ACE = None


__all__ = ["AUTHORIZATIONS", "AdaptiveEnrollment", "Bounds", "Evidence", "Outcome", "ace_enabled",
           "derive_bounds", "enroll_anchor", "evidence_of", "get_adaptive_enrollment",
           "import_stored_print", "plan_update", "reset_adaptive_enrollment", "rollback", "submit",
           "submit_sync", "write_profile_store"]

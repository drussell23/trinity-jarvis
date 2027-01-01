"""
mac_voice_loop - the Mac audio daemon's events become JARVIS's voice loop.

``mac_audio_link`` carries the daemon's frames; this decides what they MEAN:

* ``voice_sample`` (the RAW microphone audio of an utterance, with its echo
  contamination) is held for the utterance's turn. Its contamination is
  compared with this microphone's calibrated cut-off (``echo_calibration``,
  a configured default until ``jarvis-audiod probe-echo`` has run) and
  travels on the command's :class:`~backend.core.command_identity.Utterance`:
  the voice gate treats a contaminated sample as UNCERTAIN ("say it again").
* ``turn_end`` is a spoken command: it runs through the one command pipeline
  (``UnifiedCommandProcessor.process_command`` -- which enters the two
  DoubleWord brains when ``JARVIS_VOICE_TWO_BRAIN_ENABLED`` is on, else the
  existing path) as a SPOKEN command, with its voice set to Daniel through the
  daemon: every line said for the command is a ``speak`` frame, never a file.
* while the operator is enrolling the voiceprint at the Mac
  (``python -m backend.voice_unlock.enroll_voiceprint enroll``, which writes a
  grant), a turn is an enrollment SAMPLE, not a command: its raw-tap audio
  goes to ``backend.voice_unlock.raw_tap_enrollment`` exactly as the gate
  would have scored it.
* ``barge_in`` (Daniel already stopped, the words HEARD reported) stops the
  command that was speaking (``command_cancel``) with its turn record trimmed
  to what was heard, word-precise across the sentences it had spoken.
* ``barge_in_candidate`` (the barge-in's onset audio) gets the fast speaker
  match (``voice_gate.barge_in_match``). The verdict decides one thing: whether
  the speech that interrupted becomes a new turn. It is awaited at the turn's
  end for no longer than the match has been observed to take (a
  Jacobson/Karels estimate over observed match latencies -- the repo's
  ``link_transport.RttEstimator``), bounded by configuration.
  A candidate with ``stop: "pending"`` is an onset the daemon could NOT
  decide from the signal (its double-talk detector has no echo-only
  distribution yet, or cannot separate): Daniel is still speaking and the
  onset is held. Only a verified owner (``owner is True``) answers
  ``barge_in_verdict: stop`` -- Daniel stops and the held onset becomes the
  turn; anything else answers ``resume``. The answer also says what the
  match heard (owner / other / unknown): the daemon learns the windows of
  that onset as echo only for a clear non-owner, never for "could not tell".
  The match runs as an utterance of this daemon on its microphone
  (:meth:`VoiceLoop._onset_utterance`), so the verifier compares the voice
  with this channel's voiceprint and marks.
* every ``turn_end`` that counts is judged by WHO spoke it: the speaker is
  checked once, as the turn is accepted, while the command thinks
  (``voice_gate.SpeakerCheck``); the turn's voice -- every line, every
  spoken acknowledgement -- waits on the turn rule (``voice_gate.turn_rule``,
  the policy file's ``voice_gate.turns``), and every act asks the gate,
  which holds the same rule in every mode. A turn taken without the wake
  word only because a conversation is under way (the follow-up window) is
  UNADDRESSED: its cue and its words on the page wait for the rule too, and
  unless its speaker is the verified owner it is dropped -- nothing said,
  nothing done, and the window is not held open by it. 2026-11-25 22:29:
  television speech in the window ("she messages she must", rejected) was
  answered and opened Messages.
* ``turn_end`` with ``continues`` is the same request resumed after a pause
  the daemon had taken for the end (it learns the speaker's pauses:
  ``JARVISAudio/TurnTiming.swift``): its text and audio include the fragment
  it continues. The fragment's command, if still running, is cancelled
  (``superseded_by_continuation``) and the whole request runs instead.
* a newer turn whose speaker is let through takes over an earlier turn
  whose answer nobody has heard yet (its acknowledgement may have been
  said; no work dispatched): the earlier command stops, its lines still
  waiting in the voice are withdrawn, and the newer turn runs with both
  turns' words (``superseded_by_newer_turn``; ``JARVIS_VOICE_OVERTAKE_UNANSWERED``).
  2026-11-30: 36 of 51 replies the user spoke over had answered words the
  user had already moved past -- they waited out a newer turn for the floor.
* ``soft_pause`` / ``soft_resume``: the daemon PAUSED Daniel on an edge (an
  onset whose last instants were louder than any echo-only instant) and
  either resumed him (nothing followed, or the match heard someone else) or
  went on to hold the onset. A held onset that says ``paused`` is physically
  not Daniel's echo -- speech went on with him silent -- so it stops him
  unless the match heard someone who is clearly NOT the owner.
* ``voice_sample_processed`` (the turn as the echo-cancelled tap heard it)
  is held with the turn's raw sample: once the raw audio verifies as the
  owner's, the processed audio teaches the tap shadow
  (``backend.voice_unlock.tap_shadow``) the onset match compares with.
* while this loop is installed the speaker model is loaded, locked in RAM
  and kept warm (``backend.voice_unlock.model_pinning``).
* ``doubletalk`` (the daemon's decision on an onset during playback: user,
  echo or unknown, with the measurements) and the ``aec`` block of
  ``status`` (the learned echo path and the detector's mode) are logged at
  INFO -- decisions as they come, the canceller's state when it changes --
  and exposed in :meth:`VoiceLoop.status`.

The loop is transport-agnostic: the local daemon link feeds it, and so does
the Body/Engine relay (``voice_link_relay``) when the turn is answered on the
Engine and its lines go back to the Mac's daemon as text.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import io
import logging
import math
import os
import struct
import sys
import time
import uuid
import wave
import dataclasses
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple

from backend.core import voice_activity

logger = logging.getLogger("JARVIS.MacVoiceLoop")

CLIENT = "jarvis-audiod"
#: Why a fragment's command stopped: the speaker went on, and the whole request replaced it.
REASON_CONTINUATION = "superseded_by_continuation"
#: Why a turn's command stopped before any of its answer was heard: the user
#: took a newer turn first, and that turn runs with both turns' words.
REASON_OVERTAKEN = "superseded_by_newer_turn"
#: A status line ("Still working on that.") of an earlier turn, withdrawn
#: before it began because a newer turn was let through (``turn_epoch``).
REASON_STALE_STATUS = "stale_status_line"
#: Why a turn's command was stopped before it said or did anything: the turn
#: rule for who spoke it (``voice_gate.turn_rule``) did not let it go on.
REASON_SPEAKER = "speaker_not_admitted"
SOURCE = "mac_audio_daemon"

Speak = Callable[[str, str], Awaitable[bool]]          # (key, text) -> delivered


def _stop_said(payload: Dict[str, Any]) -> str:
    """What silenced the voice at a stop, as the daemon reported it
    (``silenced_by``): the stop's own fade, or the soft pause before it.
    An older daemon that sends only ``stop_fade_ms`` is said as before."""
    by = str(payload.get("silenced_by") or "")
    pause = _ramp_said(payload.get("pause_fade_ms"), "faded out", "was cut")
    stop = _ramp_said(payload.get("stop_fade_ms"), "faded out", "was cut")
    if by == "pause_fade":
        return f"was already silent: the pause {pause.replace('faded out', 'had faded it out')}"
    if by == "pause_fade_then_stop_fade":
        return f"was fading at a pause, and the stop {stop.replace('faded out', 'faded it the rest of the way')}"
    if by == "pause_cut":
        return "was already silent: the pause had cut it"
    if by == "nothing_playing":
        return "was not playing"
    return stop


def _ramp_said(ms: Any, faded: str, cut: str) -> str:
    """How the voice changed level, as the daemon reported it: "<faded> over
    N ms", or *cut* when it reported no ramp (0, or an older daemon)."""
    if isinstance(ms, (int, float)) and not isinstance(ms, bool) and ms > 0:
        return f"{faded} over {_num(ms)} ms"
    return cut

#: Every daemon event :meth:`VoiceLoop.handle` acts on -- what a voice loop
#: needs to hear of the daemon, wherever the daemon is. The Body/Engine relay
#: forwards exactly these (less what may not leave the Mac), so a turn
#: answered on the Engine is heard as it is here: a list of its own drifted,
#: and the relay forwarded no partial transcript (an "uh-huh" over JARVIS was
#: a command on the Engine and only an acknowledgement on the Mac).
#: ``tests/audio/test_voice_relay_parity.py`` holds it to the dispatch.
EVENTS = frozenset({
    "status", "speech_start", "transcript_partial", "link_down", "soft_pause", "soft_resume",
    "voice_sample_processed", "doubletalk", "voice_sample", "voice_sample_missing", "capture_gap",
    "raw_tap_stalled", "raw_tap_restarted", "raw_tap_restart_failed", "barge_in_candidate", "barge_in",
    "speech_started", "speech_stopped", "speech_dropped", "speech_finished", "audio_overload", "turn_end",
    "speech_waiting", "cue_played", "cue_dropped", "tap_alignment", "raw_feed",
    "raw_feed_step", "echo_arrival", "audio_restart_ask",
})


def _float_env(name: str, default: float, lo: float) -> float:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        return max(lo, float(raw))
    except ValueError:
        logger.warning("[VoiceLoop] invalid %s=%r; using %s", name, raw, default)
        return default


def verdict_wait_floor_s() -> float:
    """Shortest wait for a barge-in verdict at a turn's end (before any match
    has been timed). ``JARVIS_AUDIOD_BARGE_IN_VERDICT_FLOOR_MS``."""
    return _float_env("JARVIS_AUDIOD_BARGE_IN_VERDICT_FLOOR_MS", 300.0, 1.0) / 1000.0


def verdict_wait_cap_s() -> float:
    """Longest wait, however slow the match has been. ``JARVIS_AUDIOD_BARGE_IN_VERDICT_CAP_MS``."""
    return _float_env("JARVIS_AUDIOD_BARGE_IN_VERDICT_CAP_MS", 2000.0, 1.0) / 1000.0


def sample_ttl_s() -> float:
    """How long an utterance's audio waits for its turn. ``JARVIS_AUDIOD_SAMPLE_TTL_S``."""
    return _float_env("JARVIS_AUDIOD_SAMPLE_TTL_S", 30.0, 0.1)


def _discard(coro: Any) -> None:
    """A coroutine that will never be awaited is closed (no 'never awaited')."""
    close = getattr(coro, "close", None)
    if callable(close):
        close()


async def _settled(work: "asyncio.Future[Any]") -> None:
    """Let a stopped command end in the background; what it raised is logged."""
    try:
        await work
    except asyncio.CancelledError:
        pass
    except Exception:  # noqa: BLE001
        logger.debug("[VoiceLoop] a stopped command ended with a fault", exc_info=True)


def wake_required() -> bool:
    """Whether a turn must name an assistant to count when no conversation is
    under way. ``JARVIS_VOICE_WAKE_REQUIRED``, default true: the microphone
    hears the room, and speech nobody addressed to an assistant is not a
    command."""
    return (os.environ.get("JARVIS_VOICE_WAKE_REQUIRED", "") or "true").strip().lower() not in (
        "0", "false", "no", "off")


def takeover_min_overlap_words() -> int:
    """How many words two turns must share before one is read as repeating
    the other (``voice_takeover.min_overlap_words`` in the policy): a single
    shared word ("...in real time" / "time to go") is a coincidence, not a
    repeat; 0 counts nothing as a repeat (every word kept). Raises when it
    is missing or negative."""
    from backend.core import policy_file

    value = int((policy_file.section("voice_takeover") or {})["min_overlap_words"])
    if value < 0:
        raise ValueError("voice_takeover.min_overlap_words must not be negative")
    return value


def merge_turn_words(parts: List[str]) -> str:
    """The words of turns taken over together, in the order they were said,
    each said ONCE. 2026-11-30 19:02:11 (live): a takeover of a takeover ran
    with "...can you see me like moving screens and real time like windows
    and real time okay jarvis karen can you see me like moving screens" -- the
    recogniser had handed a stretch of the earlier turn over again, and the
    words were joined end to end. Folded left to right, compared as a person
    reads them (``outbound_message.plain``):

    * a part whose words already run, in order, inside what came before adds
      nothing;
    * what came before, running whole inside the part, is replaced by it;
    * else the part is joined after the LONGEST run of words ending what came
      before and beginning the part -- once.

    A run is counted only from :func:`takeover_min_overlap_words` words. With
    the policy unreadable, parts are joined whole (nothing is dropped on a
    guess). NEVER raises."""
    from backend.core.outbound_message import plain

    try:
        least = takeover_min_overlap_words()
    except Exception as exc:  # noqa: BLE001 -- not knowing what a repeat is: every word is kept
        logger.warning("[VoiceLoop] takeover words joined whole: %s", exc)
        least = 0
    words: List[str] = []
    for part in parts:
        new = str(part or "").split()
        if least:
            keys, adds = [plain(w) for w in words], [plain(w) for w in new]
            if len(adds) >= least and _runs_inside(adds, keys):
                continue
            if len(keys) >= least and _runs_inside(keys, adds):
                words = new
                continue
            shared = next((k for k in range(min(len(keys), len(adds)), least - 1, -1)
                           if keys[-k:] == adds[:k]), 0)
            new = new[shared:]
        words = words + new
    return " ".join(words)


def _runs_inside(run: List[str], words: List[str]) -> bool:
    """Do *run*'s words appear in *words*, in order and next to each other?"""
    n = len(run)
    return any(words[i:i + n] == run for i in range(len(words) - n + 1))


def overtake_unanswered() -> bool:
    """Whether a newer turn takes over an earlier one whose answer has not
    begun to be heard (:meth:`VoiceLoop._overtake`). ``JARVIS_VOICE_OVERTAKE_UNANSWERED``,
    default true. 2026-11-30, live: 47 of 51 replies the user spoke over had
    waited for the user to finish, and in 36 the user had already finished a
    NEWER turn -- the reply answered words the user had moved past, then was
    stopped by the user going on."""
    return (os.environ.get("JARVIS_VOICE_OVERTAKE_UNANSWERED", "") or "true").strip().lower() not in (
        "0", "false", "no", "off")


def followup_window_s() -> float:
    """How long after an assistant last spoke a reply may follow without its
    name. ``JARVIS_VOICE_FOLLOWUP_WINDOW_S``; 0 makes every turn name one."""
    return _float_env("JARVIS_VOICE_FOLLOWUP_WINDOW_S", 8.0, 0.0)


def unaddressed_shape(text: str, payload: Optional[Dict[str, Any]] = None) -> str:
    """What is said -- in the log and on the terminal -- of a turn that is NOT
    for JARVIS (not addressed, or a speaker not let through): its shape, never
    its words. How many words, how long it was spoken, how far over the room.
    Live 2026-11-27: a private conversation in the room, and a spoken test
    code, were written to the log word for word by this path. NEVER raises."""
    parts = []
    try:
        count = len(str(text or "").split())
        parts.append(f"{count} word{'' if count == 1 else 's'}")
        ms = (payload or {}).get("speech_ms")
        if isinstance(ms, (int, float)) and not isinstance(ms, bool) and math.isfinite(ms) and ms > 0:
            parts.append(f"{ms / 1000.0:.1f} s")
        snr = ((payload or {}).get("acoustics") or {}).get("snr_db")
        if isinstance(snr, (int, float)) and not isinstance(snr, bool) and math.isfinite(snr):
            parts.append(f"{snr:.0f} dB over the room")
    except Exception:  # noqa: BLE001 -- a shape that cannot be read says nothing more
        pass
    return ", ".join(parts) or "no words"


def addressed_agent(text: str) -> Any:
    """The assistant *text* names (JARVIS, or Karen for O+V), by the agent
    registry's own wake words, or None."""
    from backend.voice.agent_registry import route_by_wake_word
    return route_by_wake_word(text)


def target_level_dbov() -> float:
    """Active speech level the voiceprint audio is brought to:
    ``JARVIS_AUDIOD_BIOMETRIC_LEVEL_DBOV``, default -26 dBov (ITU-T P.56's
    nominal active speech level)."""
    raw = (os.environ.get("JARVIS_AUDIOD_BIOMETRIC_LEVEL_DBOV") or "").strip()
    try:
        v = float(raw) if raw else -26.0
        if -60.0 <= v <= -1.0:
            return v
    except ValueError:
        pass
    logger.warning("[VoiceLoop] invalid JARVIS_AUDIOD_BIOMETRIC_LEVEL_DBOV=%r; using -26", raw)
    return -26.0


def verifier_min_s() -> float:
    """The shortest audio the speaker verifier works from: VBI's own floor
    (``voice_biometric_intelligence``: 16000 bytes of 16-bit 16 kHz = 0.5 s).
    ``JARVIS_VOICE_VERIFY_MIN_S`` if the operator raises it."""
    return _float_env("JARVIS_VOICE_VERIFY_MIN_S", 0.5, 0.05)


def floats_of(binary: bytes) -> "array.array":
    import array
    a = array.array("f")
    a.frombytes(binary[: len(binary) // 4 * 4])
    if sys.byteorder != "little":
        a.byteswap()
    return a


#: The active speech level's measurement, after ITU-T P.56: 10 ms frames, the
#: noise floor at the fifth of the frames that are quietest, speech 15.9 dB
#: above it, and a peak kept under full scale. One definition, read by the
#: arithmetic below and handed to the Rust that does the same (``dsp_core``).
_LEVEL_FRAMES_PER_SECOND = 100
_LEVEL_FLOOR_QUANTILE = 0.2
_LEVEL_MARGIN_DB = 15.9
_LEVEL_MIN_FLOOR_ENERGY = 1e-20
_LEVEL_PEAK_HEADROOM = 0.98


def active_level_gain(x: Sequence[float], rate: int = 16000, snr_db: float = _LEVEL_MARGIN_DB) -> float:
    """The gain that brings *x*'s ACTIVE speech level to the target --
    derived from the signal, not fixed.

    Why: the raw tap is the bare microphone, measured ~25-28 dB below the
    processed tap on the operator's Mac (-62/-57 dB vs -34/-33 dB RMS),
    because VPIO's own gain is not on it. At that level 16-bit quantisation
    noise is a real share of the signal, and the verifier's silence check
    (``speaker_verification_service``: mean |x| < 1e-4 on the first 1000
    samples) can read a quiet but real utterance as "silent". ECAPA's
    features are mean-normalised log-mel and largely level-invariant; the
    integer conversion and that check are not. So the level is set before
    quantisation: frame RMS over 10 ms frames, the noise floor as the 20th
    percentile, active frames those 15.9 dB above it (ITU-T P.56's margin),
    active level = RMS over them; gain = target / level, limited so the peak
    stays below full scale (a gain never clips).

    This is the reference: ``jarvis_dsp_core`` does the same arithmetic on
    the samples' own memory when it is built (:func:`_native_pcm16`)."""
    n = len(x)
    frame = max(1, rate // _LEVEL_FRAMES_PER_SECOND)
    if n < frame:
        return 1.0
    energies = []
    for i in range(0, n - frame + 1, frame):
        e = 0.0
        for v in x[i:i + frame]:
            e += v * v
        energies.append(e / frame)
    if not energies:
        return 1.0
    floor = sorted(energies)[min(len(energies) - 1, int(len(energies) * _LEVEL_FLOOR_QUANTILE))]
    bar = max(floor, _LEVEL_MIN_FLOOR_ENERGY) * (10.0 ** (snr_db / 10.0))
    active = [e for e in energies if e > bar] or energies
    level = math.sqrt(sum(active) / len(active))
    if level <= 0.0:
        return 1.0
    gain = (10.0 ** (target_level_dbov() / 20.0)) / level
    peak = max(abs(v) for v in x) or 1.0
    return min(gain, _LEVEL_PEAK_HEADROOM / peak)


def _native_pcm16(binary: bytes, sample_rate: int, *, normalise: bool, start: int) -> Optional[bytes]:
    """*binary* (float32 LE mono) from sample *start* as 16-bit LE PCM, by the
    Rust DSP core on a view of *binary*'s own memory -- no sample is copied
    in, and nothing loops in Python. None when the extension is not in use
    (or cannot take this input): the caller does the arithmetic itself.

    Why it matters where: this ran in pure-Python loops on the event loop for
    every sample of the raw tap, the processed tap and each barge-in onset
    (measured 2026-11-16, a 5 s utterance: 37 ms each in Python, 0.4 ms here;
    the bytes are identical)."""
    from backend.audio import dsp_core

    core = dsp_core.native()
    if core is None:
        return None
    try:
        import numpy as np

        samples = np.frombuffer(binary, dtype="<f4", count=len(binary) // 4)[max(0, start):]
        if not samples.dtype.isnative:
            return None                     # a big-endian host: the reference handles the swap
        gain = 1.0
        if normalise and len(samples):
            gain = core.level_gain(samples, max(1, int(sample_rate) // _LEVEL_FRAMES_PER_SECOND),
                                   _LEVEL_FLOOR_QUANTILE, _LEVEL_MARGIN_DB, _LEVEL_MIN_FLOOR_ENERGY,
                                   10.0 ** (target_level_dbov() / 20.0), _LEVEL_PEAK_HEADROOM)
        ints, _held = core.to_pcm16(samples, gain)
        return ints.tobytes()
    except Exception:  # noqa: BLE001 -- the reference arithmetic still answers
        logger.warning("[VoiceLoop] the DSP core could not convert a sample; converting in Python", exc_info=True)
        return None


def pcm_f32le_to_wav16(binary: bytes, sample_rate: int = 16000, *, normalise: bool = False,
                       start: int = 0) -> bytes:
    """Float32 little-endian mono PCM → 16-bit PCM WAV bytes (in memory),
    optionally from sample *start* and level-normalised (``active_level_gain``)."""
    ints = _native_pcm16(binary, sample_rate, normalise=normalise, start=start)
    if ints is None:
        floats = floats_of(binary)[max(0, start):]
        n = len(floats)
        g = active_level_gain(floats, sample_rate) if normalise and n else 1.0
        ints = struct.pack(f"<{n}h", *(int(max(-1.0, min(1.0, x * g)) * 32767.0) for x in floats))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(sample_rate))
        w.writeframes(ints)
    return buf.getvalue()


def biometric_audio(payload: Dict[str, Any], binary: bytes, cutoff: float) -> Tuple[Optional[bytes], Optional[float], str]:
    """The audio a turn's voiceprint is scored on: (WAV, contamination, basis).

    A sample under the echo cut-off is used whole. One over it -- the user
    spoke while Daniel played, which every barge-in does -- is scored on the
    part AFTER Daniel stopped and his echo died away (``clean_from_sample``,
    from the daemon, which knows when he stopped) when that part is at least
    as long as the verifier needs (:func:`verifier_min_s`). Otherwise it stays
    contaminated, and the gate asks again. The bar is the same either way;
    only which audio is honest to score changes. Level-normalised before
    quantisation (:func:`active_level_gain`)."""
    rate = int(payload.get("sample_rate") or 16000)
    c = payload.get("contamination") or {}
    frac = c.get("coherent_fraction")
    frac = float(frac) if isinstance(frac, (int, float)) else None
    basis = str(c.get("basis") or "")
    if not binary:
        return None, frac, basis
    if frac is not None and frac >= cutoff:
        start = int(payload.get("clean_from_sample") or 0)
        remaining = len(binary) // 4 - start
        if start > 0 and remaining / float(rate) >= verifier_min_s():
            return pcm_f32le_to_wav16(binary, rate, normalise=True, start=start), 0.0, "clean_tail"
        return pcm_f32le_to_wav16(binary, rate, normalise=True), frac, basis
    return pcm_f32le_to_wav16(binary, rate, normalise=True), frac, basis


def voiced_spans(payload: Dict[str, Any], samples: int, basis: str) -> Optional[Tuple[Tuple[int, int], ...]]:
    """The daemon's voiced spans of a sample of *samples* floats
    (``voiced_spans``) as ranges of the WAV :func:`biometric_audio` made of
    it: shifted when that is the clean tail, clipped to its length. None when
    the daemon did not say, or said something that is not a list of ranges.
    NEVER raises."""
    try:
        # Anything but a list of [start, end] integer pairs -- absent, malformed --
        # is "not said": iterating it raises, or a member fails the check below.
        spans = payload.get("voiced_spans")
        shift = int(payload.get("clean_from_sample") or 0) if basis == "clean_tail" else 0
        count = samples - shift
        out = []
        for sp in spans:
            if not (isinstance(sp, (list, tuple)) and len(sp) == 2
                    and all(isinstance(v, int) and not isinstance(v, bool) for v in sp)):
                return None
            a, b = max(0, sp[0] - shift), min(count, sp[1] - shift)
            if b > a:
                out.append((a, b))
        return tuple(out)
    except Exception:  # noqa: BLE001 -- unsaid, not "no voice"
        return None


def _clock_said(clock: Any) -> str:
    """How one tap's audio reached the daemon (``DeliveryClock``), in few words."""
    c = clock if isinstance(clock, dict) else {}
    return (f"waited {_num(c.get('age_ms'))} ms (most {_num(c.get('oldest_ms'))}), {c.get('queued_frames')} frames queued, "
            f"{c.get('missing_frames')} missing of {c.get('deliveries')} deliveries")


def _log_tap_alignment(payload: Dict[str, Any]) -> None:
    """One turn's look at how far the raw feed is behind (numbers only), with
    how each feed's audio reached the daemon: where a delay builds up is read
    from these lines. NEVER raises."""
    try:
        logger.info("[VoiceLoop] raw feed is %s ms behind (started at %s) on %s: this turn moved it %s ms at PSR %s; "
                    "raw %s; processed %s", _num(payload.get("alignment_ms")), _num(payload.get("baseline_ms")),
                    payload.get("route") or "-", _num(payload.get("residual_ms")), _num(payload.get("psr")),
                    _clock_said(payload.get("raw")), _clock_said(payload.get("processed")))
    except Exception:  # noqa: BLE001 -- a report, never a fault
        logger.debug("[VoiceLoop] tap alignment report not read", exc_info=True)


#: What a ``raw_feed`` report may carry, in the order it is said.
_RAW_FEED_NUMBERS = ("lag_ms", "baseline_ms", "limit_ms", "before_ms", "silent_ms", "retry_in_ms", "engines_released",
                     "microphone_still_open", "away_ms")


def _log_raw_feed(payload: Dict[str, Any]) -> None:
    """The raw feed is being restarted, must wait for that, or is given up on
    for now (``degraded``). NEVER raises."""
    try:
        seen = ", ".join(f"{key} {_num(payload.get(key))}" for key in _RAW_FEED_NUMBERS if payload.get(key) is not None)
        level = logging.INFO if payload.get("state") == "cleared" else logging.WARNING
        logger.log(level, "[VoiceLoop] raw feed %s (%s): %s", payload.get("state"), payload.get("reason"), seen or "-")
    except Exception:  # noqa: BLE001 -- a report, never a fault
        logger.debug("[VoiceLoop] raw feed report not read", exc_info=True)


def _noted(event: Dict[str, Any]) -> str:
    """One thing that happened before a step of the raw feed's delay."""
    numbers = "".join(f" {key}={_num(event[key])}" for key in ("raw_ms", "processed_ms") if event.get(key) is not None)
    detail = f" {event['detail']}" if event.get("detail") else ""
    return f"{event.get('kind')}{detail}{numbers} {_num(event.get('ago_ms'))} ms before"


def _log_raw_step(payload: Dict[str, Any]) -> None:
    """The raw feed's delay moved between two turns, and what was noted
    meanwhile: what its cause is read from (numbers only). NEVER raises."""
    try:
        logger.warning("[VoiceLoop] raw feed moved from %s to %s ms within %s ms: %s", _num(payload.get("from_ms")),
                       _num(payload.get("to_ms")), _num(payload.get("since_ms")),
                       "; ".join(map(_noted, payload.get("events") or ())) or "nothing was noted")
    except Exception:  # noqa: BLE001 -- a report, never a fault
        logger.debug("[VoiceLoop] raw feed step not read", exc_info=True)


def _log_echo_arrival(payload: Dict[str, Any]) -> None:
    """How long after JARVIS's voice was played each feed heard it: the feed
    whose figure moves with a step is the one that slipped. NEVER raises."""
    try:
        logger.info("[VoiceLoop] JARVIS's voice reached the raw feed after %s ms (PSR %s), the processed feed after %s ms "
                    "(PSR %s)", *(_num(payload.get(key)) for key in ("raw_ms", "raw_psr", "processed_ms", "processed_psr")))
    except Exception:  # noqa: BLE001 -- a report, never a fault
        logger.debug("[VoiceLoop] echo arrival not read", exc_info=True)


#: Events that are said in the log and change nothing here.
def _log_raw_tap_restarted(payload: Dict[str, Any]) -> None:
    """A raw tap that had stopped delivers again."""
    logger.info("[VoiceLoop] raw tap restarted on %s at %s Hz: voice samples resume",
                payload.get("input_device"), payload.get("raw_rate"))


_ONLY_LOGGED = {"tap_alignment": _log_tap_alignment, "raw_feed": _log_raw_feed, "raw_feed_step": _log_raw_step,
                "echo_arrival": _log_echo_arrival, "raw_tap_restarted": _log_raw_tap_restarted}


def memory_state() -> str:
    """The host's memory state as the thrash detector last judged it (state and
    smoothed page-in rate), for an audio fault's log line; "unknown" before
    the detector runs. NEVER raises."""
    try:
        from backend.core.memory_quantizer import get_memory_quantizer_instance

        q = get_memory_quantizer_instance()
        if q is None:
            return "unknown"
        return f"{q.thrash_state} (page-ins {q.pagein_rate_ema:.0f}/s)"
    except Exception:  # noqa: BLE001
        return "unknown"


@dataclass
class _Sample:
    wav: Optional[bytes]
    contamination: Optional[float]
    basis: str
    at: float = field(default_factory=time.monotonic)
    #: Why the daemon could not produce the turn's audio (``voice_sample_missing``).
    missing: str = ""
    #: The raw tap's own samples (float32 LE) and rate, before level
    #: normalisation: what the signal measures read (``pad_features``).
    #: None for a sample relayed from a Body, which sends only the WAV.
    raw: Optional[Tuple[bytes, int]] = None
    #: Where in ``wav`` the speaker was speaking (:func:`voiced_spans`).
    voiced: Optional[Tuple[Tuple[int, int], ...]] = None
    #: The sample's speech against the room when it was cut (``acoustics``).
    acoustics: Dict[str, Any] = field(default_factory=dict)


@dataclass
class _Spoken:
    key: str
    text: str
    #: Its voice began (the daemon's ``speech_started``).
    started: bool = False
    #: Said to its end.
    finished: bool = False
    #: Its voice is over: said to its end, or cut (stopped, dropped, never played).
    ended: bool = False
    #: The voice never played it to its end for a reason of its own (no audio
    #: device, a stale line, the backend detached) -- nobody talked over it.
    dropped: bool = False
    #: The voice itself went away while it was still to end.
    lost: bool = False


class HeardTracker:
    """Which sentences of each command were heard whole, so a barge-in's
    heard text (one sentence's prefix) becomes the WHOLE heard reply -- and
    whether a command's voice is over, so its kept reply can be settled as
    what was heard."""

    def __init__(self, limit: int = 64) -> None:
        self._by_cmd: Dict[str, List[_Spoken]] = {}
        self._cmd_of: Dict[str, str] = {}
        self._limit = limit

    def sent(self, command_id: str, key: str, text: str) -> Dict[str, str]:
        """Note a line handed to the voice. Returns the commands this pushed
        out of the record (the oldest, past the limit) whose lines had not
        all ended, each with what WAS heard of it: nothing more can be told
        of their voice."""
        self._by_cmd.setdefault(command_id, []).append(_Spoken(key, text))
        self._cmd_of[key] = command_id
        pushed_out: Dict[str, str] = {}
        while len(self._by_cmd) > self._limit:
            old = next(iter(self._by_cmd))
            if self.pending(old):
                pushed_out[old] = self.said(old)
            for s in self._by_cmd.pop(old):
                self._cmd_of.pop(s.key, None)
        return pushed_out

    def _line(self, key: str) -> Optional[_Spoken]:
        return next((s for s in self._by_cmd.get(self._cmd_of.get(key) or "", ()) if s.key == key), None)

    def started(self, key: str) -> None:
        """Line *key*'s voice began."""
        line = self._line(key)
        if line is not None:
            line.started = True

    def finished(self, key: str) -> None:
        line = self._line(key)
        if line is not None:
            line.started = line.finished = line.ended = True

    def cut(self, key: str) -> None:
        """Line *key* ended without being said to its end (stopped, dropped,
        or never played)."""
        line = self._line(key)
        if line is not None:
            line.ended = True

    def drop(self, key: str) -> None:
        """Line *key* was not played to its end, and not because anyone
        talked over it: the voice dropped it."""
        line = self._line(key)
        if line is not None:
            line.ended = line.dropped = True

    def how_ended(self, command_id: str) -> str:
        """How the lines of *command_id* ended (``voice_surface.SAID_*``);
        asked once none is still to end."""
        from backend.core import voice_surface as vs
        lines = self._by_cmd.get(command_id, ())
        if all(s.finished for s in lines):
            return vs.SAID_WHOLE
        if any(s.lost for s in lines):
            return vs.SAID_LOST
        if any(s.dropped for s in lines):
            return vs.SAID_DROPPED
        return vs.SAID_CUT

    def cut_all(self, command_id: str) -> None:
        """Nothing more of *command_id* will be said (a barge-in: the voice
        dropped the rest)."""
        for line in self._by_cmd.get(command_id, ()):
            line.ended = True

    def lost(self) -> List[str]:
        """The voice is gone: every line still to end is cut. The commands
        that had one."""
        hit = [cmd for cmd in self._by_cmd if self.pending(cmd)]
        for cmd in hit:
            for line in self._by_cmd.get(cmd, ()):
                if not line.ended:
                    line.ended = line.lost = True
        return hit

    def pending(self, command_id: str) -> bool:
        """Is a line of *command_id* still to end?"""
        return any(not s.ended for s in self._by_cmd.get(command_id, ()))

    def answer_heard(self, command_id: str, *, acknowledged: bool) -> bool:
        """Has any of *command_id*'s answer begun to be heard? With
        *acknowledged*, its first line was the turn's acknowledgement
        (``progress_feedback``: claimed only before any line of the turn was
        sent, so it is the first) and is not the answer."""
        lines = self._by_cmd.get(command_id, [])
        return any(s.started for s in lines[1 if acknowledged else 0:])

    def unstarted(self, command_id: str) -> List[str]:
        """Keys of *command_id*'s lines handed to the voice that have neither
        begun nor ended: queued, waiting for the floor or their render."""
        return [s.key for s in self._by_cmd.get(command_id, ()) if not s.started and not s.ended]

    def whole(self, command_id: str) -> bool:
        """Was every line of *command_id* said to its end? (A command that
        handed the voice nothing was cut short of nothing.)"""
        return all(s.finished for s in self._by_cmd.get(command_id, ()))

    def said(self, command_id: str) -> str:
        """Everything of *command_id* that was said to its end."""
        return " ".join(" ".join(s.text for s in self._by_cmd.get(command_id, ()) if s.finished).split())

    def command_of(self, key: str) -> Optional[str]:
        return self._cmd_of.get(key) or (key.split("#", 1)[0] if "#" in key else None)

    def heard(self, key: str, partial: str) -> Tuple[Optional[str], str]:
        """(command id, everything heard of its reply up to *partial* of sentence *key*)."""
        cmd = self.command_of(key)
        parts: List[str] = []
        for s in self._by_cmd.get(cmd or "", ()):
            if s.key == key:
                break
            if s.finished:
                parts.append(s.text)
        parts.append(partial)
        return cmd, " ".join(" ".join(p for p in parts if p).split())

    def unheard(self, key: str, partial: str) -> Tuple[str, str]:
        """What command *key* belongs to had handed to the voice and the user
        did NOT hear, when sentence *key* was cut after *partial*:
        ``(unsaid, resay)`` -- the rest of that sentence and every line queued
        behind it; and the same from the START of that sentence (a speaker
        going on takes a line up at its beginning, not mid-word). The cut is
        placed by whole words; a *partial* that is not the sentence's own
        beginning (the voice said it otherwise) leaves the whole sentence
        unsaid rather than guess where it stopped."""
        cmd = self.command_of(key)
        lines = self._by_cmd.get(cmd or "", [])
        at = next((i for i, s in enumerate(lines) if s.key == key), None)
        if at is None:
            return "", ""
        line, heard = lines[at].text.split(), str(partial or "").split()
        rest = line[len(heard):] if line[:len(heard)] == heard else line
        after = [s.text for s in lines[at + 1:] if not s.finished]
        join = lambda parts: " ".join(" ".join(p for p in parts if p).split())  # noqa: E731
        return join([" ".join(rest)] + after), join([lines[at].text] + after) if (rest or after) else ""


def _voice_changed() -> None:
    """The daemon's voice changed state: the checklist's voice line looks again now (``voice_readiness``)."""
    try:
        from backend.core import voice_readiness
        voice_readiness.voice_changed()
    except Exception:  # noqa: BLE001 -- the voice loop never depends on who follows it
        pass


class VoiceLoop:
    """Daemon events in, commands and spoken lines out."""

    #: The input device as the daemon reports it (name, UID, transport).
    input_device: Any = None
    #: Answers the daemon's ``audio_restart_ask`` (``install``); None: it is not answered, and does not restart.
    restart_reply: Any = None

    def __init__(self, *, speak: Speak, processor: Any = None,
                 cutoff: Optional[Callable[[], Any]] = None,
                 matcher: Optional[Callable[[Optional[bytes]], Awaitable[Any]]] = None) -> None:
        from backend.core.ouroboros.governance.link_transport import RttEstimator
        self._speak = speak
        self._processor = processor
        self._cutoff_fn = cutoff
        self._matcher = matcher
        self.device = ""
        self.heard = HeardTracker()
        #: Set, then replaced, each time a line's voice ends (:meth:`said`).
        self._line_ended: Optional[asyncio.Event] = None
        self._samples: Dict[str, _Sample] = {}
        #: Who is speaking, asked as soon as an utterance's sample arrived
        #: (:meth:`_begin_early_check`); its turn takes it (:meth:`_on_turn`).
        self._early_checks: Dict[str, Any] = {}
        self._raw_seen = False
        self._verdicts: Dict[str, "asyncio.Future[Any]"] = {}
        self.match_latency = RttEstimator()
        self.turns: List[Dict[str, Any]] = []      # bounded record, for status and tests
        self._tasks: set = set()
        #: Commands this loop is running; while any runs (or speaks), the
        #: conversation is under way and a turn needs no name.
        self._running: set = set()
        #: Turns that have ended and are still being judged (:meth:`restart_blocked`).
        self._judging: set = set()
        #: Commands whose voice has not yet been reported as over: how a
        #: reply ended (said, cut, lost) is told once, when the command has
        #: returned and every line it handed over has ended.
        self._voice_open: set = set()
        #: Of those, the ones a barge-in already reported (with the words heard).
        self._barged: set = set()
        #: Of those, the ones pushed out of the heard record before their
        #: lines ended, with what was heard of each.
        self._voice_lost: Dict[str, str] = {}
        #: Monotonic time until which a reply may follow without a name.
        self._followup_until = 0.0
        self.aec: Dict[str, Any] = {}
        #: Re-sends the daemon its configuration (set by ``install``).
        self.reconfigure: Optional[Callable[[], Awaitable[Any]]] = None
        #: The recogniser's context registry (``backend.voice.asr_context``; set by ``install``).
        self.asr_context: Any = None
        #: The input's acoustic profile and the bias weight in force, from the
        #: daemon's status (``asr_context``): what wake evidence is filed under.
        self.asr_profile: Optional[str] = None
        self.asr_weight: Optional[float] = None
        #: The turn-completeness lexicon's sync (``backend.voice.turn_lexicon``; set by ``install``).
        self.turn_lexicon: Any = None
        self._aec_sent: Optional[Dict[str, str]] = None
        #: Answers a pending barge-in (barge_id, "stop" | "resume", what the
        #: match heard: ``mac_audio_link.BARGE_SPEAKERS``); set by ``install``.
        self.barge_verdict: Optional[Callable[[str, str, str], Awaitable[Any]]] = None
        #: The daemon's double-talk decisions: counts and the most recent.
        self.doubletalk: Dict[str, Any] = {"counts": {}, "recent": []}
        #: Changes of the canceller's state (mode / armed / basis / seed), most recent last.
        self.aec_changes: List[Dict[str, Any]] = []
        #: The command each recent turn started (utterance id -> command id),
        #: so a continuation can supersede its fragment.
        self._command_of: Dict[str, str] = {}
        #: utterance id -> the words its command was given (what a
        #: continuation is compared with: one that adds nothing supersedes nothing).
        self._words_of: Dict[str, str] = {}
        self.continuations = 0
        #: Earlier turns a newer one took over before their answer was heard.
        self.overtaken = 0
        self._superseded: Dict[str, str] = {}
        #: Status lines handed to the voice: key -> its command (``turn_epoch``).
        self._status_keys: Dict[str, str] = {}
        #: command id -> its turn's feedback ladder (what it acknowledged,
        #: whether it has dispatched work), while it runs.
        self._feedback_of: Dict[str, Any] = {}
        #: Stops one line of JARVIS's voice by its key, with a reason (the
        #: daemon's ``stop``; set by ``install``).
        self.stop_line: Optional[Callable[[str, str], Awaitable[Any]]] = None
        #: Verdicts sent on held (pending) candidates.
        self.pending_verdicts: Dict[str, int] = {"stop": 0, "resume": 0, "unsent": 0}
        #: Utterances the daemon has opened and not ended (id -> when): the
        #: user is speaking right now.
        self._hearing: Dict[str, float] = {}
        #: Lines JARVIS's voice is playing now (speech_started, not yet
        #: finished / stopped / dropped): a conversation is under way while
        #: it speaks, whether or not its command has returned.
        self._speaking: set = set()
        #: The microphone the learning state was last said for (its key).
        self._learning_reminded = ""
        #: What the daemon said about each open utterance's onset (its
        #: decision delay, its pre-roll), for the turn's trace.
        self._onsets: Dict[str, Dict[str, Any]] = {}
        #: The daemon's reversible pauses: how many, and how each ended.
        self.soft_pauses: Dict[str, Any] = {"paused": 0, "resumed": {}}
        #: The processed tap's audio of each recent turn (utterance id -> (WAV, at)).
        self._processed: Dict[str, Tuple[bytes, float]] = {}
        #: utterance id -> the command its onset stopped (a barge-in).
        self._interrupted_by: Dict[str, str] = {}
        #: utterance id -> its words so far (``transcript_partial``).
        self._partials: Dict[str, str] = {}
        #: The last line handed to JARVIS's voice (did it ask something?).
        self._last_line = ""
        #: Turns that were only an acknowledgement, by what was done about them.
        self.acknowledgements: Dict[str, int] = {}
        #: When JARVIS's voice last ended (monotonic): a question still open
        #: then is that old (``voice.addressee``). None once a turn was let
        #: through after it -- the question was answered, or moved past.
        self._question_since: Optional[float] = None
        #: How turns without JARVIS's name were judged, by verdict path:
        #: counts only, never a word (``voice.addressee``).
        self.addressee_counts: Dict[str, int] = {}

    def extra_config(self) -> Dict[str, str]:
        """Settings the daemon takes from this loop: the microphone's no-echo
        cut-off and the calibration's echo-only processed residual for its
        device (``echo_calibration.daemon_settings``)."""
        from backend.audio.echo_calibration import daemon_settings
        return daemon_settings(self.cutoff())

    async def _sync_aec_threshold(self) -> None:
        v = self.extra_config()
        if self.reconfigure is not None and v != self._aec_sent:
            self._aec_sent = v
            await self.reconfigure()

    # -- configuration --------------------------------------------------

    def cutoff(self) -> Any:
        if self._cutoff_fn is not None:
            return self._cutoff_fn()
        from backend.audio.echo_calibration import cutoff
        return cutoff(self.device)

    def verdict_wait_s(self) -> float:
        srtt = self.match_latency.srtt
        if srtt is None:
            return min(verdict_wait_cap_s(), verdict_wait_floor_s())
        return min(verdict_wait_cap_s(), max(verdict_wait_floor_s(),
                                             srtt + 4.0 * self.match_latency._rttvar))

    def status(self) -> Dict[str, Any]:
        c = self.cutoff()
        return {"echo": c.as_status(), "voice_health": dict(self.voice_health),
                "aec": self.aec, "aec_changes": list(self.aec_changes),
                "doubletalk": {"counts": dict(self.doubletalk["counts"]), "recent": list(self.doubletalk["recent"]),
                               "pending_verdicts": dict(self.pending_verdicts)},
                "verdict_wait_ms": round(self.verdict_wait_s() * 1000, 1),
                "match_latency": self.match_latency.snapshot(), "turns": len(self.turns),
                "continuations": self.continuations, "overtaken": self.overtaken,
                "acknowledgements": dict(self.acknowledgements),
                "soft_pauses": {"paused": self.soft_pauses["paused"], "resumed": dict(self.soft_pauses["resumed"])},
                "tap_shadow": _tap_shadow_status(), "model_pin": _model_pin_status(),
                "engaged": self.engaged(), "wake_required": wake_required(), "dsp": _dsp_status()}

    # -- the voice of a command -----------------------------------------

    def sink_for(self, command_id: str) -> Callable[[str, str], Awaitable[bool]]:
        """``command_identity.VoiceSink`` for *command_id*: each line is one
        ``speak`` of its own key, so the heard text can be stitched back."""
        counter = {"n": 0}

        async def sink(text: str, source: str = "") -> bool:
            if not str(text or "").strip():
                return False
            counter["n"] += 1
            key = f"{command_id}#{counter['n']}"
            from backend.core import turn_epoch
            if turn_epoch.is_status(source):
                # How the command is going: withdrawn, if it has not begun,
                # when a newer turn is let through (_begin_epoch).
                self._status_keys[key] = command_id
                while len(self._status_keys) > 256:
                    del self._status_keys[next(iter(self._status_keys))]
            for old, heard in self.heard.sent(command_id, key, text).items():
                if old in self._voice_open:
                    self._voice_lost[old] = heard
                    self._report_voice_end(old)
            self._last_line = str(text)
            from backend.core import turn_trace
            turn_trace.line_sent(command_id)
            taken = await self._speak(key, text)
            if not taken:
                self.heard.cut(key)                    # never played: it cannot be said to its end
                turn_trace.line_not_taken(command_id)  # ...and the turn does not wait for it to
            return taken
        return sink

    def _report_voice_end(self, command_id: str) -> None:
        """Say how *command_id*'s reply ended -- once, when it can be said:
        the command has returned and every line it handed to the voice has
        ended. Said to its end (``note_said``), or cut after what was heard
        (``note_heard``; a barge-in has already said so itself). Whoever
        keeps the exchange settles it on this word
        (``command_cancel.on_voice_end``)."""
        if command_id not in self._voice_open or command_id in self._running:
            return
        lost = self._voice_lost.pop(command_id, None)
        if lost is None and self.heard.pending(command_id):
            return
        self._voice_open.discard(command_id)
        self._feedback_of.pop(command_id, None)
        if command_id in self._barged:
            self._barged.discard(command_id)
            return
        from backend.core.command_cancel import REASON_VOICE_LOST, note_heard, note_said
        if lost is None and self.heard.whole(command_id):
            note_said(command_id)
            return
        heard = lost if lost is not None else self.heard.said(command_id)
        note_heard(command_id, heard, source=SOURCE, reason=REASON_VOICE_LOST)
        logger.info("[VoiceLoop] the voice of %s ended before its reply did; heard %d chars", command_id, len(heard))

    # -- events -----------------------------------------------------------

    async def handle(self, kind: str, payload: Dict[str, Any], binary: bytes = b"") -> None:
        """One daemon event (type, JSON payload, binary payload)."""
        if kind == "status":
            await self._on_status(payload)
        elif kind == "speech_start":
            # When the user BEGAN: the daemon reports the onset after deciding
            # it (onset_delay_ms); its pre-roll is audio kept from before it.
            uid = str(payload.get("utterance_id") or "")
            onset_delay_ms = _num_or_none(payload.get("onset_delay_ms"))
            self._hearing[uid] = time.monotonic() - (onset_delay_ms or 0.0) / 1000.0
            self._onsets[uid] = {"onset_delay_ms": onset_delay_ms,
                                 "preroll_ms": _num_or_none(payload.get("preroll_ms"))}
            while len(self._onsets) > 64:
                del self._onsets[next(iter(self._onsets))]
            self._activity(voice_activity.HEARING)
        elif kind == "transcript_partial":
            # The words so far, as the recogniser has them: what a display
            # shows while the user is still speaking -- and what a held onset
            # is read by (:meth:`_only_acknowledges`).
            if payload.get("utterance_id"):
                self._partials[str(payload["utterance_id"])] = str(payload.get("text") or "")
                self._begin_early_check(str(payload["utterance_id"]))   # the words may now name JARVIS
            while len(self._partials) > 64:
                del self._partials[next(iter(self._partials))]
            self._activity(voice_activity.HEARING, str(payload.get("text") or ""))
        elif kind == "link_down":
            self._hearing.clear()                  # the daemon is gone: nobody is being heard
            self._speaking.clear()                 # ...and nothing it was playing plays on
            for cmd in self.heard.lost():          # ...nor will it say how those lines ended
                self._report_voice_end(cmd)
            self._lines_changed()
            self._activity(voice_activity.IDLE)
        elif kind == "soft_pause":
            self._on_soft_pause(payload)
        elif kind == "soft_resume":
            self._on_soft_resume(payload)
        elif kind == "voice_sample_processed":
            self._on_processed_sample(payload, binary)
        elif kind == "doubletalk":
            self._on_doubletalk(payload)
        elif kind == "voice_sample":
            self._on_sample(payload, binary)
        elif kind == "voice_sample_missing":
            self._on_sample_missing(payload)
        elif kind == "capture_gap":
            logger.warning("[VoiceLoop] capture gap: the daemon lost %s frames", payload.get("lost_frames"))
        elif kind in ("tap_alignment", "raw_feed", "raw_feed_step", "echo_arrival", "raw_tap_restarted"):
            _ONLY_LOGGED[kind](payload)
        elif kind == "audio_restart_ask":
            await self._answer_restart(str(payload.get("ask_id") or ""))
        elif kind == "raw_tap_stalled":
            # The daemon's differential watchdog: the raw tap (voice samples)
            # stopped while the processed tap went on; it is warm-restarting it.
            logger.warning("[VoiceLoop] raw tap stalled: silent %s ms past a %s ms tolerance (trails %s ms); "
                           "the daemon is restarting it", payload.get("silent_ms"), payload.get("allowance_ms"),
                           payload.get("trails_ms"))
        elif kind == "raw_tap_restart_failed":
            logger.warning("[VoiceLoop] raw tap restart %s failed (%s); retrying in %.0f ms",
                           payload.get("attempt"), payload.get("error"), float(payload.get("retry_in_ms") or 0))
        elif kind == "barge_in_candidate":
            self._spawn(self._on_candidate(payload, binary))
        elif kind == "barge_in":
            self._on_barge_in(payload)
        elif kind == "speech_started":
            from backend.core import turn_trace
            turn_trace.line_started(str(payload.get("request_id") or ""))
            self.heard.started(str(payload.get("request_id") or ""))
            self._speaking.add(str(payload.get("request_id") or ""))
            self._activity(voice_activity.SPEAKING)
        elif kind in ("speech_stopped", "speech_dropped"):
            from backend.core import turn_trace
            turn_trace.line_finished(str(payload.get("request_id") or ""))
            # Stopped (a barge-in) or dropped, JARVIS's voice has ended: a reply
            # may follow from now, as after a line said to its end. Which of
            # the two is kept: a line the voice dropped was never heard.
            if kind == "speech_dropped":
                logger.warning("[VoiceLoop] the voice dropped line %s (%s): it was not said",
                               payload.get("request_id"), payload.get("reason") or "no reason given")
                self.heard.drop(str(payload.get("request_id") or ""))
            else:
                self.heard.cut(str(payload.get("request_id") or ""))
            self._voice_ended(str(payload.get("request_id") or ""))
            self._activity_settled()
        elif kind in ("speech_finished",):
            from backend.audio.mac_audio_link import playback_quality
            from backend.core import turn_trace
            played = playback_quality(payload)
            turn_trace.line_finished(str(payload.get("request_id") or ""), **played)
            self.heard.finished(str(payload.get("request_id") or ""))
            self._voice_ended(str(payload.get("request_id") or ""))
            self._activity_settled()
            if played.get("gaps"):
                logger.warning("[VoiceLoop] JARVIS's voice had %d playback gap(s), %.0f ms of silence in %.0f ms "
                               "of speech: %.0f ms the renders waited to be scheduled, %.0f ms they were rendered "
                               "late (longest wait %.0f ms); memory %s",
                               played["gaps"], played.get("gap_ms", 0.0), played.get("played_ms", 0.0),
                               played.get("gap_queued_ms", 0.0), played.get("gap_render_ms", 0.0),
                               played.get("queue_wait_max_ms", 0.0), memory_state())
        elif kind in ("cue_played", "cue_dropped"):
            # The "heard" pulse of a turn (``progress_feedback``, stage 0): what
            # became of it, written into that turn's trace. Not a line -- it
            # starts and ends no speech, and nothing waits for it.
            from backend.core import progress_feedback, turn_trace
            cue_of = str(payload.get("request_id") or "")
            played = kind == "cue_played"
            turn_trace.feedback(stage=progress_feedback.HEARD, said=played,
                                why="" if played else str(payload.get("reason") or "dropped"),
                                turn_id=cue_of[len(progress_feedback.CUE_PREFIX):]
                                if cue_of.startswith(progress_feedback.CUE_PREFIX) else cue_of)
            logger.debug("[VoiceLoop] cue %s %s", cue_of, "played" if played else f"dropped ({payload.get('reason')})")
        elif kind == "speech_waiting":
            # A line of JARVIS's waits: the user holds the floor (they are
            # speaking, or their words so far are not a finished turn). It
            # starts when they are done -- JARVIS never starts over them.
            logger.info("[VoiceLoop] %s waits for the user to finish (%s)", payload.get("request_id"),
                        payload.get("reason") or "user_holds_floor")
        elif kind == "audio_overload":
            logger.warning("[VoiceLoop] Core Audio missed real-time deadlines (%s in %s ms; %s since start) on %s / "
                           "%s%s; memory %s", payload.get("since_last"), payload.get("window_ms"),
                           payload.get("total"), payload.get("input_device"), payload.get("output_device"),
                           " while JARVIS was speaking" if payload.get("while_speaking") else "", memory_state())
        elif kind == "turn_end":
            self._on_turn_end(payload)

    # -- what a display shows of all this (backend.core.voice_activity) ------

    @staticmethod
    def _activity(state: str, text: str = "") -> None:
        voice_activity.note(state, text)

    def _activity_settled(self) -> None:
        """Nobody is speaking: JARVIS is working on a command, or idle."""
        voice_activity.note(voice_activity.THINKING if self._running else voice_activity.IDLE)

    def _spawn(self, coro: Awaitable[Any]) -> None:
        t = asyncio.ensure_future(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    def _prune(self) -> None:
        now = time.monotonic()
        # A sample arrives as soon as its window is captured -- its utterance
        # may still be going on: it waits for its turn as long as the user is
        # heard, and the TTL counts after that.
        for k in [k for k, s in self._samples.items() if k not in self._hearing and now - s.at > sample_ttl_s()]:
            del self._samples[k]
            self._early_checks.pop(k, None)
        for k in [k for k, f in self._verdicts.items() if f.done() and len(self._verdicts) > 64]:
            del self._verdicts[k]
        for k in [k for k, (_, at) in self._processed.items() if now - at > sample_ttl_s()]:
            del self._processed[k]

    def _on_sample(self, payload: Dict[str, Any], binary: bytes) -> None:
        self._prune()
        raw: Optional[Tuple[bytes, int]] = None
        voiced: Optional[Tuple[Tuple[int, int], ...]] = None
        acoustics: Dict[str, Any] = {}
        if binary:
            wav, frac, basis = biometric_audio(payload, binary, float(self.cutoff().value))
            raw = (binary, int(payload.get("sample_rate") or 16000))
            if wav is not None:
                from backend.voice import recognition as _recognition
                voiced = voiced_spans(payload, len(binary) // 4, basis)
                acoustics = _recognition.acoustic_metrics(payload)
        else:
            # Relayed from a Body: it already chose (and normalised) the audio.
            c = payload.get("contamination") or {}
            f = c.get("coherent_fraction")
            frac = float(f) if isinstance(f, (int, float)) else None
            basis = str(c.get("basis") or "")
            wav = payload["wav"] if isinstance(payload.get("wav"), bytes) else None
            if payload.get("clean_tail"):
                frac, basis = 0.0, "clean_tail"
        uid = str(payload.get("utterance_id") or "")
        self._samples[uid] = _Sample(wav=wav, contamination=frac, basis=basis, raw=raw, voiced=voiced,
                                     acoustics=acoustics)
        self._begin_early_check(uid)

    def _drop_sample(self, uid: str) -> None:
        """A turn that will not run: its sample goes, and any speaker check
        begun on it early is stopped (nobody will ask it)."""
        self._samples.pop(uid, None)
        early = self._early_checks.pop(uid, None)
        if early is not None:
            early.cancel()

    def _begin_early_check(self, uid: str) -> None:
        """Who is speaking, asked as soon as the utterance's voice sample is
        here -- while they may still be speaking -- when the turn is likely
        JARVIS's: a conversation is under way, no name is needed, or the
        words so far name an assistant (asked again as the words come). The
        turn takes this check; speech in the room nobody addressed is not
        identified for nothing. NEVER raises."""
        try:
            sample = self._samples.get(uid)
            if not uid or sample is None or sample.wav is None or uid in self._early_checks:
                return
            if wake_required() and not self.engaged() and addressed_agent(self._partials.get(uid, "")) is None:
                return
            from backend.core import voice_gate
            self._early_checks[uid] = voice_gate.SpeakerCheck.begin(self._utterance_of(sample))
            while len(self._early_checks) > 64:
                self._early_checks.pop(next(iter(self._early_checks))).cancel()
        except Exception:  # noqa: BLE001 -- not begun early: the turn begins it
            logger.debug("[VoiceLoop] speaker check not begun early", exc_info=True)

    def _on_processed_sample(self, payload: Dict[str, Any], binary: bytes) -> None:
        """The turn as the echo-cancelled tap heard it: kept (memory only)
        until its turn, where it may teach the tap shadow."""
        self._prune()
        if not binary:
            return
        wav = pcm_f32le_to_wav16(binary, int(payload.get("sample_rate") or 16000), normalise=True)
        self._processed[str(payload.get("utterance_id") or "")] = (wav, time.monotonic())

    def _on_soft_pause(self, payload: Dict[str, Any]) -> None:
        d = payload.get("doubletalk") or {}
        if payload.get("paused"):
            self.soft_pauses["paused"] += 1
        logger.info("[VoiceLoop] edge over JARVIS: %s in %s ms%s (edge %s > %s dB; long window: %s/%s)",
                    "paused" if payload.get("paused") else "not paused (he had finished)",
                    _num(payload.get("pause_latency_ms")),
                    "; the voice " + _ramp_said(payload.get("pause_fade_ms"), "faded out", "was cut")
                    if payload.get("paused") else "",
                    _num(d.get("edge_db")), _num(d.get("edge_above_db")), d.get("verdict"), d.get("reason"))

    def _on_soft_resume(self, payload: Dict[str, Any]) -> None:
        reason = str(payload.get("reason") or "unknown")
        resumed = self.soft_pauses["resumed"]
        resumed[reason] = resumed.get(reason, 0) + 1
        logger.info("[VoiceLoop] JARVIS resumed after %s ms paused: %s%s", _num(payload.get("paused_ms")), reason,
                    "; the voice " + _ramp_said(payload.get("resume_fade_ms"), "faded in", "came back at once")
                    if payload.get("resumed") else " (he was not paused any more)")

    def _on_sample_missing(self, payload: Dict[str, Any]) -> None:
        """The daemon ended a turn without its raw audio, and said why: the
        turn's voiceprint check and any enrollment sample have nothing to score."""
        self._prune()
        uid = str(payload.get("utterance_id") or "")
        reason = str(payload.get("reason") or "unknown")
        # The daemon's reason as it said it (what a log is searched for), then in words.
        logger.log(logging.INFO if reason in _NO_SPEECH_REASONS else logging.WARNING,
                   "[VoiceLoop] turn %s has no voice sample: %s -- %s", uid, reason, _missing_said(reason, payload))
        self._samples[uid] = _Sample(wav=None, contamination=None, basis="", missing=reason)

    def _on_turn_end(self, payload: Dict[str, Any]) -> None:
        self._activity_settled()
        uid = str(payload.get("utterance_id") or "")
        heard_at = self._hearing.pop(uid, None)
        self._warn_unchecked_words(uid, str(payload.get("text") or ""))
        self._judging.add(uid)
        self._spawn(self._judged(uid, self._on_turn(payload, heard_at=heard_at, words_at=time.monotonic(),
                                                    onset=self._onsets.pop(uid, None))))

    async def _judged(self, uid: str, turn: Awaitable[None]) -> None:
        """One turn's handling: until it ends, its voice may still be being checked."""
        try:
            await turn
        finally:
            self._judging.discard(uid)

    def _warn_unchecked_words(self, uid: str, text: str) -> None:
        """A turn whose audio did not stand over the room had words after all:
        nobody could be checked by it, and that is a warning. Without words it
        was a sound in the room, and nothing was lost."""
        sample = self._samples.get(uid)
        if text.strip() and sample is not None and sample.missing in _NO_SPEECH_REASONS:
            logger.warning("[VoiceLoop] turn %s has no voice sample, and had words: %s", uid, sample.missing)

    async def _on_status(self, payload: Dict[str, Any]) -> None:
        """The daemon's whole state (on attach, and on every change of it)."""
        graph = payload.get("graph") or {}
        self.device = str(graph.get("input_device") or self.device)
        from backend.core.command_identity import CaptureDevice
        self.input_device = CaptureDevice.from_graph(graph) or self.input_device
        asr = payload.get("asr_context") if isinstance(payload.get("asr_context"), dict) else {}
        if asr.get("profile"):
            self.asr_profile = str(asr["profile"])
        if "weight_per_token" in asr:
            self.asr_weight = _figure(asr.get("weight_per_token"))
        self._remind_learning(self.input_device)
        if isinstance(payload.get("aec"), dict):
            self._on_aec(payload["aec"])
        self._on_taps(payload.get("taps"))
        self._on_voice_health(payload.get("voice"))
        await self._sync_aec_threshold()
        # A local model leaves RAM while the Mac thrashes (the audio's own
        # deadlines are what pays for it): subscribed once, idempotent.
        from backend.core import local_model_residency

        local_model_residency.ensure_registered()
        _engage_model_pin()

    #: Whether the daemon can speak, as it last said (replaced whole, never changed in place).
    voice_health: Dict[str, Any] = {}

    def _on_voice_health(self, voice: Any) -> None:
        """Whether the daemon can speak (status ``voice.health``), said when it
        changes. It never says anything of the microphone: a voice that cannot
        render leaves JARVIS listening."""
        found = voice.get("health") if isinstance(voice, dict) else None
        if not isinstance(found, dict) or found == self.voice_health:
            return
        before, self.voice_health = self.voice_health.get("state"), dict(found)
        state = found.get("state")
        if state == before:
            return
        _voice_changed()
        say = logger.warning if state in ("degraded", "missing") else logger.info
        say("[VoiceLoop] the voice is %s%s (was %s; lines end by: %s); the microphone does not depend on it",
            state, f": {found['reason']}" if found.get("reason") else "", before, found.get("ended_by"))

    def _on_taps(self, taps: Any) -> None:
        """The daemon's per-tap delivery (status ``taps``): logged once the raw
        tap is seen delivering, with how far it trails the processed tap. A raw
        tap that does NOT deliver is not judged from a report -- at boot the
        two clients start one after the other, and no report can tell "not
        yet" from "never" without an assumed deadline. A turn can: its sample
        comes back ``voice_sample_missing`` / ``raw_tap_silent``
        (:meth:`_on_sample_missing`), from the daemon that saw it."""
        if self._raw_seen or not isinstance(taps, dict):
            return
        raw = (taps.get("raw") or {}).get("frames")
        if isinstance(raw, int) and raw > 0:
            self._raw_seen = True
            logger.info("[VoiceLoop] raw tap delivering (trails processed by %s ms)", taps.get("raw_trails_ms"))

    #: The fields of the daemon's ``aec`` status whose change is worth a log line.
    _AEC_STATE = ("mode", "armed", "basis", "seed_applied", "window_basis")

    def _on_aec(self, aec: Dict[str, Any]) -> None:
        """The daemon's canceller / double-talk state (sent on attach and on
        every change of mode). INFO when what it means for barge-in changed."""
        before = {k: self.aec.get(k) for k in self._AEC_STATE}
        self.aec = aec
        now = {k: aec.get(k) for k in self._AEC_STATE}
        if now == before:
            return
        self.aec_changes.append({"at": time.time(), **now})
        del self.aec_changes[:-32]
        logger.info("[VoiceLoop] echo canceller: mode=%s armed=%s basis=%s residual=%s dev=%s user_below=%s "
                    "windows=%s withheld=%s seed=%s (%s) window=%sms/%s; was %s", now["mode"], now["armed"],
                    now["basis"], _num(aec.get("residual")), _num(aec.get("deviation")), _num(aec.get("user_below")),
                    aec.get("windows"), aec.get("withheld_windows"), now["seed_applied"], aec.get("seed_reason") or "",
                    _num(aec.get("window_ms")), now["window_basis"], before)

    def _on_doubletalk(self, d: Dict[str, Any]) -> None:
        """One decision on an onset during playback (the daemon reports a run
        of speech windows once, and again when its verdict changes)."""
        key = f"{d.get('verdict')}/{d.get('action')}"
        counts = self.doubletalk["counts"]
        counts[key] = counts.get(key, 0) + 1
        recent = self.doubletalk["recent"]
        reference = d.get("reference") if isinstance(d.get("reference"), dict) else None
        recent.append({"at": time.time(), **{k: d.get(k) for k in (
            "verdict", "action", "reason", "fraction", "user_below", "residual_db", "residual_above_db",
            "raw_residual_db", "raw_residual_above_db", "fill", "basis")}, "reference": reference})
        del recent[:-32]
        logger.info("[VoiceLoop] double-talk: %s -> %s (%s) fraction=%s<%s? residual=%s>%s? raw=%s>%s? fill=%s basis=%s%s",
                    d.get("verdict"), d.get("action"), d.get("reason"), _num(d.get("fraction")),
                    _num(d.get("user_below")), _num(d.get("residual_db")), _num(d.get("residual_above_db")),
                    _num(d.get("raw_residual_db")), _num(d.get("raw_residual_above_db")), _num(d.get("fill")),
                    d.get("basis"), reference_said(reference))

    async def _on_candidate(self, payload: Dict[str, Any], binary: bytes) -> None:
        uid = str(payload.get("utterance_id") or "")
        pending = payload.get("stop") == "pending"
        #: Daniel is paused for it and speech went on without him: not his echo.
        not_echo = bool(payload.get("paused"))
        fut: "asyncio.Future[Any]" = asyncio.get_running_loop().create_future()
        self._verdicts[uid] = fut
        audio = (pcm_f32le_to_wav16(binary, int(payload.get("sample_rate") or 16000), normalise=True) if binary
                 else payload.get("wav") if isinstance(payload.get("wav"), bytes) else None)
        t0 = time.monotonic()
        try:
            if self._matcher is not None:
                v = await self._matcher(audio)
            else:
                from backend.core.voice_gate import barge_in_match
                v = await barge_in_match(audio, utterance=self._onset_utterance(audio))
        except Exception as exc:  # noqa: BLE001 -- a failed match is "unknown"
            logger.debug("[VoiceLoop] barge-in match failed: %s", exc)
            v = None
        self.match_latency.observe(time.monotonic() - t0)
        if not fut.done():
            fut.set_result(v)
        if pending:
            await self._answer_pending(str(payload.get("barge_id") or uid), v, not_echo=not_echo)

    def _onset_utterance(self, audio: Optional[bytes]) -> Any:
        """A barge-in's onset as the utterance it is: captured by this
        daemon, on its microphone. The speaker match runs as it, so the
        verifier compares the voice with THIS channel's voiceprint and marks
        (an onset precedes any command: nothing else says where it came
        from). It carries no contamination figure: the onset is the
        echo-cancelled tap, and the match decides only whether Daniel stops."""
        from backend.core.command_identity import Utterance
        from backend.voice_unlock.tap_shadow import TAP_PROCESSED
        return Utterance(client=CLIENT, audio=audio, mime_type="audio/wav", spoken=True, device=self.input_device,
                         tap=TAP_PROCESSED)

    async def _answer_pending(self, barge_id: str, verdict: Any, *, not_echo: bool = False) -> None:
        """A held onset: only a verified owner stops Daniel (and becomes the
        turn). Everything else -- someone else, not decisive, the gate off, a
        fault -- is "resume": nothing the signal or the voiceprint could stand
        behind interrupts him. Except an onset Daniel is PAUSED for
        (*not_echo*): speech went on with him silent, so it is physically
        someone speaking. There only a clear non-owner resumes him; a match
        that could not tell lets the speech have the floor (the turn is still
        judged in full by the gate). The daemon is also told WHAT the match heard:
        only a clear non-owner lets it learn the windows it measured
        meanwhile as echo -- "could not tell" must never teach it that the
        user's voice is Daniel's."""
        from backend.audio.mac_audio_link import BARGE_SPEAKER_OTHER, BARGE_SPEAKER_OWNER, BARGE_SPEAKER_UNKNOWN
        owner = getattr(verdict, "owner", None)
        decision = "stop" if owner is True or (not_echo and owner is None) else "resume"
        # Whoever it is, words that only acknowledge ("uh-huh") interrupt
        # nobody: JARVIS goes on, and the onset is dropped. The daemon is still
        # told who the match heard -- an owner's "yeah" must never be learned
        # as echo. Should the user go on to ask for something, that speech is
        # a new onset with its own verdict.
        acknowledged = decision == "stop" and self._only_acknowledges(barge_id)
        if acknowledged:
            decision = "resume"
            self._count_acknowledgement("jarvis_kept_speaking")
        speaker = (BARGE_SPEAKER_OWNER if owner is True else BARGE_SPEAKER_OTHER if owner is False
                   else BARGE_SPEAKER_UNKNOWN)
        sent = False
        if self.barge_verdict is not None:
            try:
                sent = bool(await self.barge_verdict(barge_id, decision, speaker))
            except Exception:  # noqa: BLE001 -- the daemon releases an unanswered hold itself
                logger.debug("[VoiceLoop] barge-in verdict not sent", exc_info=True)
        self.pending_verdicts[decision if sent else "unsent"] += 1
        logger.info("[VoiceLoop] %s onset over JARVIS: speaker match %s -> %s%s%s",
                    "paused-for (not his echo)" if not_echo else "undecided", getattr(verdict, "reason", None),
                    decision, " (its words only acknowledge: %r)" % self._partials.get(barge_id, "")
                    if acknowledged else "",
                    "" if sent else " (not sent: the daemon releases it after the verdict cap)")

    # -- acknowledgements (backend.voice.backchannel) ---------------------------------

    def _question_open(self) -> bool:
        """Is JARVIS waiting on the user's answer right now: its last line
        asked, a task waits on the answer, or a consent question is open?
        Not knowing is NOT asked here: a turn is never taken on a question
        nobody can show was asked (``voice.addressee``)."""
        from backend.voice import backchannel
        if backchannel.asks(self._last_line):
            return True
        try:
            from backend.core.voice_two_brain import turn_memory
            if turn_memory().paused_task() is not None:
                return True
        except Exception:  # noqa: BLE001
            logger.debug("[VoiceLoop] turn memory unavailable", exc_info=True)
        try:
            from backend.core import ghost_task
            return bool(ghost_task.awaiting())
        except Exception:  # noqa: BLE001
            logger.debug("[VoiceLoop] consent questions unavailable", exc_info=True)
            return False

    def _question_age(self) -> Optional[float]:
        """Seconds since JARVIS finished asking what still waits; None when nothing does."""
        if self._question_since is None or not self._question_open():
            return None
        return max(0.0, time.monotonic() - self._question_since)

    def _judge_addressee(self, text: str, payload: Dict[str, Any], age: Optional[float]) -> Any:
        """The addressee verdict for a turn without its name (``voice.addressee``).
        Blocking (the owner's unsure line is read from its ledger): off the loop."""
        from backend.voice import addressee, recognition, second_hearing, wake_evidence
        found = second_hearing.policy()
        return addressee.judge(
            text, exact_wake=addressed_agent(text) is not None, recognition=recognition.parse(payload),
            wake_readings=wake_evidence.readings(payload.get("bias")), question_age_s=age,
            wake_names=wake_evidence.wake_phrases(),
            unsure_below=second_hearing.unsure_below(found) if found is not None else None)

    def _jarvis_asked(self, heard: Optional[str] = None) -> bool:
        """Is the user being asked something right now -- the last thing they
        heard JARVIS say was a question, or a task of the two brains waits on
        their answer? Then even "yeah" is an answer, never only an
        acknowledgement. *heard*: what they heard of a reply that was cut
        (a question in the part that was never said asked them nothing);
        None: nothing was cut, the last line sent is what they heard."""
        from backend.voice import backchannel
        if backchannel.asks(self._last_line if heard is None else heard):
            return True
        try:
            from backend.core.voice_two_brain import turn_memory
            return turn_memory().paused_task() is not None
        except Exception:  # noqa: BLE001 -- not knowing, it was asked: the words run as a turn
            logger.debug("[VoiceLoop] turn memory unavailable", exc_info=True)
            return True

    def _only_acknowledges(self, uid: str, text: Optional[str] = None, speech_ms: Any = None,
                           heard: Optional[str] = None) -> bool:
        """Do the words of utterance *uid* (*text*, else its transcript so
        far) say nothing but that the user is listening?"""
        from backend.voice import backchannel
        words = text if text is not None else self._partials.get(uid, "")
        if not str(words or "").strip():
            return False                               # no word yet: nothing to read it by
        ms = speech_ms if isinstance(speech_ms, (int, float)) and not isinstance(speech_ms, bool) else None
        return backchannel.read(words, speech_ms=ms, asked=self._jarvis_asked(heard)).acknowledges

    def _count_acknowledgement(self, what: str) -> None:
        self.acknowledgements[what] = self.acknowledgements.get(what, 0) + 1

    def _on_barge_in(self, payload: Dict[str, Any]) -> None:
        key = str(payload.get("request_id") or "")
        if not key:
            return
        cmd, heard = self.heard.heard(key, str(payload.get("heard_text") or ""))
        if not cmd:
            return
        from backend.core.command_cancel import REASON_BARGE_IN, cancel_command, note_heard
        wi = payload.get("word_index")
        # The exact delta of the interruption: what was heard, and what had
        # been handed to the voice and was not (the daemon dropped it).
        unsaid, resay = self.heard.unheard(key, str(payload.get("heard_text") or ""))
        # Nothing more of it will be said (the daemon dropped the rest), and
        # how it ended is told here, with the words heard.
        self.heard.cut_all(cmd)
        if cmd in self._voice_open:
            self._barged.add(cmd)
        note_heard(cmd, heard, word_index=wi if isinstance(wi, int) else None, source=SOURCE,
                   unsaid=unsaid, resay=resay)
        self._lines_changed()
        self._report_voice_end(cmd)
        #: The utterance that did it, when the daemon names it: its words
        #: decide, at its turn, whether this was a request or only an
        #: acknowledgement (backend.voice.backchannel).
        by = str(payload.get("utterance_id") or "")
        if by:                                         # a daemon that does not name it: nothing is assumed
            self._interrupted_by[by] = cmd
        while len(self._interrupted_by) > 64:
            del self._interrupted_by[next(iter(self._interrupted_by))]
        from backend.core import turn_trace
        turn_trace.interruption(cmd, kind=REASON_BARGE_IN, heard=heard, unsaid=unsaid,
                                word_index=wi if isinstance(wi, int) else None)
        outcome = cancel_command(cmd, REASON_BARGE_IN)
        logger.info("[VoiceLoop] barge-in stopped %s (%s); heard %d chars: %r; left unsaid %d chars; the voice %s",
                    cmd, outcome.value, len(heard), heard[-60:], len(unsaid),
                    _stop_said(payload))
        if cmd not in self._running:
            # The command had already returned -- its lines were queued and it
            # was done -- so nothing of it is running to be stopped and to say
            # what was cut: the conversation would go on believing the whole
            # reply was heard. The turn memory is told here instead, so the
            # next turn knows what was heard and what was not.
            try:
                from backend.core.voice_two_brain import turn_memory
                turn_memory().note_interrupted("", heard, [], unsaid=unsaid, resay=resay, turn_id=cmd)
            except Exception:  # noqa: BLE001 -- the turn is still answered, without the note
                logger.debug("[VoiceLoop] the interruption was not noted", exc_info=True)
        from backend.core.console_view import narrate
        narrate("you spoke over JARVIS: it stopped" + (f" after “…{heard[-60:].strip()}”" if heard.strip() else ""),
                "interrupted")

    def _open_followup(self) -> None:
        self._followup_until = max(self._followup_until, time.monotonic() + followup_window_s())

    def _remind_learning(self, device: Any) -> None:
        """A microphone this loop had not reported on: say, before any
        command, whether the voiceprint can learn through it
        (``voice_gate.remind_learning_state``, off the loop: the ledger is a
        file) -- at boot, and again when the operator changes microphones."""
        key = str(getattr(device, "key", "") or "")
        if not key or key == self._learning_reminded:
            return
        self._learning_reminded = key
        from backend.core.voice_gate import remind_learning_state
        self._spawn(asyncio.to_thread(remind_learning_state, CLIENT, device))

    def _voice_ended(self, key: str) -> None:
        """JARVIS's voice stopped playing line *key* -- said to its end,
        stopped by a barge-in, or dropped. The follow-up window opens from
        HERE: a command returns when its lines are QUEUED, so a window opened
        then had run out while a long reply was still being heard (2026-11-15
        08:29-08:31: the user's answers without the wake word were ignored as
        "not addressed")."""
        self._speaking.discard(key)
        self._open_followup()
        # Whether a question is still open is asked when a turn is judged
        # (_question_age): a line that asked nothing, a task withdrawn or a
        # consent settled closes it then, whatever happened since.
        self._question_since = time.monotonic()
        self._report_voice_end(self.heard.command_of(key) or "")
        self._lines_changed()

    def _lines_changed(self) -> None:
        """A line's voice ended: whoever waits on :meth:`said` looks again."""
        waiting, self._line_ended = self._line_ended, None
        if waiting is not None:
            waiting.set()

    async def said(self, command_id: str) -> str:
        """How the lines handed to the voice for *command_id* ended
        (``voice_surface.SAID_*``), once every one of them has: woken by the
        daemon's own word that a line ended, never by a clock."""
        while self.heard.pending(command_id):
            if self._line_ended is None:
                self._line_ended = asyncio.Event()
            await self._line_ended.wait()
        return self.heard.how_ended(command_id)

    def session_active(self) -> str:
        """Why a real-time voice session is under way, or "": the user is
        being heard, a spoken command is running or speaking, or a reply may
        still follow (:meth:`engaged`). Work that can wait -- a deferred
        subsystem start -- waits for ""."""
        now = time.monotonic()
        for k in [k for k, at in self._hearing.items() if now - at > sample_ttl_s()]:
            del self._hearing[k]                   # an utterance that never ended (a lost turn_end)
        if self._hearing:
            return "hearing the user"
        if self._running:
            return "a spoken command is running"
        if self._speaking:
            return "JARVIS is speaking"
        if now < self._followup_until:
            return "a reply may follow"
        return ""

    def restart_blocked(self) -> str:
        """Why the daemon may not let go of the microphone now, or "": a
        session is under way (:meth:`session_active`), or a turn that has
        ended is still being judged -- whose voice it was, and whether it was
        said to JARVIS."""
        return self.session_active() or ("a turn is being judged" if self._judging else "")

    async def _answer_restart(self, ask_id: str) -> None:
        """The daemon would restart both microphone clients: say whether it may
        now. Unanswered, it does not, and asks again."""
        if not ask_id or self.restart_reply is None:
            return
        why = self.restart_blocked()
        await self.restart_reply(ask_id, not why, why)

    def engaged(self) -> bool:
        """A conversation is under way: a command is running or speaking, or
        an assistant spoke within the follow-up window."""
        return bool(self._running) or bool(self._speaking) or time.monotonic() < self._followup_until

    def engagement(self) -> Tuple[bool, Optional[float]]:
        """:meth:`engaged`, and the seconds until that ends by time alone
        (the follow-up window; None while a command runs or speaks, or when
        nobody is engaged) -- what follows the conversation's state without
        polling it (``asr_context``: the recogniser's list by state)."""
        if self._running or self._speaking:
            return True, None
        left = self._followup_until - time.monotonic()
        return (True, left) if left > 0 else (False, None)

    async def _on_turn(self, payload: Dict[str, Any], *, heard_at: Optional[float] = None,
                       words_at: Optional[float] = None, onset: Optional[Dict[str, Any]] = None) -> None:
        """One spoken turn. *heard_at* / *words_at* (monotonic): when the
        daemon heard the user begin, and when the words arrived -- the turn's
        trace measures from them (``core.turn_trace``)."""
        # An app's name the recogniser was unsure of, said where a command
        # names an app, is read as that app (voice.app_rescoring): the turn
        # runs -- and is recorded -- with the words as they were meant.
        from backend.voice import app_rescoring
        payload = app_rescoring.apply(payload)
        text = str(payload.get("text") or "").strip()
        uid = str(payload.get("utterance_id") or "")
        began = time.monotonic()
        if not text:
            return
        from backend.core import turn_trace
        # What runs before the turn's trace can open -- whether there is a
        # turn at all -- timed as the turn's own stages (turn_trace.Prelude):
        # unnamed, it was 1.2-5 s "before spatial_route" (L15, 2026-11-27).
        prelude = turn_trace.Prelude()
        with prelude.stage("session_turn"):
            consumed = await self._session_turn(uid, text, str(payload.get("continues") or ""),
                                                timing=_timing(payload.get("turn_timing")))
        if consumed:
            return
        self._note_wake(payload, text)
        rescue: Any = None
        if wake_required() and not self.engaged() and addressed_agent(text) is None:
            # Said to JARVIS all the same? An answer to its open question, or
            # its name half-heard where a name is said (voice.addressee) --
            # decided before anything is dropped. Only the owner may make it.
            with prelude.stage("addressee"):
                rescue = await asyncio.to_thread(self._judge_addressee, text, payload, self._question_age())
            key = rescue.path or "not_directed"
            self.addressee_counts[key] = self.addressee_counts.get(key, 0) + 1
            if rescue.directed:
                logger.info("[VoiceLoop] taken without the name: %s (%s); the owner's voice decides",
                            rescue.path, rescue.why)
        if rescue is not None and not rescue.directed:
            # Heard, and deliberately not acted on: said in the terminal, so a
            # sentence without the wake word does not look like a deaf
            # microphone -- by its shape, never its words (unaddressed_shape).
            shape = unaddressed_shape(text, payload)
            logger.info("[VoiceLoop] not addressed to an assistant: ignored (%s)", shape)
            from backend.core.console_view import narrate
            narrate(f"heard, not for JARVIS ({shape})", "heard")
            # A sighting of what the recogniser is biased toward, NOT said to
            # JARVIS: what the bias hears in the room (asr_bias_ledger).
            from backend.voice import asr_context
            asr_context.note_transcript(text, addressed=False)
            self._drop_sample(uid)
            self._record(uid, text, "not_addressed")
            return
        verdict_fut = self._verdicts.get(uid)
        if verdict_fut is not None:
            try:
                with prelude.stage("barge_in_verdict"):
                    verdict = await asyncio.wait_for(asyncio.shield(verdict_fut), timeout=self.verdict_wait_s())
            except asyncio.TimeoutError:
                verdict = None            # no verdict in time: the full gate still judges the turn
            if verdict is not None and getattr(verdict, "drop_turn", False):
                logger.info("[VoiceLoop] interrupting speech was not the owner (%s): no turn",
                            getattr(verdict, "reason", ""))
                self._record(uid, text, "dropped_not_owner")
                return
        rescued = rescue is not None and rescue.needs_owner
        # Said to JARVIS: a sighting of what the recogniser is biased toward
        # that the user meant (asr_bias_ledger weighs it against the room).
        # Not for a turn taken without its name: it teaches nothing.
        from backend.voice import asr_context
        if not rescued:
            asr_context.note_transcript(text, addressed=True)
        # Only an acknowledgement ("uh-huh")? Read BEFORE anything is started for
        # it. One that stopped nothing is not a command; one that stopped
        # JARVIS (the daemon decides a stop from the signal, before any word
        # exists) becomes the turn that goes on with what was cut.
        acknowledges = ""
        self._partials.pop(uid, None)
        stopped = self._interrupted_by.pop(uid, None) if uid else None
        heard_of_cut: Optional[str] = None
        if stopped is not None:
            from backend.core.command_cancel import heard_text
            heard_of_cut = heard_text(stopped)
        if self._only_acknowledges(uid, text, payload.get("speech_ms"), heard_of_cut):
            if stopped is None:
                logger.info("[VoiceLoop] only an acknowledgement, and it interrupted nothing: no turn (%r)", text[:80])
                from backend.core.console_view import narrate
                narrate(f"heard you following along: “{text}”", "heard")
                self._drop_sample(uid)
                self._processed.pop(uid, None)
                self._count_acknowledgement("no_turn")
                self._record(uid, text, "acknowledged")
                return
            acknowledges = stopped
            self._count_acknowledgement("went_on")
            logger.info("[VoiceLoop] only an acknowledgement, but it stopped %s: JARVIS goes on (%r)", stopped,
                        text[:80])
        continues = str(payload.get("continues") or "")
        if continues and self._adds_nothing(continues, text):
            # The daemon joined a resumption to the last turn, and it carried
            # no new words (a re-transcription of the same request): the
            # command already running for those words stands, and this turn
            # is not run again. 2026-11-14 07:05: an identical "continuation"
            # stopped the running command and started it over -- its first
            # line was said twice.
            logger.info("[VoiceLoop] turn %s repeats %s's words: its command stands (%r)", uid,
                        continues, text[:80])
            self._drop_sample(uid)
            self._record(uid, text, "repeated_continuation")
            return
        await self._supersede(continues, text)
        sample = self._samples.pop(uid, None)
        # Said TO JARVIS (its name), or taken only because a conversation is
        # under way? The follow-up window waives the name -- never the check
        # of who is speaking (voice_gate: the turn rule, and the gate's own).
        addressed = not wake_required() or addressed_agent(text) is not None
        utt = dataclasses.replace(self._utterance_of(sample), addressed=addressed)
        if rescued:
            utt = dataclasses.replace(utt, rescued=rescue.path, rescue_margin=rescue.margin)
        # How sure the recogniser was, word by word (the daemon's own decode).
        from backend.voice import recognition as _recognition
        heard = _recognition.parse(payload)
        utt = dataclasses.replace(utt, turn_id=uid, acoustics=_recognition.acoustic_metrics(payload))
        if heard is not None:
            utt = dataclasses.replace(utt, recognition=heard)
        if acknowledges:
            utt = dataclasses.replace(utt, acknowledges=acknowledges)
        processed = self._processed.pop(uid, None)
        if processed is not None and utt.audio is not None and not utt.contaminated and not rescued:
            # Both taps heard this turn: if the raw one is the owner's, the
            # processed one teaches the onset match's shadow. Off the turn's path.
            from backend.voice_unlock import tap_shadow
            self._spawn(tap_shadow.teach(utt, processed[0]))
        audio_missing = {"audio_missing": sample.missing} if sample is not None and sample.missing else {}
        from backend.core.command_identity import command_scope, utterance_scope, voice_scope
        command_id = f"audiod-{uuid.uuid4().hex[:12]}"
        self._command_of[uid] = command_id
        self._words_of[uid] = text
        while len(self._command_of) > 64:
            stale = next(iter(self._command_of))
            del self._command_of[stale]
            self._words_of.pop(stale, None)
        # Unsure of the words, in clear speech: heard a second time, from the
        # turn's echo-cancelled audio (second_hearing), as the turn's own
        # command -- what stops the turn (a resumption superseding it) stops
        # the listen. A clear turn pays nothing here; a disagreement reaches
        # the brains as two labelled hearings, in the turn's moment tier.
        from backend.core.command_cancel import CommandInterrupted, cancel_scope, race
        from backend.voice import second_hearing as _second
        from backend.core import voice_gate
        # Who spoke, asked ONCE, now -- before anything about the turn is
        # spent: every check of this utterance reuses it, and the turn's voice
        # and acts wait on it. Begun when the sample arrived, if it was (the
        # same audio): taken over for the turn's utterance, not asked again.
        early = self._early_checks.pop(uid, None)
        if early is not None and early.utterance.audio is utt.audio:
            check = early.for_utterance(utt)
        else:
            if early is not None:
                early.cancel()                         # not this turn's audio: asked afresh
            check = voice_gate.SpeakerCheck.begin(utt)
        judged = asyncio.ensure_future(self._turn_rule(check, addressed))
        if rescued:
            # Taken without its name: nothing of it is spent until the voice
            # is known to be the owner's -- a TV saying "yes" never reaches the
            # brains, and nothing of what it said is kept.
            await asyncio.shield(judged)
            if not self._admitted(judged):
                logger.info("[VoiceLoop] taken without the name (%s), but not the owner's voice: no turn",
                            rescue.path)
                self._command_of.pop(uid, None)
                self._words_of.pop(uid, None)
                self._record(uid, "", "dropped_not_owner", rescued=rescue.path)
                return
        onset_verdict = self._verdicts.get(uid) if not rescued else None
        if onset_verdict is not None:
            # What the onset's quick match found, against what this turn's
            # full check concludes: the record its rejections are judged by.
            from backend.core.command_identity import voiceprint_channel
            self._spawn(self._keep_onset(uid, onset_verdict, check, voiceprint_channel(utt)))
        try:
            with cancel_scope(command_id):
                with prelude.stage("second_hearing"):
                    again = await _second.hear(heard, _recognition.acoustic_metrics(payload),
                                               processed[0] if processed is not None else None)
                # Still unsure: read in context -- the lattice, what the senses
                # report, the arbiter -- checked in code before it counts. It
                # is paid and reads the screen and memory, so only once the
                # turn's rule lets the turn through: the TV in the room, a
                # rejected voice, is never read in context or paid for.
                from backend.voice import contextual_arbiter as _arbiter
                in_context = _arbiter.Outcome(False)
                if again.escalated:
                    with prelude.stage("turn_rule"):
                        action, _why = await race(asyncio.shield(judged))
                    if action == voice_gate.TURN_PROCEED:
                        with prelude.stage("contextual_reading"):
                            in_context = await _arbiter.read_in_context(
                                heard, again.hearing.second if again.hearing else None)
                # An earlier turn whose answer nobody has heard yet: once this
                # turn's speaker is let through, it takes that turn over.
                overtaken = self._overtakable()
                if overtaken:
                    with prelude.stage("overtake"):
                        action, _why = await race(asyncio.shield(judged))
                    if action == voice_gate.TURN_PROCEED:
                        text = await self._overtake(uid, overtaken, text)
        except CommandInterrupted:
            logger.info("[VoiceLoop] turn %s was stopped while it was heard a second time", uid)
            judged.cancel()
            check.cancel()
            self._record(uid, text, "interrupted", command_id=command_id)
            return
        if again.hearing is not None:
            utt = dataclasses.replace(utt, second_hearing=again.hearing)
        if in_context.reading is not None:
            utt = dataclasses.replace(utt, contextual_reading=in_context.reading)
        self._deposit(utt)
        # The same identification, for the turn's utterance as the hearing
        # left it (a gate matches a check to its utterance by identity).
        check = check.for_utterance(utt)
        if addressed and heard is not None:
            # What the recogniser nearly heard, kept once the speaker is known
            # (recognition_ledger) -- off the turn's path; the turn never waits on it.
            self._spawn(self._keep_recognition(uid, heard, check, _recognition.acoustic_metrics(payload)))
        sink = self._behind(judged, self.sink_for(command_id))
        # Once its speaker is let through, this turn is the newest: what
        # earlier turns still have waiting about how they are going is
        # withdrawn (turn_epoch).
        self._spawn(self._begin_epoch(judged, command_id))
        processor = self._processor or _default_processor()
        result: Any = None
        self._running.add(command_id)
        self._voice_open.add(command_id)
        if addressed:
            self._activity(voice_activity.THINKING, text)
        try:
            # The turn's trace (core.turn_trace): measured from when the
            # daemon heard the user begin and when the words arrived.
            async with turn_trace.turn(command_id, text=text, speech_started=heard_at, utterance=uid,
                                       speech_ms=payload.get("speech_ms"), words_at=words_at,
                                       prelude=prelude, speaker=check,
                                       speech_ended_ago_ms=payload.get("ended_ago_ms"),
                                       voiced_ms=payload.get("voiced_ms"),
                                       endpoint_wait_ms=payload.get("endpoint_wait_ms"),
                                       finalize_ms=payload.get("finalize_ms"),
                                       end_reason=payload.get("reason"), contaminated=utt.contaminated,
                                       # What decided the end: Smart Turn's answer, and what the
                                       # daemon has learned of this speaker (the bar that answer
                                       # was held to, their longest pause inside a turn).
                                       end_probability=_figure(payload.get("turn_probability")),
                                       end_timing=_timing(payload.get("turn_timing")),
                                       # Why the words so far held the end back, if they did
                                       # (the daemon's turn lexicon: an open clause, a dangling head).
                                       end_floor=payload.get("floor") or None,
                                       # How sure the recogniser was, and how clean the audio
                                       # was (SNR, a clipped onset): numbers only, no words.
                                       **_recognition.metrics(heard),
                                       **_recognition.acoustic_metrics(payload),
                                       **again.metrics(),
                                       **in_context.metrics(),
                                       **(onset or {})):
                # A display in the room (the web page on this Mac) shows what was
                # heard here and what was answered: it has no ear of its own while
                # this loop owns the room (backend.core.voice_surface).
                from backend.core import voice_surface

                def shown() -> None:
                    voice_surface.publish_turn(voice_surface.USER, text, command_id=command_id, surface=CLIENT)
                    if not addressed:
                        self._activity(voice_activity.THINKING, text)
                if addressed:
                    shown()
                from backend.core import progress_feedback
                with command_scope(command_id), utterance_scope(utt), voice_scope(sink, reports_end=True), \
                        voice_gate.speaker_scope(check), progress_feedback.bound() as feedback:
                    # Kept until the reply's voice is over (_report_voice_end):
                    # a command returns once its lines are handed over, and
                    # a line may then still wait for the floor.
                    self._feedback_of[command_id] = feedback
                    while len(self._feedback_of) > 64:
                        del self._feedback_of[next(iter(self._feedback_of))]
                    # The turn is accepted: its one ladder of cues starts here,
                    # with the "heard" pulse. Asked for in its own task -- the
                    # turn never waits on the daemon -- but given the loop
                    # once first, so it is on its way BEFORE the command can
                    # say anything (a pulse after a reply's first word would
                    # be noise; found by a test whose command answered at once).
                    # A turn nobody addressed earns its pulse only once its
                    # speaker is let through: the room's speech makes no sound.
                    pulse = feedback.heard(progress_feedback.CUE_PREFIX + command_id)
                    self._spawn(pulse if addressed else self._once_admitted(judged, pulse, shown))
                    await asyncio.sleep(0)
                    work = asyncio.ensure_future(processor.process_command(text, request_id=command_id))
                    try:
                        try:
                            done, _ = await asyncio.wait({work, judged}, return_when=asyncio.FIRST_COMPLETED)
                        except asyncio.CancelledError:
                            work.cancel()                # the turn itself was cancelled: so is its command
                            raise
                        # Its speaker was known first and not let through: the
                        # command is not waited for (it is stopped below).
                        if not (judged in done and not self._admitted(judged)):
                            result = await work
                    except Exception as exc:  # noqa: BLE001 -- the loop outlives a failed command
                        logger.exception("[VoiceLoop] command failed: %s", exc)
                        turn_trace.set_outcome(f"failed: {type(exc).__name__}")
                        self._record(uid, text, f"failed: {type(exc).__name__}", **audio_missing)
                        return
                    action, why = await judged
                    if action != voice_gate.TURN_PROCEED:
                        await self._not_admitted(command_id, work, action, why, text)
                        self._record(uid, text, f"speaker_{action}", command_id=command_id, **audio_missing)
                        return
                    reply = str(result.get("response") or "") if isinstance(result, dict) else str(result or "")
                    voice_surface.publish_turn(
                        voice_surface.ASSISTANT, reply, command_id=command_id, surface=CLIENT,
                        outcome="interrupted" if isinstance(result, dict) and result.get("interrupted") else "answered")
                    if isinstance(result, dict) and result.get("interrupted"):
                        turn_trace.set_outcome("interrupted")
                    if reply.strip() and not (isinstance(result, dict) and result.get("spoken")):
                        await sink(reply, "reply")
        finally:
            self._running.discard(command_id)
            if not judged.done():
                judged.cancel()          # the turn ended first (it failed): nobody waits on its rule
                check.cancel()
            # Only a turn let through opens the window for a reply without the
            # name: a dropped one (the room's speech) must not hold it open.
            if self._admitted(judged):
                self._open_followup()
            self._activity_settled()
            # It has returned: when its lines have ended too, how its reply
            # ended is told (else each line's end asks again).
            self._report_voice_end(command_id)
        self._record(uid, text, "interrupted" if isinstance(result, dict) and result.get("interrupted") else "answered",
                     command_id=command_id, contaminated=utt.contaminated, **audio_missing)
        if addressed and heard is not None:
            # How its hearing turned out is judged against the next turn
            # (hearing_outcomes: an implicit correction) -- off the turn's path.
            fulfilled = result.get("success") if isinstance(result, dict) else None
            self._spawn(self._keep_outcome(
                utt, check, heard_at if heard_at is not None else began, time.monotonic(),
                unsure=bool(again.escalated), fulfilled=fulfilled if isinstance(fulfilled, bool) else None,
                cut_reply=stopped is not None))

    # -- who spoke the turn: its rule, and what waits on it ------------------

    @staticmethod
    async def _keep_recognition(uid: str, heard: Any, check: Any, acoustics: Dict[str, Any]) -> None:
        """An addressed turn's recognition evidence, once its speaker check
        has answered: kept, off the loop, when the policy keeps that standing
        (``recognition_ledger``). A cancellation passes through; nothing else."""
        try:
            from backend.voice import recognition_ledger
            result = await check.result()
            await asyncio.to_thread(recognition_ledger.keep, uid, heard, standing=result.standing.value,
                                    acoustics=acoustics)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 -- unkept evidence costs the turn nothing
            logger.debug("[VoiceLoop] recognition evidence not kept", exc_info=True)

    @staticmethod
    async def _keep_outcome(utt: Any, check: Any, began_at: float, ended_at: float, *, unsure: bool,
                            fulfilled: Optional[bool], cut_reply: bool) -> None:
        """An owner's turn, once its speaker check has answered, told to the
        outcome ledger (``hearing_outcomes.turn_seen``): judged against the
        turn before it, kept as the one the next is judged against. A
        cancellation passes through; nothing else."""
        try:
            from backend.voice import hearing_outcomes
            evidence = hearing_outcomes.evidence_of(utt)
            if evidence is None:
                return
            result = await check.result()
            hearing_outcomes.turn_seen(hearing_outcomes.TurnSeen(
                dataclasses.replace(evidence, standing=result.standing.value), began_at, ended_at,
                unsure, fulfilled, cut_reply))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 -- an unkept outcome costs the turn nothing
            logger.debug("[VoiceLoop] turn outcome not kept", exc_info=True)

    async def _keep_onset(self, uid: str, onset: "asyncio.Future[Any]", check: Any, channel: str) -> None:
        """Pair the onset match of *uid* (what it measured) with what the
        turn's full check concluded, in ``onset_record``. Off the turn's path;
        NEVER raises."""
        from backend.core import onset_record
        from backend.core.async_offload import call_off_loop
        try:
            verdict = await asyncio.shield(onset)
            result = await check.result()
            measured = getattr(verdict, "measured", None)
            concluded = onset_record.concluded_from(getattr(result, "standing", None))
            kept = await call_off_loop(onset_record.observe, channel, measured, concluded)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 -- an unkept pair costs evidence, never a turn
            logger.debug("[VoiceLoop] onset of %s not kept", uid, exc_info=True)
            return
        if kept is not None:
            logger.info("[VoiceLoop] onset of %s measured %s, the full turn %s: %s now %d/%d onset rejections "
                        "were the owner", uid, {True: "the owner", False: "not the owner"}.get(measured),
                        concluded, channel, kept.rejected_owner, kept.rejected)

    async def _turn_rule(self, check: Any, addressed: bool) -> Tuple[str, str]:
        """``(action, why)`` for this turn once its speaker is known
        (``voice_gate.turn_rule``). Neither the check's result nor the rule
        raises (a fault in either is UNCERTAIN_OR_MISSING / the closed rule,
        decided where it happens); a cancellation passes through."""
        from backend.core import voice_gate
        result = await check.result()
        action, rule = voice_gate.turn_rule(result.standing, addressed=addressed)
        if action == voice_gate.TURN_PROCEED:
            self._question_since = None            # a turn let through answers (or moves past) the question
        why = f"{result.standing.value} ({result.reason or '-'}); {rule}"
        logger.info("[VoiceLoop] turn %s: %s because %s", "addressed" if addressed else "not addressed",
                    action, why)
        return action, why

    @staticmethod
    def _admitted(judged: "asyncio.Future[Tuple[str, str]]") -> bool:
        from backend.core import voice_gate
        return judged.done() and not judged.cancelled() and judged.result()[0] == voice_gate.TURN_PROCEED

    def _behind(self, judged: "asyncio.Future[Tuple[str, str]]",
                sink: Callable[[str, str], Awaitable[bool]]) -> Callable[[str, str], Awaitable[bool]]:
        """*sink*, behind the turn's rule: no line of the turn is played until
        its speaker is let through, and none ever is when it is not. (The
        speaker is usually known long before the first line exists: the
        check runs while the brains think.)"""
        async def gated(text: str, source: str = "") -> bool:
            try:
                await asyncio.shield(judged)
            except asyncio.CancelledError:
                if not judged.cancelled():
                    raise
            if not self._admitted(judged):
                return False
            return await sink(text, source)
        return gated

    async def _begin_epoch(self, judged: "asyncio.Future[Tuple[str, str]]", command_id: str) -> None:
        """*command_id*'s turn, once let through, begins the newest epoch
        (``turn_epoch.begin``): every earlier command's STATUS lines that
        wait in the voice, not yet begun, are withdrawn -- its answer never
        is. A turn not let through begins nothing. NEVER raises."""
        try:
            try:
                await asyncio.shield(judged)
            except asyncio.CancelledError:
                if not judged.cancelled():
                    raise
            if not self._admitted(judged):
                return
            from backend.core import turn_epoch
            turn_epoch.begin(command_id)
            withdrawn = 0
            for key, owner in list(self._status_keys.items()):
                if not turn_epoch.stale(owner):         # its own (newest), or one no voice turn began
                    continue
                self._status_keys.pop(key, None)
                if key not in self.heard.unstarted(owner) or self.stop_line is None:
                    continue
                try:
                    await self.stop_line(key, REASON_STALE_STATUS)
                    withdrawn += 1
                except Exception:  # noqa: BLE001
                    logger.debug("[VoiceLoop] status line %s not withdrawn", key, exc_info=True)
            if withdrawn:
                logger.info("[VoiceLoop] %s begins a newer turn: %d status line(s) of earlier turns withdrawn",
                            command_id, withdrawn)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.debug("[VoiceLoop] epoch of %s not begun", command_id, exc_info=True)

    async def _once_admitted(self, judged: "asyncio.Future[Tuple[str, str]]", cue: Awaitable[Any],
                             shown: Callable[[], None]) -> None:
        """A turn nobody addressed: its cue sounds and its words are shown
        only once its speaker is let through; else the cue is never asked."""
        admitted = False
        try:
            try:
                await asyncio.shield(judged)
            except asyncio.CancelledError:
                if not judged.cancelled():
                    raise
            admitted = self._admitted(judged)
            if admitted:
                shown()
                await cue
        finally:
            if not admitted:
                _discard(cue)                             # never awaited: never sent

    async def _not_admitted(self, command_id: str, work: "asyncio.Future[Any]", action: str, why: str,
                            text: str) -> None:
        """The turn's speaker was not let through: its command stops (it said
        nothing -- its voice waits behind the rule -- and did nothing: every
        act asks the gate, which holds the same rule in every mode). Asked
        again aloud, or dropped in silence, by the rule's *action*."""
        from backend.core import turn_trace, voice_gate
        from backend.core.command_cancel import cancel_command
        cancel_command(command_id, REASON_SPEAKER)
        # Its end is not waited for here: whatever it still awaits is
        # stopped at its next await, and its lines and acts are refused.
        self._spawn(_settled(work))
        turn_trace.set_outcome(turn_trace.speaker_not_admitted(action))
        from backend.core.console_view import narrate
        # A speaker not let through may be anyone in the room: their shape,
        # never their words (unaddressed_shape).
        shape = unaddressed_shape(text)
        if action == voice_gate.TURN_ASK_AGAIN:
            narrate(f"heard, not sure it was you ({shape})", "heard")
            await self.sink_for(command_id)(voice_gate.ASK_AGAIN, "voice_gate")
        else:
            narrate(f"heard, not for JARVIS ({shape})", "heard")
        logger.info("[VoiceLoop] turn %s not admitted (%s): %s", command_id, action, why)

    def _adds_nothing(self, fragment_uid: str, text: str) -> bool:
        """Does *text*, said as a continuation of *fragment_uid*, add no word
        to what the fragment's command was given -- the same words, or fewer
        of them? (Not knowing the fragment's words, it adds something.)"""
        from backend.core.outbound_message import plain

        before = plain(self._words_of.get(fragment_uid, "")).split()
        now = plain(text).split()
        return bool(before) and bool(now) and before[:len(now)] == now

    async def _supersede(self, fragment_uid: str, text: str, reason: str = REASON_CONTINUATION) -> None:
        """A newer turn replaces *fragment_uid*'s: it continues it (the
        speaker paused, the daemon ended the turn, the speaker went on), or
        took it over before its answer was heard (:meth:`_overtake`). The
        fragment's command stops, its lines still waiting to be said are
        withdrawn from the voice, and its record says why."""
        if not fragment_uid:
            return
        if reason == REASON_CONTINUATION:
            self.continuations += 1
        cmd = self._command_of.get(fragment_uid)
        outcome = "none"
        if cmd and cmd in self._running:
            from backend.core.command_cancel import cancel_command
            outcome = str(getattr(cancel_command(cmd, reason), "value", ""))
        if cmd:
            await self._withdraw_lines(cmd, reason)
        self._superseded[fragment_uid] = text
        while len(self._superseded) > 64:
            del self._superseded[next(iter(self._superseded))]
        for r in self.turns:                       # already recorded (it had finished)
            if r.get("utterance_id") == fragment_uid:
                r["superseded_by"] = text
        logger.info("[VoiceLoop] turn %s %s (its command %s: %s): %r",
                    "continues" if reason == REASON_CONTINUATION else "takes over unanswered",
                    fragment_uid, cmd or "none", outcome, text[:80])

    async def _withdraw_lines(self, command_id: str, reason: str) -> None:
        """Ask the voice to drop *command_id*'s lines that have not begun
        (it reports each as stopped). A line already sounding is left to
        the barge-in, never cut from here. NEVER raises."""
        if self.stop_line is None:
            return
        for key in self.heard.unstarted(command_id):
            try:
                await self.stop_line(key, reason)
            except Exception:  # noqa: BLE001 -- the command is stopped either way
                logger.debug("[VoiceLoop] line %s not withdrawn", key, exc_info=True)

    def _unanswered(self, command_id: str) -> bool:
        """Is *command_id*'s reply still to come -- its command running, or
        returned with lines that still wait in the voice -- with none of its
        answer heard and no work dispatched? Only its acknowledgement ("One
        second.") may have been said: what it answers, nobody has heard."""
        fb = self._feedback_of.get(command_id)
        return ((command_id in self._running or command_id in self._voice_open) and fb is not None
                and not fb.worked
                and not self.heard.answer_heard(command_id, acknowledged=bool(fb.acknowledged)))

    def _overtakable(self) -> List[Tuple[str, str]]:
        """Earlier turns (utterance id, command id), oldest first, that the
        turn being taken would take over: unanswered, and not already
        replaced (a fragment it continues was replaced before this is asked;
        its own command has not started, so it is not unanswered yet).
        Asked before waiting for the turn's speaker: none, no wait."""
        if not overtake_unanswered():
            return []
        return [(u, c) for u, c in list(self._command_of.items())
                if u not in self._superseded and self._unanswered(c)]

    async def _overtake(self, uid: str, earlier: List[Tuple[str, str]], text: str) -> str:
        """Turn *uid* (its speaker let through) takes over *earlier* turns
        whose answer is still unheard: their commands stop, their waiting
        lines are withdrawn, and *uid* runs with every turn's words, in the
        order they were said. The words *uid* runs with."""
        still = [(u, c) for u, c in earlier if u not in self._superseded and self._unanswered(c)]
        if not still:
            return text
        merged = merge_turn_words([self._words_of.get(u, "") for u, _ in still] + [text])
        for u, _ in still:
            await self._supersede(u, merged, REASON_OVERTAKEN)
        self._words_of[uid] = merged
        self.overtaken += len(still)
        return merged

    def _utterance_of(self, sample: Optional[_Sample]) -> Any:
        """The :class:`~backend.core.command_identity.Utterance` a turn's sample is judged as."""
        from backend.core.command_identity import Utterance
        c = self.cutoff()
        return Utterance(client=CLIENT, audio=sample.wav if sample else None, mime_type="audio/wav",
                         spoken=True, contamination=sample.contamination if sample else None,
                         contamination_cutoff=float(c.value),
                         contamination_basis="clean_tail" if sample and sample.basis == "clean_tail" else str(c.basis),
                         device=self.input_device, raw=sample.raw if sample else None,
                         voiced_spans=sample.voiced if sample else None,
                         sample_acoustics=dict(sample.acoustics) if sample else {})

    @staticmethod
    def _session_takers() -> List[Tuple[str, Any]]:
        """The sessions that may take a turn instead of it being a command, in
        order: an open voice approval, enrollment, then adversarial capture.
        One grant file names the one operator session that is live, so at
        most one of those takes it."""
        takers: List[Tuple[str, Any]] = []
        try:
            # First: a dangerous action JARVIS asked approval for is waiting
            # on this answer (backend.core.voice_approval).
            from backend.core.voice_approval import get_voice_approval
            takers.append(("voice_approval", get_voice_approval()))
        except Exception:  # noqa: BLE001 -- voice approval unavailable: the live provider asks
            logger.debug("[VoiceLoop] voice approval unavailable", exc_info=True)
        try:
            from backend.voice_unlock.raw_tap_enrollment import get_raw_tap_enrollment
            takers.append(("enrollment_sample", get_raw_tap_enrollment()))
        except Exception:  # noqa: BLE001 -- enrollment unavailable
            logger.debug("[VoiceLoop] enrollment unavailable", exc_info=True)
        try:
            from backend.voice_unlock.adversarial_capture import get_adversarial_capture
            takers.append(("adversarial_sample", get_adversarial_capture()))
        except Exception:  # noqa: BLE001 -- capture unavailable
            logger.debug("[VoiceLoop] adversarial capture unavailable", exc_info=True)
        return takers

    async def _session_turn(self, uid: str, text: str, continues: str = "",
                            timing: Optional[Dict[str, float]] = None) -> bool:
        """While the operator runs a session (enrolling the voiceprint,
        capturing adversarial evidence), the turn is its sample. True: taken,
        it is not a command."""
        sample = self._samples.get(uid)
        for outcome, taker in self._session_takers():
            try:
                if not taker.pending():
                    continue
            except Exception:  # noqa: BLE001
                continue
            kw: Dict[str, Any] = {"device": self.device, "utterance_id": uid, "continues": continues}
            if outcome == "adversarial_sample":
                kw["raw"] = sample.raw if sample is not None else None
            if outcome == "voice_approval":
                kw["turn_timing"] = timing          # how long this speaker pauses: when a code is complete
            if not await taker.handle_turn(self._utterance_of(sample), text, **kw):
                continue
            self._samples.pop(uid, None)
            await self._supersede(continues, text)
            self._record(uid, text, outcome,
                         **({"audio_missing": sample.missing} if sample is not None and sample.missing else {}))
            return True
        return False

    def _deposit(self, utt: Any) -> None:
        """Hold the clean audio for flows that verify out of band (unlock,
        consent) -- the same holder the HUD's path uses. A contaminated sample
        is never held: it would be checked as if it were only the user."""
        if utt.audio is None or utt.contaminated:
            return
        try:
            import base64
            from backend.hud.utterance_audio import FORMAT_WAV16K, get_utterance_holder
            get_utterance_holder().deposit(base64.b64encode(utt.audio).decode("ascii"), FORMAT_WAV16K)
        except Exception:  # noqa: BLE001
            logger.debug("[VoiceLoop] utterance holder unavailable", exc_info=True)

    def _note_wake(self, payload: Dict[str, Any], text: str) -> None:
        """One row of wake evidence for this turn (``backend.voice.wake_evidence``):
        its outcome, the input's profile and the decoder's wake-phrase
        readings -- no words. Off the loop; never delays or fails the turn."""
        from backend.voice import wake_evidence as we
        outcome = (we.NAMED if addressed_agent(text) is not None else
                   we.UNREQUIRED if not wake_required() else
                   we.FOLLOWUP if self.engaged() else we.IGNORED)
        self._spawn(we.note(outcome, profile=self.asr_profile,
                            device=self.input_device.key if self.input_device else None,
                            weight=self.asr_weight, bias=payload.get("bias")))

    def _record(self, uid: str, text: str, outcome: str, **extra: Any) -> None:
        if uid in self._superseded:
            extra["superseded_by"] = self._superseded[uid]
        self.turns.append({"utterance_id": uid, "text": text, "outcome": outcome, **extra})
        del self.turns[:-64]


#: Why a turn has no voice sample, in words (jarvis-audiod's reasons,
#: Ears.VoiceSampleMissing).
_MISSING_REASONS = {
    "raw_before_tap_start": "the turn began before the raw tap's first frame (the tap had just started)",
    "raw_overwritten": "the raw ring overwrote the turn before it was read",
    "raw_tap_behind": "the raw tap stopped delivering before the turn's end",
    "raw_tap_silent": "the raw tap has delivered nothing",
    "raw_wait_timeout": "the raw feed is too far behind to wait for",
    "slice_misaligned": "the raw audio cut for the turn holds the room, not the speech: not scored",
    "sample_faint": "the turn was found in the raw audio, too faint over the room to score",
    "no_processed_time": "the processed tap has no time for the turn",
    "empty_span": "the turn is empty on the raw tap",
}

#: The reasons that are a judgement of the sound, not a fault of a tap: most
#: such turns are a sound in the room with no words in it (live 2026-12-31: 11
#: of 11), so they warn only when the turn has words.
_NO_SPEECH_REASONS = frozenset({"slice_misaligned", "sample_faint"})


def _missing_said(reason: str, payload: Dict[str, Any]) -> str:
    """The daemon's reason, and only the evidence it sent for it -- a value
    the daemon did not measure is not said (it printed "raw tap behind None
    ms" for every raw_lost, 2026-11-25 13:15)."""
    said = [_MISSING_REASONS.get(reason, reason)]
    for key, fmt in (("lost_frames", "{:.0f} frames lost"), ("raw_behind_ms", "{:.0f} ms short"),
                     ("read_lag_ms", "read {:.0f} ms after the turn ended"), ("ring_s", "the ring holds {:.1f} s")):
        value = payload.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            said.append(fmt.format(value))
    return said[0] + (f" ({', '.join(said[1:])})" if len(said) > 1 else "")


def _num(v: Any) -> str:
    return f"{v:.3f}" if isinstance(v, (int, float)) and not isinstance(v, bool) else str(v)


def _figure(v: Any) -> Optional[float]:
    """*v* as a finite number, else None (a JSON null, a string, NaN)."""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v in (float("inf"), float("-inf")):
        return None
    return round(float(v), 4)


def _timing(v: Any) -> Optional[Dict[str, float]]:
    """The daemon's learned turn timing as it came with a turn (``turn_timing``
    on ``turn_end``): its numeric figures, whatever the daemon names them --
    the daemon owns that vocabulary. None when it sent none (an older daemon)."""
    if not isinstance(v, dict):
        return None
    out = {str(k): f for k, f in ((k, _figure(x)) for k, x in v.items()) if f is not None}
    return out or None


def _engage_model_pin() -> None:
    """A voice surface is live: the speaker model is loaded, locked and kept
    warm from now on (idempotent). NEVER raises."""
    try:
        from backend.voice_unlock.model_pinning import get_voice_model_pin
        get_voice_model_pin().engage()
    except Exception:  # noqa: BLE001 -- verification reports itself as not ready
        logger.debug("[VoiceLoop] speaker model not pinned", exc_info=True)


def _model_pin_status() -> Dict[str, Any]:
    try:
        from backend.voice_unlock.model_pinning import get_voice_model_pin
        return get_voice_model_pin().status()
    except Exception:  # noqa: BLE001
        return {}


def _dsp_status() -> Dict[str, Any]:
    try:
        from backend.audio import dsp_core
        return dsp_core.status()
    except Exception:  # noqa: BLE001
        return {}


def _tap_shadow_status() -> Dict[str, Any]:
    try:
        from backend.voice_unlock.tap_shadow import get_tap_shadow
        return get_tap_shadow().status()
    except Exception:  # noqa: BLE001
        return {}


#: Where the command processor every turn hands its words to lives: 10,489
#: lines whose import and construction held the loop inside the first spoken
#: turn (2026-11-25 22:24:49, 1.48 s). Built once, off the loop, from
#: ``install`` (``_processor_build``): ``ready`` once built, ``building``
#: (the task) while it is.
_PROCESSOR_MODULE = "backend.api.unified_command_processor"
_PROCESSOR: Dict[str, Any] = {}


async def _build_processor() -> Any:
    """The command processor: its module imported on the import worker and
    the processor constructed on an offload thread (``async_offload``)."""
    from backend.core.async_offload import call_off_loop, import_off_loop

    get_unified_processor = await import_off_loop(_PROCESSOR_MODULE, "get_unified_processor")
    processor = await call_off_loop(get_unified_processor)
    _PROCESSOR["ready"] = processor
    return processor


def _processor_build() -> "asyncio.Task[Any]":
    """The build of the processor on the running loop: the one in flight or
    done, or a new one when there is none -- or the last was cancelled,
    failed, or ran on another (closed) loop. Raises RuntimeError with no
    running loop."""
    loop = asyncio.get_running_loop()
    task = _PROCESSOR.get("building")
    if task is None or task.get_loop() is not loop or (
            task.done() and (task.cancelled() or task.exception() is not None)):
        task = loop.create_task(_build_processor())
        _PROCESSOR["building"] = task
    return task


class _ProcessorBeingBuilt:
    """The command processor while ``install``'s build of it is still under
    way: a turn's command waits for the build (its own task) instead of the
    loop importing and constructing it -- or waiting on the import worker's
    lock for the same module. A command cancelled while waiting leaves the
    build running for the next one; a build that failed fails this command
    (the turn says so) and is begun again by the next."""

    def __init__(self, build: "asyncio.Task[Any]") -> None:
        self._build = build

    async def process_command(self, *args: Any, **kwargs: Any) -> Any:
        processor = await asyncio.shield(self._build)
        return await processor.process_command(*args, **kwargs)


def _default_processor() -> Any:
    """The command processor a turn uses when the loop was given none: the
    one built off the loop, or -- while it is still being built -- a stand-in
    whose command waits for it. Never imports or constructs on the event
    loop; with no running loop (nothing to hold) it is built here."""
    ready = _PROCESSOR.get("ready")
    if ready is not None:
        return ready
    try:
        build = _processor_build()
    except RuntimeError:                       # no event loop on this thread
        import importlib
        ready = importlib.import_module(_PROCESSOR_MODULE).get_unified_processor()
        _PROCESSOR["ready"] = ready
        return ready
    return _ProcessorBeingBuilt(build)


async def _prepare_processor() -> None:
    """Build the command processor now, before the first turn needs it.
    NEVER raises: a processor not built here is built by the first turn,
    still off the loop (``_default_processor``)."""
    began = time.monotonic()
    try:
        await asyncio.shield(_processor_build())
        logger.info("[VoiceLoop] command processor ready (built off the loop in %.1fs)",
                    time.monotonic() - began)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001
        logger.warning("[VoiceLoop] command processor not built ahead of the first turn", exc_info=True)


def reference_said(ref: Optional[Dict[str, Any]]) -> str:
    """The mouth's state behind an onset's reference (the daemon's
    ``Mouth.referenceTrace``), for the double-talk line: "" when the daemon
    did not report it. A window with no reference while JARVIS was audible
    (``audible_now``, ``played_ms``) is a different fault from one where he
    had stopped (``since_audible_ms``, no track: playback rate 0).
    2026-11-30 09:08:04 was decided "no reference" mid-sentence and nothing
    said which."""
    if not ref:
        return ""
    def flag(key: str) -> str:
        v = ref.get(key)
        return "-" if v is None else ("y" if v else "n")

    def ms(key: str) -> str:
        v = _figure(ref.get(key))
        return "-" if v is None else f"{v:.0f}ms"
    return (" | ref: audible=%s playing=%s paused=%s rate=%s tracks=%s/%s rendered=%s played=%s left=%s "
            "silent_for=%s anchor=%s@%s of %s latency=%s" % (
                flag("audible_now"), flag("playing"), flag("paused"), ref.get("playback_rate", "-"),
                ref.get("tracks", "-"), ref.get("retired", "-"), flag("render_done"), ms("played_ms"),
                ms("left_ms"), ms("since_audible_ms"), flag("anchor_playing"), ms("anchor_lead_ms"),
                ref.get("anchors", "-"), ms("output_latency_ms")))


def _num_or_none(value: Any) -> Optional[float]:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


async def _warm_first_turn() -> None:
    """What the first spoken turn would otherwise load while the user waits
    (2026-11-12 01:29: the spatial router's embedding model loaded inside the
    turn, 1.3 s; the planner's abilities and the model catalog before the
    first brain call). Off the event loop; NEVER raises."""
    from backend.core.spatial.router import warm as warm_spatial
    from backend.core.voice_two_brain import warm as warm_brains

    for name, step in (("spatial router", warm_spatial), ("two brains", warm_brains)):
        try:
            began = time.monotonic()
            await step()
            logger.info("[VoiceLoop] first turn warmed: %s in %.1fs", name, time.monotonic() - began)
        except Exception:  # noqa: BLE001 -- unwarmed is only slower
            logger.debug("[VoiceLoop] %s not warmed", name, exc_info=True)


def install(link: Any, *, processor: Any = None, matcher: Any = None) -> VoiceLoop:
    """Wire a :class:`~backend.audio.mac_audio_link.AudioDaemonLink` to a
    voice loop whose lines are spoken by that daemon."""
    async def speak(key: str, text: str) -> bool:
        return bool(await link.speak(key, text))

    loop = VoiceLoop(speak=speak, processor=processor, matcher=matcher)
    if processor is None:
        # The command processor every turn uses, built now -- off the loop --
        # rather than imported and constructed on it by the first turn.
        loop._spawn(_prepare_processor())
    # Spending that can wait (the self-development engine's, a benchmark's)
    # does not start while this loop says a live session is under way.
    from backend.core import spend_pools
    spend_pools.live_signal(loop.session_active)
    base = getattr(link, "_config", None) or (lambda: {})
    link._config = lambda: {**base(), **loop.extra_config()}

    async def reconfigure() -> Any:
        return await link.send({"type": "configure", "config": link._config()})
    loop.reconfigure = reconfigure
    for wired, offered in (("barge_verdict", "barge_in_verdict"), ("restart_reply", "audio_restart_reply"),
                           ("stop_line", "stop")):
        if hasattr(link, offered):
            setattr(loop, wired, getattr(link, offered))
    if hasattr(link, "cue"):
        # The daemon plays a turn's non-verbal cue (``progress_feedback``).
        from backend.core import progress_feedback

        async def play_cue(kind: str, request_id: str) -> bool:
            return bool(await link.cue(request_id, kind))
        progress_feedback.cue_player(play_cue)

    async def on_frame(f: Any) -> None:
        await loop.handle(f.type, f.payload, f.binary)

    link.on("*", on_frame)
    try:
        # The phrases the daemon's recogniser is biased toward (wake words,
        # apps, aliases), kept current from the daemon's own events.
        from backend.voice.asr_context import install as install_asr_context
        loop.asr_context = install_asr_context(link, engagement=loop.engagement)
    except Exception:  # noqa: BLE001 -- recognition still works unbiased
        logger.warning("[VoiceLoop] ASR context registry not installed", exc_info=True)
    try:
        # What a speaker can still be in the middle of saying: the daemon
        # reads it from its own transcript when it decides a turn has ended.
        from backend.voice.turn_lexicon import install as install_turn_lexicon
        loop.turn_lexicon = install_turn_lexicon(link)
    except Exception:  # noqa: BLE001 -- turns still end, on sound alone
        logger.warning("[VoiceLoop] turn lexicon not installed", exc_info=True)
    try:
        # The voice authority's boot hook (``VoiceIdentity.warm``: whose voice
        # it checks for, the voiceprint projection, the impostor inbox) was
        # reached only through the HUD's consent bridge, so a launch whose
        # voice surface is this daemon never followed the inbox and every
        # ``enroll_voiceprint impostors`` batch sat unscored. This loop is a
        # voice surface in its own right; it boots the authority too
        # (idempotent; the model itself still loads on first need).
        from backend.hud.voice_identity import get_voice_identity
        loop._spawn(get_voice_identity().warm())
    except Exception:  # noqa: BLE001 -- verification reports itself as not ready
        logger.warning("[VoiceLoop] voice authority not booted", exc_info=True)
    # The microphone is open from here on: the speaker model must be in RAM
    # before the first voice needs it, not loaded during that turn.
    _engage_model_pin()
    loop._spawn(_warm_first_turn())
    # The DSP extension this loop's samples are converted by: built by the
    # kernel when its sources changed (off the boot path), loaded when there.
    from backend.audio import dsp_core
    loop._spawn(dsp_core.ensure_native())
    return loop


__all__ = ["EVENTS", "HeardTracker", "VoiceLoop", "install", "pcm_f32le_to_wav16"]

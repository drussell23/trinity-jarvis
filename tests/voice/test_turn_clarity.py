"""The microphone is blamed only for what was measured of it."""
from __future__ import annotations

import asyncio
import io
import types
import wave

import pytest

from backend.core import policy_file
from backend.core.command_identity import Utterance
from backend.voice import recognition as rec
from backend.voice import second_hearing as sh
from backend.voice import turn_clarity as tc

R = tc.TurnFailureReason
CLEAR = {"snr_db": 54.0}


def wav(*samples: int, width: int = 2) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1), w.setsampwidth(width), w.setframerate(16000)
        w.writeframes(b"".join(int(s).to_bytes(width, "little", signed=True) for s in samples))
    return out.getvalue()


QUIET = wav(*[100] * 200)


def test_clear_sound_is_never_blamed_for_unsure_words():
    """2027-01-01 02:01: 54 dB over the room, nothing lost -- and "the mic was shaky"."""
    c = tc.judge(CLEAR, QUIET, 0)
    assert (c.reason, c.snr_db, c.clip_ratio, c.drops) == (R.RECOGNITION_AMBIGUOUS, 54.0, 0.0, 0)
    assert "it was clear (54 dB over the room" in c.note() and "Never say or suggest that the microphone" in c.note()
    assert c.metrics() == {"clarity": "recognition_ambiguous", "clip_ratio": 0.0, "capture_gaps": 0}


@pytest.mark.parametrize("acoustics, audio, drops, reason, said", [
    ({"snr_db": 9.9}, QUIET, 0, R.LOW_SNR, "only 10 dB over the noise"),
    (CLEAR, wav(*[32767] * 3, *[0] * 197), 0, R.CLIPPED, "1.5% of it was too loud"),
    (CLEAR, wav(*[-32767] * 3, *[0] * 197), 0, R.CLIPPED, "too loud"),
    (CLEAR, QUIET, 1, R.AUDIO_LOST, "broke off 1 time(s)"),
])
def test_measured_damage_is_said_as_what_it_was(acoustics, audio, drops, reason, said):
    c = tc.judge(acoustics, audio, drops)
    assert c.reason is reason and said in c.note() and "say this and nothing else" in c.note()


def test_a_figure_at_its_bound_is_within_it():
    assert tc.judge({"snr_db": 10.0}, wav(*[32767] * 2, *[0] * 198), 0).reason is R.RECOGNITION_AMBIGUOUS


@pytest.mark.parametrize("acoustics", [None, {}, {"snr_db": None}, {"snr_db": True}, {"snr_db": "loud"}])
def test_what_was_not_measured_is_not_claimed(acoustics):
    c = tc.judge(acoustics, None, 0)
    assert c.reason is R.UNMEASURED and c.clip_ratio is None
    assert "not known" in c.note() and "Never say or suggest" in c.note()


@pytest.mark.parametrize("audio", [b"", None, b"not a wav", wav(1, 2, width=3), wav()])
def test_audio_that_cannot_be_read_is_not_measured(audio):
    assert tc.clip_ratio(audio, 0.999) is None


@pytest.mark.parametrize("over", [{"clip_level": 0}, {"clip_level": 1.1}, {"max_clip_ratio": 2}, {"max_clip_ratio": -1},
                                  {"max_drop_count": -1}, {"min_snr_db": "x"}])
def test_a_policy_that_does_not_hold_claims_nothing(monkeypatch, over):
    shipped = policy_file.section("turn_clarity")
    monkeypatch.setattr(policy_file, "section", lambda n: {**shipped, **over})
    assert tc.policy() is None and tc.judge(CLEAR, QUIET, 5).reason is R.UNMEASURED


def test_the_bounds_of_a_policy_hold(monkeypatch):
    shipped = policy_file.section("turn_clarity")
    monkeypatch.setattr(policy_file, "section", lambda n: {**shipped, "clip_level": 1, "max_clip_ratio": 1,
                                                           "max_drop_count": 0})
    assert tc.policy() is not None


def test_a_fault_claims_nothing(monkeypatch):
    monkeypatch.setattr(tc, "_reason", lambda *a: 1 / 0)
    assert tc.judge(CLEAR, QUIET, 0) == tc.Clarity(R.UNMEASURED)


def test_the_note_reaches_the_brains_with_how_the_request_did():
    c = tc.judge(CLEAR, QUIET, 0)
    assert c.note() in Utterance(client="t", spoken=True, clarity=c).channel_note()


# -- which turns are judged ----------------------------------------------------------------------

def _gate(confidence: float, **acoustics) -> sh.Outcome:
    found = dict(sh.policy(), cold_min_word_confidence=0.4)
    heard = rec.Recognition((rec.Word("jar", confidence, confidence),), confidence, confidence)
    gate = sh.gate(heard, acoustics, found, [])
    return sh.Outcome(gate.escalate, reason=gate.reason)


def test_only_an_unsure_turn_is_judged():
    assert _gate(0.3, snr_db=54.0).unsure and _gate(0.3, snr_db=54.0).escalated
    faint = _gate(0.3, snr_db=3.0)
    assert faint.unsure and not faint.escalated
    assert not _gate(0.9, snr_db=54.0).unsure and not _gate(0.9, snr_db=3.0).unsure and not _gate(0.9).unsure


def _with_doubt(gaps, heard_at, unsure=True):
    from backend.audio.mac_voice_loop import VoiceLoop
    utt = Utterance(client="t", spoken=True, audio=QUIET, acoustics=dict(CLEAR))
    return VoiceLoop._with_doubt(types.SimpleNamespace(_gaps=gaps), utt, sh.Outcome(unsure),
                                 types.SimpleNamespace(reading=None), heard_at)


def test_only_gaps_while_the_turn_was_said_count_against_it():
    assert _with_doubt([1.0, 2.0], 5.0).clarity.reason is R.RECOGNITION_AMBIGUOUS
    assert _with_doubt([1.0, 5.0, 6.0], 5.0).clarity.drops == 2
    assert _with_doubt([6.0], None).clarity.drops == 0
    assert _with_doubt([6.0], 5.0, unsure=False).clarity is None


def test_the_loop_keeps_when_the_capture_lost_audio():
    from tests.audio.test_mac_voice_loop import Proc, loop_with

    async def go():
        loop, _ = loop_with(Proc())
        await loop.handle("capture_gap", {"lost_frames": 480})
        return list(loop._gaps)
    assert len(asyncio.run(go())) == 1

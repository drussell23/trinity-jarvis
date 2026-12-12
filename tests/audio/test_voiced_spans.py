"""A voice sample says where the speaker was speaking (live 2026-11-28: a
refused sample was 84% silence -- 0.37 s of voice in 2.3 s -- and a 1 s window
cut from the onset held ~0.5 s of the recogniser's pre-roll).

``jarvis-audiod`` reports each sample's ``voiced_spans`` from the turn's own
speech decisions (``Ears.voicedRuns``); the voice loop keeps them as ranges of
the WAV it scores (``mac_voice_loop.voiced_spans``: shifted when that is the
clean tail) on the turn's ``Utterance.voiced_spans``. None is "not said" (an
older daemon, a relayed sample); () is "no voice in it".
"""
from __future__ import annotations

import asyncio
from typing import Any, List

import pytest

from backend.audio import mac_voice_loop as mvl
from backend.core.command_identity import command_utterance
from tests.audio.test_every_turn_judged import Proc, Voice, _clean, in_conversation, pcm, settle, world  # noqa: F401

CLEAN = {"coherent_fraction": 0.0, "basis": "no_reference"}


@pytest.mark.parametrize("payload,samples,basis,want", [
    ({"voiced_spans": [[100, 900], [1200, 1500]]}, 1600, "", ((100, 900), (1200, 1500))),
    ({"voiced_spans": [[100, 900], [1200, 1700]]}, 1600, "", ((100, 900), (1200, 1600))),          # clipped
    ({"voiced_spans": []}, 1600, "", ()),                                                             # no voice
    ({}, 1600, "", None),                                                                             # not said
    ({"voiced_spans": "0-900"}, 1600, "", None),
    ({"voiced_spans": [[100, 900, 3]]}, 1600, "", None),
    ({"voiced_spans": [[True, 900]]}, 1600, "", None),
    ({"voiced_spans": [[100.0, 900]]}, 1600, "", None),
    # The clean tail is scored from clean_from_sample: the ranges move with it.
    ({"voiced_spans": [[100, 900], [1200, 1500]], "clean_from_sample": 1000}, 1600, "clean_tail", ((200, 500),)),
    ({"voiced_spans": [[100, 900]], "clean_from_sample": 1000}, 1600, "no_reference", ((100, 900),)),
    # The clean tail is shorter by the shift: clipped to ITS length.
    ({"voiced_spans": [[1200, 1700]], "clean_from_sample": 1000}, 1600, "clean_tail", ((200, 600),)),
    ({"voiced_spans": [[500, 500], [600, 700]]}, 1600, "", ((600, 700),)),                           # empty: dropped
    ({"voiced_spans": {"a": 1}}, 1600, "", None),
    ({"voiced_spans": 7}, 1600, "", None),
])
def test_the_daemons_spans_become_ranges_of_the_scored_audio(payload: Any, samples: int, basis: str, want: Any) -> None:
    assert mvl.voiced_spans(payload, samples, basis) == want


def test_a_bad_shift_is_unsaid_not_no_voice() -> None:
    assert mvl.voiced_spans({"voiced_spans": [[0, 10]], "clean_from_sample": "x"}, 100, "clean_tail") is None


def test_the_turns_utterance_carries_its_samples_spans(monkeypatch: pytest.MonkeyPatch, _clean: Any) -> None:
    seen: List[Any] = []

    class Seeing(Voice):
        async def identify(self, audio: Any, sample: str = "") -> Any:
            u = command_utterance.get()
            seen.append(getattr(u, "voiced_spans", "no utterance"))
            return await super().identify(audio, sample)

    async def go() -> None:
        voice, proc = Seeing("verified", 0.95), Proc()
        vl, _ = world(monkeypatch, voice, proc)
        in_conversation(vl)
        await vl.handle("speech_start", {"utterance_id": "u1"})
        await vl.handle("voice_sample", {"utterance_id": "u1", "sample_rate": 16000, "contamination": CLEAN,
                                         "voiced_spans": [[160, 1440]],
                                         "acoustics": {"snr_db": 23.456, "ambient_db": -61.0, "junk": "x"}}, pcm())
        assert vl._samples["u1"].voiced == ((160, 1440),)
        assert vl._utterance_of(vl._samples["u1"]).sample_acoustics == {"snr_db": 23.46, "ambient_db": -61.0}
        # Clipped to the sample's own length (1600 samples of float32).
        await vl.handle("voice_sample", {"utterance_id": "u9", "sample_rate": 16000, "contamination": CLEAN,
                                         "voiced_spans": [[160, 2400]]}, pcm())
        assert vl._samples["u9"].voiced == ((160, 1600),)
        vl._drop_sample("u9")
        assert vl._utterance_of(vl._samples["u1"]).voiced_spans == ((160, 1440),)
        await vl.handle("turn_end", {"utterance_id": "u1", "text": "open my notes"})
        await settle()
    asyncio.run(go())
    assert seen and all(s == ((160, 1440),) for s in seen)


def test_a_relayed_sample_says_nothing_of_its_spans(monkeypatch: pytest.MonkeyPatch, _clean: Any) -> None:
    async def go() -> None:
        vl, _ = world(monkeypatch, Voice("verified", 0.95), Proc())
        wav = mvl.pcm_f32le_to_wav16(pcm(), 16000)
        await vl.handle("voice_sample", {"utterance_id": "r1", "sample_rate": 16000, "contamination": CLEAN,
                                         "wav": wav, "voiced_spans": [[0, 10]]}, b"")
        assert vl._samples["r1"].voiced is None and vl._utterance_of(vl._samples["r1"]).voiced_spans is None
        assert vl._utterance_of(vl._samples["r1"]).sample_acoustics == {}
        assert vl._utterance_of(None).voiced_spans is None and vl._utterance_of(None).sample_acoustics == {}
    asyncio.run(go())


def test_the_daemon_sends_the_field_the_loop_reads() -> None:
    """The one boundary: jarvis-audiod's voice_sample frame names the field ``voiced_spans`` reads."""
    from pathlib import Path
    daemon = (Path(__file__).resolve().parents[2] / "JARVIS-Apple/JARVISKit/Sources/JARVISAudio/AudioDaemon.swift")
    source = daemon.read_text(encoding="utf-8")
    assert '"voiced_spans": v.voicedSpans' in source and '"acoustics": Self.json(v.acoustics)' in source

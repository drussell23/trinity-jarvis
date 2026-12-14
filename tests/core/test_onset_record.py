"""A barge-in onset's "not the owner" acts only where its own record shows it.

2026-11-30 (supervisor-20261130-082521.log): the onset match said "not the
owner" 42 times; 38 of those onsets became turns the owner's full voice
verified. Acted on, each would have dropped the owner's turn (enforce),
resumed JARVIS over them (a paused onset), or taught the daemon their voice as
echo. ``onset_record`` pairs every measured onset with the turn's full check;
``voice_gate.barge_in_match`` lets a rejection stand only where that record
shows, by its 95 % upper bound, that rejections are within the owner-refused
cap of the onset's calibration level.
"""
from __future__ import annotations

import asyncio
import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, List

import pytest

from backend.core import onset_record as rec
from backend.core import voice_gate as vg
from backend.core.command_identity import Utterance


@pytest.fixture(autouse=True)
def _fresh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setenv("JARVIS_VOICEPRINT_DIR", str(tmp_path / "vp"))
    monkeypatch.delenv("JARVIS_VOICE_MAX_FRR_READ", raising=False)
    monkeypatch.delenv("JARVIS_VOICE_MAX_FRR_ACT", raising=False)
    from backend.voice_unlock import voiceprint_ledger
    voiceprint_ledger.reset_voiceprint_ledger()
    rec.forget_cache()
    yield tmp_path
    rec.forget_cache()


CH = "jarvis-audiod@built_in:78ed492ad564"


def keep(n_owner: int, n_not: int, channel: str = CH) -> None:
    for _ in range(n_owner):
        rec.observe(channel, False, rec.OWNER)
    for _ in range(n_not):
        rec.observe(channel, False, rec.NOT_OWNER)


# -- the record ------------------------------------------------------------------------------------

def test_a_decided_pair_is_kept_per_channel_privately_and_survives_a_restart() -> None:
    assert rec.observe(CH, False, rec.OWNER) == rec.Tally(1, 1, 0, 0)
    assert rec.observe(CH, False, rec.NOT_OWNER) == rec.Tally(2, 1, 0, 0)
    assert rec.observe(CH, True, rec.NOT_OWNER) == rec.Tally(2, 1, 1, 1)
    assert rec.observe(CH, True, rec.OWNER) == rec.Tally(2, 1, 2, 1)
    assert rec.observe("other@usb:1", False, rec.NOT_OWNER) == rec.Tally(1, 0, 0, 0)
    where = rec.path()
    assert stat.S_IMODE(os.stat(where).st_mode) == 0o600
    on_disk = json.loads(where.read_text())
    assert on_disk["schema"] == rec.SCHEMA and set(on_disk["channels"]) == {CH, "other@usb:1"}
    rec.forget_cache()                                         # a new process reads the file
    assert rec.tally(CH) == rec.Tally(2, 1, 2, 1)
    assert rec.status()["other@usb:1"] == {"rejected": 1, "rejected_owner": 0, "accepted": 0,
                                           "accepted_not_owner": 0}


@pytest.mark.parametrize("measured, concluded", [
    (None, rec.OWNER), (False, None), (True, None), (False, "uncertain"),
])
def test_an_undecided_pair_is_not_evidence(measured: Any, concluded: Any) -> None:
    assert rec.observe(CH, measured, concluded) is None
    assert rec.tally(CH) == rec.Tally()
    assert not rec.path().exists()


def test_each_record_location_is_its_own(tmp_path: Path) -> None:
    a, b = tmp_path / "a" / rec.NAME, tmp_path / "b" / rec.NAME
    rec.observe(CH, False, rec.OWNER, where=a)
    assert rec.tally(CH, where=b) == rec.Tally()                    # not the other file's counts
    assert rec.tally(CH, where=a) == rec.Tally(1, 1, 0, 0)


def test_no_channel_keeps_nothing() -> None:
    assert rec.observe("", False, rec.OWNER) is None


def test_an_unreadable_or_foreign_record_starts_anew_without_raising() -> None:
    where = rec.path()
    where.parent.mkdir(parents=True, exist_ok=True)
    where.write_text("{not json")
    assert rec.tally(CH) == rec.Tally()
    rec.forget_cache()
    where.write_text(json.dumps({"schema": "something_else.9", "channels": {CH: {"rejected": 5}}}))
    assert rec.tally(CH) == rec.Tally()
    rec.forget_cache()
    where.write_text(json.dumps({"schema": rec.SCHEMA, "channels": {CH: {"rejected": "x"}, "b": {"rejected": 2,
                                                                     "rejected_owner": -4, "junk": 1}}}))
    assert rec.tally(CH) == rec.Tally() and rec.tally("b") == rec.Tally(2, 0, 0, 0)


def test_a_record_that_cannot_be_written_costs_the_pair_not_the_turn(tmp_path: Path) -> None:
    blocked = tmp_path / "a_file"
    blocked.write_text("")
    assert rec.observe(CH, False, rec.OWNER, where=blocked / "onset_record.json") is None


@pytest.mark.parametrize("standing, concluded", [
    (vg.Standing.VERIFIED_OWNER, rec.OWNER), (vg.Standing.CONFIRMED_REJECTED, rec.NOT_OWNER),
    (vg.Standing.UNCERTAIN_OR_MISSING, None), (vg.Standing.INSUFFICIENT_SPEECH, None), (None, None),
])
def test_what_a_full_check_concluded(standing: Any, concluded: Any) -> None:
    assert rec.concluded_from(standing) == concluded


# -- when a rejection may act ----------------------------------------------------------------------

def test_without_an_owner_refused_cap_rejections_stay_advisory() -> None:
    keep(0, 500)
    s = rec.rejection_standing(CH, "read")
    assert not s.decisive and "JARVIS_VOICE_MAX_FRR_READ" in s.said


def test_this_mornings_record_never_acts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVIS_VOICE_MAX_FRR_READ", "0.05")
    keep(38, 4)
    s = rec.rejection_standing(CH, "read")
    assert not s.decisive and s.said.startswith("FAIL")


def test_a_record_too_short_to_show_it_is_not_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVIS_VOICE_MAX_FRR_READ", "0.05")
    s = rec.rejection_standing(CH, "read")
    assert not s.decisive and s.said.startswith("NOT SHOWN")          # none measured
    keep(0, 10)
    s = rec.rejection_standing(CH, "read")
    assert not s.decisive and "at least" in s.said


def test_enough_rejections_none_of_them_the_owner_act(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.voice_unlock.biometric_readiness import samples_to_show
    monkeypatch.setenv("JARVIS_VOICE_MAX_FRR_READ", "0.05")
    need = samples_to_show(0.05)
    keep(0, need - 1)
    assert not rec.rejection_standing(CH, "read").decisive
    keep(0, 1)
    s = rec.rejection_standing(CH, "read")
    assert s.decisive and s.said.startswith("PASS")
    assert not rec.rejection_standing("another@usb:2", "read").decisive   # per channel


def test_the_act_level_has_the_operators_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.voice_unlock.biometric_readiness import samples_to_show
    keep(0, samples_to_show(0.05))
    assert rec.rejection_standing(CH, "act").decisive                   # 5 % by the 2026-11-09 decision
    assert not rec.rejection_standing(CH, "read").decisive               # none set for read


def test_a_record_that_cannot_be_judged_is_advisory(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*a: Any, **k: Any) -> Any:
        raise OSError("disk")
    monkeypatch.setattr(rec, "tally", boom)
    monkeypatch.setenv("JARVIS_VOICE_MAX_FRR_READ", "0.05")
    s = rec.rejection_standing(CH, "read")
    assert not s.decisive and "OSError" in s.said


# -- the onset match ----------------------------------------------------------------------------

@dataclass
class Ident:
    verdict: str
    confidence: float
    speaker: str = "speaker_primary"
    detail: str = ""
    spoken_reason: str = ""


class Voice:
    def __init__(self, ident: Ident) -> None:
        self.ident = ident

    def enrolled_speaker(self) -> str:
        return "speaker_primary"

    async def identify(self, audio: Any, sample: str = "") -> Ident:
        return self.ident


@pytest.fixture
def pinned(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VBI_CONFIDENT_THRESHOLD", "0.85")
    monkeypatch.setenv("VBI_BORDERLINE_THRESHOLD", "0.75")
    monkeypatch.setenv("VBI_REJECTION_THRESHOLD", "0.60")
    monkeypatch.setenv("JARVIS_VOICE_GATE_MODE", "enforce")


def onset() -> Utterance:
    from backend.core.command_identity import CaptureDevice
    return Utterance(client="jarvis-audiod", audio=b"RIFF", spoken=True,
                     device=CaptureDevice(name="MacBook Pro Microphone", uid="BuiltIn", transport="built_in"))


def test_an_unproven_rejection_is_measured_but_not_acted_on(pinned: None) -> None:
    v = asyncio.run(vg.barge_in_match(b"RIFF", identity=Voice(Ident("rejected", 0.05)), utterance=onset()))
    assert v.measured is False and v.owner is None and not v.drop_turn
    assert "advisory" in v.reason and v.reason.startswith("rejected")


def test_a_proven_rejection_acts(pinned: None, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: List[Any] = []

    def standing(channel: str, level: str) -> rec.Standing:
        asked.append((channel, level))
        return rec.Standing(True, "PASS: shown")
    monkeypatch.setattr(rec, "rejection_standing", standing)
    utt = onset()
    v = asyncio.run(vg.barge_in_match(b"RIFF", identity=Voice(Ident("rejected", 0.05)), utterance=utt))
    assert v.measured is False and v.owner is False and v.drop_turn and "advisory" not in v.reason
    from backend.core.command_identity import voiceprint_channel
    assert asked == [(voiceprint_channel(utt), "read")]                  # the onset's channel, at its level


def test_an_acceptance_or_an_undecided_match_never_asks_the_record(pinned: None,
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rec, "rejection_standing", lambda *a: pytest.fail("asked"))
    v = asyncio.run(vg.barge_in_match(b"RIFF", identity=Voice(Ident("verified", 0.95)), utterance=onset()))
    assert v.owner is True and v.measured is True
    v = asyncio.run(vg.barge_in_match(b"RIFF", identity=Voice(Ident("rejected", 0.6)), utterance=onset()))
    assert v.owner is None and v.measured is None


def test_a_record_that_cannot_be_asked_leaves_the_rejection_advisory(pinned: None,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*a: Any) -> Any:
        raise RuntimeError("no")
    monkeypatch.setattr(rec, "rejection_standing", boom)
    v = asyncio.run(vg.barge_in_match(b"RIFF", identity=Voice(Ident("rejected", 0.05)), utterance=onset()))
    assert v.owner is None and v.measured is False and "RuntimeError" in v.reason


def test_the_live_speaker_level_is_judged_at_act(pinned: None, monkeypatch: pytest.MonkeyPatch) -> None:
    levels: List[str] = []
    monkeypatch.setattr(rec, "rejection_standing", lambda c, lv: levels.append(lv) or rec.Standing(False, "x"))
    monkeypatch.setenv("JARVIS_VOICE_GATE_BARGE_IN_LEVEL", "live_speaker")
    asyncio.run(vg.barge_in_match(b"RIFF", identity=Voice(Ident("rejected", 0.05)), utterance=onset()))
    assert levels == ["act"]
    assert vg.calibration_level(vg.Assurance.SPEAKER) == "read"
    assert vg.calibration_level(vg.Assurance.LIVE_SPEAKER) == "act"


# -- the voice loop keeps each onset against its turn's full check --------------------------------

def test_the_voice_loop_pairs_an_onset_with_the_full_check_of_its_turn(monkeypatch: pytest.MonkeyPatch,
                                                                     caplog: pytest.LogCaptureFixture) -> None:
    """This morning's case: the onset measured "not the owner", the turn's
    full voice verified the owner -- one more rejection that was the owner."""
    import logging
    from backend.audio import mac_voice_loop as mvl
    from backend.audio.echo_calibration import Cutoff
    from backend.core.command_identity import CaptureDevice, voiceprint_channel
    monkeypatch.setenv("JARVIS_VOICE_WAKE_REQUIRED", "false")
    from tests.support.paid_stand_ins import no_paid_lane
    no_paid_lane(monkeypatch)
    turns: List[Any] = []

    def settled(utt: Any, **_: Any) -> Any:
        turns.append(utt)
        return vg.SpeakerCheck(utt, None, vg.SpeakerResult(vg.Standing.VERIFIED_OWNER))
    monkeypatch.setattr(vg.SpeakerCheck, "begin", staticmethod(settled))

    class Proc:
        async def process_command(self, text: str, request_id: str = "") -> Any:
            return {"response": "ok"}

    async def matcher(audio: Any) -> vg.BargeInVerdict:
        return vg.BargeInVerdict(None, "rejected 0.11 < 0.22; advisory -- NOT SHOWN", 0.11, measured=False)

    async def go() -> None:
        async def speak(key: str, text: str) -> bool:
            return True
        vl = mvl.VoiceLoop(speak=speak, processor=Proc(), cutoff=lambda: Cutoff(0.1, "default"), matcher=matcher)
        # The microphone the daemon reports: the turn's channel names it.
        vl.input_device = CaptureDevice(name="MacBook Pro Microphone", uid="BuiltInMicrophoneDevice",
                                        transport="built_in", rate=48000)
        await vl.handle("barge_in_candidate", {"barge_id": "b1", "utterance_id": "u1", "stop": "done"}, b"")
        with caplog.at_level(logging.INFO, logger="JARVIS.MacVoiceLoop"):
            await vl.handle("turn_end", {"utterance_id": "u1", "text": "like what what bad boy audio"})
            for _ in range(300):                       # kept, and said (the line follows the write)
                if any("measured not the owner" in r.getMessage() for r in caplog.records):
                    break
                await asyncio.sleep(0.01)
        channel = voiceprint_channel(turns[0])
        assert "@built_in:" in channel                                  # the microphone's own channel
        assert rec.tally(channel) == rec.Tally(1, 1, 0, 0)
        assert any("measured not the owner, the full turn owner" in r.getMessage() for r in caplog.records)
        # A turn with no onset match (nobody talked over JARVIS) adds nothing.
        await vl.handle("turn_end", {"utterance_id": "u2", "text": "what time is it"})
        for _ in range(20):
            await asyncio.sleep(0.01)
        assert rec.tally(channel) == rec.Tally(1, 1, 0, 0)
    asyncio.run(go())

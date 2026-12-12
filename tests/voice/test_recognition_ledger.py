"""What the recogniser nearly heard, kept for turns said to JARVIS (live fix #7a):
only the standings the policy records, scrubbed through the one seam (a turn
that held a secret keeps numbers and no word), owner-only, bounded, and never
in the turn's way. Every secret here is made up."""
from __future__ import annotations

import asyncio
import json
import os
import stat
from pathlib import Path
from typing import Any, Dict, Iterator, List

import pytest

from backend.core import policy_file
from backend.voice import recognition as rec
from backend.voice import recognition_ledger as ledger

POLICY = {"record_standings": ["verified_owner"], "max_records": 3, "max_age_s": 100.0}


def heard(*words: Any) -> rec.Recognition:
    """Words as (text, confidence, [alternative texts]); a word's mean
    confidence is set apart from its least sure token's (1 - confidence) so
    the weakest word is read from the least sure token, not the mean."""
    out = tuple(rec.Word(t, c, 1.0 - c, tuple(rec.Alternative(a, -1.5) for a in alts)) for t, c, alts in words)
    return rec.Recognition(out, 0.75, min(w.confidence for w in out))


REMINDER = heard(("jarvis", 0.99, []), ("had", 0.28, ["set", "sat"]), ("a", 0.9, []),
                 ("reminder", 0.95, []), ("for", 0.8, ["four"]), ("it", 0.4, ["fifteen"]))


def _with_evidence_policy(monkeypatch: pytest.MonkeyPatch, evidence: Dict[str, Any]) -> None:
    """``asr_evidence`` as given; every other section as the real policy holds it
    (the scrubber reads its own)."""
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda name, *a, **k: dict(evidence) if name == "asr_evidence"
                        else real(name, *a, **k))


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    ledger.reset_for_tests()
    path = tmp_path / "asr_evidence" / "turns.json"
    monkeypatch.setattr(ledger, "ledger_path", lambda: path)
    _with_evidence_policy(monkeypatch, POLICY)
    # The voice-loop turns here are unsure ones, which are read in context by
    # the fast brain (D-4.3): no paid lane -- this file is about the ledger.
    from tests.support.paid_stand_ins import no_paid_lane
    no_paid_lane(monkeypatch)
    yield path
    ledger.reset_for_tests()


def test_an_owners_turn_keeps_every_word_its_alternatives_and_the_weakest(_isolated: Path) -> None:
    assert ledger.keep("u1", REMINDER, standing="verified_owner", acoustics={"snr_db": 50.1, "clipped_onset": False},
                       now=1000.0)
    data = json.loads(_isolated.read_text())
    assert data["schema"] == "asr_evidence.1"
    (r,) = data["records"]
    assert r["turn"] == "u1" and r["standing"] == "verified_owner" and r["weakest"] == 1
    assert [w["text"] for w in r["words"]] == ["jarvis", "had", "a", "reminder", "for", "it"]
    assert [a["text"] for a in r["words"][1]["alternatives"]] == ["set", "sat"]
    assert r["words"][5]["alternatives"] == [{"text": "fifteen", "delta_log_prob": -1.5}]
    assert r["acoustics"] == {"snr_db": 50.1, "clipped_onset": False} and r["min_word_confidence"] == 0.28
    assert stat.S_IMODE(os.stat(_isolated).st_mode) == 0o600          # owner only
    assert ledger.records(now=1000.0) == data["records"]


@pytest.mark.parametrize("standing", ["uncertain_or_missing", "confirmed_rejected", "not_a_standing"])
def test_a_turn_not_proven_the_owners_keeps_nothing(_isolated: Path, standing: str) -> None:
    assert not ledger.keep("u1", REMINDER, standing=standing, acoustics={})
    assert not _isolated.exists()


def test_no_recognition_keeps_nothing(_isolated: Path) -> None:
    assert not ledger.keep("u1", None, standing="verified_owner", acoustics={})
    assert not _isolated.exists()


def test_a_turn_that_said_a_secret_keeps_numbers_and_no_word(_isolated: Path) -> None:
    said = heard(("my", 0.9, []), ("pin", 0.9, []), ("is", 0.9, []), ("4391", 0.3, ["4392"]))
    assert ledger.keep("u1", said, standing="verified_owner", acoustics={"snr_db": 40.0}, now=10.0)
    raw = _isolated.read_text()
    assert "4391" not in raw and "4392" not in raw and "pin" not in raw
    (r,) = json.loads(raw)["records"]
    assert r["redacted"] is True and "words" not in r and r["weakest"] == 3 and r["word_count"] == 4


def test_a_secret_only_in_what_it_nearly_heard_is_not_kept_either(_isolated: Path) -> None:
    said = heard(("my", 0.9, []), ("pin", 0.3, ["4391"]))
    from backend.core.voice_memory import scrub
    assert scrub("my pin") == ("my pin", 0)                            # what was said holds no secret on its own
    assert ledger.keep("u1", said, standing="verified_owner", acoustics={}, now=10.0)
    assert "4391" not in _isolated.read_text()
    assert json.loads(_isolated.read_text())["records"][0]["redacted"] is True


def test_text_that_cannot_be_read_for_secrets_keeps_no_word(_isolated: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.core import voice_memory
    monkeypatch.setattr(voice_memory, "scrub", lambda text, known=frozenset(): ("", 1))   # the seam's fault answer
    assert ledger.keep("u1", REMINDER, standing="verified_owner", acoustics={}, now=10.0)
    assert "reminder" not in _isolated.read_text()


def test_the_ledger_is_bounded_by_count_and_by_age(_isolated: Path) -> None:
    for i, at in enumerate((10.0, 20.0, 30.0, 40.0)):
        ledger.keep(f"u{i}", REMINDER, standing="verified_owner", acoustics={}, now=at)
    assert [r["turn"] for r in ledger.records(now=40.0)] == ["u1", "u2", "u3"]          # max_records: the oldest went
    assert [r["turn"] for r in ledger.records(now=125.0)] == ["u2", "u3"]               # max_age_s
    ledger.keep("u4", REMINDER, standing="verified_owner", acoustics={}, now=125.0)
    assert [r["turn"] for r in json.loads(_isolated.read_text())["records"]] == ["u2", "u3", "u4"]


def test_a_restart_reads_what_was_kept_and_an_unreadable_file_starts_empty(_isolated: Path) -> None:
    ledger.keep("u1", REMINDER, standing="verified_owner", acoustics={}, now=10.0)
    ledger.reset_for_tests()
    assert [r["turn"] for r in ledger.records(now=10.0)] == ["u1"]
    _isolated.write_text("not json")
    ledger.reset_for_tests()
    assert ledger.records(now=10.0) == []
    assert ledger.keep("u2", REMINDER, standing="verified_owner", acoustics={}, now=11.0)
    assert [r["turn"] for r in ledger.records(now=11.0)] == ["u2"]


@pytest.mark.parametrize("bad", [{}, {"record_standings": ["owner"], "max_records": 3, "max_age_s": 1.0},
                                 {"record_standings": ["verified_owner"], "max_records": 0, "max_age_s": 1.0},
                                 {"record_standings": ["verified_owner"], "max_records": 3, "max_age_s": -1}])
def test_a_policy_that_does_not_hold_keeps_nothing_and_says_so_once(_isolated: Path, monkeypatch: pytest.MonkeyPatch,
                                                                    caplog: pytest.LogCaptureFixture, bad: Dict) -> None:
    _with_evidence_policy(monkeypatch, bad)
    with caplog.at_level("WARNING", logger=ledger.logger.name):
        assert not ledger.keep("u1", REMINDER, standing="verified_owner", acoustics={})
        assert not ledger.keep("u2", REMINDER, standing="verified_owner", acoustics={})
    assert not _isolated.exists()
    assert len([r for r in caplog.records if "asr_evidence" in r.getMessage()]) == 1


def test_the_shipped_policy_holds_the_section(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.undo()
    ledger.reset_for_tests()
    found = ledger.policy()
    assert found is not None and found["record_standings"] == frozenset({"verified_owner"})


# -- the voice loop ---------------------------------------------------------------------------

def _payload(text: str) -> Dict[str, Any]:
    return {"utterance_id": "u-rec", "text": text,
            "recognition": {"confidence": 0.8, "min_word_confidence": 0.3, "words": [
                {"text": w, "confidence": 0.3 if w == "had" else 0.9, "mean_confidence": 0.9,
                 "alternatives": [{"text": "set", "delta_log_prob": -1.0}] if w == "had" else []}
                for w in text.split()]},
            "acoustics": {"snr_db": 33.0, "clipped_onset": False}}


def _kept(monkeypatch: pytest.MonkeyPatch, standing: str) -> List[Dict[str, Any]]:
    from backend.core import voice_gate
    seen: List[Dict[str, Any]] = []
    monkeypatch.setattr(ledger, "keep", lambda uid, r, *, standing, acoustics: seen.append(
        {"uid": uid, "words": [w.text for w in r.words], "standing": standing, "acoustics": acoustics}) or True)

    async def answered(self: Any) -> Any:
        return voice_gate.SpeakerResult(voice_gate.Standing(standing), reason="test")
    monkeypatch.setattr(voice_gate.SpeakerCheck, "result", answered)
    return seen


def test_an_addressed_turn_keeps_its_evidence_with_the_speakers_standing(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.audio.test_mac_voice_loop import Proc, loop_with, settle
    seen = _kept(monkeypatch, "verified_owner")

    async def go() -> None:
        vl, _ = loop_with(Proc(sentences=("Done.",)))
        await vl.handle("turn_end", _payload("jarvis had a reminder for it"))
        await settle()
        for t in list(vl._tasks):
            await asyncio.wait_for(t, 5)
    asyncio.run(go())
    assert seen == [{"uid": "u-rec", "words": ["jarvis", "had", "a", "reminder", "for", "it"],
                     "standing": "verified_owner", "acoustics": {"snr_db": 33.0, "clipped_onset": False}}]


def test_the_ledger_is_told_the_standing_the_check_found(monkeypatch: pytest.MonkeyPatch) -> None:
    """Whatever the check answered reaches the ledger as it was (the ledger,
    not the loop, decides what is kept)."""
    from tests.audio.test_mac_voice_loop import Proc, loop_with, settle
    seen = _kept(monkeypatch, "uncertain_or_missing")

    async def go() -> None:
        vl, _ = loop_with(Proc(sentences=("Done.",)))
        await vl.handle("turn_end", _payload("jarvis had a reminder for it"))
        await settle()
        for t in list(vl._tasks):
            await asyncio.wait_for(t, 5)
    asyncio.run(go())
    assert [s["standing"] for s in seen] == ["uncertain_or_missing"]


def test_a_turn_taken_without_being_said_to_jarvis_keeps_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """The follow-up window takes a turn without the name: it runs, but it
    was not said to JARVIS, so nothing of it is kept."""
    import time
    from tests.audio.test_mac_voice_loop import Proc, loop_with, settle
    seen = _kept(monkeypatch, "verified_owner")
    proc = Proc(sentences=("Done.",))

    async def go() -> None:
        vl, _ = loop_with(proc)
        vl._followup_until = time.monotonic() + 60              # a conversation is under way
        await vl.handle("turn_end", _payload("had a reminder for it"))
        await settle()
        for t in list(vl._tasks):
            await asyncio.wait_for(t, 5)
    asyncio.run(go())
    assert proc.seen and seen == []                              # the turn ran; its evidence was not kept

"""Wake evidence: every decided turn leaves a row -- its outcome, the input's
profile, and how close the decoder came to the assistant's name -- and never
the words."""
from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, List

import pytest

from backend.audio import mac_voice_loop as mvl
from backend.audio.echo_calibration import Cutoff
from backend.core import command_cancel as cc
from backend.voice import wake_evidence as we


def bias(*completions: Dict[str, Any]) -> Dict[str, Any]:
    return {"forks": len(completions), "accepted": sum(c["accepted"] for c in completions),
            "rejected": sum(not c["accepted"] for c in completions), "abandoned": 0, "merged": 0,
            "deficits_per_letter": [c["deficit_per_letter"] for c in completions], "completions": list(completions)}


def c(phrase: str, accepted: bool, deficit: float, at: int = 0) -> Dict[str, Any]:
    return {"phrase": phrase, "accepted": accepted, "deficit_per_letter": deficit, "at_token": at,
            "start_frame": 3, "end_frame": 9}


def test_only_the_assistants_wake_phrases_are_read_from_the_report() -> None:
    r = we.readings(bias(c("jarvis", False, 0.8, 1), c("safari", True, 0.1), c("Hey  JARVIS", True, 0.2)))
    assert [x["phrase"] for x in r] == ["jarvis", "hey jarvis"]           # normalised; "safari" is not kept
    assert r[0] == {"kind": we.COMPLETE, "phrase": "jarvis", "accepted": False, "deficit_per_letter": 0.8,
                    "at_token": 1}


def test_a_reading_that_began_a_wake_phrase_is_kept_with_how_far_it_got() -> None:
    b = {"completions": [], "partials": [
        {"prefix": "jar", "letters": 3, "deficit_per_letter": 1.5, "at_token": 1},
        {"prefix": "hey jar", "letters": 6, "deficit_per_letter": 0.9, "at_token": 0},
        {"prefix": "saf", "letters": 3, "deficit_per_letter": 0.2, "at_token": 2},       # not a wake phrase
        {"prefix": "", "letters": 0, "deficit_per_letter": 0.2, "at_token": 0}]}
    r = we.readings(b)
    assert [(x["kind"], x["phrase"], x["progress"]) for x in r] == [
        (we.PARTIAL, "jarvis", 0.5), (we.PARTIAL, "hey jarvis", round(6 / 9, 4))]
    assert all(x["accepted"] is False for x in r)


@pytest.mark.parametrize("bad", [None, "x", {"completions": "x"},
                                 {"completions": [{"phrase": "jarvis", "accepted": "yes", "deficit_per_letter": 1}]},
                                 {"completions": [{"phrase": "jarvis", "accepted": True, "deficit_per_letter": "nan"}]},
                                 {"completions": [{"phrase": "jarvis", "accepted": True,
                                                   "deficit_per_letter": float("inf")}]}])
def test_a_malformed_report_yields_nothing_rather_than_a_guess(bad: Any) -> None:
    assert we.readings(bad) == []


def test_a_row_holds_no_words() -> None:
    r = we.row(we.IGNORED, profile="UID|bluetooth|16000", device="UID", weight=4.5,
               bias=bias(c("jarvis", False, 1.2)), at=1.0)
    assert set(r) == {"schema", "at", "outcome", "profile", "device", "weight_per_token", "reported", "wake"}
    assert r["reported"] is True and r["wake"][0]["deficit_per_letter"] == 1.2
    assert we.row(we.NAMED, profile=None, device=None, weight=None, bias=None)["reported"] is False
    with pytest.raises(ValueError):
        we.row("heard", profile=None, device=None, weight=None, bias=None)


def test_the_file_is_bounded_and_keeps_the_newest(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("JARVIS_WAKE_EVIDENCE_MAX_ROWS", "3")
    f = tmp_path / "w.jsonl"
    for i in range(7):
        we.append(we.row(we.NAMED, profile="p", device="d", weight=1, bias=None, at=float(i)), f)
    rows = we.load(f)
    assert 3 <= len(rows) < 6 and rows[-1]["at"] == 6.0
    assert [r["at"] for r in rows] == sorted(r["at"] for r in rows)


def test_nothing_is_recorded_when_the_limit_is_zero(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("JARVIS_WAKE_EVIDENCE_MAX_ROWS", "0")
    f = tmp_path / "w.jsonl"
    we.append(we.row(we.NAMED, profile="p", device="d", weight=1, bias=None), f)
    assert not f.exists()


def test_a_write_that_fails_never_reaches_the_turn(tmp_path, monkeypatch) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x")
    monkeypatch.setenv("JARVIS_WAKE_EVIDENCE_PATH", str(blocker / "under-a-file.jsonl"))
    asyncio.run(we.note(we.NAMED, profile=None, device=None, weight=None, bias=None))   # no raise


def test_the_summary_counts_misses_per_profile() -> None:
    rows = [we.row(we.NAMED, profile="A", device="a", weight=4.5, bias=bias(c("jarvis", True, 0.3))),
            we.row(we.IGNORED, profile="A", device="a", weight=4.5, bias=bias(c("jarvis", False, 1.1))),
            we.row(we.IGNORED, profile="A", device="a", weight=4.5, bias=bias()),
            we.row(we.IGNORED, profile="A", device="a", weight=4.5,
                   bias={"partials": [{"prefix": "jar", "letters": 3, "deficit_per_letter": 2.0, "at_token": 0}]}),
            we.row(we.FOLLOWUP, profile="B", device="b", weight=2.0, bias=None)]
    s = we.summary(rows)
    assert s["A"]["turns"] == 4 and s["A"]["outcomes"][we.IGNORED] == 3
    assert s["A"]["ignored_near_misses"] == 2
    assert s["A"]["near_miss_deficit_per_letter"]["median"] == 1.1
    assert s["A"]["partial_progress"]["max"] == 0.5
    assert s["B"]["unreported"] == 1
    assert any("ignored turns the decoder also read" in line for line in we.render(s))


# -- the voice loop records at its wake decision ------------------------------


class Proc:
    async def process_command(self, text: str, request_id: str = "") -> Dict[str, Any]:
        return {"response": "Certainly."}


def loop() -> mvl.VoiceLoop:
    async def speak(key: str, text: str) -> bool:
        return True
    return mvl.VoiceLoop(speak=speak, processor=Proc(), cutoff=lambda: Cutoff(0.1, "default"))


async def turn(vl: mvl.VoiceLoop, uid: str, text: str, **extra: Any) -> None:
    await vl.handle("turn_end", {"utterance_id": uid, "text": text, **extra})
    while vl._tasks:
        await asyncio.gather(*list(vl._tasks))


@pytest.fixture
def recorded(monkeypatch) -> List[Dict[str, Any]]:
    cc.reset_cancellation_registry()
    cc.reset_heard_ledger()
    monkeypatch.delenv("JARVIS_VOICE_WAKE_REQUIRED", raising=False)
    monkeypatch.setenv("JARVIS_VOICE_FOLLOWUP_WINDOW_S", "0")
    return []


def test_each_decided_turn_leaves_a_row_with_its_outcome_and_profile(recorded) -> None:
    async def go() -> None:
        vl = loop()
        await vl.handle("status", {"graph": {"input_device": "EarPods", "input_device_uid": "UID-E",
                                             "input_transport": "usb"},
                                   "asr_context": {"profile": "UID-E|usb|48000", "weight_per_token": 4.5}})
        await turn(vl, "u1", "jarvis what time is it", bias=bias(c("jarvis", True, 0.4)))
        await turn(vl, "u2", "hey jar is open notes", bias=bias(c("jarvis", False, 1.3, 1)))
        await turn(vl, "u3", "the car is outside")
    asyncio.run(go())
    rows = we.load()
    assert [r["outcome"] for r in rows] == [we.NAMED, we.IGNORED, we.IGNORED]
    assert {r["profile"] for r in rows} == {"UID-E|usb|48000"} and rows[0]["weight_per_token"] == 4.5
    assert rows[1]["wake"] == [{"kind": we.COMPLETE, "phrase": "jarvis", "accepted": False,
                                "deficit_per_letter": 1.3, "at_token": 1}]
    assert rows[2]["reported"] is False
    text = we.path().read_text()
    assert "open notes" not in text and "car is" not in text and "time is it" not in text


def test_an_unnamed_turn_inside_a_conversation_is_a_follow_up(recorded) -> None:
    """Inside the follow-up window (here, the window the loop opens itself)
    an unnamed turn counts, and is recorded as a follow-up, not a miss."""
    import time as _time
    vl = loop()
    vl._followup_until = _time.monotonic() + 60
    asyncio.run(turn(vl, "u1", "and the other one"))
    assert [r["outcome"] for r in we.load()] == [we.FOLLOWUP]


def test_a_turn_that_needs_no_name_is_recorded_as_such(recorded, monkeypatch) -> None:
    monkeypatch.setenv("JARVIS_VOICE_WAKE_REQUIRED", "false")
    asyncio.run(turn(loop(), "u1", "what time is it"))
    assert [r["outcome"] for r in we.load()] == [we.UNREQUIRED]


def test_recording_never_changes_the_decision(recorded, monkeypatch) -> None:
    """With the ledger unwritable the turn is decided exactly as before."""
    monkeypatch.setenv("JARVIS_WAKE_EVIDENCE_MAX_ROWS", "0")
    vl = loop()
    asyncio.run(turn(vl, "u1", "the car is outside"))
    assert next(t["outcome"] for t in vl.turns if t["utterance_id"] == "u1") == "not_addressed"
    assert we.load() == []


def test_the_cli_prints_the_summary(recorded, capsys) -> None:
    we.append(we.row(we.IGNORED, profile="P", device="d", weight=1, bias=bias(c("jarvis", False, 2.0))))
    assert we.main([]) == 0
    assert "ignored 1" in capsys.readouterr().out
    assert we.main(["--json"]) == 0
    assert json.loads(capsys.readouterr().out)["P"]["ignored_near_misses"] == 1

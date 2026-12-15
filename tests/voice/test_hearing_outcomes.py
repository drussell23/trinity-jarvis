"""D-4.5 Part A: how an unsure hearing turned out, kept as labelled, scrubbed evidence.

Tier A from the confirm-back's answer (confirmed_yes, rejected_no,
rejected_with_correction, expired_or_unrelated); Tier B (implicit_correction)
only from several signals at once -- a short gap, an overlapping hearing, and
a previous turn that was unsure or unfulfilled -- never two ordinary
questions in a row. Owner-only, bounded, off the loop; a record that held a
secret keeps numbers only.
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import stat
import time
import types
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend.core import command_identity as ci
from backend.core import ghost_task, policy_file
from backend.core.bounded_ledger import BoundedLedger
from backend.voice import contextual_arbiter as ca
from backend.voice import hearing_confirm as hc
from backend.voice import hearing_outcomes as ho
from backend.voice import recognition as rec

OUTCOMES = {"max_records": 50, "max_age_s": 1000.0, "implicit_gap_s": 20.0, "implicit_overlap_min": 0.75,
            "implicit_overlap_min_after_cut": 0.6, "snr_band_edges_db": [10, 20, 30], "mic_hash_chars": 12}
EVIDENCE = {"record_standings": ["verified_owner"], "max_records": 50, "max_age_s": 1000.0}
LATTICE = {"lock_min_confidence": 0.9, "wake_junction_words": 2}
OWNER = "verified_owner"


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    ho.reset_for_tests()
    ghost_task.reset_for_tests()
    path = tmp_path / "asr_evidence" / "outcomes.json"
    monkeypatch.setattr(ho, "ledger_path", lambda: path)
    real = policy_file.section
    sections = {"asr_outcomes": OUTCOMES, "asr_evidence": EVIDENCE, "asr_lattice": LATTICE}
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: dict(sections[n]) if n in sections
                        else real(n, *a, **k))
    yield path
    ho.reset_for_tests()
    ghost_task.reset_for_tests()


def heard(*words: Any) -> rec.Recognition:
    out = tuple(rec.Word(t, c, c, tuple(rec.Alternative(a, -1.5) for a in alts)) for t, c, alts in words)
    return rec.Recognition(out, 0.75, min(w.confidence for w in out))


REMINDER = heard(("jarvis", 0.99, []), ("had", 0.6, ["set"]), ("a", 0.97, []), ("reminder", 0.95, []),
                 ("for", 0.8, ["four"]), ("it", 0.3, ["fifteen"]))
DEVICE = ci.CaptureDevice(name="The operator's AirPods", uid="BT-UID-1234", transport="bluetooth")


def reading() -> ca.Reading:
    return ca.Reading("jarvis had a reminder for it", "jarvis set a reminder four fifteen",
                      (ca.Change(1, 1, "had", "set", "alternatives"), ca.Change(4, 5, "for it", "four fifteen",
                                                                               "second_hearing")), 0.8)


def utterance(recognition=REMINDER, **extra) -> ci.Utterance:
    return ci.Utterance(client="mac_voice_loop", spoken=True, recognition=recognition, device=DEVICE,
                        turn_id=extra.pop("turn_id", "u1"), acoustics={"snr_db": 24.0}, **extra)


def evidence(**extra) -> ho.Evidence:
    return dataclasses.replace(ho.evidence_of(utterance(contextual_reading=reading())), **{"standing": OWNER, **extra})


def kept() -> List[Dict[str, Any]]:
    return ho.records()


# -- the shared bounded ledger -----------------------------------------------------------------

def test_the_bounded_ledger_is_owner_only_bounded_and_survives_a_restart(tmp_path):
    path = tmp_path / "l" / "x.json"
    bounds = {"max_records": 2, "max_age_s": 100.0}
    one = BoundedLedger("x.1", lambda: path, lambda: bounds)
    for i, at in enumerate((1000.0, 1001.0, 1002.0)):
        assert one.keep({"at": at, "i": i}, now=1002.0)
    assert [r["i"] for r in one.records(now=1002.0)] == [1, 2]                  # the oldest went first
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert json.loads(path.read_text())["schema"] == "x.1"
    again = BoundedLedger("x.1", lambda: path, lambda: bounds)
    assert [r["i"] for r in again.records(now=1050.0)] == [1, 2]
    assert again.records(now=1101.5) == [{"at": 1002.0, "i": 2}]                 # aged out on read


def test_the_bounded_ledger_refuses_without_bounds_or_a_time_and_reads_a_torn_file_as_empty(tmp_path, caplog):
    import logging
    path = tmp_path / "x.json"
    off = BoundedLedger("x.1", lambda: path, lambda: None)
    with caplog.at_level(logging.DEBUG, logger="backend.core.bounded_ledger"):
        assert off.keep({"at": 1.0}) is False and not path.exists()
        assert off.keep(None) is False and off.keep("junk") is False
    assert caplog.records == []                                       # refused by policy: no fault said
    on = BoundedLedger("x.1", lambda: path, lambda: {"max_records": 5, "max_age_s": 10.0})
    assert on.keep({"no": "time"}) is False and on.keep({"at": True}) is False
    path.write_text("{torn")
    assert BoundedLedger("x.1", lambda: path, lambda: {"max_records": 5, "max_age_s": 10.0}).records() == []
    path.write_text(json.dumps({"records": [{"at": 5.0}, {"at": "x"}, {"at": True}, "junk"]}))
    assert BoundedLedger("x.1", lambda: path, lambda: None).records() == [{"at": 5.0}]


# -- what a turn's hearing was -----------------------------------------------------------------

def test_the_microphone_is_kept_as_its_transport_and_a_hash_never_its_name():
    profile = ho.mic_profile(DEVICE)
    assert profile.startswith("bluetooth:") and len(profile) == len("bluetooth:") + 12
    assert "speaker_primary" not in profile and "BT-UID" not in profile
    assert profile == ho.mic_profile(ci.CaptureDevice(name="renamed", uid="BT-UID-1234", transport="bluetooth"))
    assert ho.mic_profile(None) == "" and ho.mic_profile(ci.CaptureDevice()) == ""


@pytest.mark.parametrize("snr,band", [(5.0, "<10"), (10.0, "10-20"), (24.0, "20-30"), (30.0, ">=30"),
                                      (None, "unknown"), (True, "unknown")])
def test_the_snr_is_banded_by_the_policys_edges(snr, band):
    assert ho.snr_band(snr, [10, 20, 30]) == band
    assert ho.snr_band(12.0, []) == "any"


def test_a_turns_evidence_is_its_lattice_reading_device_and_acoustics():
    ev = ho.evidence_of(utterance(contextual_reading=reading()))
    assert ev.turn == "u1" and ev.heard == "jarvis had a reminder for it"
    assert ev.reading == "jarvis set a reminder four fifteen" and ev.snr_db == 24.0
    assert [(s.heard, s.meant) for s in ev.spans] == [("had", "set"), ("for it", "four fifteen")]
    assert ev.junction == (1, 2) and [s["state"] for s in ev.lattice][:2] == ["locked", "editable"]
    assert ho.evidence_of(ci.Utterance(client="m", spoken=True)) is None


# -- confusion pairs ---------------------------------------------------------------------------

def test_two_hearings_differ_in_aligned_pairs_with_their_kind():
    pairs = ho.aligned_pairs("jarvis had a reminder for it", "jarvis set a reminder for four fifteen", (1, 2))
    assert [(p["heard"], p["meant"], p["kind"], p["wake_junction"]) for p in pairs] == [
        ("had", "set", ho.SUBSTITUTION, True), ("it", "four fifteen", ho.SPLIT, False)]
    merged = ho.aligned_pairs("open the note pad", "open the notepad")
    assert [(p["kind"], p["numeric"]) for p in merged] == [(ho.MERGE, False)]
    assert ho.aligned_pairs("call at 4:15", "call at 4:50")[0]["numeric"] is True
    dropped = ho.aligned_pairs("jarvis set reminder", "jarvis set a reminder")
    assert [(p["heard"], p["meant"], p["kind"]) for p in dropped] == [("", "a", ho.SPLIT)]  # a word not heard at all
    inside = ho.aligned_pairs("jarvis had a reminder", "jarvis set the reminder", (2,))   # "had a" -> "set the"
    assert [(p["heard"], p["wake_junction"]) for p in inside] == [("had a", True)]       # 2 is inside 1..2


def test_what_the_user_meant_is_paired_with_the_one_span_it_corrects():
    ev = evidence()
    assert [(p["heard"], p["meant"]) for p in ho.correction_in("four fifty", ev)] == [("for it", "four fifty")]
    assert [(p["heard"], p["meant"]) for p in ho.correction_in("sat", ev)] == [("had", "sat")]
    one = dataclasses.replace(ev, spans=ev.spans[1:])
    assert [p["meant"] for p in ho.correction_in("half past four", one)] == ["half past four"]   # the only span


def test_a_correction_that_names_nothing_new_or_no_span_is_none():
    ev = evidence()
    assert ho.correction_in("", ev) == [] and ho.correction_in("set", ev) == []            # the reading itself
    assert ho.correction_in("had", ev) == []                                              # what was heard
    assert ho.correction_in("the weather in paris", ev) == []                            # alike no span of two
    tied = dataclasses.replace(ev, spans=(ho.Span(1, 1, "had", "set", ), ho.Span(3, 3, "hat", "sit")))
    assert ho.correction_in("sat", tied) == []                                            # as alike two spans
    assert ho.correction_in("four fifty", dataclasses.replace(ev, spans=())) == []


def test_the_judge_quotes_what_was_meant_only_with_a_no_and_only_the_users_words():
    from backend.core import intent_audit
    from tests.core.test_ghost_workspace_part4 import _Brain as Judge

    async def judged(answer):
        return await intent_audit.consent_reply("Set it for four fifteen?", "no I said four fifty", brain=Judge(answer))
    said = asyncio.run(judged({"answer": "no", "quote": "no", "instead": "four fifty"}))
    assert (said.answer, said.instead) == (intent_audit.NO, "four fifty")
    assert asyncio.run(judged({"answer": "no", "quote": "no", "instead": "five o'clock"})).instead == ""   # not said
    assert asyncio.run(judged({"answer": "yes", "quote": "I said", "instead": "four fifty"})).instead == ""


# -- Tier A ------------------------------------------------------------------------------------

def test_a_yes_keeps_the_readings_pairs_as_confirmed():
    entry = ho.confirm_settled(evidence(), ghost_task.GRANTED)
    assert (entry["outcome"], entry["tier"], entry["meant"]) == (ho.CONFIRMED_YES, "A",
                                                                 "jarvis set a reminder four fifteen")
    assert [(p["heard"], p["meant"]) for p in entry["pairs"]] == [("had", "set"), ("for it", "four fifteen")]
    assert entry["wake_junction"] is True and entry["mic_profile"].startswith("bluetooth:")
    assert entry["snr_band"] == "20-30" and entry["session"] == ho.SESSION and entry["arbiter_changes"] == 2
    assert kept() == [entry]


@pytest.mark.parametrize("state,instead,outcome", [
    (ghost_task.DENIED, "", ho.REJECTED_NO),
    (ghost_task.DENIED, "four fifty", ho.REJECTED_WITH_CORRECTION),
    (ghost_task.EXPIRED, "", ho.EXPIRED_OR_UNRELATED),
])
def test_each_answer_is_its_own_tier_a_label(state, instead, outcome):
    entry = ho.confirm_settled(evidence(), state, instead)
    assert entry["outcome"] == outcome and entry["tier"] == "A"
    assert bool(entry["pairs"]) is (outcome == ho.REJECTED_WITH_CORRECTION)


def test_a_kept_hearing_names_the_spoken_turn_its_words_were(monkeypatch):
    """The record carries the turn's spine identifier (``turn_ref``) found
    by the words' id, so it joins the turn's trace and every other sense."""
    from backend.core import turn_trace
    asked: List[str] = []
    monkeypatch.setattr(turn_trace, "ref_of", lambda *, turn_id="", utterance="": asked.append(utterance) or "v-7")
    entry = ho.confirm_settled(evidence(), ghost_task.DENIED, "")
    assert entry["turn_ref"] == "v-7" and asked == ["u1"]
    monkeypatch.setattr(turn_trace, "ref_of", lambda **k: "t-7")              # not a turn's identifier
    assert ho.confirm_settled(evidence(), ghost_task.DENIED, "")["turn_ref"] is None


def test_an_unanswered_state_or_another_voice_keeps_nothing():
    assert ho.confirm_settled(evidence(), ghost_task.AWAITING) is None
    assert ho.confirm_settled(evidence(standing="uncertain_or_missing"), ghost_task.GRANTED) is None
    assert ho.confirm_settled(None, ghost_task.GRANTED) is None and kept() == []


def test_a_hearing_that_held_a_secret_keeps_numbers_only():
    secret = heard(("jarvis", 0.99, []), ("my", 0.95, []), ("password", 0.95, []), ("is", 0.95, []),
                   ("hunter2", 0.4, ["hunter"]))
    ev = dataclasses.replace(ho.evidence_of(utterance(secret)), standing=OWNER)
    entry = ho.confirm_settled(ev, ghost_task.DENIED)
    assert kept() == [entry]                                                    # kept -- numbers only
    assert entry["redacted"] is True and entry["lattice"] and "hunter2" not in json.dumps(kept())
    assert not {"heard", "meant", "pairs", "words", "reading"} & set(entry)


def test_a_confirm_back_answered_end_to_end_is_kept(monkeypatch):
    """The barrier's question carries the request's hearing; the user's no,
    judged by record_replies, settles it into a Tier A record."""
    from backend.core import agent_bindings as ab, voice_brain_lane as lane
    from tests.core.test_ghost_workspace_part4 import _Brain as Judge

    async def compose(*a, **k):
        return "Set a reminder at four fifteen?"
    monkeypatch.setattr(hc, "compose", compose)
    monkeypatch.setattr(ab, "effect_of", lambda c: ab.EFFECT_ACTS)
    monkeypatch.setattr(policy_file, "section", lambda n, *a, real=policy_file.section, **k: (
        {"enabled": True, "lifetime_s": 45.0, "compose_timeout_s": 1.0, "compose_max_tokens": 80,
         "max_question_chars": 200} if n == "asr_confirm" else real(n, *a, **k)))
    task = types.SimpleNamespace(hearing_doubt=hc.doubt_of(utterance(contextual_reading=reading())))
    asked = asyncio.run(hc.barrier(task, hc.Step("s1", "set_reminder", {"time": "16:15"},
                                                 "Set a reminder at four fifteen", "communicates"),
                                   types.SimpleNamespace(standing=OWNER)))
    assert asked.kind == hc.ASK
    asyncio.run(ghost_task.record_replies("no I said four fifty",
                                          brain=Judge({"answer": "no", "quote": "no", "instead": "four fifty"})))
    (entry,) = kept()
    assert entry["outcome"] == ho.REJECTED_WITH_CORRECTION and entry["turn"] == "u1"
    assert [(p["heard"], p["meant"]) for p in entry["pairs"]] == [("for it", "four fifty")]


def test_a_confirm_back_that_lapses_is_kept_once(monkeypatch):
    seen: List[str] = []
    record = ghost_task.ConsentRecord("s1", "", "Q?", lifetime_s=1.0, lapses_on_other=True,
                                      on_settled=lambda r: seen.append(r.state))
    ghost_task.ask("k", record)
    record.asked_at -= 5
    assert ghost_task.awaiting() == [] and ghost_task.answer_at("k") is None
    assert seen == [ghost_task.EXPIRED]


def test_a_settled_record_tells_once_whatever_settles_it_after():
    """A granted window question can still be found past its window (its
    expiry is read before its state): it was told already."""
    seen: List[str] = []
    record = ghost_task.ConsentRecord("s1", "", "Q?", on_settled=lambda r: seen.append(r.state))
    ghost_task._settle(record, ghost_task.GRANTED)
    ghost_task._settle(record, ghost_task.EXPIRED)
    assert seen == [ghost_task.GRANTED] and record.state == ghost_task.EXPIRED


def test_a_listener_that_fails_never_changes_the_answer(monkeypatch):
    from tests.core.test_ghost_workspace_part4 import _Brain as Judge
    ghost_task.ask("k", ghost_task.ConsentRecord("s1", "", "Q?", on_settled=lambda r: 1 / 0))
    changed = asyncio.run(ghost_task.record_replies("yes", brain=Judge({"answer": "yes", "quote": "yes"})))
    assert [r.state for r in changed] == [ghost_task.GRANTED]


# -- Tier B ------------------------------------------------------------------------------------

def seen(turn: str, words: str, began: float, ended: float, *, unsure=False, fulfilled=True, cut=False,
         standing=OWNER) -> ho.TurnSeen:
    recognition = heard(*[(w, 0.9, []) for w in words.split()])
    ev = dataclasses.replace(ho.evidence_of(utterance(recognition, turn_id=turn)), standing=standing)
    return ho.TurnSeen(ev, began, ended, unsure, fulfilled, cut)


def test_an_unsure_turn_said_again_soon_is_an_implicit_correction():
    assert ho.turn_seen(seen("u1", "jarvis had a reminder for four fifteen", 0, 5, unsure=True)) is None
    entry = ho.turn_seen(seen("u2", "jarvis set a reminder for four fifteen", 9, 14), now=600.0)
    assert (entry["outcome"], entry["tier"], entry["turn"]) == (ho.IMPLICIT_CORRECTION, "B", "u1")
    assert entry["meant"] == "jarvis set a reminder for four fifteen"
    assert [(p["heard"], p["meant"], p["wake_junction"]) for p in entry["pairs"]] == [("had", "set", True)]


def test_an_unfulfilled_turn_said_again_is_one_too():
    ho.turn_seen(seen("u1", "open my nodes app please", 0, 4, fulfilled=False))
    assert ho.turn_seen(seen("u2", "open my notes app please", 6, 9))["outcome"] == ho.IMPLICIT_CORRECTION


def test_two_ordinary_questions_in_a_row_are_never_labelled():
    ho.turn_seen(seen("u1", "what's the weather tomorrow", 0, 3, unsure=True))
    assert ho.turn_seen(seen("u2", "and what time is my first meeting", 4, 7)) is None
    ho.turn_seen(seen("u3", "jarvis had a reminder for four", 10, 12))              # sure and done
    assert ho.turn_seen(seen("u4", "jarvis set a reminder for four", 13, 15)) is None
    assert kept() == []


def test_too_long_a_gap_the_same_words_or_another_voice_is_no_correction():
    ho.turn_seen(seen("u1", "jarvis had a reminder for four fifteen", 0, 5, unsure=True))
    assert ho.turn_seen(seen("u2", "jarvis set a reminder for four fifteen", 26, 30)) is None   # 21 s later
    ho.turn_seen(seen("u3", "jarvis had a reminder for four fifteen", 31, 35, unsure=True))
    assert ho.turn_seen(seen("u4", "Jarvis had a reminder for four fifteen", 36, 40)) is None   # heard the same
    ho.turn_seen(seen("u5", "jarvis had a reminder for four fifteen", 41, 45, unsure=True))
    assert ho.turn_seen(seen("u6", "jarvis set a reminder for four fifteen", 46, 50,
                             standing="uncertain_or_missing")) is None
    assert ho.turn_seen(seen("u7", "jarvis set a reminder for four fifteen", 42, 44)) is None   # began before
    assert kept() == []


def test_cutting_the_reply_short_is_the_repair_cue_that_lowers_the_bar():
    from backend.core.spoken_names import words_alike
    before, after = "jarvis text sam im running late", "jarvis please text sam that im really running so late tonight"
    assert 0.6 <= words_alike(before, after) < 0.75
    ho.turn_seen(seen("u1", before, 0, 5, unsure=True))
    assert ho.turn_seen(seen("u2", after, 7, 10)) is None
    ho.turn_seen(seen("u3", before, 11, 15, unsure=True))
    assert ho.turn_seen(seen("u4", after, 16, 20, cut=True))["outcome"] == ho.IMPLICIT_CORRECTION


def test_a_turn_a_confirm_back_answered_is_tier_a_never_tier_b():
    ho.turn_seen(seen("u1", "jarvis had a reminder for four fifteen", 0, 5, unsure=True))
    ho.confirm_settled(evidence(turn="u1"), ghost_task.DENIED)
    assert ho.turn_seen(seen("u2", "jarvis set a reminder for four fifteen", 7, 10)) is None
    assert [r["tier"] for r in kept()] == ["A"]


def test_the_answered_turns_are_bounded(monkeypatch):
    for i in range(OUTCOMES["max_records"] + 5):
        ho.confirm_settled(evidence(turn=f"t{i}"), ghost_task.EXPIRED, now=500.0 + i)
    assert len(ho._ANSWERED) == OUTCOMES["max_records"] and "t0" not in ho._ANSWERED


def test_a_write_inside_a_loop_is_off_it(monkeypatch):
    threads: List[str] = []
    import threading
    real = ho._LEDGER.keep
    monkeypatch.setattr(ho._LEDGER, "keep", lambda e: threads.append(threading.current_thread().name) or real(e))

    async def go():
        ho.confirm_settled(evidence(), ghost_task.GRANTED)
        assert threads == []                                                   # not on the loop's turn
        await asyncio.gather(*list(ho._PENDING))
    asyncio.run(go())
    assert len(threads) == 1 and threads[0] != threading.main_thread().name and len(kept()) == 1


@pytest.mark.parametrize("bad", [{}, dict(OUTCOMES, implicit_gap_s=0), dict(OUTCOMES, implicit_overlap_min=1.5),
                                 dict(OUTCOMES, implicit_overlap_min_after_cut=0.9),
                                 dict(OUTCOMES, snr_band_edges_db=[20, 10]), dict(OUTCOMES, mic_hash_chars=2)])
def test_a_policy_that_does_not_hold_keeps_nothing(monkeypatch, bad):
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: dict(bad) if n == "asr_outcomes"
                        else dict(EVIDENCE) if n == "asr_evidence" else real(n, *a, **k))
    assert ho.policy() is None and ho.confirm_settled(evidence(), ghost_task.GRANTED) is None
    assert ho.turn_seen(seen("u1", "a b c", 0, 1, unsure=True)) is None and kept() == []


def test_the_shipped_policy_holds(monkeypatch):
    monkeypatch.undo()
    assert ho.policy() is not None


# -- the voice loop ----------------------------------------------------------------------------

def _payload(uid: str, text: str, weak: float) -> Dict[str, Any]:
    return {"utterance_id": uid, "text": text,
            "recognition": {"confidence": 0.8, "min_word_confidence": weak, "words": [
                {"text": w, "confidence": weak if i == 1 else 0.95, "mean_confidence": 0.95, "alternatives": []}
                for i, w in enumerate(text.split())]},
            "acoustics": {"snr_db": 40.0, "clipped_onset": False}}


def test_the_voice_loop_tells_each_owners_turn_with_its_signals(monkeypatch):
    from backend.core import voice_gate
    from backend.voice import second_hearing as sh
    from tests.audio.test_mac_voice_loop import Proc, loop_with, settle
    from tests.support.paid_stand_ins import no_paid_lane
    no_paid_lane(monkeypatch)
    monkeypatch.setattr(sh, "listen", lambda w, f: ("jarvis set a reminder", 0.8))
    told: List[ho.TurnSeen] = []
    monkeypatch.setattr(ho, "turn_seen", lambda s, **k: told.append(s))

    async def answered(self: Any) -> Any:
        return voice_gate.SpeakerResult(voice_gate.Standing.VERIFIED_OWNER, reason="test")
    monkeypatch.setattr(voice_gate.SpeakerCheck, "result", answered)

    async def go():
        vl, _ = loop_with(Proc(sentences=("Done.",)))
        await vl.handle("turn_end", _payload("u-1", "jarvis had a reminder for it", 0.28))
        await settle()
        await vl.handle("turn_end", _payload("u-2", "jarvis open my notes", 0.95))
        await settle()
        for t in list(vl._tasks):
            await asyncio.wait_for(t, 5)
    asyncio.run(go())
    assert [(t.evidence.turn, t.unsure, t.cut_reply, t.evidence.standing) for t in told] == [
        ("u-1", True, False, OWNER), ("u-2", False, False, OWNER)]
    assert told[0].ended_at <= told[1].began_at + 5 and told[0].evidence.snr_db == 40.0

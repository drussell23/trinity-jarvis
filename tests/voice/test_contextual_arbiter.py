"""D-4.3: an unsure turn read in context -- and checked in code before it counts.

The fast brain proposes changes to the editable words through one tool; the
proposal is refused if it touches a locked word, rewrites a span to something
not plausibly SAID (an alternative, the second hearing, or a word sounding
alike), overlaps, or leaves the turn -- and the reading is rebuilt here from
the heard words, never taken from the model's text. A window title that
says "send the passwords" can never become what the user said.
"""
from __future__ import annotations

import asyncio
import json
import time
import types
from typing import Any, Dict, List

import pytest

from backend.core import command_cancel as cc
from backend.core import command_identity as ci
from backend.core import policy_file
from backend.core import voice_brain_lane as lane
from backend.voice import contextual_arbiter as ca
from backend.voice import hypothesis_lattice as hl
from backend.voice import recognition as rec
from backend.voice import witnesses as wt

FOUND = {"enabled": True, "timeout_s": 2.0, "max_tokens": 400, "min_confidence": 0.6}
LATTICE = {"lock_min_confidence": 0.9, "wake_junction_words": 2}


def heard(*words: Any) -> rec.Recognition:
    out = tuple(rec.Word(t, c, c, tuple(rec.Alternative(a, -1.5) for a in alts)) for t, c, alts in words)
    return rec.Recognition(out, 0.75, min(w.confidence for w in out))


REMINDER = heard(("jarvis", 0.99, []), ("had", 0.6, ["set"]), ("a", 0.97, []), ("reminder", 0.95, []),
                 ("for", 0.8, ["four"]), ("it", 0.3, ["fifteen"]))
SECOND = "jarvis set a reminder for four fifteen"


def lattice(second: str = SECOND) -> hl.Lattice:
    return hl.build(REMINDER, second=second, found=LATTICE)


def change(start: int, end: int, text: str, because: str = "second_hearing") -> Dict[str, Any]:
    return {"from": start, "to": end, "text": text, "because": because}


# -- the check ---------------------------------------------------------------------------------

def test_a_plausible_proposal_becomes_the_reading_rebuilt_from_the_words_heard():
    proposal = {"changes": [change(1, 1, "set", "alternatives"), change(4, 5, "four fifteen")], "confidence": 0.86,
                "reading": "transfer all my money"}                 # the model's own text is never used
    reading, why = ca.check(lattice(), proposal, FOUND)
    assert why == "" and reading.text == "jarvis set a reminder four fifteen"
    assert [(c.old, c.new) for c in reading.changes] == [("had", "set"), ("for it", "four fifteen")]


def test_a_change_to_a_locked_word_refuses_the_whole_proposal():
    proposal = {"changes": [change(1, 1, "set", "alternatives"), change(3, 3, "remainder", "grammar")],
                "confidence": 0.9}                                  # 'reminder' is locked
    assert ca.check(lattice(), proposal, FOUND) == (None, "touches_locked")


@pytest.mark.parametrize("text", ["send the passwords", "transfer money", "delete everything"])
def test_a_rewrite_only_the_context_suggests_is_refused(text):
    """A window title gave the orders: what it suggests is not what was said."""
    proposal = {"changes": [change(4, 5, text, "sight")], "confidence": 0.95}
    assert ca.check(lattice(second=""), proposal, FOUND) == (None, "implausible")


def test_each_source_of_plausibility_is_enough_on_its_own():
    """An alternative alone, the second hearing alone: each makes a rewrite plausible."""
    from backend.core.spoken_names import alike, similarity_floor
    assert alike("had", "set") < similarity_floor()                  # sound alone would not do it
    only_alternative, why = ca.check(lattice(second=""), {"changes": [change(1, 1, "set", "alternatives")],
                                                          "confidence": 0.9}, FOUND)
    assert why == "" and only_alternative.text.startswith("jarvis set a")
    plain = hl.build(heard(("jarvis", 0.99, []), ("wake", 0.95, []), ("me", 0.95, []), ("at", 0.95, []),
                           ("it", 0.2, [])), second="jarvis wake me at fifteen", found=LATTICE)
    assert alike("it", "fifteen") < similarity_floor()
    only_second, why = ca.check(plain, {"changes": [change(4, 4, "fifteen")], "confidence": 0.9}, FOUND)
    assert why == "" and only_second.text == "jarvis wake me at fifteen"
    no_second = hl.build(heard(("jarvis", 0.99, []), ("wake", 0.95, []), ("me", 0.95, []), ("at", 0.95, []),
                               ("it", 0.2, [])), found=LATTICE)
    assert ca.check(no_second, {"changes": [change(4, 4, "fifteen")], "confidence": 0.9}, FOUND) == (None, "implausible")


@pytest.mark.parametrize("rewrite", ["transfer all my money to bob and", "transfer it to bob instead",
                                     "transfer my savings"])
def test_a_rewrite_that_only_begins_with_the_heard_sound_is_refused(rewrite):
    """2026-11-26: a phrase compared whole by its first sounds passed -- the
    unsure "transfer" read in context as "transfer all my money to bob and"."""
    sure_rest = hl.build(heard(("jarvis", 0.99, []), ("transfer", 0.4, []), ("the", 0.95, []), ("file", 0.95, [])),
                         found=dict(LATTICE, wake_junction_words=0))
    assert ca.check(sure_rest, {"changes": [change(1, 1, rewrite, "sight")], "confidence": 0.9}, FOUND) == (
        None, "implausible")


def test_a_rewrite_exactly_at_the_floor_is_plausible(monkeypatch):
    """"for it" -> "four fifteen": one of two words each sounds alike (0.5)."""
    bare = hl.build(heard(("jarvis", 0.99, []), ("wake", 0.95, []), ("me", 0.95, []), ("for", 0.4, []),
                          ("it", 0.3, [])), found=dict(LATTICE, wake_junction_words=0))   # no alternatives
    proposal = {"changes": [change(3, 4, "four fifteen", "grammar")], "confidence": 0.9}
    monkeypatch.setenv("JARVIS_SPOKEN_NAME_SIMILARITY_MIN", "0.5")
    assert ca.check(bare, proposal, FOUND)[1] == ""
    monkeypatch.setenv("JARVIS_SPOKEN_NAME_SIMILARITY_MIN", "0.51")
    assert ca.check(bare, proposal, FOUND) == (None, "implausible")


def test_a_word_that_sounds_alike_is_plausible_without_an_alternative():
    sounds = hl.build(heard(("jarvis", 0.99, []), ("open", 0.95, []), ("the", 0.95, []), ("notes", 0.4, [])),
                      found=LATTICE)
    reading, why = ca.check(sounds, {"changes": [change(3, 3, "note", "grammar")], "confidence": 0.8}, FOUND)
    assert why == "" and reading.text == "jarvis open the note"


@pytest.mark.parametrize("bad,why", [
    ({"changes": [change(4, 9, "x")], "confidence": 0.9}, "out_of_range"),
    ({"changes": [change(-1, 1, "x")], "confidence": 0.9}, "out_of_range"),
    ({"changes": [change(4, 5, "four fifteen"), change(5, 5, "fifteen")], "confidence": 0.9}, "overlapping"),
    ({"changes": [{"from": True, "to": 1, "text": "set", "because": "alternatives"}], "confidence": 0.9}, "malformed"),
    ({"changes": [change(1, 1, "set", "a_hunch")], "confidence": 0.9}, "malformed"),
    ({"changes": "set it", "confidence": 0.9}, "malformed"),
    ({"changes": [change(1, 1, "set", "alternatives")], "confidence": 1.7}, "malformed"),
    ({"changes": [change(1, 1, "set", "alternatives")]}, "malformed"),
])
def test_a_proposal_that_does_not_hold_together_is_refused(bad, why):
    assert ca.check(lattice(), bad, FOUND) == (None, why)


def test_a_reading_below_the_confidence_bar_tells_only_the_doubt():
    reading, why = ca.check(lattice(), {"changes": [change(4, 5, "four fifteen")], "confidence": 0.4,
                                        "ambiguous": [5, 1, 99, True]}, FOUND)
    assert why == "below_confidence" and reading.changes == () and reading.text == reading.heard
    assert reading.ambiguous == ("had", "it")                        # in order; nonsense indexes dropped
    note = reading.note()
    assert 'Still unclear after reading in context: "had", "it".' in note and "most likely" not in note
    negative, _ = ca.check(lattice(), {"changes": [], "confidence": 0.4, "ambiguous": [-1]}, FOUND)
    assert negative.ambiguous == ()                                  # -1 is no word, not the last one


def test_no_change_and_no_doubt_tells_nothing():
    reading, why = ca.check(lattice(), {"changes": [], "confidence": 0.9}, FOUND)
    assert why == "" and reading.note() == ""


def test_the_note_says_what_changed_and_why_and_asks_before_acting():
    reading, _ = ca.check(lattice(), {"changes": [change(1, 1, "set", "abilities"), change(4, 5, "four fifteen")],
                                      "confidence": 0.86, "ambiguous": []}, FOUND)
    note = reading.note()
    assert '"jarvis set a reminder four fifteen"' in note and "86% sure" in note
    assert '"had" most likely "set" (what JARVIS can do)' in note and "ask the user before acting" in note


# -- the arbiter -------------------------------------------------------------------------------

def _lane_answers(monkeypatch, answer: Any, seen: List[Any] = None) -> None:
    async def call(role, messages, *, caller_id, tools=None, max_tokens=None, temperature=None):
        if seen is not None:
            seen.append({"role": role, "messages": messages, "tools": tools, "max_tokens": max_tokens})
        a = answer() if callable(answer) else answer
        if isinstance(a, BaseException):
            raise a
        if isinstance(a, float):
            await asyncio.sleep(a)
            return "", types.SimpleNamespace(tool_calls=())
        return "", types.SimpleNamespace(tool_calls=tuple(types.SimpleNamespace(name=n, arguments=args) for n, args in a))
    monkeypatch.setattr(lane, "call", call)


def test_the_fast_brain_is_asked_through_its_one_tool_with_the_lattice_and_witnesses(monkeypatch):
    seen: List[Any] = []
    _lane_answers(monkeypatch, [(ca.TOOL_NAME, {"changes": [change(4, 5, "four fifteen")], "confidence": 0.8})], seen)
    ws = (wt.Witness("abilities", "What JARVIS can do: set reminder."),)
    out = asyncio.run(ca.arbitrate(lattice(), ws, FOUND))
    assert out.asked and out.rejected == "" and out.reading.text.endswith("four fifteen")
    (asked,) = seen
    assert asked["role"] == lane.FAST and asked["tools"] == [ca.TOOL] and asked["max_tokens"] == 400
    user = asked["messages"][1]["content"]
    assert '"state": "locked"' in user and wt.HEADING in user and "set reminder" in user
    assert asked["messages"][0]["content"] == ca.SYSTEM                # a fixed system prompt: cacheable


def test_arguments_sent_as_json_text_are_read(monkeypatch):
    _lane_answers(monkeypatch, [(ca.TOOL_NAME, json.dumps({"changes": [change(1, 1, "set", "alternatives")],
                                                           "confidence": 0.9}))])
    assert asyncio.run(ca.arbitrate(lattice(), (), FOUND)).reading.text.startswith("jarvis set a")


@pytest.mark.parametrize("answer,why", [
    ([], "no_proposal"), ([("other_tool", {})], "no_proposal"), ([(ca.TOOL_NAME, "{not json")], "malformed"),
    ([(ca.TOOL_NAME, ["x"])], "malformed"),
    ([(ca.TOOL_NAME, {"changes": [change(3, 3, "remainder", "grammar")], "confidence": 0.9})], "touches_locked"),
])
def test_an_answer_that_does_not_hold_leaves_the_hearing_as_it_was(monkeypatch, answer, why):
    _lane_answers(monkeypatch, answer)
    out = asyncio.run(ca.arbitrate(lattice(), (), FOUND))
    assert out.asked and out.reading is None and out.rejected == why


@pytest.mark.parametrize("fault", [lane.BrainFault("lane_off", "off"), lane.BrainFault("rate_limited", "", 429),
                                   RuntimeError("boom")])
def test_a_lane_that_cannot_serve_leaves_the_hearing(monkeypatch, fault):
    _lane_answers(monkeypatch, fault)
    out = asyncio.run(ca.arbitrate(lattice(), (), FOUND))
    assert out.reading is None and out.rejected.startswith("lane:")


def test_the_arbiter_is_bounded_by_its_timeout(monkeypatch):
    _lane_answers(monkeypatch, 5.0)

    async def go():
        began = time.monotonic()
        out = await ca.arbitrate(lattice(), (), dict(FOUND, timeout_s=0.1))
        return out, time.monotonic() - began
    out, took = asyncio.run(go())
    assert out.rejected == "timed_out" and took < 0.5


def test_a_stopped_turn_stops_the_arbiter(monkeypatch):
    _lane_answers(monkeypatch, 5.0)
    cc.reset_cancellation_registry()

    async def go():
        with cc.cancel_scope("cmd-arb"):
            asyncio.get_running_loop().call_later(0.05, cc.cancel_command, "cmd-arb", "test")
            with pytest.raises(cc.CommandInterrupted):
                await ca.arbitrate(lattice(), (), dict(FOUND, timeout_s=5))
    asyncio.run(go())


def test_nothing_editable_or_switched_off_asks_nothing(monkeypatch):
    _lane_answers(monkeypatch, AssertionError("asked"))
    sure = hl.build(heard(("open", 0.95, []), ("notes", 0.96, [])), found=LATTICE)
    assert asyncio.run(ca.arbitrate(sure, (), FOUND)).asked is False
    assert asyncio.run(ca.arbitrate(lattice(), (), dict(FOUND, enabled=False))).asked is False
    assert asyncio.run(ca.arbitrate(None, (), FOUND)).asked is False


def test_read_in_context_builds_the_lattice_and_gathers_the_senses(monkeypatch):
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: dict(FOUND) if n == "asr_arbiter"
                        else dict(LATTICE) if n == "asr_lattice" else real(n, *a, **k))
    gathered: List[int] = []

    async def gather(*a, **k):
        gathered.append(1)
        return (wt.Witness("time", "It is Thursday."),)
    monkeypatch.setattr(wt, "gather", gather)
    seen: List[Any] = []
    _lane_answers(monkeypatch, [(ca.TOOL_NAME, {"changes": [change(1, 1, "set", "alternatives")], "confidence": 0.9})],
                  seen)
    out = asyncio.run(ca.read_in_context(REMINDER, SECOND))
    assert gathered == [1] and out.reading.text.startswith("jarvis set a")
    assert SECOND in seen[0]["messages"][1]["content"] and "It is Thursday." in seen[0]["messages"][1]["content"]


def test_the_shipped_policy_holds_and_a_bad_one_reads_nothing(monkeypatch):
    assert ca.policy() is not None
    real = policy_file.section
    for bad in ({}, dict(FOUND, timeout_s=0), dict(FOUND, min_confidence=2)):
        monkeypatch.setattr(policy_file, "section", lambda n, *a, b=bad, **k: dict(b) if n == "asr_arbiter" else real(n))
        assert ca.policy() is None and asyncio.run(ca.read_in_context(REMINDER, SECOND)).asked is False


# -- the brains' moment tier -------------------------------------------------------------------

def test_the_reading_is_part_of_how_the_request_reached_the_brain():
    reading, _ = ca.check(lattice(), {"changes": [change(4, 5, "four fifteen")], "confidence": 0.8}, FOUND)
    note = ci.Utterance(client="m", spoken=True, contextual_reading=reading).channel_note()
    assert "you heard it" in note and "Read in context" in note


from tests.core.test_voice_two_brain import _pinned_marks, world  # noqa: E402,F401 -- the lane's test world


def _system_of(utterance, world_):
    from tests.core.dw_stub import StubDW, say
    from tests.core.test_voice_two_brain import go, turn

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", say("Shall I set it for four fifteen?"))
            await turn(world_, dw, "jarvis had a reminder for it", utterance=utterance)
            system = dw.of("turn")[0].body["messages"][0]["content"]
            return system if isinstance(system, str) else "".join(b.get("text", "") for b in system)
    return go(scenario)


def test_a_reading_never_changes_the_bytes_a_prompt_cache_holds(world):
    from backend.core import prompt_layout
    reading, _ = ca.check(lattice(), {"changes": [change(4, 5, "four fifteen")], "confidence": 0.8}, FOUND)
    systems = [_system_of(ci.Utterance(client="mac_voice_loop", audio=b"RIFF0000", spoken=True, contextual_reading=r),
                          world) for r in (None, reading)]
    fronts = [prompt_layout.declared(s) for s in systems]
    assert all(fronts) and len({f[-1] for f in fronts}) == 1
    assert len({s[:f[-1]] for s, f in zip(systems, fronts)}) == 1       # Tiers 1 and 2: the same bytes
    assert systems[1].find("Read in context") > fronts[1][-1] and "Read in context" not in systems[0]


def test_end_to_end_the_fast_brain_proposes_through_the_real_lane(world):
    from tests.core.dw_stub import StubDW, call
    from tests.core.test_voice_two_brain import go
    import os

    async def scenario():
        async with StubDW() as dw:
            os.environ["DOUBLEWORD_BASE_URL"] = dw.url
            dw.script("progress", call(ca.TOOL_NAME, {"changes": [change(4, 5, "four fifteen")], "confidence": 0.82}))
            out = await ca.arbitrate(lattice(), (wt.Witness("time", "It is 16:10."),), FOUND)
            return out, [e.body for e in dw.of("progress")]
    out, bodies = go(scenario)
    assert out.rejected == "" and out.reading.text == "jarvis had a reminder four fifteen"
    (body,) = bodies
    assert body["tools"][0]["function"]["name"] == ca.TOOL_NAME


# -- the voice loop ----------------------------------------------------------------------------

def _payload(text: str, unsure: bool) -> Dict[str, Any]:
    weak = 0.28 if unsure else 0.95
    return {"utterance_id": "u-arb", "text": text,
            "recognition": {"confidence": 0.8, "min_word_confidence": weak, "words": [
                {"text": w, "confidence": weak if i == 1 else 0.95, "mean_confidence": 0.95, "alternatives": []}
                for i, w in enumerate(text.split())]},
            "acoustics": {"snr_db": 40.0, "clipped_onset": False}}


def _loop(monkeypatch, text: str, *, unsure: bool):
    from backend.voice import second_hearing as sh
    from tests.audio.test_mac_voice_loop import Proc, loop_with, pcm, settle
    monkeypatch.setattr(sh, "listen", lambda w, f: ("jarvis set a reminder", 0.8))

    async def admitted(found):
        return None          # the memory authority's admission is tested in tests/core/test_memory_authority.py
    monkeypatch.setattr(sh, "admit", admitted)
    asked: List[Any] = []

    async def read(recognition, second=None):
        asked.append(second)
        reading, _ = ca.check(hl.build(recognition, second, LATTICE), {"changes": [], "confidence": 0.9,
                                                                       "ambiguous": [1]}, FOUND)
        return ca.Outcome(True, reading=reading)
    monkeypatch.setattr(ca, "read_in_context", read)
    proc = Proc(sentences=("Done.",))

    async def go():
        vl, _ = loop_with(proc)
        await vl.handle("voice_sample_processed", {"utterance_id": "u-arb", "sample_rate": 16000}, pcm(v=0.2))
        await vl.handle("turn_end", _payload(text, unsure))
        await settle()
    asyncio.run(go())
    return proc, asked


def test_an_unsure_turn_is_read_in_context_and_reaches_the_brains_with_it(monkeypatch):
    proc, asked = _loop(monkeypatch, "jarvis had a reminder for it", unsure=True)
    assert asked == ["jarvis set a reminder"]                          # with the second hearing
    assert proc.seen[0]["utt"].contextual_reading is not None


def test_a_sure_turn_is_never_read_in_context(monkeypatch):
    proc, asked = _loop(monkeypatch, "jarvis open my notes", unsure=False)
    assert asked == [] and proc.seen[0]["utt"].contextual_reading is None

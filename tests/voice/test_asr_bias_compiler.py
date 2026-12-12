"""The recogniser's bias list, compiled in four stages -- one test per leakage class.

The 2026-11-25 audit of the 48 remembered phrases found six classes that are not
names anyone says to an assistant: an assistant-echoed "the dock", code tokens
("kcgwindowbounds", "attributeerror"), session UUIDs, an email address's local
part, escape artifacts ("nthe", "nso" from "\\nThe", "\\nSo") and ordinary or unit
words ("none", "gb", "pm"). Each is stopped here by provenance or by its SHAPE --
no word list. Every address and id below is made up.
"""
from __future__ import annotations

import asyncio
import ast
import json
import os
import stat
import types
from pathlib import Path
from typing import List

import pytest

from backend.core import policy_file
from backend.core import voice_memory as vm
from backend.voice import asr_bias_ledger as ledger
from backend.voice import asr_context as ac

REPO = Path(__file__).resolve().parents[2]


def M(kind: str, at: float, text: str) -> types.SimpleNamespace:
    return types.SimpleNamespace(kind=kind, at=at, text=text)


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    """A ledger of this test's own, never the operator's."""
    monkeypatch.setattr(ledger, "ledger_path", lambda: tmp_path / "asr_bias" / "sightings.json")
    ledger.reset_for_tests()
    yield
    ledger.reset_for_tests()


@pytest.fixture
def bias(monkeypatch):
    """The policy's asr_bias section as each test says it."""
    real = policy_file.section
    said = dict(real("asr_bias"))
    monkeypatch.setattr(policy_file, "section", lambda name: dict(said) if name == "asr_bias" else real(name))
    return said


# -- the six leakage classes --------------------------------------------------------------------------

def test_class_1_what_jarvis_said_back_never_teaches_the_recogniser():
    """The loop: a misheard "the dock", JARVIS answering about "the Dock" in
    every reply -- the replies are not a source, however often they say it."""
    rows = [M(vm.TURN, 100 - i, f"user: the dock the dock\nJARVIS: The Dock isn't showing; the Dock is hidden.")
            for i in range(6)]
    rows.append(M(vm.TURN, 50, "user: open notes\ndid: look_at_screen -> the Dock is at the bottom, Dock icons"))
    assert ac.memory_phrases(rows, 20) == []


def test_a_windows_title_teaches_nothing_however_often_it_is_seen():
    rows = [M(vm.ACTIVITY, 100 - i, f"Safari: Reading about Grace Hopper - part {i}") for i in range(5)]
    assert ac.memory_phrases(rows, 20) == []


def test_class_2_code_tokens_are_rejected_by_shape_even_when_the_user_typed_them():
    rows = [M(vm.FACT, 10, "The window reports kCGWindowBounds and kCGWindowLayer here."),
            M(vm.FACT, 9, "It raised AttributeError and then TypeError again."),
            M(vm.FACT, 8, "Run it from unified_supervisor and os.path."),
            M(vm.FACT, 7, "My friend Mike McDonald uses an iPhone.")]
    phrases = ac.memory_phrases(rows, 20)
    assert not any(p.startswith(("kcg", "attribute", "type", "unified", "os")) for p in phrases), phrases
    assert "mike mcdonald" in phrases and "iphone" in phrases          # names keep their written shape


def test_class_3_session_ids_and_hex_runs_are_not_names():
    rows = [M(vm.FACT, 10, "The session is C56BAD7C-F9B0-46C4-BA12-CCE5B1742ADD now."),
            M(vm.FACT, 9, "Build Deadbeef9 failed, then Cafe1234 passed.")]
    assert ac.memory_phrases(rows, 20) == []


def test_class_4_an_email_address_never_reaches_the_recogniser():
    rows = [M(vm.FACT, 10, "My work address is Jane.Example42@example.com for Contracts."),
            M(vm.FACT, 9, "Write to Jdexample@example.org about Ghost Five."),
            M(vm.FACT, 8, "See https://Example.com/Path/Page for Ghost Five.")]
    phrases = ac.memory_phrases(rows, 20)
    assert phrases == ["ghost five", "contracts"] or phrases == ["contracts", "ghost five"], phrases
    assert not any("example" in p or "jane" in p or "jdexample" in p or "https" in p for p in phrases)


def test_class_5_escaped_line_breaks_are_sentence_breaks_before_any_word_is_read():
    rows = [M(vm.FACT, 10, "We met yesterday.\\nThe plan is ready.\\nSo it goes.\\r\\nThere it is.\\tFine."),
            M(vm.FACT, 9, "It was Wednesday.\\n2026-11-24 the meeting was moved.")]
    phrases = ac.memory_phrases(rows, 20)
    assert not any(p.startswith(("nthe", "nso", "nthere", "n2026", "tfine")) for p in phrases), phrases
    assert ac.decoded("a\\nThe b\\r\\nSo c\\td") == "a\nThe b\n\nSo c d"


def test_class_6_units_and_ordinary_words_are_not_names():
    rows = [M(vm.FACT, 10, "It loaded 2.9 GB by 1:18 PM and returned None."),
            M(vm.FACT, 9, "Then it had GB to spare, and PM was late, and None again.")]
    corpus = ["user: none of them\nJARVIS: none, there are none left"]
    phrases = ac.memory_phrases(rows, 20, corpus=corpus)
    assert not set(phrases) & {"gb", "pm", "none"}, phrases


def test_the_gate_reads_shapes_not_words():
    for word in ("kCGWindowBounds", "AttributeError", "djexample99", "46c4", "c56bad7c", "os.path", "TextEdit"):
        assert ac._code_like(word), word
    for word in ("iPhone", "eBay", "McDonald", "LeBron", "Zach", "Okafor", "GLM-5"):
        assert not ac._code_like(word), word
    assert not ac._speakable("gb") and not ac._speakable("pm") and ac._speakable("Ada") and ac._speakable("5")


# -- stage 1 at its source: the memory hands out only what has provenance -----------------------------

def test_the_memory_hands_out_only_facts_that_stand_and_the_users_answered_words(tmp_path):
    async def go():
        memory = vm.VoiceMemory(tmp_path / "memory.db", embed=lambda texts: [[1.0, 0.0] for _ in texts], model="t")
        await memory.remember("my dentist is Doctor Okafor")
        memory.record_turn("tell Ada Lovelace hello", "Done, I told Ada Lovelace.", at=20.0)
        memory.record_turn("the dock the dock", "", at=21.0)                      # no answer: not a source
        memory.record_turn("ask Grace Hopper", "Asked.", at=22.0, interrupted="barge_in")   # interrupted
        await memory.settle()
        sources, corpus = await memory.bias_sources(rows=50, min_fact_confidence=0.9)
        await memory.close()
        return sources, corpus
    sources, corpus = asyncio.run(go())
    texts = [m.text for m in sources]
    assert "my dentist is Doctor Okafor" in texts and "tell Ada Lovelace hello" in texts
    assert not any("dock" in t or "Grace" in t for t in texts)
    assert not any("Done" in t for t in texts)                                     # JARVIS's reply is no source
    assert any("Done, I told Ada Lovelace." in c for c in corpus)                  # ...only the ordinary-word corpus


def test_an_inferred_fact_below_the_confidence_floor_is_no_source(tmp_path):
    async def go():
        memory = vm.VoiceMemory(tmp_path / "memory.db", embed=lambda texts: [[1.0, 0.0] for _ in texts], model="t")
        await memory.settle()

        def insert():                                                     # on the memory's own thread
            db = memory._conn()
            db.execute("INSERT INTO facts(at, text, source, confidence) VALUES (1, 'maybe Rex Unsure', 'inferred', 0.5)")
            db.execute("INSERT INTO facts(at, text, source, confidence) "
                       "VALUES (2, 'surely Ivy Certain', 'inferred', 0.95)")
            db.commit()
        await memory._run(insert)
        sources, _ = await memory.bias_sources(rows=50, min_fact_confidence=0.9)
        await memory.close()
        return [m.text for m in sources]
    texts = asyncio.run(go())
    assert "surely Ivy Certain" in texts and "maybe Rex Unsure" not in texts


# -- stage 4: the sightings ledger -----------------------------------------------------------------------

def test_a_phrase_heard_in_the_room_is_quarantined_and_said(bias, caplog):
    held = ["the dock", "ghost five"]
    # Sightings decay: a few seconds apart, the threshold is crossed at the
    # first sighting that reaches it -- once, whatever comes after.
    crossed = [ledger.note("the dock the dock", addressed=False, phrases=held, now=1000.0 + i)
               for i in range(int(bias["spike_min_unaddressed"]) + 2)]
    assert crossed.count(True) == 1 and crossed[: int(bias["spike_min_unaddressed"]) - 1] == \
        [False] * (int(bias["spike_min_unaddressed"]) - 1)
    assert ledger.quarantined(now=1010.0) == {"the dock"}
    assert any("the dock" in r.getMessage() and "not said to JARVIS" in r.getMessage() for r in caplog.records)


def test_a_phrase_the_user_says_to_jarvis_is_not_quarantined_by_the_room(bias):
    held = ["ghost five"]
    for i in range(6):
        ledger.note("open ghost five", addressed=True, phrases=held, now=1000.0 + i)
    for i in range(int(bias["spike_min_unaddressed"]) + 1):
        ledger.note("ghost five", addressed=False, phrases=held, now=1010.0 + i)
    assert ledger.quarantined(now=1020.0) == set()


def test_a_quarantine_ends_and_a_relapse_doubles_it_up_to_the_ceiling(bias):
    bias.update(spike_min_unaddressed=2, spike_ratio=1.0, quarantine_s=100, max_quarantine_s=300, spike_half_life_s=10)
    held = ["the dock"]

    def spike(at):
        for i in range(3):
            ledger.note("the dock", addressed=False, phrases=held, now=at + i * 0.01)
    spike(1000.0)
    assert ledger.quarantined(now=1099.0) == {"the dock"} and ledger.quarantined(now=1101.0) == set()
    spike(2000.0)                                                     # back, and heard in the room again
    assert ledger.quarantined(now=2199.0) == {"the dock"} and ledger.quarantined(now=2201.0) == set()
    spike(3000.0)
    assert ledger.quarantined(now=3299.0) == {"the dock"} and ledger.quarantined(now=3301.0) == set()   # capped


def test_sightings_decay_so_an_old_burst_does_not_quarantine(bias):
    bias.update(spike_min_unaddressed=3, spike_ratio=1.0, spike_half_life_s=10)
    held = ["ghost five"]
    ledger.note("ghost five", addressed=False, phrases=held, now=0.0)
    ledger.note("ghost five", addressed=False, phrases=held, now=1.0)
    assert ledger.note("ghost five", addressed=False, phrases=held, now=1000.0) is False   # the first two decayed
    assert ledger.quarantined(now=1001.0) == set()


def test_a_phrase_is_seen_only_as_whole_words():
    assert ledger._contains(ledger._words("the docker runs"), ledger._words("the dock")) is False
    assert ledger._contains(ledger._words("see the Dock now"), ledger._words("the dock")) is True


def test_the_ledger_survives_a_restart_owner_only(bias, tmp_path):
    bias.update(spike_min_unaddressed=1, spike_ratio=1.0)
    ledger.note("the dock", addressed=False, phrases=["the dock"], now=1000.0)
    assert ledger.save() is True
    path = ledger.ledger_path()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert "the dock" in json.loads(path.read_text())["phrases"]
    ledger.reset_for_tests()                                           # a new process
    assert ledger.quarantined(now=1001.0) == {"the dock"}


def test_without_its_settings_nothing_is_quarantined_and_that_is_said(monkeypatch, caplog):
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda name: {} if name == "asr_bias" else real(name))
    assert ledger.note("the dock", addressed=False, phrases=["the dock"]) is False
    assert any("nothing is quarantined" in r.getMessage() for r in caplog.records)


# -- the registry: quarantine, the policy's cap, and the voice loop's sightings -------------------------

def _registry(remembered: List[str]):
    sent: List[List[str]] = []

    async def send(phrases, digest):
        sent.append(list(phrases))
        return True

    async def inventory():
        return [ac.InstalledApp(f"App {chr(65 + i)}", f"/Applications/App{i}.app") for i in range(6)], []

    async def memory():
        return list(remembered)
    reg = ac.AsrContextRegistry(send, inventory=inventory, agents=lambda: ["JARVIS"], aliases=lambda: [],
                                memory=memory)
    return reg, sent


def test_a_quarantined_phrase_leaves_the_list_on_the_next_build(bias):
    bias.update(spike_min_unaddressed=2, spike_ratio=1.0)

    async def go():
        reg, sent = _registry(["the dock", "ghost five"])
        await reg.handle("status", {"asr_context": {"max_phrases": 64, "digest": None}})
        await reg.wait_idle()
        assert "the dock" in sent[-1]
        for _ in range(3):
            reg.note_transcript("the dock the dock", addressed=False)
        await reg.wait_idle()
        return sent[-1]
    last = asyncio.run(go())
    assert "the dock" not in last and "ghost five" in last


def test_the_list_is_cut_at_the_lower_of_the_policy_and_the_daemon(bias):
    async def go(daemon_bound):
        reg, sent = _registry(["ghost five"])
        await reg.handle("status", {"asr_context": {"max_phrases": daemon_bound, "digest": None}})
        await reg.wait_idle()
        return sent[-1]
    bias["max_phrases"] = 3
    assert len(asyncio.run(go(64))) == 3
    bias["max_phrases"] = 64
    assert len(asyncio.run(go(4))) == 4


def test_the_voice_loop_counts_both_kinds_of_sighting():
    """Unaddressed where the loop decides a transcript was not for JARVIS;
    addressed once the turn is accepted (after the owner's check)."""
    tree = ast.parse((REPO / "backend/audio/mac_voice_loop.py").read_text(encoding="utf-8"))
    on_turn = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "_on_turn")
    calls = [ast.unparse(c) for c in ast.walk(on_turn) if isinstance(c, ast.Call)
             and ast.unparse(c.func) == "asr_context.note_transcript"]
    assert sorted(calls) == ["asr_context.note_transcript(text, addressed=False)",
                             "asr_context.note_transcript(text, addressed=True)"]


def test_a_secret_never_reaches_the_recogniser():
    """Stage 3 passes every text through the one scrubber first: a secret
    named in a fact is not a name to bias toward -- and the placeholder left
    in its place is not a word either."""
    rows = [M(vm.FACT, 10, "My password is Purple Falcon. I met Ada Lovelace there.")]
    phrases = ac.memory_phrases(rows, 20)
    assert phrases == ["ada lovelace"], phrases                       # no "purple falcon", no "redacted"
    alone = [M(vm.FACT, 10, "My password is Purple Falcon.")]       # all that is left is the placeholder
    assert ac.memory_phrases(alone, 20) == []

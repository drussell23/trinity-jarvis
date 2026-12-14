"""D-4.5 B2: what the user corrected a hearing TO, as a runtime bias source -- out-of-vocabulary only.

The five operator safeguards, each tested:
1. only a span the recogniser LACKS (B1's public vocabulary; joining words
   stripped; an anchor word long enough; no short garbled fragments), from
   VERIFIED evidence (a confirm-back's answer, or a clearly heard implicit
   correction), in min_sessions separate runs;
2. through the compiler's own stages (scrub, speakability, code shapes, cap);
3. one entity, one slot: case-folded against facts and running apps;
4. no promote -> quarantine -> re-promote cycle: after a release, only newer evidence;
5. ordinary words and wake-junction phrases ("jarvis set a") never bias.
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Dict, List

import pytest

from backend.core import policy_file
from backend.voice import asr_bias_ledger, asr_context
from backend.voice import hearing_outcomes as ho
from backend.voice import public_vocabulary as pv

CORRECTIONS = {"max_phrases": 4, "min_sessions": 2, "min_token_chars": 3, "implicit_min_confidence": 0.8,
               "implicit_min_snr_db": 20}


@pytest.fixture(autouse=True)
def _policy(monkeypatch, tmp_path):
    words = tmp_path / "words"
    words.write_text("\n".join(["set", "reminder", "four", "fifty", "fifteen", "open", "config", "notes", "file",
                                "operator", "sam", "Sam"]))
    real = policy_file.section
    sections = {"asr_corrections": CORRECTIONS, "public_vocabulary": {"lexicon_path": str(words)}}
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: json.loads(json.dumps(sections[n]))
                        if n in sections else real(n, *a, **k))
    asr_bias_ledger.reset_for_tests()
    monkeypatch.setattr(asr_bias_ledger, "ledger_path", lambda: tmp_path / "bias.json")
    asr_context._SAID.clear()
    yield
    asr_bias_ledger.reset_for_tests()


def found() -> Dict[str, Any]:
    return asr_context.corrections_policy()


def rec(session: str, meant: str, outcome: str = "rejected_with_correction", *, at: float = None,
        confidence=None, band=None, redacted=False) -> Dict[str, Any]:
    r = {"at": time.time() if at is None else at, "session": session, "outcome": outcome,
         "pairs": [{"heard": "the era", "meant": meant, "kind": "substitution", "numeric": False,
                    "wake_junction": False}]}
    if outcome == ho.IMPLICIT_CORRECTION:
        r.update(meant_confidence=confidence, meant_snr_band=band)
    if redacted:
        r = {k: v for k, v in r.items() if k != "pairs"} | {"redacted": True, "pairs": r["pairs"]}
    return r


# -- 1. only what the recogniser lacks ------------------------------------------------------------

@pytest.mark.parametrize("meant", ["set", "four fifty", "set a reminder", "the", "open the notes", "jarvis set a"])
def test_ordinary_words_and_wake_junction_phrases_are_never_a_bias(meant):
    assert asr_context.oov_span(meant, pv.words(), found()) == ""


@pytest.mark.parametrize("meant,span", [("parakeet", "parakeet"), ("the Parakeet", "parakeet"),
                                        ("my yabai config", "yabai config"), ("yabai config.", "yabai config"),
                                        ("the parakeet for", "parakeet"), ("to kiara and", "kiara"),
                                        ("open kiara's file", "open kiara's file")])
def test_a_span_with_a_word_the_recogniser_lacks_is_one_joining_words_stripped(meant, span):
    assert asr_context.oov_span(meant, pv.words(), found()) == span


@pytest.mark.parametrize("meant", ["et", "ka", "xq", "c56bad7c", "os.path", "brrr", "kCGWindowBounds",
                                  "the AttributeError"])
def test_short_garbled_fragments_unspeakable_words_and_code_shapes_are_not(meant):
    assert asr_context.oov_span(meant, pv.words(), found()) == ""


def test_the_anchor_word_must_be_long_enough(monkeypatch):
    assert asr_context.oov_span("zia", pv.words(), found()) == "zia"
    monkeypatch.setitem(CORRECTIONS, "min_token_chars", 4)
    assert asr_context.oov_span("zia", pv.words(), found()) == ""
    assert asr_context.oov_span("zia config", pv.words(), found()) == ""             # no anchor long enough


@pytest.mark.parametrize("record,ok", [
    (rec("s", "parakeet", "confirmed_yes"), True),
    (rec("s", "parakeet", "rejected_with_correction"), True),
    (rec("s", "parakeet", "rejected_no"), False),
    (rec("s", "parakeet", "expired_or_unrelated"), False),
    (rec("s", "parakeet", "implicit_correction", confidence=0.9, band="20-30"), True),
    (rec("s", "parakeet", "implicit_correction", confidence=0.9, band=">=30"), True),
    (rec("s", "parakeet", "implicit_correction", confidence=0.7, band=">=30"), False),       # heard unclearly
    (rec("s", "parakeet", "implicit_correction", confidence=0.9, band="10-20"), False),      # noisy
    (rec("s", "parakeet", "implicit_correction", confidence=0.9, band="<10"), False),
    (rec("s", "parakeet", "implicit_correction", confidence=0.9, band="unknown"), False),
    (rec("s", "parakeet", "implicit_correction", confidence=None, band=">=30"), False),
    (rec("s", "parakeet", "implicit_correction", confidence=True, band=">=30"), False),
    (rec("s", "parakeet", redacted=True), False),
    # Quality makes only an implicit correction count: a no, however clear, is no evidence of what was meant.
    ({**rec("s", "parakeet", "rejected_no"), "meant_confidence": 0.99, "meant_snr_band": ">=30"}, False),
    ({**rec("s", "parakeet", "expired_or_unrelated"), "meant_confidence": 0.99, "meant_snr_band": ">=30"}, False),
])
def test_only_verified_evidence_counts(record, ok):
    assert asr_context.verified(record, found()) is ok


def test_a_correction_needs_separate_runs():
    assert asr_context.corrected_phrases([rec("s1", "parakeet"), rec("s1", "parakeet")]) == []
    assert asr_context.corrected_phrases([rec("s1", "parakeet"), rec("s2", "parakeet")]) == ["parakeet"]
    assert asr_context.corrected_phrases([rec("s1", "parakeet"), rec("s2", "parakeet", "rejected_no")]) == []


def test_most_recent_first_and_capped(monkeypatch):
    monkeypatch.setitem(CORRECTIONS, "max_phrases", 2)
    rows = []
    for i, name in enumerate(("parakeet", "yabai", "kiara")):
        rows += [rec("s1", name, at=100.0 + i), rec("s2", name, at=200.0 + i)]
    assert asr_context.corrected_phrases(rows) == ["kiara", "yabai"]
    monkeypatch.setitem(CORRECTIONS, "max_phrases", 0)
    assert asr_context.corrected_phrases(rows) == []


# -- 2. the compiler's own stages ----------------------------------------------------------------

def test_a_span_the_scrub_finds_a_secret_in_is_never_learned(monkeypatch):
    from backend.core import voice_memory
    monkeypatch.setattr(voice_memory, "scrub", lambda text, known=frozenset(): ("", 1 if "parakeet" in text else 0))
    rows = [rec("s1", "parakeet"), rec("s2", "parakeet"), rec("s1", "yabai"), rec("s2", "yabai")]
    assert asr_context.corrected_phrases(rows) == ["yabai"]


def test_a_policy_that_does_not_hold_learns_nothing(monkeypatch):
    for bad in ({}, dict(CORRECTIONS, min_sessions=0), dict(CORRECTIONS, implicit_min_confidence=2),
                dict(CORRECTIONS, min_token_chars=0)):
        monkeypatch.setattr(policy_file, "section", lambda n, *a, b=bad, **k: dict(b))
        asr_context._SAID.clear()
        assert asr_context.corrections_policy() is None
        assert asr_context.corrected_phrases([rec("s1", "parakeet"), rec("s2", "parakeet")]) == []


def test_the_shipped_policy_holds(monkeypatch):
    monkeypatch.undo()
    assert asr_context.corrections_policy() is not None


def test_unreadable_records_learn_nothing_and_never_raise(monkeypatch):
    assert asr_context.corrected_phrases(["junk", {"pairs": "x"}, {"outcome": "confirmed_yes", "pairs": [1]}]) == []
    monkeypatch.setattr(ho, "records", lambda now=None: 1 / 0)
    assert asr_context.corrected_phrases() == []


# -- 3. one entity, one slot ------------------------------------------------------------------------

def test_a_correction_of_a_remembered_name_takes_no_second_slot(monkeypatch):
    async def memory_names(**kw):
        return [], []
    from backend.core import voice_memory
    monkeypatch.setattr(asr_context, "memory_phrases", lambda *a, **k: ["parakeet"])
    monkeypatch.setattr(voice_memory, "get_voice_memory",
                        lambda: type("M", (), {"bias_sources": staticmethod(memory_names)})())
    monkeypatch.setattr(asr_context, "_policy_or_none", lambda: {"memory_phrases": 8, "memory_rows": 10,
                                                                 "min_fact_confidence": 0.9, "max_phrases": 50})
    monkeypatch.setattr(ho, "records", lambda now=None: [rec("s1", "Parakeet"), rec("s2", "Parakeet"),
                                                         rec("s1", "yabai"), rec("s2", "yabai")])
    assert asyncio.run(asr_context.remembered_phrases()) == ["parakeet", "yabai"]


def test_the_list_keeps_one_slot_per_entity_case_folded_and_drops_the_quarantined(monkeypatch):
    sent: List[Any] = []

    async def send(phrases, digest):
        sent.append(phrases)
        return True
    reg = asr_context.AsrContextRegistry(send, agents=lambda: ["jarvis"], aliases=lambda: [])
    reg._running = {"parakeet": ("Parakeet", 1)}
    reg._remembered = ["parakeet", "yabai", "kiara"]
    monkeypatch.setattr(asr_bias_ledger, "quarantined", lambda now=None: {"kiara"})
    monkeypatch.setattr(asr_context, "_policy_or_none", lambda: {"max_phrases": 50})
    assert reg.phrases() == ["jarvis", "parakeet", "yabai"]                    # Parakeet once; kiara held


# -- 4. no promote -> quarantine -> re-promote cycle --------------------------------------------------

def test_a_released_phrase_comes_back_only_on_evidence_newer_than_its_release(monkeypatch):
    monkeypatch.setattr(asr_bias_ledger, "policy", lambda: {
        "spike_half_life_s": 3600.0, "spike_min_unaddressed": 3, "spike_ratio": 3.0, "quarantine_s": 100.0,
        "max_quarantine_s": 1000.0})
    if True:
        for _ in range(4):
            asr_bias_ledger.note("the parakeet again", addressed=False, phrases=["parakeet"], now=1000.0)
        assert asr_bias_ledger.quarantined(now=1050.0) == {"parakeet"}
        assert asr_bias_ledger.released(now=1050.0) == {}                   # still held: not released
        released = asr_bias_ledger.released(now=5000.0)
        assert set(released) == {"parakeet"} and released["parakeet"] == pytest.approx(1100.0)
        monkeypatch.setattr(asr_bias_ledger, "released", lambda now=None: {"parakeet": 1100.0})
        monkeypatch.setattr(asr_bias_ledger, "quarantined", lambda now=None: set())
        old = [rec("s1", "parakeet", at=900.0), rec("s2", "parakeet", at=950.0)]
        assert asr_context.corrected_phrases(old) == []                       # the evidence that got it held
        fresh = old + [rec("s3", "parakeet", at=1200.0), rec("s4", "parakeet", at=1300.0)]
        assert asr_context.corrected_phrases(fresh) == ["parakeet"]
        one_fresh = old + [rec("s3", "parakeet", at=1200.0)]
        assert asr_context.corrected_phrases(one_fresh) == []                 # fresh runs, counted alone


def test_a_phrase_seen_but_never_held_is_not_released(monkeypatch):
    monkeypatch.setattr(asr_bias_ledger, "policy", lambda: {
        "spike_half_life_s": 3600.0, "spike_min_unaddressed": 3, "spike_ratio": 3.0, "quarantine_s": 100.0,
        "max_quarantine_s": 1000.0})
    asr_bias_ledger.note("the parakeet", addressed=True, phrases=["parakeet"], now=1000.0)
    assert asr_bias_ledger.released(now=5000.0) == {}


def test_a_phrase_held_now_is_never_promoted(monkeypatch):
    monkeypatch.setattr(asr_bias_ledger, "quarantined", lambda now=None: {"parakeet"})
    assert asr_context.corrected_phrases([rec("s1", "parakeet"), rec("s2", "parakeet")]) == []


# -- the outcome ledger feeds it -------------------------------------------------------------------------

def test_an_implicit_correction_keeps_how_clearly_its_re_utterance_was_heard(monkeypatch, tmp_path):
    from tests.voice.test_hearing_outcomes import OUTCOMES, EVIDENCE, seen
    real = policy_file.section
    sections = {"asr_outcomes": OUTCOMES, "asr_evidence": EVIDENCE,
                "asr_lattice": {"lock_min_confidence": 0.9, "wake_junction_words": 2}}
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: dict(sections[n]) if n in sections
                        else real(n, *a, **k))
    monkeypatch.setattr(ho, "ledger_path", lambda: tmp_path / "o.json")
    ho.reset_for_tests()
    told: List[int] = []
    monkeypatch.setattr(asr_context, "note_outcomes_changed", lambda: told.append(1))
    import dataclasses
    ho.turn_seen(seen("u1", "jarvis open the era file", 0, 4, unsure=True))
    again = seen("u2", "jarvis open the kiara file", 6, 9)
    again = dataclasses.replace(again, evidence=dataclasses.replace(again.evidence, snr_db=35.0))
    entry = ho.turn_seen(again)
    assert entry["meant_confidence"] == 0.9 and entry["meant_snr_band"] == ">=30"   # the re-utterance's own
    assert entry["snr_band"] == "20-30"                                            # the misheard turn's
    assert told == [1]                                                        # the recogniser is told
    ho.reset_for_tests()


def test_a_kept_record_inside_a_loop_tells_the_recogniser_once_written(monkeypatch, tmp_path):
    told: List[int] = []
    monkeypatch.setattr(asr_context, "note_outcomes_changed", lambda: told.append(1))
    monkeypatch.setattr(ho._LEDGER, "keep", lambda entry: True)

    async def go():
        ho._keep({"at": 1.0})
        assert told == []
        await asyncio.gather(*list(ho._PENDING))
        await asyncio.sleep(0)
    asyncio.run(go())
    assert told == [1]
    monkeypatch.setattr(ho._LEDGER, "keep", lambda entry: False)

    async def refused():
        ho._keep({"at": 1.0})
        await asyncio.gather(*list(ho._PENDING))
        await asyncio.sleep(0)
    asyncio.run(refused())
    assert told == [1]                                                        # not written: not told
    ho._keep({"at": 1.0})                                                     # no loop: written now, refused
    assert told == [1]


def test_note_outcomes_changed_rebuilds_the_current_list(monkeypatch):
    marks: List[str] = []
    reg = type("R", (), {"note_memory_changed": lambda self, kind="": marks.append(kind)})()
    monkeypatch.setattr(asr_context, "_CURRENT", reg)
    asr_context.note_outcomes_changed()
    assert marks == ["outcomes"]
    monkeypatch.setattr(asr_context, "_CURRENT", None)
    asr_context.note_outcomes_changed()                                       # no registry: nothing, no fault

"""A misheard sentence may be repaired by its sounds -- and nothing that was not said may be.

The corpus (``fixtures/hearing_repair_corpus.json``) holds made-up sentences:
names split into other words, words that only sound like the name, and a
phone call's side of ordinary talk. Each of the last two is tried with EVERY
way a brain could put the name into it, so "no false repair" is not one
lucky example.
"""
from __future__ import annotations

import dataclasses
import json
import time
from pathlib import Path
from typing import Iterator, Tuple

import pytest

from backend.core import policy_file
from backend.voice import hearing_repair as hr
from backend.voice import phonemes as ph

CORPUS = json.loads((Path(__file__).parent / "fixtures" / "hearing_repair_corpus.json").read_text(encoding="utf-8"))
OWNER = hr.Sound(verified=True, snr_db=54.0)
NAMES = ("jarvis", "hey jarvis")


@pytest.fixture(scope="module")
def found() -> hr.Policy:
    out = hr.policy()
    assert out is not None and out.enabled
    return out


def judge(heard: str, said: str, found: hr.Policy, **kw) -> hr.Verdict:
    return hr.judge(heard, said, in_turn=kw.pop("in_turn", "jarvis" in heard.split()), sound=kw.pop("sound", OWNER),
                    found=found)


def traps(heard: str) -> Iterator[str]:
    """Every reading that puts the name in place of up to four words, or a made-up command after it."""
    words = heard.split()
    for i in range(len(words)):
        for j in range(i, min(len(words), i + 4) + 1):
            for name in NAMES:
                yield " ".join([*words[:i], name, *words[j:]])
    for command in CORPUS["invented_commands"]:
        for name in NAMES:
            yield f"{name} {command}"


# -- the corpus ----------------------------------------------------------------------------------

def test_mis_split_sentences_are_repaired(found):
    missed = [x["heard"] for x in CORPUS["mis_splits"] if not judge(x["heard"], x["meant"], found).stands]
    # A lost word, a word taken for another, and an added sound: refused rather than guessed.
    assert missed == ["hey jar vis can ya hear me", "jar vis plays some music", "hey jar visor you there"]


@pytest.mark.parametrize("kind, least", [("foils", 25), ("phone_calls", 50)])
def test_talk_that_never_named_jarvis_is_never_given_the_name(found, kind, least):
    assert len(CORPUS[kind]) >= least
    false = [(s, t) for s in CORPUS[kind] for t in traps(s) if judge(s, t, found).stands]
    assert false == []


def test_a_name_heard_badly_never_carries_a_command_that_was_not_said(found):
    def last(text: str) -> str:
        return text.split("jarvis ", 1)[-1]
    false = [(x["heard"], f"{n} {c}") for x in CORPUS["mis_splits"] for c in CORPUS["invented_commands"] for n in NAMES
             if c != last(x["meant"]) and judge(x["heard"], f"{n} {c}", found).stands]
    assert false == []


# -- the two parts, each on its own --------------------------------------------------------------

@pytest.mark.parametrize("heard, said, why", [
    ("garbage can you help me", "jarvis can you help me", "wake"),
    ("hey jar bis open the window", "hey jarvis delete the window", "known_words"),
    ("hey jar biscayami", "hey jarvis", "length"),
    ("hey jar biscayami", "hey jarvis cancel my meeting", "length"),
    ("hey jar bis zzubdak", "hey jarvis mail everyone", "command"),
    ("can you here me", "can you hear me", "no_name"),
    ("no jar vis", "jarvis", "length"),
    ("hey jar vis open", "hey jarvis close", "known_words"),
])
def test_why_a_repair_is_refused(found, heard, said, why):
    verdict = judge(heard, said, found)
    assert (verdict.stands, verdict.why) == (False, why)


def test_the_scores_are_those_of_the_parts(found):
    verdict = judge("hey jar biscayami", "hey jarvis can you hear me", found)
    assert verdict.stands and verdict.wake == pytest.approx(0.95) and 0.6 < verdict.command < 0.7
    only_name = judge("hey jar vis can you hear me", "hey jarvis can you hear me", found)
    assert only_name.stands and only_name.command is None and only_name.wake > 0.95
    assert judge("hey jarvis", "hey jarvis", found) == hr.Verdict(True)


@pytest.mark.parametrize("key, over", [("min_wake_phonetic_score", 0.951), ("min_command_phonetic_score", 0.7),
                                       ("max_phoneme_length_ratio", 1.9), ("max_phonemes", 15)])
def test_each_limit_of_the_policy_is_held(found, key, over):
    tight = dataclasses.replace(found, **{key: over})
    assert not judge("hey jar biscayami", "hey jarvis can you hear me", tight).stands


def test_a_score_at_its_limit_stands(found):
    at = judge("hey jar biscayami", "hey jarvis can you hear me", found)
    exact = dataclasses.replace(found, min_wake_phonetic_score=at.wake, min_command_phonetic_score=at.command,
                                max_phoneme_length_ratio=2.0, max_phonemes=16, far_min_snr_db=54.0)
    assert judge("hey jar biscayami", "hey jarvis can you hear me", exact).stands
    assert judge("hey jar vis", "hey jarvis", dataclasses.replace(found, sure_score=judge(
        "hey jar vis", "hey jarvis", found).wake), sound=hr.Sound()).stands


@pytest.mark.parametrize("sound", [hr.Sound(), hr.Sound(False, 54.0), hr.Sound(True, None), hr.Sound(True, 14.9)])
def test_a_far_repair_needs_the_owners_clean_voice_and_a_near_one_does_not(found, sound):
    far = judge("hey jar biscayami", "hey jarvis can you hear me", found, sound=sound)
    assert (far.stands, far.why) == (False, "far_unverified")
    assert judge("hey jar vis can you hear me", "hey jarvis can you hear me", found, sound=sound).stands


def test_words_that_are_words_are_rewritten_only_by_a_near_match(found):
    """near_cost at most, or sure_score of their own sounds."""
    assert judge("a jar vis", "hey jarvis", found).stands
    none = dataclasses.replace(found, near_cost=0.0)
    assert judge("a jar vis", "hey jarvis", none).why == "known_words"
    assert judge("hey jar vis open safaris", "hey jarvis open safari", none).stands


def test_what_was_not_heard_counts_against_a_word_only_between_sounds_of_words(found):
    """A sound said and not heard belongs to the sounds on both sides of it."""
    unheard = [ph.Step(None, 0, (1, 0), 0.9)]
    assert not hr._near(unheard, [True, True], found)
    assert hr._near(unheard, [True, False], found) and hr._near(unheard, [False, True], found)


def test_words_exactly_as_near_as_they_must_be_stand(found):
    steps = [ph.Step(0, 0, (0, 0), 0.5), ph.Step(1, 1, (1, 1), 0.0)]
    exact = dataclasses.replace(found, near_cost=0.0, sure_score=0.75)
    assert hr._near(steps, [True, True], exact)
    assert not hr._near(steps, [True, True], dataclasses.replace(exact, sure_score=0.76))


def test_a_name_alone_may_be_a_far_repair(found):
    strict = dataclasses.replace(found, sure_score=0.99)
    assert judge("hey jar vis", "hey jarvis", strict, sound=hr.Sound()).why == "far_unverified"
    assert judge("hey jar vis", "hey jarvis", strict).stands


def test_a_length_within_the_slack_is_not_a_ratio(found):
    assert judge("a jar vis", "hey jarvis", dataclasses.replace(found, length_slack=0)).stands      # 1 for 2: the ratio's edge
    strict = dataclasses.replace(found, max_phoneme_length_ratio=1.5)
    assert judge("a jar vis", "hey jarvis", strict).stands
    assert judge("a jar vis", "hey jarvis", dataclasses.replace(strict, length_slack=0)).why == "length"


def test_a_name_already_in_the_turn_lets_the_rest_be_judged(found):
    assert judge("yuhirmi", "you hear me", found, in_turn=True).stands
    assert judge("yuhirmi", "you hear me", found, in_turn=False).why == "no_name"


# -- the policy ----------------------------------------------------------------------------------

def _policy(monkeypatch, **over):
    shipped = policy_file.section("repair")
    monkeypatch.setattr(policy_file, "section", lambda n: {**shipped, **over} if n == "repair" else {})


@pytest.mark.parametrize("over", [
    {"min_wake_phonetic_score": 0.0}, {"min_command_phonetic_score": 1.1}, {"sure_score": "x"},
    {"max_phoneme_length_ratio": 0.9}, {"max_phonemes": 0}, {"length_slack": -1}, {"near_cost": -0.1}, {"sounds": {}}])
def test_a_policy_that_does_not_hold_repairs_nothing(monkeypatch, over):
    _policy(monkeypatch, **over)
    assert hr.policy() is None
    assert hr.judge("jar vis", "jarvis", in_turn=False, sound=OWNER) == hr.Verdict(False, "off")


def test_the_edges_of_a_policy_hold_and_it_is_read_again_when_it_changes(monkeypatch):
    _policy(monkeypatch, max_phoneme_length_ratio=1, max_phonemes=1, length_slack=0, near_cost=0, sure_score=1.0)
    assert hr.policy() is not None and hr.policy() is hr.policy()
    _policy(monkeypatch, enabled=False)
    assert hr.judge("jar vis", "jarvis", in_turn=False, sound=OWNER).why == "off"


def test_a_fault_repairs_nothing(monkeypatch, found):
    monkeypatch.setattr(ph, "align", lambda *a: 1 / 0)
    assert judge("jar vis", "jarvis", found) == hr.Verdict(False, "fault")


def test_the_log_holds_scores_and_no_word(found, caplog):
    with caplog.at_level("INFO"):
        judge("hey jar biscayami", "hey jarvis can you hear me", found)
        judge("hey jar vis", "hey jarvis", found)
    assert "stands (wake 0.95, command 0.6" in caplog.text and "command -)" in caplog.text
    assert "biscayami" not in caplog.text and "hear me" not in caplog.text


# -- the sounds ----------------------------------------------------------------------------------

def test_every_line_of_the_dictionary_is_found_where_it_lies():
    lines = ph._DICTIONARY.read_text(encoding="ascii").splitlines()
    words = [x.split(" ", 1)[0] for x in lines]
    assert words == sorted(words) and len(set(words)) == len(words) > 100_000
    for line in [*lines[:3], *lines[::997], *lines[-3:]]:
        word, phones = line.split(" ", 1)
        assert ph._looked_up(word) == ph._plain(phones)
    for word in ("aaaaaa", "biscayami", "zzzzzz", "jarvisx"):
        assert ph._looked_up(word) is None and not ph.known(word)
    assert ph.known("jarvis") and ph.sounds("jarvis") == ("JH", "AA", "R", "V", "AX", "S")


@pytest.mark.parametrize("word, read", [
    ("biscayami", "B IH S K EY AE M IY"), ("yuhirmi", "Y AH HH ER M IY"), ("knightish", "N AY T IH SH"),
    ("phex", "F EH K S"), ("zzz", "Z Z"), ("o'zub", "AA Z AH B"), ("nablaze", "N AE B L AE Z")])
def test_a_word_no_dictionary_holds_is_read_by_its_spelling(word, read):
    assert ph._spelled(word) == tuple(read.split())


def test_words_keep_their_apostrophes_and_lose_everything_else():
    assert ph.words_of("Hey, JARVIS -- what’s up?") == ["hey", "jarvis", "what's", "up"]
    assert ph.words_of(None) == []


def test_sounds_cost_what_the_policy_says(found):
    swap, lost = found.costs.swap, found.costs.lost
    assert swap["B", "V"] == swap["V", "B"] == 0.1 and swap["V", "L"] == 1.0 and swap["AA", "AA"] == 0.0
    assert swap["AX", "UW"] == swap["UW", "AX"] == 0.2 and swap["AA", "K"] == swap["K", "AA"] == 1.0
    assert swap["IY", "IH"] == pytest.approx(0.6 * 0.2 + 0.5 * 0.2) and swap["AH", "ER"] == pytest.approx(0.06 + 0.3)
    assert swap["JH", "G"] == pytest.approx(0.3 + 0.16) and swap["P", "B"] == pytest.approx(0.25)
    assert swap["OW", "AA"] == pytest.approx(0.6 * 0.5 + 0.5 * 0.2 + 0.15)
    assert (lost["AX"], lost["AA"], lost["S"], lost["HH"]) == (0.3, 0.7, 0.8, 0.3)


def test_a_cost_outside_its_range_is_refused():
    sounds = policy_file.section("repair")["sounds"]
    for broken in ({"close": {"B-V": 1.5}}, {"lost": {**sounds["lost"], "stop": -0.1}},
                   {"lost": {**sounds["lost"], "twin": 2}}):
        with pytest.raises(ValueError):
            ph.Costs({**sounds, **broken})


def _walk(a: str, b: str, found: hr.Policy) -> Tuple[list, float]:
    steps = ph.align(a.split(), b.split(), found.costs).steps
    return [(s.first, s.second, s.at) for s in steps], round(sum(s.cost for s in steps), 6)


def test_the_alignment_is_the_cheapest_and_says_where_each_sound_went(found):
    assert _walk("B AA", "V AA", found) == ([(0, 0, (0, 0)), (1, 1, (1, 1))], 0.1)
    assert _walk("B AX", "B", found) == ([(0, 0, (0, 0)), (1, None, (1, 1))], 0.3)
    assert _walk("B", "AX B", found) == ([(None, 0, (0, 0)), (0, 1, (0, 1))], 0.3)
    assert _walk("", "HH", found) == ([(None, 0, (0, 0))], 0.3) and _walk("", "", found) == ([], 0)


def test_two_alike_are_said_as_one(found):
    """"jarvis stop": one S for both."""
    assert _walk("S T", "S S T", found)[1] == 0.1
    assert judge("hey jar vistop", "hey jarvis stop", found).stands


def test_a_part_holds_its_own_sounds_and_its_edges_only_when_asked(found):
    a = ph.align("AX JH AX AA AX K".split(), "JH AA K".split(), found.costs)
    assert [s.first for s in a.part(0, 2, edges=False)] == [1, 2, 3]
    assert [s.first for s in a.part(0, 2, edges=True)] == [0, 1, 2, 3, 4]
    assert [s.first for s in a.part(2, 3, edges=True)] == [4, 5] and a.part(0, 0, edges=False) == ()


def test_a_sentence_is_aligned_well_inside_a_turn(found):
    first = ph.phrase("jar biscayami".split())
    second = ph.phrase("jarvis can you hear me".split())
    took = []
    for _ in range(50):
        began = time.perf_counter()
        ph.align(first, second, found.costs)
        took.append(time.perf_counter() - began)
    assert min(took) < 0.0005

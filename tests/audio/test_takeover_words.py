"""The words of turns taken over together are said once, in the order they were said.

2026-11-30 19:02:11 (live): a takeover of a takeover ran with "...can you see
me like moving screens and real time like windows and real time okay jarvis
karen can you see me like moving screens". The recogniser had handed a
stretch of the earlier turn over again, and the turns' words were joined end
to end.
"""
from __future__ import annotations

import asyncio
from typing import Any, List

import pytest

from backend.audio import mac_voice_loop as mvl
from backend.core import policy_file

A = "jarvis can you see me moving my window and real time"
B = "okay jarvis karen can you see me like moving screens and real time like windows and real time"
C = "okay jarvis karen can you see me like moving screens"


@pytest.fixture
def least(monkeypatch):
    real = policy_file.section
    holder = {"voice_takeover": {"min_overlap_words": 2}}
    monkeypatch.setattr(policy_file, "section", lambda name: holder[name] if name in holder else real(name))
    return holder


def test_the_live_takeover_of_a_takeover_says_each_stretch_once(least):
    first = mvl.merge_turn_words([A, B])
    assert first == f"{A} {B}"
    assert mvl.merge_turn_words([first, C]) == first
    assert mvl.merge_turn_words([A, B, C]) == first


def test_a_part_is_joined_after_the_words_it_shares_with_the_end(least):
    assert mvl.merge_turn_words(["open safari and go to", "go to youtube"]) == "open safari and go to youtube"


def test_the_longest_shared_run_is_the_one_taken(least):
    assert mvl.merge_turn_words(["x a b a b", "a b a b c"]) == "x a b a b c"


def test_one_shared_word_is_a_coincidence_not_a_repeat(least):
    assert mvl.merge_turn_words(["watch it in real time", "time to go"]) == "watch it in real time time to go"


def test_what_came_before_running_whole_inside_the_part_is_replaced_by_it(least):
    assert mvl.merge_turn_words(["open notes", "jarvis open notes please"]) == "jarvis open notes please"


def test_a_short_part_is_never_dropped_as_a_repeat(least):
    assert mvl.merge_turn_words(["open notes yes", "yes"]) == "open notes yes yes"
    assert mvl.merge_turn_words(["yes", "say yes to it"]) == "yes say yes to it"


def test_words_are_compared_as_read_and_kept_as_said(least):
    assert mvl.merge_turn_words(["Go to YouTube.", "go to youtube now"]) == "go to youtube now"
    assert mvl.merge_turn_words(["Open Safari, and play it", "PLAY IT loud!"]) == "Open Safari, and play it loud!"


def test_empty_parts_add_nothing(least):
    assert mvl.merge_turn_words(["", "  ", "open notes", ""]) == "open notes"
    assert mvl.merge_turn_words([]) == ""


def test_the_policy_sets_how_long_a_repeat_must_be(least):
    least["voice_takeover"] = {"min_overlap_words": 3}
    assert mvl.merge_turn_words(["open safari and go to", "go to youtube"]) == \
        "open safari and go to go to youtube"
    assert mvl.merge_turn_words(["a b c d", "b c d e"]) == "a b c d e"


@pytest.mark.parametrize("section", [None, {}, {"min_overlap_words": -1}, {"min_overlap_words": "x"},
                                     {"min_overlap_words": 0}])
def test_with_the_policy_unreadable_every_word_is_kept(least, section):
    least["voice_takeover"] = section
    assert mvl.merge_turn_words([A, B, C]) == f"{A} {B} {C}"


def test_the_shipped_policy_holds():
    assert mvl.takeover_min_overlap_words() == 2


def test_the_takeover_runs_with_the_merged_words(least):
    """``VoiceLoop._overtake``: every earlier unanswered turn is superseded
    by, and the new turn runs with, the merged words."""
    vl = mvl.VoiceLoop(speak=lambda k, t: asyncio.sleep(0, True))
    vl._words_of.update({"u1": A, "u2": f"{A} {B}"})
    superseded: List[Any] = []

    async def supersede(uid, text, reason=""):
        superseded.append((uid, text))
        vl._superseded[uid] = text
    vl._supersede = supersede                                            # type: ignore[assignment]
    vl._unanswered = lambda c: True                                      # type: ignore[assignment]
    out = asyncio.run(vl._overtake("u3", [("u2", "c2")], C))
    assert out == f"{A} {B}" and superseded == [("u2", f"{A} {B}")] and vl._words_of["u3"] == out


def test_earlier_words_ending_the_new_part_are_found(least):
    assert mvl.merge_turn_words(["open notes", "jarvis open notes"]) == "jarvis open notes"
    assert mvl.merge_turn_words(["jarvis open notes", "open notes"]) == "jarvis open notes"


def test_a_policy_of_one_word_counts_a_single_shared_word(least):
    least["voice_takeover"] = {"min_overlap_words": 1}
    assert mvl.merge_turn_words(["watch it in real time", "time to go"]) == "watch it in real time to go"

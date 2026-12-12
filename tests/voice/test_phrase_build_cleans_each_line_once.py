"""A build of the recogniser's phrases cleans each remembered line once, not once per turn.

2026-11-28 12:33:38, live: a 2.0 s stall of the event loop while Safari
launched. A worker thread was inside ``spoken_secrets`` for
``asr_context.memory_phrases``: every remembered line was scrubbed again on
every build -- 52 builds in a 50-minute session, 0.3 s of pure Python each on
an idle machine -- and a worker in pure Python holds the interpreter lock.
"""
from __future__ import annotations

import threading

import pytest

from backend.core import policy_file
from backend.core import voice_memory as vm
from backend.voice import asr_context as ac
from tests.voice.test_asr_bias_compiler import M

ROWS = [M(vm.FACT, 10, "My friend Mike McDonald uses an iPhone."),
        M(vm.FACT, 9, "I met Priya Raman in Lisbon."),
        M(vm.FACT, 8, "My friend Mike McDonald uses an iPhone.")]          # the same line twice


@pytest.fixture(autouse=True)
def _fresh():
    ac._CLEANED[:] = []
    yield
    ac._CLEANED[:] = []


@pytest.fixture
def cleaned(monkeypatch):
    seen = []
    real = ac._clean

    def counting(line: str) -> str:
        seen.append(line)
        return real(line)
    monkeypatch.setattr(ac, "_clean", counting)
    return seen


def test_a_second_build_cleans_only_the_lines_it_has_not_seen(cleaned):
    first = ac.memory_phrases(ROWS, 20)
    assert sorted(cleaned) == sorted(set(cleaned)) and len(cleaned) == 2   # a line said twice: cleaned once
    del cleaned[:]
    more = ROWS + [M(vm.FACT, 11, "I spoke with Dana Whitlock about the Tahoe trip.")]
    second = ac.memory_phrases(more, 20)
    assert cleaned == ["I spoke with Dana Whitlock about the Tahoe trip."]
    assert set(first) <= set(second) and "dana whitlock" in second


def test_the_phrases_are_the_same_with_and_without_what_was_remembered(monkeypatch):
    remembered = [ac.memory_phrases(ROWS, 20), ac.memory_phrases(ROWS, 20)]
    monkeypatch.setattr(ac, "_cleaned_lines", lambda: (ac._clean, lambda: None))
    assert remembered == [ac.memory_phrases(ROWS, 20)] * 2


def test_only_the_last_builds_lines_are_kept(cleaned):
    ac.memory_phrases(ROWS, 20)
    ac.memory_phrases(ROWS[1:2], 20)                                       # the memory moved on
    assert list(ac._CLEANED[1]) == ["I met Priya Raman in Lisbon."]
    del cleaned[:]
    ac.memory_phrases(ROWS, 20)
    assert cleaned == ["My friend Mike McDonald uses an iPhone."]          # forgotten, so cleaned again


def test_a_changed_egress_policy_forgets_every_line(cleaned, monkeypatch):
    ac.memory_phrases(ROWS, 20)
    del cleaned[:]
    real = policy_file.section
    changed = dict(real("egress"), _changed_for_this_test=True)
    monkeypatch.setattr(policy_file, "section", lambda name: changed if name == "egress" else real(name))
    ac.memory_phrases(ROWS, 20)
    assert len(cleaned) == 2


def test_a_line_that_could_not_be_read_is_not_remembered_as_read(monkeypatch):
    calls = []
    real = ac._clean

    def failing_once(line: str) -> str:
        calls.append(line)
        return "" if len(calls) == 1 else real(line)                       # scrub's answer to a fault: nothing kept
    monkeypatch.setattr(ac, "_clean", failing_once)
    assert ac.memory_phrases(ROWS[:1], 20) == []
    assert "mike mcdonald" in ac.memory_phrases(ROWS[:1], 20) and len(calls) == 2


def test_without_a_readable_policy_nothing_is_remembered(cleaned, monkeypatch):
    real = policy_file.section

    def unreadable(name):
        if name == "egress":
            raise RuntimeError("policy unreadable")
        return real(name)
    monkeypatch.setattr(policy_file, "section", unreadable)
    clean, keep = ac._cleaned_lines()
    assert clean is ac._clean
    keep()
    assert ac._CLEANED == []


def test_two_builds_at_once_leave_one_whole_build_kept():
    errors = []

    def build(rows):
        try:
            for _ in range(20):
                ac.memory_phrases(rows, 20)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
    threads = [threading.Thread(target=build, args=(rows,)) for rows in (ROWS, ROWS[1:2])]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors
    assert set(ac._CLEANED[1]) in ({"I met Priya Raman in Lisbon."},
                                   {"I met Priya Raman in Lisbon.", "My friend Mike McDonald uses an iPhone."})

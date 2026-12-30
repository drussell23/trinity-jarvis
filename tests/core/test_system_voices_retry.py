"""A voice list that could not be read is asked for again (``system_voices``).

2026-12-27, three boots of three: `say -v ?` did not answer inside its 3 s
(the Mac was busy starting JARVIS), and "could not be read" was kept for the
life of the process as if it were the list. Daniel is installed; the session
said "No installed voice renders Daniel; not speaking it", dropped every
line spoken through `say`, and the checklist read "Voice: not ready".
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from backend.core import policy_file, system_voices as sv

CATALOG = "Daniel              en_GB    # Hello! My name is Daniel.\n"
RETRY = {"timeout_s": 3, "retry_first_s": 2, "retry_backoff": 2.0, "retry_max_s": 60}


@pytest.fixture
def say(monkeypatch):
    """`say -v ?` as a script of answers; the clock is the test's."""
    held = SimpleNamespace(answers=[], asked=[], now=1000.0, present=True)

    def run_bounded(argv, *, timeout, text):
        held.asked.append(timeout)
        answer = held.answers.pop(0) if held.answers else None
        return None if answer is None else SimpleNamespace(returncode=0, stdout=answer)

    from backend.core import bounded_subprocess
    monkeypatch.setattr(bounded_subprocess, "run_bounded", run_bounded)
    monkeypatch.setattr(sv, "_now", lambda: held.now)
    monkeypatch.setattr(sv, "_say_present", lambda: held.present)
    monkeypatch.setattr(policy_file, "section", lambda name: dict(RETRY) if name == "voice_catalog" else {})
    monkeypatch.delenv("JARVIS_VOICE_CATALOG_TIMEOUT_S", raising=False)
    sv.reset_for_tests()
    yield held
    sv.reset_for_tests()


def test_before_any_lookup_nothing_is_owed_a_wait(say):
    assert sv.retry_in_s() == 0.0 and not sv.catalog_known()


def test_a_lookup_that_timed_out_is_asked_again_and_the_list_is_then_known(say):
    say.answers = [None, CATALOG]
    assert sv.voice_catalog_raw() is None and not sv.catalog_known()
    say.now += 2.0                                          # retry_first_s has passed
    assert sv.voice_catalog_raw() == CATALOG and sv.catalog_known()
    assert len(say.asked) == 2


def test_it_is_not_asked_again_before_its_wait_and_the_wait_grows(say):
    say.answers = [None, None, None, CATALOG]
    waits = []
    for _ in range(3):
        sv.voice_catalog_raw()
        waits.append(sv.retry_in_s())
        asked = len(say.asked)
        say.now += waits[-1] - 0.01
        sv.voice_catalog_raw()                              # too soon: not asked
        assert len(say.asked) == asked
        say.now += 0.01
    assert waits == [2.0, 4.0, 8.0]
    assert sv.voice_catalog_raw() == CATALOG


def test_the_wait_never_exceeds_its_ceiling(say):
    say.answers = [None] * 12
    for _ in range(12):
        sv.voice_catalog_raw()
        say.now += sv.retry_in_s()
    assert sv.retry_in_s() == 60.0


def test_a_list_that_was_read_is_never_asked_for_again(say):
    say.answers = [CATALOG, "something else"]
    assert sv.voice_catalog_raw() == CATALOG
    say.now += 3600
    assert sv.voice_catalog_raw() == CATALOG and len(say.asked) == 1 and sv.retry_in_s() == 0.0


def test_a_machine_without_say_is_asked_once(say):
    """No `say` will not grow one: that answer is final (and is still "unknown", not "no voices")."""
    say.present = False
    assert sv.voice_catalog_raw() is None
    say.now += 3600
    assert sv.voice_catalog_raw() is None and say.asked == [] and not sv.catalog_known()


def test_the_time_limit_is_the_policys_and_the_environment_overrides_it(say, monkeypatch):
    say.answers = [None, None]
    sv.voice_catalog_raw()
    monkeypatch.setenv("JARVIS_VOICE_CATALOG_TIMEOUT_S", "7")
    sv.voice_catalog_raw(force=True)
    assert say.asked == [3.0, 7.0]


def test_an_unreadable_policy_still_asks_and_still_retries(say, monkeypatch):
    def gone(name):
        raise OSError("no policy")
    monkeypatch.setattr(policy_file, "section", gone)
    say.answers = [None, CATALOG]
    assert sv.voice_catalog_raw() is None and sv.retry_in_s() > 0
    say.now += sv.retry_in_s()
    assert sv.voice_catalog_raw() == CATALOG


def test_a_voice_is_not_remembered_as_missing_while_the_list_is_unknown(say, monkeypatch):
    """The speaking path's own memory (``_resolve_voice``): "no voice" was kept per name for the session."""
    from backend.core.supervisor import unified_voice_orchestrator as uvo
    monkeypatch.setattr(uvo, "_validated_voices", {})
    say.answers = [None, CATALOG]
    assert asyncio.run(uvo._resolve_voice("Daniel")) == ""          # unknown now: nothing to speak with
    assert "Daniel" not in uvo._validated_voices, "an unread list was remembered as a missing voice"
    say.now += 2.0
    assert asyncio.run(uvo._resolve_voice("Daniel")) == "Daniel"
    assert uvo._validated_voices == {"Daniel": "Daniel"}

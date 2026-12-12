"""An approval code is heard the way people say it: in pieces, with "jarvis"
and "um" in between, and a stammer -- and nobody is cut off mid-code.

2026-11-17 08:30-08:31, approving a message:

* "yeah jarvis ... you have my approval to send that message" was graded a
  WRONG code -- its "to" is a homophone of 2;
* "jarvis three four" (the daemon ended the turn at a pause) was graded a
  wrong code before "three five" was said: refused;
* the prompt ran out while the user was still answering, and each new prompt
  for the same message came with a new code.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from backend.core import voice_activity
from backend.core import voice_approval as va
from backend.core.ouroboros.governance.approval_provider import ApprovalStatus
from tests.core.test_voice_approval import (  # noqa: F401 -- fixtures
    STEPS, VOICE, _clean, _open, context, gate, surface, until)


def voice(audio: bytes = b"RIFF....") -> SimpleNamespace:
    return SimpleNamespace(audio=audio, client="jarvis-audiod", spoken=True, contaminated=False)


def spoken(digits: str) -> str:
    return " ".join(va._DIGIT_NAMES[int(d)] for d in digits)


@pytest.fixture(autouse=True)
def _quiet_room():
    voice_activity.reset()
    yield
    voice_activity.reset()


# -- what counts as a code tried ---------------------------------------------------------------

@pytest.mark.parametrize("heard,runs", [
    ("three four jarvis three four three five", ["343435"]),   # the name and a restart inside one code
    ("yeah jarvis jarvis jarvis you know jarvis and you have my approval to send that message", []),
    ("drivers you have my approval", []),
    ("jarvis three four", ["34"]),
    ("for seven to one", ["4721"]),                           # homophones beside real digits
    ("the code is 47 21", ["4721"]),
    ("three four, um, three five", ["3435"]),
    ("three four wait three five", ["34", "35"]),             # another word ends a run; both are tried
    ("i want to go for it", []),                              # homophones alone are words
])
def test_a_code_is_a_run_of_digits_with_a_real_digit_in_it(heard, runs):
    assert va.digit_runs(heard) == runs


@pytest.mark.parametrize("heard,yes", [
    ("3435", True), ("343435", True), ("33435", True), ("34435", True), ("3434355", True),
    ("345", False), ("3436", False), ("4353", False), ("343", False), ("34635", False),
])
def test_the_code_is_said_through_restarts_and_stutters_never_with_a_digit_missing_or_changed(heard, yes):
    assert va.says_code(heard, "3435") is yes


def test_fewer_digits_than_the_code_are_a_partial_answer():
    assert va.classify("three four", "3435", contaminated=False, code_heard=True) == va.ANSWER_PARTIAL
    assert va.classify("x", "3435", contaminated=False, code_heard=True, attempt="3435") == va.ANSWER_CODE
    assert va.classify("approval to send it", "3435", contaminated=False, code_heard=True) == va.ANSWER_NO_CODE


# -- an answer in pieces ---------------------------------------------------------------------------

async def test_a_code_said_across_two_turns_approves(surface, gate, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_APPROVAL_SETTLE_S", "5")
    provider = va.get_voice_approval()
    rid, task = await _open(provider)
    code = provider._requests[rid].code
    said = len(surface.said)
    await provider.handle_turn(voice(), f"jarvis {spoken(code[:2])}", utterance_id="u1")
    assert not task.done() and provider._requests[rid].attempts == 0 and len(surface.said) == said   # waits
    await provider.handle_turn(voice(), spoken(code[2:]), utterance_id="u2")
    assert (await task).status is ApprovalStatus.APPROVED


async def test_a_continuation_replaces_the_fragment_it_holds(surface, gate, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_APPROVAL_SETTLE_S", "5")
    provider = va.get_voice_approval()
    rid, task = await _open(provider)
    entry = provider._requests[rid]
    await provider.handle_turn(voice(), spoken(entry.code[:2]), utterance_id="u1")
    await provider.handle_turn(voice(), f"{spoken(entry.code[:2])} uh", utterance_id="u2", continues="u1")
    assert entry.attempt() == entry.code[:2]                          # not counted twice
    await provider.handle_turn(voice(), spoken(entry.code), utterance_id="u3", continues="u2")
    assert (await task).status is ApprovalStatus.APPROVED


async def test_a_word_between_the_digits_is_not_answered(surface, gate, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_APPROVAL_SETTLE_S", "5")
    provider = va.get_voice_approval()
    rid, task = await _open(provider)
    code = provider._requests[rid].code
    await provider.handle_turn(voice(), spoken(code[:2]), utterance_id="u1")
    said = len(surface.said)
    await provider.handle_turn(voice(), "jarvis", utterance_id="u2")         # a name, mid-code
    assert len(surface.said) == said and provider._requests[rid].attempt() == code[:2]
    await provider.handle_turn(voice(), spoken(code[2:]), utterance_id="u3")
    assert (await task).status is ApprovalStatus.APPROVED


async def test_a_sentence_with_to_in_it_is_not_a_wrong_code(surface, gate):
    provider = va.get_voice_approval()
    rid, task = await _open(provider)
    await provider.handle_turn(VOICE, "yeah jarvis you have my approval to send that message")
    assert provider._requests[rid].attempts == 0 and not task.done()
    assert va.spoken_code(provider._requests[rid].code) in surface.said[-1]
    task.cancel()


async def test_a_partial_code_is_judged_once_the_speaker_settles_and_says_what_was_heard(surface, gate,
                                                                                         monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_APPROVAL_SETTLE_S", "0.15")
    provider = va.get_voice_approval()
    rid, task = await _open(provider)
    entry = provider._requests[rid]
    code = entry.code
    await provider.handle_turn(voice(), spoken(code[:2]), utterance_id="u1")
    await until(lambda: entry.attempts == 1)
    assert f"I only heard {va.spoken_code(code[:2])}." in surface.said[-1] and va.spoken_code(code) in surface.said[-1]
    assert entry.code == code and entry.fragments == {}               # one code; the answer starts again
    await provider.handle_turn(voice(), spoken(code), utterance_id="u2")
    assert (await task).status is ApprovalStatus.APPROVED


async def test_nothing_is_judged_while_the_user_is_still_speaking(surface, gate, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_APPROVAL_SETTLE_S", "0.1")
    provider = va.get_voice_approval()
    rid, task = await _open(provider)
    entry = provider._requests[rid]
    await provider.handle_turn(voice(), spoken(entry.code[:2]), utterance_id="u1")
    for _ in range(6):                                                 # the daemon hears them go on
        voice_activity.note(voice_activity.HEARING, "three")
        await asyncio.sleep(0.05)
    assert entry.attempts == 0
    voice_activity.note(voice_activity.IDLE)
    await until(lambda: entry.attempts == 1)
    task.cancel()


async def test_the_speakers_learned_pause_decides_when_a_code_is_complete(surface, gate, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_APPROVAL_SETTLE_S", "60")         # unlearned: would wait a minute
    provider = va.get_voice_approval()
    rid, task = await _open(provider)
    entry = provider._requests[rid]
    await provider.handle_turn(voice(), spoken(entry.code[:2]), utterance_id="u1",
                               turn_timing={"pause_bound_ms": 80.0, "pause_mean_ms": 30.0})
    assert entry.pause_s == pytest.approx(0.08)
    await until(lambda: entry.attempts == 1, limit=2.0)
    task.cancel()


async def test_the_voice_is_checked_on_the_fullest_turn_of_the_answer(surface, gate, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_APPROVAL_SETTLE_S", "5")
    provider = va.get_voice_approval()
    rid, task = await _open(provider)
    code = provider._requests[rid].code
    first, long_turn, last = voice(b"R" * 10), voice(b"R" * 4000), voice(b"R" * 10)
    await provider.handle_turn(first, spoken(code[:1]), utterance_id="u1")
    await provider.handle_turn(long_turn, f"okay jarvis it's {spoken(code[1:3])}", utterance_id="u2")
    await provider.handle_turn(last, spoken(code[3:]), utterance_id="u3")
    assert (await task).status is ApprovalStatus.APPROVED and gate.asked[-1][1] is long_turn


# -- nobody is cut off ---------------------------------------------------------------------------

async def test_the_prompt_stays_open_while_a_code_is_being_said(surface, gate, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_APPROVAL_SETTLE_S", "0.3")
    provider = va.get_voice_approval()
    rid, task = await _open(provider, timeout_s=0.2)
    code = provider._requests[rid].code
    await provider.handle_turn(voice(), spoken(code[:2]), utterance_id="u1")
    await asyncio.sleep(0.25)                                          # past the time limit, mid-code
    assert not task.done()
    await provider.handle_turn(voice(), spoken(code[2:]), utterance_id="u2")
    assert (await task).status is ApprovalStatus.APPROVED


async def test_speaking_keeps_it_open_but_never_past_the_conversations_window(surface, gate, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_APPROVAL_SETTLE_S", "0.1")
    monkeypatch.setenv("JARVIS_CONVERSATION_IDLE_S", "1")
    provider = va.get_voice_approval()
    rid, task = await _open(provider, timeout_s=0.2)
    loop = asyncio.get_running_loop()
    started = loop.time()
    while not task.done() and loop.time() - started < 3.0:
        voice_activity.note(voice_activity.HEARING, "um")              # talking, never a code
        await asyncio.sleep(0.05)
    result = await task
    assert result.status is ApprovalStatus.EXPIRED and 0.3 < loop.time() - started < 1.6


async def test_the_code_said_again_gives_the_user_the_time_limit_again(surface, gate):
    provider = va.get_voice_approval()
    rid, task = await _open(provider, timeout_s=0.3)
    entry = provider._requests[rid]
    await asyncio.sleep(0.2)
    await provider.handle_turn(VOICE, "".join(str((int(d) + 1) % 10) for d in entry.code))   # wrong: said again
    await asyncio.sleep(0.2)                                           # past the first limit
    assert not task.done()
    await provider.handle_turn(VOICE, spoken(entry.code))
    assert (await task).status is ApprovalStatus.APPROVED


# -- one code for one action ----------------------------------------------------------------------

@pytest.fixture
def codes(monkeypatch):
    """The codes ``new_code`` would draw, in order."""
    drawn = iter(["1111", "2222", "3333", "4444"])
    monkeypatch.setattr(va, "new_code", lambda: next(drawn))


async def test_the_same_action_asked_again_is_asked_with_the_same_code(surface, gate, codes):
    provider = va.get_voice_approval()
    first = provider._requests[await provider.request(context())].code
    again = provider._requests[await provider.request(context())].code   # a new op for the same steps
    reworded = provider._requests[await provider.request(context([dict(STEPS[0], reason="a model's other words")]))].code
    other = provider._requests[await provider.request(context([{"text": "rm -rf x", "kind": "command"}]))].code
    assert (first, again, reworded, other) == ("1111", "1111", "1111", "2222")


async def test_an_approved_or_cancelled_code_is_not_used_again(surface, gate, codes):
    provider = va.get_voice_approval()
    rid, task = await _open(provider)
    await provider.handle_turn(VOICE, spoken("1111"))
    assert (await task).status is ApprovalStatus.APPROVED
    rid, task = await _open(provider)
    assert provider._requests[rid].code == "2222"
    await provider.handle_turn(VOICE, "cancel")
    assert (await task).status is ApprovalStatus.REJECTED
    assert provider._requests[await provider.request(context())].code == "3333"


async def test_a_refused_or_expired_prompt_keeps_its_code_for_the_next_ask(surface, gate, codes):
    provider = va.get_voice_approval()
    rid = await provider.request(context())
    assert (await provider.await_decision(rid, 0.05)).status is ApprovalStatus.EXPIRED
    assert provider._requests[await provider.request(context())].code == "1111"


async def test_a_code_lasts_the_conversations_window_and_no_longer(surface, gate, codes, monkeypatch):
    import time
    monkeypatch.setenv("JARVIS_CONVERSATION_IDLE_S", "60")
    provider = va.get_voice_approval()
    assert provider._requests[await provider.request(context())].code == "1111"
    key = next(iter(provider._issued))
    provider._issued[key] = ("1111", time.monotonic() - 61)            # asked longer ago than the window
    assert provider._requests[await provider.request(context())].code == "2222"


# -- the voice loop hands the approval the speaker's timing ----------------------------------------

async def test_the_voice_loop_gives_the_approval_the_turns_timing_and_no_other_taker():
    from backend.audio import mac_voice_loop as mvl

    seen = {}

    class Taker:
        def __init__(self, name):
            self.name = name

        def pending(self):
            return True

        async def handle_turn(self, utterance, transcript, **kw):
            seen[self.name] = kw
            return self.name == "enrollment_sample"

    loop = mvl.VoiceLoop.__new__(mvl.VoiceLoop)
    loop._samples, loop.device = {}, "jarvis-audiod"
    loop._utterance_of = lambda sample: None
    async def supersede(*a: object) -> None:          # a coroutine, as the loop's own is
        return None
    loop._supersede = supersede
    loop._record = lambda *a, **k: None
    loop._session_takers = lambda: [("voice_approval", Taker("voice_approval")),
                                    ("enrollment_sample", Taker("enrollment_sample"))]
    timing = {"pause_bound_ms": 1475.0}
    assert await loop._session_turn("u1", "three four", "", timing=timing)
    assert seen["voice_approval"]["turn_timing"] == timing and "turn_timing" not in seen["enrollment_sample"]

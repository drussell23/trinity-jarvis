"""A dangerous action is approved by voice: JARVIS says a code, the owner says it back.

Operator decision 2026-11-11: approval of a RED or destructive command by
voice, with a spoken challenge -- the code said back AND the owner's voice
verified. Where JARVIS cannot hear the user, the live provider (CLI /
Discord) asks, as before. Never an automatic approval.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from types import SimpleNamespace
from typing import Any, Dict, List, Tuple

import pytest

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "backend"))
if BACKEND not in [os.path.abspath(p) for p in sys.path]:
    sys.path.insert(0, BACKEND)

from backend.core import voice_approval as va  # noqa: E402
from backend.core import voice_gate as vg  # noqa: E402
from backend.core import voice_surface as vs  # noqa: E402
from backend.core.ouroboros.governance.approval_provider import ApprovalStatus, CLIApprovalProvider  # noqa: E402
from backend.core.ouroboros.governance.op_context import OperationContext  # noqa: E402

STEPS = [{"step": 1, "text": "echo x > /tmp/keep.txt", "kind": "command", "tier": "red",
          "reason": "replaces the contents of /tmp/keep.txt"}]


def context(steps=STEPS) -> Any:
    return OperationContext.create(target_files=(), description="Agentic task wants to run 1 risky step(s).",
                                   signal_source="test", intake_evidence_json=json.dumps({"risky_steps": steps}))


class Surface:
    """Stands in for the Mac audio daemon's voice loop as the host surface."""

    def __init__(self) -> None:
        self.up = True
        self.said: List[str] = []

    def register(self) -> None:
        def sink_for(_command_id: str):
            async def sink(text: str, _source: str = "") -> bool:
                self.said.append(text)
                return True
            return sink
        vs.register_host_surface(vs.HostSurface(name="jarvis-audiod", live=lambda: self.up, sink_for=sink_for))


class Gate:
    """Stands in for the voice gate: the outcome it gives each utterance."""

    def __init__(self) -> None:
        self.outcome, self.spoken, self.asked = vg.OUTCOME_PASS, "", []

    async def admit(self, requirement, *, utterance=None, prior=None):
        self.asked.append((requirement.level, utterance))
        return SimpleNamespace(outcome=self.outcome, reason="test", spoken=self.spoken)


VOICE = SimpleNamespace(audio=b"RIFF....", client="jarvis-audiod", spoken=True, contaminated=False)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for name in [n for n in os.environ if n.startswith(("JARVIS_VOICE_APPROVAL_", "JARVIS_COMMAND_APPROVAL"))]:
        monkeypatch.delenv(name, raising=False)
    # An answer is judged at once here; waiting for the speaker to settle is
    # tested on its own (tests.core.test_voice_approval_fragments).
    monkeypatch.setenv("JARVIS_VOICE_APPROVAL_SETTLE_S", "0")
    vs.reset()
    va.reset_for_tests()
    shown: List[Dict[str, Any]] = []

    async def publish(event):
        shown.append(event)

    from backend.core import headless_command
    monkeypatch.setattr(headless_command, "publish_to_page", publish)
    yield shown
    vs.reset()


@pytest.fixture
def surface():
    s = Surface()
    s.register()
    return s


@pytest.fixture
def gate(monkeypatch):
    g = Gate()
    monkeypatch.setattr(vg, "get_voice_gate", lambda: g)
    return g


@pytest.fixture
def live(monkeypatch):
    provider = CLIApprovalProvider()
    from backend.core import agentic_safety_gate
    monkeypatch.setattr(agentic_safety_gate, "live_provider", lambda project_root=None: provider)
    return provider


async def until(predicate, limit: float = 3.0) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + limit
    while not predicate():
        assert loop.time() < end, "timed out waiting"
        await asyncio.sleep(0.01)


# -- what is heard ---------------------------------------------------------------------------------

@pytest.mark.parametrize("heard", ["4 7 2 1", "four seven two one", "for seven to one", "4721",
                                   "the code is 47 21", "Four, seven, two, one."])
def test_the_code_is_heard_however_the_recogniser_writes_it(heard):
    assert "4721" in va.digits_heard(heard)


def test_cancel_words_refuse_and_digits_alone_do_not():
    assert va.refuses("cancel that") and va.refuses("No.") and va.refuses("don't")
    assert not va.refuses("four seven two one")


def test_the_code_is_fresh_said_digit_by_digit_and_its_length_is_configuration(monkeypatch):
    codes = {va.new_code() for _ in range(50)}
    assert len(codes) > 40 and all(len(c) == 4 and c.isdigit() for c in codes)
    assert va.spoken_code("4721") == "four, seven, two, one"
    monkeypatch.setenv("JARVIS_VOICE_APPROVAL_CODE_LENGTH", "6")
    assert len(va.new_code()) == 6


# -- approving by voice ---------------------------------------------------------------------------

async def _open(provider, timeout_s=3.0):
    rid = await provider.request(context())
    task = asyncio.ensure_future(provider.await_decision(rid, timeout_s))
    await until(provider.pending)
    return rid, task


async def test_the_code_and_the_owners_voice_approve(surface, gate, _clean):
    provider = va.get_voice_approval()
    rid, task = await _open(provider)
    code = provider._requests[rid].code
    prompt = surface.said[0]
    assert "run echo x > /tmp/keep.txt" in prompt and "replaces the contents" in prompt
    assert va.spoken_code(code) in prompt and "cancel" in prompt
    assert [e["code"] for e in _clean if e.get("state") == "waiting"][0] == code     # on the page too

    assert await provider.handle_turn(VOICE, f"it's {' '.join(code)}") is True
    result = await task
    assert result.status is ApprovalStatus.APPROVED and result.approver == "voice:owner"
    assert gate.asked[0][0] is vg.Assurance.SPEAKER and gate.asked[0][1] is VOICE
    assert surface.said[-1] == "Approved." and not provider.pending()
    assert "code" not in _clean[-1] and _clean[-1]["state"] == "approved"


async def test_the_right_code_in_someone_elses_voice_does_not_approve(surface, gate):
    gate.outcome, gate.spoken = vg.OUTCOME_REFUSE, "That didn't sound like you."
    provider = va.get_voice_approval()
    rid, task = await _open(provider)
    code = provider._requests[rid].code
    await provider.handle_turn(VOICE, code)
    assert not task.done() and "That didn't sound like you." in surface.said[-1]     # one more try
    await provider.handle_turn(VOICE, code)
    result = await task
    assert result.status is ApprovalStatus.REJECTED and result.reason.startswith("not approved")


async def test_a_sample_with_jarviss_voice_in_it_is_asked_again(surface, gate):
    gate.outcome, gate.spoken = vg.OUTCOME_CONFIRM, "Please say that again so I can check."
    provider = va.get_voice_approval()
    rid, task = await _open(provider)
    await provider.handle_turn(VOICE, provider._requests[rid].code)
    assert not task.done() and "say that again" in surface.said[-1]
    gate.outcome = vg.OUTCOME_PASS
    await provider.handle_turn(VOICE, provider._requests[rid].code)
    assert (await task).status is ApprovalStatus.APPROVED


async def test_no_audio_is_not_a_voice(surface, gate):
    provider = va.get_voice_approval()
    rid, task = await _open(provider)
    await provider.handle_turn(SimpleNamespace(audio=None), provider._requests[rid].code)
    assert gate.asked == [] and not task.done() and "couldn't hear your voice" in surface.said[-1]
    task.cancel()


async def test_a_wrong_code_counts_and_too_many_refuse(surface, gate, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_APPROVAL_MAX_ATTEMPTS", "2")
    provider = va.get_voice_approval()
    rid, task = await _open(provider)
    wrong = "".join(str((int(d) + 1) % 10) for d in provider._requests[rid].code)
    await provider.handle_turn(VOICE, wrong)
    assert "That wasn't the code." in surface.said[-1] and va.spoken_code(provider._requests[rid].code) in surface.said[-1]
    await provider.handle_turn(VOICE, "what time is it")                 # no code tried: told it again, no attempt
    assert not task.done() and va.spoken_code(provider._requests[rid].code) in surface.said[-1]
    await provider.handle_turn(VOICE, wrong)                             # a second wrong code refuses
    result = await task
    assert result.status is ApprovalStatus.REJECTED and gate.asked == []


async def test_cancel_refuses_at_once(surface, gate):
    provider = va.get_voice_approval()
    _, task = await _open(provider)
    await provider.handle_turn(VOICE, "no, cancel")
    result = await task
    assert result.status is ApprovalStatus.REJECTED and result.reason_provenance == "stated"
    assert surface.said[-1] == "Cancelled. I won't do it."


async def test_silence_expires_and_is_said(surface, gate):
    provider = va.get_voice_approval()
    rid = await provider.request(context())
    result = await provider.await_decision(rid, 0.2)
    assert result.status is ApprovalStatus.EXPIRED and surface.said[-1] == "No answer, so I haven't done it."
    assert await provider.handle_turn(VOICE, "1234") is False             # nothing open now


async def test_with_nothing_open_a_turn_is_not_taken(surface, gate):
    assert va.get_voice_approval().pending() is False
    assert await va.get_voice_approval().handle_turn(VOICE, "1234") is False


async def test_one_prompt_at_a_time(surface, gate):
    provider = va.get_voice_approval()
    first, first_task = await _open(provider)
    second = await provider.request(context())
    second_task = asyncio.ensure_future(provider.await_decision(second, 3.0))
    await asyncio.sleep(0.1)
    assert provider._active == first and len(surface.said) == 1              # the second waits for the floor
    await provider.handle_turn(VOICE, provider._requests[first].code)
    await first_task
    await until(lambda: provider._active == second)
    await provider.handle_turn(VOICE, "cancel")
    assert (await second_task).status is ApprovalStatus.REJECTED


async def test_the_same_request_is_asked_once(surface, gate):
    provider = va.get_voice_approval()
    ctx = context()
    assert await provider.request(ctx) == await provider.request(ctx) == ctx.op_id


# -- where it cannot hear the user ------------------------------------------------------------------

async def test_with_no_voice_surface_the_live_provider_asks(gate, live):
    provider = va.get_voice_approval()
    rid = await provider.request(context())
    task = asyncio.ensure_future(provider.await_decision(rid, 3.0))
    await until(lambda: bool(live._requests) if hasattr(live, "_requests") else True)
    inner = provider._requests[rid].delegated[1]
    await live.approve(inner, "operator@discord")
    result = await task
    assert result.status is ApprovalStatus.APPROVED and result.approver == "operator@discord"
    assert result.request_id == rid and provider.pending() is False


async def test_the_operator_can_choose_the_live_provider(surface, gate, live, monkeypatch):
    monkeypatch.setenv(va.CHANNEL_ENV, "live")
    provider = va.get_voice_approval()
    rid = await provider.request(context())
    assert provider._requests[rid].delegated is not None and surface.said == []
    await provider.reject(rid, "operator", "not now")
    assert (await provider.await_decision(rid, 1.0)).status is ApprovalStatus.REJECTED


async def test_a_voice_that_goes_away_before_it_asks_hands_over_to_the_live_provider(surface, gate, live):
    provider = va.get_voice_approval()
    rid = await provider.request(context())
    surface.up = False                                                   # the daemon died
    task = asyncio.ensure_future(provider.await_decision(rid, 3.0))
    await until(lambda: provider._requests[rid].delegated is not None)
    await live.approve(provider._requests[rid].delegated[1], "operator")
    assert (await task).status is ApprovalStatus.APPROVED and surface.said == []


def test_an_invalid_assurance_cannot_lower_the_bar(monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_APPROVAL_ASSURANCE", "none")
    assert va.assurance() is vg.Assurance.SPEAKER
    monkeypatch.setenv("JARVIS_VOICE_APPROVAL_ASSURANCE", "live_speaker")
    assert va.assurance() is vg.Assurance.LIVE_SPEAKER


# -- wired where it is asked ---------------------------------------------------------------------------

async def test_the_command_gate_asks_by_voice_and_says_what_it_would_run(surface, gate):
    from backend.core.agentic_safety_gate import AgenticSafetyGate

    safety = SimpleNamespace(is_kill_switch_active=lambda: False)
    command_gate = AgenticSafetyGate(confirmation_timeout_s=3.0, provider=va.get_voice_approval(),
                                     safety_manager=safety)
    audit = await command_gate.audit_plan([{"command": "echo x > /tmp/keep.txt"}], "save it")
    decision = asyncio.ensure_future(command_gate.confirm(audit, "save it"))
    provider = va.get_voice_approval()
    await until(provider.pending)
    assert "run echo x > /tmp/keep.txt" in surface.said[0] and "replaces the contents" in surface.said[0]
    await provider.handle_turn(VOICE, provider._requests[provider._active].code)
    assert await decision is True


def test_the_headless_command_gate_is_the_voice_channel():
    from backend.core import headless_command
    headless_command._GATE = None
    try:
        assert headless_command.action_gate()._provider is va.get_voice_approval()
    finally:
        headless_command._GATE = None


def test_an_open_approval_takes_the_next_spoken_turn_first():
    from backend.audio.mac_voice_loop import VoiceLoop
    takers = VoiceLoop._session_takers()
    assert takers[0][0] == "voice_approval" and takers[0][1] is va.get_voice_approval()


async def test_the_live_providers_gateway_is_started_once_per_process(monkeypatch):
    from backend.core import agentic_safety_gate as asg
    from backend.core.ouroboros.governance import discord_gateway, inline_approval_provider

    started: List[Any] = []

    async def gateway(provider):
        started.append(provider)

    built = CLIApprovalProvider()
    monkeypatch.setattr(inline_approval_provider, "live_approval_provider", lambda root=None: (built, True))
    monkeypatch.setattr(discord_gateway, "run_gateway_for_provider", gateway)
    monkeypatch.setattr(asg, "_GATEWAY_TASK", None)
    assert asg.live_provider() is built and asg.live_provider() is built
    await asyncio.sleep(0)
    assert started == [built]


# -- only an answer is judged (2026-11-15 08:34) ----------------------------------------------------

@pytest.mark.parametrize("transcript,contaminated,heard,kind", [
    ("four seven two one", False, True, va.ANSWER_CODE),
    ("four seven two one", False, False, va.ANSWER_UNHEARD),     # said back without having heard it: say it again
    ("one two three four", False, True, va.ANSWER_WRONG),
    ("yeah yeah jarvis", False, True, va.ANSWER_NO_CODE),        # no code tried: no attempt
    ("yeah yeah jarvis", False, False, va.ANSWER_UNHEARD),
    ("no, cancel", False, False, va.ANSWER_CANCEL),              # a refusal never waits for the code
    ("to cancel, say cancel", True, True, va.ANSWER_ECHO),       # the prompt's own echo is not a refusal
    ("four seven two one", True, True, va.ANSWER_ECHO),          # ...nor an answer
])
def test_what_a_turn_is_to_an_open_prompt(transcript, contaminated, heard, kind):
    assert va.classify(transcript, "4721", contaminated=contaminated, code_heard=heard) == kind


def test_the_code_counts_as_heard_only_said_whole_word_by_word():
    assert va.code_said_in("I need your approval. To approve, say the code four, seven, two, one. To cancel", "4721")
    assert va.code_said_in("the code is four seven two one", "4721")
    assert not va.code_said_in("That wasn't the code. The code is four, seven,", "4721")
    assert not va.code_said_in("four seven one two", "4721")


ECHO = SimpleNamespace(audio=b"RIFF....", client="jarvis-audiod", spoken=True, contaminated=True)


async def test_a_prompt_cut_off_before_the_code_spends_nothing_and_says_it_again(surface, gate):
    from backend.core import command_cancel as cc
    provider = va.get_voice_approval()
    rid, task = await _open(provider)
    code = provider._requests[rid].code
    cc.note_heard(f"{rid}-approval", "I need your approval to run echo x. To approve, say the")   # a barge-in
    await provider.handle_turn(VOICE, "yeah yeah jarvis")
    assert not task.done() and provider._requests[rid].attempts == 0
    assert surface.said[-1].startswith("You didn't hear the code.") and va.spoken_code(code) in surface.said[-1]
    # That line played to its end (nothing recorded as cut off): the code has been heard now.
    await provider.handle_turn(VOICE, " ".join(code))
    assert (await task).status is ApprovalStatus.APPROVED


async def test_a_barge_in_after_the_code_was_said_leaves_it_heard(surface, gate):
    from backend.core import command_cancel as cc
    provider = va.get_voice_approval()
    rid, task = await _open(provider)
    code = provider._requests[rid].code
    cc.note_heard(f"{rid}-approval", f"To approve, say the code {va.spoken_code(code)}. To can")
    await provider.handle_turn(VOICE, " ".join(code))
    assert (await task).status is ApprovalStatus.APPROVED


async def test_the_prompts_own_echo_neither_cancels_nor_spends_nor_answers_aloud(surface, gate, _clean):
    provider = va.get_voice_approval()
    rid, task = await _open(provider)
    said = len(surface.said)
    await provider.handle_turn(ECHO, "to cancel say cancel")
    await provider.handle_turn(ECHO, " ".join(provider._requests[rid].code))
    assert not task.done() and provider._requests[rid].attempts == 0 and gate.asked == []
    assert len(surface.said) == said                                  # nothing said back: an echo cannot feed itself
    await provider.handle_turn(VOICE, "cancel")
    assert (await task).status is ApprovalStatus.REJECTED


async def test_every_prompt_names_the_refusal_word_it_accepts(surface, gate, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_APPROVAL_CANCEL_WORDS", "abort,no")
    provider = va.get_voice_approval()
    rid, task = await _open(provider)
    assert "To cancel, say abort." in surface.said[0]
    await provider.handle_turn(VOICE, "sure")
    assert "say abort" in surface.said[-1]
    await provider.handle_turn(VOICE, "abort")
    assert (await task).status is ApprovalStatus.REJECTED

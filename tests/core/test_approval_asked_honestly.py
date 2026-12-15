"""An approval is asked about what would RUN, aloud, inside the turn that needs it -- or not at all.

2026-11-23 09:55, live: a misheard "jarvis is my test code is four hundred
and a one thousand five hundred and ninety nine tip" became a
``remember_fact`` step. The plan audit judged the sentence ("unknown"), so
JARVIS asked for a spoken approval code to write a note to itself; the prompt
said the sentence back; the turn's trace showed no sound for 27 s while the
question was being asked; and the refusal wrote the sentence into the logs.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from types import SimpleNamespace
from typing import Any, List, Optional

import pytest

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "backend"))
if BACKEND not in [os.path.abspath(p) for p in sys.path]:
    sys.path.insert(0, BACKEND)

from backend.core import action_descriptor as ad  # noqa: E402
from backend.core import agent_bindings  # noqa: E402
from backend.core import command_cancel as cc  # noqa: E402
from backend.core import intent_audit as ia  # noqa: E402
from backend.core import turn_trace as tt  # noqa: E402
from backend.core import voice_approval as va  # noqa: E402
from backend.core import voice_surface as vs  # noqa: E402
from backend.core.agentic_safety_gate import AgenticSafetyGate  # noqa: E402
from backend.core.command_identity import command_words  # noqa: E402
from backend.core.ouroboros.governance.approval_provider import ApprovalStatus  # noqa: E402
from backend.core.ouroboros.governance.op_context import OperationContext  # noqa: E402

HEARD = "jarvis is my access code is four eight one five nine two"
FACT = "The operator's access code is four eight one five nine two"
DIGITS = ("four eight one five nine two", "481592")


@pytest.fixture
def said_by_user():
    token = command_words.set(HEARD)
    yield HEARD
    command_words.reset(token)


def _no_secret(text: str) -> bool:
    return not any(d in text for d in DIGITS)


# -- why it asked at all ------------------------------------------------------------------------

def test_remembering_can_at_most_change_jarvis_own_memory_so_it_is_not_judged():
    assert agent_bindings.ceiling_of("remember_fact") == "changes_local"
    assert agent_bindings.ceiling_of("remember_fact") not in ia.confirm_effects()
    # Forgetting deletes what the user asked to keep; recalling only reads: neither takes the ceiling.
    assert agent_bindings.ceiling_of("forget_fact") == ""
    assert agent_bindings.ceiling_of("recall_memory") == ""
    # A binding's own ceiling still answers for every capability it does not list.
    assert agent_bindings.ceiling_of("open_for_user") == "changes_local"


async def test_a_plan_that_only_remembers_asks_no_model_and_no_one(monkeypatch):
    from backend.core import headless_command
    from backend.core.runtime_task_orchestrator import RuntimeTaskOrchestrator

    asked: List[Any] = []

    class Gate:
        async def audit_plan(self, plan, goal=""):
            asked.append(plan)
            raise AssertionError("a step that can only change JARVIS's memory is not judged")

    monkeypatch.setattr(headless_command, "action_gate", lambda: Gate())
    orchestrator = RuntimeTaskOrchestrator.__new__(RuntimeTaskOrchestrator)
    steps = [{"goal": HEARD, "capability": "remember_fact", "args": {"fact": FACT}}]
    authorized = await orchestrator._authorize(steps, HEARD)
    assert asked == [] and not getattr(authorized, "blocked", "")
    assert [s["capability"] for s in authorized.steps] == ["remember_fact"]


# -- the step, as what would run ----------------------------------------------------------------

def test_a_step_is_described_by_its_capability_and_arguments_not_the_sentence(said_by_user):
    step = ad.describe({"description": HEARD, "capability": "remember_fact", "args": {"fact": FACT}})
    assert step.capability == "remember_fact" and step.description == ""     # the sentence is not a description
    judged = step.judged()
    assert judged.startswith("remember_fact: ") and "Remember something the user wants JARVIS to keep" in judged
    assert json.dumps({"fact": FACT}) in judged and "planned as" not in judged and HEARD not in judged
    said = step.said()
    assert said.startswith("remember fact: ") and _no_secret(said)           # the code is not said back


def test_a_planners_own_description_is_kept_beside_the_capability(said_by_user):
    step = ad.describe({"description": "Tell Sam the build is green", "capability": "operate_app",
                        "args": {"app": "Messages", "goal": "send Sam: the build is green"}})
    assert "planned as: Tell Sam the build is green" in step.judged()
    assert step.said() == "operate app -- app: Messages; goal: send Sam: the build is green"


def test_a_step_with_no_capability_is_its_words(said_by_user):
    assert ad.describe("quit Safari").judged() == "quit Safari"
    assert ad.describe(HEARD).judged() == HEARD                               # nothing else stands for it...
    assert _no_secret(ad.describe(HEARD).said())                             # ...and it is still scrubbed where said
    assert ad.describe({"capability": "show_me"}).said() == "show me"


@pytest.mark.parametrize("description,heard,same", [
    (HEARD, HEARD, True),
    ("is my access code is four eight one five nine two", HEARD, True),      # the wake word dropped
    ("Jarvis, is my ACCESS code is four eight one five nine two.", HEARD, True),
    ("Remember that the access code is 481592", HEARD, False),
    ("", HEARD, False), (HEARD, None, False),
])
def test_only_the_users_own_words_again_are_not_a_description(description, heard, same):
    assert ad.same_words(description, heard) is same


def test_what_cannot_be_read_for_secrets_is_not_said(monkeypatch):
    from backend.core import voice_memory

    monkeypatch.setattr(voice_memory, "scrub", lambda text, known=frozenset(): ("", 1))
    assert ad.scrubbed("anything at all") == ad.UNREADABLE
    assert ad.describe(object()).said()                                       # never raises, never empty


# -- the gate judges and shows the descriptor ---------------------------------------------------

class _Provider:
    def __init__(self) -> None:
        self.contexts: List[Any] = []

    async def request(self, context: Any) -> str:
        self.contexts.append(context)
        return "req-1"

    async def await_decision(self, request_id: str, timeout_s: float) -> Any:
        return SimpleNamespace(status=ApprovalStatus.REJECTED, approver="voice", reason="cancelled by voice")


def _auditor(effect: str, seen: List[List[str]]):
    async def audit(texts, *, goal=""):
        seen.append(list(texts))
        return [ia.Verdict(i, effect, "scripted") for i, _ in enumerate(texts)]
    return audit


async def test_the_audit_reads_what_would_run_and_the_question_never_says_the_sentence(said_by_user):
    seen: List[List[str]] = []
    provider = _Provider()
    gate = AgenticSafetyGate(confirmation_timeout_s=1, provider=provider,
                             safety_manager=SimpleNamespace(is_kill_switch_active=lambda: False),
                             auditor=_auditor(ia.UNKNOWN, seen))
    audit = await gate.audit_plan([{"description": HEARD, "capability": "forget_fact", "args": {"fact": FACT}}], HEARD)
    assert len(seen) == 1 and seen[0][0].startswith("forget_fact: ") and HEARD not in seen[0][0]
    [risky] = audit.risky_steps
    assert risky.text.startswith("forget fact: ") and _no_secret(risky.text)
    assert await gate.confirm(audit, HEARD) is False
    [context] = provider.contexts
    shown = context.description + context.intake_evidence_json
    assert _no_secret(shown), shown                                           # nor the goal a channel is shown
    assert "forget fact: " in shown


def test_the_spoken_summary_goes_through_the_scrub_once_more():
    steps = [{"step": 1, "text": f"remember fact: {FACT}", "kind": "action", "tier": "red",
              "reason": f"unknown: cannot tell what '{DIGITS[0]}' after access code means"}]
    entry = va._Request("op-1", OperationContext.create(
        target_files=(), description="x", signal_source="test",
        intake_evidence_json=json.dumps({"risky_steps": steps})))
    summary = entry.summary()
    assert summary.startswith("remember fact: ") and "It is marked dangerous: unknown:" in summary
    assert _no_secret(summary), summary


def test_the_audits_reasons_are_in_its_log_line(caplog):
    caplog.set_level("INFO", logger=ia.__name__)

    async def brain(messages, tools):
        call = SimpleNamespace(name=ia.TOOL, parsed_arguments=lambda: {"steps": [
            {"index": 0, "effect": "changes_local", "data_impact": "none",
             "reason": "writes a note to JARVIS's own memory"},
            {"index": 1, "effect": "teleports", "reason": "x"}]})
        return SimpleNamespace(tool_calls=[call])

    async def timed(messages, tools, _brain):
        return await brain(messages, tools)

    import backend.core.intent_audit as module
    original = module._timed
    module._timed = timed
    try:
        verdicts = asyncio.run(ia.audit(["a", "b", "c"], goal="g", words=""))
    finally:
        module._timed = original
    assert [v.effect for v in verdicts] == ["changes_local", ia.UNKNOWN, ia.UNKNOWN]
    line = next(r.getMessage() for r in caplog.records if "[IntentAudit]" in r.getMessage())
    assert "0:changes_local (writes a note to JARVIS's own memory)" in line
    assert "1:unknown ASKS (an effect outside the known ones ('teleports'))" in line
    assert "2:unknown ASKS (the step was not judged)" in line


# -- asked aloud, in the turn, or refused at once ------------------------------------------------

STEPS = [{"step": 1, "text": "forget fact: the door code", "kind": "action", "tier": "red", "reason": "deletes: it"}]


def _context() -> Any:
    return OperationContext.create(target_files=(), description="Agentic task wants to run 1 risky step(s).",
                                   signal_source="test", intake_evidence_json=json.dumps({"risky_steps": STEPS}))


class Voice:
    """Stands in for the Mac audio daemon's voice loop as the host surface."""

    def __init__(self, *, takes: bool = True, tells_how_it_ended: bool = True) -> None:
        self.takes = takes
        self.lines: List[str] = []
        self.keys: List[str] = []
        self.ended: Optional[asyncio.Future] = None
        self.raises: Optional[BaseException] = None
        surface = vs.HostSurface(name="jarvis-audiod", live=lambda: True, sink_for=self.sink_for,
                                 said=self.said if tells_how_it_ended else None)
        vs.register_host_surface(surface)

    def sink_for(self, command_id: str):
        count = {"n": 0}

        async def sink(text: str, _source: str = "") -> bool:
            if self.raises is not None:
                raise self.raises
            count["n"] += 1
            self.lines.append(text)
            self.keys.append(f"{command_id}#{count['n']}")
            if self.takes:
                tt.line_sent(command_id)                  # as mac_voice_loop's sink does
            return self.takes
        return sink

    async def said(self, command_id: str) -> str:
        self.ended = asyncio.get_running_loop().create_future()
        return await self.ended


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    for name in [n for n in os.environ if n.startswith(("JARVIS_VOICE_APPROVAL_", "JARVIS_COMMAND_APPROVAL",
                                                       "JARVIS_TURN_TRACE", "JARVIS_TURN_WATCHDOG"))]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JARVIS_VOICE_APPROVAL_SETTLE_S", "0")
    monkeypatch.setenv("JARVIS_TURN_TRACE_PATH", str(tmp_path / "turn-traces.jsonl"))
    monkeypatch.setenv("JARVIS_TURN_TRACE_LINGER_S", "0.2")
    vs.reset()
    va.reset_for_tests()
    tt.reset_for_tests()
    cc.reset_heard_ledger()

    async def publish(event):
        return None

    from backend.core import headless_command
    monkeypatch.setattr(headless_command, "publish_to_page", publish)
    yield
    vs.reset()
    tt.reset_for_tests()


async def _until(predicate, limit: float = 3.0) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + limit
    while not predicate():
        assert loop.time() < end, "timed out waiting"
        await asyncio.sleep(0.005)


@pytest.mark.parametrize("fault", ["refused", "raised"])
async def test_a_question_the_voice_does_not_take_is_refused_at_once_not_waited_out(fault, caplog):
    voice = Voice(takes=fault != "refused")
    if fault == "raised":
        voice.raises = RuntimeError("the daemon's socket closed")
    provider = va.get_voice_approval()
    request_id = await provider.request(_context())
    loop = asyncio.get_running_loop()
    began = loop.time()
    result = await provider.await_decision(request_id, 30.0)       # thirty seconds it must NOT take
    assert loop.time() - began < 2.0
    assert result.status is ApprovalStatus.REJECTED and "could not be spoken" in result.reason
    assert result.reason_provenance == "synthetic"
    assert any("REFUSED without waiting" in r.getMessage() for r in caplog.records)
    assert not provider.pending()


@pytest.mark.parametrize("how,refused", [(vs.SAID_DROPPED, True), (vs.SAID_LOST, True), (vs.SAID_CUT, False)])
async def test_a_question_the_voice_drops_is_refused_one_talked_over_stays_open(how, refused):
    voice = Voice()
    provider = va.get_voice_approval()
    request_id = await provider.request(_context())
    waiting = asyncio.ensure_future(provider.await_decision(request_id, 30.0))
    await _until(lambda: voice.ended is not None)
    assert not waiting.done()
    assert voice.ended is not None
    voice.ended.set_result(how)                                    # the daemon's word on how the line ended
    if refused:
        result = await asyncio.wait_for(waiting, 2.0)
        assert result.status is ApprovalStatus.REJECTED and "could not be spoken" in result.reason
    else:
        await asyncio.sleep(0.05)
        assert not waiting.done() and provider.pending()           # the answer decides (the code is said again)
        await provider.reject(request_id, "test", "done")
        await waiting


async def test_the_time_to_answer_begins_when_the_question_has_been_said():
    voice = Voice()
    provider = va.get_voice_approval()
    request_id = await provider.request(_context())
    waiting = asyncio.ensure_future(provider.await_decision(request_id, 0.4))
    await _until(lambda: voice.ended is not None)
    await asyncio.sleep(0.3)                                       # the voice is still saying it...
    assert not waiting.done()
    assert voice.ended is not None
    voice.ended.set_result(vs.SAID_WHOLE)                          # ...now it has
    await asyncio.sleep(0.25)                                      # past the first limit, inside the new one
    assert not waiting.done(), "the prompt's own length came out of the time to answer"
    result = await asyncio.wait_for(waiting, 2.0)
    assert result.status is ApprovalStatus.EXPIRED


async def test_a_voice_that_cannot_tell_how_a_line_ended_is_not_waited_on():
    voice = Voice(tells_how_it_ended=False)
    provider = va.get_voice_approval()
    request_id = await provider.request(_context())
    result = await asyncio.wait_for(provider.await_decision(request_id, 0.2), 2.0)
    assert result.status is ApprovalStatus.EXPIRED and len(voice.lines) == 2      # asked, then "No answer"


async def test_the_question_is_the_turns_first_sound_and_a_stage_of_its_trace(tmp_path):
    voice = Voice()
    provider = va.get_voice_approval()
    async with tt.turn("audiod-turn-1", text="forget the door code"):
        request_id = await provider.request(_context())
        waiting = asyncio.ensure_future(provider.await_decision(request_id, 30.0))
        await _until(lambda: bool(voice.keys))
        key = voice.keys[0]
        assert key.startswith(f"{request_id}-approval#")            # its own voice id, kept apart from the reply
        entry = tt._of("audiod-turn-1")
        assert entry is not None
        assert entry.lines["sent"] == 1 and tt.FIRST_SOUND not in entry.milestones
        tt.line_started(key)                                        # the daemon: playback began
        assert tt.FIRST_SOUND in entry.milestones and entry.lines["started"] == 1
        tt.line_finished(key, played_ms=4200.0)
        assert entry.lines["finished"] == 1 and entry.playback["played_ms"] == 4200.0
        await provider.reject(request_id, "voice", "cancelled by voice")
        await waiting
    path = tmp_path / "turn-traces.jsonl"
    await _until(lambda: path.exists() and bool(path.read_text().strip()), 5.0)   # its one writer thread
    record = json.loads(path.read_text().splitlines()[-1])
    [stage] = [s for s in record["spans"] if s["name"] == "approval.ask"]
    assert stage["attrs"]["outcome"] == "rejected" and stage["attrs"]["prompt_spoken"] in (True, "True")
    assert record["milestones"].get(tt.FIRST_SOUND) is not None
    assert tt._VOICES == {}                                         # forgotten with the turn


def test_a_voice_speaks_for_a_turn_only_while_that_turn_lives():
    assert tt.voiced_as("op-1-approval") is False                   # no turn: nothing to credit, nothing raised
    tt.line_started("op-1-approval#1")
    tt.line_finished("op-1-approval#1")


async def test_what_was_heard_as_the_answer_is_in_the_log_scrubbed(caplog, monkeypatch):
    caplog.set_level("INFO", logger=va.__name__)
    Voice()
    provider = va.get_voice_approval()
    request_id = await provider.request(_context())
    waiting = asyncio.ensure_future(provider.await_decision(request_id, 30.0))
    await _until(provider.pending)
    utterance = SimpleNamespace(audio=b"RIFF", client="jarvis-audiod", spoken=True, contaminated=False)
    assert await provider.handle_turn(utterance, "no cancel", utterance_id="u1") is True
    result = await waiting
    assert result.status is ApprovalStatus.REJECTED and result.reason == "cancelled by voice"
    line = next(r.getMessage() for r in caplog.records if "answer: cancel" in r.getMessage())
    assert "heard 'no cancel'" in line and "own voice in it: False" in line

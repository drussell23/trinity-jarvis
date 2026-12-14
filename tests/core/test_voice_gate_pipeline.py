"""The voice gate is ONE chokepoint in UnifiedCommandProcessor's pipeline:
after the Mind's classification, before any route carries anything out.

Classifier, task orchestrator, J-Prime and verifier are test doubles; the
pipeline between them is the real one.
"""
from __future__ import annotations

import asyncio
import sys
import types

import pytest

from backend.core import command_cancel as cc
from backend.core import command_identity as ci
from backend.core import voice_gate as vg
from backend.core.intent_classifier import ClassificationResult, CommandIntent
from backend.hud import voice_identity as vi

SPOKEN = ci.Utterance(client="page", audio=b"RIFF" + b"\x01" * 400, spoken=True)
TYPED = ci.Utterance(client="page", audio=None, spoken=False)

@pytest.fixture(autouse=True)
def _pinned_marks(monkeypatch):
    """These tests are about the gate's FLOW. Its marks are derived per channel
    from measured scores (tests/voice/test_voiceprint_calibration.py); here they
    are pinned through the explicit operator overrides at the values the flow
    was written for (once the static VBI defaults)."""
    monkeypatch.setenv("VBI_CONFIDENT_THRESHOLD", "0.85")
    monkeypatch.setenv("VBI_BORDERLINE_THRESHOLD", "0.75")
    monkeypatch.setenv("VBI_REJECTION_THRESHOLD", "0.60")
    monkeypatch.setenv("JARVIS_VOICEPRINT_DIR", str(_tmp_vp(monkeypatch)))


def _tmp_vp(monkeypatch):
    import tempfile
    from backend.voice_unlock import voiceprint_ledger as _vl
    _vl.reset_voiceprint_ledger()
    return tempfile.mkdtemp(prefix="vp-")



class Identity:
    def __init__(self, verdict="verified", confidence=0.95, live="authentic", delay=0.0):
        self.verdict, self.confidence, self.live, self.delay = verdict, confidence, live, delay
        self.calls = 0

    def enrolled_speaker(self):
        return "speaker_primary"

    async def identify(self, audio, *, sample=""):
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        return vi.Identification(verdict=self.verdict, confidence=self.confidence, speaker="speaker_primary",
                                 spoken_reason=vi._SPOKEN.get(self.verdict, ""))

    async def liveness(self, audio, *, speaker, confidence):
        return self.live, ""


class RTO:
    def __init__(self):
        self.calls = []

    async def execute(self, query, context=None):
        self.calls.append(query)
        return types.SimpleNamespace(summary="Sent it.", spoken=False, facts=[], success=True,
                                     acted=False, handled=True, steps=[], interrupted=False)


def mind(intent, capability=""):
    return ClassificationResult(intent=intent, confidence=0.9, matched_signal="ai:test",
                                action_category=capability, capability=capability,
                                classification_source="jprime")


@pytest.fixture
def world(monkeypatch):
    from backend.api import unified_command_processor as ucp
    from backend.core import intent_classifier, runtime_task_orchestrator
    from backend.core.spatial import router as spatial

    state = types.SimpleNamespace(classification=None, rto=RTO(), legacy=[], jprime=None,
                                  executed=[], identity=Identity())

    class Classifier:
        async def classify_async(self, text):
            return state.classification

    async def no_spatial(text):
        return None

    voice_comm = types.ModuleType("agi_os.realtime_voice_communicator")

    async def get_voice_communicator():
        return None

    voice_comm.get_voice_communicator = get_voice_communicator
    monkeypatch.setitem(sys.modules, "agi_os.realtime_voice_communicator", voice_comm)
    monkeypatch.setattr(intent_classifier, "get_intent_classifier", lambda: Classifier())
    monkeypatch.setattr(spatial, "handle_spatial_command", no_spatial)
    monkeypatch.setattr(runtime_task_orchestrator, "get_runtime_task_orchestrator", lambda: state.rto)
    monkeypatch.setenv("JARVIS_VOICE_GATE_MODE", "enforce")
    # The gate in the pipeline is under test, not the two-brain path ahead of
    # it: left on ("auto"), a host with a DoubleWord key sent each turn there
    # first, and it read DoubleWord's catalog over the network
    # (tests/network_guard.py).
    monkeypatch.setenv("JARVIS_VOICE_TWO_BRAIN_ENABLED", "off")
    vg._GATE = vg.VoiceGate(state.identity)
    cc.reset_cancellation_registry()

    proc = ucp.UnifiedCommandProcessor.__new__(ucp.UnifiedCommandProcessor)
    proc._v242_metrics = {"self_voice_suppressions": 0, "reflex_hits": 0}
    from collections import defaultdict
    proc.command_stats = defaultdict(int)

    async def legacy(*a, **k):
        state.legacy.append(a)
        return None

    async def call_jprime(text, **_k):
        return state.jprime

    async def execute_action(response, text, *a, **k):
        state.executed.append(text)
        return {"success": True, "response": "acted"}

    monkeypatch.setattr(proc, "_check_reflex_manifest", legacy)
    monkeypatch.setattr(proc, "_try_workspace_fast_path", legacy)
    monkeypatch.setattr(proc, "_call_jprime", call_jprime)
    monkeypatch.setattr(proc, "_execute_action", execute_action)
    state.proc = proc
    yield state
    vg.reset_voice_gate()
    cc.reset_cancellation_registry()


def run(state, text, utterance):
    async def go():
        with ci.utterance_scope(utterance):
            return await state.proc._execute_command_pipeline(text)
    return asyncio.run(go())


def test_a_spoken_action_from_someone_else_never_reaches_the_orchestrator(world):
    world.classification = mind(CommandIntent.ACTION, "send_email")
    world.identity.verdict, world.identity.confidence = "rejected", 0.2
    reply = run(world, "send the email to Bob", SPOKEN)
    assert world.rto.calls == [] and world.legacy == []
    assert reply["success"] is False and reply["response"] == "That didn't sound like you."
    assert reply["voice_gate"]["level"] == "live_speaker"


def test_the_owner_speaking_live_gets_the_action(world):
    world.classification = mind(CommandIntent.ACTION, "send_email")
    reply = run(world, "send the email to Bob", SPOKEN)
    assert world.rto.calls == ["send the email to Bob"] and reply["response"] == "Sent it."


def test_a_typed_action_is_not_checked(world):
    world.classification = mind(CommandIntent.ACTION, "send_email")
    world.identity.verdict = "rejected"
    run(world, "send the email to Bob", TYPED)
    assert world.rto.calls == ["send the email to Bob"] and world.identity.calls == 0


def test_observe_mode_records_the_refusal_and_still_runs_it(world, monkeypatch):
    # The owner, matched below the acting mark: observe records the refusal
    # and runs it, as before.
    monkeypatch.setenv("JARVIS_VOICE_GATE_MODE", "observe")
    world.classification = mind(CommandIntent.ACTION, "send_email")
    world.identity.verdict, world.identity.confidence = "verified", 0.80
    run(world, "send the email to Bob", SPOKEN)
    assert world.rto.calls == ["send the email to Bob"] and world.identity.calls == 1


def test_observe_mode_never_runs_what_a_rejected_voice_asks(world, monkeypatch):
    # 2026-11-25 22:29: television speech (rejected, -0.00) opened Messages
    # under observe. A clearly rejected voice is refused in every mode.
    monkeypatch.setenv("JARVIS_VOICE_GATE_MODE", "observe")
    world.classification = mind(CommandIntent.ACTION, "send_email")
    world.identity.verdict, world.identity.confidence = "rejected", 0.2
    reply = run(world, "send the email to Bob", SPOKEN)
    assert world.rto.calls == [] and world.identity.calls == 1
    assert reply["voice_gate"]["outcome"] == "refuse"


def test_a_spoken_question_is_answered_without_a_check_and_without_keyword_routes(world):
    world.classification = mind(CommandIntent.QUERY)
    world.identity.verdict = "not_ready"
    world.jprime = types.SimpleNamespace(intent="answer", domain="general", content="391.",
                                         source="jprime", confidence=0.9)
    reply = run(world, "what's 17 times 23", SPOKEN)
    assert reply == {"success": True, "response": "391.", "command_type": "QUERY", "source": "jprime"}
    assert world.identity.calls == 0 and world.legacy == [] and world.executed == []


def test_a_second_router_that_would_act_must_pass_the_acting_check_first(world):
    world.classification = mind(CommandIntent.QUERY)
    world.jprime = types.SimpleNamespace(intent="action", domain="system", content="Opening Safari",
                                         source="jprime", confidence=0.9)
    world.identity.verdict, world.identity.confidence = "rejected", 0.2
    reply = run(world, "safari please", SPOKEN)
    assert world.executed == [] and reply["voice_gate"]["outcome"] == "refuse"
    world.identity.verdict, world.identity.confidence = "verified", 0.95
    assert run(world, "safari please", SPOKEN)["response"] == "acted"
    assert world.executed == ["safari please"]


def test_the_users_workspace_reached_by_a_second_router_is_checked_too(world):
    world.classification = mind(CommandIntent.QUERY)
    world.jprime = types.SimpleNamespace(intent="answer", domain="workspace", content="...",
                                         source="jprime", confidence=0.9)
    world.identity.live = "unavailable"
    reply = run(world, "anything new?", SPOKEN)
    assert world.executed == [] and "couldn't confirm" in reply["response"]


def test_without_the_minds_decision_a_spoken_command_must_be_the_owner(world):
    world.classification = ClassificationResult(intent=CommandIntent.ACTION, confidence=0.8,
                                                matched_signal="kw", action_category="browser")
    world.identity.verdict = "not_enrolled"
    reply = run(world, "open youtube", SPOKEN)
    assert world.rto.calls == [] and world.legacy == [] and "voiceprint" in reply["response"]


def test_unlocking_keeps_its_own_flow(world, monkeypatch):
    world.classification = mind(CommandIntent.ACTION, "unlock_screen")
    world.identity.verdict = "rejected"
    reached = []

    async def unlock(text, **_k):
        reached.append(text)
        return {"success": True, "response": "unlocking"}

    monkeypatch.setattr(world.proc, "_handle_voice_unlock_action", unlock)
    world.rto = RTO()

    async def nothing(query, context=None):
        return None

    world.rto.execute = nothing
    reply = run(world, "unlock my screen", SPOKEN)
    assert world.identity.calls == 0 and reached == ["unlock my screen"] and reply["response"] == "unlocking"


def test_a_stop_while_the_voice_is_checked_dispatches_nothing(world):
    world.classification = mind(CommandIntent.ACTION, "send_email")
    world.identity.delay = 5.0

    async def go():
        with ci.utterance_scope(SPOKEN), cc.cancel_scope("cmd-x") as token:
            running = asyncio.ensure_future(world.proc._execute_command_pipeline("send it"))
            await asyncio.sleep(0.05)
            token.cancel("barge_in")
            with pytest.raises(cc.CommandInterrupted):
                await running
    asyncio.run(go())
    assert world.rto.calls == []

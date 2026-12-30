"""The two voice brains on DoubleWord (voice step 3), end to end through the
real transport: a fast brain that speaks first and delegates, a deep brain
that carries out CHAINS of steps through the RuntimeTaskOrchestrator, each
step voice-gated at its own effect level, spoken progress, barge-in, and the
honest fall back to the local path for every way DoubleWord can fail.

DoubleWord is ``tests.core.dw_stub`` (real HTTP on loopback, scripted SSE);
the agents are recording doubles behind the orchestrator's dispatch; the
voice is a client sink. No network, no model, nothing said aloud.
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:  # the tests chdir into a scratch dir
    sys.path.insert(0, str(REPO))

from backend.core import command_cancel as cc  # noqa: E402
from backend.core import command_identity as ci  # noqa: E402
from backend.core import voice_brain_lane as lane  # noqa: E402
from backend.core import voice_deep_brain as vdb  # noqa: E402
from backend.core import voice_gate as vg  # noqa: E402
from backend.core import voice_two_brain as tb  # noqa: E402
from backend.core import runtime_task_orchestrator as rto_mod  # noqa: E402
from backend.hud import voice_identity as vi  # noqa: E402
from tests.core.dw_stub import StubDW, call, calls, chunk, done, keepalive, malformed, refuse, say, sleep  # noqa: E402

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


FAST, DEEP = "test/fast", "test/deep"
AUDIO = b"RIFF" + b"\x02" * 600
SPOKEN = ci.Utterance(client="page", audio=AUDIO, spoken=True)


# ------------------------------------------------------------------- the world
class Identity:
    """Who is speaking, per utterance audio: confidence and liveness."""

    def __init__(self, confidence=0.99):
        self.by_audio = {}
        self.default = confidence
        self.calls = 0

    def enrolled_speaker(self):
        return "speaker_primary"

    async def identify(self, audio, *, sample=""):
        self.calls += 1
        return vi.Identification(verdict="verified", confidence=self.by_audio.get(audio, self.default),
                                 speaker="speaker_primary")

    async def liveness(self, audio, *, speaker, confidence):
        from backend.voice_unlock.voice_biometric_intelligence import PHYSICS_AUTHENTIC
        return PHYSICS_AUTHENTIC, ""


class Agents:
    """The agents behind the orchestrator: what each capability returns, and
    a record of what ran, with timings."""

    def __init__(self):
        self.behaviour = {}
        self.calls = []

    def on(self, capability, fn):
        self.behaviour[capability] = fn
        return self

    async def dispatch(self, agent_name, goal, step):
        cap = step.get("capability")
        start = time.monotonic()
        entry = {"capability": cap, "goal": goal, "start": start, "end": None}
        self.calls.append(entry)
        fn = self.behaviour.get(cap)
        result = await fn(goal) if fn else {"success": True, "result": f"{cap} done"}
        entry["end"] = time.monotonic()
        return result


def silent_ladder(monkeypatch) -> None:
    """No cue of the turn's ladder (``progress_feedback``) in this test."""
    from backend.core import progress_feedback
    monkeypatch.setattr(progress_feedback, "policy", lambda: progress_feedback.Policy())


#: The ladder's work cue in these tests. The policy file sets none (2026-12-28: no stock line;
#: test_progress_feedback pins that), so the mechanism -- a cue that IS set is said before any
#: gate, once a turn -- is tested with a cue of the tests' own (the ``world`` fixture sets it).
WORK_CUE = "In hand."


def own_ground(monkeypatch, tmp_path) -> None:
    """A folder of the test's own (every .jarvis ledger the transport writes lands there), and
    the policy file's ladder with the tests' work cue set."""
    import dataclasses

    monkeypatch.chdir(tmp_path)

    from backend.core import progress_feedback
    shipped = progress_feedback.policy()
    monkeypatch.setattr(progress_feedback, "policy", lambda: dataclasses.replace(shipped, work_cue=WORK_CUE))


def on_it() -> str:
    """What the turn's ladder says when the fast brain's first word is a
    tool call (``progress_feedback``, stage 1B) and a work cue is set: said
    before any gate -- it claims no action, only that the request is in hand."""
    return WORK_CUE


@pytest.fixture
def world(monkeypatch, tmp_path):
    from backend.core import operator_presence
    from backend.core.component_circuit_breaker import get_circuit_breaker_registry
    from backend.core.ouroboros.governance import paid_lanes
    from backend.core.supervisor import unified_voice_orchestrator as uvo

    own_ground(monkeypatch, tmp_path)
    for name in ("JARVIS_AEGIS_URL", "JARVIS_AEGIS_BOOTSTRAP_PSK", "HTTP_PROXY", "HTTPS_PROXY",
                 "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy",
                 "JARVIS_PAID_LANES_STANDBY", "JARVIS_STANDBY_DOUBLEWORD_API_KEY",
                 "JARVIS_PROVIDER_DOUBLEWORD_DISABLED"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("JARVIS_PAID_LANES_ENABLED", "true")
    monkeypatch.setenv("DOUBLEWORD_API_KEY", "stub-key")
    monkeypatch.setenv("JARVIS_VOICE_TWO_BRAIN_ENABLED", "true")
    monkeypatch.setenv("JARVIS_VOICE_FAST_MODEL", FAST)
    monkeypatch.setenv("JARVIS_VOICE_DEEP_MODEL", DEEP)
    # The paid-call seam refuses an unpriced model: the stand-ins are priced for
    # this test, and its spending kept in a ledger of its own.
    from tests.support.paid_stand_ins import price_stand_ins
    price_stand_ins(monkeypatch, tmp_path, "doubleword", FAST, DEEP)
    monkeypatch.setenv("JARVIS_VOICE_GATE_MODE", "off")
    monkeypatch.setenv("JARVIS_VOICE_PROGRESS_INTERVAL_S", "30")
    monkeypatch.setenv("JARVIS_DW_CATALOG_PATH", str(tmp_path / "catalog.json"))
    monkeypatch.setenv("DOUBLEWORD_BASE_URL", "http://127.0.0.1:9/v1")  # each test's stub sets it
    monkeypatch.setattr(uvo, "_voice_muted", lambda: False)
    monkeypatch.setattr(operator_presence, "speech_gate", lambda **_k: "tests never speak aloud")
    uvo._global_speech_fingerprints.clear()

    async def catalogue(_allowed, **_k):
        return "- words_stand_in — mail and calendar [check_calendar, send_email, create_event]"

    # These turns use check_calendar / read_email / send_email / create_event as stand-ins
    # for "a step that reads" and "a step that acts", planned in words: bound
    # here to an entry agent (the request in the user's own words), not to
    # mail_calendar_agent's typed actions, which need their arguments.
    import json as _json

    from backend.core import agent_bindings as _ab
    stand_in = tmp_path / "agent_bindings.json"
    stand_in.write_text(_json.dumps([
        {"agent_id": "mail_calendar_agent", "capabilities": []}, {"agent_id": "words_stand_in", "module": "json", "agent_type": "workspace",
         "desktop": "pure", "entry": "handle_workspace_query",
         "capabilities": ["handle_workspace_query", "check_calendar", "read_email", "send_email", "create_event"],
         "effects": {"check_calendar": "reads_personal", "read_email": "reads_personal"}},
    ]))
    monkeypatch.setenv("JARVIS_AGENT_BINDINGS_PATH", str(stand_in))
    monkeypatch.setattr(_ab, "_bindings", None)

    monkeypatch.setattr(vdb, "capability_catalogue_text", catalogue)
    state = types.SimpleNamespace(said=[], heard_now=[], identity=Identity(), agents=Agents())
    real_say_now = tb._Voice.say_now

    async def say_now(self, text):
        state.heard_now.append(text)
        await real_say_now(self, text)

    monkeypatch.setattr(tb._Voice, "say_now", say_now)
    vg._GATE = vg.VoiceGate(state.identity)
    rto = rto_mod.RuntimeTaskOrchestrator()
    monkeypatch.setattr(rto, "_dispatch_to_agent", state.agents.dispatch)
    rto_mod.set_runtime_task_orchestrator(rto)
    cc.reset_cancellation_registry()
    tb.reset_turn_memory()
    paid_lanes.reset_for_tests()
    get_circuit_breaker_registry().reset_all()
    lane._PROVIDERS.clear()
    yield state
    rto_mod._rto_instance = None
    _ab._bindings = None                         # the next test loads its own bindings
    vg.reset_voice_gate()
    cc.reset_cancellation_registry()
    tb.reset_turn_memory()
    paid_lanes.reset_for_tests()
    get_circuit_breaker_registry().reset_all()
    lane._PROVIDERS.clear()


def sink(state):
    async def deliver(text, source):
        state.said.append(text)
        return True
    return deliver


async def turn(state, dw, text, *, utterance=SPOKEN, request_id="r1", monkeypatch=None):
    """One spoken turn, the way process_command scopes it."""
    import os
    os.environ["DOUBLEWORD_BASE_URL"] = dw.url
    with ci.voice_scope(sink(state)), ci.voiced_scope(), ci.utterance_scope(utterance), \
            cc.cancel_scope(request_id):
        result = await tb.run_voice_turn(text)
        return result, ci.voiced_text()


def go(coro_fn):
    async def main():
        try:
            return await coro_fn()
        finally:
            await lane.reset_providers()
    return asyncio.run(main())


def plan(*steps):
    return {"steps": [dict(s) for s in steps]}


def step(sid, goal, capability, after=(), only_if=""):
    out = {"id": sid, "goal": goal, "capability": capability}
    if after:
        out["after"] = list(after)
    if only_if:
        out["only_if"] = only_if
    return out


def decide_as_given(body):
    """The decider runs every step with its goal unchanged."""
    text = body["messages"][1]["content"]
    goal = next(line[6:] for line in text.splitlines() if line.startswith("Step: "))
    return call("decide_step", {"run": True, "reason": "ok", "goal": goal})


def ok(text):
    async def fn(goal):
        return {"success": True, "result": text}
    return fn


# ============================================================ the switch
def test_unset_the_two_brains_follow_whether_the_lane_may_be_called(monkeypatch):
    """A plain ``python unified_supervisor.py``: nobody set the switch. The
    two brains serve wherever the spending authority allows DoubleWord, and
    nowhere it does not -- an explicit word from the operator wins either way."""
    allowed = {"v": True}
    monkeypatch.setattr(lane, "lane_decision", lambda: lane.LaneDecision(allowed["v"], "test"))
    for unset in (None, "", "auto", " AUTO "):
        if unset is None:
            monkeypatch.delenv("JARVIS_VOICE_TWO_BRAIN_ENABLED", raising=False)
        else:
            monkeypatch.setenv("JARVIS_VOICE_TWO_BRAIN_ENABLED", unset)
        assert lane.two_brain_mode() == "auto"
        allowed["v"] = True
        assert lane.two_brain_enabled() is True
        allowed["v"] = False                       # paid lanes declared off, or the account dry
        assert lane.two_brain_enabled() is False
    for word, on in (("true", True), ("1", True), ("on", True), ("false", False), ("0", False), ("off", False)):
        monkeypatch.setenv("JARVIS_VOICE_TWO_BRAIN_ENABLED", word)
        for v in (True, False):
            allowed["v"] = v
            assert lane.two_brain_enabled() is on  # the operator's word, whatever the lane says
    # A typo must not spend; a lane that cannot answer is not a licence to.
    monkeypatch.setenv("JARVIS_VOICE_TWO_BRAIN_ENABLED", "ture")
    allowed["v"] = True
    assert lane.two_brain_mode() == "off" and lane.two_brain_enabled() is False
    monkeypatch.delenv("JARVIS_VOICE_TWO_BRAIN_ENABLED")

    def broken():
        raise RuntimeError("ledger unreadable")
    monkeypatch.setattr(lane, "lane_decision", broken)
    assert lane.two_brain_enabled() is False


def test_auto_reads_the_real_paid_lane_switches(monkeypatch):
    from backend.core.ouroboros.governance import paid_lanes as pl

    for name in ("JARVIS_VOICE_TWO_BRAIN_ENABLED", "JARVIS_PAID_LANES_STANDBY", "JARVIS_STANDBY_DOUBLEWORD_API_KEY",
                 "JARVIS_PROVIDER_DOUBLEWORD_DISABLED"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JARVIS_PAID_LANES_ENABLED", "false")       # paid lanes off by declaration
    assert lane.two_brain_enabled() is False
    assert lane.lane_decision().allowed is pl.allowed_verdict("doubleword").allowed is False


def test_off_the_loop_is_not_entered_and_nothing_is_asked(world, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_TWO_BRAIN_ENABLED", "false")

    async def scenario():
        async with StubDW() as dw:
            result, _ = await turn(world, dw, "hello")
            return result, dw.exchanges, dw.model_gets
    result, exchanges, gets = go(scenario)
    assert result is None and exchanges == [] and gets == 0


def test_a_typed_command_is_not_a_voice_turn(world):
    async def scenario():
        async with StubDW() as dw:
            result, _ = await turn(world, dw, "hello", utterance=ci.Utterance(client="page"))
            return result, dw.exchanges
    result, exchanges = go(scenario)
    assert result is None and exchanges == []


@pytest.fixture
def policy_topology(monkeypatch):
    """The topology as the shipped policy says (another test may have cached one
    built from a fixture yaml)."""
    from backend.core.ouroboros.governance import provider_topology as pt
    for name in list(__import__("os").environ):
        if name.startswith("JARVIS_BRAIN_POLICY") or name == "JARVIS_PROVIDER_TOPOLOGY_PATH":
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(pt, "_CACHED_TOPOLOGY", None)
    yield pt.get_topology()


def test_models_come_from_the_brain_policy_with_effort_as_config(monkeypatch, policy_topology):
    monkeypatch.delenv("JARVIS_VOICE_FAST_MODEL", raising=False)
    monkeypatch.delenv("JARVIS_VOICE_DEEP_MODEL", raising=False)
    monkeypatch.delenv("JARVIS_VOICE_FAST_REASONING_EFFORT", raising=False)
    import yaml
    policy = yaml.safe_load((REPO / "backend/core/ouroboros/governance/brain_selection_policy.yaml")
                            .read_text())["doubleword_topology"]["callers"]
    fast, deep = lane.brain_config(lane.FAST), lane.brain_config(lane.DEEP)
    assert fast.model == policy["voice_fast"]["dw_model"] and fast.reasoning_effort == "none"
    assert deep.model == policy["voice_deep"]["dw_model"]
    monkeypatch.setenv("JARVIS_VOICE_FAST_REASONING_EFFORT", "low")
    assert lane.brain_config(lane.FAST).reasoning_effort == "low"


# ============================================================ the fast brain alone
def test_the_fast_brain_answers_and_is_voiced_sentence_by_sentence(world):
    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", say("Three and a half hours is two hundred and ten minutes. "
                                  "Anything else?", gap=0.01))
            result, voiced = await turn(world, dw, "how many minutes in three and a half hours")
            return result, voiced, dw.of("turn")
    result, voiced, turns = go(scenario)
    assert world.said == ["Three and a half hours is two hundred and ten minutes.", "Anything else?"]
    assert result["success"] is True and result["source"] == "voice_two_brain"
    assert result["response"] == voiced
    body = turns[0].body
    assert body["stream"] is True and body["service_tier"] == "priority"
    assert body["reasoning_effort"] == "none" and body["model"] == FAST
    # delegate, one task inside one app (core.direct_dispatch), then its own
    # one-step actions -- exactly the declared reflexes
    assert [t["function"]["name"] for t in body["tools"]] == [
        "delegate", "app_task", "forget_fact", "look_at_screen", "open_for_user", "recall_memory", "remember_fact",
        "run_command", "switch_to_app", "web_research"]
    assert body["messages"][-1] == {"role": "user", "content": "how many minutes in three and a half hours"}


def test_only_text_goes_to_doubleword_never_audio(world):
    import base64
    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", say("Hello Operator."))
            await turn(world, dw, "hi")
            return [json.dumps(e.body) for e in dw.exchanges]
    bodies = go(scenario)
    assert bodies and all(base64.b64encode(AUDIO).decode()[:40] not in b for b in bodies)
    assert all("\\u0002\\u0002" not in b for b in bodies)
    payload = vdb.sanitize_result({"audio_data": "AAAA", "embedding": [0.1] * 192, "events": [
        {"title": "Standup", "voiceprint": "x", "screenshot_b64": "zz"}], "raw": b"\x00\x01"})
    assert "AAAA" not in payload and "0.1, 0.1" not in payload and '"zz"' not in payload
    assert "Standup" in payload and "binary omitted" in payload


# ============================================================ chains
CAL = "check my calendar for tomorrow, and if I'm free at 3 email Sam that I can meet, then add it to my calendar"


def chain_plan():
    return plan(step("s1", "check tomorrow's calendar around 3pm", "check_calendar"),
                step("s2", "email Sam that I can meet at 3pm", "send_email", after=["s1"],
                     only_if="I am free at 3pm tomorrow"),
                step("s3", "add the meeting with Sam at 3pm to my calendar", "create_event",
                     after=["s2"]))


def test_a_sequential_conditional_chain_carries_results_forward(world):
    world.agents.on("check_calendar", ok("Tomorrow: standup 9-9:30, nothing from 1pm to 5pm"))

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("delegate", {"task": CAL, "say": "Checking your calendar."}))
            dw.script("plan", call("run_steps", chain_plan(), think="Three steps; s2 depends on s1."),
                      say("You're free at three, so I emailed Sam and added the meeting."))
            dw.script("decide",
                      lambda body: call("decide_step", {"run": True, "reason": "free 1-5pm",
                                                        "goal": "Email Sam: I can meet tomorrow at 3pm."}),
                      call("decide_step", {"run": True, "reason": "the email went",
                                           "goal": "Add 'Meet Sam' tomorrow 3pm to my calendar"}))
            result, voiced = await turn(world, dw, CAL)
            return result, voiced, dw
    result, voiced, dw = go(scenario)
    assert [c["capability"] for c in world.agents.calls] == ["check_calendar", "send_email", "create_event"]
    assert world.agents.calls[1]["goal"] == "Email Sam: I can meet tomorrow at 3pm."   # data flow
    decide_prompt = dw.of("decide")[0].body["messages"][1]["content"]
    assert "nothing from 1pm to 5pm" in decide_prompt and "I am free at 3pm" in decide_prompt
    # Acknowledged the moment the hand-over began; the model's own line, cleared
    # an instant later, is not said straight after it.
    assert world.heard_now == [on_it()] and "Checking your calendar." not in world.said
    assert world.said[-1] == "You're free at three, so I emailed Sam and added the meeting."
    assert result["success"] is True and result["command_type"] == "ACTION"
    assert result["response"] == voiced
    # The planner's last reply is what is said: no second model call rewrites it.
    assert dw.of("summary") == []
    assert len(result["facts"]) == 3 and all(f.startswith("Done:") for f in result["facts"])
    # The hand-over's line waits for the plan's gates (Part 5 PR 4): it was
    # not yet said when the plan was asked for, so the planner is not told it was.
    first_plan = dw.of("plan")[0].body["messages"][1]["content"]
    assert "Already said to the user this turn" not in first_plan
    # the deep brain's thinking is progress, never part of what is voiced
    assert all("Three steps" not in s for s in world.said)


def test_a_condition_that_does_not_hold_skips_it_and_what_depends_on_it(world):
    world.agents.on("check_calendar", ok("Tomorrow 3pm: dentist"))

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("delegate", {"task": CAL, "say": "Let me look."}))
            dw.script("plan", call("run_steps", chain_plan()), say("You are busy at 3."))
            dw.script("decide", call("decide_step", {"run": False, "reason": "busy at 3pm (dentist)"}))
            dw.script("summary", say("You have the dentist at three, so I didn't email Sam."))
            result, _ = await turn(world, dw, CAL)
            return result, dw
    result, dw = go(scenario)
    assert [c["capability"] for c in world.agents.calls] == ["check_calendar"]
    facts = result["facts"]
    assert facts[1].startswith("Skipped: email Sam") and "dentist" in facts[1]
    assert facts[2].startswith("Not run: add the meeting") and "was skipped" in facts[2]
    assert len(dw.of("decide")) == 1          # s3 was never decided: its parent was skipped
    assert result["success"] is True          # nothing failed; the condition decided


def test_independent_steps_run_at_the_same_time(world):
    async def slow(goal):
        await asyncio.sleep(0.4)
        return {"success": True, "result": goal}
    world.agents.on("check_calendar", slow).on("read_email", slow)

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("delegate", {"task": "calendar and mail", "say": "On it."}))
            dw.script("plan", call("run_steps", plan(step("a", "today's calendar", "check_calendar"),
                                                     step("b", "unread mail", "read_email"))),
                      say("Both read."))
            dw.script("summary", say("Here is your day and your mail."))
            started = time.monotonic()
            result, _ = await turn(world, dw, "what's on today and in my inbox")
            return result, time.monotonic() - started
    result, took = go(scenario)
    a, b = world.agents.calls
    assert a["start"] < b["end"] and b["start"] < a["end"]      # overlapped
    assert result["success"] is True


def test_a_failing_middle_step_blocks_its_dependents_and_independent_ones_continue(world):
    world.agents.on("check_calendar", ok("free at 3"))

    async def bounce(goal):
        return {"success": False, "error": "Gmail is not connected"}
    world.agents.on("send_email", bounce)

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("delegate", {"task": CAL, "say": "Checking."}))
            dw.script("plan", call("run_steps", plan(
                step("s1", "check the calendar", "check_calendar"),
                step("s2", "email Sam", "send_email", after=["s1"]),
                step("s3", "add the meeting", "create_event", after=["s2"]),
                step("s4", "read today's mail", "read_email", after=["s1"]))),
                say("The email failed."))
            dw.script("decide", decide_as_given, decide_as_given)
            dw.script("summary", say("I couldn't email Sam: Gmail isn't connected."))
            result, _ = await turn(world, dw, CAL)
            return result
    result = go(scenario)
    ran = sorted(c["capability"] for c in world.agents.calls)
    assert ran == ["check_calendar", "read_email", "send_email"]       # s3 never ran
    facts = result["facts"]
    assert any(f.startswith("Did not work: email Sam") and "Gmail is not connected" in f for f in facts)
    assert any(f.startswith("Not run: add the meeting") and "did not work" in f for f in facts)
    assert any(f.startswith("Done: read today's mail") for f in facts)
    assert result["success"] is False


def test_a_chain_that_must_ask_again_pauses_and_resumes_on_the_users_repeat(world, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_GATE_MODE", "enforce")
    from backend.voice_unlock.voiceprint_calibration import marks_for
    marks = marks_for("speaker_primary", "page")                     # the pinned operator overrides
    pass_live, ask_from = vg.thresholds(vg.Assurance.LIVE_SPEAKER, marks)
    pass_read, _ = vg.thresholds(vg.Assurance.SPEAKER, marks)
    unsure = (max(pass_read, ask_from) + pass_live) / 2          # reads pass, acting is uncertain
    assert pass_read <= unsure < pass_live
    world.identity.by_audio[AUDIO] = unsure
    again = ci.Utterance(client="page", audio=b"RIFF" + b"\x03" * 600, spoken=True)
    world.identity.by_audio[again.audio] = 0.99
    world.agents.on("check_calendar", ok("free at 3"))

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("delegate", {"task": CAL, "say": "Checking."}),
                      call("resume_task", {"say": "Thanks, going on."}))
            dw.script("plan", call("run_steps", chain_plan()), say("I emailed Sam and added the meeting."))
            dw.script("decide", call("decide_step", {"run": True, "reason": "free", "goal": "email Sam: 3pm works"}),
                      call("decide_step", {"run": True, "reason": "free", "goal": "email Sam: 3pm works"}),
                      call("decide_step", {"run": True, "reason": "sent", "goal": "add Sam 3pm"}))
            first, _ = await turn(world, dw, CAL, request_id="r1")
            paused_calls = list(world.agents.calls)
            second, _ = await turn(world, dw, CAL, utterance=again, request_id="r2")
            return first, paused_calls, second, dw
    first, paused_calls, second, dw = go(scenario)
    assert first["pending"] is True and first["success"] is False
    assert [c["capability"] for c in paused_calls] == ["check_calendar"]   # the read ran; acting waited
    assert vg._ASK_AGAIN in world.said
    assert any(f.startswith("Waiting: email Sam") for f in first["facts"])
    # Offered after the tools every turn offers: tools are the first bytes of the cached prompt.
    offered = [t["function"]["name"] for t in dw.of("turn")[1].body["tools"]]
    assert offered[0] == "delegate" and offered[-1] == "resume_task"
    assert offered[:-1] == [t["function"]["name"] for t in dw.of("turn")[0].body["tools"]]
    assert "waiting for the user to repeat it" in dw.of("turn")[1].system
    assert [c["capability"] for c in world.agents.calls] == ["check_calendar", "send_email", "create_event"]
    assert second["success"] is True and world.said[-1] == "I emailed Sam and added the meeting."
    assert tb.turn_memory().paused_task() is None


def test_a_refused_step_is_said_and_not_run(world, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_GATE_MODE", "enforce")
    world.identity.by_audio[AUDIO] = 0.1
    world.agents.on("check_calendar", ok("free"))

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("delegate", {"task": "email Sam", "say": "Sure."}))
            dw.script("plan", call("run_steps", plan(step("s1", "email Sam", "send_email"))),
                      say("Not allowed."))
            dw.script("summary", lambda body: say("I didn't send it: it didn't sound like you."))
            result, _ = await turn(world, dw, "email Sam")
            return result
    result = go(scenario)
    assert world.agents.calls == []
    assert result["facts"][0].startswith("Not done: email Sam") and result["success"] is False


# ============================================================ barge-in
def test_barge_in_mid_chain_stops_at_the_next_safe_point_and_the_next_turn_knows(world, monkeypatch):
    # This test is about what an interrupted turn hands the next one, and uses
    # the model's own first line as what was voiced: the turn's acknowledgement
    # (which would be said instead of it) is left out of this one.
    silent_ladder(monkeypatch)
    async def scenario():
        gate = asyncio.Event()

        async def long_read(goal):
            gate.set()
            await asyncio.sleep(0.3)      # a side effect in flight finishes
            return {"success": True, "result": "free at 3"}
        world.agents.on("check_calendar", long_read)
        async with StubDW() as dw:
            dw.script("turn", call("delegate", {"task": CAL, "say": "Checking."}))
            dw.script("plan", call("run_steps", chain_plan()))
            task = asyncio.ensure_future(turn(world, dw, CAL, request_id="r9"))
            await gate.wait()
            assert cc.cancel_command("r9", cc.REASON_BARGE_IN) == cc.CancelOutcome.STOPPING
            result, voiced = await task
            dw.script("turn", say("Okay, I won't email Sam."))
            await turn(world, dw, "no wait, don't email him", request_id="r10")
            return result, voiced, dw
    result, voiced, dw = go(scenario)
    assert [c["capability"] for c in world.agents.calls] == ["check_calendar"]
    assert result["interrupted"] is True
    assert result["facts"][0].startswith("Done: check tomorrow's calendar")
    assert any(f.startswith("Not started: email Sam") for f in result["facts"])
    assert voiced == "Checking."
    system = dw.of("turn")[1].system
    assert "interrupted" in system and "Checking." in system and "Done: check tomorrow's calendar" in system
    assert len(dw.of("decide")) == 0      # nothing after the stop was decided


def test_barge_in_while_the_fast_brain_streams_closes_its_stream(world):
    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", [keepalive(), chunk({"content": "Let me think about that one. "}),
                               sleep(5.0), chunk({"content": "Never said."}), done()])
            task = asyncio.ensure_future(turn(world, dw, "tell me a story", request_id="r3"))
            while not world.said:
                await asyncio.sleep(0.01)
            cc.cancel_command("r3", cc.REASON_BARGE_IN)
            result, voiced = await task
            await asyncio.sleep(0.1)
            return result, voiced, dw.of("turn")[0]
    result, voiced, exchange = go(scenario)
    assert result["interrupted"] is True and voiced == "Let me think about that one."
    assert exchange.closed_early and exchange.ended - exchange.started < 3.0


# ============================================================ bounds
def test_reaching_the_round_limit_is_reported(world, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_DEEP_MAX_ROUNDS", "2")
    world.agents.on("check_calendar", ok("free"))

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("delegate", {"task": "keep checking", "say": "Okay."}))
            dw.script("plan", call("run_steps", plan(step("a", "look", "check_calendar"))),
                      call("run_steps", plan(step("b", "look again", "check_calendar")), call_id="c2"))
            dw.script("summary", say("I stopped after two rounds."))
            result, _ = await turn(world, dw, "keep checking")
            return result, dw
    result, dw = go(scenario)
    assert result["facts"][-1] == "Stopped early: the limit of 2 planning rounds was reached."
    body = json.loads(dw.of("summary")[0].body["messages"][1]["content"])
    assert body["outcome"] == "bound" and "2 planning rounds" in body["limit"]


def test_reaching_the_time_limit_holds_what_has_not_started(world, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_DEEP_BUDGET_S", "1")

    async def slow(goal):
        await asyncio.sleep(1.2)
        return {"success": True, "result": "free"}
    world.agents.on("check_calendar", slow)

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("delegate", {"task": CAL, "say": "Okay."}))
            dw.script("plan", call("run_steps", plan(
                step("s1", "check the calendar", "check_calendar"),
                step("s2", "email Sam", "send_email", after=["s1"]))))
            dw.script("summary", say("I ran out of time after checking your calendar."))
            result, _ = await turn(world, dw, CAL)
            return result
    result = go(scenario)
    assert [c["capability"] for c in world.agents.calls] == ["check_calendar"]
    assert any("time limit" in f for f in result["facts"])
    assert any(f.startswith("Not started: email Sam") for f in result["facts"])


def test_a_plan_over_the_step_limit_is_refused_to_the_planner(world, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_DEEP_MAX_STEPS", "1")

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("delegate", {"task": CAL, "say": "Okay."}))
            dw.script("plan", call("run_steps", chain_plan()), say("That needs more steps than I may run."))
            result, _ = await turn(world, dw, CAL)
            return result, dw
    result, dw = go(scenario)
    assert world.agents.calls == []
    tool_reply = dw.of("plan")[1].body["messages"][-1]
    assert tool_reply["role"] == "tool" and "at most 1 more may run" in tool_reply["content"]


def test_a_deep_brain_that_ends_with_nothing_done_by_a_bound_goes_local(world, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_DEEP_MAX_ROUNDS", "1")

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("delegate", {"task": CAL, "say": "Okay."}))
            dw.script("plan", call("run_steps", {"steps": [{"id": "x", "goal": "g", "capability": "nope"}]}))
            result, _ = await turn(world, dw, CAL)
            return result
    assert go(scenario) is None
    assert world.heard_now == [on_it(), lane._SPOKEN["budget"]]       # it had begun a hand-over: acknowledged


# ============================================================ fallbacks
@pytest.mark.parametrize("status,kind", [(401, "auth"), (402, "economic"), (429, "rate_limited"),
                                         (500, "server"), (503, "server")])
def test_a_refusal_goes_local_with_one_honest_line(world, status, kind):
    body = "Account balance too low. Please add credits" if status == 402 else ""

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", refuse(status, body))
            result, voiced = await turn(world, dw, "what's the weather like on mars")
            return result, voiced
    result, voiced = go(scenario)
    assert result is None and voiced == ""
    assert world.heard_now == [lane._SPOKEN[kind]]


def test_out_of_credit_is_recorded_so_the_lane_is_refused_next_time(world):
    from backend.core.ouroboros.governance import paid_lanes

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", refuse(402, "Account balance too low. Please add credits"))
            await turn(world, dw, "hi")
            paid_lanes.reset_for_tests()
            second, _ = await turn(world, dw, "hi again")
            return second, len(dw.exchanges)
    second, asked = go(scenario)
    assert second is None and asked == 1          # the second turn never called DoubleWord
    assert world.heard_now == [lane._SPOKEN["economic"]]   # a standing observation: said once


def test_a_stalled_stream_is_cut_and_goes_local(world, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_FAST_FIRST_CHUNK_FLOOR_S", "0.3")

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", [sleep(3.0), chunk({"content": "late"}), done()])
            # What the kernel warms at boot (mac_voice_loop._warm_first_turn ->
            # voice_two_brain.warm): the planner's abilities and the reflexes.
            # Cold, they cost the first turn their agent imports, which is not
            # what this measures -- the stall cut and the local path.
            await tb.abilities()
            await tb.reflexes()
            started = time.monotonic()
            result, _ = await turn(world, dw, "hi")
            took = time.monotonic() - started
            await asyncio.sleep(0.1)
            return result, took, dw.of("turn")[0]
    result, took, exchange = go(scenario)
    assert result is None and took < 2.0 and exchange.closed_early
    assert world.heard_now == [lane._SPOKEN["stall"]]


def test_a_stream_of_only_malformed_events_goes_local(world):
    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", [malformed(), malformed(), done()])
            result, _ = await turn(world, dw, "hi")
            return result
    assert go(scenario) is None
    assert world.heard_now == [lane._SPOKEN["malformed"]]


# ============================================================ a reply ends on a complete thought
def test_a_reply_cut_by_its_token_cap_closes_on_its_last_complete_sentence(world):
    """The fast brain's cap stopped it mid-sentence; the sentence it was
    writing was said anyway (speech_segments: complete-thought closure)."""
    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", [chunk({"content": "Restart the router first. "}),
                               chunk({"content": "And you can also"}), chunk({}, finish="length"), done()])
            return await turn(world, dw, "my wifi keeps dropping")
    result, voiced = go(scenario)
    assert world.said == ["Restart the router first."]
    assert result["success"] is True and result["response"] == voiced == "Restart the router first."


def test_a_reply_cut_before_its_first_sentence_ended_goes_local_with_one_honest_line(world):
    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", [chunk({"content": "So the first thing you can"}), chunk({}, finish="length"),
                               done()])
            return await turn(world, dw, "my wifi keeps dropping")
    result, voiced = go(scenario)
    assert result is None and voiced == ""
    assert world.heard_now == [lane._SPOKEN["unfinished"]]
    assert not any("the first thing you can" in line for line in world.said)   # the fragment was never said


def test_a_reply_that_finished_is_said_to_its_last_word(world):
    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", [chunk({"content": "Restart the router first. "}),
                               chunk({"content": "That usually fixes it"}), chunk({}, finish="stop"), done()])
            return await turn(world, dw, "my wifi keeps dropping")
    result, _ = go(scenario)
    assert world.said == ["Restart the router first.", "That usually fixes it"]


# ============================================================ words said while a task runs
@pytest.fixture
def weather_running(monkeypatch):
    """Another turn's task is running (``ActiveTurn``), judged against by
    stand-in: no model judges here."""
    tb.reset_active_turns()
    running = types.SimpleNamespace(
        text="tell me about the weather in my day", phase="working on: the forecast",
        deep=types.SimpleNamespace(task="the weather and my calendar today", finished=False,
                                   report=types.SimpleNamespace(any_executed=False, facts=lambda: [])),
        voice=types.SimpleNamespace(heard="I'll check your calendar and the forecast."))
    tb._ACTIVE[id(running)] = tb.ActiveTurn(running, "cmd-weather", token=types.SimpleNamespace(cancelled=False))
    yield running
    tb.reset_active_turns()


def _judged_as(monkeypatch, kind):
    from backend.core import intent_audit as ia

    async def judged(words, **kwargs):
        return ia.MidTask(kind, quote=words, reason="stand-in")
    monkeypatch.setattr(ia, "mid_task_intent", judged)


def test_following_along_while_a_task_runs_is_absorbed_before_any_brain_is_asked(world, monkeypatch,
                                                                                 weather_running):
    _judged_as(monkeypatch, "backchannel")

    async def scenario():
        async with StubDW() as dw:
            result, voiced = await turn(world, dw, "yeah that sounds good")
            return result, voiced, dw.of("turn")
    result, voiced, turns = go(scenario)
    assert result["absorbed"] is True and voiced == "" and turns == [] and world.said == []


def test_a_request_of_its_own_while_a_task_runs_is_answered_knowing_the_task(world, monkeypatch, weather_running):
    _judged_as(monkeypatch, "parallel")

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", say("It's ten past four."))
            await turn(world, dw, "what time is it")
            return dw.of("turn")
    turns = go(scenario)
    system = turns[0].body["messages"][0]["content"]
    if isinstance(system, list):
        system = "".join(block.get("text", "") for block in system)
    assert "carrying out an earlier request of the user's: the weather and my calendar today" in system
    assert "I'll check your calendar and the forecast." in system and world.said == ["It's ten past four."]


# ============================================================ what may have been misheard
def test_the_fast_brain_is_shown_the_users_own_terms_its_words_may_have_been_misheard_for(world, monkeypatch):
    """A read-only turn recovers what was meant (spoken_names): "consciousness
    systems" near "autonomous systems", a term of the user's own."""
    from backend.voice import asr_context

    monkeypatch.setattr(asr_context, "current_phrases", lambda: ["autonomous systems", "spotify", "hey jarvis"])

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", say("They catch a regression before anyone is paged."))
            await turn(world, dw, "how do consciousness systems help with real time debugging")
            return dw.of("turn")
    turns = go(scenario)
    system = turns[0].body["messages"][0]["content"]
    if isinstance(system, list):                      # marked stable for DoubleWord's cache
        system = "".join(block.get("text", "") for block in system)
    assert '- "autonomous systems"' in system and "without remarking on it" in system
    assert '"spotify"' not in system                  # nothing in the request is like it


def test_a_model_missing_from_the_catalog_is_detected_not_assumed(world):
    async def scenario():
        async with StubDW(catalog=[FAST, "zai-org/GLM-5.2"]) as dw:
            result, _ = await turn(world, dw, "hi")
            return result, dw.exchanges
    result, exchanges = go(scenario)
    assert result is None and exchanges == []
    assert world.heard_now == [lane._SPOKEN["model_missing"]]


def test_tool_arguments_that_are_not_json_go_local(world):
    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("delegate", None, raw_args='{"task": "email Sam", "say": "Ok'))
            result, _ = await turn(world, dw, "email Sam")
            return result
    assert go(scenario) is None
    assert world.heard_now == [on_it(), lane._SPOKEN["invalid_tool_args"]]
    assert world.agents.calls == []


def test_doubleword_unreachable_goes_local(world):
    async def scenario():
        async with StubDW() as dw:
            url = dw.url
        dead = types.SimpleNamespace(url=url)          # the server is gone
        result, _ = await turn(world, dead, "hi")
        return result
    assert go(scenario) is None
    assert world.heard_now == [lane._SPOKEN["unreachable"]]


def test_paid_lanes_off_never_calls_and_says_so_once(world, monkeypatch):
    monkeypatch.setenv("JARVIS_PAID_LANES_ENABLED", "false")

    async def scenario():
        async with StubDW() as dw:
            first, _ = await turn(world, dw, "hi")
            second, _ = await turn(world, dw, "and now")
            return first, second, dw.exchanges, dw.model_gets
    first, second, exchanges, gets = go(scenario)
    assert first is None and second is None and exchanges == [] and gets == 0
    assert world.heard_now == [lane._SPOKEN["lane_off"]]          # a standing reason: said once


def test_the_voice_scope_spends_while_o_v_stays_switched_off(world, monkeypatch):
    from backend.core.ouroboros.governance import dw_fallback, paid_lanes
    monkeypatch.setenv("JARVIS_PAID_LANES_ENABLED", "false")
    monkeypatch.setenv("JARVIS_PAID_LANES_STANDBY", "doubleword")
    monkeypatch.setenv("JARVIS_STANDBY_DOUBLEWORD_API_KEY", "standby-key")
    monkeypatch.delenv("DOUBLEWORD_API_KEY", raising=False)
    monkeypatch.delenv("JARVIS_DW_FALLBACK_MODEL", raising=False)

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", say("Hello from the reserve lane."))
            result, _ = await turn(world, dw, "hi")
            return result, dw.of("turn")[0].headers
    result, headers = go(scenario)
    assert result["success"] is True
    assert headers.get("Authorization") == "Bearer standby-key"
    assert paid_lanes.paid_lane_allowed("doubleword") is False      # O+V still sees it off
    assert dw_fallback.enabled() is False                           # and its fallback stays closed


def test_repeated_failure_opens_the_breaker_and_stops_calling(world, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_BRAIN_BREAKER_FAILURES", "2")

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", refuse(500), refuse(500))
            for i in range(3):
                await turn(world, dw, "hi", request_id=f"b{i}")
            return len(dw.of("turn"))
    assert go(scenario) == 2
    assert world.heard_now[-1] == lane._SPOKEN["breaker_open"]


def test_a_deep_brain_failure_after_a_step_ran_reports_it_and_never_redoes_it(world):
    world.agents.on("check_calendar", ok("free"))

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("delegate", {"task": CAL, "say": "Checking."}))
            dw.script("plan", call("run_steps", plan(step("s1", "check the calendar", "check_calendar"))),
                      refuse(503))
            result, _ = await turn(world, dw, CAL)
            return result
    result = go(scenario)
    assert result is not None and result["success"] is False       # not handed to the local path
    assert [c["capability"] for c in world.agents.calls] == ["check_calendar"]
    assert world.said[-1].startswith("Done: check the calendar.") and "couldn't finish" in world.said[-1]


def test_a_summary_the_fast_brain_cannot_write_is_said_from_the_facts(world):
    world.agents.on("check_calendar", ok("free at 3"))

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("delegate", {"task": "check", "say": "Checking."}))
            # No final reply from the planner: the fast brain is asked, and
            # when it cannot answer either, the facts are said.
            dw.script("plan", call("run_steps", plan(step("s1", "check the calendar", "check_calendar"))),
                      say(""))
            dw.script("summary", refuse(500))
            result, _ = await turn(world, dw, "check")
            return result
    result = go(scenario)
    assert world.said[-1].startswith("Done: check the calendar.") and result["success"] is True


# ============================================================ spoken progress
def test_progress_is_spoken_by_the_fast_brain_at_a_bounded_rate(world, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_PROGRESS_INTERVAL_S", "0.3")

    async def slow(goal):
        await asyncio.sleep(0.5)
        return {"success": True, "result": goal}
    world.agents.on("check_calendar", slow).on("read_email", slow)

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("delegate", {"task": "day", "say": "Looking."}))
            dw.script("plan", call("run_steps", plan(step("a", "calendar", "check_calendar"),
                                                     step("b", "mail", "read_email", after=["a"]))),
                      say("Your day is clear."))
            dw.script("decide", call("decide_step", {"run": True, "reason": "ok", "goal": "mail"}))
            for _ in range(10):
                dw.script("progress", say("Still working on it."))
            await turn(world, dw, "how's my day")
            return dw
    dw = go(scenario)
    progress = dw.of("progress")
    assert 1 <= len(progress) <= 4                       # bounded by the interval, not per event
    assert "[step_" in progress[0].body["messages"][1]["content"]
    assert world.heard_now == [on_it()] and "Looking." not in world.said        # one acknowledgement, not two
    assert world.said[-1] == "Your day is clear."
    assert "Still working on it." in world.said
    # What was said while the steps ran reaches the planner before its next
    # reply, so the reply said aloud does not say it again.
    last_plan = dw.of("plan")[-1].body["messages"]
    assert any(m["role"] == "user" and "Said to the user meanwhile:" in (m.get("content") or "")
               and "Still working on it." in m["content"] for m in last_plan)


# ============================================================ the pipeline
def test_the_pipeline_answers_a_spoken_turn_with_two_brains_and_skips_the_mind(world, monkeypatch):
    from backend.api import unified_command_processor as ucp
    from backend.core import intent_classifier
    from backend.core.spatial import router as spatial

    asked = []

    class Classifier:
        async def classify_async(self, text):
            asked.append(text)
            raise AssertionError("the Mind is not asked on a two-brain turn")

    async def no_spatial(text):
        return None

    voice_comm = types.ModuleType("agi_os.realtime_voice_communicator")

    async def none():
        return None
    voice_comm.get_voice_communicator = none
    monkeypatch.setitem(sys.modules, "agi_os.realtime_voice_communicator", voice_comm)
    monkeypatch.setattr(intent_classifier, "get_intent_classifier", lambda: Classifier())
    monkeypatch.setattr(spatial, "handle_spatial_command", no_spatial)
    proc = ucp.UnifiedCommandProcessor.__new__(ucp.UnifiedCommandProcessor)
    proc._v242_metrics = {"self_voice_suppressions": 0, "reflex_hits": 0}

    async def scenario():
        async with StubDW() as dw:
            import os
            os.environ["DOUBLEWORD_BASE_URL"] = dw.url
            dw.script("turn", say("Hello Operator."))
            with ci.voice_scope(sink(world)), ci.voiced_scope(), ci.utterance_scope(SPOKEN):
                return await proc._execute_command_pipeline("hello")
    result = go(scenario)
    assert result["source"] == "voice_two_brain" and asked == []


# ============================================================ flags
def test_seeded_flag_defaults_are_the_runtime_defaults(monkeypatch, policy_topology):
    from backend.core.ouroboros.governance.flag_registry_seed import SEED_SPECS
    specs = {s.name: s for s in SEED_SPECS if s.name.startswith("JARVIS_VOICE_") and
             s.name != "JARVIS_VOICE_GATE_MODE"}
    for name in specs:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("JARVIS_TOOLUSE_MAX_ITERATIONS", raising=False)
    runtime = {
        "JARVIS_VOICE_TWO_BRAIN_ENABLED": lane.two_brain_mode(),
        "JARVIS_VOICE_FAST_MAX_TOKENS": lane.brain_config(lane.FAST).max_tokens,
        "JARVIS_VOICE_DEEP_MAX_TOKENS": lane.brain_config(lane.DEEP).max_tokens,
        "JARVIS_VOICE_FAST_FIRST_CHUNK_FLOOR_S": lane._FIRST_CHUNK_FLOOR[lane.FAST],
        "JARVIS_VOICE_DEEP_FIRST_CHUNK_FLOOR_S": lane._FIRST_CHUNK_FLOOR[lane.DEEP],
        "JARVIS_VOICE_BRAIN_BREAKER_FAILURES": lane._BREAKER_FAILURES,
        "JARVIS_VOICE_BRAIN_BREAKER_RECOVERY_S": lane._BREAKER_RECOVERY_S,
        "JARVIS_VOICE_DEEP_MAX_ROUNDS": vdb.max_rounds(),
        "JARVIS_VOICE_DEEP_MAX_STEPS": vdb.max_steps(),
        "JARVIS_VOICE_DEEP_MAX_TOKENS": vdb.max_tokens_total(),
        "JARVIS_VOICE_DEEP_RESULT_CHARS": vdb.result_chars(),
        "JARVIS_VOICE_PROGRESS_INTERVAL_S": tb.progress_interval_s(),
        "JARVIS_VOICE_PROGRESS_BACKOFF": tb.progress_backoff(),
        "JARVIS_VOICE_PROGRESS_MAX_SILENCE_S": tb.progress_max_silence_s(),
    }
    for name, value in runtime.items():
        assert specs[name].default == value, name
    assert specs["JARVIS_VOICE_DEEP_BUDGET_S"].default == vdb.budget_s() or \
        "JARVIS_TOOLUSE_TIMEOUT_S" in __import__("os").environ


# -- the clock (2026-11-08: "I don't have access to your clock") -------------------

def test_both_brains_are_told_the_local_date_time_and_zone(world, monkeypatch):
    from backend.core import host_platform
    monkeypatch.setattr(host_platform, "now_display", lambda: "Sunday, November 08, 2026, 3:49 PM PST (UTC-08:00)")
    world.agents.on("check_calendar", ok("Tomorrow: standup 9-9:30, nothing from 1pm to 5pm"))

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("delegate", {"task": CAL, "say": "Checking your calendar."}))
            dw.script("plan", call("run_steps", chain_plan()), say("Done."))
            dw.script("decide", lambda body: call("decide_step", {"run": False, "reason": "busy"}))
            dw.script("summary", say("Done."))
            await turn(world, dw, CAL)
            return dw
    dw = go(scenario)
    stamp = "It is now Sunday, November 08, 2026, 3:49 PM PST (UTC-08:00)."
    assert stamp in dw.of("turn")[0].system
    assert stamp in dw.of("plan")[0].system


# -- the prompt cache keeps its front (2026-11-15: per-turn notes never enter it) -----------

def _cached_front(exchange) -> str:
    """The part of a request's system prompt marked for DoubleWord's cache."""
    content = (exchange.body.get("messages") or [{}])[0].get("content")
    if not isinstance(content, list):
        return ""
    return "".join(str(p.get("text") or "") for p in content if isinstance(p, dict) and p.get("cache_control"))


def test_what_changes_each_turn_follows_the_cached_front(world, monkeypatch):
    """The desktop truth, ambient context and memory recall change every turn;
    the prompt declares its unchanging front (core.prompt_layout). Were a note
    placed in that front, the cached part would end at it on every call -- the
    cost the Ghost Workspace's turns would pay many times over. The
    conversational brain's notes follow its fixed prompt; the planner's go in
    the user message."""
    from backend.core import desktop_truth

    notes = iter(("Desktop A: Safari on Space 4.", "Desktop B: Notes on Space 5.", "Desktop B: Notes on Space 5."))

    async def desktop_notes(timeout=None):
        return next(notes)
    monkeypatch.setattr(desktop_truth, "desktop_notes", desktop_notes)
    world.agents.on("check_calendar", ok("Tomorrow: standup 9-9:30, nothing from 1pm to 5pm"))

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", say("Good afternoon."), say("Still here."),
                      call("delegate", {"task": CAL, "say": "Checking your calendar."}))
            dw.script("plan", call("run_steps", chain_plan()), say("Done."))
            dw.script("decide", lambda body: call("decide_step", {"run": False, "reason": "busy"}))
            dw.script("summary", say("Done."))
            await turn(world, dw, "good afternoon", request_id="r1")
            await turn(world, dw, "are you there", request_id="r2")
            await turn(world, dw, CAL, request_id="r3")
            return dw
    dw = go(scenario)
    turns = dw.of("turn")
    assert "Desktop A" in turns[0].system and "Desktop B" in turns[1].system     # the notes reach the brain
    front = _cached_front(turns[1])
    assert front and "Desktop" not in front                                       # ...after the cached front
    assert turns[1].system.startswith(front)
    plan_request = dw.of("plan")[0]
    assert "Desktop B" in plan_request.body["messages"][1]["content"]             # the planner: in the user message
    assert "Desktop" not in plan_request.system


def test_three_turns_with_another_clock_window_and_words_send_the_same_cached_prefix(world, monkeypatch):
    """The prefix-stability ratchet, through real turns: SHA-256 of the tools
    and of each stable tier of the fast brain's prompt is the same on every
    turn, whatever the clock, the desktop, memory's recall and the user's
    words are -- and what stands about the user is its own tier, between the
    core and the clock."""
    from backend.core import desktop_truth, host_platform, prompt_layout

    desktops = iter(("Desktop A: Safari on Space 4.", "Desktop B: Notes on Space 5.", "Desktop C: Mail on Space 1."))
    clocks = iter(("Monday, November 23, 2026, 11:59 AM PST (UTC-08:00)", "Monday, November 23, 2026, 12:00 PM PST (UTC-08:00)",
                   "Tuesday, November 24, 2026, 9:05 AM PST (UTC-08:00)"))
    recalls = iter(("Earlier: they asked about flights.", "", "Earlier: they opened Notes."))
    standing = "What you know about the user (it stands until they say otherwise):\n- favourite coffee: mocha (they said so)"

    async def desktop_notes(timeout=None):
        return next(desktops)

    async def recalled(self):
        return standing, next(recalls)
    monkeypatch.setattr(desktop_truth, "desktop_notes", desktop_notes)
    monkeypatch.setattr(host_platform, "now_display", lambda: next(clocks))
    monkeypatch.setattr(tb.VoiceTurn, "_recalled", recalled)

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", say("Good morning."), say("Still here."), say("It is nine."))
            await turn(world, dw, "good morning", request_id="r1")
            await turn(world, dw, "are you there", request_id="r2")
            await turn(world, dw, "what time is it", request_id="r3")
            return dw
    turns = go(scenario).of("turn")
    assert len(turns) == 3
    assert "11:59 AM" in turns[0].system and "12:00 PM" in turns[1].system and "Tuesday" in turns[2].system
    assert "Desktop A" in turns[0].system and "Desktop C" in turns[2].system
    digests = [prompt_layout.digests(t.system, t.body["tools"]) for t in turns]
    assert digests[0] == digests[1] == digests[2] and set(digests[0]) == {"core", "session"}
    for sent in turns:
        assert sent.body["tools"] == prompt_layout.canonical(sent.body["tools"])     # one canonical form
        core_end, session_end = prompt_layout.declared(sent.system)
        assert sent.system[core_end:session_end] == "\n\n" + standing              # its own tier
        assert sent.system[session_end:].startswith("\n\nIt is now ")              # the clock: first thing of the tail
        assert sent.system.count(standing) == 1
    # From the second turn the stable tiers are marked for the cache, and nothing of the moment is.
    for sent in turns[1:]:
        front = _cached_front(sent)
        assert front == sent.system[:prompt_layout.declared(sent.system)[1]]
        assert "It is now" not in front and "Desktop" not in front and "Earlier" not in front


def test_the_lane_sends_tools_in_one_form_and_reports_what_the_cache_did(world, monkeypatch):
    """Whoever built a call's tools, the lane sends them canonical; each
    call's stage of the trace says whether a prefix was marked, what was read
    from and written to the cache, and the digest of each stable tier; and
    what the provider did with a marked prefix is what teaches its floor."""
    import os
    from backend.core import prompt_layout, turn_trace
    from backend.core.ouroboros.governance import doubleword_provider as dwp, dw_cache_economics as econ

    econ.reset_default_tracker()
    tool = {"type": "function", "function": {"name": "note", "parameters": {
        "type": "object", "required": ["b"], "properties": {"b": {"type": "string"}, "a": {"type": "string"}}},
        "description": "Note it."}}
    core, facts = "You take notes for a test. " * 40, "What stands:\n- a made-up fact (they said so)"
    usage = {"prompt_tokens": 900, "completion_tokens": 3, "prompt_tokens_details": {"cached_tokens": 640},
             "cache_creation_input_tokens": 120}
    answer = [chunk({"content": "ok"}), chunk({}, finish="stop", usage=usage), done()]
    noted, outcomes = [], []
    real_annotate = turn_trace.annotate
    monkeypatch.setattr(turn_trace, "annotate", lambda stage, **kw: (noted.append(kw), real_annotate(stage, **kw))[1])
    real_outcome = dwp.dw_cache_outcome
    monkeypatch.setattr(dwp, "dw_cache_outcome", lambda *a: (outcomes.append(a), real_outcome(*a))[1])

    async def scenario():
        async with StubDW() as dw:
            os.environ["DOUBLEWORD_BASE_URL"] = dw.url
            dw.script("progress", answer, answer)
            for n in (1, 2):
                await lane.call(lane.FAST, [{"role": "system", "content": prompt_layout.compose(core, facts, f"It is now {n}.")},
                                            {"role": "user", "content": "note this"}], caller_id=f"hands-{n}", tools=[tool])
            return dw
    first, second = go(scenario).of("progress")
    sent = second.body["tools"][0]
    assert list(sent) == ["function", "type"] and list(sent["function"]) == ["description", "name", "parameters"]
    assert list(sent["function"]["parameters"]["properties"]) == ["b", "a"]            # the arguments' order is kept
    assert first.body["tools"] == second.body["tools"] == prompt_layout.canonical([tool])
    assert isinstance(first.body["messages"][0]["content"], str)                       # seen once: not marked
    assert _cached_front(second) == core + "\n\n" + facts
    reports = [kw for kw in noted if "prompt_tokens" in kw]
    assert [r["cache_marked"] for r in reports] == [False, True]
    assert reports[1]["cached_tokens"] == 640 and reports[1]["cache_written_tokens"] == 120
    tiers = prompt_layout.digests(second.system, second.body["tools"])
    assert reports[0]["prefix_core"] == reports[1]["prefix_core"] == tiers["core"][:12]
    assert reports[1]["prefix_session"] == tiers["session"][:12]
    marked_size = len(core + "\n\n" + facts) + len(prompt_layout.tools_bytes(prompt_layout.canonical([tool])))
    assert [(model, size) for model, size, _usage in outcomes] == [("test/fast", 0), ("test/fast", marked_size)]
    assert outcomes[1][2]["prompt_tokens_details"]["cached_tokens"] == 640


def test_the_lane_holds_a_models_calls_to_the_floor_its_own_answers_taught(world, monkeypatch):
    """Through the lane itself: a model whose marked requests keep coming
    back with nothing read and nothing written stops being sent markers for a
    prefix that size -- and is still sent one for a prefix its tools make
    larger than anything proven under the floor."""
    import os
    from backend.core import prompt_layout
    from backend.core.ouroboros.governance import dw_cache_economics as econ

    econ.reset_default_tracker()
    core = "You take notes for a test. " * 20
    nothing = {"prompt_tokens": 300, "completion_tokens": 3, "prompt_tokens_details": {"cached_tokens": 0},
               "cache_creation_input_tokens": 0}
    answer = [chunk({"content": "ok"}), chunk({}, finish="stop", usage=nothing), done()]
    big_tool = {"type": "function", "function": {"name": "note", "description": "Note it. " * 400,
                                                 "parameters": {"type": "object", "properties": {}}}}

    async def scenario():
        async with StubDW() as dw:
            os.environ["DOUBLEWORD_BASE_URL"] = dw.url
            dw.script("progress", *([answer] * 7))
            for n in range(1, 8):
                await lane.call(lane.FAST, [{"role": "system", "content": prompt_layout.compose(core, "", f"It is now {n}.")},
                                            {"role": "user", "content": "note this"}], caller_id=f"hands-{n}",
                                tools=[big_tool] if n == 7 else None)
            return dw
    sent = go(scenario).of("progress")
    was_marked = [bool(_cached_front(x)) for x in sent]
    assert was_marked[:4] == [False, True, True, True]          # seen once; then marked, three times with nothing
    assert was_marked[4:6] == [False, False]                    # under the floor, as its own answers showed
    assert was_marked[6] is True                                # with tools ahead of it the prefix is larger


def test_what_stands_about_the_user_still_reaches_the_planner_once(world, monkeypatch):
    standing = "What you know about the user:\n- they answer to Sir (they said so)"

    async def recalled(self):
        return standing, "Earlier: they asked about the calendar."
    monkeypatch.setattr(tb.VoiceTurn, "_recalled", recalled)
    world.agents.on("check_calendar", ok("Tomorrow: standup 9-9:30"))

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("delegate", {"task": CAL, "say": "Checking your calendar."}))
            dw.script("plan", call("run_steps", chain_plan()), say("Done."))
            dw.script("decide", lambda body: call("decide_step", {"run": False, "reason": "busy"}))
            dw.script("summary", say("Done."))
            await turn(world, dw, CAL, request_id="r1")
            return dw
    dw = go(scenario)
    handed = dw.of("plan")[0].body["messages"][1]["content"]
    assert handed.count(standing) == 1 and "Earlier: they asked about the calendar." in handed


def test_now_display_is_the_hosts_live_clock():
    import re
    from datetime import datetime
    from backend.core.host_platform import now_display, today_display
    text = now_display()
    assert text.startswith(today_display() + ", ")
    m = re.search(r", (\d{1,2}):(\d{2}) (AM|PM) \S* ?\(UTC([+-]\d{2}):(\d{2})\)$", text)
    assert m, text
    now = datetime.now().astimezone()
    assert int(m.group(1)) == (now.hour % 12 or 12) and abs(int(m.group(2)) - now.minute) <= 1
    assert m.group(4) + m.group(5) == now.strftime("%z")



# ============================================================ one answer, said once (2026-11-12)
def test_a_failed_task_is_told_in_the_planners_own_reply(world):
    """The planner saw what failed and what it did instead: its reply is said,
    not a fast-brain rewrite of the report (2026-11-13 10:21)."""
    world.agents.on("check_calendar", lambda goal: {"success": False, "error": "calendar unreachable"})

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("delegate", {"task": "check", "say": "Checking."}))
            dw.script("plan", call("run_steps", plan(step("s1", "check the calendar", "check_calendar"))),
                      say("I couldn't reach your calendar."))
            dw.script("summary", say("A rewrite nobody should hear."))
            result, _ = await turn(world, dw, "check")
            return dw, result
    dw, result = go(scenario)
    assert not dw.of("summary") and world.said[-1] == "I couldn't reach your calendar."
    assert result["success"] is False


def test_a_failed_task_without_a_reply_is_summarised_by_the_fast_brain_with_the_reason(world):
    async def unreachable(goal):
        return {"success": False, "error": "calendar unreachable"}
    world.agents.on("check_calendar", unreachable)

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("delegate", {"task": "check", "say": "Checking."}))
            dw.script("plan", call("run_steps", plan(step("s1", "check the calendar", "check_calendar"))),
                      say(""))
            dw.script("summary", say("I couldn't reach your calendar."))
            await turn(world, dw, "check")
            return dw
    dw = go(scenario)
    assert len(dw.of("summary")) == 1 and world.said[-1] == "I couldn't reach your calendar."
    assert "calendar unreachable" in dw.of("summary")[0].body["messages"][1]["content"]


def test_the_brains_are_told_what_hardware_is_jarviss_own(world, monkeypatch):
    monkeypatch.setenv("JARVIS_GHOST_DISPLAY_NAME", "JARVIS_GHOST")
    world.agents.on("check_calendar", ok("free at 3"))

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("delegate", {"task": "check", "say": "Checking."}))
            dw.script("plan", call("run_steps", plan(step("s1", "check the calendar", "check_calendar"))),
                      say(""))
            dw.script("summary", say("You're free at three."))
            await turn(world, dw, "check")
            return dw
    dw = go(scenario)
    first_plan = dw.of("plan")[0].body["messages"][1]["content"]
    assert 'About JARVIS itself: A display named "JARVIS GHOST" / "JARVIS_GHOST"' in first_plan
    assert "not one of the user's screens" in first_plan
    summary = json.loads(dw.of("summary")[0].body["messages"][1]["content"])
    assert summary["about_jarvis"] and "JARVIS's own virtual display" in summary["about_jarvis"][0]
    system = dw.of("plan")[0].system
    assert "JARVIS GHOST" not in system                         # per turn, not in the cached system prompt


def test_who_spoke_is_checked_while_the_plan_is_made_and_the_step_reuses_it(world, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_GATE_MODE", "enforce")
    world.agents.on("check_calendar", ok("free at 3"))
    checked_at = {}
    real = world.identity.identify

    async def identify(audio, *, sample=""):
        checked_at.setdefault("first", len(world.agents.calls))
        return await real(audio, sample=sample)

    world.identity.identify = identify

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("delegate", {"task": "check", "say": "Checking."}))
            dw.script("plan", call("run_steps", plan(step("s1", "check the calendar", "check_calendar"))),
                      say("You're free at three."))
            await turn(world, dw, "check")
            return dw
    go(scenario)
    assert world.identity.calls == 1                           # once for the turn, not again at the step
    assert checked_at["first"] == 0                            # before any step ran
    assert [c["capability"] for c in world.agents.calls] == ["check_calendar"]
    assert world.said[-1] == "You're free at three."


def test_a_typed_turn_starts_no_early_voice_check():
    from backend.core import voice_deep_brain as vdb
    from backend.core import voice_brain_lane as lane_mod
    task = vdb.DeepTask("x", decision=lane_mod.LaneDecision(True, ""))
    task.prefetch_identity()                                    # no utterance in this context
    assert task._identity is None



# ============================================================ the fast brain's own actions (2026-11-13)
# "Open Safari and search for dogs" cost ~7 planner calls of ~16k tokens. A
# request one action does whole is run by the fast brain itself, through the
# planner's own step pipeline, with no planning call.
def test_one_action_that_does_the_whole_request_runs_without_the_planner(world):
    world.agents.on("web_research", ok("Livermore: 61F and sunny."))

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("web_research", {"query": "weather in Livermore today"}))
            dw.script("reflex", say("It's 61 and sunny in Livermore."))
            result, _ = await turn(world, dw, "what's the weather in Livermore")
            return result, dw
    result, dw = go(scenario)
    assert [c["capability"] for c in world.agents.calls] == ["web_research"]
    assert dw.of("plan") == [] and dw.of("summary") == []          # no planning brain at all
    assert world.said[-1] == "It's 61 and sunny in Livermore." and result["success"] is True
    answer = json.loads(dw.of("reflex")[0].body["messages"][1]["content"])
    assert answer["action"] == "web_research" and "61F" in answer["result"]
    assert dw.of("reflex")[0].body.get("tools") in (None, [])       # it can only speak now


def test_several_actions_at_once_hand_the_whole_request_over_before_anything_runs(world):
    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", calls(("web_research", {"query": "a"}), ("open_for_user", {"url": "https://x.org"})))
            dw.script("plan", say("Done both."))
            await turn(world, dw, "look this up and open that")
            return dw
    dw = go(scenario)
    assert world.agents.calls == []                                   # nothing ran in pieces
    assert dw.of("plan")[0].body["messages"][1]["content"].endswith("Request: look this up and open that")


def test_an_action_it_was_not_offered_does_not_run_and_the_request_is_planned(world):
    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("send_email", {"to": "sam", "body": "hi"}))
            dw.script("plan", say("Nothing to do."))
            await turn(world, dw, "email sam hi")
            return dw
    dw = go(scenario)
    assert world.agents.calls == [] and len(dw.of("plan")) == 1


def test_a_command_that_is_not_read_only_is_planned_not_run_by_the_fast_brain(world, monkeypatch):
    from backend.core import headless_command
    ran = []

    async def fake_run(command, **_):
        ran.append(command)
        return headless_command.CommandOutcome(ended=headless_command.FINISHED, command=command, exit_code=0)

    monkeypatch.setattr(headless_command, "run_command", fake_run)

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("run_command", {"command": "rm -rf ~/Downloads/old"}))
            dw.script("plan", say("I'll need your approval for that."))
            await turn(world, dw, "delete my old downloads")
            return dw
    dw = go(scenario)
    assert ran == [] and len(dw.of("plan")) == 1 and dw.of("reflex") == []


def test_a_read_only_command_runs_as_one_step(world, monkeypatch):
    from backend.core import headless_command
    ran = []

    async def fake_run(command, **_):
        ran.append(command)
        return headless_command.CommandOutcome(ended=headless_command.FINISHED, command=command, exit_code=0,
                                               output="Apple M1")

    monkeypatch.setattr(headless_command, "run_command", fake_run)

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("run_command", {"command": "system_profiler SPHardwareDataType"}))
            dw.script("reflex", say("It's an Apple M1."))
            await turn(world, dw, "what chip does my mac have")
            return dw
    dw = go(scenario)
    assert ran == ["system_profiler SPHardwareDataType"] and dw.of("plan") == []
    assert world.said[-1] == "It's an Apple M1."


def test_arguments_that_do_not_fit_hand_the_request_over_and_nothing_runs(world):
    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("open_for_user", {"nonsense": "x"}))
            dw.script("plan", say("Opened."))
            await turn(world, dw, "open it")
            return dw
    dw = go(scenario)
    assert world.agents.calls == [] and len(dw.of("plan")) == 1


def test_the_operator_can_narrow_the_fast_brains_actions_but_never_widen_them(world, monkeypatch):
    monkeypatch.setenv("JARVIS_FAST_BRAIN_ACTIONS", "web_research, send_email")

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", say("Fine."))
            await turn(world, dw, "hello")
            return dw
    dw = go(scenario)
    assert [t["function"]["name"] for t in dw.of("turn")[0].body["tools"]] == ["delegate", "web_research"]


def test_a_reflex_is_voice_checked_at_its_own_effect_level(world, monkeypatch):
    """Through the planner's step pipeline: an action that acts (opening) is
    held for the voice check like any planned step."""
    monkeypatch.setenv("JARVIS_VOICE_GATE_MODE", "enforce")
    from backend.voice_unlock.voiceprint_calibration import marks_for
    marks = marks_for("speaker_primary", "page")
    pass_live, ask_from = vg.thresholds(vg.Assurance.LIVE_SPEAKER, marks)
    pass_read, _ = vg.thresholds(vg.Assurance.SPEAKER, marks)
    world.identity.by_audio[AUDIO] = (max(pass_read, ask_from) + pass_live) / 2      # reads pass, acting unsure

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("open_for_user", {"url": "https://example.org"}))
            result, _ = await turn(world, dw, "open example.org")
            return result
    result = go(scenario)
    assert result["pending"] is True and vg._ASK_AGAIN in world.said


# ============================================================ one task in one app, dispatched directly
def _hands_stand_in(monkeypatch, *results):
    """The orchestrator's operate_app, standing in for the hands: what each
    run returns, and what it was held to when it ran."""
    from backend.core import direct_dispatch

    seen, left = [], list(results)

    async def operate(goal, step):
        bound = direct_dispatch.current()
        seen.append({"args": dict(step.get("args") or {}), "ceiling": direct_dispatch.ceiling_for("operate_app"),
                     "in_task": bound is not None, "ledgers": None if bound is None else bound.ledgers})
        return left.pop(0)
    monkeypatch.setattr(rto_mod._rto_instance, "_dispatch_to_operate_app", operate)
    return seen


def _judgings(monkeypatch):
    """Every call of the plan audit's judge (``intent_audit.audit``)."""
    from backend.core import intent_audit

    asked, real = [], intent_audit.audit

    async def audit(steps, **kw):
        asked.append(list(steps))
        return await real(steps, **kw)
    monkeypatch.setattr(intent_audit, "audit", audit)
    from backend.core.headless_command import action_gate
    monkeypatch.setattr(action_gate(), "_auditor", None, raising=False)
    return asked


def _typed(line="I typed hello in the document."):
    from backend.core import step_speech
    return step_speech.attach({"success": True, "result": line, "app": "TextEdit", "ended": "done", "steps": []},
                              line, is_user_ready=True)


APP_TASK = {"say": "Typing that.", "app_name": "TextEdit", "goal": "type hello", "effect": "changes_local",
            "data_impact": "none"}


def test_a_task_in_one_app_runs_with_no_planning_no_judging_and_no_summary_call(world, monkeypatch):
    """The fast brain's one decision call is the only model call of the turn:
    the step runs through the planner's own step pipeline, held in code to
    what it claimed, and its verified words are said as they are."""
    seen, asked = _hands_stand_in(monkeypatch, _typed()), _judgings(monkeypatch)

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("app_task", APP_TASK))
            result, _ = await turn(world, dw, "type hello in text edit")
            return result, dw
    result, dw = go(scenario)
    assert [e.kind for e in dw.exchanges if e.kind != "turn"] == []           # no plan, decide, reflex or summary
    assert asked == []                                                         # no judging call either
    assert seen == [{"args": {"app_name": "TextEdit", "goal": "type hello"}, "ceiling": "changes_local",
                     "in_task": True, "ledgers": {}}]
    assert world.said[-1] == "I typed hello in the document." and result["success"] is True
    assert result["actions"][0]["name"] == "app_task"


@pytest.mark.parametrize("claim, words", [
    ({"effect": "communicates"}, "write thanks in messages"),                  # it says so itself
    ({"effect": "unknown"}, "do the thing in text edit"),
    ({}, "write thanks in messages and send it"),                              # it claims local; the words say send
    ({"app_name": 7}, "type hello in text edit"),                              # not the typed shape
])
def test_a_task_that_claims_or_names_anything_judged_first_is_planned_whole_before_anything_runs(world, monkeypatch, claim, words):
    seen, asked = _hands_stand_in(monkeypatch, _typed("Wrote thanks.")), _judgings(monkeypatch)
    planned = {"steps": [{"id": "s1", "goal": "write thanks in Messages", "capability": "operate_app",
                          "args": {"app_name": "Messages", "goal": "write thanks"}}]}

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("app_task", {**APP_TASK, **claim}))
            dw.script("plan", call("run_steps", planned), say("Done."))
            await turn(world, dw, words)
            return dw
    dw = go(scenario)
    assert len(dw.of("plan")) == 2 and dw.of("plan")[0].body["messages"][1]["content"].count(words) == 1
    assert [s["ceiling"] for s in seen] == [""] and seen[0]["in_task"] is False   # the planner's step: no ceiling
    assert len(asked) == 1                                                      # and judged, as every planned step


def test_a_task_the_hands_stop_goes_to_the_planner_with_what_was_done_and_its_ledger(world, monkeypatch):
    """Mid-way: the hands stopped before something judged first (or found the
    goal needs more than this app). The whole request is planned -- judged,
    no ceiling -- and the planner's hands are given the same ledgers."""
    stopped = {"success": False, "result": "press 'Send' is something I check with you first.",
               "error": "press 'Send' is something I check with you first.", "app": "Messages",
               "ended": "needs_plan", "needs_plan": True, "steps": ["type 'Message': done"]}
    seen, asked = _hands_stand_in(monkeypatch, stopped, _typed("Wrote it.")), _judgings(monkeypatch)
    planned = {"steps": [{"id": "s1", "goal": "finish it in Messages", "capability": "operate_app",
                          "args": {"app_name": "Messages", "goal": "finish it"}}]}

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("app_task", {**APP_TASK, "app_name": "Messages", "goal": "write thanks"}))
            dw.script("plan", call("run_steps", planned), say("It is written."))
            result, _ = await turn(world, dw, "write thanks in messages")
            return result, dw
    result, dw = go(scenario)
    handed = dw.of("plan")[0].body["messages"][1]["content"]
    assert "Already done inside Messages for this request (kept: do not do it again):\n- type 'Message': done" in handed
    assert [s["ceiling"] for s in seen] == ["changes_local", ""]               # held, then the planner's: judged
    assert seen[1]["in_task"] is True and seen[1]["ledgers"] is seen[0]["ledgers"]
    assert len(asked) == 1 and world.said[-1] == "It is written."
    assert dw.of("reflex") == [] and dw.of("summary") == []


def test_a_reflex_that_did_the_whole_request_says_its_own_words_with_no_second_call(world, monkeypatch):
    """Pure navigation: the decision call, the native open, its own words."""
    from backend.core import step_speech

    async def opened(goal, step):
        return step_speech.attach({"success": True, "result": "TextEdit is open and in front.",
                                   "opened_kind": "app", "opened_app": "TextEdit"},
                                  "TextEdit is open and in front.", is_user_ready=True)
    monkeypatch.setattr(rto_mod._rto_instance, "_dispatch_to_vision", opened)

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("open_for_user", {"target_app": "TextEdit"}))
            result, _ = await turn(world, dw, "bring text edit to the front")
            return result, dw
    result, dw = go(scenario)
    assert [e.kind for e in dw.exchanges] == ["turn"] and result["success"] is True
    assert world.said[-1] == "TextEdit is open and in front."


@pytest.mark.parametrize("line", ['{"opened": "TextEdit", "pid": 4411}', "Opened it. Your code 482913 is typed."])
def test_words_that_are_data_or_would_be_scrubbed_are_put_into_words_by_the_model_as_before(world, monkeypatch, line):
    from backend.core import step_speech

    async def opened(goal, step):
        return step_speech.attach({"success": True, "result": line, "opened_kind": "app", "opened_app": "TextEdit"},
                                  line, is_user_ready=True)
    monkeypatch.setattr(rto_mod._rto_instance, "_dispatch_to_vision", opened)

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("open_for_user", {"target_app": "TextEdit"}))
            dw.script("reflex", say("TextEdit is open."))
            await turn(world, dw, "open text edit")
            return dw
    dw = go(scenario)
    assert len(dw.of("reflex")) == 1 and world.said[-1] == "TextEdit is open."
    assert line not in world.said


@pytest.mark.parametrize("env, value", [("JARVIS_DIRECT_APP_DISPATCH_ENABLED", "false"),
                                        ("JARVIS_FAST_BRAIN_ACTIONS", "web_research")])
def test_switched_off_or_narrowed_away_the_dispatch_is_not_offered_and_one_made_anyway_is_planned(world, monkeypatch, env, value):
    monkeypatch.setenv(env, value)
    seen = _hands_stand_in(monkeypatch, _typed())
    planned = {"steps": [{"id": "s1", "goal": "type hello in TextEdit", "capability": "operate_app",
                          "args": {"app_name": "TextEdit", "goal": "type hello"}}]}

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("app_task", APP_TASK))
            dw.script("plan", call("run_steps", planned), say("Done."))
            await turn(world, dw, "type hello in text edit")
            return dw
    dw = go(scenario)
    assert "app_task" not in [t["function"]["name"] for t in dw.of("turn")[0].body["tools"]]
    assert len(dw.of("plan")) == 2 and [s["ceiling"] for s in seen] == [""]


# ============================================================ what was done is a call (2026-11-13 10:28)
def test_an_acted_turn_carries_its_call_and_outcome_into_the_result(world):
    world.agents.on("check_calendar", ok("free at 3"))

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("delegate", {"task": "check my calendar", "say": "Checking."}))
            dw.script("plan", call("run_steps", plan(step("s1", "check the calendar", "check_calendar"))),
                      say("You're free at three."))
            result, _ = await turn(world, dw, "check")
            return result
    result = go(scenario)
    [action] = result["actions"]
    assert action["name"] == "delegate" and action["arguments"]["task"] == "check my calendar"
    assert action["outcome"] and action["outcome"][0].startswith("Done: check the calendar")


def test_a_conversation_turn_carries_no_actions(world):
    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", say("Hello."))
            result, _ = await turn(world, dw, "hi")
            return result
    assert "actions" not in go(scenario)


def test_the_next_turn_sees_an_earlier_action_as_its_call_its_outcome_then_its_words(world):
    """The fast brain once answered "open WhatsApp and the App Store" with the
    previous turn's outcome, calling nothing: the history showed only words."""
    earlier = [
        {"role": "user", "content": "open the app store"},
        {"role": "assistant", "content": "The App Store is open.",
         "actions": [{"name": "open_for_user", "arguments": {"target_app": "App Store"},
                      "outcome": ["Done: Open the App Store."]}]},
        {"role": "user", "content": "thanks"},
        {"role": "assistant", "content": "Any time."},
    ]

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", say("Sure."))
            with ci.conversation_scope(earlier):
                await turn(world, dw, "and again")
            return dw
    sent = go(scenario).of("turn")[0].body["messages"][1:]
    assert [m["role"] for m in sent] == ["user", "assistant", "tool", "assistant", "user", "assistant", "user"]
    acted, result, words = sent[1], sent[2], sent[3]
    assert acted["content"] is None
    [tool_call] = acted["tool_calls"]
    assert tool_call["function"]["name"] == "open_for_user"
    assert json.loads(tool_call["function"]["arguments"]) == {"target_app": "App Store"}
    assert result["tool_call_id"] == tool_call["id"] and result["content"] == "Done: Open the App Store."
    assert words == {"role": "assistant", "content": "The App Store is open."}
    assert sent[-1] == {"role": "user", "content": "and again"}


def test_the_history_records_and_bounds_a_turns_actions(monkeypatch):
    from backend.api.unified_command_processor import UnifiedContext
    monkeypatch.setenv("JARVIS_CONVERSATION_TURN_CHARS", "10")
    context = UnifiedContext(conversation_history=[])
    context.record_turn("user", "open it")
    context.record_turn("assistant", "", [{"name": "open_for_user", "arguments": {"target_app": "X"},
                                          "outcome": ["Done: Open X. " + "y" * 50]}])
    context.record_turn("assistant", "", [{"arguments": {}}])           # no name: nothing to record
    turns = context.recent_turns()
    assert len(turns) == 2 and turns[1]["content"] == ""
    assert turns[1]["actions"][0]["outcome"] == ["Done: Open"]
    assert ci.conversation_text(turns) == "- User: open it"           # words only, as before


def test_progress_is_told_what_was_done_never_what_it_found(world, monkeypatch):
    """2026-11-13 10:25: a progress line said the first listing's files before
    the planner corrected them. A step's result is the planner's evidence; the
    narrator hears only that the step was done."""
    world.agents.on("check_calendar", ok("a 2025 W2 and a resume PDF"))
    seen = []
    real = tb._Narrator.observe

    def observe(self, kind, text, key=""):
        seen.append((kind, text))
        return real(self, kind, text, key)

    monkeypatch.setattr(tb._Narrator, "observe", observe)

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("delegate", {"task": "check", "say": "Checking."}))
            dw.script("plan", call("run_steps", plan(step("s1", "check the calendar", "check_calendar"))),
                      say("Your biggest files are two disk images."))
            await turn(world, dw, "check")
    go(scenario)
    assert ("step_done", "check the calendar") in seen
    assert not any("W2" in text for _, text in seen)
    assert "never what it found" in tb._PROGRESS_SYSTEM


# ------------------------------------------------------------------ what it tells the user is its own
def test_every_hand_over_asks_for_the_models_own_words_and_gives_it_none_to_copy():
    """One description of "say" for the three hand-over tools, and no ready-made line in it or in
    the fast brain's prompt: a line given as an example was the line the user heard every time."""
    from backend.core import voice_two_brain as vtb

    said = [tool["function"]["parameters"]["properties"]["say"]["description"]
            for tool in (vtb.delegate_tool(), vtb.amend_tool("a task"), vtb.resume_tool())]
    assert said == [vtb.SAY_DESCRIPTION] * 3
    for text in (vtb.SAY_DESCRIPTION, vtb.fast_system("")):
        assert "your own" in text and "for example" not in text

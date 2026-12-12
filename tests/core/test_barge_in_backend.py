"""Barge-in stops the BACKEND, not just the page's playback.

The page reports the commands it silenced (POST /audio/barge-in ->
backend.core.command_cancel); the command's model stream is closed where it
waits, no further sentence is voiced, agent steps stop at their next safe
point (one already carrying out a side effect finishes and is reported), and
the conversation records the reply as far as it was heard.

Provider streams and agents are test doubles: no model, no network.
"""
from __future__ import annotations

import asyncio
import types

import pytest

from backend.core import command_cancel as cc
from backend.core import command_identity as ci
from backend.core.speech_segments import voice_while_writing


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    from backend.core import operator_presence
    from backend.core.supervisor import unified_voice_orchestrator as uvo
    monkeypatch.setattr(uvo, "_voice_muted", lambda: False)
    # Lines go to the test's client sinks; never to this machine's speakers.
    monkeypatch.setattr(operator_presence, "speech_gate", lambda **_k: "tests never speak aloud")
    uvo._global_speech_fingerprints.clear()
    cc.reset_cancellation_registry()
    yield
    cc.reset_cancellation_registry()


class Stream:
    """A model stream: sentences with a wait before each; records whether it
    was closed (its HTTP connection released) and when."""

    def __init__(self, *pieces, wait=0.0, first_wait=0.0):
        self.pieces, self.wait, self.first_wait = pieces, wait, first_wait
        self.started = False
        self.closed = False
        self.served = 0

    async def gen(self):
        self.started = True
        try:
            for i, piece in enumerate(self.pieces):
                await asyncio.sleep(self.first_wait if i == 0 else self.wait)
                self.served += 1
                yield piece
        finally:
            self.closed = True


def sink_into(said, name="page"):
    async def deliver(text, source):
        said.append((name, text))
        return True
    return deliver


# --------------------------------------------------- the reply being written
def test_a_stop_closes_the_model_stream_and_says_nothing_more():
    stream = Stream("You have three meetings tomorrow. ", "The first is on Teams. ",
                    "The second is on Meet.", wait=0.2)
    said = []

    async def go():
        with ci.voice_scope(sink_into(said)), ci.voiced_scope(), cc.cancel_scope("r1") as token:
            writing = asyncio.ensure_future(voice_while_writing(stream.gen(), source="command_reply"))
            while not said:
                await asyncio.sleep(0.01)
            token.cancel("barge_in")
            with pytest.raises(cc.CommandInterrupted):
                await writing
            closed_on_return = stream.closed          # not left for the garbage collector
            return closed_on_return, ci.voiced_text()

    closed, voiced = asyncio.run(go())
    assert closed
    assert [t for _, t in said] == ["You have three meetings tomorrow."]
    assert voiced == "You have three meetings tomorrow."
    assert stream.served < len(stream.pieces)


def test_a_stop_before_the_first_word_reads_nothing_and_closes_the_stream():
    stream = Stream("Hello there, Derek.", first_wait=5.0)
    said = []

    async def go():
        with ci.voice_scope(sink_into(said)), ci.voiced_scope(), cc.cancel_scope("r2") as token:
            writing = asyncio.ensure_future(voice_while_writing(stream.gen(), source="command_reply"))
            await asyncio.sleep(0.05)                 # waiting for the model's first words
            token.cancel("barge_in")
            with pytest.raises(cc.CommandInterrupted):
                await writing
    asyncio.run(go())
    assert said == [] and stream.started and stream.closed and stream.served == 0


def test_a_command_stopped_before_its_reply_starts_never_opens_the_stream():
    stream = Stream("Hello there, Derek.")

    async def go():
        cc.cancel_command("r3", "barge_in")             # arrives before the command
        with ci.voice_scope(sink_into([])), ci.voiced_scope(), cc.cancel_scope("r3"):
            with pytest.raises(cc.CommandInterrupted):
                await voice_while_writing(stream.gen(), source="command_reply")
    asyncio.run(go())
    assert not stream.started


def test_without_a_client_voice_a_stop_still_closes_the_stream():
    stream = Stream("One sentence here. ", "Two sentences here.", wait=0.2)

    async def go():
        with ci.voiced_scope(), cc.cancel_scope("r4") as token:
            writing = asyncio.ensure_future(voice_while_writing(stream.gen(), source="x"))
            await asyncio.sleep(0.05)
            token.cancel()
            with pytest.raises(cc.CommandInterrupted):
                await writing
    asyncio.run(go())
    assert stream.closed


def test_a_reply_written_to_the_end_closes_its_stream_too():
    stream = Stream("Done in one sentence.")

    async def go():
        with ci.voice_scope(sink_into([])), ci.voiced_scope(), cc.cancel_scope("r5"):
            return await voice_while_writing(stream.gen(), source="command_reply")
    assert asyncio.run(go()) == "Done in one sentence." and stream.closed


def test_a_failing_voice_closes_the_stream(monkeypatch):
    from backend.core.supervisor import unified_voice_orchestrator as uvo
    stream = Stream("First sentence here. ", "Second sentence here.", wait=0.05)

    async def broken(*_a, **_k):
        raise RuntimeError("socket gone")

    monkeypatch.setattr(uvo, "safe_say", broken)

    async def go():
        with ci.voice_scope(sink_into([])), ci.voiced_scope():
            await voice_while_writing(stream.gen(), source="command_reply")
    with pytest.raises(RuntimeError, match="socket gone"):
        asyncio.run(go())
    assert stream.closed


# ----------------------------------------------- the provider's connection
def test_the_router_closes_the_model_clients_stream_when_its_reader_stops():
    from backend.core import prime_router as pr
    inner = Stream("a", "b", "c")
    client = types.SimpleNamespace(_status=types.SimpleNamespace(name="AVAILABLE"),
                                   is_available=True, generate_stream=lambda **_kw: inner.gen())
    router = pr.PrimeRouter.__new__(pr.PrimeRouter)
    router._initialized = True
    router._prime_client = client

    async def go():
        stream = router.generate_stream(prompt="hi", deadline=None)
        assert await stream.__anext__() == "a"
        await stream.aclose()
        return inner.closed
    assert asyncio.run(go()) is True


def _prime_client_over(response_events, wait=0.0):
    """A PrimeClient whose aiohttp-shaped session serves *response_events*,
    recording when the response context is exited (connection released)."""
    import json
    from contextlib import asynccontextmanager
    from backend.core.prime_client import PrimeClient

    state = {"released": False}

    class _Resp:
        status = 200
        headers = {}

        def __init__(self):
            async def lines():
                for event in response_events:
                    await asyncio.sleep(wait)
                    yield f"data: {json.dumps(event)}\n".encode()
                yield b"data: [DONE]\n"
            self.content = lines()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            state["released"] = True
            return False

    class _Session:
        def post(self, url, json=None, headers=None):
            return _Resp()

    class _Pool:
        @asynccontextmanager
        async def get_session(self):
            yield _Session()

    class _Circuit:
        async def can_execute(self):
            return True

        async def record_success(self):
            pass

        async def record_failure(self):
            pass

    client = PrimeClient.__new__(PrimeClient)
    client._initialized = True
    client._lifecycle = None
    client._circuit = _Circuit()
    client._pool = _Pool()
    client._config = types.SimpleNamespace(base_url="http://127.0.0.1:1/v1")
    client._build_payload = lambda request: {}
    return client, state


def test_the_http_response_is_released_when_the_reader_stops_early():
    events = [{"choices": [{"delta": {"content": "Three meetings. "}}]},
              {"choices": [{"delta": {"content": "The first is on Teams."}}]}]
    client, state = _prime_client_over(events)

    async def go():
        stream = client.generate_stream(prompt="hi")
        assert await stream.__anext__() == "Three meetings. "
        await stream.aclose()
        return state["released"]
    assert asyncio.run(go()) is True


def test_a_stop_mid_read_releases_the_http_response():
    events = [{"choices": [{"delta": {"content": "Three meetings tomorrow. "}}]},
              {"choices": [{"delta": {"content": "The first is on Teams."}}]}]
    client, state = _prime_client_over(events, wait=0.3)
    said = []

    async def go():
        with ci.voice_scope(sink_into(said)), ci.voiced_scope(), cc.cancel_scope("r6") as token:
            writing = asyncio.ensure_future(
                voice_while_writing(client.generate_stream(prompt="hi"), source="command_reply"))
            await asyncio.sleep(0.05)               # inside the response read
            token.cancel()
            with pytest.raises(cc.CommandInterrupted):
                await writing
            return state["released"]
    assert asyncio.run(go()) is True and said == []


# ---------------------------------------------------- the command as a whole
def _processor(monkeypatch, pipeline):
    from backend.api import unified_command_processor as ucp
    proc = ucp.UnifiedCommandProcessor.__new__(ucp.UnifiedCommandProcessor)
    proc._dedup_cache, proc._dedup_inflight = {}, {}
    proc._dedup_ttl, proc._dedup_max = 60.0, 10
    proc.context = ucp.UnifiedContext(conversation_history=[])
    monkeypatch.setattr(proc, "_execute_command_pipeline", pipeline)
    return proc


def _turns(proc):
    return [(t["role"], t["content"]) for t in proc.context.conversation_history]


def test_a_command_stopped_before_it_arrives_never_runs(monkeypatch):
    ran = []

    async def pipeline(text, **_kw):
        ran.append(text)
        return {"success": True, "response": "did it"}

    proc = _processor(monkeypatch, pipeline)
    assert cc.cancel_command("cmd-early", "barge_in") is cc.CancelOutcome.PENDING
    result = asyncio.run(proc.process_command("send the email", request_id="cmd-early"))
    assert ran == [] and result["interrupted"] and result["spoken"] and result["response"] == ""
    assert _turns(proc) == [("user", "send the email")]


def test_a_stop_after_the_command_finished_changes_nothing(monkeypatch):
    async def pipeline(text, **_kw):
        return {"success": True, "response": "You have two meetings."}

    proc = _processor(monkeypatch, pipeline)
    result = asyncio.run(proc.process_command("meetings?", request_id="cmd-done"))
    assert cc.cancel_command("cmd-done") is cc.CancelOutcome.FINISHED
    assert result["success"] and not result.get("interrupted")
    assert _turns(proc)[-1] == ("assistant", "You have two meetings.")


def test_the_interrupted_turn_is_recorded_as_far_as_it_was_heard(monkeypatch):
    stream = Stream("You have three meetings tomorrow. ", "The first is on Teams.", wait=0.3)
    said = []

    async def pipeline(text, **_kw):
        reply = await voice_while_writing(stream.gen(), source="command_reply")
        return {"success": True, "response": reply}

    proc = _processor(monkeypatch, pipeline)

    async def go():
        with ci.voice_scope(sink_into(said)):
            running = asyncio.ensure_future(proc.process_command("meetings?", request_id="cmd-talk"))
            while not said:
                await asyncio.sleep(0.01)
            outcomes = [cc.cancel_command("cmd-talk", "barge_in"), cc.cancel_command("cmd-talk")]
            return outcomes, await running

    outcomes, result = asyncio.run(go())
    assert outcomes == [cc.CancelOutcome.STOPPING, cc.CancelOutcome.ALREADY]   # duplicate cancel
    assert result["interrupted"] and result["spoken"]
    assert result["response"] == "You have three meetings tomorrow."
    assert _turns(proc) == [("user", "meetings?"), ("assistant", "You have three meetings tomorrow.")]
    assert stream.closed


def test_a_new_command_racing_the_stop_is_not_touched(monkeypatch):
    async def pipeline(text, **_kw):
        await asyncio.sleep(0.2)
        cc.checkpoint()
        return {"success": True, "response": f"did {text}"}

    proc = _processor(monkeypatch, pipeline)

    async def go():
        old = asyncio.ensure_future(proc.process_command("old", request_id="cmd-old"))
        await asyncio.sleep(0.01)
        # the interrupting utterance arrives as the stop does
        new = asyncio.ensure_future(proc.process_command("new", request_id="cmd-new"))
        cc.cancel_command("cmd-old", "barge_in")
        return await old, await new

    old, new = asyncio.run(go())
    assert old["interrupted"] and new == {"success": True, "response": "did new"}


def test_one_clients_stop_leaves_another_clients_reply_alone(monkeypatch):
    said = []
    streams = {"cmd-a": Stream("Alpha sentence one here. ", "Alpha sentence two here.", wait=0.15),
               "cmd-b": Stream("Bravo sentence one here. ", "Bravo sentence two here.", wait=0.15)}

    async def pipeline(text, **_kw):
        reply = await voice_while_writing(streams[text].gen(), source="command_reply")
        return {"success": True, "response": reply}

    proc = _processor(monkeypatch, pipeline)

    async def run(request_id, name):
        with ci.voice_scope(sink_into(said, name)):
            return await proc.process_command(request_id, request_id=request_id)

    async def go():
        a = asyncio.ensure_future(run("cmd-a", "page_a"))
        b = asyncio.ensure_future(run("cmd-b", "page_b"))
        while not any(n == "page_a" for n, _ in said):
            await asyncio.sleep(0.01)
        cc.cancel_command("cmd-a", "barge_in")
        return await a, await b

    a, b = asyncio.run(go())
    assert a["interrupted"] and not b.get("interrupted")
    assert [t for n, t in said if n == "page_b"] == ["Bravo sentence one here.", "Bravo sentence two here."]
    assert [t for n, t in said if n == "page_a"] == ["Alpha sentence one here."]


def test_a_resend_that_joined_an_interrupted_command_gets_the_interruption(monkeypatch):
    async def pipeline(text, **_kw):
        await asyncio.sleep(0.2)
        cc.checkpoint()
        return {"success": True, "response": "never"}

    proc = _processor(monkeypatch, pipeline)

    async def go():
        first = asyncio.ensure_future(proc.process_command("x", request_id="cmd-j"))
        await asyncio.sleep(0.01)
        resend = asyncio.ensure_future(proc.process_command("x", request_id="cmd-j"))
        await asyncio.sleep(0.01)
        cc.cancel_command("cmd-j")
        return await first, await resend

    first, resend = asyncio.run(go())
    assert first["interrupted"] and resend["interrupted"] and resend["deduplicated"]


def test_a_shutdown_cancel_still_propagates_as_cancelled_error(monkeypatch):
    async def pipeline(text, **_kw):
        await asyncio.sleep(10)

    proc = _processor(monkeypatch, pipeline)

    async def go():
        running = asyncio.ensure_future(proc.process_command("x", request_id="cmd-shut"))
        await asyncio.sleep(0.02)
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
        return cc.cancel_command("cmd-shut")
    assert asyncio.run(go()) is cc.CancelOutcome.FINISHED     # the scope ended with the task
    assert proc._dedup_inflight == {}


def test_a_stop_while_the_voice_is_checked_runs_no_action(monkeypatch):
    """The gate's verification is raced with the command: the action after it
    never runs, and the command ends as interrupted."""
    from backend.core import voice_gate as vg
    acted = []

    class SlowIdentity:
        def enrolled_speaker(self):
            return "Derek"

        async def identify(self, audio, *, sample=""):
            await asyncio.sleep(5)

    monkeypatch.setenv("JARVIS_VOICE_GATE_MODE", "enforce")
    gate = vg.VoiceGate(SlowIdentity())

    async def pipeline(text, **_kw):
        decision = await gate.admit(vg.Requirement(vg.Assurance.LIVE_SPEAKER, "send_email"))
        if decision.proceed:
            acted.append(text)
        return {"success": True, "response": "sent"}

    proc = _processor(monkeypatch, pipeline)
    spoken = ci.Utterance(client="page", audio=b"RIFF" + b"\x00" * 200, spoken=True)

    async def go():
        with ci.utterance_scope(spoken):
            running = asyncio.ensure_future(proc.process_command("send it", request_id="cmd-v"))
            await asyncio.sleep(0.05)
            cc.cancel_command("cmd-v", "barge_in")
            return await asyncio.wait_for(running, timeout=2)
    result = asyncio.run(go())
    assert result["interrupted"] and acted == []


# ----------------------------------------------------- agent work in flight
def _rto_with_two_steps(monkeypatch, sent, started_second, *, step_wait=0.3, begun=None):
    from backend.core import runtime_task_orchestrator as rto_mod

    rto = rto_mod.RuntimeTaskOrchestrator()
    steps = [{"goal": "send the email to Bob"},
             {"goal": "file it under Sent", "dependencies": [0]}]

    async def decompose(query, ctx):
        return steps, "two steps"

    async def resolve(step, ctx):
        return rto_mod.StepResolution(step_goal=step["goal"],
                                      resolution=rto_mod.TaskResolution.EXISTING_AGENT,
                                      agent_name="google_workspace_agent",
                                      capability_used="send_email", synthesized=False)

    async def dispatch(agent, goal, step):
        if goal.startswith("send"):
            if begun is not None:
                begun.append(goal)                 # the side effect has started
            await asyncio.sleep(step_wait)         # the side effect in flight
            sent.append(goal)
            return {"success": True, "result": "sent"}
        started_second.append(goal)
        return {"success": True, "result": "filed"}

    async def no_phrase(*_a, **_k):
        raise AssertionError("a stopped task is not phrased by the model")

    monkeypatch.setattr(rto, "_decompose", decompose)
    monkeypatch.setattr(rto, "_resolve_step", resolve)
    monkeypatch.setattr(rto, "_dispatch_to_agent", dispatch)
    monkeypatch.setattr(rto, "_phrase_for_user", no_phrase)
    spoke = []
    monkeypatch.setattr(rto, "_speak_completion", lambda result: spoke.append(result) or asyncio.sleep(0))
    return rto, spoke


def test_a_stop_during_a_tool_call_lets_it_finish_and_starts_nothing_after(monkeypatch):
    sent, second, begun = [], [], []
    rto, spoke = _rto_with_two_steps(monkeypatch, sent, second, begun=begun)

    async def go():
        with cc.cancel_scope("cmd-tool") as token:
            running = asyncio.ensure_future(rto.execute("email Bob and file it"))
            loop = asyncio.get_running_loop()
            end = loop.time() + 10
            while not begun and loop.time() < end:  # the send is in flight -- seen, not assumed
                await asyncio.sleep(0.005)
            token.cancel("barge_in")
            return await running

    result = asyncio.run(go())
    assert sent == ["send the email to Bob"]        # never aborted half-way
    assert second == []                             # the next step never started
    assert result.interrupted and not result.success and spoke == []
    assert any("Already done before you interrupted: send the email to Bob" in n for n in result.notes)
    assert any("Not started: file it under Sent" in n for n in result.notes)

    from backend.api.unified_command_processor import UnifiedCommandProcessor
    reply = UnifiedCommandProcessor._runtime_task_response(result)
    assert reply["interrupted"] and any("send the email to Bob" in f for f in reply["facts"])


def test_a_task_stopped_before_it_plans_does_nothing(monkeypatch):
    sent, second = [], []
    rto, _ = _rto_with_two_steps(monkeypatch, sent, second)

    async def go():
        cc.cancel_command("cmd-plan")
        with cc.cancel_scope("cmd-plan"):
            with pytest.raises(cc.CommandInterrupted):
                await rto.execute("email Bob")
    asyncio.run(go())
    assert sent == [] and second == []


def test_the_sequential_fallback_stops_between_steps(monkeypatch):
    from backend.core import runtime_task_orchestrator as rto_mod
    sent, second = [], []
    rto, _ = _rto_with_two_steps(monkeypatch, sent, second, step_wait=0.1)
    resolutions = [rto_mod.StepResolution("send the email to Bob", rto_mod.TaskResolution.EXISTING_AGENT,
                                          "google_workspace_agent", "send_email", False),
                   rto_mod.StepResolution("file it under Sent", rto_mod.TaskResolution.EXISTING_AGENT,
                                          "google_workspace_agent", "send_email", False)]
    plan = [{"goal": "send the email to Bob"}, {"goal": "file it under Sent"}]

    async def go():
        with cc.cancel_scope("cmd-seq") as token:
            running = asyncio.ensure_future(rto._execute_single(resolutions[0], plan[0], {}))
            await asyncio.sleep(0.02)
            token.cancel()
            first = await running
            # the fallback loop: the next step is reported, not run
            import backend.core.dag_execution_engine as dag
            monkeypatch.setattr(dag.DAGPlanner, "build", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no dag")))
            return first, await rto._execute_steps(resolutions[1:], plan[1:], {})
    first, rest = asyncio.run(go())
    assert first.error is None and sent == ["send the email to Bob"]
    assert second == [] and rest[0].error == rto_mod._NOT_STARTED

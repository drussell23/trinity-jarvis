"""Where the seconds of a spoken turn go, and what a late turn waits on.

2026-11-11, 13:43: the first action of "what kind of GPU do I have" was
planned ~29 s after the words arrived and nothing said where those seconds
went. The loop was not frozen (availability ~85%): the turn was parked on an
await. core.turn_trace measures each turn and, when a milestone is late,
captures the await the turn is parked on.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Any, Dict, List

import pytest

from backend.core import turn_trace as tt


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    for name in [n for n in os.environ if n.startswith(("JARVIS_TURN_TRACE", "JARVIS_TURN_WATCHDOG"))]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JARVIS_TURN_TRACE_PATH", str(tmp_path / "turn-traces.jsonl"))
    monkeypatch.setenv("JARVIS_TURN_TRACE_LINGER_S", "0.5")
    tt.reset_for_tests()
    yield tmp_path / "turn-traces.jsonl"
    tt.reset_for_tests()


def records(path) -> List[Dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


async def written(path, count: int = 1, limit: float = 5.0) -> List[Dict[str, Any]]:
    end = time.monotonic() + limit
    while len(records(path)) < count:
        assert time.monotonic() < end, "trace not written"
        await asyncio.sleep(0.02)
    return records(path)


# -- a turn and its stages -----------------------------------------------------------------------

async def test_stages_of_a_turn_are_recorded_with_their_times(_clean):
    async def child():
        with tt.span("in_a_task", kind="spawned"):           # a task copies the turn's context
            await asyncio.sleep(0.02)

    async with tt.turn("cmd-1", text="what time is it", speech_started=time.monotonic() - 2.0, speech_ms=1500,
                       words_at=time.monotonic()):
        async with tt.span("voice_gate", level="speaker") as stage:
            await asyncio.sleep(0.05)
            tt.annotate(stage, outcome="pass")
        await asyncio.ensure_future(child())
        tt.milestone("plan_ready")
        tt.milestone("plan_ready")                            # once
    (record,) = await written(_clean)
    assert record["turn_id"] == "cmd-1" and record["outcome"] == "answered" and record["text"] == "what time is it"
    names = [s["name"] for s in record["spans"]]
    assert names == ["voice_gate", "in_a_task"]
    gate = record["spans"][0]
    assert gate["ms"] >= 45 and gate["attrs"] == {"level": "speaker", "outcome": "pass"}
    assert set(record["milestones"]) == {"plan_ready", "done"}
    speech = record["speech"]
    assert speech["speech_ms"] == 1500 and 400 <= speech["end_of_speech_to_words_ms"] <= 700


async def test_outside_a_turn_a_stage_costs_nothing():
    async with tt.span("voice_gate") as stage:
        assert stage is None
    with tt.span("x"):
        pass
    assert tt.start("brain.fast") is None
    tt.finish(None)
    tt.milestone("first_sound")


async def test_a_failed_turn_says_so(_clean):
    with pytest.raises(RuntimeError):
        async with tt.turn("cmd-2", text="x"):
            raise RuntimeError("boom")
    (record,) = await written(_clean)
    assert record["outcome"] == "failed: RuntimeError"


async def test_a_stage_that_cannot_be_a_block_is_started_and_finished(_clean):
    async with tt.turn("cmd-3"):
        stage = tt.start("brain.deep", model="org/model")
        await asyncio.sleep(0.03)
        tt.annotate(stage, completion_tokens=12)
        tt.finish(stage)
    (record,) = await written(_clean)
    (brain,) = record["spans"]
    assert brain["name"] == "brain.deep" and brain["ms"] >= 25
    assert brain["attrs"] == {"model": "org/model", "completion_tokens": "12"}


# -- what JARVIS says ------------------------------------------------------------------------------

async def test_the_first_sound_is_when_the_daemon_started_playing_and_the_trace_waits_for_the_lines(_clean, monkeypatch):
    monkeypatch.setenv("JARVIS_TURN_TRACE_LINGER_S", "5")
    async with tt.turn("cmd-4"):
        tt.line_sent("cmd-4")
        tt.line_sent("cmd-4")
    await asyncio.sleep(0.1)
    assert records(_clean) == []                              # its lines are still playing
    tt.line_started("cmd-4#1")
    tt.line_finished("cmd-4#1", gaps=2, gap_ms=300, played_ms=2000, gap_queued_ms=250, gap_render_ms=50,
                     queue_wait_max_ms=180)
    tt.line_started("cmd-4#2")
    tt.line_finished("cmd-4#2", played_ms=1000, queue_wait_max_ms=40)
    (record,) = await written(_clean)
    assert "first_sound" in record["milestones"] and record["lines"] == {"sent": 2, "started": 2, "finished": 2}
    assert record["playback"] == {"gaps": 2, "gap_ms": 300.0, "played_ms": 3000.0, "gap_queued_ms": 250.0,
                                  "gap_render_ms": 50.0, "queue_wait_max_ms": 180.0}   # the longest wait, not a sum


async def test_lines_that_never_finish_do_not_hold_the_trace_forever(_clean):
    async with tt.turn("cmd-5"):
        tt.line_sent("cmd-5")
    (record,) = await written(_clean)                         # after the linger
    assert record["lines"]["finished"] == 0 and "first_sound" not in record["milestones"]


# -- the watchdog ------------------------------------------------------------------------------------

async def parked_on_the_network():
    await asyncio.sleep(1.2)                                  # stands in for a slow model call


async def test_a_late_milestone_captures_what_the_turn_is_parked_on(_clean, monkeypatch, caplog):
    monkeypatch.setenv("JARVIS_TURN_WATCHDOG", "plan_ready=0.3")
    monkeypatch.setenv("JARVIS_TURN_WATCHDOG_REPEAT_S", "0.5")
    with caplog.at_level("WARNING"):
        async with tt.turn("cmd-6"):
            tt.expect("plan_ready")
            stage = tt.start("brain.deep")
            await parked_on_the_network()
            tt.finish(stage)
            tt.milestone("plan_ready")
    (record,) = await written(_clean)
    assert 1 <= len(record["stalls"]) <= 3
    first = record["stalls"][0]
    assert first["late"] == ["plan_ready"] and 250 <= first["at_ms"] <= 900
    assert any("parked_on_the_network" in frame for frame in first["waiting_on"])
    assert first["open"] and first["open"][0].startswith("brain.deep (")
    assert "plan_ready late" in caplog.text and "parked_on_the_network" in caplog.text
    assert "watchdog dump" in tt.summary(record)


async def test_the_watchdog_is_bounded_and_a_reached_milestone_is_not_watched(_clean, monkeypatch):
    monkeypatch.setenv("JARVIS_TURN_WATCHDOG", "plan_ready=0.05")
    monkeypatch.setenv("JARVIS_TURN_WATCHDOG_REPEAT_S", "0.5")
    monkeypatch.setenv("JARVIS_TURN_WATCHDOG_MAX_DUMPS", "2")
    async with tt.turn("cmd-7"):
        tt.milestone("plan_ready")
        tt.expect("plan_ready")                               # already reached: nothing armed
        tt.expect("deep_first_token", within_s=0.6)
        await asyncio.sleep(2.0)
    (record,) = await written(_clean)
    assert [s["late"] for s in record["stalls"]] == [["deep_first_token"], ["deep_first_token"]]


def test_deadlines_are_configuration(monkeypatch):
    monkeypatch.setenv("JARVIS_TURN_WATCHDOG", "first_sound=2.5, plan_ready=8,bad=x, zero=0")
    assert tt.watch_deadlines() == {"first_sound": 2.5, "plan_ready": 8.0}


async def test_an_await_chain_is_followed_into_the_task_it_waits_for():
    async def inner():
        await asyncio.sleep(1)

    async def outer():
        await asyncio.ensure_future(inner())

    task = asyncio.ensure_future(outer())
    await asyncio.sleep(0.05)
    chain = tt.await_chain(task)
    task.cancel()
    assert any("outer" in c for c in chain) and any("inner" in c for c in chain)
    assert sum(1 for c in chain if c.startswith("[task")) == 2


# -- writing it -------------------------------------------------------------------------------------------

async def test_traces_are_a_ring_of_two_files(_clean, monkeypatch):
    monkeypatch.setenv("JARVIS_TURN_TRACE_MAX_BYTES", "10000")
    monkeypatch.setenv("JARVIS_TURN_TRACE_LINGER_S", "0")
    for n in range(40):
        async with tt.turn(f"cmd-r{n}", text="x" * 400):
            pass
    await asyncio.sleep(0.5)
    rotated = _clean.with_name(_clean.name + ".1")
    assert rotated.exists() and _clean.stat().st_size <= 10000 and rotated.stat().st_size <= 10000


def test_the_summary_names_first_sound_and_the_slowest_stages():
    record = {"turn_id": "cmd-s", "milestones": {"first_sound": 3200.0, "done": 9100.0},
              "speech": {"end_of_speech_to_words_ms": 600.0}, "stalls": [],
              "spans": [{"name": "voice_gate", "ms": 1100.0, "start_ms": 0}, {"name": "brain.fast", "ms": 400.0, "start_ms": 1}]}
    assert tt.summary(record) == ("cmd-s: end of speech->words 0.6s, first sound 3.2s, done 9.1s | "
                                  "voice_gate 1.1s | brain.fast 0.4s")


def test_switched_off_nothing_is_traced(monkeypatch):
    monkeypatch.setenv("JARVIS_TURN_TRACE_ENABLED", "false")

    async def go():
        async with tt.turn("cmd-off") as entry:
            assert entry is None

    asyncio.run(go())


# -- wired where it is measured ---------------------------------------------------------------------------

async def test_the_voice_loop_traces_a_turn_from_the_users_speech_to_jarviss_voice(_clean, monkeypatch):
    from backend.audio import mac_voice_loop as mvl
    monkeypatch.setenv("JARVIS_VOICE_WAKE_REQUIRED", "false")
    monkeypatch.setenv("JARVIS_TURN_TRACE_LINGER_S", "5")

    class Proc:
        async def process_command(self, text: str, request_id: str = "") -> Dict[str, Any]:
            async with tt.span("voice_gate"):
                await asyncio.sleep(0.02)
            return {"response": "It is nine."}

    spoken: List[str] = []

    async def speak(key: str, text: str) -> bool:
        spoken.append(key)
        return True

    loop = mvl.VoiceLoop(speak=speak, processor=Proc())
    await loop.handle("speech_start", {"utterance_id": "u1"})
    await asyncio.sleep(0.3)
    await loop.handle("turn_end", {"utterance_id": "u1", "text": "what time is it", "speech_ms": 200})
    for _ in range(50):
        if spoken:
            break
        await asyncio.sleep(0.02)
    (key,) = spoken
    await loop.handle("speech_started", {"request_id": key})
    await loop.handle("speech_finished", {"request_id": key, "played_ms": 900})
    (record,) = await written(_clean)
    # What ran before the trace opened is the turn's own (turn_trace.Prelude, L15), then the command's stage.
    assert record["turn_id"] == key.split("#")[0]
    assert [s["name"] for s in record["spans"]] == ["session_turn", "second_hearing", "voice_gate"]
    assert "first_sound" in record["milestones"] and record["lines"]["finished"] == 1
    assert 50 <= record["speech"]["end_of_speech_to_words_ms"] <= 400        # 0.3 s heard, 0.2 s spoken


async def test_a_voice_check_is_recorded_as_numbers_never_its_audio():
    """Every voice check's audio was stored (with its command) in the legacy
    sample store; it is now recorded as numbers only, and a check never
    reaches a voiceprint (tests/voice/test_voice_audio_not_kept.py)."""
    from backend.voice.speaker_verification_service import SpeakerVerificationService
    assert not hasattr(SpeakerVerificationService, "_store_voice_sample_async")
    assert hasattr(SpeakerVerificationService, "_record_sample_metrics")


def test_every_measured_stage_is_wired_where_it_happens():
    """The stages live in long coroutines; that each is measured is pinned
    in their source."""
    import inspect
    from backend.api.unified_command_processor import UnifiedCommandProcessor
    from backend.core import runtime_task_orchestrator as rto, voice_brain_lane, voice_gate
    from backend.voice import speaker_verification_service as svs

    assert 'turn_trace.start(f"brain.{brain}"' in inspect.getsource(voice_brain_lane.stream)
    assert 'turn_trace.span("voice_gate"' in inspect.getsource(voice_gate.VoiceGate.admit)
    assert 'turn_trace.span("speaker_embedding")' in inspect.getsource(svs)
    # A check is recorded as numbers; its sample is no longer stored (nor re-embedded to be).
    assert "self._record_sample_metrics(" in inspect.getsource(svs)
    pipeline = inspect.getsource(UnifiedCommandProcessor)
    for stage in ("spatial_route", "intent_classify", "two_brain_turn"):
        assert f'_turn_trace.span("{stage}")' in pipeline
    orchestrator = inspect.getsource(rto)
    assert 'turn_trace.span("task.plan")' in orchestrator and 'turn_trace.milestone("plan_ready")' in orchestrator
    assert 'turn_trace.milestone("first_action")' in orchestrator


# -- the first turn is warmed at boot (2026-11-12 01:29: 1.3 s of spatial routing
#    was its embedding model loading inside the turn) ----------------------------------------------

async def test_the_spatial_router_can_be_warmed_and_then_does_not_load_in_a_turn(monkeypatch):
    from backend.core.spatial import router

    loads = []

    class Gate:
        warmed = True                       # (what it learned is already read: this test is of the loading)

        def prepare(self):
            loads.append("prepare")
            return True

        def score(self, text):
            return None

    monkeypatch.setattr(router, "_gate", Gate())
    assert await router.warm() is True and loads == ["prepare"]

    class Broken:
        def prepare(self):
            raise RuntimeError("no model")

    monkeypatch.setattr(router, "_gate", Broken())
    assert await router.warm() is False                       # never raises


async def test_the_two_brains_warm_their_abilities_and_model_catalog_only_when_they_could_answer(monkeypatch):
    from backend.core import voice_brain_lane as lane
    from backend.core import voice_two_brain as vtb
    from types import SimpleNamespace

    done = []

    async def abilities():
        done.append("abilities")
        return "can: run_command"

    async def missing(provider, decision, models):
        done.append(("catalog", tuple(models)))
        return ""

    monkeypatch.setattr(vtb, "abilities", abilities)
    monkeypatch.setattr(lane, "missing_models", missing)
    monkeypatch.setattr(lane, "lane_decision", lambda: SimpleNamespace(allowed=True))
    monkeypatch.setattr(lane, "provider_for", lambda d: object())
    monkeypatch.setattr(lane, "brain_config", lambda role: SimpleNamespace(model=f"org/{role}"))
    monkeypatch.setattr(lane, "two_brain_enabled", lambda: True)
    await vtb.warm()
    assert done == ["abilities", ("catalog", ("org/voice_fast", "org/voice_deep"))]

    done.clear()
    monkeypatch.setattr(lane, "lane_decision", lambda: SimpleNamespace(allowed=False))
    await vtb.warm()
    assert done == ["abilities"]                                # no paid lane: no catalog call
    done.clear()
    monkeypatch.setattr(lane, "two_brain_enabled", lambda: False)
    await vtb.warm()
    assert done == []


async def test_the_voice_loop_warms_the_first_turn_when_it_is_installed(monkeypatch, caplog):
    from backend.audio import mac_voice_loop as mvl
    from backend.core.spatial import router
    from backend.core import voice_two_brain as vtb

    order = []

    async def spatial():
        order.append("spatial")
        return True

    async def brains():
        order.append("brains")

    monkeypatch.setattr(router, "warm", spatial)
    monkeypatch.setattr(vtb, "warm", brains)
    with caplog.at_level("INFO"):
        await mvl._warm_first_turn()
    assert order == ["spatial", "brains"] and "first turn warmed: spatial router" in caplog.text
    import inspect
    assert "loop._spawn(_warm_first_turn())" in inspect.getsource(mvl.install)


# -- the onset is when the user began -----------------------------------------------------------------

async def test_the_onset_the_daemon_reports_late_is_moved_back_by_its_own_delay(_clean, monkeypatch):
    from backend.audio import mac_voice_loop as mvl
    monkeypatch.setenv("JARVIS_VOICE_WAKE_REQUIRED", "false")

    class Proc:
        async def process_command(self, text: str, request_id: str = "") -> Dict[str, Any]:
            return {"response": "", "spoken": True}

    async def speak(_key, _text):
        return True

    loop = mvl.VoiceLoop(speak=speak, processor=Proc())
    await loop.handle("speech_start", {"utterance_id": "u2", "onset_delay_ms": 700, "preroll_ms": 300})
    await asyncio.sleep(0.2)
    await loop.handle("turn_end", {"utterance_id": "u2", "text": "hello", "speech_ms": 600})
    (record,) = await written(_clean)
    speech = record["speech"]
    assert speech["onset_delay_ms"] == 700 and speech["preroll_ms"] == 300
    assert 850 <= speech["since_speech_start_ms"] <= 1200                 # 0.7 s before the event + 0.2 s
    assert 250 <= speech["end_of_speech_to_words_ms"] <= 600


async def test_a_figure_that_does_not_add_up_is_reported_as_unmeasured(_clean):
    now = time.monotonic()
    async with tt.turn("cmd-neg", speech_started=now - 1.0, speech_ms=3000, words_at=now):
        pass
    (record,) = await written(_clean)
    assert "end_of_speech_to_words_ms" not in record["speech"]
    assert record["speech"]["end_of_speech_to_words_unmeasured"] == pytest.approx(-2000, abs=5)
    assert "end of speech" not in tt.summary(record)


def test_the_steps_before_the_first_brain_and_every_step_are_timed():
    import inspect
    from backend.core import runtime_task_orchestrator as rto, voice_two_brain as vtb
    source = inspect.getsource(vtb.VoiceTurn)
    assert 'turn_trace.span("lane_check")' in source and 'turn_trace.span("abilities")' in source
    executor = inspect.getsource(rto.RuntimeTaskOrchestrator._make_dag_node_executor)
    assert 'capability = resolution.capability_used or resolution.agent_name' in executor
    assert executor.count('turn_trace.span(f"step.{capability}"') == 2


async def test_the_daemons_own_measure_of_the_end_of_speech_is_the_figure(_clean):
    """The daemon says how long ago the speech stopped, on the audio's clock
    (turn_end ended_ago_ms): that IS the end-of-speech-to-words figure, never
    one inferred from two origins (2026-11-13: 8 of 14 traced turns came out
    negative, "unmeasured")."""
    now = time.monotonic()
    async with tt.turn("cmd-eos", speech_started=now - 1.0, speech_ms=3000, words_at=now,
                       speech_ended_ago_ms=412.6, voiced_ms=2300.0, endpoint_wait_ms=600.0,
                       finalize_ms=95.0):
        pass
    (record,) = await written(_clean)
    speech = record["speech"]
    assert speech["end_of_speech_to_words_ms"] == 412.6
    assert "end_of_speech_to_words_unmeasured" not in speech
    assert (speech["voiced_ms"], speech["endpoint_wait_ms"], speech["finalize_ms"]) == (2300.0, 600.0, 95.0)
    assert "end of speech->words 0.4s" in tt.summary(record)


async def test_the_voice_loop_carries_the_daemons_end_of_speech_fields(_clean, monkeypatch):
    from backend.audio import mac_voice_loop as mvl
    monkeypatch.setenv("JARVIS_VOICE_WAKE_REQUIRED", "false")

    class Proc:
        async def process_command(self, text: str, request_id: str = "") -> Dict[str, Any]:
            return {"response": "", "spoken": True}

    async def speak(_key, _text):
        return True

    loop = mvl.VoiceLoop(speak=speak, processor=Proc())
    await loop.handle("speech_start", {"utterance_id": "u9"})
    await loop.handle("turn_end", {"utterance_id": "u9", "text": "hello", "speech_ms": 900, "ended_ago_ms": 640.0,
                                   "voiced_ms": 400.0, "endpoint_wait_ms": 500.0, "finalize_ms": 140.0})
    (record,) = await written(_clean)
    assert record["speech"]["end_of_speech_to_words_ms"] == 640.0
    assert record["speech"]["endpoint_wait_ms"] == 500.0 and record["speech"]["finalize_ms"] == 140.0


async def test_the_voice_loop_carries_what_decided_the_end_of_the_turn(_clean, monkeypatch):
    """The daemon serves one controller, so what it has learned of the
    speaker's turn timing cannot be asked from outside: it comes with each
    turn (turn_end turn_probability / turn_timing) and is kept on the trace
    (2026-11-14: 17 of 42 turns waited out the whole maximum silence, and the
    traces could not say what Smart Turn had answered)."""
    from backend.audio import mac_voice_loop as mvl
    monkeypatch.setenv("JARVIS_VOICE_WAKE_REQUIRED", "false")

    class Proc:
        async def process_command(self, text: str, request_id: str = "") -> Dict[str, Any]:
            return {"response": "", "spoken": True}

    async def speak(_key, _text):
        return True

    loop = mvl.VoiceLoop(speak=speak, processor=Proc())
    await loop.handle("speech_start", {"utterance_id": "u1"})
    await loop.handle("turn_end", {"utterance_id": "u1", "text": "hello", "speech_ms": 900, "reason": "model",
                                   "turn_probability": 0.91234567,
                                   "turn_timing": {"early_end_bar": 0.62, "pause_bound_ms": 840.5, "finished": 7,
                                                   "note": "not a number", "bad": float("nan"), "flag": True}})
    # An older daemon: neither field. A null probability (Smart Turn not asked).
    await loop.handle("speech_start", {"utterance_id": "u2"})
    await loop.handle("turn_end", {"utterance_id": "u2", "text": "again", "speech_ms": 900, "reason": "max_length",
                                   "turn_probability": None})
    first, second = sorted(await written(_clean, 2), key=lambda r: r["text"], reverse=True)
    assert first["speech"]["end_probability"] == 0.9123
    assert first["speech"]["end_timing"] == {"early_end_bar": 0.62, "pause_bound_ms": 840.5, "finished": 7.0}
    assert "end_probability" not in second["speech"] and "end_timing" not in second["speech"]


def test_traces_are_written_in_the_order_their_turns_finish(tmp_path, monkeypatch):
    """Two turns finishing together: with a thread per write they landed in
    either order (2026-11-23, 4 runs in 6). One writer keeps the order."""
    from backend.core import turn_trace

    monkeypatch.setenv("JARVIS_TURN_TRACE_PATH", str(tmp_path / "turn-traces.jsonl"))
    monkeypatch.setenv("JARVIS_TURN_TRACE_LINGER_S", "0")
    turn_trace.reset_for_tests()
    seen = []
    real = turn_trace._keep

    def slow_first(path, record):
        if record.get("turn_id") == "t0":
            import time
            time.sleep(0.05)                      # the first write is the slow one
        seen.append(record.get("turn_id"))
        real(path, record)
    monkeypatch.setattr(turn_trace, "_keep", slow_first)

    async def go():
        for n in range(5):
            async with turn_trace.turn(f"t{n}", text=f"request {n}"):
                pass
        await asyncio.sleep(0.5)
    asyncio.run(go())
    written = [json.loads(line)["turn_id"] for line in (tmp_path / "turn-traces.jsonl").read_text().splitlines()]
    assert written == seen == [f"t{n}" for n in range(5)]
    turn_trace.reset_for_tests()


def test_the_first_line_and_who_spoke_are_moments_of_the_turn(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_TURN_TRACE_PATH", str(tmp_path / "t.jsonl"))
    tt.reset_for_tests()

    async def one():
        async with tt.turn("t-line") as entry:
            tt.milestone(tt.SPEAKER_KNOWN, turn_id="t-line", moment=entry.started - 0.2)
            tt.line_sent("t-line")
            first = entry.milestones[tt.FIRST_LINE]
            tt.line_sent("t-line")
            return dict(entry.milestones), first
    found, first = asyncio.run(one())
    assert found[tt.SPEAKER_KNOWN] == -200.0 and found[tt.FIRST_LINE] == first >= 0.0


def test_a_check_answered_before_the_turn_opened_keeps_its_own_moment(tmp_path, monkeypatch):
    """The real SpeakerCheck: begun while the user speaks, answered before or after the words arrive."""
    from backend.core import voice_gate

    monkeypatch.setenv("JARVIS_TURN_TRACE_PATH", str(tmp_path / "t.jsonl"))
    tt.reset_for_tests()

    async def one(answered_first: bool):
        go = asyncio.Event()
        flight = voice_gate._Flight(asyncio.ensure_future(go.wait()), None)
        check = voice_gate.SpeakerCheck(None, None, flight=flight)
        if answered_first:
            go.set()
            await asyncio.sleep(0.05)
        async with tt.turn("t-who", speaker=check) as entry:
            go.set()
            await asyncio.sleep(0.05)
            return entry.milestones[tt.SPEAKER_KNOWN]
    assert asyncio.run(one(True)) < 0.0 <= asyncio.run(one(False))

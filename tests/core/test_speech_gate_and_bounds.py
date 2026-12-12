"""The one speaker is acquired within a bound, names its holder, and every
step of a line is bounded by the line itself (2026-11-25 boot hang, PR 1).

10:52:16: the boot's tier narration waited on the global speech gate --
a bare ``asyncio.Lock`` -- behind a line whose ``afplay`` (``await
proc.wait()``, no timeout) never returned. Nothing said who held it.

No test here plays audio: a speech "child" is ``sleep`` (harmless), and the
policy is stood in where a test needs other bounds.
"""
from __future__ import annotations

import asyncio
import io
import time
import types

import pytest

from backend.core import policy_file
from backend.core.supervisor import unified_voice_orchestrator as uvo


POLICY = {"bound_floor_s": 0.2, "bound_margin": 1.0, "default_rate_wpm": 600.0, "gate_wait_max_s": 0.3}


@pytest.fixture
def policy(monkeypatch):
    real = policy_file.section

    def section(name):
        return dict(POLICY) if name == "speech" else real(name)
    monkeypatch.setattr(policy_file, "section", section)
    return POLICY


# ---------------------------------------------------------------- the policy and the bound
def test_the_speech_policy_is_read_from_the_policy_file_and_required(monkeypatch):
    found = uvo.speech_policy()
    assert set(found) == {"bound_floor_s", "bound_margin", "default_rate_wpm", "gate_wait_max_s"}
    assert all(v > 0 for v in found.values())
    monkeypatch.setattr(policy_file, "section", lambda name: {"bound_floor_s": 1.0})
    with pytest.raises(ValueError, match="speech.bound_margin"):
        uvo.speech_policy()
    monkeypatch.setattr(policy_file, "section", lambda name: {**POLICY, "gate_wait_max_s": True})
    with pytest.raises(ValueError, match="gate_wait_max_s"):
        uvo.speech_policy()


def test_a_lines_bound_is_its_own_length_at_its_rate_never_a_fixed_number(policy):
    ten_words = " ".join(["word"] * 10)
    assert uvo.speech_bound_s(text=ten_words) == pytest.approx(0.2 + 1.0 * 10 * 60 / 600)    # 1.2
    assert uvo.speech_bound_s(text=ten_words, rate_wpm=300) == pytest.approx(0.2 + 2.0)
    assert uvo.speech_bound_s(text=" ".join(["word"] * 20)) > uvo.speech_bound_s(text=ten_words)
    assert uvo.speech_bound_s(audio_s=3.0) == pytest.approx(3.2)                              # its audio, if known
    assert uvo.speech_bound_s(text="") == pytest.approx(0.2)                                  # the floor
    assert uvo.speech_bound_s(text=ten_words, rate_wpm=0) == uvo.speech_bound_s(text=ten_words)


# ---------------------------------------------------------------- the gate
def test_the_gate_records_its_holder_and_clears_it_on_release(policy):
    async def scenario():
        gate = uvo.SpeechGate()
        assert gate.holder is None and gate.describe() == "the speech gate is free"
        async with gate.held("tier change: Core systems are up"):
            held = gate.holder
            said = gate.describe()
        return gate, held, said
    gate, held, said = asyncio.run(scenario())
    assert held["label"] == "tier change: Core systems are up" and held["owner_task"]
    assert held["acquired_monotonic_ns"] > 0 and held["held_s"] >= 0
    assert "held by task" in said and "Core systems are up" in said
    assert gate.holder is None and not gate.locked()


def test_a_speaker_waits_within_the_bound_then_gives_up_naming_the_holder(policy):
    async def scenario():
        gate = uvo.SpeechGate()
        release = asyncio.Event()

        async def hold():
            async with gate.held("orchestrator startup: Loading intelligence layer."):
                await release.wait()                    # an afplay that never returns
        holder = asyncio.ensure_future(hold())
        await asyncio.sleep(0)
        began = time.monotonic()
        with pytest.raises(uvo.SpeechGateBusy) as busy:
            async with gate.held("tier change"):
                pass
        waited = time.monotonic() - began
        release.set()
        await holder
        return busy.value, waited, gate
    busy, waited, gate = asyncio.run(scenario())
    assert 0.25 <= waited < 1.5                                                  # the policy's bound
    assert "Loading intelligence layer" in str(busy) and "0.3s" in str(busy)
    assert not gate.locked() and gate.holder is None                             # nothing leaked


def test_the_gate_is_released_whatever_ends_the_line(policy):
    async def scenario():
        gate = uvo.SpeechGate()
        with pytest.raises(RuntimeError):
            async with gate.held("a line that fails"):
                raise RuntimeError("say failed")
        task = asyncio.ensure_future(_hold_forever(gate))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return gate
    gate = asyncio.run(scenario())
    assert not gate.locked() and gate.holder is None


async def _hold_forever(gate):
    async with gate.held("cancelled mid-line"):
        await asyncio.Event().wait()


def test_a_speaker_cancelled_while_it_waits_takes_nothing(policy):
    async def scenario():
        gate = uvo.SpeechGate()
        release = asyncio.Event()

        async def hold():
            async with gate:
                await release.wait()
        holder = asyncio.ensure_future(hold())
        await asyncio.sleep(0)
        waiter = asyncio.ensure_future(_hold_forever(gate))
        await asyncio.sleep(0.05)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        release.set()
        await holder
        return gate
    gate = asyncio.run(scenario())
    assert not gate.locked()


def test_a_grant_that_arrives_with_the_give_up_is_given_back(policy):
    """The race a bare wait_for(lock.acquire()) loses: the lock is granted
    in the very step the wait gives up -- it must not stay held by no one."""
    async def scenario():
        gate = uvo.SpeechGate()
        granted = asyncio.get_running_loop().create_future()
        await gate._lock.acquire()                       # granted already ...
        granted.set_result(True)                         # ... as the give-up arrives
        await gate._abandon(granted)
        return gate
    gate = asyncio.run(scenario())
    assert not gate.locked()


def test_two_speakers_say_one_after_the_other(policy):
    order = []

    async def scenario():
        gate = uvo.SpeechGate()

        async def say(name):
            async with gate.held(name):
                order.append(f"{name}+")
                await asyncio.sleep(0.05)
                order.append(f"{name}-")
        await asyncio.gather(say("a"), say("b"))
    asyncio.run(scenario())
    assert order in (["a+", "a-", "b+", "b-"], ["b+", "b-", "a+", "a-"])


def test_the_process_gate_is_one_speech_gate_and_reports_its_holder_in_stall_dumps():
    from backend.hud import stall_sampler
    gate = uvo.get_global_speech_gate()
    assert isinstance(gate, uvo.SpeechGate) and uvo.get_global_speech_gate() is gate
    assert any(line.startswith("speech gate: the speech gate is") for line in stall_sampler.holders_report())


def test_every_speaker_holds_the_one_gate_never_a_lock_of_its_own():
    import inspect
    from backend.agi_os import realtime_voice_communicator as rtvc
    source = inspect.getsource(rtvc.RealTimeVoiceCommunicator.__init__)
    assert "self._immediate_speech_lock = get_global_speech_gate()" in source
    assert "_immediate_speech_lock: asyncio.Lock = asyncio.Lock()" not in source
    from backend.voice import voice_unlock_integration as vui
    assert "get_global_speech_gate().held(" in inspect.getsource(vui)


# ---------------------------------------------------------------- the steps of a line
def test_run_bounded_hands_the_child_over_and_reaps_it_when_it_overruns():
    from backend.core.bounded_subprocess import run_bounded
    seen = []
    began = time.monotonic()
    done = run_bounded(["sleep", "30"], timeout=0.3, key="test:speech", breaker=False, on_start=seen.append)
    assert done is None and time.monotonic() - began < 5
    [proc] = seen
    assert proc.poll() is not None                                               # reaped, not left running


def test_a_failing_start_hook_never_unbounds_the_child():
    from backend.core.bounded_subprocess import run_bounded

    def broken(proc):
        raise RuntimeError("hook")
    assert run_bounded(["true"], timeout=5, key="test:hook", breaker=False, on_start=broken).returncode == 0


def _orchestrator():
    orch = object.__new__(uvo.UnifiedVoiceOrchestrator)
    orch._current_process = None
    orch.config = types.SimpleNamespace(rate=600, voice="Daniel")
    return orch


def test_a_step_of_a_line_is_bounded_by_the_line_and_its_child_reaped(policy):
    orch = _orchestrator()

    async def scenario():
        began = time.monotonic()
        held = []

        async def watch():
            while orch._current_process is None:
                await asyncio.sleep(0.01)
            held.append(orch._current_process)
        watcher = asyncio.ensure_future(watch())
        done = await orch._run_speech_step(["sleep", "30"], text="a few words", key="test:afplay")
        await watcher
        return done, time.monotonic() - began, held
    done, took, held = asyncio.run(scenario())
    assert done is None and took < 5
    assert held and held[0].poll() is not None and orch._current_process is None


def test_an_interrupted_line_ends_its_child(policy, monkeypatch):
    monkeypatch.setattr(uvo, "speech_bound_s", lambda **kw: 30.0)
    orch = _orchestrator()

    async def scenario():
        step = asyncio.ensure_future(orch._run_speech_step(["sleep", "30"], text="x", key="test:say"))
        while orch._current_process is None:
            await asyncio.sleep(0.01)
        child = orch._current_process
        assert orch.is_speaking()
        assert await orch._end_current_process() is True
        assert child.poll() is not None                      # ended now, not at the line's bound
        await step
        return child
    child = asyncio.run(scenario())
    assert child.poll() is not None and not orch.is_speaking()


def test_a_cancelled_line_reaps_its_child(policy, monkeypatch):
    monkeypatch.setattr(uvo, "speech_bound_s", lambda **kw: 30.0)
    orch = _orchestrator()

    async def scenario():
        step = asyncio.ensure_future(orch._run_speech_step(["sleep", "30"], text="x", key="test:say"))
        while orch._current_process is None:
            await asyncio.sleep(0.01)
        child = orch._current_process
        step.cancel()
        with pytest.raises(asyncio.CancelledError):
            await step
        assert child.poll() is not None                      # reaped as the line is cancelled
        return child
    child = asyncio.run(scenario())
    assert child.poll() is not None


def test_the_communicator_steps_are_bounded_the_same_way(policy):
    from backend.agi_os import realtime_voice_communicator as rtvc
    comm = object.__new__(rtvc.RealTimeVoiceCommunicator)
    comm._current_speech_process = None
    began = time.monotonic()
    done = asyncio.run(comm._speech_step(["sleep", "30"], text="a few words", rate=600, key="test:rtvc"))
    assert done is None and time.monotonic() - began < 5 and comm._current_speech_process is None


def test_a_queued_line_is_settled_whatever_ends_it():
    import inspect
    source = inspect.getsource(uvo.UnifiedVoiceOrchestrator._process_queue)
    body = source[source.index("await self._speak_message(message)"):]
    assert body.index("except SpeechGateBusy") < body.index("finally:") < body.index("completion_event.set()")


# ---------------------------------------------------------------- the TTS engine
def _wav(seconds: float) -> bytes:
    import numpy as np
    import soundfile as sf
    out = io.BytesIO()
    sf.write(out, np.zeros(int(16000 * seconds), dtype="float32"), 16000, format="WAV")
    return out.getvalue()


def test_playback_is_bounded_by_the_audios_own_duration(policy):
    from backend.voice.engines import unified_tts_engine as tts
    assert tts._audio_bound_s(_wav(2.0)) == pytest.approx(0.2 + 1.0 * 2.0, abs=0.01)
    assert tts._audio_bound_s(b"not audio") == pytest.approx(0.2)


def test_an_afplay_that_overruns_is_a_failure_never_a_hang(policy, monkeypatch):
    from backend.core import bounded_subprocess
    from backend.audio import playback_gate
    from backend.voice.engines import unified_tts_engine as tts
    asked = {}

    def run_bounded(cmd, *, timeout, key=None, breaker=True, **kw):
        asked.update(cmd=cmd[0], timeout=timeout, breaker=breaker)
        return None                                      # overran: reaped
    monkeypatch.setattr(bounded_subprocess, "run_bounded", run_bounded)
    import contextlib
    monkeypatch.setattr(playback_gate, "playback_gate_sync", lambda label: contextlib.nullcontext())
    with pytest.raises(TimeoutError, match="afplay did not finish"):
        tts.UnifiedTTSEngine._play_with_afplay(_wav(1.0))
    assert asked == {"cmd": "afplay", "timeout": pytest.approx(1.2, abs=0.01), "breaker": False}


def test_sounddevice_playback_is_stopped_at_its_bound(policy, monkeypatch):
    import threading
    import numpy as np
    from backend.voice.engines import unified_tts_engine as tts
    stopped = threading.Event()
    monkeypatch.setattr(tts.sd, "play", lambda data, rate: None)
    monkeypatch.setattr(tts.sd, "wait", lambda: stopped.wait(30))
    monkeypatch.setattr(tts.sd, "stop", stopped.set)
    began = time.monotonic()
    with pytest.raises(TimeoutError, match="sounddevice playback"):
        tts.UnifiedTTSEngine._play_with_sounddevice(np.zeros(1600, dtype="float32"), 16000)
    assert stopped.is_set() and time.monotonic() - began < 5


def test_synthesis_is_bounded_and_keeps_its_sigint_retry():
    import inspect
    from backend.voice.engines import unified_tts_engine as tts
    source = inspect.getsource(tts.MacOSTTSEngine.synthesize)
    assert 'run_bounded_async(cmd, timeout=_bound_s, key="tts:say", breaker=False)' in source
    assert "done.returncode == -2" in source and "create_subprocess_exec" not in source


def test_the_margin_multiplies_the_lines_own_length(monkeypatch):
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section",
                        lambda name: {**POLICY, "bound_margin": 3.0} if name == "speech" else real(name))
    assert uvo.speech_bound_s(audio_s=2.0) == pytest.approx(0.2 + 3.0 * 2.0)


def _quiet_safe_say(monkeypatch):
    from backend.core import operator_presence
    monkeypatch.setattr(operator_presence, "speech_gate", lambda urgent=False: "")

    async def resolve(voice):
        return "Daniel"
    monkeypatch.setattr(uvo, "_resolve_voice", resolve)


def test_safe_say_gives_up_a_line_when_the_speaker_stays_busy(policy, monkeypatch, caplog):
    _quiet_safe_say(monkeypatch)
    monkeypatch.setattr(uvo, "_global_speech_gate", uvo.SpeechGate())

    async def scenario():
        gate = uvo.get_global_speech_gate()
        release = asyncio.Event()

        async def hold():
            async with gate.held("a line that never ends"):
                await release.wait()
        holder = asyncio.ensure_future(hold())
        await asyncio.sleep(0)
        said = await uvo.safe_say("Core systems are up.", source="test", skip_dedup=True)
        release.set()
        await holder
        return said
    with caplog.at_level("WARNING"):
        assert asyncio.run(scenario()) is False
    assert "a line that never ends" in caplog.text


def test_safe_say_bounds_each_step_by_the_line(policy, monkeypatch):
    import subprocess
    from backend.core import bounded_subprocess
    _quiet_safe_say(monkeypatch)
    monkeypatch.setattr(uvo, "_global_speech_gate", uvo.SpeechGate())
    asked = []

    async def run_bounded_async(cmd, *, timeout, **kw):
        asked.append((cmd[0], timeout))
        return subprocess.CompletedProcess(cmd, 1, b"", b"no voice")      # stop before playback
    monkeypatch.setattr(bounded_subprocess, "run_bounded_async", run_bounded_async)
    text = "Core systems are up. Still starting the rest."
    asyncio.run(uvo.safe_say(text, source="test", skip_dedup=True))
    bound = uvo.speech_bound_s(text=text)
    assert asked and all(cmd == "say" and t == pytest.approx(bound) for cmd, t in asked)   # (a retry too)
    asked.clear()
    asyncio.run(uvo.safe_say(text, source="test", skip_dedup=True, timeout=4.5))
    assert asked and all(t == 4.5 for _, t in asked)                    # the caller's own bound stands

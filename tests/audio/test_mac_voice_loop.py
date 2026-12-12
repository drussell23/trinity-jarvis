"""The voice loop: daemon events → commands, Daniel's lines, word-precise
barge-in trimming, the contamination cut-off, the barge-in verdict."""
from __future__ import annotations

import asyncio
import types
import logging
import struct
from typing import Any, Dict, List, Optional, Tuple

import pytest

from backend.audio import mac_voice_loop as mvl
from backend.audio.echo_calibration import Cutoff
from backend.core import command_cancel as cc
from backend.core.command_identity import command_utterance, command_voice


@pytest.fixture(autouse=True)
def _no_paid_lane(monkeypatch: pytest.MonkeyPatch) -> None:
    """No paid lane in these tests (``paid_stand_ins.no_paid_lane``):
    ``install`` starts the first turn's warm-up in the background, and its
    two-brain step reads DoubleWord's model catalog when the lane allows it."""
    from tests.support.paid_stand_ins import no_paid_lane
    no_paid_lane(monkeypatch)


def pcm(n: int = 1600, v: float = 0.1) -> bytes:
    return struct.pack(f"<{n}f", *([v] * n))


class Proc:
    """Stands in for UnifiedCommandProcessor; records what each command saw."""

    def __init__(self, reply: str = "Done.", sentences: Tuple[str, ...] = (), hold: float = 0.0) -> None:
        self.reply, self.sentences, self.hold = reply, sentences, hold
        self.seen: List[Dict[str, Any]] = []

    async def process_command(self, text: str, request_id: str = "") -> Dict[str, Any]:
        utt = command_utterance.get()
        sink = command_voice.get()
        self.seen.append({"text": text, "id": request_id, "utt": utt})
        with cc.cancel_scope(request_id) as stop:
            try:
                for s in self.sentences:                 # voiced while written
                    await sink(s, "reply")
                    await asyncio.sleep(self.hold)
                    stop.checkpoint()
            except cc.CommandInterrupted:
                return {"interrupted": True, "response": cc.heard_text(request_id, " ".join(self.sentences)),
                        "spoken": True}
        if self.sentences:
            return {"response": " ".join(self.sentences), "spoken": True}
        return {"response": self.reply}


def loop_with(proc: Proc, *, cutoff: float = 0.1, basis: str = "default", matcher: Any = None) -> Tuple[mvl.VoiceLoop, List[Tuple[str, str]]]:
    said: List[Tuple[str, str]] = []

    async def speak(key: str, text: str) -> bool:
        said.append((key, text))
        return True

    return mvl.VoiceLoop(speak=speak, processor=proc, cutoff=lambda: Cutoff(cutoff, basis),
                         matcher=matcher), said


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    cc.reset_cancellation_registry()
    cc.reset_heard_ledger()
    # These tests are about what a turn does once it counts; whether it is
    # addressed is tests/audio/test_voice_wake_word.py's subject.
    monkeypatch.setenv("JARVIS_VOICE_WAKE_REQUIRED", "false")


async def settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0.01)


def test_a_turn_runs_as_a_spoken_command_and_its_reply_is_daniels() -> None:
    async def go() -> None:
        proc = Proc(reply="It is nine o'clock.")
        vl, said = loop_with(proc)
        await vl.handle("voice_sample", {"utterance_id": "u1", "sample_rate": 16000,
                                         "contamination": {"coherent_fraction": 0.0, "basis": "no_reference"}}, pcm())
        await vl.handle("turn_end", {"utterance_id": "u1", "text": "what time is it"})
        await settle()
        [seen] = proc.seen
        utt = seen["utt"]
        assert seen["text"] == "what time is it" and utt.spoken and utt.client == "jarvis-audiod"
        assert utt.audio[:4] == b"RIFF" and not utt.contaminated
        assert said == [(f"{seen['id']}#1", "It is nine o'clock.")]   # not spoken by the pipeline: said once here
        assert vl.turns[-1]["outcome"] == "answered"
    asyncio.run(go())


def test_a_contaminated_sample_travels_marked_against_the_calibrated_cutoff() -> None:
    async def go() -> None:
        proc = Proc()
        vl, _ = loop_with(proc, cutoff=0.07, basis="calibrated")
        await vl.handle("voice_sample", {"utterance_id": "u2", "sample_rate": 16000,
                                         "contamination": {"coherent_fraction": 0.31, "basis": "measured"}}, pcm())
        await vl.handle("turn_end", {"utterance_id": "u2", "text": "send it"})
        await settle()
        utt = proc.seen[0]["utt"]
        assert utt.contaminated and utt.contamination_cutoff == 0.07 and utt.contamination_basis == "calibrated"
        assert vl.turns[-1]["contaminated"] is True
    asyncio.run(go())


def test_a_turn_without_its_audio_says_why_and_still_runs(caplog: pytest.LogCaptureFixture) -> None:
    """The daemon could not produce the raw audio (the raw tap stopped): the
    command still runs, with no audio to score, and the record and the log
    name the reason instead of the turn arriving silently empty."""
    async def go() -> None:
        proc = Proc()
        vl, _ = loop_with(proc)
        with caplog.at_level(logging.WARNING, logger="JARVIS.MacVoiceLoop"):
            await vl.handle("voice_sample_missing", {"utterance_id": "m1", "reason": "raw_tap_behind",
                                                     "raw_behind_ms": 12.5, "lost_frames": 0})
            await vl.handle("turn_end", {"utterance_id": "m1", "text": "what time is it"})
            await settle()
        utt = proc.seen[0]["utt"]
        assert utt.audio is None and utt.spoken
        assert vl.turns[-1]["outcome"] == "answered" and vl.turns[-1]["audio_missing"] == "raw_tap_behind"
        assert any("no voice sample: raw_tap_behind" in r.getMessage() for r in caplog.records)
    asyncio.run(go())


def test_a_turn_reaches_the_command_with_the_recognisers_own_confidence() -> None:
    """The daemon's ``recognition`` (backend.voice.recognition) rides on the
    turn's utterance as the command sees it."""
    from tests.voice.test_recognition_evidence import PAYLOAD

    async def go() -> None:
        proc = Proc()
        vl, _ = loop_with(proc)
        await vl.handle("voice_sample_missing", {"utterance_id": "r1", "reason": "raw_tap_behind",
                                                 "raw_behind_ms": 1.0, "lost_frames": 0})
        await vl.handle("turn_end", {"utterance_id": "r1", "text": "what time is it", **PAYLOAD})
        await settle()
        utt = proc.seen[0]["utt"]
        assert utt.recognition is not None and utt.recognition.min_word_confidence == 0.41
        assert [w.text for w in utt.recognition.words] == ["what", "time", "is", "it"]
        await vl.handle("voice_sample_missing", {"utterance_id": "r2", "reason": "raw_tap_behind",
                                                 "raw_behind_ms": 1.0, "lost_frames": 0})
        await vl.handle("turn_end", {"utterance_id": "r2", "text": "and the weather"})    # an older daemon
        await settle()
        assert proc.seen[1]["utt"].recognition is None
    asyncio.run(go())


def test_a_turn_with_its_audio_records_nothing_missing() -> None:
    async def go() -> None:
        proc = Proc()
        vl, _ = loop_with(proc)
        await vl.handle("voice_sample", {"utterance_id": "m2", "sample_rate": 16000,
                                         "contamination": {"coherent_fraction": 0.0, "basis": "no_reference"}}, pcm())
        await vl.handle("turn_end", {"utterance_id": "m2", "text": "what time is it"})
        await settle()
        assert "audio_missing" not in vl.turns[-1]
    asyncio.run(go())


def test_tap_progress_is_logged_once_and_boot_order_raises_no_alarm(caplog: pytest.LogCaptureFixture) -> None:
    """At boot the raw client starts after the processed one: reports with the
    raw tap at zero are not an alarm (a turn that ends without raw audio is,
    via ``voice_sample_missing``). Delivery is logged once."""
    async def go() -> None:
        vl, _ = loop_with(Proc())

        def taps(raw: int, processed: int) -> Dict[str, Any]:
            return {"graph": {}, "taps": {"raw": {"frames": raw}, "processed": {"frames": processed},
                                          "raw_trails_ms": 3.0}}
        with caplog.at_level(logging.INFO, logger="JARVIS.MacVoiceLoop"):
            for processed in (480, 960, 48000):
                await vl.handle("status", taps(0, processed))
            await vl.handle("status", taps(960, 96000))
            await vl.handle("status", taps(1920, 144000))
            await vl.handle("status", {"graph": {}})            # an older daemon: no taps
        msgs = [r.getMessage() for r in caplog.records if "raw tap" in r.getMessage()]
        assert msgs == ["[VoiceLoop] raw tap delivering (trails processed by 3.0 ms)"]
        assert not any(r.levelno >= logging.WARNING for r in caplog.records)
    asyncio.run(go())


def test_installing_the_voice_loop_boots_the_voice_authority(monkeypatch: pytest.MonkeyPatch) -> None:
    """A launch whose voice surface is the audio daemon (no HUD) still gets
    the voice authority's boot: the voiceprint projection and the impostor
    inbox follower (``enroll_voiceprint impostors`` was queued and never
    scored)."""
    import os
    from backend.hud import voice_identity as vi

    booted: List[str] = []

    class Authority:
        async def warm(self) -> None:
            booted.append("warm")

    monkeypatch.setattr(vi, "get_voice_identity", lambda: Authority())

    class Link:
        def on(self, kind: str, fn: Any) -> None:
            pass

        async def _send(self, msg: Dict[str, Any]) -> None:
            pass

    async def go() -> None:
        mvl.install(Link(), processor=Proc())
        await settle()
    asyncio.run(go())
    assert booted == ["warm"]
    # And no test reaches the operator's voiceprint directory (tests/conftest.py).
    assert "_jarvis_vfs" in os.environ.get("JARVIS_VOICEPRINT_DIR", "")


def test_the_first_turns_warm_up_runs_to_its_end_without_a_paid_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    """``install``'s background warm-up, awaited to its end -- not left to
    the timing of the test that started it -- reaches no paid provider: the
    lane is stood in (``_no_paid_lane``), and the brains' step is skipped."""
    from backend.hud import voice_identity as vi

    class Authority:
        async def warm(self) -> None:
            pass
    monkeypatch.setattr(vi, "get_voice_identity", lambda: Authority())
    warmed: List[str] = []
    real = mvl._warm_first_turn

    async def counted() -> None:
        await real()
        warmed.append("done")
    monkeypatch.setattr(mvl, "_warm_first_turn", counted)

    class Link:
        def on(self, kind: str, fn: Any) -> None:
            pass

        async def _send(self, msg: Dict[str, Any]) -> None:
            pass

    async def go() -> None:
        vl = mvl.install(Link(), processor=Proc())
        for _ in range(3000):                              # bounded: the warm-up's own steps, never a sleep past it
            if warmed:
                break
            await asyncio.sleep(0.01)
        for t in list(vl._tasks):
            t.cancel()
    asyncio.run(go())
    assert warmed == ["done"]


def test_a_capture_gap_is_logged_not_dropped(caplog: pytest.LogCaptureFixture) -> None:
    async def go() -> None:
        vl, _ = loop_with(Proc())
        with caplog.at_level(logging.WARNING, logger="JARVIS.MacVoiceLoop"):
            await vl.handle("capture_gap", {"lost_frames": 4800})
        assert any("lost 4800 frames" in r.getMessage() for r in caplog.records)
    asyncio.run(go())


def test_the_raw_tap_watchdog_is_logged_end_to_end(caplog: pytest.LogCaptureFixture) -> None:
    """The daemon's differential watchdog (Ears.watchRawDelivery): a stall,
    the warm restart, and a failed attempt each reach the log, never dropped."""
    async def go() -> None:
        vl, _ = loop_with(Proc())
        with caplog.at_level(logging.INFO, logger="JARVIS.MacVoiceLoop"):
            await vl.handle("raw_tap_stalled", {"silent_ms": 840.0, "allowance_ms": 21.0, "trails_ms": 860.0,
                                                "raw_frames": 1, "processed_frames": 2})
            await vl.handle("raw_tap_restart_failed", {"attempt": 1, "error": "hardware not ready",
                                                       "retry_in_ms": 250.0})
            await vl.handle("raw_tap_restarted", {"input_device": "Derek's Airpods", "raw_rate": 24000.0})
        text = " ".join(r.getMessage() for r in caplog.records)
        assert "raw tap stalled: silent 840.0 ms past a 21.0 ms tolerance" in text
        assert "restart 1 failed (hardware not ready); retrying in 250 ms" in text
        assert "raw tap restarted on Derek's Airpods at 24000.0 Hz" in text
    asyncio.run(go())


def test_audio_faults_are_logged_beside_the_memory_state(caplog: pytest.LogCaptureFixture, monkeypatch) -> None:
    """2026-11-09: the operator heard crackle and stop-start speech while the
    Mac paged hard, and nothing recorded either. Core Audio's missed
    deadlines and JARVIS's own playback gaps now reach the log, each with the
    memory state at the time."""
    from backend.core import memory_quantizer as mq

    monkeypatch.setattr(mq, "get_memory_quantizer_instance",
                        lambda: types.SimpleNamespace(thrash_state="emergency", pagein_rate_ema=3238.4))

    async def go() -> None:
        vl, _ = loop_with(Proc())
        with caplog.at_level(logging.INFO, logger="JARVIS.MacVoiceLoop"):
            await vl.handle("audio_overload", {"since_last": {"output": 3}, "total": {"output": 9},
                                               "window_ms": 1000, "while_speaking": True,
                                               "input_device": "MacBook Pro Microphone",
                                               "output_device": "MacBook Pro Speakers"})
            await vl.handle("speech_finished", {"request_id": "r1", "playback_gaps": 2,
                                                "playback_gap_ms": 640.0, "played_ms": 4200.0})
            await vl.handle("speech_finished", {"request_id": "r2", "playback_gaps": 0,
                                                "playback_gap_ms": 0.0, "played_ms": 1000.0})
        text = " ".join(r.getMessage() for r in caplog.records)
        assert "missed real-time deadlines ({'output': 3} in 1000 ms" in text and "while JARVIS was speaking" in text
        assert "2 playback gap(s), 640 ms of silence in 4200 ms" in text
        assert text.count("emergency (page-ins 3238/s)") == 2          # a clean utterance logs nothing
    asyncio.run(go())


def test_the_memory_state_is_unknown_before_the_detector_runs(monkeypatch) -> None:
    from backend.audio import mac_voice_loop as mvl
    from backend.core import memory_quantizer as mq

    monkeypatch.setattr(mq, "get_memory_quantizer_instance", lambda: None)
    assert mvl.memory_state() == "unknown"


def test_barge_in_stops_the_command_and_the_record_is_what_was_heard() -> None:
    async def go() -> None:
        proc = Proc(sentences=("Certainly sir.", "You have three meetings tomorrow.", "The first is at nine."),
                    hold=0.05)
        vl, said = loop_with(proc)
        await vl.handle("turn_end", {"utterance_id": "u3", "text": "what's on tomorrow"})
        for _ in range(100):
            if len(said) >= 2:
                break
            await asyncio.sleep(0.005)
        k1, k2 = said[0][0], said[1][0]
        await vl.handle("speech_finished", {"request_id": k1})
        # Daniel was stopped mid-sentence 2; the daemon reports its words heard.
        await vl.handle("barge_in", {"request_id": k2, "heard_text": "You have three", "word_index": 2})
        await settle()
        cmd = k1.split("#")[0]
        assert cc.heard_text(cmd) == "Certainly sir. You have three"
        assert vl.turns[-1]["outcome"] == "interrupted"
        assert len(said) == 2                                       # sentence 3 was never sent
    asyncio.run(go())


class V:
    def __init__(self, owner: Optional[bool], enforce: bool = True) -> None:
        self.owner, self.reason = owner, "test"
        self.drop_turn = owner is False and enforce


def test_the_verdict_decides_only_whether_speech_becomes_a_turn() -> None:
    async def go() -> None:
        async def not_owner(audio: Optional[bytes]) -> V:
            assert audio and audio[:4] == b"RIFF"
            return V(False)

        proc = Proc()
        vl, said = loop_with(proc, matcher=not_owner)
        await vl.handle("barge_in_candidate", {"utterance_id": "u4", "sample_rate": 16000}, pcm())
        await vl.handle("turn_end", {"utterance_id": "u4", "text": "turn the volume up"})
        await settle()
        assert proc.seen == [] and vl.turns[-1]["outcome"] == "dropped_not_owner"

        async def owner(audio: Optional[bytes]) -> V:
            return V(True)
        proc2 = Proc()
        vl2, _ = loop_with(proc2, matcher=owner)
        await vl2.handle("barge_in_candidate", {"utterance_id": "u5", "sample_rate": 16000}, pcm())
        await vl2.handle("turn_end", {"utterance_id": "u5", "text": "stop"})
        await settle()
        assert [s["text"] for s in proc2.seen] == ["stop"]
    asyncio.run(go())


def test_no_verdict_in_time_lets_the_turn_through_to_the_full_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVIS_AUDIOD_BARGE_IN_VERDICT_FLOOR_MS", "50")
    monkeypatch.setenv("JARVIS_AUDIOD_BARGE_IN_VERDICT_CAP_MS", "80")

    async def go() -> None:
        async def slow(audio: Optional[bytes]) -> V:
            await asyncio.sleep(1.0)
            return V(False)

        proc = Proc()
        vl, _ = loop_with(proc, matcher=slow)
        await vl.handle("barge_in_candidate", {"utterance_id": "u6", "sample_rate": 16000}, pcm())
        t0 = asyncio.get_running_loop().time()
        await vl.handle("turn_end", {"utterance_id": "u6", "text": "hello"})
        for _ in range(50):
            if proc.seen:
                break
            await asyncio.sleep(0.01)
        assert proc.seen and asyncio.get_running_loop().time() - t0 < 0.5
    asyncio.run(go())


def test_the_wait_is_learned_from_observed_match_latency(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVIS_AUDIOD_BARGE_IN_VERDICT_FLOOR_MS", "10")
    monkeypatch.setenv("JARVIS_AUDIOD_BARGE_IN_VERDICT_CAP_MS", "5000")
    vl, _ = loop_with(Proc())
    assert vl.verdict_wait_s() == pytest.approx(0.010)
    for x in (0.2, 0.25, 0.22, 0.3):
        vl.match_latency.observe(x)
    w = vl.verdict_wait_s()
    assert 0.2 < w < 1.0
    monkeypatch.setenv("JARVIS_AUDIOD_BARGE_IN_VERDICT_CAP_MS", "100")
    assert vl.verdict_wait_s() == pytest.approx(0.1)


def test_status_says_when_the_cutoff_is_only_the_default() -> None:
    vl, _ = loop_with(Proc(), cutoff=0.1, basis="default")
    assert vl.status()["echo"]["basis"] == "default"


def test_wav_conversion() -> None:
    wav = mvl.pcm_f32le_to_wav16(pcm(160, 2.0))
    assert wav[:4] == b"RIFF" and len(wav) == 44 + 320
    assert struct.unpack("<h", wav[44:46])[0] == 32767            # clamped, not wrapped


def test_a_barge_in_turn_is_scored_on_the_audio_after_daniel_stopped() -> None:
    async def go() -> None:
        proc = Proc()
        vl, _ = loop_with(proc, cutoff=0.17, basis="calibrated")
        n = 16000 * 2
        # 0.6 s over Daniel, then 1.4 s clean: long enough for the verifier (0.5 s)
        await vl.handle("voice_sample", {"utterance_id": "b1", "sample_rate": 16000, "clean_from_sample": 9600,
                                         "contamination": {"coherent_fraction": 0.4, "basis": "measured"}}, pcm(n))
        await vl.handle("turn_end", {"utterance_id": "b1", "text": "send the report"})
        # only 0.2 s clean: too short, stays contaminated
        await vl.handle("voice_sample", {"utterance_id": "b2", "sample_rate": 16000, "clean_from_sample": n - 3200,
                                         "contamination": {"coherent_fraction": 0.4, "basis": "measured"}}, pcm(n))
        await vl.handle("turn_end", {"utterance_id": "b2", "text": "send it"})
        await settle()
        tail, short = proc.seen[0]["utt"], proc.seen[1]["utt"]
        assert not tail.contaminated and tail.contamination_basis == "clean_tail"
        assert len(tail.audio) == 44 + 2 * (n - 9600)            # exactly the clean part
        assert short.contaminated and len(short.audio) == 44 + 2 * n
    asyncio.run(go())


def test_level_is_normalised_from_the_signal_and_never_clips() -> None:
    import math as _m
    quiet = [0.0012 * _m.sin(2 * _m.pi * 200 * i / 16000) for i in range(16000)]   # ~ -61 dB, the raw tap's level
    g = mvl.active_level_gain(quiet)
    level_db = 20 * _m.log10(0.0012 / _m.sqrt(2) * g)
    assert abs(level_db - mvl.target_level_dbov()) < 1.0
    loud = [0.9 * _m.sin(2 * _m.pi * 200 * i / 16000) for i in range(16000)]
    assert max(abs(v) for v in loud) * mvl.active_level_gain(loud) <= 0.98 + 1e-9
    # Speech in quiet: the gain follows the ACTIVE part, not the silence around it.
    mixed = [0.0] * 8000 + quiet[:8000]
    assert abs(mvl.active_level_gain(mixed) - g) / g < 0.15
    b = struct.pack(f"<{len(quiet)}f", *quiet)
    wav = mvl.pcm_f32le_to_wav16(b, normalise=True)
    peak = max(abs(x) for x in struct.unpack(f"<{len(quiet)}h", wav[44:]))
    assert peak > 1000                                         # not quantised to a few levels


def test_the_canceller_threshold_is_the_calibrated_cutoff() -> None:
    sent: List[Dict[str, Any]] = []

    class Link:
        def __init__(self) -> None:
            self._config = lambda: {"JARVIS_AUDIOD_X": "1"}
            self.handlers: List[Any] = []

        def on(self, k: str, h: Any) -> None:
            self.handlers.append(h)

        async def _send(self, p: Dict[str, Any]) -> bool:
            sent.append(p)
            return True

    async def go() -> None:
        from backend.audio import echo_calibration as ec
        link = Link()
        vl = mvl.install(link, processor=Proc())
        vl._cutoff_fn = lambda: Cutoff(0.17, "calibrated")
        assert link._config()["JARVIS_AUDIOD_AEC_READY_RESIDUAL"] == "0.170000"
        assert link._config()["JARVIS_AUDIOD_X"] == "1"              # the base configuration is kept
        await vl.handle("status", {"graph": {"input_device": "MacBook Pro Microphone"},
                                   "aec": {"armed": False, "residual": 0.4}})
        assert sent and sent[-1]["config"]["JARVIS_AUDIOD_AEC_READY_RESIDUAL"] == "0.170000"
        await vl.handle("status", {"graph": {}})
        assert len(sent) == 1                                       # unchanged: not re-sent
        assert vl.status()["aec"]["residual"] == 0.4
    asyncio.run(go())


# --- double-talk: the daemon's seed, decisions, canceller state, held onsets --


def test_the_daemon_gets_the_echo_only_residual_seed_for_its_device() -> None:
    from backend.audio.echo_calibration import EchoResidual
    sent: List[Dict[str, Any]] = []

    class Link:
        def __init__(self) -> None:
            self._config = lambda: {}

        def on(self, k: str, h: Any) -> None:
            pass

        async def _send(self, p: Dict[str, Any]) -> bool:
            sent.append(p)
            return True

    async def go() -> None:
        link = Link()
        vl = mvl.install(link, processor=Proc())
        seeds = {"Mic A": EchoResidual(0.26, 0.07, 8, 2048.0, "Mic A")}
        vl._cutoff_fn = lambda: Cutoff(0.16, "calibrated", echo_residual=seeds.get(vl.device))
        await vl.handle("status", {"graph": {"input_device": "Mic A"}})
        cfg = sent[-1]["config"]
        assert cfg["JARVIS_AUDIOD_AEC_SEED_MEAN"] == "0.260000" and cfg["JARVIS_AUDIOD_AEC_SEED_DEVICE"] == "Mic A"
        assert cfg["JARVIS_AUDIOD_AEC_SEED_WINDOW_MS"] == "2048.000" and cfg["JARVIS_AUDIOD_AEC_SEED_WINDOWS"] == "8"
        # Another input with no calibration: the seed is cleared, not left stale.
        await vl.handle("status", {"graph": {"input_device": "Mic B"}})
        assert len(sent) == 2 and sent[-1]["config"]["JARVIS_AUDIOD_AEC_SEED_MEAN"] == ""
        assert sent[-1]["config"]["JARVIS_AUDIOD_AEC_READY_RESIDUAL"] == "0.160000"
    asyncio.run(go())


AEC = {"armed": False, "mode": "cold", "basis": "none", "residual": None, "windows": 0, "seed_applied": False,
       "seed_reason": "no calibration seed", "window_basis": "default", "window_ms": 1024.0}


def test_canceller_state_changes_are_logged_once_and_kept(caplog: pytest.LogCaptureFixture) -> None:
    async def go() -> None:
        vl, _ = loop_with(Proc())
        with caplog.at_level("INFO", logger="JARVIS.MacVoiceLoop"):
            await vl.handle("status", {"graph": {}, "aec": AEC})
            await vl.handle("status", {"graph": {}, "aec": dict(AEC, windows=1)})          # no change of meaning
            await vl.handle("status", {"graph": {}, "aec": dict(AEC, mode="doubletalk", armed=True, basis="learned",
                                                                 residual=0.21, deviation=0.02, user_below=0.13,
                                                                 windows=4)})
            await vl.handle("status", {"graph": {}})                                          # no aec block: kept
        lines = [r.getMessage() for r in caplog.records if "echo canceller" in r.getMessage()]
        assert len(lines) == 2, lines
        assert "mode=doubletalk armed=True basis=learned" in lines[-1] and "0.130" in lines[-1]
        st = vl.status()
        assert st["aec"]["mode"] == "doubletalk" and [c["mode"] for c in st["aec_changes"]] == ["cold", "doubletalk"]
    asyncio.run(go())


def test_doubletalk_decisions_are_logged_counted_and_exposed(caplog: pytest.LogCaptureFixture) -> None:
    async def go() -> None:
        vl, _ = loop_with(Proc())
        with caplog.at_level("INFO", logger="JARVIS.MacVoiceLoop"):
            await vl.handle("doubletalk", {"verdict": "echo", "action": "ignore", "reason": "residual_within_echo_path",
                                           "fraction": 0.22, "user_below": 0.13, "residual_db": -19.1,
                                           "residual_above_db": -17.0, "fill": 1.0, "basis": "learned"})
            await vl.handle("doubletalk", {"verdict": "user", "action": "stop", "reason": "residual_and_coherence",
                                           "fraction": 0.05, "user_below": 0.13, "residual_db": -9.0,
                                           "residual_above_db": -17.0, "fill": 1.0, "basis": "learned"})
            await vl.handle("doubletalk", {"verdict": "echo", "action": "ignore"})
        lines = [r.getMessage() for r in caplog.records if "double-talk" in r.getMessage()]
        assert len(lines) == 3 and "user -> stop (residual_and_coherence)" in lines[1]
        dt = vl.status()["doubletalk"]
        assert dt["counts"] == {"echo/ignore": 2, "user/stop": 1}
        assert dt["recent"][1]["residual_db"] == -9.0 and len(dt["recent"]) == 3
    asyncio.run(go())


class _Verdict:
    def __init__(self, owner: Any) -> None:
        self.owner, self.reason, self.drop_turn = owner, f"owner={owner}", owner is False


@pytest.mark.parametrize("owner,decision,speaker", [(True, "stop", "owner"), (None, "resume", "unknown"),
                                                   (False, "resume", "other")])
def test_a_held_onset_stops_daniel_only_for_a_verified_owner(owner: Any, decision: str, speaker: str) -> None:
    """...and the daemon is told WHAT the match heard: only a clear non-owner
    ("other") lets it learn the windows it measured meanwhile as echo. A
    match that could not tell ("unknown") must not -- that is how the user's
    own talk-over was learned as Daniel's echo (2026-11-09)."""
    async def go() -> None:
        async def matcher(audio: Any) -> Any:
            return _Verdict(owner)
        vl, _ = loop_with(Proc(), matcher=matcher)
        answered: List[Tuple[str, str, str]] = []

        async def verdict(bid: str, d: str, who: str) -> bool:
            answered.append((bid, d, who))
            return True
        vl.barge_verdict = verdict
        await vl.handle("barge_in_candidate", {"barge_id": "b1", "utterance_id": "b1", "stop": "pending",
                                               "sample_rate": 16000}, pcm())
        await settle()
        assert answered == [("b1", decision, speaker)]
        assert vl.status()["doubletalk"]["pending_verdicts"][decision] == 1
    asyncio.run(go())


def test_the_speaker_match_runs_as_the_daemons_utterance(monkeypatch: pytest.MonkeyPatch) -> None:
    """An onset precedes any command, so nothing in context says where it was
    captured: the match was made against no channel and never found the
    owner. It runs as an utterance of this daemon, on its microphone."""
    from backend.core import voice_gate as vg

    seen: List[Any] = []

    async def match(audio: Any, *, identity: Any = None, utterance: Any = None) -> Any:
        seen.append((audio, utterance))
        return _Verdict(True)
    monkeypatch.setattr(vg, "barge_in_match", match)

    async def go() -> None:
        vl, _ = loop_with(Proc())
        await vl.handle("status", {"graph": {"input_device": "MacBook Pro Microphone",
                                             "input_device_uid": "BuiltInMicrophoneDevice",
                                             "input_transport": "built_in"}})
        await vl.handle("barge_in_candidate", {"barge_id": "b", "utterance_id": "b", "stop": "done",
                                               "sample_rate": 16000}, pcm())
        await settle()
    asyncio.run(go())
    (audio, utt), = seen
    assert utt.client == mvl.CLIENT and utt.spoken and utt.audio == audio and audio[:4] == b"RIFF"
    assert utt.device.uid == "BuiltInMicrophoneDevice" and utt.device.transport == "built_in"
    assert utt.contamination is None and not utt.contaminated
    assert utt.tap == "processed"                       # compared with the tap's shadow of the template


@pytest.mark.parametrize("owner,decision,speaker", [(True, "stop", "owner"), (None, "stop", "unknown"),
                                                   (False, "resume", "other")])
def test_an_onset_daniel_is_paused_for_stops_him_unless_it_is_clearly_someone_else(
        owner: Any, decision: str, speaker: str) -> None:
    """``paused``: the daemon paused Daniel on an edge and speech WENT ON with
    him silent -- it is physically not his echo. A match that cannot tell
    (model not ready, no voiceprint) therefore yields the floor; only a
    clear non-owner (a television) brings him back."""
    async def go() -> None:
        async def matcher(audio: Any) -> Any:
            return _Verdict(owner)
        vl, _ = loop_with(Proc(), matcher=matcher)
        answered: List[Tuple[str, str, str]] = []

        async def verdict(bid: str, d: str, who: str) -> bool:
            answered.append((bid, d, who))
            return True
        vl.barge_verdict = verdict
        await vl.handle("barge_in_candidate", {"barge_id": "e1", "utterance_id": "e1", "stop": "pending",
                                               "paused": True, "sample_rate": 16000}, pcm())
        await settle()
        assert answered == [("e1", decision, speaker)]
    asyncio.run(go())


def test_soft_pauses_and_how_they_ended_are_counted() -> None:
    async def go() -> None:
        vl, _ = loop_with(Proc())
        await vl.handle("soft_pause", {"edge_id": "e", "request_id": "r#1", "paused": True, "pause_latency_ms": 0.4,
                                       "doubletalk": {"verdict": "echo", "edge_db": -3.0, "edge_above_db": -7.5}})
        await vl.handle("soft_pause", {"edge_id": "f", "paused": False, "doubletalk": {}})
        await vl.handle("soft_resume", {"edge_id": "e", "reason": "silent_after_pause", "resumed": True,
                                        "paused_ms": 340.0})
        await vl.handle("soft_resume", {"edge_id": "g", "reason": "not_owner", "resumed": True})
        assert vl.status()["soft_pauses"] == {"paused": 1, "resumed": {"silent_after_pause": 1, "not_owner": 1}}
    asyncio.run(go())


def test_a_turns_processed_audio_teaches_the_tap_shadow_only_with_clean_raw_audio(
        monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.voice_unlock import tap_shadow

    taught: List[Tuple[Any, bytes]] = []

    async def teach(utt: Any, wav: Any, **_: Any) -> str:
        taught.append((utt, wav))
        return "taught"
    monkeypatch.setattr(tap_shadow, "teach", teach)

    async def go() -> None:
        vl, _ = loop_with(Proc())
        # Both taps heard the turn, and Daniel was not in it.
        await vl.handle("voice_sample", {"utterance_id": "u1", "sample_rate": 16000,
                                         "contamination": {"coherent_fraction": 0.0, "basis": "no_reference"}}, pcm())
        await vl.handle("voice_sample_processed", {"utterance_id": "u1", "sample_rate": 16000}, pcm(v=0.2))
        await vl.handle("turn_end", {"utterance_id": "u1", "text": "what time is it"})
        # Daniel is in this one's raw audio: its voice cannot be verified, so it teaches nothing.
        await vl.handle("voice_sample", {"utterance_id": "u2", "sample_rate": 16000,
                                         "contamination": {"coherent_fraction": 0.6, "basis": "measured"}}, pcm())
        await vl.handle("voice_sample_processed", {"utterance_id": "u2", "sample_rate": 16000}, pcm(v=0.2))
        await vl.handle("turn_end", {"utterance_id": "u2", "text": "and tomorrow"})
        # No processed audio (an older daemon): nothing to teach.
        await vl.handle("voice_sample", {"utterance_id": "u3", "sample_rate": 16000,
                                         "contamination": {"coherent_fraction": 0.0}}, pcm())
        await vl.handle("turn_end", {"utterance_id": "u3", "text": "thanks"})
        await settle()
    asyncio.run(go())
    (utt, wav), = taught
    assert utt.client == mvl.CLIENT and utt.audio[:4] == b"RIFF" and utt.tap == "" and wav[:4] == b"RIFF"


def test_a_decided_barge_in_needs_no_verdict_and_an_unsendable_one_is_counted() -> None:
    async def go() -> None:
        async def matcher(audio: Any) -> Any:
            return _Verdict(True)
        vl, _ = loop_with(Proc(), matcher=matcher)
        answered: List[Any] = []

        async def verdict(bid: str, d: str, who: str) -> bool:
            answered.append(d)
            return False                                   # not attached
        vl.barge_verdict = verdict
        await vl.handle("barge_in_candidate", {"barge_id": "b", "utterance_id": "u", "stop": "done"}, pcm())
        await settle()
        assert answered == []                              # Daniel was already stopped
        await vl.handle("barge_in_candidate", {"barge_id": "c", "utterance_id": "c", "stop": "pending"}, pcm())
        await settle()
        assert answered == ["stop"] and vl.pending_verdicts["unsent"] == 1
    asyncio.run(go())


def test_install_wires_the_verdict_to_the_link() -> None:
    class Link:
        def __init__(self) -> None:
            self._config = lambda: {}
            self.verdicts: List[Any] = []

        def on(self, k: str, h: Any) -> None:
            pass

        async def _send(self, p: Dict[str, Any]) -> bool:
            return True

        async def barge_in_verdict(self, bid: str, d: str, who: str = "unknown") -> bool:
            self.verdicts.append((bid, d, who))
            return True

    async def go() -> None:
        link = Link()
        vl = mvl.install(link, processor=Proc())
        assert await vl.barge_verdict("x", "resume", "other") and link.verdicts == [("x", "resume", "other")]
    asyncio.run(go())


def test_a_continued_turn_supersedes_its_fragment(caplog: pytest.LogCaptureFixture) -> None:
    """The daemon ended a turn at a pause and the speaker went on: the
    fragment's command is cancelled and the whole request runs."""
    async def go() -> None:
        proc = Proc(sentences=("Opening.", "Still opening.", "More."), hold=0.2)
        vl, _ = loop_with(proc)
        await vl.handle("turn_end", {"utterance_id": "f", "text": "jarvis open a new tab on my google chrome"})
        await asyncio.sleep(0.05)
        assert proc.seen and len(vl._running) == 1
        with caplog.at_level("INFO", logger="JARVIS.MacVoiceLoop"):
            await vl.handle("turn_end", {"utterance_id": "w", "continues": "f",
                                         "text": "jarvis open a new tab on my google chrome to my gmail account"})
            for _ in range(100):
                if len(vl.turns) == 2:
                    break
                await asyncio.sleep(0.02)
        assert [s["text"] for s in proc.seen][-1].endswith("to my gmail account")
        frag = next(t for t in vl.turns if t["utterance_id"] == "f")
        assert frag["outcome"] == "interrupted" and frag["superseded_by"].endswith("gmail account")
        assert vl.status()["continuations"] == 1
        assert any("turn continues f" in r.getMessage() for r in caplog.records)
        # A continuation of a turn that started no command (or is unknown) is just the turn.
        await vl.handle("turn_end", {"utterance_id": "x", "continues": "nobody", "text": "what time is it"})
        await settle()
        assert vl.status()["continuations"] == 2
    asyncio.run(go())


def test_a_continuation_that_adds_no_words_leaves_the_running_command_alone() -> None:
    """2026-11-14 07:05: the daemon reported a 'continuation' with exactly the
    request's words; the running command was stopped and run again, and its
    first line was said twice."""
    async def go() -> None:
        proc = Proc(sentences=("Opening.", "Still opening."), hold=0.3)
        vl, _ = loop_with(proc)
        await vl.handle("turn_end", {"utterance_id": "f", "text": "Hey JARVIS, open WhatsApp."})
        await asyncio.sleep(0.05)
        assert len(vl._running) == 1
        for uid, words in (("w", "hey jarvis open whatsapp"), ("v", "hey jarvis open")):   # same, and fewer
            await vl.handle("turn_end", {"utterance_id": uid, "continues": "f", "text": words})
        await settle()
        assert [s["text"] for s in proc.seen] == ["Hey JARVIS, open WhatsApp."]          # run once
        assert vl.status()["continuations"] == 0
        outcomes = {t["utterance_id"]: t["outcome"] for t in vl.turns}
        assert outcomes["w"] == outcomes["v"] == "repeated_continuation"
        for _ in range(100):
            if "f" in outcomes and outcomes["f"] != "interrupted":
                break
            await asyncio.sleep(0.02)
            outcomes = {t["utterance_id"]: t["outcome"] for t in vl.turns}
        assert outcomes.get("f") == "answered"                                            # it finished, unstopped
    asyncio.run(go())


# ----------------------------------------------------------- how a reply's voice ended
class Told:
    """Stands in for whoever keeps the exchange (``command_cancel.on_voice_end``)."""

    def __init__(self) -> None:
        self.said: List[Tuple[str, Any]] = []
        cc.on_voice_end(self.hear)

    def hear(self, request_id: str, heard: Any) -> None:
        self.said.append((request_id, None if heard is None else (heard.text, heard.reason)))


async def _said(said: List[Tuple[str, str]], n: int) -> None:
    for _ in range(200):
        if len(said) >= n:
            return
        await asyncio.sleep(0.005)


def test_a_reply_said_to_its_end_is_reported_once_its_last_line_ends() -> None:
    async def go() -> None:
        told = Told()
        vl, said = loop_with(Proc(sentences=("Certainly sir.", "It is nine o'clock.")))
        await vl.handle("turn_end", {"utterance_id": "u1", "text": "what time is it"})
        await settle()
        cmd = said[0][0].split("#")[0]
        assert told.said == []                                      # returned; its lines are only queued
        await vl.handle("speech_finished", {"request_id": said[0][0]})
        assert told.said == []
        await vl.handle("speech_finished", {"request_id": said[1][0]})
        await vl.handle("speech_finished", {"request_id": said[1][0]})   # told again: said once
        assert told.said == [(cmd, None)]
    asyncio.run(go())


def test_a_line_that_ends_before_its_command_returns_waits_for_the_return() -> None:
    async def go() -> None:
        told = Told()
        vl, said = loop_with(Proc(sentences=("Opening the garage.",), hold=0.08))
        await vl.handle("turn_end", {"utterance_id": "u1", "text": "open the garage"})
        await _said(said, 1)
        await vl.handle("speech_finished", {"request_id": said[0][0]})
        assert told.said == []                                      # the command still runs: more may come
        await settle()
        assert told.said == [(said[0][0].split("#")[0], None)]
    asyncio.run(go())


def test_a_barge_in_after_the_command_returned_reports_what_was_heard_and_nothing_twice() -> None:
    async def go() -> None:
        told = Told()
        vl, said = loop_with(Proc(sentences=("Certainly sir.", "You have three meetings tomorrow.")))
        await vl.handle("turn_end", {"utterance_id": "u1", "text": "what's on tomorrow"})
        await settle()
        k1, k2 = said[0][0], said[1][0]
        cmd = k1.split("#")[0]
        await vl.handle("speech_finished", {"request_id": k1})
        await vl.handle("barge_in", {"request_id": k2, "heard_text": "You have three", "word_index": 2})
        await vl.handle("speech_stopped", {"request_id": k2})       # the daemon's own account of the stop
        assert told.said == [(cmd, ("Certainly sir. You have three", cc.REASON_BARGE_IN))]
    asyncio.run(go())


def test_a_barge_in_while_the_command_runs_is_reported_by_the_barge_in_alone() -> None:
    async def go() -> None:
        told = Told()
        vl, said = loop_with(Proc(sentences=("Certainly sir.", "You have three meetings.", "The first is at nine."),
                                  hold=0.05))
        await vl.handle("turn_end", {"utterance_id": "u1", "text": "what's on tomorrow"})
        await _said(said, 2)
        await vl.handle("barge_in", {"request_id": said[1][0], "heard_text": "You have", "word_index": 1})
        await settle()
        assert told.said == [(said[0][0].split("#")[0], ("You have", cc.REASON_BARGE_IN))]
    asyncio.run(go())


def test_a_voice_that_goes_away_leaves_the_reply_as_what_was_known_heard() -> None:
    async def go() -> None:
        told = Told()
        vl, said = loop_with(Proc(sentences=("Certainly sir.", "You have three meetings tomorrow.")))
        await vl.handle("turn_end", {"utterance_id": "u1", "text": "what's on tomorrow"})
        await settle()
        await vl.handle("speech_started", {"request_id": said[0][0]})
        await vl.handle("speech_finished", {"request_id": said[0][0]})
        await vl.handle("speech_started", {"request_id": said[1][0]})
        await vl.handle("link_down", {"error": "daemon exited"})
        await vl.handle("link_down", {"error": "daemon exited"})
        assert told.said == [(said[0][0].split("#")[0], ("Certainly sir.", cc.REASON_VOICE_LOST))]
        assert vl.session_active() != "JARVIS is speaking"
    asyncio.run(go())


def test_a_line_the_voice_would_not_take_was_not_said() -> None:
    async def go() -> None:
        told = Told()
        proc = Proc(reply="It is nine o'clock.")

        async def refused(key: str, text: str) -> bool:
            return False
        vl = mvl.VoiceLoop(speak=refused, processor=proc, cutoff=lambda: Cutoff(0.1, "default"))
        await vl.handle("turn_end", {"utterance_id": "u1", "text": "what time is it"})
        await settle()
        assert told.said == [(proc.seen[0]["id"], ("", cc.REASON_VOICE_LOST))]
    asyncio.run(go())


def test_a_dropped_line_cuts_the_reply_after_the_lines_before_it() -> None:
    async def go() -> None:
        told = Told()
        vl, said = loop_with(Proc(sentences=("Certainly sir.", "You have three meetings tomorrow.")))
        await vl.handle("turn_end", {"utterance_id": "u1", "text": "what's on tomorrow"})
        await settle()
        await vl.handle("speech_finished", {"request_id": said[0][0]})
        await vl.handle("speech_dropped", {"request_id": said[1][0]})
        assert told.said == [(said[0][0].split("#")[0], ("Certainly sir.", cc.REASON_VOICE_LOST))]
    asyncio.run(go())


def test_a_spoken_command_runs_under_a_voice_that_reports() -> None:
    from backend.core.command_identity import voice_reports_end
    seen: List[bool] = []

    class Asks(Proc):
        async def process_command(self, text: str, request_id: str = "") -> Dict[str, Any]:
            seen.append(voice_reports_end())
            return {"response": "Done."}

    async def go() -> None:
        vl, _said_lines = loop_with(Asks())
        await vl.handle("turn_end", {"utterance_id": "u1", "text": "do it"})
        await settle()
    asyncio.run(go())
    assert seen == [True]


def test_the_record_says_what_was_heard_of_a_command_it_can_no_longer_follow() -> None:
    tracker = mvl.HeardTracker(limit=2)
    assert tracker.sent("c1", "c1#1", "First line.") == {}
    assert tracker.sent("c1", "c1#2", "Second line.") == {}
    tracker.finished("c1#1")
    assert tracker.sent("c2", "c2#1", "Other.") == {}
    tracker.finished("c2#1")
    assert tracker.pending("c1") and not tracker.pending("c2") and tracker.whole("c2")
    assert tracker.sent("c3", "c3#1", "Third.") == {"c1": "First line."}     # c1 pushed out, a line still to end
    assert tracker.sent("c4", "c4#1", "Fourth.") == {}                       # c2 pushed out, nothing owed
    assert tracker.whole("nothing-was-said") and not tracker.pending("nothing-was-said")
    assert tracker.lost() == ["c3", "c4"] and tracker.lost() == []
    assert tracker.said("c3") == "" and not tracker.whole("c3")


# -- how a line ended on the voice (HostSurface.said) ----------------------------------------------

def test_the_tracker_tells_a_line_dropped_by_the_voice_from_one_talked_over():
    from backend.core import voice_surface as vs

    tracker = mvl.HeardTracker()
    for cmd in ("whole", "cut", "dropped", "lost"):
        tracker.sent(cmd, f"{cmd}#1", "One.")
        tracker.sent(cmd, f"{cmd}#2", "Two.")
        tracker.finished(f"{cmd}#1")
    tracker.finished("whole#2")
    tracker.cut("cut#2")                                    # stopped: someone talked over it
    tracker.drop("dropped#2")                               # the voice never played it
    assert tracker.how_ended("whole") == vs.SAID_WHOLE and tracker.how_ended("cut") == vs.SAID_CUT
    assert tracker.how_ended("dropped") == vs.SAID_DROPPED and not tracker.pending("dropped")
    assert tracker.pending("lost") and tracker.lost() == ["lost"]
    assert tracker.how_ended("lost") == vs.SAID_LOST and not tracker.whole("lost")
    assert tracker.how_ended("never-said-anything") == vs.SAID_WHOLE


@pytest.mark.parametrize("event,payload,how", [
    ("speech_finished", {}, "whole"),
    ("speech_stopped", {}, "cut"),
    ("speech_dropped", {"reason": "audio_unavailable"}, "dropped"),
    ("link_down", {}, "lost"),
])
async def test_said_resolves_on_the_daemons_own_word_that_the_line_ended(event, payload, how):
    vl, said = loop_with(Proc())
    sink = vl.sink_for("op-1-approval")
    assert await sink("I need your approval.", "approval") is True
    key = said[0][0]
    waiting = asyncio.ensure_future(vl.said("op-1-approval"))
    await asyncio.sleep(0.05)
    assert not waiting.done()                               # still being said: nothing is decided by a clock
    await vl.handle("speech_started", {"request_id": key})
    await asyncio.sleep(0)
    assert not waiting.done()
    await vl.handle(event, {"request_id": key, **payload})
    assert await asyncio.wait_for(waiting, 2.0) == how
    assert await asyncio.wait_for(vl.said("op-1-approval"), 2.0) == how      # asked again: answered at once
    assert await asyncio.wait_for(vl.said("nothing-was-handed-over"), 2.0) == "whole"

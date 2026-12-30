"""Body ⇄ Engine voice relay: only text and clean user audio cross; nothing stale is spoken."""
from __future__ import annotations

import asyncio
import base64
import struct
import time
from typing import Any, Dict, List

import pytest

from backend.audio import voice_link_relay as vr
from backend.audio.echo_calibration import Cutoff
from backend.audio.mac_audio_link import Frame
from backend.core import command_cancel as cc


@pytest.fixture(autouse=True)
def _relayed_turns_count(monkeypatch: pytest.MonkeyPatch) -> None:
    # The relay's subject is what crosses the link; whether a turn is
    # addressed is tests/audio/test_voice_wake_word.py's.
    monkeypatch.setenv("JARVIS_VOICE_WAKE_REQUIRED", "false")


class Session:
    def __init__(self, up: bool = True) -> None:
        self.up, self.sent = up, []

    def send_voice(self, payload: Dict[str, Any]) -> bool:
        if not self.up:
            return False
        self.sent.append(payload)
        return True


class DaemonLink:
    def __init__(self) -> None:
        self.handlers: List[Any] = []
        self.spoken: List[Any] = []

    def on(self, kind: str, h: Any) -> None:
        self.handlers.append(h)

    async def speak(self, key: str, text: str) -> bool:
        self.spoken.append((key, text))
        return True

    async def stop(self, rid: Any = None, reason: str = "") -> bool:
        self.spoken.append(("STOP", reason))
        return True


def pcm(n: int = 800) -> bytes:
    return struct.pack(f"<{n}f", *([0.05] * n))


def test_body_withholds_contaminated_audio_and_forwards_clean_audio() -> None:
    async def go() -> None:
        s, d = Session(), DaemonLink()
        relay = vr.BodyVoiceRelay(s, d, cutoff=lambda: Cutoff(0.1, "calibrated"))
        relay.attach()
        await relay._from_daemon(Frame(1, 1, {"type": "voice_sample", "utterance_id": "u",
                                              "contamination": {"coherent_fraction": 0.5}}, pcm()))
        await relay._from_daemon(Frame(1, 2, {"type": "voice_sample", "utterance_id": "v",
                                              "contamination": {"coherent_fraction": 0.01}}, pcm()))
        await relay._from_daemon(Frame(1, 3, {"type": "heartbeat"}))
        dirty, clean = s.sent[0]["voice"], s.sent[1]["voice"]
        assert "wav_b64" not in dirty and dirty["payload"]["audio_withheld"] == "echo_contaminated"
        assert base64.b64decode(clean["wav_b64"])[:4] == b"RIFF"
        assert clean["payload"]["cutoff"] == {"value": 0.1, "basis": "calibrated"}
        assert len(s.sent) == 2 and relay.withheld == 1            # heartbeats stay local
    asyncio.run(go())


def test_body_speaks_fresh_lines_and_drops_stale_ones(monkeypatch: Any) -> None:
    monkeypatch.setenv("JARVIS_AUDIOD_SPEECH_MAX_AGE_MS", "1000")

    async def go() -> None:
        d = DaemonLink()
        relay = vr.BodyVoiceRelay(Session(), d)
        await relay._command({"type": "speak", "request_id": "c#1", "text": "Hello.", "issued_epoch": time.time()})
        await relay._command({"type": "speak", "request_id": "c#2", "text": "Old.", "issued_epoch": time.time() - 60})
        await relay._command({"type": "stop", "reason": "x"})
        assert d.spoken == [("c#1", "Hello."), ("STOP", "x")] and relay.dropped_stale == 1
    asyncio.run(go())


class Proc:
    def __init__(self) -> None:
        self.seen: List[Any] = []

    async def process_command(self, text: str, request_id: str = "") -> Dict[str, Any]:
        from backend.core.command_identity import command_utterance
        self.seen.append(command_utterance.get())
        return {"response": f"Heard: {text}"}


def test_engine_answers_the_turn_and_its_line_goes_back_as_text() -> None:
    async def go() -> None:
        s = Session()
        proc = Proc()
        eng = vr.EngineVoiceRelay(s, processor=proc)
        from backend.audio.mac_voice_loop import pcm_f32le_to_wav16
        await eng.handle({"type": "voice_sample", "payload": {"utterance_id": "u", "contamination":
                          {"coherent_fraction": 0.3, "basis": "measured"}, "audio_withheld": "echo_contaminated",
                          "cutoff": {"value": 0.1, "basis": "calibrated"}}})
        await eng.handle({"type": "turn_end", "payload": {"utterance_id": "u", "text": "open mail"}})
        for _ in range(50):
            if s.sent:
                break
            await asyncio.sleep(0.01)
        utt = proc.seen[0]
        assert utt.audio is None and utt.contaminated               # the gate will answer UNCERTAIN
        [frame] = s.sent
        v = frame["voice"]
        assert v["type"] == "speak" and v["text"] == "Heard: open mail" and v["issued_epoch"] > 0
        # a clean sample's audio arrives as WAV
        await eng.handle({"type": "voice_sample", "wav_b64": base64.b64encode(pcm_f32le_to_wav16(pcm())).decode(),
                          "payload": {"utterance_id": "w", "contamination": {"coherent_fraction": 0.0}}})
        await eng.handle({"type": "turn_end", "payload": {"utterance_id": "w", "text": "hi"}})
        for _ in range(50):
            if len(proc.seen) == 2:
                break
            await asyncio.sleep(0.01)
        assert proc.seen[1].audio[:4] == b"RIFF" and not proc.seen[1].contaminated
    asyncio.run(go())


def test_link_down_mid_turn_answers_in_text_and_speaks_nothing_late() -> None:
    async def go() -> None:
        s = Session(up=False)
        eng = vr.EngineVoiceRelay(s, processor=Proc())
        assert await eng._speak("c#1", "x") is False
    asyncio.run(go())


def test_a_barge_in_relayed_from_the_body_stops_the_engine_command() -> None:
    async def go() -> None:
        cc.reset_cancellation_registry()
        cc.reset_heard_ledger()
        eng = vr.EngineVoiceRelay(Session(), processor=Proc())
        eng.loop.heard.sent("cmd1", "cmd1#1", "First sentence.")
        await eng.handle({"type": "barge_in", "payload": {"request_id": "cmd1#1", "heard_text": "First"}})
        assert cc.heard_text("cmd1") == "First"
    asyncio.run(go())


def test_relay_switch(monkeypatch: Any) -> None:
    monkeypatch.setenv("JARVIS_LINK_VOICE_RELAY", "off")
    assert vr.attach_engine(Session()) is None


def test_the_relay_configures_the_real_link_not_only_a_stand_in(monkeypatch: Any) -> None:
    """The relay looks its daemon's methods up by name: one renamed there would quietly send nothing."""
    from backend.audio.echo_calibration import EchoResidual
    from backend.audio.mac_audio_link import AudioDaemonLink

    sent: List[Dict[str, Any]] = []

    async def send(_self: Any, payload: Dict[str, Any], binary: bytes = b"") -> bool:
        sent.append(payload)
        return True
    monkeypatch.setattr(AudioDaemonLink, "send", send)

    async def go() -> None:
        seed = EchoResidual(0.26, 0.07, 8, 2048.0, "Mic")
        body = vr.BodyVoiceRelay(Session(), AudioDaemonLink(),
                                 cutoff=lambda: Cutoff(0.16, "calibrated", echo_residual=seed))
        body.attach()
        await body._from_daemon(Frame(1, 1, {"type": "status", "graph": {"input_device": "Mic"}}))
    asyncio.run(go())
    assert [p["type"] for p in sent] == ["configure"]
    assert sent[0]["config"]["JARVIS_AUDIOD_AEC_SEED_MEAN"] == "0.260000"


def test_double_talk_crosses_the_link_both_ways() -> None:
    """The daemon's decisions and canceller state reach the Engine's loop; a
    held onset's verdict comes back to the Mac's daemon; the Body sends the
    daemon this Mac's echo-only residual seed for its device."""
    from backend.audio.echo_calibration import EchoResidual

    class Link(DaemonLink):
        def __init__(self) -> None:
            super().__init__()
            self._config = lambda: {"JARVIS_AUDIOD_X": "1"}
            self.sent: List[Dict[str, Any]] = []
            self.verdicts: List[Any] = []

        async def send(self, p: Dict[str, Any]) -> bool:
            self.sent.append(p)
            return True

        async def barge_in_verdict(self, bid: str, d: str, who: str = "unknown") -> bool:
            self.verdicts.append((bid, d, who))
            return True

    async def go() -> None:
        s, d = Session(), Link()
        seed = EchoResidual(0.26, 0.07, 8, 2048.0, "Mic")
        body = vr.BodyVoiceRelay(s, d, cutoff=lambda: Cutoff(0.16, "calibrated", echo_residual=seed))
        body.attach()
        assert d._config()["JARVIS_AUDIOD_AEC_SEED_DEVICE"] == "Mic" and d._config()["JARVIS_AUDIOD_X"] == "1"
        await body._from_daemon(Frame(1, 1, {"type": "status", "graph": {"input_device": "Mic"},
                                             "aec": {"mode": "doubletalk", "armed": True}}))
        assert d.sent and d.sent[-1]["config"]["JARVIS_AUDIOD_AEC_SEED_MEAN"] == "0.260000"
        await body._from_daemon(Frame(1, 2, {"type": "status", "graph": {"input_device": "Mic"}}))
        assert len(d.sent) == 1                                          # unchanged: not re-sent
        await body._from_daemon(Frame(1, 3, {"type": "doubletalk", "verdict": "echo", "action": "ignore"}))
        status, dt = s.sent[0]["voice"], s.sent[-1]["voice"]
        assert status["payload"]["aec"]["mode"] == "doubletalk" and dt["type"] == "doubletalk"
        # The Engine: logs and counts them, and answers a held onset over the link.
        engine = vr.EngineVoiceRelay(s, processor=Proc())
        await engine.handle(status)
        await engine.handle(dt)
        assert engine.loop.status()["aec"]["mode"] == "doubletalk"
        assert engine.loop.status()["doubletalk"]["counts"] == {"echo/ignore": 1}
        assert await engine.loop.barge_verdict("b1", "stop", "owner")
        back = s.sent[-1]
        assert back["voice"] == {"type": "barge_in_verdict", "barge_id": "b1", "decision": "stop", "speaker": "owner"}
        body.on_link_frame(back)
        await asyncio.sleep(0.05)
        assert d.verdicts == [("b1", "stop", "owner")]
        await body._command({"type": "barge_in_verdict", "barge_id": "b2", "decision": "maybe"})
        assert d.verdicts == [("b1", "stop", "owner")]                  # only stop | resume
        # What the match heard crosses the link too; an Engine that does not
        # say (an older one), or says something else, is "unknown".
        await body._command({"type": "barge_in_verdict", "barge_id": "b3", "decision": "resume", "speaker": "other"})
        await body._command({"type": "barge_in_verdict", "barge_id": "b4", "decision": "resume"})
        await body._command({"type": "barge_in_verdict", "barge_id": "b5", "decision": "resume", "speaker": "echo"})
        assert d.verdicts[1:] == [("b3", "resume", "other"), ("b4", "resume", "unknown"), ("b5", "resume", "unknown")]
    asyncio.run(go())


class LinkedSession(Session):
    """A session that says, as ``LinkSessionLoop`` does, whether voice can cross."""

    def carries_voice(self) -> bool:
        return self.up


def test_a_link_that_drops_tells_the_engines_loop_its_voice_is_gone() -> None:
    """The Body's daemon is the Engine loop's voice. When the link drops, no
    ``speech_finished`` will ever arrive: the loop went on counting JARVIS as
    speaking, and a reply still being said was never settled."""
    told: List[Any] = []

    class Keeper:
        def hear(self, request_id: str, heard: Any) -> None:
            told.append((request_id, None if heard is None else (heard.text, heard.reason)))

    keeper = Keeper()
    cc.on_voice_end(keeper.hear)

    async def go() -> None:
        cc.reset_cancellation_registry()
        cc.reset_heard_ledger()
        s = LinkedSession()
        eng = vr.EngineVoiceRelay(s, processor=Proc())
        await eng.handle({"type": "turn_end", "payload": {"utterance_id": "u", "text": "open mail"}})
        for _ in range(50):
            if s.sent:
                break
            await asyncio.sleep(0.01)
        key = s.sent[0]["voice"]["request_id"]
        downs: List[str] = []
        handle = eng.loop.handle

        async def counted(kind: str, payload: Dict[str, Any], binary: bytes = b"") -> None:
            if kind == "link_down":
                downs.append(str(payload.get("error")))
            await handle(kind, payload, binary)
        eng.loop.handle = counted                                   # type: ignore[method-assign]
        await eng.handle({"type": "speech_started", "payload": {"request_id": key}})
        assert eng.loop.session_active() == "JARVIS is speaking"
        eng.on_link_state(s, "active", "")                          # still up: nothing to say
        await asyncio.sleep(0.01)
        assert told == []
        s.up = False
        eng.on_link_state(s, "parked", "peer silent")
        eng.on_link_state(s, "disconnected", "")                    # already down: said once
        await asyncio.sleep(0.01)
        assert eng.loop.session_active() != "JARVIS is speaking"
        assert told == [(key.split("#")[0], ("", cc.REASON_VOICE_LOST))]
        assert downs == ["body link parked: peer silent"]           # once, with why
        s.up = True
        eng.on_link_state(s, "active", "")
        s.up = False
        eng.on_link_state(s, "disconnected", "")                    # down again after being up: told again
        await asyncio.sleep(0.01)
        assert len(downs) == 2
    asyncio.run(go())


def test_partial_transcripts_cross_the_link_and_stay_in_the_loops_memory_only() -> None:
    """What crosses: the words so far, as text. What keeps them: the loop
    answering the turn, in RAM, until the turn ends -- never a store."""
    assert "transcript_partial" in vr.FORWARDED

    async def go() -> None:
        s = Session()
        relay = vr.BodyVoiceRelay(s, DaemonLink(), cutoff=lambda: Cutoff(0.1, "calibrated"))
        await relay._from_daemon(Frame(1, 1, {"type": "transcript_partial", "utterance_id": "u", "text": "uh"}))
        [frame] = s.sent
        assert frame["voice"] == {"type": "transcript_partial",
                                  "payload": {"type": "transcript_partial", "utterance_id": "u", "text": "uh"}}
        eng = vr.EngineVoiceRelay(Session(), processor=Proc())
        await eng.handle(frame["voice"])
        assert eng.loop._partials == {"u": "uh"}
        await eng.handle({"type": "turn_end", "payload": {"utterance_id": "u", "text": "uh huh open mail"}})
        for _ in range(50):
            if not eng.loop._partials:
                break
            await asyncio.sleep(0.01)
        assert eng.loop._partials == {}
    asyncio.run(go())

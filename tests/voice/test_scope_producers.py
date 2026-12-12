"""The supervisor's side of the audio scope: the heartbeat, the telemetry
loop paced by policy, Karen's phantom tap behind the same gate, and the
socket frames the cockpit reads."""
from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

import numpy as np
import pytest

from backend.audio import mic_telemetry_bridge as mtb
from backend.audio.mic_telemetry_bridge import MicTelemetryBridge
from backend.core.ouroboros.ui import scope_gate
from backend.core.ouroboros.ui.scope_gate import parse

S = parse({"noise_floor": 0.004, "decay_ms": 400, "heartbeat_ms": 1000, "stale_ms": 3000,
           "scope_max_hz": 20, "history_samples": 64})


class Clock:
    def __init__(self) -> None:
        self.t = 50.0

    def __call__(self) -> float:
        return self.t


class Tap:
    def __init__(self) -> None:
        self.pending = None

    def offer(self, frame, sample_rate=None):
        self.pending = frame
        return True

    def take(self):
        frame, self.pending = self.pending, None
        return frame


class Srv:
    def __init__(self, degraded=False) -> None:
        self.beats, self.levels = [], []
        self.telemetry_degraded = degraded

    def publish_heartbeat(self, state):
        self.beats.append(state)

    def publish_rms(self, level, plane):
        self.levels.append((level, plane))


def _bridge(srv, clock, read=lambda: S):
    return MicTelemetryBridge(server=srv, tap=Tap(), clock=clock, read_settings=read,
                              gate=scope_gate.SilenceGate(read=read, clock=clock))


# -- the heartbeat -------------------------------------------------------------


def test_the_first_heartbeat_goes_at_once_then_on_cadence():
    srv, clock = Srv(), Clock()
    br = _bridge(srv, clock)
    assert br.heartbeat() == "idle"
    clock.t += S.heartbeat_s - 1e-6
    assert br.heartbeat() is None
    clock.t += 2e-6
    assert br.heartbeat() == "idle"
    assert srv.beats == ["idle", "idle"]


def test_a_heartbeat_says_capturing_only_when_frames_arrived():
    srv, clock = Srv(), Clock()
    br = _bridge(srv, clock)
    br.on_mic_frame(np.zeros(16, dtype=np.float32))
    assert br.heartbeat() == "capturing"
    clock.t += S.heartbeat_s
    assert br.heartbeat() == "idle", "a stopped mic still read as capturing"


def test_a_shedding_socket_is_degraded():
    srv, clock = Srv(degraded=True), Clock()
    br = _bridge(srv, clock)
    br.on_mic_frame(np.zeros(16, dtype=np.float32))
    assert br.heartbeat() == "degraded"


def test_no_server_or_no_policy_sends_no_heartbeat():
    assert MicTelemetryBridge(server=None, tap=Tap(), read_settings=lambda: S).heartbeat() is None
    srv = Srv()
    assert _bridge(srv, Clock(), read=lambda: None).heartbeat() is None
    assert srv.beats == []


def test_a_broken_server_never_raises():
    class Broken(Srv):
        def publish_heartbeat(self, state):
            raise OSError("gone")

    assert _bridge(Broken(), Clock()).heartbeat() is None


def test_pump_once_drains_and_beats(monkeypatch):
    srv, clock = Srv(), Clock()
    br = _bridge(srv, clock)
    monkeypatch.setattr(mtb, "ensure_attached", lambda server=None: br)
    br.on_mic_frame(np.full(64, 0.5, dtype=np.float32))
    assert mtb.pump_once(srv) == pytest.approx(1.0)
    assert srv.beats == ["capturing"] and srv.levels == [(pytest.approx(1.0), "user")]


def test_a_silent_room_sends_heartbeats_and_no_levels(monkeypatch):
    srv, clock = Srv(), Clock()
    br = _bridge(srv, clock)
    monkeypatch.setattr(mtb, "ensure_attached", lambda server=None: br)
    for _ in range(100):  # five seconds of a quiet, open mic
        br.on_mic_frame(np.full(64, 0.0005, dtype=np.float32))
        mtb.pump_once(srv)
        clock.t += S.frame_s
    assert srv.levels == []
    assert srv.beats == ["capturing"] * 5


# -- the loop ------------------------------------------------------------------


async def test_the_loop_is_paced_by_policy(monkeypatch):
    pumped, slept = [], []
    monkeypatch.setattr(mtb, "pump_once", lambda server, plane="user": pumped.append(server))

    async def sleep(s):
        slept.append(s)
        if len(slept) == 3:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await mtb.run_telemetry("srv", read=lambda: S, sleep=sleep)
    assert pumped == ["srv"] * 3 and slept == [S.frame_s] * 3


async def test_the_loop_ends_without_a_policy(monkeypatch):
    pumped = []
    monkeypatch.setattr(mtb, "pump_once", lambda server, plane="user": pumped.append(server))
    reads = iter([S, None])
    await mtb.run_telemetry("srv", read=lambda: next(reads), sleep=lambda s: asyncio.sleep(0))
    assert pumped == ["srv"]


def test_the_bootstrap_runs_the_paced_loop():
    src = Path("backend/audio/audio_pipeline_bootstrap.py").read_text(encoding="utf-8")
    assert "run_telemetry(handle.audio_ipc)" in src
    assert "JARVIS_MIC_TELEMETRY_FPS" not in src


# -- Karen's phantom tap -------------------------------------------------------


def test_karens_envelope_goes_through_the_gate(monkeypatch):
    from backend.voice import tts_phantom_tap

    srv = Srv()
    monkeypatch.setattr(mtb, "get_bridge", lambda: type("B", (), {"_server": srv})())

    class Shut:
        def offer(self, level, plane="user"):
            return None

    monkeypatch.setattr(scope_gate, "default_gate", lambda: Shut())
    emit = tts_phantom_tap.default_system_emitter()
    emit(0.8)
    assert srv.levels == [], "Karen's silence or cap was bypassed"

    class Open:
        def offer(self, level, plane="user"):
            return 0.5

    monkeypatch.setattr(scope_gate, "default_gate", lambda: Open())
    emit(0.8)
    assert srv.levels == [(0.5, "system")]


# -- the socket ------------------------------------------------------------------


async def _session(monkeypatch):
    from backend.core.ouroboros.governance.comms.duplex import audio_state_ipc as ipc
    sock = Path(tempfile.mkdtemp(prefix="ovsc")) / "a.sock"
    monkeypatch.setenv("JARVIS_AUDIO_IPC_SOCKET", str(sock))
    got = []
    server = ipc.AudioStateBroadcaster()
    if not await server.start():
        pytest.skip("cannot bind a unix socket here")
    client = ipc.AudioStateClient(on_message=got.append)
    if not await client.connect():
        await server.stop()
        pytest.skip("cannot connect a unix socket here")
    return server, client, got


async def test_a_heartbeat_reaches_the_cockpit(monkeypatch):
    server, client, got = await _session(monkeypatch)
    try:
        server.publish_heartbeat("capturing")
        for _ in range(50):
            if got:
                break
            await asyncio.sleep(0.01)
        assert got and got[0]["type"] == "rms_heartbeat" and got[0]["bridge_state"] == "capturing"
        assert "rms_heartbeat" not in [m.get("type") for m in server._recent], "a heartbeat was kept for replay"
    finally:
        await client.close()
        await server.stop()


async def test_wait_closed_returns_when_the_feed_ends(monkeypatch):
    server, client, _ = await _session(monkeypatch)
    waiter = asyncio.ensure_future(client.wait_closed())
    await asyncio.sleep(0.05)
    assert not waiter.done(), "wait_closed returned while the feed lived"
    await server.stop()
    await asyncio.wait_for(waiter, timeout=2.0)
    assert not client.connected
    await client.close()


async def test_wait_closed_on_a_client_never_connected():
    from backend.core.ouroboros.governance.comms.duplex.audio_state_ipc import AudioStateClient
    await asyncio.wait_for(AudioStateClient().wait_closed(), timeout=1.0)


async def test_cancelling_the_waiter_leaves_the_feed_running(monkeypatch):
    server, client, _ = await _session(monkeypatch)
    try:
        waiter = asyncio.ensure_future(client.wait_closed())
        await asyncio.sleep(0.01)
        waiter.cancel()
        await asyncio.sleep(0.01)
        assert client.connected
    finally:
        await client.close()
        await server.stop()

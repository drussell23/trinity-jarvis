"""The backend's end of the jarvis-audiod channel.

Three layers:

* the framing and key schedule against the SAME vectors the Swift tests assert
  (``JARVISAudioTests/ChannelTests.swift``), so the two implementations cannot
  drift apart;
* the link against a fake daemon written here (handshake, mutual proof,
  refusal, reconnect);
* end to end against the real daemon binary in ``--offline`` mode (simulated
  room, stub models: no speaker, no microphone, no model weights), built from
  this tree's sources before the session's first test
  (``tests/native_products.py``) -- Daniel really renders, the word tracking
  and the stop path are the real ones.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from backend.audio import mac_audio_link as mal
from tests import native_products

pytestmark = pytest.mark.native("jarvis-audiod")

KEY = bytes(range(32))
CN = bytes([1] * 32)
SN = bytes([2] * 32)


def test_shared_vector_matches_the_swift_side() -> None:
    k = mal.session_keys(KEY, CN, SN)
    assert k.client_proof.hex() == "bc4e5217af2f2f221bee589ab7bf7c48e0c53b49baf119dfd70b18b4937c8505"
    assert k.server_proof.hex() == "9abb548b207199ab476afda21f632ad1cbc316fd25a3e4e578b435ce45393315"
    frame = mal.encode({"type": "speak", "text": "hi"}, seq=1, key=k.c2s, binary=b"\x01\x02")
    mac = frame[14:46]
    assert mac.hex() == "8d9dba08882122e6393770df0cd665791826e1404db7470a952387219690882c"


def test_round_trip_and_every_rejection() -> None:
    key = b"\x09" * 32
    f = mal.encode({"type": "speak", "text": "x"}, seq=1, key=key, binary=b"abc")
    body = f[4:]
    got = mal.decode_body(body, key=key, expected_seq=1)
    assert got.type == "speak" and got.binary == b"abc"
    with pytest.raises(mal.WireError, match="sequence"):
        mal.decode_body(body, key=key, expected_seq=2)            # replay
    bad = bytearray(body)
    bad[-1] ^= 0xFF
    with pytest.raises(mal.WireError, match="mac"):
        mal.decode_body(bytes(bad), key=key, expected_seq=1)      # tamper
    plain = mal.encode({"type": "speak"}, seq=0, key=None)[4:]
    with pytest.raises(mal.WireError, match="unauthenticated"):
        mal.decode_body(plain, key=key, expected_seq=1)           # downgrade
    with pytest.raises(mal.WireError, match="during handshake"):
        mal.decode_body(body, key=None, expected_seq=0)


def test_key_file_parses_like_jarviskit(tmp_path: Path) -> None:
    p = tmp_path / "k"
    p.write_text("  0x" + "ab" * 32 + "\n")
    assert mal.load_key(p) == b"\xab" * 32
    p.write_text("ab" * 16)
    with pytest.raises(ValueError):
        mal.load_key(p)
    p.write_text("zz")
    with pytest.raises(ValueError):
        mal.load_key(p)


def test_daemon_config_is_the_one_settings_surface(monkeypatch: pytest.MonkeyPatch) -> None:
    env = {"JARVIS_AUDIOD_PREROLL_FLOOR_MS": "650", "JARVIS_AUDIOD_RUNTIME_DIR": "/x",
           "JARVIS_BARGEIN_COOLDOWN_MS": "400", "JARVIS_UNRELATED": "1", "JARVIS_AUDIOD_EMPTY": " ",
           "JARVIS_VOICE_NAME": "Daniel", "JARVIS_VOICE_LOCALE": "en_gb"}
    # persona() reads os.environ (never `say`, because the locale is declared)
    monkeypatch.setenv("JARVIS_VOICE_NAME", "Daniel")
    monkeypatch.setenv("JARVIS_VOICE_LOCALE", "en_gb")
    cfg = mal.daemon_config(env)
    assert cfg["JARVIS_AUDIOD_PREROLL_FLOOR_MS"] == "650"
    assert cfg["JARVIS_BARGEIN_COOLDOWN_MS"] == "400"          # shared with the host pipeline
    assert "JARVIS_AUDIOD_RUNTIME_DIR" not in cfg                # a boot fact, not a tunable
    assert "JARVIS_UNRELATED" not in cfg and "JARVIS_AUDIOD_EMPTY" not in cfg
    assert cfg["JARVIS_AUDIOD_VOICE_NAME"] == "Daniel"
    assert cfg["JARVIS_AUDIOD_VOICE_LANGUAGE"] == "en-GB"


# ---------------------------------------------------------------------------
# A fake daemon (the server side of the handshake, in Python)
# ---------------------------------------------------------------------------


class FakeDaemon:
    def __init__(self, path: Path, key: bytes, *, prove_wrong: bool = False, busy: bool = False) -> None:
        self.path, self.key, self.prove_wrong, self.busy = path, key, prove_wrong, busy
        self.received: List[mal.Frame] = []
        self.connections = 0
        self.server: Any = None
        self.writers: List[asyncio.StreamWriter] = []

    async def start(self) -> None:
        self.server = await asyncio.start_unix_server(self._client, path=str(self.path))

    async def stop(self) -> None:
        for w in self.writers:
            w.close()
        self.server.close()
        await self.server.wait_closed()

    async def _client(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        self.connections += 1
        self.writers.append(w)
        try:
            hello = await mal.read_frame(r, key=None, expected_seq=0, limit=1 << 20)
            cn = bytes.fromhex(hello.payload["client_nonce"])
            sn = os.urandom(32)
            w.write(mal.encode({"type": "challenge", "proto": mal.PROTOCOL, "server_nonce": sn.hex()}, seq=0, key=None))
            auth = await mal.read_frame(r, key=None, expected_seq=0, limit=1 << 20)
            keys = mal.session_keys(self.key, cn, sn)
            assert hmac.compare_digest(bytes.fromhex(auth.payload["proof"]), keys.client_proof)
            proof = b"\x00" * 32 if self.prove_wrong else keys.server_proof
            seq = 1
            w.write(mal.encode({"type": "authenticated", "server_proof": proof.hex()}, seq=seq, key=keys.s2c))
            seq += 1
            if self.busy:
                w.write(mal.encode({"type": "busy", "reason": "another backend"}, seq=seq, key=keys.s2c))
                await w.drain()
                return
            w.write(mal.encode({"type": "status", "state": "listening"}, seq=seq, key=keys.s2c))
            seq += 1
            await w.drain()
            recv = 1
            while True:
                f = await mal.read_frame(r, key=keys.c2s, expected_seq=recv, limit=1 << 20)
                recv += 1
                self.received.append(f)
        except (asyncio.IncompleteReadError, ConnectionError):
            return


def _short_dir() -> Path:
    # Unix socket paths are limited to 104 bytes on macOS.
    return Path(tempfile.mkdtemp(prefix="s5", dir="/tmp" if Path("/tmp").is_dir() else None))


@pytest.fixture()
def rundir() -> Any:
    d = _short_dir()
    (d / "channel.key").write_text(KEY.hex())
    yield d
    shutil.rmtree(d, ignore_errors=True)


def test_link_authenticates_configures_and_sends_commands(rundir: Path) -> None:
    async def go() -> None:
        fake = FakeDaemon(rundir / "audiod.sock", KEY)
        await fake.start()
        link = mal.AudioDaemonLink(path=rundir / "audiod.sock", config=lambda: {"JARVIS_AUDIOD_X": "1"})
        statuses: List[Dict[str, Any]] = []
        link.on("status", lambda f: statuses.append(f.payload))
        await link.start()
        assert await link.wait_connected(3)
        assert await link.speak("req-1", "Good evening.")
        assert await link.barge_in_verdict("b1", "resume")
        assert await link.barge_in_verdict("b2", "resume", mal.BARGE_SPEAKER_OTHER)
        with pytest.raises(ValueError):
            await link.barge_in_verdict("b1", "maybe")
        with pytest.raises(ValueError):
            await link.barge_in_verdict("b1", "resume", "echo")
        await asyncio.sleep(0.2)
        types = [f.type for f in fake.received]
        assert types[:4] == ["configure", "speak", "barge_in_verdict", "barge_in_verdict"]
        # What the match heard travels with the verdict; unsaid is "unknown".
        assert [f.payload["speaker"] for f in fake.received[2:4]] == ["unknown", "other"]
        assert fake.received[0].payload["config"] == {"JARVIS_AUDIOD_X": "1"}
        assert statuses and statuses[0]["state"] == "listening"
        await link.close()
        await fake.stop()
    asyncio.run(go())


def test_a_daemon_that_cannot_prove_the_key_is_refused(rundir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVIS_AUDIOD_LINK_BACKOFF_BASE_S", "0.02")
    monkeypatch.setenv("JARVIS_AUDIOD_LINK_BACKOFF_CAP_S", "0.05")

    async def go() -> None:
        fake = FakeDaemon(rundir / "audiod.sock", KEY, prove_wrong=True)
        await fake.start()
        link = mal.AudioDaemonLink(path=rundir / "audiod.sock", config=dict)
        await link.start()
        assert not await link.wait_connected(0.6)
        assert link.stats.refused >= 1 and "prove" in link.stats.last_error
        assert fake.connections >= 2                            # it keeps trying, with backoff
        assert not await link.speak("r", "x")                   # never sent to an unproven peer
        await link.close()
        await fake.stop()
    asyncio.run(go())


def test_busy_is_a_refusal_and_commands_are_not_queued(rundir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVIS_AUDIOD_LINK_BACKOFF_BASE_S", "0.02")
    monkeypatch.setenv("JARVIS_AUDIOD_LINK_BACKOFF_CAP_S", "0.05")

    async def go() -> None:
        fake = FakeDaemon(rundir / "audiod.sock", KEY, busy=True)
        await fake.start()
        link = mal.AudioDaemonLink(path=rundir / "audiod.sock", config=dict)
        downs: List[str] = []
        link.on("link_down", lambda f: downs.append(f.payload.get("error", "")))
        await link.start()
        await asyncio.sleep(0.5)
        assert link.stats.refused >= 1 and any("busy" in d for d in downs)
        await link.close()
        await fake.stop()
    asyncio.run(go())


def test_no_daemon_backs_off_without_raising(rundir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVIS_AUDIOD_LINK_BACKOFF_BASE_S", "0.02")
    monkeypatch.setenv("JARVIS_AUDIOD_LINK_BACKOFF_CAP_S", "0.05")

    async def go() -> None:
        link = mal.AudioDaemonLink(path=rundir / "audiod.sock", config=dict)
        await link.start()
        assert not await link.wait_connected(0.3)
        assert "FileNotFoundError" in link.stats.last_error or "Connection" in link.stats.last_error
        assert not link.connected
        await link.close()
    asyncio.run(go())


# ---------------------------------------------------------------------------
# End to end: the real daemon, offline
# ---------------------------------------------------------------------------


def _binary() -> Path:
    return native_products.product("jarvis-audiod")


def _daniel_installed(binary: Path) -> bool:
    out = subprocess.run([str(binary), "voices", "--json"], capture_output=True, text=True, timeout=30)
    return out.returncode == 0


def _start_offline_daemon(rundir: Path, *, parent: Optional[int] = None) -> subprocess.Popen:
    """The real daemon, offline, in *rundir*, bound to *parent* (default: this
    test process): it leaves when that process does, by any route -- a test
    killed by pytest-timeout (``os._exit``) runs no teardown, and an unbound
    daemon outlived it, reparented to launchd (2026-11-14: one found running
    44 minutes after its test timed out)."""
    from backend.core.owned_process import bound_to
    if sys.platform != "darwin":
        pytest.skip("the daemon is macOS-only")
    binary = _binary()
    if not _daniel_installed(binary):
        pytest.skip("Daniel is not installed on this Mac")
    key = rundir / "channel.key"
    if key.exists():
        key.unlink()
    env = bound_to(dict(os.environ, JARVIS_AUDIOD_RUNTIME_DIR=str(rundir), JARVIS_AUDIOD_HEARTBEAT_MS="200"),
                   parent=parent)
    with open(rundir / "daemon.log", "w") as log:
        proc = subprocess.Popen([str(binary), "run", "--offline"], env=env, stdout=log, stderr=subprocess.STDOUT)
    deadline = time.monotonic() + 20
    while not (rundir / "audiod.sock").exists() and time.monotonic() < deadline:
        if proc.poll() is not None:
            break
        time.sleep(0.05)
    if not (rundir / "audiod.sock").exists():
        proc.kill()
        proc.wait()
        pytest.fail("daemon did not start: " + (rundir / "daemon.log").read_text())
    return proc


@pytest.fixture()
def offline_daemon(rundir: Path) -> Any:
    proc = _start_offline_daemon(rundir)
    yield rundir, proc
    proc.send_signal(signal.SIGTERM)
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def test_the_daemon_leaves_when_its_declared_parent_dies(rundir: Path) -> None:
    """The guarantee the fixture rests on, on the real binary: SIGKILL the
    declared parent (no teardown can run) and the daemon stops itself."""
    stand_in = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    proc = None
    try:
        proc = _start_offline_daemon(rundir, parent=stand_in.pid)
        assert proc.poll() is None
        stand_in.kill()
        stand_in.wait()
        code = proc.wait(timeout=float(os.environ.get("JARVIS_TEST_PARENT_EXIT_BUDGET_S", "15")))
        assert code == 0
        assert "declared parent" in (rundir / "daemon.log").read_text()
    finally:
        if stand_in.poll() is None:
            stand_in.kill()
            stand_in.wait()
        if proc is not None and proc.poll() is None:
            proc.kill()
            proc.wait()


def _collect(link: mal.AudioDaemonLink) -> List[mal.Frame]:
    got: List[mal.Frame] = []
    link.on("*", got.append)
    return got


async def _wait_armed(link: mal.AudioDaemonLink, got: List[mal.Frame], timeout: float = 10) -> None:
    """Until the daemon reports the echo canceller converged (measured on the
    playback in progress) -- before then it holds onsets during playback."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if any(f.type == "status" and (f.payload.get("aec") or {}).get("armed") for f in got):
            return
        await link.request_status()
        await asyncio.sleep(0.25)
    raise AssertionError("the canceller never armed: " + str([f.payload.get("aec") for f in got if f.type == "status"]))


async def _wait_for(got: List[mal.Frame], kind: str, timeout: float) -> mal.Frame:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        for f in got:
            if f.type == kind:
                return f
        await asyncio.sleep(0.02)
    raise AssertionError(f"no {kind} within {timeout}s; saw {[f.type for f in got]}")


def test_daniel_speaks_and_a_stop_reports_the_words_heard(offline_daemon: Any) -> None:
    rundir, proc = offline_daemon

    async def go() -> None:
        link = mal.AudioDaemonLink(path=rundir / "audiod.sock", config=dict)
        got = _collect(link)
        await link.start()
        assert await link.wait_connected(10)
        status = await _wait_for(got, "status", 5)
        assert status.payload["protocol"] == mal.PROTOCOL and status.payload["mode"] == "offline"
        assert status.payload["voice"]["name"] == "Daniel"
        text = "Good evening, sir. The quarterly figures are ready for your review."
        await link.speak("r1", text)
        await _wait_for(got, "speech_started", 10)
        await asyncio.sleep(1.2)
        await link.stop(reason="test")
        stopped = await _wait_for(got, "speech_stopped", 5)
        p = stopped.payload
        assert p["request_id"] == "r1"
        assert p["heard_text"] and text.startswith(p["heard_text"]) and len(p["heard_text"]) < len(text)
        assert p["heard_char_range"] == [0, len(p["heard_text"])]
        assert p["stop_latency_ms"] < 20
        await link.close()
    asyncio.run(go())


def test_a_finished_line_says_how_long_its_renders_waited_to_be_scheduled(offline_daemon: Any) -> None:
    """Every rendered buffer carries the moment the synthesizer handed it
    over, so ``speech_finished`` reports a real wait (never none, never more
    than the line itself), and splits any gap between the queue and the
    synthesizer -- the evidence live fix #7 needs before touching a queue."""
    rundir, proc = offline_daemon

    async def go() -> None:
        link = mal.AudioDaemonLink(path=rundir / "audiod.sock", config=dict)
        got = _collect(link)
        await link.start()
        assert await link.wait_connected(10)
        await link.speak("w1", "Certainly, sir.")
        finished = await _wait_for(got, "speech_finished", 15)
        p = finished.payload
        q = mal.playback_quality(p)
        assert set(q) == set(mal.PLAYBACK_WIRE.values()), p        # all six, each a finite number
        assert 0 < q["queue_wait_max_ms"] < q["played_ms"], p
        assert abs(q["gap_queued_ms"] + q["gap_render_ms"] - q["gap_ms"]) < 1e-6, p
        await link.close()
    asyncio.run(go())


def test_barge_in_over_daniel_is_word_precise_and_the_sample_is_marked_contaminated(offline_daemon: Any) -> None:
    rundir, proc = offline_daemon

    async def go() -> None:
        link = mal.AudioDaemonLink(path=rundir / "audiod.sock", config=dict)
        got = _collect(link)
        await link.start()
        assert await link.wait_connected(10)
        await link.speak("r2", "Certainly sir. I have three meetings on your calendar tomorrow, the first at nine "
                               "with the design team, and the second at noon with finance.")
        await _wait_for(got, "speech_started", 10)
        await _wait_armed(link, got)
        await link._send({"type": "test_inject_speech", "seconds": 1.2, "amplitude": 0.1})
        start = await _wait_for(got, "speech_start", 5)
        assert start.payload["during_playback"] is True
        # Daniel is stopped AT ONCE -- no verdict is awaited for that.
        barge = await _wait_for(got, "barge_in", 5)
        b = barge.payload
        assert b["request_id"] == "r2" and b["utterance_id"] == start.payload["utterance_id"]
        assert b["heard_text"] and b["word_index"] is not None
        assert b["silenced_latency_ms"] < 20 and b["stop_latency_ms"] < 20
        cand = await _wait_for(got, "barge_in_candidate", 5)
        assert cand.payload["tap"] == "processed" and len(cand.binary) > 0
        assert cand.payload["barge_id"] == b["barge_id"]
        sample = await _wait_for(got, "voice_sample", 10)
        c = sample.payload["contamination"]
        assert sample.payload["tap"] == "raw" and sample.payload["sample_rate"] == 16000
        assert len(sample.binary) == 4 * sample.payload["samples"]
        # Daniel stopped at the trigger, so only the pre-roll overlaps him: the
        # echo is a fraction of the segment, but it is measured, never zero.
        assert c["basis"] == "measured", c
        assert c["overlap_ms"] > 0, c
        assert c["coherent_fraction"] > 0.02, c
        # Daniel was stopped inside the utterance: the daemon marks where the
        # raw audio is clean of him (after his echo path).
        assert 0 < sample.payload["clean_from_sample"] < sample.payload["samples"], sample.payload
        assert sample.payload["clean_ms"] > 0
        turn = await _wait_for(got, "turn_end", 5)
        assert turn.payload["overlapped_playback"] is True
        types = [f.type for f in got]
        assert types.index("voice_sample") < types.index("turn_end")     # audio before the command
        assert "barge_in_rejected" not in types                           # Daniel never comes back
        await link.close()
    asyncio.run(go())


@pytest.mark.parametrize("decision", ["stop", "resume"])
def test_an_undecided_onset_waits_for_the_speaker_match(offline_daemon: Any, decision: str) -> None:
    """Cold start (nothing learned yet): an onset during playback is HELD --
    Daniel keeps speaking -- and offered with ``stop: pending``. Only a
    ``barge_in_verdict: stop`` stops him and opens the held onset's turn."""
    rundir, proc = offline_daemon

    async def go() -> None:
        link = mal.AudioDaemonLink(path=rundir / "audiod.sock", config=dict)
        got = _collect(link)
        await link.start()
        assert await link.wait_connected(10)
        await link.speak("r3", "Certainly sir. I have three meetings on your calendar tomorrow, the first at nine "
                               "with the design team, and the second at noon with finance.")
        await _wait_for(got, "speech_started", 10)
        await link._send({"type": "test_inject_speech", "seconds": 1.0, "amplitude": 0.1})
        cand = await _wait_for(got, "barge_in_candidate", 5)
        p = cand.payload
        assert p["stop"] == "pending" and p["doubletalk"]["verdict"] == "unknown", p
        assert p["doubletalk"]["action"] == "verify" and p["utterance_id"] == p["barge_id"] and cand.binary
        dt = await _wait_for(got, "doubletalk", 2)
        assert dt.payload["verdict"] == "unknown"
        await asyncio.sleep(0.3)
        types = [f.type for f in got]
        assert "barge_in" not in types and "speech_start" not in types      # held: Daniel goes on
        await link.barge_in_verdict(p["barge_id"], decision)
        if decision == "stop":
            barge = await _wait_for(got, "barge_in", 5)
            assert barge.payload["decided_by"] == "speaker_match" and barge.payload["request_id"] == "r3"
            start = await _wait_for(got, "speech_start", 5)
            assert start.payload["utterance_id"] == p["barge_id"]
            assert start.payload["doubletalk"]["action"] == "verified"
        else:
            await asyncio.sleep(0.8)
            types = [f.type for f in got]
            assert "barge_in" not in types and "speech_start" not in types
        # A verdict for nothing pending is refused, never acted on.
        await link.barge_in_verdict("no-such-barge", "stop")
        err = await _wait_for(got, "error", 5)
        assert err.payload["code"] == "unknown_barge_in"
        await link.close()
    asyncio.run(go())


def test_one_controller_at_a_time_and_a_wrong_key_is_refused(offline_daemon: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    rundir, proc = offline_daemon
    monkeypatch.setenv("JARVIS_AUDIOD_LINK_BACKOFF_BASE_S", "0.05")
    monkeypatch.setenv("JARVIS_AUDIOD_LINK_BACKOFF_CAP_S", "0.1")

    async def go() -> None:
        first = mal.AudioDaemonLink(path=rundir / "audiod.sock", config=dict)
        await first.start()
        assert await first.wait_connected(10)
        second = mal.AudioDaemonLink(path=rundir / "audiod.sock", config=dict)
        await second.start()
        await asyncio.sleep(0.6)
        assert not second.connected and second.stats.refused >= 1      # busy: the first is alive
        await second.close()
        wrong = rundir / "wrong.key"
        wrong.write_text("cd" * 32)
        intruder = mal.AudioDaemonLink(path=rundir / "audiod.sock", key_file=wrong, config=dict)
        await intruder.start()
        assert not await intruder.wait_connected(0.6)
        await intruder.close()
        assert first.connected                                           # the controller kept its seat
        await first.close()
    asyncio.run(go())


def test_a_second_daemon_on_the_same_socket_exits_75(offline_daemon: Any) -> None:
    rundir, proc = offline_daemon
    env = dict(os.environ, JARVIS_AUDIOD_RUNTIME_DIR=str(rundir))
    out = subprocess.run([str(_binary()), "run", "--offline"], env=env, capture_output=True, text=True, timeout=60)
    assert out.returncode == 75, out.stderr
    assert proc.poll() is None                                          # the first one is untouched


def test_end_to_end_a_spoken_reply_is_cut_where_the_user_talked_over_it(offline_daemon: Any,
                                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    """The whole Phase B chain against the real daemon: a command's reply is
    voiced by Daniel sentence by sentence through the daemon, the user talks
    over it, the daemon stops him at once, and the command's record is what
    was HEARD -- the finished sentences plus the words of the cut one."""
    rundir, proc = offline_daemon
    from backend.audio import mac_voice_loop as mvl
    from backend.audio.mac_voice_loop import install
    # The utterance holder and the barge-in match pull in the speaker-
    # verification stack, whose native audio threads outlive the test
    # process; both have their own tests (test_mac_voice_loop, the gate's).
    monkeypatch.setattr(mvl.VoiceLoop, "_deposit", lambda self, utt: None)
    # No paid lane in this test: the loop's first-turn warm-up would read
    # DoubleWord's model catalog for the two brains, and the reply here is
    # the processor's, not a brain's.
    from backend.core import voice_brain_lane as lane
    monkeypatch.setattr(lane, "lane_decision", lambda: lane.LaneDecision(False, "test: no paid lane"))

    async def owner(audio: Any) -> None:
        return None                                        # "not decisive": the turn proceeds
    from backend.core import command_cancel as cc
    from backend.core.command_identity import command_voice

    cc.reset_cancellation_registry()
    cc.reset_heard_ledger()
    sentences = ["Certainly.", "I have three meetings on your calendar tomorrow, the first at nine "
                 "with the design team, the second at noon with finance, and the third at four with "
                 "the board, which will run until six."]
    results: List[Dict[str, Any]] = []

    class Proc:
        async def process_command(self, text: str, request_id: str = "") -> Dict[str, Any]:
            sink = command_voice.get()
            with cc.cancel_scope(request_id) as stop:
                for s in sentences:
                    await sink(s, "reply")
                for _ in range(1500):                      # until the reply has been heard or stopped
                    if stop.cancelled:
                        break
                    await asyncio.sleep(0.01)
                r = {"interrupted": stop.cancelled, "spoken": True,
                     "response": cc.heard_text(request_id, " ".join(sentences))}
            results.append(r)
            return r

    async def go() -> None:
        link = mal.AudioDaemonLink(path=rundir / "audiod.sock", config=dict)
        got = _collect(link)
        vl = install(link, processor=Proc(), matcher=owner)
        await link.start()
        assert await link.wait_connected(10)
        await vl.handle("turn_end", {"utterance_id": "seed", "text": "jarvis, what's on tomorrow"})
        await _wait_for(got, "speech_finished", 10)          # "Certainly." heard whole
        await _wait_armed(link, got)                          # into the second sentence, canceller converged
        await link._send({"type": "test_inject_speech", "seconds": 0.8, "amplitude": 0.1})
        await _wait_for(got, "barge_in", 5)
        for _ in range(1600):
            if results:
                break
            await asyncio.sleep(0.01)
        [r] = results
        assert r["interrupted"] is True, ([(f.type, f.payload.get("request_id")) for f in got
                                           if f.type not in ("heartbeat", "pong")], vl.turns)
        heard = r["response"]
        assert heard.startswith("Certainly. I have")          # the first sentence whole, then words of the second
        assert len(heard) < len(" ".join(sentences))
        await link.close()
    asyncio.run(go())

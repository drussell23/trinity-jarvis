"""JARVIS's side of jarvis-sightd (backend/vision/sight_daemon.py), against the real program.

Run ``--offline``: its source captures nothing, so no screen is read and no permission is asked.
What only a real capture can bring about (a refused permission, the user's stop) is said to the
stream as the daemon says it.
"""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import signal
import tempfile
import types
from pathlib import Path

import pytest

from backend.core import capture_gate
from backend.vision import capture_scope, sight_daemon as sd
from tests import native_products

ROOT = Path(__file__).resolve().parents[2]
STATES = {"starting": 1, "active": 2, "inactive": 3, "user_stopped": 4, "permission_denied": 5,
          "stopped_error": 6, "stopped": 7}
NATIVE = pytest.mark.native("jarvis-sightd")


def config(**over):
    return types.SimpleNamespace(**{"shm_name": "/none", "display_id": 0, "target_fps": 30, "skip_idle_frames": True,
                                    "content_timeout_ms": 500, "capture_scope": ["com.apple.finder"],
                                    "scope_except_windows": [], **over})


@pytest.fixture
def fast(monkeypatch):
    """The policy's numbers, with the waits a test would sit through made short."""
    real = sd.setting
    short = {"restart_base_ms": 1, "restart_cap_ms": 2, "heartbeat_ms": 50}
    monkeypatch.setattr(sd, "setting", lambda name: short.get(name) or real(name))
    return short


@pytest.fixture
def daemon(fast):
    folder = Path(tempfile.mkdtemp(prefix="sd-", dir="/tmp"))      # a Unix socket's path is short
    made = sd.SightDaemon(folder=folder / "run", binary=native_products.product("jarvis-sightd"), offline=True)
    yield made
    made.stop()
    shutil.rmtree(folder, ignore_errors=True)


def stream(daemon, **over):
    return sd.RemoteStream(daemon, STATES, 0, config(**over))


# -- with the real program -----------------------------------------------------------------------------

@NATIVE
def test_a_stream_starts_changes_its_scope_and_stops(daemon):
    one = stream(daemon)
    assert not one.is_active()
    assert one.capturable_applications() == []                    # offline: nothing runs there
    assert one.start(), one.last_error()
    assert one.is_active() and one.stream_state() == STATES["active"]
    first = one.set_scope(["com.apple.terminal"], [], 500)
    one.quarantine()
    second = one.set_scope(["com.apple.finder"], [7], 500)
    assert 0 < first < second
    assert one.set_frame_rate(15, 500)
    one.stop()
    assert not one.is_active() and one.stream_state() == STATES["stopped"]
    assert daemon.status()["streams"] == 0


@NATIVE
def test_the_scope_keepers_own_functions_run_on_it(daemon, monkeypatch):
    extension = types.SimpleNamespace(ring_layout=lambda: {"states": STATES})
    monkeypatch.setattr(sd.RemoteStream, "capturable_applications",
                        lambda self: [("com.apple.finder", 11), ("com.nobody.named", 12)])
    one, scope = capture_scope.scoped_stream(sd.Capture(daemon, extension), 0, config(capture_scope=[]))
    assert scope == {("com.apple.finder", 11)} and one.get_config().capture_scope == ["com.apple.finder"]
    assert one.start(), one.last_error()
    one.stop()


@NATIVE
def test_streams_share_one_daemon_and_the_limit_is_said(daemon):
    streams = [stream(daemon) for _ in range(sd.setting("max_streams"))]
    pid = daemon.status()["pid"]
    with pytest.raises(sd.Unavailable, match="no more"):
        stream(daemon)
    assert daemon.status() == {"state": "RUNNING", "pid": pid, "streams": len(streams)}
    streams[0].stop()
    stream(daemon).stop()


@NATIVE
def test_a_killed_daemon_ends_its_streams_and_the_next_one_starts_it_again(daemon):
    one = stream(daemon)
    assert one.start()
    pid = daemon.status()["pid"]
    os.kill(pid, signal.SIGKILL)
    with one._changed:
        assert one._changed.wait_for(lambda: not one.is_active(), 20)
    assert one.set_scope(["a"], [], 100) == 0 and not one.set_frame_rate(5, 100) and not one.start()
    assert "gone" in one.last_error() and one.stream_state() == STATES["stopped_error"]
    with pytest.raises(RuntimeError, match="gone"):
        one.capturable_applications()
    one.stop()
    two = stream(daemon)
    assert two.start() and daemon.status()["pid"] != pid


@NATIVE
def test_many_asking_at_once_start_one(daemon):
    async def all_at_once():
        await asyncio.gather(*(daemon._up() for _ in range(4)))
    daemon._run(all_at_once())
    assert len(daemon._restarts.starts) == 1


@NATIVE
def test_its_folder_is_this_users_alone_and_it_ends_when_told(daemon):
    daemon.ensure()
    assert daemon.folder.stat().st_mode & 0o777 == 0o700
    process = daemon._proc
    daemon.stop()
    assert process.poll() == 0 and daemon.status()["state"] == "NOT_RUNNING"


@NATIVE
def test_one_that_cannot_serve_says_why_and_is_not_started_for_ever(daemon, fast):
    daemon.folder.mkdir(parents=True)
    (daemon.folder / "channel.key").write_text("not a key")
    fast["crash_loop_limit"] = 2
    for _ in range(2):
        with pytest.raises(sd.Unavailable, match="78: its channel key"):
            daemon.ensure()
    with pytest.raises(sd.Unavailable, match="crash loop"):
        daemon.ensure()


def test_the_folder_is_closed_to_others_before_the_daemon_runs(fast):
    folder = Path(tempfile.mkdtemp(prefix="sd-", dir="/tmp"))
    made = sd.SightDaemon(folder=folder / "run", binary=Path("/usr/bin/true"))
    try:
        made._spawn().wait()
        assert made.folder.stat().st_mode & 0o777 == 0o700
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def test_a_program_that_is_not_there_is_said(fast):
    folder = Path(tempfile.mkdtemp(prefix="sd-", dir="/tmp"))
    made = sd.SightDaemon(folder=folder / "run", binary=folder / "nothing")
    try:
        with pytest.raises(sd.Unavailable, match="could not be started"):
            made.ensure()
    finally:
        made.stop()
        shutil.rmtree(folder, ignore_errors=True)


# -- what the daemon says --------------------------------------------------------------------------------

class Told:
    """A daemon that writes down what it is told; *answers* says what comes back."""

    def __init__(self, answers=None):
        self.told, self.answers, self.up = [], answers or {}, True

    def ensure(self): pass

    def adopt(self, stream, ring):
        self.stream = stream
        return ring + "#1"

    def forget(self, name): self.told.append(("forget", {}))

    def tell(self, name, request, body):
        self.told.append((request, dict(body)))
        for said in self.answers.get(request, [{"type": "state", "state": "EXT_READY"}] if request == "open" else []):
            self.stream.heard(said(body) if callable(said) else said)
        return self.up


def state(name, change=0, epoch=0, **more):
    return {"type": "state", "state": name, "change": change, "epoch": epoch, **more}


def test_everything_the_daemon_requires_is_sent(fast):
    told = Told({"start": [state("STREAMING_LIVE", 1, 4)]})
    one = sd.RemoteStream(told, STATES, 42, config(display_id=7, scope_except_windows=[9]))
    assert one.start()
    (opened, plan), (started, body) = told.told
    assert (opened, started) == ("open", "start")
    assert plan == {"ring": "/none", "window": 42, "display": 7, "fps": 30, "skip_idle_frames": True,
                    "list_timeout_ms": 500, "change_timeout_ms": capture_scope.setting("update_timeout_ms"),
                    "events": None}
    assert body == {"scope": {"applications": ["com.apple.finder"], "except_windows": [9]}, "limits": sd._limits(),
                    "change": 1}


def test_an_earlier_changes_confirmation_is_not_taken_for_the_newer_ones(fast):
    fast["reply_timeout_ms"] = 60
    told = Told({"start": [state("STREAMING_LIVE", 1, 1)], "scope": [state("STREAMING_SEEKING_SEED", 1, 2)]})
    one = sd.RemoteStream(told, STATES, 0, config())
    assert one.start()
    assert one.set_scope(["b"], [], 1) == 0                       # confirmed: change 1, not this one (2)
    assert "no answer to scope" in one.last_error()
    told.answers["scope"] = [state("STREAM_APPLYING", 3, 2), state("STREAMING_SEEKING_SEED", 3, 5)]
    assert one.set_scope(["c"], [], 1) == 5


@pytest.mark.parametrize("reason, ends_as", [(reason, name) for reason, (name, _words) in sd.REASONS.items()])
def test_each_reason_is_the_rings_own_word_for_it(fast, reason, ends_as):
    told = Told({"start": [state("STREAM_APPLYING"), state("FAILED", reason=reason)]})
    one = sd.RemoteStream(told, STATES, 0, config())
    assert not one.start() and not one.is_active()
    assert one.stream_state() == STATES[ends_as] and one.last_error() == sd.REASONS[reason][1]


def test_the_users_stop_and_a_refused_permission_are_never_answered_by_starting_again():
    from backend.vision import stream_liveness

    never = {reason for reason, (name, _words) in sd.REASONS.items() if name in stream_liveness.TERMINAL}
    assert never == {"USER_STOPPED", "TCC_PERMISSION_MISSING"}


def test_both_sides_have_the_same_reasons_and_states():
    source = (ROOT / "JARVIS-Apple/JARVISKit/Sources/JARVISSight/Lifecycle.swift").read_text(encoding="utf-8")
    body = source[source.index("enum SightReason"):]
    assert set(re.findall(r'case \w+ = "(\w+)"', body[:body.index("\n}")])) == set(sd.REASONS)
    service = (ROOT / "JARVIS-Apple/JARVISKit/Sources/JARVISSight/SightService.swift").read_text(encoding="utf-8")
    assert sd._RUNNING | {"EXT_READY", "FAILED"} == set(re.findall(r'"((?:EXT|STREAM|STREAMING)_\w+|FAILED)"', service))


def test_when_macos_does_not_say_what_runs_no_scope_is_made_up(fast):
    told = Told({"applications": [{"type": "applications", "applications": None}]})
    one = sd.RemoteStream(told, STATES, 0, config())
    with pytest.raises(RuntimeError, match="did not say"):
        one.capturable_applications()
    told.answers["applications"] = [{"type": "applications", "applications": [["a.b", 3]]}]
    assert one.capturable_applications() == [("a.b", 3)]


def test_a_refused_rate_is_a_refusal_and_does_not_stick(fast):
    told = Told({"rate": [{"type": "refused", "request": "rate", "why": "fps is missing or unusable"}]})
    one = sd.RemoteStream(told, STATES, 0, config())
    assert not one.set_frame_rate(0, 1) and "fps" in one.last_error()
    told.answers["rate"] = [{"type": "rate", "fps": 9, "taken": False}]
    assert not one.set_frame_rate(9, 1)
    told.answers["rate"] = [{"type": "rate", "fps": 9, "taken": True}]
    assert one.set_frame_rate(9, 1)


def test_an_answer_to_an_earlier_request_does_not_answer_a_later_one(fast):
    fast["reply_timeout_ms"] = 60
    told = Told({"rate": [{"type": "rate", "fps": 9, "taken": True}]})
    one = sd.RemoteStream(told, STATES, 0, config())
    assert one.set_frame_rate(9, 1)
    told.answers["rate"] = []
    assert not one.set_frame_rate(12, 1) and "no answer to rate" in one.last_error()


def test_a_stream_whose_daemon_takes_no_requests_is_over(fast):
    told = Told({"start": [state("STREAMING_LIVE", 1, 1)]})
    one = sd.RemoteStream(told, STATES, 0, config())
    assert one.start() and one.is_active()
    told.up = False
    assert not one.set_frame_rate(9, 1)
    assert not one.is_active() and "does not take requests" in one.last_error()


def test_a_stopped_stream_is_over_even_when_the_daemon_never_answers(fast):
    fast["reply_timeout_ms"] = 60
    told = Told({"start": [state("STREAMING_LIVE", 1, 1)]})
    one = sd.RemoteStream(told, STATES, 0, config())
    assert one.start()
    one.stop()
    assert not one.is_active() and told.told[-1][0] == "forget"


def test_it_starts_under_the_configuration_given_last(fast):
    told = Told({"start": [state("STREAMING_LIVE", 1, 1)]})
    one = sd.RemoteStream(told, STATES, 0, config())
    one.update_config(config(capture_scope=["a.later.app"]))
    assert one.start() and told.told[-1][1]["scope"]["applications"] == ["a.later.app"]


def test_while_sight_is_paused_no_stream_is_opened_or_started(fast, monkeypatch):
    told = Told()
    one = sd.RemoteStream(told, STATES, 0, config())

    def paused(site):
        raise capture_gate.CapturePaused(site)
    monkeypatch.setattr(capture_gate, "may_capture", paused)
    with pytest.raises(capture_gate.CapturePaused):
        one.start()
    with pytest.raises(capture_gate.CapturePaused):
        sd.RemoteStream(told, STATES, 0, config())
    assert [name for name, _body in told.told] == ["open"]


def test_a_picture_taken_now_is_asked_for_and_not_waited_for_and_never_while_paused(fast, monkeypatch):
    told, asked = Told(), []
    one = sd.RemoteStream(told, STATES, 0, config())
    monkeypatch.setattr(capture_gate, "may_capture", asked.append)
    assert one.take_now() is None
    assert told.told[-1] == ("take_now", {}) and asked == [sd.SITE]

    def paused(site):
        raise capture_gate.CapturePaused(site)
    monkeypatch.setattr(capture_gate, "may_capture", paused)
    with pytest.raises(capture_gate.CapturePaused):
        one.take_now()
    assert [name for name, _body in told.told] == ["open", "take_now"]


@NATIVE
def test_the_daemon_takes_the_request_only_of_a_live_stream_and_the_stream_stays_live(daemon):
    one = stream(daemon)
    one.take_now()                                            # not started: refused there, and nothing ends
    assert one.start()
    one.take_now()
    assert one.set_frame_rate(24, 500) and one.is_active()
    one.stop()


def test_a_setting_the_policy_does_not_give_starts_nothing(monkeypatch):
    from backend.core import policy_file

    monkeypatch.setattr(policy_file, "section", lambda name: {"capture": {"daemon": {}}})
    with pytest.raises(RuntimeError, match=r"daemon\.max_streams"):
        sd.setting("max_streams")
    with pytest.raises(RuntimeError, match="seed_frame_timeout_ms"):
        sd._limits()


# -- the video pipeline on it ----------------------------------------------------------------------------

@NATIVE
def test_the_pipelines_stream_is_made_in_the_daemon_with_its_scope(daemon, monkeypatch):
    """The pipeline's own start, down to the real daemon; the native extension is asked only for its names."""
    from backend.vision.realtime.frame_pipeline import FramePipeline

    monkeypatch.setattr(sd, "get_sight_daemon", lambda: daemon)
    monkeypatch.setattr(sd.RemoteStream, "capturable_applications", lambda self: [("com.apple.finder", 11)])
    pipeline = FramePipeline(use_sck=True, display_id=16)
    pipeline._extension = types.SimpleNamespace(
        StreamConfig=config, ring_layout=lambda: {"states": STATES},
        CaptureStream=lambda *_args: pytest.fail("a stream was made in JARVIS's own process"))

    async def go():
        await pipeline._ready_sight()
        return await asyncio.to_thread(pipeline._start_sck_background_thread, 15, 3)
    try:
        assert asyncio.run(go()), pipeline._start_error
        assert isinstance(pipeline._native_stream, sd.RemoteStream) and pipeline._native_stream.is_active()
        assert pipeline._wake_dir == str(daemon.folder) and daemon.status()["streams"] == 1
    finally:
        if pipeline._sck_thread_stop is not None:
            pipeline._sck_thread_stop.set()


def test_a_daemon_that_cannot_serve_ends_the_pipelines_start_with_its_reason(monkeypatch):
    from backend.vision import capture_extension
    from backend.vision.realtime.frame_pipeline import FramePipeline

    async def loaded():
        return types.SimpleNamespace(ring_layout=lambda: {"states": STATES})

    async def cannot():
        raise sd.Unavailable("jarvis-sightd is not available: the build failed")
    monkeypatch.setattr(capture_extension, "ensure_loaded", loaded)
    monkeypatch.setattr(sd, "get_sight_daemon", lambda: types.SimpleNamespace(prepare=cannot))
    monkeypatch.setenv("VISION_CAPTURE_BACKEND", "auto")
    pipeline = FramePipeline(use_sck=False)
    with pytest.raises(sd.Unavailable, match="the build failed"):
        asyncio.run(pipeline._sck_capture_loop())
    assert "the build failed" in pipeline.failure

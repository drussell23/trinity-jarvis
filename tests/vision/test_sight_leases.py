"""Sight holds its streams only while a task needs them (Memory Sovereign A1/A2).

* The main display's stream (VisionActivator) used to start on the first
  command and run for the rest of the session -- nothing called its
  shutdown. It is now a lease tied to the task that asked, outliving its
  last holder by ``vision_loop.main_display.linger_s``.
* The ghost display's streams share one registry with per-display locks: a
  slow start of one display never holds another.
* A stream's cadence is the policy's (``vision_loop.capture``); the env
  knobs that set it are retired and said once.
* A picture's JPEG is made off the event loop.

Every stream is faked; nothing is captured and no screen is touched.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import types
from typing import Any, List, Optional

import numpy as np
import pytest

from tests.support import painted_stand_in

from backend.core import ghost_geometry, ghost_sight, policy_file
from backend.vision import capture_rate
from backend.vision import vision_activator as va
from backend.vision.realtime import frame_pipeline as fp


# ------------------------------------------------------------------ policy
@pytest.fixture
def vision_loop(monkeypatch):
    """The policy's vision_loop, as each test declares it (starting from the real one)."""
    real = policy_file.section
    declared = dict(real("vision_loop"))
    declared["main_display"] = {"linger_s": 0.0}

    def section(name):
        return dict(declared) if name == "vision_loop" else real(name)
    monkeypatch.setattr(policy_file, "section", section)
    return declared


def test_the_policy_declares_the_main_display_linger_and_every_streams_cadence():
    declared = policy_file.section("vision_loop")
    linger = declared["main_display"]["linger_s"]
    assert isinstance(linger, (int, float)) and not isinstance(linger, bool) and linger >= 0
    capture = declared["capture"]
    # One envelope rules every ScreenCaptureKit stream (capture_rate): no fixed rate per kind is left.
    assert "fps" not in capture and "sck_direct_fps" not in capture
    assert capture_rate.envelope().target_fps > 0
    for name in ("windows_desktop_fps", "buffer_frames"):
        assert fp.capture_setting(name) == float(capture[name]) > 0


# ------------------------------------------------------------------ the main display's stream
class Pipe:
    made: List["Pipe"] = []

    def __init__(self, **kw: Any) -> None:
        self.kw = kw
        self.failure: Optional[str] = None
        self.failure_terminal = False
        self.started = self.stopped = 0
        Pipe.made.append(self)

    async def start(self) -> None:
        self.started += 1

    async def stop(self) -> None:
        self.stopped += 1


@pytest.fixture
def activator(monkeypatch, vision_loop):
    Pipe.made = []
    monkeypatch.setattr(fp, "FramePipeline", Pipe)
    return va.VisionActivator()


async def _until(predicate, budget_s: float = 2.0) -> None:
    from backend.core.adaptive_poll import until

    async def met():
        return True if predicate() else None
    assert await until(met, budget_s=budget_s, first_pause_s=0.005), "never happened"


def test_the_stream_is_held_by_the_task_that_asked_and_stops_after_it_ends(activator):
    async def go():
        async def task():
            assert await activator.ensure_vision() is True
            assert await activator.ensure_vision() is True            # the same task: one holder
            return activator._leases.readers(), activator.is_active
        readers, active = await asyncio.ensure_future(task())
        await _until(lambda: Pipe.made[0].stopped == 1)
        return readers, active
    readers, active = asyncio.run(go())
    assert readers == {va.MAIN: 1} and active is True
    assert len(Pipe.made) == 1 and activator._frame_pipeline is None and activator.is_active is False


def test_the_main_display_pipeline_is_the_one_it_always_was(activator):
    async def go():
        await asyncio.ensure_future(activator.ensure_vision())
        await activator.shutdown()
    asyncio.run(go())
    assert Pipe.made[0].kw == {"use_sck": True, "window_id": 0, "motion_detect": True}


def test_two_tasks_share_one_stream_until_the_last_ends(activator):
    async def go():
        first_may_end, second_may_end = asyncio.Event(), asyncio.Event()

        async def holder(may_end):
            await activator.ensure_vision()
            await may_end.wait()
        one = asyncio.ensure_future(holder(first_may_end))
        two = asyncio.ensure_future(holder(second_may_end))
        await _until(lambda: activator._leases.readers().get(va.MAIN) == 2)
        first_may_end.set()
        await one
        for _ in range(5):
            await asyncio.sleep(0)
        still = Pipe.made[0].stopped
        second_may_end.set()
        await two
        await _until(lambda: Pipe.made[0].stopped == 1)
        return still
    assert asyncio.run(go()) == 0
    assert len(Pipe.made) == 1


def test_a_lingering_stream_is_taken_by_the_next_task_without_a_restart(activator, vision_loop):
    vision_loop["main_display"] = {"linger_s": 60.0}

    async def go():
        await asyncio.ensure_future(activator.ensure_vision())
        for _ in range(10):
            await asyncio.sleep(0.005)                          # its holder is gone: it lingers
        lingering = Pipe.made[0].stopped == 0
        await asyncio.ensure_future(activator.ensure_vision())
        made = len(Pipe.made)
        await activator.shutdown()
        return made, lingering
    assert asyncio.run(go()) == (1, True)
    assert Pipe.made[0].stopped == 1


@pytest.mark.parametrize("linger", [None, -1, "soon", True])
def test_an_undeclared_linger_is_said_and_the_stream_stops_with_its_last_holder(activator, vision_loop,
                                                                                 caplog, linger):
    vision_loop["main_display"] = {} if linger is None else {"linger_s": linger}

    async def go():
        await asyncio.ensure_future(activator.ensure_vision())
        await _until(lambda: Pipe.made[0].stopped == 1)
    with caplog.at_level(logging.WARNING, logger="backend.core.leases"):
        asyncio.run(go())
    assert "vision_loop.main_display.linger_s" in caplog.text


def test_a_failed_stream_is_started_again_by_the_next_task(activator, vision_loop):
    vision_loop["main_display"] = {"linger_s": 60.0}

    async def go():
        await asyncio.ensure_future(activator.ensure_vision())
        Pipe.made[0].failure = "the stream ended"
        assert await asyncio.ensure_future(activator.ensure_vision()) is True
        await activator.shutdown()
    asyncio.run(go())
    assert len(Pipe.made) == 2 and Pipe.made[0].stopped == 1
    assert Pipe.made[1].started == 1 and Pipe.made[1].stopped == 1


def test_a_stream_the_user_stopped_is_never_started_again(activator, vision_loop, caplog):
    vision_loop["main_display"] = {"linger_s": 60.0}

    async def go():
        await asyncio.ensure_future(activator.ensure_vision())
        Pipe.made[0].failure, Pipe.made[0].failure_terminal = "the user stopped the capture", True
        refused = await asyncio.ensure_future(activator.ensure_vision())
        await activator.shutdown()
        return refused
    with caplog.at_level(logging.ERROR, logger="backend.vision.vision_activator"):
        assert asyncio.run(go()) is False
    assert len(Pipe.made) == 1 and "the user stopped the capture" in caplog.text


def test_a_start_that_fails_is_false_and_registers_nothing(activator, monkeypatch):
    async def broken(self):
        raise RuntimeError("no extension")
    monkeypatch.setattr(Pipe, "start", broken)

    async def go():
        return await asyncio.ensure_future(activator.ensure_vision())
    assert asyncio.run(go()) is False
    assert activator.is_active is False and activator._leases.held == {}


def test_the_kernel_shutdown_stops_the_stream_whoever_holds_it(activator, vision_loop):
    vision_loop["main_display"] = {"linger_s": 60.0}

    async def go():
        from backend.core import leases
        hold = asyncio.Event()

        async def holder():
            await activator.ensure_vision()
            await hold.wait()
        task = asyncio.ensure_future(holder())
        await _until(lambda: activator.is_active)
        await leases.stop_every()
        stopped = Pipe.made[0].stopped
        hold.set()
        await task
        return stopped
    assert asyncio.run(go()) == 1
    assert Pipe.made[0].stopped == 1                                     # the late release stops nothing twice


def test_the_kernel_shutdown_calls_stop_every():
    from pathlib import Path
    source = Path(__file__).resolve().parents[2].joinpath("unified_supervisor.py").read_text(encoding="utf-8")
    import ast
    tree = ast.parse(source)
    kernel = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "JarvisSystemKernel")
    methods = {f.name: f for f in kernel.body if isinstance(f, ast.AsyncFunctionDef)}
    stops = ast.get_source_segment(source, methods["_stop_body_services"])
    assert "from backend.core.leases import stop_every as _stop_leases" in stops
    assert stops.index("await _hud_face_stop()") < stops.index("await _stop_leases()")
    assert '("leases", leased)' in stops
    assert "await self._stop_body_services()" in ast.get_source_segment(source, methods["cleanup"])


# ------------------------------------------------------------------ the ghost display's streams
GHOST_A = ghost_geometry.GhostGeometry(display_id=21, name="A", frame=(0, 0, 10, 10), visible=(0, 0, 10, 10),
                                       scale=1.0)
GHOST_B = ghost_geometry.GhostGeometry(display_id=22, name="B", frame=(0, 0, 10, 10), visible=(0, 0, 10, 10),
                                       scale=1.0)


def _frame(at: float):
    return types.SimpleNamespace(data=np.zeros((4, 4, 3), dtype=np.uint8), width=4, height=4, timestamp=at)


class GhostPipe:
    def __init__(self, display_id: int, gate: Optional[asyncio.Event]) -> None:
        self.display_id, self.gate = display_id, gate
        self.latest_frame = None
        self.failure: Optional[str] = None
        self.failure_terminal = False
        self.stopped = 0

    async def start(self) -> None:
        if self.gate is not None:
            await self.gate.wait()
        self.latest_frame = _frame(1.0)

    async def stop(self) -> None:
        self.stopped += 1


@pytest.fixture
def ghosts(monkeypatch, vision_loop):
    vision_loop["ghost_sight"] = {"first_frame_s": 2.0, "first_pause_s": 0.005, "linger_s": 60.0}
    ghost_sight.reset_for_tests()
    gates: dict = {}
    made: List[GhostPipe] = []

    def pipeline_for(display_id):
        made.append(GhostPipe(display_id, gates.get(display_id)))
        return made[-1]
    monkeypatch.setattr(ghost_sight, "_pipeline_for", pipeline_for)
    yield gates, made
    ghost_sight.reset_for_tests()


def test_a_slow_start_of_one_ghost_display_never_holds_another(ghosts):
    gates, made = ghosts

    async def go():
        gates[21] = asyncio.Event()
        slow_entered = asyncio.Event()

        async def slow():
            async with ghost_sight.watching(GHOST_A):
                slow_entered.set()
        slow_task = asyncio.ensure_future(slow())
        await asyncio.sleep(0)
        async with ghost_sight.watching(GHOST_B) as eyes:            # not behind display 21's start
            seen = eyes.geometry.display_id
        waiting = not slow_entered.is_set()
        gates[21].set()
        await slow_task
        await ghost_sight.stop_all()
        return seen, waiting
    assert asyncio.run(go()) == (22, True)


def test_a_failed_ghost_stream_is_stopped_when_it_is_replaced(ghosts):
    _, made = ghosts

    async def go():
        async with ghost_sight.watching(GHOST_A):
            pass
        made[0].failure = "wedged"
        async with ghost_sight.watching(GHOST_A):
            pass
        await ghost_sight.stop_all()
    asyncio.run(go())
    assert len(made) == 2 and made[0].stopped == 1 and made[1].stopped == 1


def test_the_ghost_streams_are_stopped_by_the_kernel_shutdown(ghosts):
    _, made = ghosts

    async def go():
        from backend.core import leases
        async with ghost_sight.watching(GHOST_A):
            pass
        await leases.stop_every()
        return ghost_sight.running()
    assert asyncio.run(go()) == ()
    assert made[0].stopped == 1


# ------------------------------------------------------------------ pictures off the loop
def test_a_ghost_picture_is_encoded_off_the_event_loop(ghosts, monkeypatch):
    from backend.vision import outgoing_picture
    encoded_on: List[str] = []

    def encoded(painted, **how):
        encoded_on.append(threading.current_thread().name)
        return b"\xff\xd8", (4, 4)
    monkeypatch.setattr(outgoing_picture, "encoded", encoded)
    monkeypatch.setattr(outgoing_picture, "of", painted_stand_in.of)

    async def go():
        async with ghost_sight.watching(GHOST_A) as eyes:
            sight = await eyes.look()
            raw = await eyes.look(encode=False)
        await ghost_sight.stop_all()
        return sight, raw, threading.current_thread().name
    sight, raw, loop_thread = asyncio.run(go())
    assert sight.jpeg_b64 and raw.jpeg_b64 == ""
    assert encoded_on and all(name != loop_thread for name in encoded_on)
    assert len(encoded_on) == 1                                          # the pixel-only look paid nothing


def test_a_local_vision_question_encodes_its_picture_off_the_event_loop(monkeypatch):
    from backend.vision import local_vision_client as lvc
    encoded_on: List[str] = []
    client = lvc.LocalVisionClient(model="m", base_url="http://127.0.0.1:1")

    def image_part(image):
        encoded_on.append(threading.current_thread().name)
        return {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,"}}

    async def chat(messages, **kw):
        return lvc.VisionAnswer(ok=True, text="a window")
    monkeypatch.setattr(client, "image_part", image_part)
    monkeypatch.setattr(client, "chat", chat)
    monkeypatch.setattr(lvc.LocalVisionClient, "enabled", property(lambda self: True))

    async def go():
        one = await client.describe(b"png", "what is this")
        many = await client.analyze_multiple_images_with_prompt([{"image": b"a"}, {"image": b"b"}], "compare")
        return one, many, threading.current_thread().name
    one, many, loop_thread = asyncio.run(go())
    assert one.ok and many["success"]
    assert len(encoded_on) == 3 and all(name != loop_thread for name in encoded_on)


def test_an_undecodable_picture_is_still_an_answer_not_a_raise(monkeypatch):
    from backend.vision import local_vision_client as lvc
    client = lvc.LocalVisionClient(model="m", base_url="http://127.0.0.1:1")
    monkeypatch.setattr(lvc.LocalVisionClient, "enabled", property(lambda self: True))

    async def go():
        return await client.describe(b"not an image", "what is this")
    answer = asyncio.run(go())
    assert answer.ok is False and answer.error.startswith("bad_image")


# ------------------------------------------------------------------ cadence from the policy
@pytest.mark.parametrize("bad", [None, 0, -3, "fast", True, {"x": 1}])
def test_a_cadence_not_declared_as_a_positive_number_does_not_start_the_stream(vision_loop, bad):
    capture = dict(vision_loop["capture"])
    capture["windows_desktop_fps"] = bad
    vision_loop["capture"] = capture
    with pytest.raises(RuntimeError, match=r"vision_loop\.capture\.windows_desktop_fps"):
        fp.capture_setting("windows_desktop_fps")


def test_no_capture_section_is_said_by_name(vision_loop):
    vision_loop.pop("capture")
    with pytest.raises(RuntimeError, match=r"vision_loop\.capture\.windows_desktop_fps"):
        fp.capture_setting("windows_desktop_fps")


def test_the_retired_env_knobs_are_said_once_and_change_nothing(vision_loop, monkeypatch, caplog):
    monkeypatch.setattr(fp, "_retired_said", False)
    monkeypatch.setenv("VISION_CAPTURE_FPS", "60")
    monkeypatch.setenv("VISION_FRAME_QUEUE_SIZE", "10")
    monkeypatch.delenv("VISION_WINDOWS_CAPTURE_FPS", raising=False)
    with caplog.at_level(logging.WARNING, logger="backend.vision.realtime.frame_pipeline"):
        first = fp.capture_setting("buffer_frames")
        fp.capture_setting("windows_desktop_fps")
    said = [r.getMessage() for r in caplog.records if "no longer set anything" in r.getMessage()]
    assert len(said) == 1
    assert "VISION_CAPTURE_FPS" in said[0] and "VISION_FRAME_QUEUE_SIZE" in said[0]
    assert "VISION_WINDOWS_CAPTURE_FPS" not in said[0]
    assert first == float(vision_loop["capture"]["buffer_frames"])     # the env's 60 is not it


def test_nothing_is_said_when_no_retired_knob_is_set(vision_loop, monkeypatch, caplog):
    monkeypatch.setattr(fp, "_retired_said", False)
    for name in fp.RETIRED_KNOBS:
        monkeypatch.delenv(name, raising=False)
    with caplog.at_level(logging.WARNING, logger="backend.vision.realtime.frame_pipeline"):
        fp.capture_setting("buffer_frames")
    assert "no longer set anything" not in caplog.text


@pytest.mark.parametrize("display_id,window_id,refresh,expected", [
    (0, 0, 120.0, 60), (0, 7, 50.0, 50), (0, 7, 0.0, 60), (5, 0, 59.94, 59)])
def test_the_shared_memory_stream_starts_at_the_envelopes_ceiling_for_its_display(
        vision_loop, monkeypatch, display_id, window_id, refresh, expected):
    from backend.vision import capture_extension
    capture = dict(vision_loop["capture"])
    capture["buffer_frames"] = 4
    vision_loop["capture"] = capture
    asked: List[Any] = []

    async def loaded():
        return object()
    monkeypatch.setattr(capture_extension, "ensure_loaded", loaded)
    pipe = fp.FramePipeline(use_sck=False, display_id=display_id, window_id=window_id)

    async def refresh_hz():
        return refresh
    monkeypatch.setattr(pipe, "_refresh_hz", refresh_hz)
    monkeypatch.setattr(capture_rate, "read_conditions", capture_rate.Conditions)

    def start_thread(target_fps, buffer_frames):
        asked.append((target_fps, buffer_frames))
        pipe._start_error = "not started in a test"
        return False
    monkeypatch.setattr(pipe, "_start_sck_background_thread", start_thread)

    async def no_daemon():
        asked.append("daemon")
    monkeypatch.setattr(pipe, "_ready_sight", no_daemon)
    with pytest.raises(RuntimeError, match="not started in a test"):
        asyncio.run(pipe._shm_capture_loop())
    assert asked == ["daemon", (expected, 4)]                   # up before a stream is asked of it
    assert pipe.rate_keeper.applied == expected and pipe._skip_idle_frames is True


def test_no_capture_cadence_is_read_from_the_environment_any_more():
    import inspect
    source = inspect.getsource(fp)
    for name in fp.RETIRED_KNOBS:
        assert f'os.environ.get("{name}"' not in source
    assert 'capture_setting("windows_desktop_fps")' in source
    # No fixed ScreenCaptureKit rate is left: both paths ask the envelope (capture_rate).
    assert 'capture_setting("fps"' not in source and "sck_direct_fps" not in source
    assert source.count("capture_rate.envelope()") == 2


def test_one_kernel_stop_that_fails_never_blocks_the_others(monkeypatch):
    import unified_supervisor as us
    from backend.audio import mac_audio_daemon
    from backend.core import leases, power_kernel
    from backend.ui import hud_face
    ran: List[str] = []

    def step(name, fails=False):
        async def stop():
            ran.append(name)
            if fails:
                raise RuntimeError(f"{name} stuck")
        return stop
    monkeypatch.setattr(mac_audio_daemon, "supervisor_shutdown", step("audio", fails=True))
    monkeypatch.setattr(power_kernel, "end", step("power", fails=True))
    monkeypatch.setattr(hud_face, "supervisor_shutdown", step("face"))
    monkeypatch.setattr(leases, "stop_every", step("leases"))
    from backend.core import recurring_failure
    said: List[str] = []
    monkeypatch.setattr(recurring_failure, "note", lambda exc, site: said.append(f"{site}: {exc}") or 0.0)
    kernel = types.SimpleNamespace(logger=types.SimpleNamespace(debug=lambda *_: None))
    asyncio.run(us.JarvisSystemKernel._stop_body_services(kernel))
    assert ran == ["audio", "power", "face", "leases"]
    # said through the K6 helper (at WARNING, rate-limited), never at debug
    assert said == ["kernel shutdown: audio daemon stop: audio stuck",
                    "kernel shutdown: power leases stop: power stuck"]


# ------------------------------------------------------------------ reads are a lease's use (F2)
def _revoke_all(registry) -> None:
    for lease in list(registry.watch.live):
        lease._revoke("not read for 600s by a test: revoked")


@pytest.mark.parametrize("read", ["look", "mark", "settled"])
def test_every_ghost_read_is_its_lease_use_and_a_revoked_lease_raises_never_a_stale_frame(ghosts, read, monkeypatch):
    from backend.vision import outgoing_picture
    monkeypatch.setattr(outgoing_picture, "of", painted_stand_in.of)

    async def do(eyes):
        if read == "look":
            return await eyes.look()
        if read == "mark":
            return eyes.mark()
        return await eyes.settled(0.0, quiet_s=0.01, first_ask_s=0.005)

    async def go():
        async with ghost_sight.watching(GHOST_A) as eyes:
            lease = eyes._lease
            before = lease.last_activity_mono_ns
            await do(eyes)
            used = lease.last_activity_mono_ns > before
            _revoke_all(ghost_sight._LEASES)
            with pytest.raises(ghost_sight.SightUnavailable, match="no longer watched"):
                await do(eyes)                        # what every reader of this display handles
        return used
    assert asyncio.run(go()) is True


def test_a_ghost_reader_that_rests_says_so_on_its_lease_until_it_reads_again(ghosts):
    async def go():
        async with ghost_sight.watching(GHOST_A) as eyes:
            eyes.rest()
            resting = eyes._lease.resting
            eyes.mark()
            return resting, eyes._lease.resting
    assert asyncio.run(go()) == (True, False)


def test_the_main_display_read_is_the_tasks_lease_use_and_raises_once_revoked(activator):
    from backend.core.leases import LeaseRevokedError

    async def go():
        assert await activator.ensure_vision()
        lease = activator._leases._tied[(va.MAIN, asyncio.current_task())]
        before = lease.last_activity_mono_ns
        activator.reading()
        used = lease.last_activity_mono_ns > before
        _revoke_all(activator._leases)
        with pytest.raises(LeaseRevokedError):
            activator.reading()
        again = await activator.ensure_vision()                       # asking again: a fresh lease
        activator.reading()
        await activator.shutdown()
        return used, again
    assert asyncio.run(go()) == (True, True)


def test_a_task_holding_no_main_display_lease_reads_without_one(activator):
    async def go():
        activator.reading()                                            # nothing held: nothing raised
        return activator._leases.readers()
    assert asyncio.run(go()) == {}


def test_the_loops_read_of_the_main_display_uses_the_tasks_lease_and_is_painted_first(monkeypatch):
    import base64
    from backend.core import painted_pictures
    from backend.core.leases import LeaseRevokedError
    from backend.vision import lean_loop, outgoing_picture
    used: List[int] = []
    looked: List[object] = []
    instance = types.SimpleNamespace(reading=lambda: used.append(1), running="the stream")

    async def of(stream):
        looked.append(stream)
        return painted_stand_in.painted(np.full((1800, 2880, 3), 9, np.uint8))
    monkeypatch.setattr(va.VisionActivator, "get_instance", classmethod(lambda cls: instance))
    monkeypatch.setattr(outgoing_picture, "of", of)
    loop = lean_loop.LeanVisionLoop.__new__(lean_loop.LeanVisionLoop)
    loop.cu_display, loop._screen_size = (1280, 800), (1440, 900)
    sent = asyncio.run(loop._shm_direct())
    assert used == [1] and looked == ["the stream"] and painted_pictures.all_painted([base64.b64decode(sent)])
    assert loop._cu_scale == pytest.approx((1440 / 1280, 900 / 800))

    async def unproved(stream):
        raise outgoing_picture.NoPicture("screen_changed")
    monkeypatch.setattr(outgoing_picture, "of", unproved)
    assert asyncio.run(loop._shm_direct()) is None
    monkeypatch.setattr(outgoing_picture, "of", lambda stream: pytest.fail("looked with no stream, or no lease"))
    instance.running = None
    assert asyncio.run(loop._shm_direct()) is None

    def revoked():
        raise LeaseRevokedError("VisionActivator display:main: preempted: display_sleep")
    instance.reading, instance.running = revoked, "the stream"
    assert asyncio.run(loop._shm_direct()) is None         # the next tier asks for a fresh lease


@pytest.mark.parametrize("points, scale", [
    ((1440, 900), (1440 / 1280, 900 / 800)), ((1, 1), (1 / 1280, 1 / 800)),
    ((0, 900), (2880 / 1280, 1800 / 800)), ((1440, 0), (2880 / 1280, 1800 / 800))])
def test_a_click_is_scaled_by_the_screens_points_or_by_the_captures_pixels_when_they_are_not_known(points, scale):
    from backend.vision import lean_loop
    loop = lean_loop.LeanVisionLoop.__new__(lean_loop.LeanVisionLoop)
    loop._get_logical_screen_size = lambda: points
    loop._scale_from((2880, 1800))
    assert loop._cu_scale == pytest.approx(scale)


@pytest.mark.parametrize("png, cleared, source, seen, written", [
    ("a picture", True, "shm_direct", "the windows", [("a picture", "shm_direct")]),
    ("a picture", True, "", "the windows", [("a picture", "capture")]),
    ("a picture", False, "shm_direct", "the windows", []), (None, True, "shm_direct", None, [])])
def test_the_windows_are_read_with_a_picture_and_only_a_cleared_one_is_written_down(monkeypatch, png, cleared, source,
                                                                                    seen, written):
    from backend.core import cursor_free, secret_vault
    from backend.vision import lean_loop
    loop = lean_loop.LeanVisionLoop.__new__(lean_loop.LeanVisionLoop)
    kept: List[object] = []

    async def taken():
        return png

    async def look():
        return "the windows"
    loop._capture_cu_png, loop._capture_source = taken, source
    loop._emit_perception_artifact = lambda picture, where: kept.append((picture, where))
    monkeypatch.setattr(cursor_free, "look", look)
    monkeypatch.setattr(secret_vault, "frame_is_cleared", lambda picture: cleared)
    assert asyncio.run(loop._capture_cu_screenshot()) == png
    assert loop._seen == seen and kept == written


def test_the_shipped_policy_declares_the_lease_watch():
    from backend.core import lease_watch as lw
    b = lw.bounds()
    assert None not in (b.long_hold_warn_s, b.no_progress_warn_s, b.no_progress_revoke_s)
    assert b.no_progress_revoke_s > b.no_progress_warn_s
    assert lw.pressure_rule() is not None
    assert lw.registry_rule("VisionActivator") == lw.Rule(display_sleep=True, tier0=False)
    assert lw.registry_rule("GhostSight") == lw.Rule(display_sleep=False, tier0=False)

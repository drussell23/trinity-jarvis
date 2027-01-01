"""Frame hashing, PNG encoding and the remote-session probe's tool lookup run off the event loop.

The live session of 2026-11-30 (18:51-19:25), from its loop-stall dumps:
* ``frame_pipeline._dhash`` / ``_mean_luminance``, per frame ON the loop: 9 of
  23 dumps, up to 2.3 s each under memory pressure;
* ``lean_loop._shm_direct``, a full frame resized and PNG-encoded on the
  loop for "what's happening in the video": 0.5 s;
* ``operator_session.probe_connections``, ``shutil.which("lsof")`` walking
  PATH on the loop while the disk was busy: 3.87 s.

Memory Sovereign (4), JPEG off the loop: ``ocr_processor`` encoded each
picture it reads as JPEG (and base64) inside its coroutines.

No real screen, ring or tool is touched.
"""
from __future__ import annotations

import asyncio
import base64
import inspect
import sys
import threading
import time
from types import SimpleNamespace
from typing import Any, List

import numpy as np
import pytest

from backend.core import operator_session as o
from backend.vision import lean_loop
from backend.vision.realtime import frame_pipeline as fp


# ------------------------------------------------------------------ the frame pipeline

class Reader:
    width, height = 8, 4

    def __init__(self, frames: int = 1) -> None:
        self.left = frames
        self.threads: List[str] = []

    def read_latest(self, rgb: bool = False):
        self.threads.append(threading.current_thread().name)
        if self.left <= 0:
            return None, 0
        self.left -= 1
        return np.zeros((self.height, self.width, 3), dtype=np.uint8), 1


def _pipeline(**kw) -> fp.FramePipeline:
    return fp.FramePipeline(use_sck=False, **kw)


def test_a_frame_is_copied_out_and_gated_on_the_frame_worker_not_the_loop(monkeypatch):
    pipe = _pipeline(motion_detect=True)
    gated: List[str] = []
    real = pipe._should_process

    def should(frame, changes=None):
        gated.append(threading.current_thread().name)
        return real(frame, changes)
    pipe._should_process = should                                   # type: ignore[assignment]
    reader = Reader()

    async def go():
        return await pipe._off_loop(pipe._take_frame, reader), threading.current_thread().name
    (frame, keep), loop_thread = asyncio.run(go())
    assert frame is not None and keep is True and frame.frame_number == 1 and frame.width == 8
    assert reader.threads[0].startswith("frame-gate") and gated[0].startswith("frame-gate")
    assert loop_thread == "MainThread"
    pipe._stop_frame_worker()


def test_an_empty_ring_is_no_frame_and_counts_nothing():
    pipe = _pipeline()
    assert pipe._take_frame(Reader(frames=0)) == (None, False) and pipe._frame_counter == 0


def test_frames_are_gated_one_at_a_time_on_one_worker():
    pipe = _pipeline(motion_detect=False)
    reader = Reader(frames=3)

    async def go():
        return [await pipe._off_loop(pipe._take_frame, reader) for _ in range(3)]
    out = asyncio.run(go())
    assert [f.frame_number for f, _ in out] == [1, 2, 3] and all(keep for _, keep in out)
    assert len(set(reader.threads)) == 1                            # the same one thread each time
    worker = pipe._frame_worker
    asyncio.run(pipe._off_loop(lambda: None))
    assert pipe._frame_worker is worker                              # kept, not made again per frame
    pipe._stop_frame_worker()
    assert pipe._frame_worker is None and worker._shutdown


def test_a_stop_waits_for_the_frame_being_read_before_it_goes_on():
    """The ring is closed right after the loop stops: a read must never
    outlive its reader."""
    pipe = _pipeline()
    release, finished = threading.Event(), threading.Event()

    def slow_read() -> str:
        release.wait(5)
        time.sleep(0.05)
        finished.set()
        return "frame"

    async def go():
        task = asyncio.ensure_future(pipe._off_loop(slow_read))
        await asyncio.sleep(0.05)
        task.cancel()
        await asyncio.sleep(0.05)
        assert not task.done()                                       # still waiting for the read
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        return finished.is_set()
    assert asyncio.run(go()) is True
    pipe._stop_frame_worker()


def test_the_capture_loop_takes_frames_through_the_worker_and_stops_it():
    source = inspect.getsource(fp.FramePipeline._shm_capture_loop)
    assert "await self._off_loop(self._take_frame, reader)" in source
    assert "reader.read_latest(" not in source and "_should_process(" not in source
    assert "self._stop_frame_worker()" in source
    kept = source.index("if keep:")
    assert source.index("await self._deliver(frame)", kept) > kept                 # only frames that pass
    assert source.count("self._deliver(") == 1 and "_frame_subscribers" not in source  # subscribers: kept frames only


# ------------------------------------------------------------------ the ring's word before a copy

class Change:
    def __init__(self, changed: bool) -> None:
        self.changed = changed


class Changes:
    def __init__(self, counter: int, changes, lapped: bool = False) -> None:
        self.counter, self.changes, self.lapped = counter, tuple(Change(c) for c in changes), lapped


class SayingReader(Reader):
    """A ring that says what each frame since a number changed."""

    def __init__(self, said, frames: int = 5) -> None:
        super().__init__(frames)
        self.said = list(said)
        self.asked: List[int] = []

    def changes_since(self, after: int):
        self.asked.append(after)
        return self.said.pop(0) if self.said else None


def _seen(pipe) -> None:
    pipe._latest_frame = fp.FrameData(data=np.zeros((1, 1, 3), dtype=np.uint8), width=1, height=1,
                                      timestamp=0.0, frame_number=0)


def test_an_unchanged_frame_is_never_copied():
    pipe = _pipeline(motion_detect=False)
    _seen(pipe)
    reader = SayingReader([Changes(4, [False, False])])               # heartbeats only
    assert pipe._take_frame(reader) == (None, False)
    assert reader.threads == [] and pipe._frame_counter == 0          # no read_latest: no bytes moved
    assert pipe._ring_seen == 4


def test_a_changed_frame_is_copied_and_the_next_ask_starts_after_it():
    pipe = _pipeline(motion_detect=False)
    _seen(pipe)
    reader = SayingReader([Changes(6, [False, True]), Changes(6, [])])
    frame, keep = pipe._take_frame(reader)
    assert frame is not None and keep is True and len(reader.threads) == 1
    assert pipe._take_frame(reader) == (None, False)                  # nothing since: no second copy
    assert reader.asked == [0, 6]


def test_a_lapped_ring_counts_as_changed():
    pipe = _pipeline(motion_detect=False)
    _seen(pipe)
    frame, _ = pipe._take_frame(SayingReader([Changes(9, [False], lapped=True)]))
    assert frame is not None


def test_the_first_picture_is_taken_even_when_its_frame_says_unchanged():
    pipe = _pipeline(motion_detect=False)
    frame, _ = pipe._take_frame(SayingReader([Changes(1, [False])]))
    assert frame is not None                                          # a stream with no picture yet


def test_a_ring_that_cannot_say_is_read_and_judged_by_its_pixels():
    pipe = _pipeline(motion_detect=False)
    _seen(pipe)
    reader = SayingReader([])                                         # changes_since answers None
    frame, _ = pipe._take_frame(reader)
    assert frame is not None and pipe._ring_seen == 0


def test_the_capture_loop_asks_the_ring_before_copying():
    source = inspect.getsource(fp.FramePipeline._take_frame)
    assert source.index("self._ring_changed(reader)") < source.index("reader.read_latest(")


# ------------------------------------------------------------------ the lean loop's picture

def _lean() -> Any:
    return object.__new__(lean_loop.LeanVisionLoop)


async def _nothing(*_a, **_k):
    return {}


@pytest.fixture
def stepped(monkeypatch):
    """The way out with every blocking step saying which thread it ran on."""
    from backend.core import cursor_free
    from backend.vision import capture_mask, outgoing_picture as out, sending_rule, vision_activator, window_facts
    from backend.vision.capture_bracket import Bracketed, Shot
    from tests.support.painted_stand_in import painted
    where: dict = {}

    def on(owner, name, does):
        def told(*a, **k):
            where[name] = threading.current_thread().name
            return does(*a, **k)
        monkeypatch.setattr(owner, name, told, raising=False)
    glance = window_facts.Glance((), SimpleNamespace(enabled=False, pid=None))
    still = painted(np.zeros((1800, 2880, 3), np.uint8))
    mac, stream = SimpleNamespace(), SimpleNamespace(window_id=0, readable=True)
    activator = SimpleNamespace(reading=lambda: None, running=stream)
    monkeypatch.setattr(vision_activator.VisionActivator, "get_instance", classmethod(lambda cls: activator))
    monkeypatch.setattr(out, "_this_mac", lambda: mac)
    monkeypatch.setattr(cursor_free, "worker", lambda: "worker")
    for owner, name in ((window_facts, "verdicts"), (capture_mask, "before"), (capture_mask, "after")):
        monkeypatch.setattr(owner, name, _nothing)
    on(mac, "glance", lambda: glance)
    on(sending_rule, "rule", lambda: "rule")
    on(out, "_proved", lambda *a: Bracketed(Shot(still.pixels, 1, 1, still.place), glance))
    on(out, "_paint", out._paint)
    on(out, "encoded", out.encoded)
    return where


def test_the_picture_to_send_is_taken_painted_and_encoded_off_the_loop(stepped):
    """Only the windows' verdicts are awaited on the loop."""
    lean = _lean()
    lean.cu_display, lean._screen_size = (1280, 800), (1440, 900)
    assert asyncio.run(lean._shm_direct())
    assert set(stepped) == {"glance", "rule", "_proved", "_paint", "encoded"}
    assert "MainThread" not in stepped.values()


@pytest.mark.skipif(sys.platform == "win32", reason="the macOS cascade")
def test_both_tiers_read_the_ring_through_the_off_loop_path():
    lean = _lean()
    lean._capture_source = ""

    async def shm():
        return "png"
    lean._shm_direct = shm
    assert asyncio.run(lean._capture_cu_png()) == "png" and lean._capture_source == "shm_direct"
    source = inspect.getsource(lean_loop.LeanVisionLoop._start_stream_and_read)
    assert "return await self._shm_direct()" in source


# ------------------------------------------------------------------ the OCR processor's JPEG

class Picture:
    """A picture that says which thread encodes it."""

    def __init__(self) -> None:
        self.threads: List[str] = []

    def save(self, buf, format=None, quality=None) -> None:
        self.threads.append(threading.current_thread().name)
        buf.write(b"jpeg")


def _ocr() -> Any:
    module = pytest.importorskip("backend.vision.ocr_processor")     # pytesseract, OpenCV, pandas
    return object.__new__(module.OCRProcessor)                        # no __init__: it asks for tesseract


def test_the_picture_for_apple_ocr_is_encoded_off_the_loop():
    ocr, picture, sent = _ocr(), Picture(), []
    ocr.executor = None                                               # the loop's own pool
    ocr._vision_processor = SimpleNamespace(process_image=sent.append)    # answers None: nothing read
    assert asyncio.run(ocr._perform_vision_ocr(picture)) is None
    assert sent == [b"jpeg"] and picture.threads[0] != "MainThread"


def test_the_picture_for_the_minds_ocr_is_encoded_off_the_loop():
    ocr, picture, sent = _ocr(), Picture(), []

    async def send_vision_request(**asked):
        sent.append(asked["image_base64"])
        return SimpleNamespace(content="")                            # nothing read
    ocr._jprime_client, ocr._jprime_ocr_timeout = SimpleNamespace(send_vision_request=send_vision_request), 1.0
    assert asyncio.run(ocr._perform_jprime_ocr(picture)) is None
    assert sent == [base64.b64encode(b"jpeg").decode("ascii")] and picture.threads[0] != "MainThread"


# ------------------------------------------------------------------ the remote-session probe

@pytest.fixture
def fresh_tools(monkeypatch):
    monkeypatch.setattr(o, "_TOOLS", {})


def test_a_tool_is_found_off_the_loop_once_per_path(monkeypatch, fresh_tools):
    asked: List[Any] = []

    def which(name):
        asked.append((name, threading.current_thread().name))
        return f"/usr/sbin/{name}"
    monkeypatch.setattr(o.shutil, "which", which)
    monkeypatch.setenv("PATH", "/usr/sbin")
    assert asyncio.run(o._tool("lsof")) == "/usr/sbin/lsof"
    assert asyncio.run(o._tool("lsof")) == "/usr/sbin/lsof"
    assert len(asked) == 1 and asked[0][1] != "MainThread"
    monkeypatch.setenv("PATH", "/opt/bin")                           # a changed PATH is asked again
    asyncio.run(o._tool("lsof"))
    assert len(asked) == 2


def test_a_tool_not_found_is_asked_for_again(monkeypatch, fresh_tools):
    found = {"now": None}
    monkeypatch.setattr(o.shutil, "which", lambda name: found["now"])
    assert asyncio.run(o._tool("lsof")) is None
    found["now"] = "/usr/sbin/lsof"                                  # installed meanwhile
    assert asyncio.run(o._tool("lsof")) == "/usr/sbin/lsof"


def test_the_probe_asks_for_lsof_through_the_off_loop_lookup(monkeypatch, fresh_tools):
    async def none(name):
        return None
    monkeypatch.setattr(o, "_tool", none)
    assert asyncio.run(o.probe_connections()).detail == "lsof unavailable"


def test_the_wsl_check_runs_off_the_loop(monkeypatch):
    from backend.core.ouroboros.governance import compute_topology
    threads: List[str] = []

    def marker():
        threads.append(threading.current_thread().name)
        return False
    monkeypatch.setattr(compute_topology, "wsl_kernel_marker", marker)

    async def unknown():
        return o.OperatorSession(o.UNKNOWN, detail="stub")
    monkeypatch.setattr(o, "probe_connections", unknown)
    assert asyncio.run(o.probe(platform="darwin")).detail == "stub"
    assert threads and threads[0] != "MainThread"


def test_frames_never_overlap_on_the_worker():
    pipe = _pipeline()
    busy = {"now": 0, "most": 0}

    def gate():
        busy["now"] += 1
        busy["most"] = max(busy["most"], busy["now"])
        time.sleep(0.03)
        busy["now"] -= 1

    async def go():
        await asyncio.gather(*(pipe._off_loop(gate) for _ in range(4)))
    asyncio.run(go())
    assert busy["most"] == 1
    pipe._stop_frame_worker()

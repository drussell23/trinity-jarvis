"""One observation of JARVIS's display for a reader that only watches: read, gated twice, kept privately.

Ferrari PR2-5a (the operator's design, 2026-11-27). ``ghost_observation``
reads JARVIS's ghost display only while a stream already runs (never
starting one), skips a frame it has seen or one still changing, refuses a
frame at the gate BEFORE any OCR (Stage 1, with a TOCTOU mark taken before
and after the window is read), drops a frame whose text holds a secret
(Stage 2), and keeps a clean frame 0600 in a 0700 folder under the policy's
bounds. All its work runs off the event loop; concurrent asks share one pass.

No screen, worker, OCR engine or stream is touched: the display, the worker
and OCR are stand-ins; the redactor is the real one; files go to tmp_path.
"""
from __future__ import annotations

import asyncio
import dataclasses
import logging
import os
import stat
import threading
import time
import types

import numpy as np
import pytest

from backend.core import frame_gate as fg
from backend.core import ghost_geometry, ghost_sight
from backend.core import ghost_watch_ladder as ladder
from backend.vision import ghost_observation as go
from tests.support import fake_credentials as fake

#: JARVIS's display as the stand-in stream captures it (6 x 4 pixels), and a
#: window filling it.
GHOST = ghost_geometry.GhostGeometry(display_id=21, name="JARVIS GHOST", frame=(1440, 0, 6, 4),
                                     visible=(1440, 0, 6, 4), scale=None)
WINDOW = go.Window(pid=812, window_id=4411, bundle_id="com.apple.TextEdit", frame=(1440, 0, 6, 4))
CLEAN_VIEW = {"ok": True, "truncated": False, "elements": [{"id": "e1", "label": "Save", "kind": "button"}]}
SECRET = fake.assemble("OPENAI_API_KEY=", "sk", "-proj-", "abcdefghijklmnopqrstuvwxyz", "0123456789ABCDEFGH")


class Display:
    """A running stream of display 21, frame by frame."""

    def __init__(self, generation=1, seq=7, at=100.0):
        self.frames = [(generation, seq, at)]
        self.running = True
        self.failed = False

    def advance(self, *, generation=None):
        g, s, at = self.frames[-1]
        self.frames.append((generation or g, s + 1, at + 1.0))

    def peek(self, display_id, *, encode=True):
        if self.failed:
            raise ghost_sight.SightUnavailable("the stream failed")
        if not self.running or display_id != 21:
            return None
        g, s, at = self.frames[-1]
        pixels = np.full((4, 6, 3), 9, dtype=np.uint8)
        return ghost_sight.Sight("", (6, 4), (6, 4), at, True, pixels, s, g)

    def changed_since(self, display_id, at):
        if not self.running or display_id != 21:
            return None
        return self.frames[-1][2] > at

    def geometry_of(self, display_id):
        if self.failed:
            raise ghost_sight.SightUnavailable("the stream failed")
        return GHOST if self.running and display_id == 21 else None


@pytest.fixture
def display(monkeypatch):
    found = Display()
    monkeypatch.setattr(ghost_sight, "peek", found.peek)
    monkeypatch.setattr(ghost_sight, "changed_since", found.changed_since)
    monkeypatch.setattr(ghost_sight, "geometry_of", found.geometry_of)
    return found


@pytest.fixture(autouse=True)
def fresh_memo():
    ladder.reset_for_tests()              # the frames' shared memo: never one test's reading in another
    yield
    ladder.reset_for_tests()


@pytest.fixture(autouse=True)
def no_taint():
    from backend.core import tainted_fields
    tainted_fields.reset_for_tests()
    yield
    tainted_fields.reset_for_tests()


BOUNDS = go.Settings(display_scope="ghost_only", settle_quiet_s=0.05, settle_first_ask_s=0.01, ax_timeout_s=1.0,
                     text_max_chars=4000, drop_text_on_secret_hit=True, max_files=64,
                     max_total_bytes=64 * 1024 * 1024, ttl_s=86400.0)


@pytest.fixture
def bounds(monkeypatch):
    held = {"now": BOUNDS}
    monkeypatch.setattr(go, "settings", lambda: held["now"])
    return held


class Calls:
    def __init__(self, view=CLEAN_VIEW, secure=False, ocr_text="Traceback (most recent call last)"):
        self.view, self.secure, self.ocr_text = view, secure, ocr_text
        self.log = []
        self.threads = {}
        self.on_ax = None

    def _note(self, name):
        self.log.append(name)
        self.threads[name] = threading.current_thread()

    async def ax_view(self, window, timeout_s):
        self._note("ax_view")
        if self.on_ax:
            self.on_ax()
        return self.view

    def secure_input(self):
        self._note("secure_input")
        return types.SimpleNamespace(enabled=self.secure)

    def encode(self, pixels):
        self._note("encode")
        return b"\x89PNG-frame"

    def ocr(self, png):
        self._note("ocr")
        return self.ocr_text


@pytest.fixture
def observer(tmp_path, display, bounds):
    calls = Calls()
    ring = go.RetentionRing(tmp_path / "kept")
    real_redact = go._redact

    def redact(text):
        calls._note("redact")
        return real_redact(text)
    made = go.Observer(retention=ring, ax_view=calls.ax_view, secure_input=calls.secure_input,
                       encode=calls.encode, ocr=calls.ocr, redact=redact)
    return made, calls, ring


def observe(made, after=None):
    return asyncio.run(made.observe(21, WINDOW, after=after))


# ------------------------------------------------------------------ read, never start; skip what needs no work
def test_with_no_stream_running_nothing_is_observed_and_no_work_is_done(observer, display):
    made, calls, _ = observer
    display.running = False
    assert observe(made) is None and calls.log == []


def test_a_failed_stream_is_nothing_to_observe(observer, display):
    made, calls, _ = observer
    display.failed = True
    assert observe(made) is None and calls.log == []


def test_the_frame_already_seen_is_skipped_at_once(observer, display):
    made, calls, _ = observer
    began = time.monotonic()
    assert observe(made, after=(1, 7)) is None
    assert calls.log == [] and time.monotonic() - began < BOUNDS.settle_quiet_s     # no settle wait either


def test_a_frame_still_changing_is_not_read_yet(observer, display, monkeypatch):
    made, calls, _ = observer
    original = display.changed_since

    def moving(display_id, at):
        display.advance()
        return original(display_id, at)
    monkeypatch.setattr(ghost_sight, "changed_since", moving)
    assert observe(made) is None and calls.log == []


# ------------------------------------------------------------------ a clean frame
def test_a_clean_settled_frame_is_observed_read_in_memory_and_kept_privately(observer):
    made, calls, ring = observer
    seen = observe(made)
    assert seen.verdict.allowed and seen.verdict.caller == "vision_sensor" and seen.verdict.profile == "strict"
    assert seen.trust_level == "untrusted_screen_observation" and seen.tier2_eligible is True
    assert (seen.display_id, seen.stream_generation, seen.content_seq, seen.settled_signature) == (21, 1, 7, (1, 7))
    assert (seen.window_id, seen.bundle_id, seen.at) == (4411, "com.apple.TextEdit", 100.0)
    assert seen.text == "Traceback (most recent call last)\nSave" and seen.text_redacted is False
    kept = os.stat(seen.retained_frame_path)
    assert stat.S_IMODE(kept.st_mode) == 0o600 and stat.S_IMODE(os.stat(ring.root).st_mode) == 0o700
    assert open(seen.retained_frame_path, "rb").read() == b"\x89PNG-frame"
    assert calls.log == ["ax_view", "secure_input", "encode", "ocr", "redact"]
    assert not list(ring.root.glob("*.tmp"))


def test_an_observation_is_frozen_slotted_and_bounded(observer, bounds):
    made, calls, _ = observer
    calls.ocr_text = "x" * 10_000
    bounds["now"] = dataclasses.replace(BOUNDS, text_max_chars=50)
    seen = observe(made)
    assert len(seen.text) == 50 and not hasattr(seen, "__dict__")
    with pytest.raises(dataclasses.FrozenInstanceError):
        seen.text = "changed"


def test_its_work_runs_off_the_event_loop(observer):
    made, calls, _ = observer
    loop_thread = threading.current_thread()
    observe(made)
    for name in ("secure_input", "encode", "ocr", "redact"):
        assert calls.threads[name] is not loop_thread, name


def test_concurrent_asks_for_one_frame_share_one_pass(observer):
    made, calls, _ = observer

    async def both():
        return await asyncio.gather(made.observe(21, WINDOW), made.observe(21, WINDOW))
    first, second = asyncio.run(both())
    assert first is second and calls.log.count("ocr") == 1 and calls.log.count("ax_view") == 1
    assert made._in_flight == {}


# ------------------------------------------------------------------ Stage 1: refused before any OCR
@pytest.mark.parametrize("setup, reason", [
    (lambda c, d: setattr(c, "view", {**CLEAN_VIEW, "elements": [{"id": "e2", "secure": True}]}),
     fg.Reason.SECURE_TEXT_FIELD),
    (lambda c, d: setattr(c, "view", None), fg.Reason.AX_UNAVAILABLE),
    (lambda c, d: setattr(c, "view", {**CLEAN_VIEW, "truncated": True}), fg.Reason.AX_UNAVAILABLE),
    (lambda c, d: setattr(c, "secure", True), fg.Reason.SECURE_INPUT),
    (lambda c, d: setattr(c, "secure", None), fg.Reason.SECURE_INPUT),
    (lambda c, d: setattr(c, "on_ax", d.advance), fg.Reason.TOCTOU),
    (lambda c, d: setattr(c, "on_ax", lambda: d.advance(generation=2)), fg.Reason.TOCTOU),
    (lambda c, d: setattr(d, "_stop_after_ax", True) or setattr(c, "on_ax", lambda: setattr(d, "running", False)),
     fg.Reason.TOCTOU),
])
def test_a_frame_the_gate_refuses_is_never_read_kept_or_sent(observer, display, setup, reason):
    made, calls, ring = observer
    setup(calls, display)
    seen = observe(made)
    assert seen.verdict.allowed is False and seen.verdict.reason is reason
    assert (seen.text, seen.retained_frame_path, seen.tier2_eligible) == ("", None, False)
    assert "encode" not in calls.log and "ocr" not in calls.log and "redact" not in calls.log
    assert not ring.root.exists() or not list(ring.root.iterdir())


def test_a_sensitive_app_and_an_unknown_app_are_refused_before_any_ocr(observer):
    made, calls, _ = observer
    for bundle in ("com.1password.1password", None):
        seen = asyncio.run(made.observe(21, go.Window(812, 4411, bundle, WINDOW.frame)))
        assert seen.verdict.reason is fg.Reason.SENSITIVE_APP and "ocr" not in calls.log


def test_a_field_a_turn_typed_a_secret_into_refuses_the_sensor_too(observer):
    from backend.core import tainted_fields
    made, calls, _ = observer
    tainted_fields.taint("p1", 812, 4411)
    seen = observe(made)
    assert seen.verdict.reason is fg.Reason.TAINTED_FIELD and "ocr" not in calls.log


def test_refusals_are_logged_by_reason_only(observer, caplog):
    made, calls, _ = observer
    calls.view = {"ok": True, "truncated": False, "window": "Bank - Statement 4411",
                  "elements": [{"id": "e2", "label": "Card 4111", "secure": True}]}
    caplog.set_level(logging.INFO)
    observe(made)
    said = " ".join(r.getMessage() for r in caplog.records)
    assert "secure_text_field" in said and "Bank" not in said and "4111" not in said


# ------------------------------------------------------------------ Stage 2: a secret in the text drops the pixels
def test_a_secret_in_the_frames_text_drops_its_pixels_and_its_text(observer):
    made, calls, ring = observer
    calls.ocr_text = f"deploy log\n{SECRET}"
    seen = observe(made)
    assert seen.verdict.allowed is False and seen.verdict.reason is fg.Reason.OCR_SECRET
    assert (seen.retained_frame_path, seen.tier2_eligible, seen.text, seen.text_redacted) == (None, False, "", True)
    assert not ring.root.exists() or not list(ring.root.iterdir())


def test_by_the_policy_the_redacted_text_may_stay_when_the_pixels_go(observer, bounds):
    made, calls, _ = observer
    bounds["now"] = dataclasses.replace(BOUNDS, drop_text_on_secret_hit=False)
    calls.ocr_text = f"deploy log\n{SECRET}"
    seen = observe(made)
    assert seen.retained_frame_path is None and seen.tier2_eligible is False
    assert "deploy log" in seen.text and "sk-proj" not in seen.text and seen.text_redacted


def test_a_secret_in_the_windows_control_text_counts_too_but_never_a_password_fields(observer):
    made, calls, _ = observer
    calls.view = {**CLEAN_VIEW, "elements": [{"id": "e1", "label": "Token", "value": SECRET}]}
    assert observe(made).verdict.reason is fg.Reason.OCR_SECRET
    assert go._control_text({"elements": [{"label": "Password", "value": "x", "secure": True},
                                          {"label": "Name", "value": "  "}, "junk", {"value": "kept"}]}) \
        == "Name\nkept"
    assert go._control_text(None) == ""


# ------------------------------------------------------------------ the policy
def test_without_its_settings_nothing_is_observed(observer, monkeypatch, caplog):
    made, calls, _ = observer
    monkeypatch.setattr(go, "settings", lambda: (_ for _ in ()).throw(go.ObservationUnavailable("missing")))
    caplog.set_level(logging.WARNING)
    assert observe(made) is None and calls.log == []
    assert any("policy_unreadable" in r.getMessage() for r in caplog.records)


def test_the_shipped_policy_reads_whole():
    found = go.settings()
    assert found.display_scope == "ghost_only" and found.drop_text_on_secret_hit is True
    assert all(v > 0 for v in (found.settle_quiet_s, found.settle_first_ask_s, found.ax_timeout_s,
                               found.text_max_chars, found.max_files, found.max_total_bytes, found.ttl_s))


@pytest.mark.parametrize("change", [
    lambda o: o.pop("settle_quiet_s"), lambda o: o.update(settle_quiet_s=0), lambda o: o.update(ax_timeout_s=-1),
    lambda o: o.update(text_max_chars="many"), lambda o: o.update(settle_first_ask_s=True),
    lambda o: o.update(drop_text_on_secret_hit="yes"), lambda o: o.update(display_scope="all_displays"),
    lambda o: o.pop("retention"), lambda o: o.update(retention={"max_files": 3}),
    lambda o: o.update(retention={"max_files": 3, "max_total_bytes": 10, "ttl_s": 0}),
])
def test_a_malformed_observation_policy_is_refused_whole(monkeypatch, change):
    from backend.core import policy_file
    real = policy_file.section
    shipped = dict(real("vision_egress"))
    observation = {**shipped["observation"], "retention": dict(shipped["observation"]["retention"])}
    change(observation)
    monkeypatch.setattr(policy_file, "section",
                        lambda name: {**shipped, "observation": observation} if name == "vision_egress" else real(name))
    with pytest.raises(go.ObservationUnavailable):
        go.settings()


def test_no_observation_section_at_all_is_refused(monkeypatch):
    from backend.core import policy_file
    monkeypatch.setattr(policy_file, "section", lambda name: {})
    with pytest.raises(go.ObservationUnavailable, match="not in the policy"):
        go.settings()


# ------------------------------------------------------------------ the retention ring
def test_a_kept_file_is_never_readable_by_others_and_a_failed_write_leaves_nothing(tmp_path, monkeypatch):
    ring = go.RetentionRing(tmp_path / "ring")
    opened = []
    real_open = os.open

    def watched(path, flags, mode=0o777):
        opened.append((str(path), flags, mode))
        return real_open(path, flags, mode)
    monkeypatch.setattr(os, "open", watched)
    path = ring.write(b"abc", "a.png", BOUNDS)
    tmp, flags, mode = opened[0]
    assert tmp.endswith(".tmp") and mode == 0o600 and flags & os.O_EXCL and flags & os.O_CREAT
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    monkeypatch.setattr(os, "replace", lambda a, b: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        ring.write(b"def", "b.png", BOUNDS)
    assert sorted(p.name for p in ring.root.iterdir()) == ["a.png"]


def test_the_ring_keeps_to_its_count_its_size_and_its_age(tmp_path):
    ring = go.RetentionRing(tmp_path / "ring")
    by_count = dataclasses.replace(BOUNDS, max_files=2)
    for n in range(4):
        path = ring.write(b"x" * 10, f"{n}.png", by_count, now=1000.0 + n)
        os.utime(path, (1000.0 + n, 1000.0 + n))
    ring.evict(by_count, now=1004.0)
    assert sorted(p.name for p in ring.root.iterdir()) == ["2.png", "3.png"]
    by_size = dataclasses.replace(BOUNDS, max_total_bytes=15)
    assert ring.evict(by_size, now=1004.0) == 1 and [p.name for p in ring.root.iterdir()] == ["3.png"]
    by_age = dataclasses.replace(BOUNDS, ttl_s=0.5)
    assert ring.evict(by_age, now=1004.0) == 1 and list(ring.root.iterdir()) == []


def test_what_a_crash_left_half_written_is_swept_once_when_first_kept(observer):
    made, calls, ring = observer
    ring.root.mkdir(parents=True)
    (ring.root / "old.png.99.tmp").write_bytes(b"half")
    (ring.root / "kept.png").write_bytes(b"whole")
    observe(made)
    names = sorted(p.name for p in ring.root.iterdir())
    assert "old.png.99.tmp" not in names and "kept.png" in names and len(names) == 3   # + the frame and its text
    assert {n.rsplit(".", 1)[1] for n in names if n != "kept.png"} == {"png", "txt"}
    assert go.RetentionRing(ring.root).sweep_orphans() == 0


def test_the_default_ring_lives_in_jarvis_data_folder(monkeypatch, tmp_path):
    from backend.core import state_dirs
    monkeypatch.setattr(state_dirs, "get", lambda: types.SimpleNamespace(data_dir=tmp_path))
    assert go.default_retention_root() == tmp_path / "vision" / "observations"


def test_its_public_names_are_exactly_what_it_exports():
    assert set(go.__all__) == {"CALLER", "Observer", "ObservationUnavailable", "RetentionRing", "Settings",
                               "TRUST_LEVEL", "VisualObservation", "Window", "default_retention_root", "read_ax_view",
                               "read_secure_input", "settings"}
    assert all(hasattr(go, name) for name in go.__all__)


# ------------------------------------------------------------------ the frame's name
def test_ghost_sight_names_each_frame_by_its_streams_generation_and_number(monkeypatch):
    from backend.core import ghost_geometry

    class Pipeline:
        def __init__(self, display_id):
            self.latest_frame = types.SimpleNamespace(data=np.zeros((2, 2, 3), np.uint8), width=2, height=2,
                                                      timestamp=5.0, frame_number=42)
            self.failure = None

        async def start(self):
            pass

        async def stop(self):
            pass
    ghost_sight.reset_for_tests()
    monkeypatch.setattr(ghost_sight, "_pipeline_for", Pipeline)
    monkeypatch.setattr(ghost_sight, "_bounds", lambda: ghost_sight._Bounds(0.2, 0.01, 0.0))
    ghost = ghost_geometry.GhostGeometry(display_id=21, name="JARVIS GHOST", frame=(0, 0, 2, 2),
                                         visible=(0, 0, 2, 2), scale=1.0)

    async def go_twice():
        marks = []
        for _ in range(2):
            async with ghost_sight.watching(ghost) as eyes:
                seen = ghost_sight.peek(21, encode=False)
                looked = await eyes.look(encode=False)
                marks.append(((seen.generation, seen.seq), (looked.generation, looked.seq)))
            await ghost_sight.stop_all()
        return marks
    try:
        assert asyncio.run(go_twice()) == [((1, 42), (1, 42)), ((2, 42), (2, 42))]   # a restart is a new generation
    finally:
        ghost_sight.reset_for_tests()


# ------------------------------------------------------------------ what every path promises
def test_the_frame_is_read_without_a_jpeg_both_times(observer, display, monkeypatch):
    made, calls, _ = observer
    asked = []
    real = display.peek

    def peek(display_id, *, encode=True):
        asked.append(encode)
        return real(display_id, encode=encode)
    monkeypatch.setattr(ghost_sight, "peek", peek)
    observe(made)
    assert asked == [False, False]                                          # the read, then the TOCTOU mark


def test_a_stream_that_fails_while_settling_is_not_read(observer, display, monkeypatch):
    made, calls, _ = observer

    def failing(display_id, at):
        raise ghost_sight.SightUnavailable("gone")
    monkeypatch.setattr(ghost_sight, "changed_since", failing)
    assert observe(made) is None and calls.log == []


def test_a_refused_or_dropped_observation_still_names_its_frame(observer, display):
    made, calls, _ = observer
    display.frames = [(3, 41, 100.0)]
    calls.secure = True
    refused = observe(made)
    calls.secure, calls.ocr_text = False, SECRET
    display.frames = [(4, 42, 101.0)]
    dropped = observe(made)
    for seen, mark in ((refused, (3, 41)), (dropped, (4, 42))):
        assert (seen.stream_generation, seen.content_seq, seen.settled_signature) == (*mark, mark)
        assert (seen.window_id, seen.bundle_id, seen.display_id) == (4411, "com.apple.TextEdit", 21)
    assert refused.text_redacted is False and dropped.text_redacted is True
    assert dropped.verdict.detail == "the frame's text held a secret" and dropped.verdict.profile == "strict"
    assert dropped.verdict.evaluated_checks == fg.profile_of("vision_sensor")[1]


def test_the_pixels_are_let_go_of_before_ocr_runs(observer, display, monkeypatch):
    import gc
    import weakref
    made, calls, _ = observer

    class Pixels(np.ndarray):              # an array that can be weakly referenced
        pass
    held = {}
    real = display.peek

    def peek(display_id, *, encode=True):
        found = real(display_id, encode=encode)
        frame = np.full((4, 6, 3), 9, dtype=np.uint8).view(Pixels)
        held.setdefault("ref", weakref.ref(frame))
        return dataclasses.replace(found, pixels=frame) if "ref" in held and held["ref"]() is frame else found
    monkeypatch.setattr(ghost_sight, "peek", peek)
    alive_at_ocr = []

    def ocr(png):
        gc.collect()
        alive_at_ocr.append(held["ref"]() is not None)
        return "fine"
    made._ocr = ocr
    assert observe(made).verdict.allowed and alive_at_ocr == [False]


def test_orphans_are_swept_once_not_for_every_frame(observer, display):
    made, calls, ring = observer
    swept = []
    real = ring.sweep_orphans
    ring.sweep_orphans = lambda: swept.append(1) or real()
    observe(made)
    display.advance()
    observe(made)
    assert swept == [1] and len(list(ring.root.glob("*.png"))) == 2


def test_with_no_ring_given_the_default_one_is_used(display, bounds, tmp_path, monkeypatch):
    calls = Calls()
    monkeypatch.setattr(go, "default_retention_root", lambda: tmp_path / "default")
    made = go.Observer(ax_view=calls.ax_view, secure_input=calls.secure_input, encode=calls.encode,
                       ocr=calls.ocr, redact=lambda text: (text, False))
    seen = observe(made)
    assert seen.retained_frame_path.startswith(str(tmp_path / "default"))


# ------------------------------------------------------------------ the real readers behind the seams
def test_the_window_is_read_by_the_worker_bound_to_its_own_window(monkeypatch):
    from backend.ghost_hands import silent_actuator
    asked = []

    class Worker:
        async def request(self, command, timeout):
            asked.append((command, timeout))
            if command.get("pid") == 13:
                raise RuntimeError("worker gone")
            return {"ok": True, "elements": []}
    monkeypatch.setattr(silent_actuator.SilentActuator, "get_instance", staticmethod(lambda: Worker()))
    assert asyncio.run(go._ax_view(go.Window(812, 4411, "b"), 1.5)) == {"ok": True, "elements": []}
    assert asyncio.run(go._ax_view(go.Window(812, None, "b"), 1.0)) == {"ok": True, "elements": []}
    assert asyncio.run(go._ax_view(go.Window(13, 1, "b"), 1.0)) is None             # unreadable: None, never raises
    assert asked[0] == ({"cmd": "ax_view", "pid": 812, "window_id": 4411}, 1.5)
    assert asked[1] == ({"cmd": "ax_view", "pid": 812}, 1.0)


def test_secure_input_is_read_from_the_one_reader(monkeypatch):
    from backend.core import secure_input
    reading = types.SimpleNamespace(enabled=False)
    monkeypatch.setattr(secure_input, "read", lambda: reading)
    assert go._secure_input() is reading


def test_the_frame_is_encoded_as_png_and_read_in_memory(monkeypatch):
    import io

    from PIL import Image

    from backend.vision import ocr_adapter
    png = go._encode_png(np.full((4, 6, 3), 200, dtype=np.uint8))
    assert png.startswith(b"\x89PNG") and Image.open(io.BytesIO(png)).size == (6, 4)
    monkeypatch.setattr(ocr_adapter, "recognize_image_bytes", lambda data: f"read {len(data)} bytes")
    assert go._ocr(png) == f"read {len(png)} bytes"


def test_the_redactor_runs_its_spoken_tier_and_says_whether_it_found_anything():
    assert go._redact("Build 482 passed") == ("Build 482 passed", False)
    scrubbed, found = go._redact(SECRET)
    assert found and "sk-proj" not in scrubbed
    spoken, found = go._redact("my card number is 4111 1111 1111 1111")
    assert found and "4111 1111" not in spoken


# ------------------------------------------------------------------ the settings and the records
def test_the_window_and_the_settings_cannot_be_changed_once_made():
    for record, name in ((WINDOW, "pid"), (BOUNDS, "ttl_s")):
        with pytest.raises(dataclasses.FrozenInstanceError):
            setattr(record, name, 1)


@pytest.mark.parametrize("change, said", [
    (lambda o: o.pop("retention"), "vision_egress.observation.retention is not in the policy"),
    (lambda o: o.update(drop_text_on_secret_hit="yes"), "drop_text_on_secret_hit is not yes or no"),
    (lambda o: o.update(settle_quiet_s=0), "settle_quiet_s is not positive"),
    (lambda o: o.update(settle_first_ask_s="x"), "settle_first_ask_s is not a number"),
    (lambda o: o.update(ax_timeout_s=-1), "ax_timeout_s is not positive"),
    (lambda o: o.update(text_max_chars=0), "text_max_chars is not positive"),
    (lambda o: o["retention"].update(max_files=0), "retention.max_files is not positive"),
    (lambda o: o["retention"].update(max_total_bytes=-5), "retention.max_total_bytes is not positive"),
    (lambda o: o["retention"].update(ttl_s=0), "retention.ttl_s is not positive"),
    (lambda o: o.update(display_scope="all"), "display_scope 'all' is not one this reader can keep to"),
])
def test_a_malformed_setting_says_which(monkeypatch, change, said):
    from backend.core import policy_file
    real = policy_file.section
    shipped = dict(real("vision_egress"))
    observation = {**shipped["observation"], "retention": dict(shipped["observation"]["retention"])}
    change(observation)
    monkeypatch.setattr(policy_file, "section",
                        lambda name: {**shipped, "observation": observation} if name == "vision_egress" else real(name))
    with pytest.raises(go.ObservationUnavailable, match=f"^{said}$"):
        go.settings()


# ------------------------------------------------------------------ the retention folder
def test_the_folder_is_made_nested_and_private_even_if_it_was_open(tmp_path):
    deep = tmp_path / "a" / "b" / "ring"
    assert go.RetentionRing(deep).sweep_orphans() == 0
    assert stat.S_IMODE(os.stat(deep).st_mode) == 0o700
    os.chmod(deep, 0o755)
    (deep / "x.png.1.tmp").write_bytes(b"1")
    (deep / "y.png.2.tmp").write_bytes(b"2")
    assert go.RetentionRing(deep).sweep_orphans() == 2
    assert stat.S_IMODE(os.stat(deep).st_mode) == 0o700


def test_a_write_holds_the_ring_to_its_bounds_itself(tmp_path):
    ring = go.RetentionRing(tmp_path / "ring")
    one = dataclasses.replace(BOUNDS, max_files=1)
    first = ring.write(b"a", "1.png", one)
    os.utime(first, (1000.0, 1000.0))
    ring.write(b"b", "2.png", one)
    assert [p.name for p in ring.root.iterdir()] == ["2.png"]


# ------------------------------------------------------------------ ghost_sight's frame name, edge cases
def test_a_frame_with_no_number_is_frame_zero_and_the_picture_size_is_clamped(monkeypatch):
    from backend.vision import local_vision_client
    frame = types.SimpleNamespace(data=np.zeros((2, 2, 3), np.uint8), width=2, height=2, timestamp=1.0)
    assert ghost_sight._picture(frame, changed=True, encode=False, generation=3).seq == 0
    frame.frame_number = None
    assert ghost_sight._picture(frame, changed=True, encode=False, generation=3).seq == 0
    sizes = []
    monkeypatch.setattr(local_vision_client, "to_jpeg", lambda data, max_dim: (sizes.append(max_dim), (b"j", (2, 2)))[1])
    for raw, want in (("100", 256), ("99999", 8192), ("1024", 1024), ("", 1536)):
        monkeypatch.setenv("JARVIS_SCREENSHOT_MAX_DIM", raw)
        ghost_sight._picture(frame, changed=True, encode=True, generation=1)
        assert sizes[-1] == want, raw


# ------------------------------------------------------------------ OCR of a picture in memory (ocr_adapter)
class _Blob:
    made = []

    @classmethod
    def dataWithBytes_length_(cls, data, length):
        cls.made.append((data, length))
        return ("blob", data)


class _URL:
    @staticmethod
    def fileURLWithPath_(path):
        return ("url", path)


def _ocr(monkeypatch, *, loads=True):
    from backend.vision import ocr_adapter
    seen = []
    monkeypatch.setattr(ocr_adapter, "_load_vision_framework", lambda: loads)
    monkeypatch.setattr(ocr_adapter, "_vision_modules", {
        "NSData": _Blob, "NSURL": _URL,
        "CGImageSourceCreateWithData": lambda blob, options: ("from-data", blob),
        "CGImageSourceCreateWithURL": lambda url, options: ("from-url", url)})
    monkeypatch.setattr(ocr_adapter, "_recognize_source", lambda source: seen.append(source) or "BUILD PASSED")
    _Blob.made = []
    return ocr_adapter, seen


def test_a_picture_in_memory_is_read_by_the_one_recognizer_with_nothing_written(monkeypatch):
    ocr, seen = _ocr(monkeypatch)
    assert ocr.recognize_image_bytes(b"\x89PNG..") == "BUILD PASSED"
    assert _Blob.made == [(b"\x89PNG..", 6)] and seen == [("from-data", ("blob", b"\x89PNG.."))]


def test_a_picture_in_memory_that_cannot_be_read_is_empty_never_raised(monkeypatch):
    ocr, seen = _ocr(monkeypatch)
    assert ocr.recognize_image_bytes(b"") == "" and _Blob.made == [] and seen == []
    ocr, seen = _ocr(monkeypatch, loads=False)
    assert ocr.recognize_image_bytes(b"\x89PNG") == "" and _Blob.made == [] and seen == []
    ocr, seen = _ocr(monkeypatch)

    def broken(blob, options):
        raise RuntimeError("not an image")
    ocr._vision_modules["CGImageSourceCreateWithData"] = broken
    assert ocr.recognize_image_bytes(b"\x89PNG") == "" and seen == []


def test_a_picture_on_disk_is_read_by_the_same_recognizer(monkeypatch, tmp_path):
    ocr, seen = _ocr(monkeypatch)
    frame = tmp_path / "frame.png"
    frame.write_bytes(b"\x89PNG")
    assert ocr.recognize_text(str(frame)) == "BUILD PASSED" and seen == [("from-url", ("url", str(frame)))]
    assert ocr.recognize_text(str(tmp_path / "gone.png")) == "" and len(seen) == 1
    ocr, seen = _ocr(monkeypatch, loads=False)
    assert ocr.recognize_text(str(frame)) == "" and seen == []
    ocr, seen = _ocr(monkeypatch)

    def broken(url, options):
        raise RuntimeError("unreadable")
    ocr._vision_modules["CGImageSourceCreateWithURL"] = broken
    assert ocr.recognize_text(str(frame)) == "" and seen == []


def test_the_framework_load_provides_what_reading_from_memory_needs():
    from backend.vision import ocr_adapter
    if not ocr_adapter._load_vision_framework():
        pytest.skip("the Vision framework is not loadable here")
    assert {"NSData", "CGImageSourceCreateWithData", "NSURL", "CGImageSourceCreateWithURL"} <= set(
        ocr_adapter._vision_modules)


# ------------------------------------------------------------------ one window's part of the frame (PR2-5b)
def _columns(display, monkeypatch):
    """The stand-in frame with each column of pixels its own value (0..5)."""
    real = display.peek

    def peek(display_id, *, encode=True):
        found = real(display_id, encode=encode)
        if found is None:
            return None
        pixels = np.repeat(np.arange(6, dtype=np.uint8)[None, :, None], 4, axis=0).repeat(3, axis=2)
        return dataclasses.replace(found, pixels=pixels)
    monkeypatch.setattr(ghost_sight, "peek", peek)


def test_only_the_windows_own_part_of_the_frame_is_read(observer, display, monkeypatch):
    made, calls, _ = observer
    _columns(display, monkeypatch)
    encoded = []
    made._encode = lambda pixels: encoded.append(pixels.copy()) or b"\x89PNG-part"
    right = go.Window(812, 4411, "com.apple.TextEdit", (1443, 0, 3, 4))       # the right half of the display
    seen = asyncio.run(made.observe(21, right))
    assert seen.verdict.allowed and encoded[0].shape == (4, 3, 3)
    assert set(np.unique(encoded[0][..., 0])) == {3, 4, 5}                     # nothing of the left half


@pytest.mark.parametrize("window, geometry", [
    (go.Window(812, 4411, "com.apple.TextEdit", (5000, 0, 3, 3)), "real"),     # off the display
    (go.Window(812, 4411, "com.apple.TextEdit", None), "real"),                # no place known
    (WINDOW, None),                                                           # the display's place unknown
    (WINDOW, "failed"),                                                       # its stream failed meanwhile
])
def test_a_window_not_in_the_frame_is_refused_before_anything_of_it_is_read(observer, display, monkeypatch,
                                                                            window, geometry):
    made, calls, _ = observer
    if geometry is None:
        monkeypatch.setattr(ghost_sight, "geometry_of", lambda display_id: None)
    elif geometry == "failed":
        def failed(display_id):
            raise ghost_sight.SightUnavailable("failed")
        monkeypatch.setattr(ghost_sight, "geometry_of", failed)
    seen = asyncio.run(made.observe(21, window))
    assert (seen.verdict.allowed, seen.verdict.reason) == (False, fg.Reason.WINDOW_NOT_SHOWN)
    assert seen.verdict.caller == go.CALLER and seen.verdict.profile == fg.profile_of(go.CALLER)[0]
    assert calls.log == [] and seen.retained_frame_path is None and seen.text == ""


def test_a_window_another_overlaps_is_refused_before_its_controls_are_read(observer):
    made, calls, _ = observer
    seen = asyncio.run(made.observe(21, dataclasses.replace(WINDOW, covered=True)))
    assert (seen.verdict.allowed, seen.verdict.reason) == (False, fg.Reason.WINDOW_COVERED)
    assert calls.log == [] and not seen.tier2_eligible


def test_two_windows_of_one_frame_are_two_observations(observer, display, monkeypatch):
    made, calls, _ = observer
    _columns(display, monkeypatch)
    left = go.Window(812, 1, "com.apple.TextEdit", (1440, 0, 3, 4))
    right = go.Window(813, 2, "com.apple.Notes", (1443, 0, 3, 4))
    seen_by = []

    async def ax_view(window, timeout_s):
        seen_by.append(window.window_id)
        return CLEAN_VIEW
    made._ax_view = ax_view

    async def both():
        return await asyncio.gather(made.observe(21, left), made.observe(21, right))
    one, two = asyncio.run(both())
    assert (one.window_id, two.window_id) == (1, 2) and sorted(seen_by) == [1, 2]   # never one result for both
    assert one.retained_frame_path != two.retained_frame_path


def test_the_windows_controls_are_read_once_for_every_reader_of_the_frame(observer):
    made, calls, _ = observer
    shared = ladder.MEMO.of((21, 4411, 1, 7), ladder.settings().memo_max)
    shared["ax_view"] = CLEAN_VIEW                                             # the watch read them first
    assert observe(made).verdict.allowed and "ax_view" not in calls.log
    ladder.reset_for_tests()
    assert observe(made).verdict.allowed and calls.log.count("ax_view") == 1
    assert ladder.MEMO.of((21, 4411, 1, 7), ladder.settings().memo_max)["ax_view"] == CLEAN_VIEW


def test_without_the_ladders_policy_the_controls_are_read_alone(observer, monkeypatch):
    made, calls, _ = observer

    def unreadable():
        raise ladder.WatchPolicyUnreadable("not declared")
    monkeypatch.setattr(ladder, "settings", unreadable)
    assert observe(made).verdict.allowed and calls.log.count("ax_view") == 1 and len(ladder.MEMO) == 0


def test_the_redacted_text_is_kept_beside_the_frame_privately(observer):
    made, calls, ring = observer
    calls.ocr_text = f"build failed\n{SECRET[:0]}see log"
    seen = observe(made)
    text = seen.retained_text_path
    assert text and text.endswith(".txt") and os.path.dirname(text) == str(ring.root)
    assert open(text, encoding="utf-8").read() == seen.text and "build failed" in seen.text
    assert stat.S_IMODE(os.stat(text).st_mode) == 0o600
    assert seen.retained_frame_path.rsplit(".", 1)[0] == text.rsplit(".", 1)[0]  # the same frame's


def test_an_observation_with_no_text_keeps_no_text_file(observer):
    made, calls, ring = observer
    calls.ocr_text = ""
    calls.view = {"ok": True, "truncated": False, "elements": []}
    seen = observe(made)
    assert seen.verdict.allowed and seen.text == "" and seen.retained_text_path is None
    assert [p.suffix for p in ring.root.iterdir()] == [".png"]


def test_a_refusal_it_says_itself_falls_back_to_the_gates_policy_word_when_that_is_unreadable(observer, monkeypatch):
    made, calls, _ = observer

    def unreadable(caller):
        raise RuntimeError("no policy")
    monkeypatch.setattr(fg, "profile_of", unreadable)
    seen = asyncio.run(made.observe(21, dataclasses.replace(WINDOW, covered=True)))
    assert (seen.verdict.allowed, seen.verdict.reason, seen.verdict.profile) == (False, fg.Reason.POLICY, "")
    assert seen.verdict.detail == "the screen gate's policy is unreadable" and seen.verdict.evaluated_checks == ()


def _rows(display, monkeypatch, ndim=3):
    """The stand-in frame with each ROW of pixels its own value (0..3)."""
    real = display.peek

    def peek(display_id, *, encode=True):
        found = real(display_id, encode=encode)
        if found is None:
            return None
        rows = np.repeat(np.arange(4, dtype=np.uint8)[:, None], 6, axis=1)
        return dataclasses.replace(found, pixels=rows if ndim == 2 else np.repeat(rows[..., None], 3, axis=2))
    monkeypatch.setattr(ghost_sight, "peek", peek)


@pytest.mark.parametrize("ndim", [3, 2])
def test_a_window_low_on_the_display_is_cut_by_its_own_rows(observer, display, monkeypatch, ndim):
    made, calls, _ = observer
    _rows(display, monkeypatch, ndim)
    encoded = []
    made._encode = lambda pixels: encoded.append(pixels.copy()) or b"\x89PNG-part"
    low = go.Window(812, 4411, "com.apple.TextEdit", (1440, 2, 6, 2))           # the bottom half
    assert asyncio.run(made.observe(21, low)).verdict.allowed
    assert encoded[0].shape[:2] == (2, 6) and set(np.unique(encoded[0])) == {2, 3}


def test_a_window_with_no_id_names_its_files_by_its_process(observer):
    made, calls, ring = observer
    seen = asyncio.run(made.observe(21, dataclasses.replace(WINDOW, window_id=None)))
    assert os.path.basename(seen.retained_frame_path).startswith("21-p812-")


def test_a_refusal_it_says_itself_says_what_it_was(observer):
    made, calls, _ = observer
    covered = asyncio.run(made.observe(21, dataclasses.replace(WINDOW, covered=True)))
    assert covered.verdict.detail == "another window overlaps it"
    off = asyncio.run(made.observe(21, dataclasses.replace(WINDOW, frame=(9000, 0, 2, 2))))
    assert off.verdict.detail == "the window is not in the frame"

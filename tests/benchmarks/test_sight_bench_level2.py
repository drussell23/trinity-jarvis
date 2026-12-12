"""The sight benchmark's level 2 (read): which pictures of a scene are read, which regions of
each, how a reading is judged against the scene's own words, and the order the ways run in.

No screen is captured and no window is opened. The recogniser itself is run once, on text
this test draws, where the Mac's Vision framework is there.
"""
from __future__ import annotations

import asyncio
import importlib
import itertools
import os
import stat

import numpy as np
import pytest

from scripts.benchmarks.sight import __main__ as cli
from scripts.benchmarks.sight import level1, level2, rows, settings
from scripts.benchmarks.sight.settings import Refused
from tests import native_products

_SEQ = itertools.count()
W, H = 64, 32
CASE = level2.Case("burst", 1.0, "dark", {"seconds": 2})


def frame(value=0, at=None, fill=9):
    out = np.full((H, W, 4), value, dtype=np.uint8)
    if at is not None:
        x, y, w, h = at
        out[y:y + h, x:x + w] = fill
    return out


def policy(monkeypatch, **values):
    """The policy's read section with some values replaced (the rest are the shipped ones)."""
    real_number, real_numbers, real_names = settings.number, settings.numbers, settings.names

    def pick(real):
        def get(*path):
            return values[path[-1]] if path[:1] == ("read",) and path[-1] in values else real(*path)
        return get
    monkeypatch.setattr(settings, "number", pick(real_number))
    monkeypatch.setattr(settings, "numbers", pick(real_numbers))
    monkeypatch.setattr(settings, "names", pick(real_names))


# ------------------------------------------------------------------ the plan
def test_the_plan_is_each_reading_scene_at_each_scale_the_policy_names():
    cases = level2.plan(None, "dark")
    wanted = [(name, float(scale)) for name in settings.names("read", "scenes")
              for scale in settings.numbers("read", "scales")]
    assert [(c.scene, c.scale) for c in cases] == wanted and 1.0 in {c.scale for c in cases}
    assert [c.scene for c in level2.plan(["dialog"], "light")] == ["dialog"] * len(settings.numbers("read", "scales"))
    assert cases[0].named() == {"scale": cases[0].scale, "theme": "dark"}
    with pytest.raises(Refused, match="no scene 'film'"):
        level2.plan(["film"], "dark")


# ------------------------------------------------------------------ the pictures of a scene
def test_a_steps_picture_is_the_last_frame_captured_before_the_next_step_was_drawn():
    drawn = [{"t_ns": 100}, {"t_ns": 200}, {"t_ns": 300}]
    a, b, c, d = frame(1), frame(2), frame(3), frame(4)
    kept = [(90, frame(0)), (110, a), (150, b), (210, c), (400, d)]
    got = level2.settled(drawn, kept)
    assert got[0] is b and got[1] is c and got[2] is d            # (the frame at 90 was before any step)
    only = level2.settled(drawn, [(110, a)])
    assert only[0] is a and only[1:] == [None, None]              # a step the ring kept no frame of


def test_the_steps_read_are_the_first_the_last_and_ones_spread_between():
    assert level2.chosen(3, 4) == [0, 1, 2]
    assert level2.chosen(11, 4) == [0, 3, 7, 10]
    assert level2.chosen(11, 2) == [0, 10] and level2.chosen(11, 1) == [0] and level2.chosen(0, 4) == []


def test_a_texts_box_is_put_in_the_frames_pixels_and_never_made_smaller():
    boxes = [{"text": "Build step 3", "x": 48.0, "y": 49.0, "w": 301.0, "h": 31.0}]
    assert level2.scaled_texts(boxes, 0.5) == (("Build step 3", (24, 24, 151, 16)),)
    assert level2.scaled_texts(boxes, 1.0) == (("Build step 3", (48, 49, 301, 31)),)


def test_a_pictures_changed_region_is_what_differs_from_the_step_before_beyond_the_sources_noise():
    drawn = [{"drawn": n, "label": f"s{n}", "boxes": [{"text": f"line {n}", "x": 8, "y": 4, "w": 40, "h": 10}]}
             for n in range(3)]
    noisy = frame(0, at=(8, 4, 20, 6))
    noisy[30, 60] = 2                                             # one pixel, two levels off: noise
    frames = [frame(0), noisy, None]
    got = level2.pictures(drawn, frames, window_width_px=2 * W, most=4, noise=2)
    assert [p.step for p in got] == [0, 1]                        # (the step with no frame is not read)
    assert got[0].changed is None and got[1].changed == (8, 4, 20, 6)
    assert got[1].texts == (("line 1", (4, 2, 20, 5)),) and got[1].label == "s1"
    assert level2.pictures(drawn, frames, 2 * W, 4, noise=0)[1].changed == (8, 4, 53, 27)   # noise counted


# ------------------------------------------------------------------ the regions of a picture
def test_the_changed_region_is_widened_to_every_text_it_touches_and_the_crop_is_around_one_text(monkeypatch):
    policy(monkeypatch, pad_pt=1, crop_pt=[30, 12])
    texts = (("Build step 10 of 10: token 4821", (4, 4, 40, 6)), ("Ready", (4, 20, 12, 6)))
    picture = level2.Picture(1, "s", frame(0), texts, changed=(30, 5, 6, 4))    # inside the first line
    got = level2.regions(picture, per_pt=1.0)
    assert got["window"] == (0, 0, W, H)
    assert got["changed"] == (3, 3, 42, 8)                        # the whole line, padded by one
    assert got["crop"] == (3, 17, 30, 12)                         # around "Ready": the widest that fits
    assert level2.words_within(texts, got["changed"]) == "Build step 10 of 10: token 4821".split()
    assert level2.words_within(texts, got["crop"]) == ["Ready"]


def test_a_picture_with_no_change_has_no_changed_region_and_no_text_that_fits_has_no_crop(monkeypatch):
    policy(monkeypatch, pad_pt=1, crop_pt=[10, 6])
    picture = level2.Picture(0, "s", frame(0), (("a line wider than any crop", (4, 4, 50, 6)),), changed=None)
    assert set(level2.regions(picture, 1.0)) == {"window"}
    policy(monkeypatch, pad_pt=1, crop_pt=[60, 20])
    edge = level2.Picture(0, "s", frame(0), (("x", (40, 26, 20, 5)),), changed=None)
    assert level2.regions(edge, 1.0)["crop"] == (39, 18, 25, 14)  # kept inside the frame


def test_a_reading_is_judged_by_exact_words_counted():
    expected = "Build step 3 of 10: token 4821".split()
    assert level2.accuracy(expected, expected) == {"words_expected": 7, "words_read": 7, "word_recall": 1.0,
                                                   "word_precision": 1.0}
    off = level2.accuracy(expected, "Build step 3 of 1O: token 4821 extra".split())
    assert (off["word_recall"], off["word_precision"]) == (round(6 / 7, 4), 0.75)
    assert level2.accuracy(["of", "of"], ["of"])["word_recall"] == 0.5          # counted, not a set
    assert level2.accuracy([], ["x"]) == {"words_expected": 0, "words_read": 1, "word_precision": 0.0}
    assert level2.accuracy(["x"], []) == {"words_expected": 1, "words_read": 0, "word_recall": 0.0}


# ------------------------------------------------------------------ the ways of reading
def test_the_recognition_level_is_set_for_one_reading_and_put_back(monkeypatch):
    monkeypatch.setenv(level2.LEVEL_ENV, "accurate")
    with level2.recognition_level("fast"):
        assert os.environ[level2.LEVEL_ENV] == "fast"
    assert os.environ[level2.LEVEL_ENV] == "accurate"
    monkeypatch.delenv(level2.LEVEL_ENV)
    with pytest.raises(RuntimeError):
        with level2.recognition_level("fast"):
            raise RuntimeError("the reading failed")
    assert level2.LEVEL_ENV not in os.environ


def test_a_reading_in_process_runs_off_the_loop_at_its_level_and_says_its_total(monkeypatch):
    import threading
    seen = {}

    def in_process(pixels):
        seen.update(thread=threading.current_thread().name, level=os.environ[level2.LEVEL_ENV])
        return "Ready", {"recognize_ms": 1.0}

    async def helper(pixels):
        seen["helper_level"] = os.environ[level2.LEVEL_ENV]
        return "Ready", {"helper_ms": 2.0}
    monkeypatch.setitem(level2.WAYS, "memory", in_process)
    monkeypatch.setitem(level2.WAYS, "helper_script", helper)
    text, stages = asyncio.run(level2.read("memory", "fast", frame(0)))
    assert text == "Ready" and stages["recognize_ms"] == 1.0 and stages["total_ms"] >= 0
    assert seen["level"] == "fast" and seen["thread"] != threading.main_thread().name
    asyncio.run(level2.read("helper_script", "accurate", frame(0)))
    assert seen["helper_level"] == "accurate"


def test_the_helper_reads_a_private_file_that_is_gone_afterwards_even_when_it_fails(monkeypatch, tmp_path):
    from backend.vision import apple_ocr
    monkeypatch.setattr(rows, "folder", lambda: tmp_path)
    seen = {}

    async def helper(path, min_confidence, timeout_s):
        seen.update(mode=stat.S_IMODE(os.stat(path).st_mode), magic=open(path, "rb").read(4), timeout=timeout_s,
                    folder=os.path.dirname(path))
        if seen.get("fail"):
            raise RuntimeError("the helper died")
        return [{"text": "Build step 3", "confidence": 0.2}, {"text": "Ready", "confidence": 1.0}]
    monkeypatch.setattr(apple_ocr, "apple_ocr_read_async", helper)
    text, stages = asyncio.run(level2.read_helper(frame(7)))
    assert text == "Build step 3\nReady" and seen["mode"] == 0o600 and seen["magic"] == b"\x89PNG"
    assert seen["folder"] == str(tmp_path) and seen["timeout"] == settings.number("read", "helper_timeout_s")
    assert {"encode_ms", "write_ms", "helper_ms", "encoded_bytes"} == set(stages) and os.listdir(tmp_path) == []
    seen["fail"] = True
    with pytest.raises(RuntimeError):
        asyncio.run(level2.read_helper(frame(7)))
    assert os.listdir(tmp_path) == []


def test_the_helper_has_one_level_and_fewer_repeats():
    assert level2.levels_of("helper_script") == level2.levels_of("helper_compiled") == [level2.HELPER_LEVEL]
    assert level2.levels_of("live") == level2.levels_of("memory") == settings.names("read", "levels")
    assert level2.repeats_of("helper_compiled") == settings.number("read", "helper_repeats")
    assert level2.repeats_of("live") == settings.number("read", "repeats")
    assert set(settings.names("read", "ways")) <= set(level2.WAYS)


def test_the_live_way_is_the_live_sessions_own_encoder_and_recogniser(monkeypatch):
    from backend.vision import ghost_observation, ocr_adapter
    seen = {}

    def encode(pixels):
        seen["rgb"] = pixels[0, 0].tolist()
        return b"png"
    monkeypatch.setattr(ghost_observation, "_encode_png", encode)
    monkeypatch.setattr(ocr_adapter, "recognize_image_bytes", lambda data: f"read {data!r}")
    text, stages = level2.read_live(np.full((2, 2, 4), (1, 2, 3, 255), dtype=np.uint8))     # B, G, R, A
    assert text == "read b'png'" and seen["rgb"] == [3, 2, 1] and stages["encoded_bytes"] == 3
    assert ghost_observation._ocr.__code__.co_names[-1] == "recognize_image_bytes"           # what live calls


def test_the_recogniser_reads_pixels_held_in_memory_with_nothing_encoded():
    from backend.vision import ocr_adapter
    if not ocr_adapter._load_vision_framework():
        pytest.skip("the Vision framework is not on this machine")
    from PIL import Image, ImageDraw, ImageFont
    image = Image.new("RGB", (640, 120), "white")
    font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 44)
    ImageDraw.Draw(image).text((20, 30), "Build step 7 ready", fill="black", font=font)
    rgb = np.asarray(image)
    bgra = np.dstack([rgb[:, :, ::-1], np.full(rgb.shape[:2], 255, dtype=np.uint8)])
    with level2.recognition_level("accurate"):
        text, stages = level2.read_memory(bgra)
    assert text.split() == ["Build", "step", "7", "ready"] and set(stages) == {"wrap_ms", "recognize_ms"}
    assert ocr_adapter.recognize_cgimage(None) == ""


# ------------------------------------------------------------------ a run
def test_the_first_reading_of_a_way_is_a_cold_row_and_each_row_says_what_was_read(monkeypatch, tmp_path):
    policy(monkeypatch, repeats=3)

    async def read(way, level, pixels):
        return "Ready now", {"recognize_ms": 4.0, "total_ms": 5.0, "encoded_bytes": 77}
    monkeypatch.setattr(level2, "read", read)
    run = rows.Run.open(level=2, condition="quiet", commit="", into=tmp_path)
    picture = level2.Picture(4, "change 4", frame(0), (("Ready", (4, 4, 12, 6)),), None)
    asyncio.run(level2._read_rows(run, CASE, "live", "fast", picture, "crop", (2, 2, 20, 10), cold=True))
    found = rows.load(run.path)
    assert [row["what"] for row in found] == ["read_cold", "read", "read"]
    row = found[1]
    assert row["case"] == {"scale": 1.0, "theme": "dark", "way": "live", "level": "fast", "region": "crop"}
    assert row["sizes"] == {"pixels": [20, 10], "bytes": 20 * 10 * 4, "encoded_bytes": 77}
    assert row["metrics"] == {"recognize_ms": 4.0, "total_ms": 5.0, "words_expected": 1, "words_read": 2,
                              "word_recall": 1.0, "word_precision": 0.5}
    assert (row["outcome"], row["step"], row["label"]) == ("ok", 4, "change 4")


def test_every_scene_is_captured_first_and_the_helper_is_compiled_once_after_every_interpreted_reading(monkeypatch, tmp_path):
    policy(monkeypatch, ways=["live", "helper_script", "helper_compiled"], regions=["window"], repeats=1,
           helper_repeats=1, levels=["fast"])
    order = []
    picture = level2.Picture(0, "base", frame(0), (), None)

    async def capture(case, seed, target):
        order.append(("capture", case.scale))
        return [picture], {"per_pt": case.scale, "steps": 1, "ring_pixels": [W, H]}

    async def read(way, level, pixels):
        order.append((way, level))
        return "", {"total_ms": 1.0}

    async def compiled():
        order.append(("compile",))
    monkeypatch.setattr(level2, "_capture", capture)
    monkeypatch.setattr(level2, "read", read)
    monkeypatch.setattr(level2, "compiled_helper", compiled)
    alone = []
    monkeypatch.setattr(level2.guards, "check_ready", lambda reader: alone.append(len(order)))
    run = rows.Run.open(level=2, condition="quiet", commit="", into=tmp_path)
    cases = [level2.Case("burst", 1.0, "dark", {}), level2.Case("burst", 2.0, "dark", {})]
    asyncio.run(level2.run_cases(run, cases, seed=1, target="window", os_reader=object()))
    assert order == [("capture", 1.0), ("capture", 2.0), ("live", "fast"), ("live", "fast"),
                     ("helper_script", "accurate"), ("helper_script", "accurate"), ("compile",),
                     ("helper_compiled", "accurate"), ("helper_compiled", "accurate")]
    assert alone == [0, 1, 2, 4, 6]                               # before each capture and each way
    found = rows.load(run.path)
    assert [row["what"] for row in found][:2] == ["pictures", "pictures"]
    assert [row["outcome"] for row in found if row["what"].startswith("read")] == ["nothing_read"] * 6


def test_a_helper_that_cannot_be_compiled_is_refused_not_measured_as_something_else(monkeypatch):
    from backend.vision.vision_reflex import VisionReflexCompiler

    async def cannot(self):
        return None
    monkeypatch.setattr(VisionReflexCompiler, "ensure_ocr_binary", cannot)
    with pytest.raises(Refused, match="could not be compiled"):
        asyncio.run(level2.compiled_helper())


@pytest.mark.native("fast-capture-stream")
def test_the_keeper_keeps_the_newest_frame_of_each_wake_and_only_the_last_few():
    native_products.product("fast-capture-stream")
    ext = importlib.import_module("backend.native_extensions.fast_capture_stream")
    name = f"/jsb2.{os.getpid()}.{next(_SEQ)}"
    writer = ext.RingWriter(name)
    assert writer.open(W, H, 4), writer.last_error
    reader = ext.RingReader(name)
    assert reader.open(), reader.last_error

    async def keep():
        keeper = level2.Keeper(reader, most=3)
        keeper.start()
        for n in range(1, 6):
            writer.write(frame(n), n * 1000, status=0, dirty=[(0, 0, 4, 4)])
            await asyncio.sleep(0)
            await asyncio.sleep(0)
        keeper.stop()
        return list(keeper.kept)
    try:
        kept = asyncio.run(keep())
    finally:
        writer.close()
    assert [(at, int(pixels[0, 0, 0])) for at, pixels in kept] == [(3000, 3), (4000, 4), (5000, 5)]


# ------------------------------------------------------------------ noise is not a change (level 1's rule, used here)
def test_a_difference_within_the_sources_noise_is_its_own_outcome_not_a_change():
    said = {"changed": True, "dirty_given": True, "dirty_overflow": False, "size": (W, H), "source_size": (W, H),
            "dirty": [(0.0, 0.0, float(W), float(H))]}
    before, after = frame(30), frame(30)
    after[3, 5, 0] = 32
    assert level1.diff_box(before, after) == (5, 3, 1, 1) and level1.diff_box(before, after, above=2) is None
    noisy = level1.judge(before, after, [said], False, noise=2)
    assert level1.verdict(noisy) == "noise_and_said" and noisy["peak_levels"] == 2 and not noisy["differs"]
    assert level1.verdict(level1.judge(before, after, [{**said, "changed": False}], False, noise=2)) == "noise_not_said"
    assert level1.verdict(level1.judge(before, after, [said], False, noise=1)) == "changed_and_said"
    assert settings.number("noise_levels") >= 1


# ------------------------------------------------------------------ the command
def test_level2_is_a_command_whose_scenes_are_the_policys_reading_scenes():
    args = cli._arguments(["level2", "--condition", "working"])
    assert cli.LEVELS["level2"] == (2, level2) and args.scene is None
    assert {case.scene for case in cli._cases(args, "dark")} == set(settings.names("read", "scenes"))
    assert 2 in settings.whole_numbers("full_display", "levels")

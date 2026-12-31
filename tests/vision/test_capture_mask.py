"""Batch 0b-2b part 3: a field this request typed a secret into is masked out
of every picture taken while it may be on screen -- exactly, at the picture's
own scale -- and a picture that could not be masked does not leave the Mac
(backend/vision/capture_geometry.py, capture_mask.py, secret_vault).

Pictures are drawn here; the worker's field reads, the models and the
clients are stand-ins. Nothing reaches the desktop or a provider.
"""
from __future__ import annotations

import asyncio
import base64
import io
from types import SimpleNamespace

import numpy as np
import pytest

from backend.core import cursor_free
from backend.core import frame_gate
from backend.core import secret_vault as sv
from backend.vision import capture_mask as cm
from backend.vision import outgoing_picture
from backend.vision.capture_bracket import Bracketed, Shot
from backend.vision.capture_geometry import CaptureGeometry, union
from tests.support.painted_stand_in import recorded

#: The vision loop's pictures: the main display (1440 x 900 points) as 1280 x 800 pixels.
CU = CaptureGeometry(display_id=1, origin=(0.0, 0.0), size=(1440.0, 900.0), pixels=(1280, 800))


def png(size=(1280, 800), colour=(250, 250, 250)) -> str:
    from PIL import Image
    buffer = io.BytesIO()
    Image.new("RGB", size, colour).save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode()


def pixel(b64: str, xy):
    from PIL import Image
    return Image.open(io.BytesIO(base64.b64decode(b64))).convert("RGB").getpixel(xy)


async def shot(take):
    """A picture as the one way out makes it: the fields read, the picture taken, the fields read again,
    painted, encoded. ``(base64, cleared)``."""
    from PIL import Image
    seen = await cm.before()
    pixels = np.asarray(Image.open(io.BytesIO(base64.b64decode(await take()))).convert("RGB"))
    proved = Bracketed(Shot(pixels, 1, 1, CU), None)
    data, _size = outgoing_picture.encoded(outgoing_picture._paint(proved, [], await cm.after(seen, CU)))
    return base64.b64encode(data).decode(), sv.frame_is_cleared(data)


# ------------------------------------------------------------------ the one projection
def test_points_become_the_pictures_pixels_outward_and_clipped():
    assert CU.pixels_per_point == pytest.approx((1280 / 1440, 800 / 900))
    assert CU.to_pixels((720, 450, 90, 18)) == (640, 400, 720, 416)
    left, top, right, bottom = CU.to_pixels((720, 450, 90, 18), pad_points=4)
    assert (left, top) == (636, 396) and (right, bottom) == (724, 420)          # grown on every side
    assert CU.to_pixels((1400, 880, 200, 100)) == (1244, 782, 1280, 800)        # clipped to the picture
    assert CU.to_pixels((2000, 10, 50, 50)) is None                            # not in it at all
    off_main = CaptureGeometry(display_id=2, origin=(1440.0, 0.0), size=(1920.0, 1080.0), pixels=(1920, 1080))
    assert off_main.to_pixels((1540, 100, 10, 10)) == (100, 100, 110, 110)     # another display's own origin


def test_the_union_holds_where_the_field_was_and_where_it_went():
    assert union([(10, 10, 20, 10), (40, 30, 10, 10)]) == (10, 10, 40, 30)
    assert union([None, (1, 2, 3, 4)]) == (1, 2, 3, 4) and union([]) is None


# ------------------------------------------------------------------ the plan
def ok(frame):
    return {"ok": True, "frame": frame}


GONE = {"ok": False, "gone": True}
UNKNOWN = {"ok": False, "error": "the field's place cannot be read"}


def test_a_field_that_moved_while_the_picture_was_taken_is_masked_where_it_was_and_where_it_went():
    boxes = cm.plan([ok([720, 450, 90, 18])], [ok([720, 500, 90, 18])], CU, 0)
    assert boxes == [CU.to_pixels((720, 450, 90, 68))]


@pytest.mark.parametrize("before,after,expected", [
    (GONE, ok([10, 10, 10, 10]), "one box"),          # appeared during the capture: masked where it is
    (GONE, GONE, "none"),                             # not on the screen
    (UNKNOWN, ok([10, 10, 10, 10]), "refused"),       # there, but where it was cannot be told
    (ok([10, 10, 10, 10]), UNKNOWN, "refused"),
    (ok([10, 10, 10, 10]), {"ok": False, "frame": [10, 10, 10, 10]}, "refused"),      # a place it does not stand by
    (ok([10, 10, 10, 10]), ok(None), "refused"),
    (ok([10, 10, 10, 10]), ok([10, 10, 10]), "refused"),
])
def test_what_each_reading_means(before, after, expected):
    boxes = cm.plan([before], [after], CU, 0)
    assert {"one box": lambda b: b is not None and len(b) == 1, "none": lambda b: b == [],
            "refused": lambda b: b is None}[expected](boxes)


def test_without_its_geometry_or_with_readings_that_do_not_pair_nothing_is_planned():
    assert cm.plan([ok([1, 1, 1, 1])], [ok([1, 1, 1, 1])], None, 0) is None
    assert cm.plan([ok([1, 1, 1, 1])], [], CU, 0) is None
    assert cm.plan([ok([5000, 1, 1, 1])], [ok([5000, 1, 1, 1])], CU, 0) == []    # outside the picture


@pytest.mark.parametrize("said, given", [
    ({"capture_mask": {"padding_pt": 0}}, 0.0), ({"capture_mask": {"padding_pt": 0.5}}, 0.5), ({"capture_mask": {"padding_pt": -1}}, None),
    ({"capture_mask": {}}, None), ({"capture_mask": None}, None), ({}, None)])
def test_the_policy_names_the_padding(said, given, monkeypatch):
    from backend.core import policy_file
    assert cm.padding_points() >= 0                                              # as shipped
    monkeypatch.setattr(policy_file, "section", lambda name: said)
    if given is not None:
        assert cm.padding_points() == given
        return
    with pytest.raises(ValueError, match="padding_pt"):
        cm.padding_points()


# ------------------------------------------------------------------ a capture, bracketed
@pytest.fixture
def field(monkeypatch):
    """The worker's reads of a pinned field, in order, and the capture's place among them."""
    events = []
    readings = []

    async def pinned(pin, *, actuator=None):
        events.append(("read", pin))
        return readings.pop(0)
    monkeypatch.setattr(cursor_free, "pinned", pinned)
    monkeypatch.setattr(cm, "padding_points", lambda: 4.0)
    picture = png()

    async def take():
        events.append(("capture",))
        return picture
    return SimpleNamespace(events=events, readings=readings, take=take, picture=picture)


def test_with_no_field_tainted_a_picture_is_cleared_as_taken_and_nothing_is_read(field):
    async def go():
        with sv.turn_scope() as vault:
            out, cleared = await shot(field.take)
            from backend.core import tainted_fields
            return out, cleared, tainted_fields.frame_cleared(sv.frame_digest(out))
    out, cleared, recorded = asyncio.run(go())
    assert out == field.picture and cleared and recorded and field.events == [("capture",)]


def test_a_tainted_field_is_read_just_before_and_after_the_capture_and_masked(field):
    field.readings.extend([ok([720, 450, 90, 18]), ok([720, 452, 90, 18])])

    async def go():
        with sv.turn_scope() as vault:
            vault.taint("p1", 812, 3021)
            out, cleared = await shot(field.take)
            return out, cleared, sv.frames_leave_unmasked([out]), sv.frames_leave_unmasked([field.picture])
    out, cleared, masked_ok, raw_ok = asyncio.run(go())
    assert field.events == [("read", "p1"), ("capture",), ("read", "p1")]
    assert cleared and masked_ok is None and raw_ok is not None          # the masked picture leaves; the raw never
    assert pixel(out, (680, 408)) == (0, 0, 0) and pixel(out, (100, 100)) == (250, 250, 250)


def test_a_field_whose_place_cannot_be_told_leaves_the_picture_uncleared(field):
    field.readings.extend([ok([720, 450, 90, 18]), UNKNOWN])

    async def go():
        with sv.turn_scope() as vault:
            vault.taint("p1", 812, 3021)
            out, cleared = await shot(field.take)
            return out, cleared, sv.frames_leave_unmasked([out])
    out, cleared, held = asyncio.run(go())
    assert out == field.picture and not cleared and held is not None


def test_a_field_typed_into_while_the_picture_was_taken_leaves_it_uncleared(field):
    from backend.core import tainted_fields

    async def typed_meanwhile():
        tainted_fields.taint("p2", 812, 3021)
        return await field.take()

    async def go():
        with sv.turn_scope():
            return await shot(typed_meanwhile)
    _out, cleared = asyncio.run(go())
    assert not cleared and field.events == [("capture",)]


# ------------------------------------------------------------------ what may leave
def test_a_picture_leaves_a_tainted_turn_only_when_cleared():
    picture, other = png(), png(colour=(1, 2, 3))

    async def go():
        with sv.turn_scope() as vault:
            assert sv.frames_leave_unmasked([other]) is None                     # nothing typed yet
            sv.clear_frame(picture)
            vault.taint("p1", 812, 3021)
            return (sv.frames_leave_unmasked([picture]), sv.frames_leave_unmasked([picture, other]),
                    sv.frames_leave_unmasked(), sv.frames_leave_unmasked([f"data:image/png;base64,{picture}"]))
    alone, mixed, unnamed, as_uri = asyncio.run(go())
    assert alone is None and as_uri is None
    assert mixed is not None and unnamed is not None                            # every one, or none


def test_the_minds_jpeg_of_a_cleared_picture_is_cleared_too():
    from backend.vision.local_vision_client import LocalVisionClient
    client = LocalVisionClient(base_url="http://mind", model="jarvis-prime")
    picture = png()

    async def go():
        with sv.turn_scope() as vault:
            sv.clear_frame(picture)
            vault.taint("p1", 812, 3021)
            part, _size = client.encode(base64.b64decode(picture))
            raw, _ = client.encode(base64.b64decode(png(colour=(9, 9, 9))))
            return (sv.frames_leave_unmasked([part["image_url"]["url"]]),
                    sv.frames_leave_unmasked([raw["image_url"]["url"]]))
    cleared, uncleared = asyncio.run(go())
    assert cleared is None and uncleared is not None


def _block(data, *, cleared=False):
    """One picture asked about; *cleared*: through the screen gate first, as a real sender's is."""
    asked = [{"role": "user", "content": [{"type": "image", "source": {"type": "base64",
                                                                      "media_type": "image/png", "data": data}}]}]
    recorded(data)
    return frame_gate.require_payload_egress("screen_observation", asked) if cleared else asked


def test_the_seam_sends_a_cleared_picture_and_withholds_any_other(monkeypatch, tmp_path):
    from backend.core import spend_ledger as sl
    from backend.core import voice_brain_lane as lane
    from tests.support import fake_credentials as fake
    monkeypatch.setattr(sl, "ledger_path", lambda: tmp_path / "ledger.db")
    monkeypatch.setenv("ANTHROPIC_API_KEY", fake.ANTHROPIC_KEY)
    for env in ("JARVIS_CLAUDE_ENABLED", "JARVIS_PROVIDER_CLAUDE_DISABLED", "JARVIS_PAID_LANES_ENABLED"):
        monkeypatch.delenv(env, raising=False)
    sent = []

    class Messages:
        async def create(self, **body):
            sent.append(body)
            return SimpleNamespace(content=[SimpleNamespace(type="text", text="a form")],
                                   usage={"input_tokens": 10, "output_tokens": 2})
    monkeypatch.setattr(lane, "claude_client", lambda: SimpleNamespace(messages=Messages()))
    masked, raw = png(), png(colour=(5, 5, 5))

    async def go():
        with sv.turn_scope() as vault:
            sv.clear_frame(masked)
            vault.taint("p1", 812, 3021)
            answer = await lane.claude_message("screen_observation", _block(masked, cleared=True), max_tokens=16)
            with pytest.raises(lane.BrainFault) as fault:
                await lane.claude_message("screen_observation", _block(raw), max_tokens=16)
            return answer, fault.value.kind
    try:
        answer, kind = asyncio.run(go())
    finally:
        asyncio.run(sl.close_ledger())
    assert answer == "a form" and kind == "unsanitized" and len(sent) == 1
    assert sent[0]["messages"][0]["content"][0]["source"]["data"] == masked


# ------------------------------------------------------------------ the loop's capture
def test_the_loop_masks_its_picture_and_writes_to_disk_only_a_cleared_one(field, monkeypatch):
    from backend.vision.lean_loop import LeanVisionLoop

    async def look(*, actuator=None):
        return []
    monkeypatch.setattr(cursor_free, "look", look)
    loop = LeanVisionLoop.__new__(LeanVisionLoop)
    loop._screen_size = (1440, 900)
    written = []
    loop._emit_perception_artifact = lambda b64, source: written.append(b64)

    async def capture():
        return (await shot(field.take))[0]
    loop._capture_cu_png = capture

    async def go(readings):
        field.readings[:] = readings
        with sv.turn_scope() as vault:
            vault.taint("p1", 812, 3021)
            return await loop._capture_cu_screenshot()
    masked = asyncio.run(go([ok([720, 450, 90, 18]), ok([720, 450, 90, 18])]))
    assert pixel(masked, (680, 408)) == (0, 0, 0) and written == [masked]
    raw = asyncio.run(go([UNKNOWN, UNKNOWN]))
    assert raw == field.picture and written == [masked]                           # not written: not cleared


def test_a_pinned_field_whose_place_cannot_be_read_is_not_called_gone(monkeypatch):
    from backend.ghost_hands import ax_windows
    from backend.ghost_hands import cgevent_worker as worker
    node = object()
    monkeypatch.setitem(worker._PINS, "p9", (node, 812))
    monkeypatch.setattr(ax_windows, "_attr", lambda n, name: "AXTextField" if name == "AXRole" else None)
    monkeypatch.setattr(ax_windows, "frame", lambda n: None)
    answer = worker._do_ax_pinned({"pin": "p9"})
    assert answer["ok"] is False and "gone" not in answer


def test_a_fraction_of_a_pixel_is_covered_never_left_out():
    left, top, right, bottom = CU.to_pixels((721, 451, 90, 18))          # 640.9, 400.9 ... 720.9, 416.9
    assert (left, top, right, bottom) == (640, 400, 721, 417)


def test_a_display_below_the_main_one_is_measured_from_its_own_top():
    below = CaptureGeometry(display_id=3, origin=(0.0, 900.0), size=(1440.0, 900.0), pixels=(1440, 900))
    assert below.to_pixels((10, 1000, 20, 10)) == (10, 100, 30, 110)


def test_a_policy_without_its_padding_clears_nothing(field, monkeypatch):
    field.readings.extend([ok([1, 1, 1, 1]), ok([1, 1, 1, 1])])

    def missing():
        raise ValueError("vision_loop.capture_mask.padding_pt is not in the policy")
    monkeypatch.setattr(cm, "padding_points", missing)

    async def go():
        with sv.turn_scope() as vault:
            vault.taint("p1", 812, 3021)
            return await shot(field.take)
    _out, cleared = asyncio.run(go())
    assert not cleared
    from backend.core import tainted_fields
    tainted_fields.reset_for_tests()
    assert asyncio.run(cm.after(cm.Before((), ()), CU)) == []                    # nothing typed: nothing to pad


def test_the_mind_is_not_shown_a_picture_that_was_not_cleared():
    from backend.vision.local_vision_client import LocalVisionClient, _images_in
    client = LocalVisionClient(base_url="http://mind", model="jarvis-prime")
    cleared_picture, raw = recorded(png()), recorded(png(colour=(7, 7, 7)))

    async def go():
        with sv.turn_scope() as vault:
            sv.clear_frame(cleared_picture)
            vault.taint("p1", 812, 3021)
            part, _ = client.encode(base64.b64decode(raw))
            answer = await client.chat([{"role": "user", "content": [part, {"type": "text", "text": "what"}]}])
            ok_part, _ = client.encode(base64.b64decode(cleared_picture))
            return answer, sv.frames_leave_unmasked(_images_in([{"role": "user", "content": [ok_part]}]))
    answer, cleared_check = asyncio.run(go())
    assert answer.ok is False and answer.error.startswith("withheld")
    assert cleared_check is None


# ------------------------------------------------------------------ across turns (the field outlives the vault)
def test_the_next_command_masks_the_field_the_last_one_typed_a_secret_into(field):
    """"Type my code here", then "what's on my screen?": two turns. The first
    turn's vault (the value) is wiped; the field still shows the digits, so
    the second turn's picture is masked for it."""
    field.readings.extend([ok([720, 450, 90, 18]), ok([720, 450, 90, 18])])

    async def first_turn():
        with sv.turn_scope() as vault:
            vault.taint("p1", 812, 3021)

    async def second_turn():
        with sv.turn_scope():
            out, cleared = await shot(field.take)
            return out, cleared, sv.frames_leave_unmasked([out]), sv.frames_leave_unmasked([field.picture])
    asyncio.run(first_turn())
    out, cleared, masked_ok, raw_ok = asyncio.run(second_turn())
    assert cleared and masked_ok is None and raw_ok is not None
    assert pixel(out, (680, 408)) == (0, 0, 0)


def test_no_secret_value_is_kept_past_the_turn_only_where_the_field_is():
    from backend.core import tainted_fields

    async def turn():
        with sv.turn_scope() as vault:
            token = vault.hold("spoken_code", "439182")
            vault.taint("p1", 812, 3021)
            return token, vault
    token, vault = asyncio.run(turn())
    assert vault.value(token) is None                                  # the value: wiped with the turn
    [kept] = tainted_fields.active()
    assert (kept.pin, kept.pid, kept.window_id) == ("p1", 812, 3021)
    assert "439182" not in repr(kept) and "439182" not in repr(tainted_fields._cleared)


@pytest.mark.parametrize("reading", [GONE, {"ok": True, "frame": [1, 1, 1, 1], "empty": True}])
def test_a_field_gone_or_emptied_is_released_and_pictures_leave_again(field, reading):
    from backend.core import tainted_fields
    field.readings.extend([ok([1, 1, 1, 1]), reading])
    tainted_fields.taint("p1", 812, 3021)

    async def go():
        with sv.turn_scope():
            out, cleared = await shot(field.take)
            return cleared, tainted_fields.active(), sv.frames_leave_unmasked([png(colour=(3, 3, 3))])
    cleared, still, later = asyncio.run(go())
    assert cleared and still == () and later is None


def test_a_field_still_there_is_never_released_by_time(field, monkeypatch):
    from backend.core import tainted_fields
    monkeypatch.setattr(tainted_fields, "unlocated_ttl_s", lambda: 0.001)
    tainted_fields.taint("p1", 812, 3021)
    tainted_fields.taint("", 812, 3021)                    # an unlocated one beside it: its time runs out
    import time as _t
    _t.sleep(0.01)
    assert [f.pin for f in tainted_fields.active()] == ["p1"]


def test_a_field_that_could_not_be_kept_withholds_every_picture_until_its_time_is_up(field, monkeypatch):
    from backend.core import tainted_fields
    tainted_fields.taint("", 812, 3021)

    async def go():
        with sv.turn_scope():
            return await shot(field.take)
    out, cleared = asyncio.run(go())
    assert not cleared and sv.frames_leave_unmasked([out]) is not None
    monkeypatch.setattr(tainted_fields, "unlocated_ttl_s", lambda: 0.001)
    import time as _t
    _t.sleep(0.01)
    assert tainted_fields.active() == () and sv.frames_leave_unmasked([out]) is None


def test_each_field_that_could_not_be_kept_counts_on_its_own():
    from backend.core import tainted_fields
    tainted_fields.taint("", 812, 1)
    tainted_fields.taint("", 813, 2)
    assert len(tainted_fields.active()) == 2 and all(not f.located for f in tainted_fields.active())


def test_the_hands_taint_a_field_they_could_not_keep_as_unlocated():
    import inspect

    from backend.core import app_hands
    source = inspect.getsource(app_hands._act)
    assert "tainted_fields.taint(" in source and 'if pinned.get("ok") else ""' in source


def test_the_worker_says_a_kept_field_is_empty_by_its_length_only(monkeypatch):
    from backend.ghost_hands import ax_windows
    from backend.ghost_hands import cgevent_worker as worker
    node = object()
    monkeypatch.setitem(worker._PINS, "p8", (node, 812))
    values = {"AXRole": "AXTextField", "AXWindow": "w", "AXValue": ""}
    monkeypatch.setattr(ax_windows, "_attr", lambda n, name: values.get(name))
    monkeypatch.setattr(ax_windows, "frame", lambda n: [1, 2, 3, 4])
    monkeypatch.setattr(ax_windows, "describe_window", lambda pid, w: {"window_id": 9, "frame": [0, 0, 9, 9]})
    assert worker._do_ax_pinned({"pin": "p8"})["empty"] is True
    values["AXValue"] = None                                # no value to read: not known to be empty
    assert worker._do_ax_pinned({"pin": "p8"})["empty"] is False
    values["AXValue"] = "439182"
    answer = worker._do_ax_pinned({"pin": "p8"})
    assert answer["empty"] is False and "439182" not in repr(answer)

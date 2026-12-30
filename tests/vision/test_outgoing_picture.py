"""The one way out: judged, taken with proof, judged again, painted at full size, then made small."""
from __future__ import annotations

import asyncio
import io
from types import SimpleNamespace as NS

import numpy as np
import pytest
from PIL import Image

from backend.core import capture_gate, painted_pictures, policy_file, secret_vault
from backend.core.egress_verdict import CLEAN, sensitive, unknown
from backend.core.secure_input import SecureInput
from backend.vision import capture_mask, outgoing_picture as out, sending_rule, window_facts
from backend.vision.capture_bracket import Bracketed, NotBracketed, Shot
from backend.vision.capture_geometry import CaptureGeometry
from backend.vision.sending_rule import Unreadable
from backend.vision.window_facts import Glance, Placed

PLACE = CaptureGeometry(1, (0.0, 0.0), (20.0, 10.0), (40, 20))
LEFT, RIGHT = Placed(1, 10, 0, (0.0, 0.0, 10.0, 10.0)), Placed(2, 20, 0, (10.0, 0.0, 10.0, 10.0))
OPEN = SecureInput(False, None, None, False)


class Desk:
    """Everything the choke point asks, scripted; ``said`` is each judging of the windows, in turn."""

    def __init__(self, monkeypatch):
        self.did, self.said = [], [{1: CLEAN, 2: CLEAN}, {1: CLEAN, 2: CLEAN}]
        self.first = self.seen = Glance((LEFT, RIGHT), OPEN)
        self.secrets, self.raises = [], None
        self.stream = NS(window_id=0, display_id=0, readable=True, take_now=lambda: None)
        self.picture = np.full((20, 40, 3), 200, np.uint8)
        monkeypatch.setattr(sending_rule, "rule", lambda: "the rule")
        monkeypatch.setattr(window_facts, "verdicts", self.verdicts)
        monkeypatch.setattr(out, "_proved", self.proved)
        monkeypatch.setattr(capture_mask, "before", self.before)
        monkeypatch.setattr(capture_mask, "after", self.after)

    def glance(self):
        self.did.append("glance")
        return self.first

    async def verdicts(self, seen, known, *, mac, worker):
        assert known == "the rule" and mac is self and worker == "worker"
        self.did.append(("judged", seen))
        return self.said.pop(0)

    async def before(self):
        self.did.append("fields before")
        return "before"

    async def after(self, seen, place):
        assert (seen, place) == ("before", PLACE)
        self.did.append("fields after")
        return self.secrets

    def proved(self, stream, mac):
        assert stream is self.stream and mac is self
        self.did.append("picture")
        if self.raises is not None:
            raise self.raises
        return Bracketed(Shot(self.picture, 1, 1, PLACE), self.seen)

    def go(self):
        return asyncio.run(out.of(self.stream, mac=self, worker="worker"))


@pytest.fixture
def desk(monkeypatch):
    monkeypatch.setattr(painted_pictures, "_painted", type(painted_pictures._painted)())
    return Desk(monkeypatch)


def black(picture, where):
    left, top, right, bottom = where
    inside = np.zeros(picture.shape[:2], bool)
    inside[top:bottom, left:right] = True
    return bool((picture[inside] == 0).all() and (picture[~inside] == 200).all())


def test_what_is_all_clean_goes_as_captured_and_the_windows_are_judged_on_both_sides(desk):
    desk.seen = Glance((LEFT, RIGHT), SecureInput(False, None, None, True))
    desk.first = desk.seen
    desk.seen = Glance((LEFT, RIGHT), OPEN)
    got = desk.go()
    assert (got.pixels == 200).all() and got.boxes == () and got.place == PLACE and got.secrets == CLEAN
    assert desk.did == ["fields before", "glance", ("judged", desk.first), "picture", ("judged", desk.seen), "fields after"]


@pytest.mark.parametrize("first, again", [
    ({1: CLEAN, 2: sensitive("mail_app")}, {1: CLEAN, 2: CLEAN}),
    ({1: CLEAN, 2: CLEAN}, {1: CLEAN, 2: sensitive("protected_page")}),
    ({1: CLEAN, 2: CLEAN}, {1: CLEAN, 2: unknown("window_unread")}),
    ({1: CLEAN}, {1: CLEAN, 2: CLEAN}),
    ({1: CLEAN, 2: CLEAN}, {1: CLEAN})])
def test_a_window_either_judging_doubts_is_painted_at_full_size(desk, first, again):
    """The last two: a window that appeared after the first judging, or that the second did not know."""
    desk.said = [first, again]
    got = desk.go()
    assert black(got.pixels, (20, 0, 40, 20)) and got.boxes == ((20, 0, 40, 20),)
    assert (desk.picture == 200).all()                   # the captured picture itself is left as it was


def test_the_window_holding_secure_entry_when_the_picture_was_taken_is_painted(desk):
    desk.seen = Glance((LEFT, RIGHT), SecureInput(True, 10, None, False))
    assert black(desk.go().pixels, (0, 0, 20, 20))


def test_a_field_a_secret_was_typed_into_is_painted_too_and_one_that_cannot_be_placed_is_said(desk):
    desk.secrets = [(2, 3, 5, 6)]
    got = desk.go()
    assert black(got.pixels, (2, 3, 5, 6)) and got.secrets == CLEAN and got.boxes == ((2, 3, 5, 6),)
    desk.said, desk.secrets = [{1: CLEAN, 2: CLEAN}] * 2, None
    assert desk.go().secrets == unknown("secret_field_unplaced")


@pytest.mark.parametrize("raised, reason", [
    (NotBracketed("stale_frame"), "stale_frame"), (Unreadable("no windows"), "screen_unread"),
    (out.NotMasked("scaled"), "screen_unread"), (capture_gate.CapturePaused("x"), "sight_paused"),
    (out.NoPicture("display_unread"), "display_unread")])
def test_whatever_cannot_be_proved_is_no_picture_with_its_reason(desk, raised, reason):
    desk.raises = raised
    with pytest.raises(out.NoPicture) as said:
        desk.go()
    assert said.value.reason == reason


@pytest.mark.parametrize("change", [{"window_id": 7}, {"readable": False}, None])
def test_only_a_running_stream_of_a_whole_display_is_looked_at(desk, change):
    desk.stream = None if change is None else NS(**{**vars(desk.stream), **change})
    with pytest.raises(out.NoPicture) as said:
        desk.go()
    assert said.value.reason == "stream_unreadable" and desk.did == []


# -- taken from the stream --------------------------------------------------------------------------------

def test_the_picture_comes_from_the_streams_own_ring_and_its_reader_is_closed(monkeypatch):
    closed, given = [], {}
    reader = NS(close=lambda: closed.append(1))
    stream = NS(display_id=7, new_reader=lambda: reader, take_now="take now")
    monkeypatch.setattr(out, "_place_of", lambda display: ("place of", display))
    monkeypatch.setattr("backend.vision.ring_shot.taker", lambda *a, **k: given.update(a=a, k=k) or "take")

    def bracketed(take, glance, bounds):
        assert (take, glance) == ("take", "glance") and bounds == out.limits() and not closed
        raise NotBracketed("screen_changed")
    monkeypatch.setattr(out, "bracketed", bracketed)
    with pytest.raises(NotBracketed):
        out._proved(stream, NS(glance="glance"))
    assert closed == [1] and given["a"] == (reader, "take now", ("place of", 7))
    assert given["k"] == {"pause_s": policy_file.section("vision_egress")["bracket"]["poll_ms"] / 1000}
    stream.new_reader = lambda: None
    with pytest.raises(out.NoPicture) as said:
        out._proved(stream, NS(glance="glance"))
    assert said.value.reason == "stream_unreadable"


def test_where_the_picture_is_comes_from_the_display_streamed(monkeypatch):
    import sys
    rects = {5: (0, 0, 1440, 900), 9: (1440, -100, 1920, 1080), 8: (0, 0, 0, 5), 7: (0, 0, 5, 0), 6: (0, 0, 1, 1)}

    def bounds(display):
        x, y, w, h = rects[display]
        return NS(origin=NS(x=x, y=y), size=NS(width=w, height=h))
    monkeypatch.setitem(sys.modules, "Quartz", NS(CGMainDisplayID=lambda: 5, CGDisplayBounds=bounds))
    assert out._place_of(0)(2880, 1800) == CaptureGeometry(5, (0.0, 0.0), (1440.0, 900.0), (2880, 1800))
    assert out._place_of(9)(1920, 1080) == CaptureGeometry(9, (1440.0, -100.0), (1920.0, 1080.0), (1920, 1080))
    assert out._place_of(6)(1, 1).size == (1.0, 1.0)
    for unread in (8, 7):
        with pytest.raises(out.NoPicture) as said:
            out._place_of(unread)
        assert said.value.reason == "display_unread" and "display_unread" in str(said.value)


def test_the_main_display_is_streamed_by_its_one_owner(monkeypatch):
    from backend.vision.vision_activator import VisionActivator
    owner = NS()
    monkeypatch.setattr(VisionActivator, "get_instance", classmethod(lambda cls: owner))

    async def started():
        return "the stream"

    async def of(stream):
        return ("painted", stream)

    async def refused():
        raise RuntimeError("not permitted")
    monkeypatch.setattr(out, "of", of)
    owner.stream = started
    assert asyncio.run(out.of_main_display()) == ("painted", "the stream")
    owner.stream = refused
    with pytest.raises(out.NoPicture) as said:
        asyncio.run(out.of_main_display())
    assert said.value.reason == "stream_unreadable"


# -- made small ------------------------------------------------------------------------------------------------

@pytest.fixture
def painted(desk):
    desk.said = [{1: CLEAN, 2: sensitive("mail_app")}, {1: CLEAN, 2: CLEAN}]
    return desk.go()


def test_a_shrunk_picture_was_painted_first_so_nothing_private_is_blended_into_its_edge(painted):
    data, size = out.encoded(painted, size=(10, 5))
    seen = np.asarray(Image.open(io.BytesIO(data)))
    assert size == (10, 5) and seen.shape == (5, 10, 3) and (seen[:, 6:] <= 12).all()
    assert painted_pictures.all_painted([data]) and secret_vault.frame_is_cleared(data)


@pytest.mark.parametrize("asked, size", [
    ({}, (40, 20)), ({"longest": 20}, (20, 10)), ({"longest": 40}, (40, 20)), ({"longest": 100}, (40, 20)),
    ({"box": (4, 2, 10, 5)}, (6, 3)), ({"box": (0, 0, 40, 1), "longest": 10}, (10, 1)),
    ({"box": (0, 0, 1, 20), "longest": 10}, (1, 10))])
def test_its_size_is_what_was_asked_and_a_part_is_cut_where_it_was_asked(painted, asked, size):
    data, said = out.encoded(painted, **asked)
    seen = Image.open(io.BytesIO(data))
    assert said == size == seen.size and seen.format == "PNG"


def test_a_part_holds_the_pixels_of_its_place(painted):
    painted.pixels[2:5, 4:10] = 77
    assert (np.asarray(Image.open(io.BytesIO(out.encoded(painted, box=(4, 2, 10, 5))[0]))) == 77).all()


def test_a_jpegs_quality_is_the_senders_or_the_policys(painted, monkeypatch):
    noisy = np.random.default_rng(1).integers(0, 255, painted.pixels.shape, np.uint8)
    painted.pixels[:] = noisy
    said = policy_file.section("vision_egress")["sending"]["jpeg_quality"]
    by_policy, by_sender = (out.encoded(painted, kind="JPEG", **q)[0] for q in ({}, {"quality": 10}))
    assert by_policy == out.encoded(painted, kind="JPEG", quality=said)[0] and len(by_sender) < len(by_policy)
    assert Image.open(io.BytesIO(by_policy)).format == "JPEG"


def test_a_picture_with_a_secret_field_that_could_not_be_placed_is_painted_but_not_cleared(desk):
    desk.secrets = None
    data, _size = out.encoded(desk.go())
    assert painted_pictures.all_painted([data]) and not secret_vault.frame_is_cleared(data)


def test_what_is_asked_of_this_mac_is_remembered_and_the_hands_worker_answers_for_windows(monkeypatch):
    """An app's signature is checked once a launch only when the same reader is kept."""
    from backend.core import cursor_free
    monkeypatch.setattr(out, "_mac", None)
    one = out._this_mac()
    assert isinstance(one, window_facts.Mac) and out._this_mac() is one
    monkeypatch.setattr(cursor_free, "worker", lambda: "the hands")
    assert out._worker() == "the hands"


def test_a_picture_asked_for_with_nothing_named_asks_this_mac_and_the_hands(desk, monkeypatch):
    monkeypatch.setattr(out, "_this_mac", lambda: desk)
    monkeypatch.setattr(out, "_worker", lambda: "worker")
    assert asyncio.run(out.of(desk.stream)).secrets == CLEAN

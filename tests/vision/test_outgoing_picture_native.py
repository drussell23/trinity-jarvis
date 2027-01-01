"""The one way out against a real frame ring, end to end: the bracket, the ring, the painting, the bytes.

The ring is written by ``RingWriter`` (the stream's own commit) and read as the stream's reader reads it;
only the screen, the windows and their verdicts are stood in. Nothing is captured.
"""
from __future__ import annotations

import asyncio
import importlib
import io
import itertools
import os
import time
from types import SimpleNamespace as NS

import numpy as np
import pytest
from PIL import Image

from backend.core.egress_verdict import CLEAN, sensitive
from backend.core.secure_input import SecureInput
from backend.vision import outgoing_picture as out, sending_rule, window_facts
from backend.vision.capture_bracket import limits
from backend.vision.capture_geometry import CaptureGeometry
from backend.vision.shm_frame_reader import ShmFrameReader
from backend.vision.window_facts import Glance, Placed
from tests import native_products

pytestmark = pytest.mark.native("fast-capture-stream")
_SEQ = itertools.count()
W, H = 64, 32
OPEN = SecureInput(False, None, None, False)
NOTES, MAIL = Placed(1, 10, 0, (0.0, 0.0, 32.0, 32.0)), Placed(2, 20, 0, (32.0, 0.0, 32.0, 32.0))
STILL = Glance((NOTES, MAIL), OPEN)
MOVED = Glance((NOTES, Placed(2, 20, 0, (16.0, 0.0, 32.0, 32.0))), OPEN)


class Screen:
    """A display and its stream. *seen*: what each look at the windows finds, the last for good."""
    display_id = window_id = 0
    readable = True

    def __init__(self, seen):
        native_products.product("fast-capture-stream")
        self.ext = importlib.import_module("backend.native_extensions.fast_capture_stream")
        self.ring = f"/jfop.{os.getpid()}.{next(_SEQ)}"
        self.writer = self.ext.RingWriter(self.ring)
        assert self.writer.open(W, H, 4), self.writer.last_error
        self.seen, self.answers, self.asked, self.looks = list(seen), True, 0, 0

    def shows(self, value, **said):
        self.writer.write(np.full((H, W, 4), value, np.uint8), time.monotonic_ns(), **said)

    def take_now(self):
        self.asked += 1
        if self.answers:
            self.shows(200, asked_ns=time.monotonic_ns())

    def new_reader(self):
        reader = ShmFrameReader(self.ring.encode())
        return reader if reader.open() else None

    def glance(self):
        self.looks += 1
        return self.seen.pop(0) if len(self.seen) > 1 else self.seen[0]


@pytest.fixture
def screen(monkeypatch):
    made = []

    async def verdicts(seen, known, *, mac, worker):
        return {w.window_id: sensitive("mail_app") if w.window_id == 2 else CLEAN for w in seen.windows}
    monkeypatch.setattr(window_facts, "verdicts", verdicts)
    monkeypatch.setattr(sending_rule, "rule", lambda: None)
    monkeypatch.setattr(out, "_place_of", lambda display: lambda w, h: CaptureGeometry(
        1, (0.0, 0.0), (float(W), float(H)), (w, h)))

    def make(*seen):
        made.append(Screen(seen))
        return made[-1]
    yield make
    for one in made:
        one.writer.close()


def taken(screen):
    return asyncio.run(out.of(screen, mac=screen, worker=NS()))


def refused(screen):
    with pytest.raises(out.NoPicture) as said:
        taken(screen)
    return said.value.reason


def test_a_still_screen_is_pictured_on_request_and_what_stays_home_never_reaches_the_bytes(screen):
    one = screen(STILL)
    one.shows(90)                                             # what the ring held before: never used
    data, _size = out.encoded(taken(one))
    sent = np.asarray(Image.open(io.BytesIO(data)))
    assert one.asked == 1 and (sent[:, :32] == 200).all() and (sent[:, 32:] == 0).all()


def test_a_window_that_moves_while_the_picture_is_taken_costs_that_picture_and_the_next_masks_it_where_it_is(screen):
    one = screen(STILL, STILL, MOVED)                         # judged; before; after: it moved
    sent = taken(one).pixels
    assert one.asked == 2 and (sent[:, 16:48] == 0).all() and (sent[:, 48:] == 200).all()


def test_a_screen_that_never_holds_still_is_never_sent(screen):
    one = screen(*[STILL, MOVED] * 20)
    assert refused(one) == "screen_changed" and one.asked == limits().attempts


def test_a_frame_the_ring_already_held_is_never_the_answer_however_long_it_waits(screen):
    one = screen(STILL)
    one.answers = False
    one.shows(90, display_time_ns=time.monotonic_ns())        # a moment ago: still before the asking
    assert refused(one) == "no_frame_in_time" and one.asked == limits().attempts


def test_a_frame_that_comes_late_but_shows_an_earlier_moment_is_never_the_answer(screen):
    one = screen(STILL)
    old = time.monotonic_ns()

    def late():
        one.asked += 1
        one.shows(90, display_time_ns=old)
    one.take_now = late
    assert refused(one) == "no_frame_in_time"


def test_a_ring_that_cannot_be_opened_is_no_picture(screen):
    one = screen(STILL)
    one.writer.close()
    assert refused(one) == "stream_unreadable"

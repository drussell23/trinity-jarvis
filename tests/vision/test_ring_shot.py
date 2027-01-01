"""One picture from the ring, shown between two moments: a fresh frame, or one asked for once."""
from __future__ import annotations

import numpy as np
import pytest

from backend.vision.capture_bracket import Shot
from backend.vision.ring_shot import taker

MS = 1_000_000
FRAME = np.zeros((4, 6, 3), dtype=np.uint8)


class Ring:
    """A ring whose frames are committed at given moments: ``at -> (shown, came)`` in ms."""

    def __init__(self, frames=(), answers=None):
        self.now, self.frames, self.answers = 0, dict(frames), answers
        self.asked, self.read, self.pauses, self.last_info = [], 0, [], {}

    def counter(self):
        return 5 + sum(1 for at in self.frames if at * MS <= self.now)

    def read_current(self, rgb):
        assert rgb
        self.read += 1
        shown, came = self.frames[max(at for at in self.frames if at * MS <= self.now)]
        self.last_info = {"display_time_ns": round(shown * MS), "capture_ns": round(came * MS)}
        return FRAME, self.counter()

    def ask(self):
        self.asked.append(self.now / MS)
        if self.answers is not None:
            done = self.now / MS + self.answers
            self.frames[done] = (self.now / MS, done)

    def pause(self, seconds):
        self.pauses.append(seconds)
        self.now += round(seconds * 1e9)

    def take(self, not_before=20, until=100, pause_s=0.002):
        go = taker(self, self.ask, lambda w, h: (w, h), pause_s=pause_s, clock=lambda: self.now, pause=self.pause)
        return go(not_before * MS, until * MS)


def test_a_frame_the_screen_showed_late_enough_is_taken_and_nothing_is_asked_for():
    ring = Ring({18: (20, 18)})
    assert ring.take() == Shot(FRAME, 20 * MS, 20 * MS, (6, 4)) and ring.asked == []


@pytest.mark.parametrize("shown", [19.9, 0])
def test_an_older_frame_or_one_that_does_not_say_when_is_passed_over(shown):
    ring = Ring({10: (shown, 10)})
    assert ring.take() is None and ring.read == 1 and ring.asked == [20.0]


def test_a_frame_already_there_is_not_even_copied():
    ring = Ring({0: (0, 0)})
    assert ring.take() is None and ring.read == 0


def test_a_still_screen_is_asked_once_when_the_moment_comes_and_its_answer_spans_the_asking():
    ring = Ring(answers=30)
    assert ring.take() == Shot(FRAME, 20 * MS, 50 * MS, (6, 4)) and ring.asked == [20.0]


def test_it_gives_up_when_told_and_never_sleeps_past_it():
    ring = Ring(answers=200)
    assert ring.take(until=101, pause_s=0.004) is None
    assert ring.now == 101 * MS and ring.pauses[-1] == pytest.approx(0.001) and len(ring.asked) == 1


def test_an_unreadable_frame_is_no_picture():
    ring = Ring({10: (30, 30)})
    ring.read_current = lambda rgb: (None, 0)
    assert ring.take() is None

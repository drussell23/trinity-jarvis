"""What is painted out of a picture before it may leave the Mac (operator rule W2(a), spec 13.4)."""
from __future__ import annotations

import random

import numpy as np
import pytest

from backend.core.egress_verdict import CLEAN, sensitive, unknown
from backend.vision import sending_mask
from backend.vision.capture_geometry import CaptureGeometry
from backend.vision.sending_mask import NotMasked, Window

BANK, SAFE = 200, 50                                       # the shade each window is drawn in


def place(points=(100, 60), scale=1.0, origin=(0.0, 0.0)):
    return CaptureGeometry(1, origin, (float(points[0]), float(points[1])),
                           (round(points[0] * scale), round(points[1] * scale)))


def bank(frame, window_id=1, **said):
    return Window(window_id, frame, **said)


def safe(frame, window_id=2, **said):
    return Window(window_id, frame, verdict=CLEAN, **said)


def drawn(windows, where):
    """The screen with *windows* on it, back to front, each in its shade."""
    picture = np.full((where.pixels[1], where.pixels[0], 3), SAFE, dtype=np.uint8)
    for window in reversed(windows):
        box = where.to_pixels(window.frame)
        if box is not None:
            picture[box[1]:box[3], box[0]:box[2]] = SAFE if window.verdict == CLEAN else BANK
    return picture


def sent(windows, where):
    return sending_mask.masked(drawn(windows, where), windows, where)[0]


def test_a_protected_window_is_gone_and_the_rest_is_as_it_was():
    where = place()
    windows = [bank((10, 10, 30, 20)), safe((50, 10, 30, 20))]
    out = sent(windows, where)
    assert (out[10:30, 10:40] == sending_mask.PAINT).all()
    kept = np.ones(out.shape[:2], bool)
    kept[10:30, 10:40] = False
    assert (out[kept] == drawn(windows, where)[kept]).all()


def test_a_window_nobody_vouched_for_is_painted():
    assert sending_mask.protected_parts([Window(9, (0, 0, 5, 5))]) == [(0, 0, 5, 5)]


@pytest.mark.parametrize("said", [True, 1, "yes", None, unknown("x"), sensitive("x")])
def test_only_a_clean_verdict_sends_or_covers(said):
    behind = bank((0, 0, 10, 10))
    assert sending_mask.protected_parts([Window(9, (0, 0, 5, 5), verdict=said)])
    assert sending_mask.protected_parts([safe((0, 0, 10, 10), covers=said), behind]) == [behind.frame]


def test_the_picture_that_was_captured_is_not_touched():
    where = place()
    windows = [bank((0, 0, 100, 60))]
    before = drawn(windows, where)
    sending_mask.masked(before, windows, where)
    assert (before == BANK).all()


def test_behind_an_opaque_window_only_what_shows_is_painted():
    where = place()
    windows = [safe((20, 10, 40, 30), covers=CLEAN), bank((10, 0, 80, 60))]
    out = sent(windows, where)
    assert (out[10:40, 20:60] == SAFE).all()
    assert not (out == BANK).any()


def test_behind_a_window_that_may_be_seen_through_all_of_it_is_painted():
    out = sent([safe((20, 10, 40, 30)), bank((10, 0, 80, 60))], place())
    assert (out[0:60, 10:90] == sending_mask.PAINT).all()


def test_a_window_behind_covers_nothing_in_front_of_it():
    out = sent([bank((10, 10, 30, 20)), safe((0, 0, 100, 60), covers=CLEAN)], place())
    assert (out[10:30, 10:40] == sending_mask.PAINT).all()


def test_two_covers_leave_only_what_neither_hides():
    front = [safe((0, 0, 50, 60), 2, covers=CLEAN), safe((50, 0, 50, 30), 3, covers=CLEAN)]
    parts = sending_mask.protected_parts([*front, bank((0, 0, 100, 60))])
    assert parts == [(50, 30, 50, 30)]


@pytest.mark.parametrize("cover, left", [
    ((0, 0, 10, 10), []), ((-5, -5, 50, 50), []), ((10, 0, 5, 10), [(0, 0, 10, 10)]), ((0, 10, 10, 5), [(0, 0, 10, 10)]),
    ((15, 0, 5, 10), [(0, 0, 10, 10)]), ((0, 15, 10, 5), [(0, 0, 10, 10)]), ((-9, 0, 5, 10), [(0, 0, 10, 10)]),
    ((4, 4, 2, 2), [(0, 0, 10, 4), (0, 6, 10, 4), (0, 4, 4, 2), (6, 4, 4, 2)])])
def test_what_a_cover_leaves(cover, left):
    assert sending_mask.protected_parts([safe(cover, covers=CLEAN), bank((0, 0, 10, 10))]) == left


def test_a_crop_keeps_nothing_of_a_bank_window_at_its_edge():
    where = CaptureGeometry(1, (30.0, 10.0), (20.0, 20.0), (40, 40))        # a crop, two pixels a point
    out = sent([bank((0, 0, 30.25, 60)), bank((49.75, 0, 50, 60), 3)], where)
    assert (out[:, 0] == sending_mask.PAINT).all() and (out[:, 39] == sending_mask.PAINT).all()
    assert (out[:, 1:39] == SAFE).all()


@pytest.mark.parametrize("scale", [1.0, 1.5, 2.0])
def test_after_scaling_no_trace_of_it_is_left(scale):
    """Painted at full size, then shrunk: what is around it is mixed with paint, never with the bank."""
    from PIL import Image

    where = place(scale=scale)
    windows = [bank((10.3, 10.7, 30.1, 20.9)), safe((0, 0, 100, 60), 2)]
    small = Image.fromarray(sent(windows, where)).resize((40, 24), Image.Resampling.BOX)
    assert np.asarray(small).max() <= SAFE
    late = Image.fromarray(drawn(windows, where)).resize((40, 24), Image.Resampling.BOX)
    assert np.asarray(late).max() > SAFE                   # shrunk first, the bank's shade is in it


def test_a_window_outside_the_picture_paints_nothing():
    windows = [bank((500, 500, 10, 10))]
    assert sending_mask.boxes(windows, place()) == []


def test_a_picture_already_scaled_is_refused():
    where = place(scale=2.0)
    with pytest.raises(NotMasked, match="size"):
        sending_mask.masked(np.zeros((60, 100, 3), np.uint8), [], where)


@pytest.mark.parametrize("frame", [(0, 0, float("nan"), 5), (float("inf"), 0, 5, 5), (0, 0, -1, 5), (0, 0, 5, -1), (0, 0, 5)])
@pytest.mark.parametrize("said", [CLEAN, unknown("x")])
def test_a_window_whose_place_cannot_be_told_leaves_no_picture(frame, said):
    with pytest.raises(NotMasked, match="place"):
        sending_mask.protected_parts([Window(1, frame, verdict=said)])


def test_on_many_random_desktops_no_protected_pixel_that_shows_is_ever_left():
    rng, where = random.Random(20261229), place(scale=2.0)

    def window(n):
        frame = (rng.uniform(-20, 90), rng.uniform(-20, 50), rng.uniform(0, 70), rng.uniform(0, 50))
        return Window(n, frame, verdict=CLEAN if rng.random() < 0.6 else unknown("x"))
    for _ in range(300):
        windows = [window(n) for n in range(rng.randint(1, 7))]
        assert not (sent(windows, where) == BANK).any()


def test_on_many_random_desktops_a_known_cover_still_leaves_nothing():
    rng, where = random.Random(7), place()

    def window(n):                                     # whole pixels: a cover's edge is exact
        frame = tuple(float(rng.randint(low, high)) for low, high in ((-20, 90), (-20, 50), (0, 70), (0, 50)))
        return Window(n, frame, verdict=CLEAN if rng.random() < 0.6 else sensitive("x"),
                      covers=CLEAN if rng.random() < 0.7 else unknown("x"))
    for _ in range(300):
        windows = [window(n) for n in range(rng.randint(1, 7))]
        assert not (sent(windows, where) == BANK).any()


def test_what_is_painted_out_is_black():
    assert sending_mask.PAINT == 0

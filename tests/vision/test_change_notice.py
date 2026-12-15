"""The change notice: what a frame changed, from the capture source's own dirty regions.

Pure: every test builds frames and the ring's account of them by hand. The
measured failure it fixes: the dHash gate dropped typed characters and
scrolled lines (typing, 32 of 34 changed frames), while the ring's regions
were right 38 of 38.
"""
from __future__ import annotations

from types import SimpleNamespace as NS
from typing import List, Tuple

import numpy as np
import pytest

from backend.vision import change_notice as cn

BOUNDS = cn.Settings(max_waste=0.5, context_lines=1, line_height_pt=10.0, context_pad_pt=2.0, noise_levels=2,
                     caret_max_pt2=400.0, caret_memory=4)
W, H = 200, 100


def change(*dirty: Tuple[float, float, float, float], changed: bool = True, given: bool = True,
           overflow: bool = False, source: Tuple[int, int] = (W, H), scale: float = 1.0) -> NS:
    return NS(changed=changed, dirty=tuple(dirty), localized=given and not overflow, source_size=source,
              size=(W, H), scale_factor=scale)


def changes(*commits: NS, lapped: bool = False) -> NS:
    return NS(changes=tuple(commits), lapped=lapped, counter=len(commits))


def blank(level: int = 0) -> np.ndarray:
    return np.full((H, W, 3), level, dtype=np.uint8)


def drawn(base: np.ndarray, box: cn.Box, level: int = 200) -> np.ndarray:
    out = base.copy()
    out[box[1]:box[3], box[0]:box[2]] = level
    return out


def notice(bounds: cn.Settings = BOUNDS) -> cn.ChangeNotice:
    return cn.ChangeNotice(bounds)


# -- policy -----------------------------------------------------------------------------------------

def test_the_bounds_come_from_the_policy_whole_or_not_at_all():
    whole = dict(max_waste=0.5, context_lines=1, line_height_pt=18, context_pad_pt=4, noise_levels=2,
                 caret_max_pt2=800, caret_memory=64)
    assert cn.settings(whole) == cn.Settings(0.5, 1, 18.0, 4.0, 2, 800.0, 64)
    for missing in whole:
        with pytest.raises(ValueError, match="vision_loop.notice"):
            cn.settings({k: v for k, v in whole.items() if k != missing})
    for bad in ({"max_waste": 1.0}, {"max_waste": -0.1}, {"line_height_pt": 0}, {"caret_memory": 0},
                {"noise_levels": -1}, {"context_lines": -1}, {"context_pad_pt": -1}, {"caret_max_pt2": -1},
                {"max_waste": "half"}):
        with pytest.raises(ValueError):
            cn.settings({**whole, **bad})
    assert cn.settings({**whole, "max_waste": 0.0, "noise_levels": 0}).max_waste == 0.0


def test_the_shipped_policy_gives_every_bound():
    assert 0 <= cn.settings().max_waste < 1


# -- boxes ------------------------------------------------------------------------------------------

def test_box_arithmetic():
    a, b = (0, 0, 10, 10), (5, 5, 15, 15)
    assert cn.area(a) == 100 and cn.area((5, 5, 4, 9)) == 0
    assert cn.union(a, b) == (0, 0, 15, 15) and cn.overlap(a, b) == 25 and cn.overlap(a, (20, 20, 30, 30)) == 0
    assert cn.waste(a, b) == pytest.approx((225 - 175) / 225)
    assert cn.waste(a, (2, 2, 4, 4)) == 0.0                    # one inside the other wastes nothing
    assert cn.waste((0, 0, 0, 0), (0, 0, 0, 0)) == 0.0


def test_edits_in_opposite_corners_are_never_one_crop():
    corners = [(0, 0, 10, 10), (190, 90, 200, 100)]
    assert cn.cluster(corners, 0.5) == corners


def test_neighbouring_characters_become_one_region():
    letters = [(10, 10, 16, 22), (16, 10, 22, 22), (22, 10, 28, 22)]
    assert cn.cluster(letters, 0.5) == [(10, 10, 28, 22)]


def test_merging_stops_at_the_waste_bound_and_chains():
    a, b = (0, 0, 10, 10), (12, 0, 22, 10)                     # 2 px gap: waste 20/220
    assert cn.cluster([a, b], 0.05) == [a, b]
    assert cn.cluster([a, b], 0.1) == [(0, 0, 22, 10)]
    chain = [(0, 0, 10, 10), (10, 0, 20, 10), (20, 0, 30, 10), (100, 0, 110, 10)]
    assert cn.cluster(chain, 0.0) == [(0, 0, 30, 10), (100, 0, 110, 10)]
    assert cn.cluster([(5, 5, 5, 9)], 0.5) == []                # no area: nothing


def test_padding_is_whole_lines_and_stays_in_the_frame():
    assert cn.pad((50, 40, 60, 45), 10.0, 1, 2.0, (W, H)) == (48, 30, 62, 60)   # 5 + 2*10 = 25 -> 3 lines
    assert cn.pad((50, 40, 60, 50), 10.0, 0, 0.0, (W, H)) == (50, 40, 60, 50)   # exactly one line
    assert cn.pad((50, 40, 60, 41), 10.0, 0, 0.0, (W, H)) == (50, 40, 60, 50)   # rounded up to one
    assert cn.pad((0, 0, 5, 5), 10.0, 2, 4.0, (W, H)) == (0, 0, 9, 30)          # clipped at the edges
    assert cn.pad((195, 95, 200, 100), 10.0, 1, 4.0, (W, H)) == (191, 85, 200, 100)


# -- what the source said ---------------------------------------------------------------------------

def test_dirty_regions_are_scaled_into_the_rings_pixels():
    said = change((10, 20, 30, 40), source=(2 * W, 2 * H))
    assert cn.ring_boxes(said, (W, H)) == [(5, 10, 20, 30)]
    assert cn.ring_boxes(change((10.4, 0, 1.2, 1)), (W, H)) == [(10, 0, 12, 1)]   # outward to whole pixels
    assert cn.ring_boxes(change((190, 90, 50, 50)), (W, H)) == [(190, 90, 200, 100)]
    assert cn.ring_boxes(change((1, 1, 2, 2), source=(0, 0)), (W, H)) == [(1, 1, 3, 3)]


def test_pixels_per_point_is_the_backing_scale_at_the_rings_size():
    assert cn.pixels_per_point(change(scale=2.0), (W, H)) == 2.0
    assert cn.pixels_per_point(change(scale=2.0, source=(2 * W, 2 * H)), (W, H)) == 1.0
    assert cn.pixels_per_point(change(scale=0.0), (W, H)) is None             # not said: not 1x


def test_a_source_that_cannot_say_or_a_lapped_ring_is_the_whole_frame():
    whole = [(0, 0, W, H)]
    assert cn.said(None, (W, H)) == (whole, True, None)
    assert cn.said(changes(change((1, 1, 2, 2)), lapped=True), (W, H))[:2] == (whole, True)
    assert cn.said(changes(change(given=False)), (W, H))[:2] == (whole, True)
    assert cn.said(changes(change((1, 1, 2, 2)), change((0, 0, 1, 1), overflow=True)), (W, H))[:2] == (whole, True)


def test_only_commits_that_changed_count():
    said = cn.said(changes(change((1, 1, 2, 2)), change((50, 50, 2, 2), changed=False, given=False)), (W, H))
    assert said == ([(1, 1, 3, 3)], False, 1.0)
    assert cn.said(changes(change(changed=False)), (W, H)) == ([], False, None)
    assert cn.said(changes(change((1, 1, 2, 2), scale=2.0), lapped=True), (W, H))[2] == 2.0
    assert cn.said(changes(change((1, 1, 2, 2), scale=1.0), change((3, 3, 1, 1), scale=2.0)), (W, H))[2] == 2.0


# -- the notice -------------------------------------------------------------------------------------

def test_a_typed_character_is_noticed_where_it_was_typed():
    gate, first = notice(), blank()
    whole = gate.notice(first)
    assert whole.regions == ((0, 0, W, H),) and whole.whole           # nothing kept yet: all of it is new
    typed = drawn(first, (40, 40, 46, 50))
    got = gate.notice(typed, changes(change((40, 40, 6, 10))))
    assert got.kept and not got.whole and got.regions == ((38, 30, 48, 60),)


def test_the_sources_noise_is_not_a_change():
    gate, first = notice(), blank(100)
    gate.notice(first)
    noisy = first.copy()
    noisy[30:60, 30:60] += 2
    assert not gate.notice(noisy, changes(change((30, 30, 30, 30)))).kept
    louder = first.copy()
    louder[30:60, 30:60] += 3
    assert gate.notice(louder, changes(change((30, 30, 30, 30)))).kept


def test_noise_is_judged_against_the_last_frame_kept_not_the_last_seen():
    gate, base = notice(), blank(100)
    gate.notice(base)
    for level in (102, 104):                                          # each step 2 from the last, 4 from kept
        frame = blank(100)
        frame[30:60, 30:60] = level
        got = gate.notice(frame, changes(change((30, 30, 30, 30))))
    assert got.kept


def test_two_changes_far_apart_are_two_regions_and_noise_drops_only_its_own():
    gate, base = notice(), blank(50)
    gate.notice(base)
    frame = drawn(base, (10, 10, 20, 20))
    frame[80:90, 170:180] += 1                                        # noise in the far corner
    got = gate.notice(frame, changes(change((10, 10, 10, 10), (170, 80, 10, 10))))
    assert len(got.regions) == 1 and got.regions[0][0] < 20


def test_a_blinking_caret_is_seen_twice_then_never_again_while_typing_is_always_seen():
    gate, base = notice(), blank()
    gate.notice(base)
    caret = (50, 40, 52, 50)
    on, off = drawn(base, caret), base
    said = changes(change((50, 40, 2, 10)))
    kept = [gate.notice(frame, said).kept for frame in (on, off, on, off, on)]
    assert kept == [True, True, False, False, False]
    typed = drawn(off, (52, 40, 58, 50))
    assert gate.notice(typed, changes(change((52, 40, 6, 10)))).kept


def test_a_large_region_is_never_taken_for_a_caret():
    big = cn.Settings(**{**BOUNDS.__dict__, "caret_max_pt2": 10.0})
    gate, base = notice(big), blank()
    gate.notice(base)
    said = changes(change((50, 40, 2, 10)))
    on = drawn(base, (50, 40, 52, 50))
    assert [gate.notice(f, said).kept for f in (on, base, on, base)] == [True, True, True, True]


def test_the_caret_bound_is_in_points_at_the_frames_scale():
    # The padded caret region: 10 x 60 = 600 px2 at 2 px/pt, 6 x 30 = 180 px2 at 1 px/pt. A bound of
    # 160 pt2 is 640 px2 at 2 px/pt (a caret fits) and 160 px2 at 1 px/pt (it does not).
    bounds = cn.Settings(**{**BOUNDS.__dict__, "caret_max_pt2": 160.0})
    on = drawn(blank(), (50, 40, 52, 50))

    def kept_at(scale: float):
        gate = notice(bounds)
        gate.notice(blank())
        said = changes(change((50, 40, 2, 10), scale=scale))
        return [gate.notice(f, said).kept for f in (on, blank(), on)]
    assert kept_at(2.0) == [True, True, False]
    assert kept_at(1.0) == [True, True, True]


def test_a_frame_of_another_size_is_new_throughout():
    gate = notice()
    gate.notice(blank())
    other = np.zeros((50, 80, 3), dtype=np.uint8)
    assert gate.notice(other).regions == ((0, 0, 80, 50),)


def test_reset_forgets_the_last_frame_kept():
    gate, base = notice(), blank()
    gate.notice(base)
    assert not gate.notice(base.copy()).kept
    gate.reset()
    assert gate.notice(base.copy()).kept


def test_the_caret_memory_forgets_the_least_recently_seen_place():
    caret = cn.CaretFilter(memory=2)
    a, b = np.zeros((2, 2), dtype=np.uint8), np.ones((2, 2), dtype=np.uint8)
    for picture in (a, b):
        caret.blinks((0, 0, 2, 2), picture)
    caret.blinks((5, 5, 7, 7), a)
    caret.blinks((9, 9, 11, 11), a)                                  # the first place is forgotten
    assert caret.blinks((0, 0, 2, 2), a) is False
    kept = cn.CaretFilter(memory=3)
    for picture in (a, b):
        kept.blinks((0, 0, 2, 2), picture)
    kept.blinks((5, 5, 7, 7), a)
    assert kept.blinks((0, 0, 2, 2), a) is True


def test_an_empty_region_is_never_a_change():
    assert cn.within_noise(blank(), blank(), (5, 5, 5, 9), 0)
    assert not cn.within_noise(blank(), None, (0, 0, 5, 5), 255)


# -- the pipeline judges each frame by its notice ---------------------------------------------------

class Ring:
    """A ring that says what changed (dirty regions) and hands out pictures in turn."""

    def __init__(self, pictures: List[np.ndarray], said: List[NS]) -> None:
        self.pictures, self.said = list(pictures), list(said)
        self.width, self.height = W, H

    def changes_since(self, after: int) -> NS:
        return self.said.pop(0)

    def read_latest(self, rgb: bool = False):
        return self.pictures.pop(0), 1


def test_the_pipeline_keeps_a_typed_character_and_carries_where_it_changed(monkeypatch):
    from backend.vision.realtime import frame_pipeline as fp
    pipe = fp.FramePipeline(use_sck=False)
    pipe._notice = notice()
    base = blank()
    typed = drawn(base, (40, 40, 46, 50))
    ring = Ring([base, typed, typed.copy()], [changes(change((0, 0, W, H))), changes(change((40, 40, 6, 10))),
                                              changes(change((40, 40, 6, 10)))])
    first, keep_first = pipe._take_frame(ring)
    pipe._keep_frame(first)
    second, keep_second = pipe._take_frame(ring)
    third, keep_third = pipe._take_frame(ring)
    assert keep_first and first.regions == ((0, 0, W, H),)          # the stream's first picture: all of it
    assert keep_second and second.regions == ((38, 30, 48, 60),)
    assert not keep_third and third.regions == ()                     # said changed, but nothing did


def test_changes_that_meet_once_padded_are_one_region():
    tight = cn.Settings(**{**BOUNDS.__dict__, "max_waste": 0.3})
    gate, base = notice(tight), blank()
    gate.notice(base)
    frame = drawn(drawn(base, (40, 10, 46, 20)), (40, 32, 46, 42))    # apart (waste .375), padded they overlap
    got = gate.notice(frame, changes(change((40, 10, 6, 10), (40, 32, 6, 10))))
    assert got.regions == ((38, 0, 48, 52),)


def test_neighbouring_changes_are_padded_as_one_to_whole_lines():
    gate, base = notice(), blank()
    gate.notice(base)
    frame = drawn(drawn(base, (40, 10, 46, 20)), (40, 21, 46, 26))
    got = gate.notice(frame, changes(change((40, 10, 6, 10), (40, 21, 6, 5))))
    assert got.regions == ((38, 0, 48, 40),)                         # 4 whole lines, not 41 rows


def test_a_place_seen_again_is_remembered_longest():
    caret = cn.CaretFilter(memory=2)
    a, b = np.zeros((2, 2), dtype=np.uint8), np.ones((2, 2), dtype=np.uint8)
    caret.blinks((0, 0, 2, 2), a)
    caret.blinks((5, 5, 7, 7), a)
    caret.blinks((0, 0, 2, 2), b)                                    # seen again: now the most recent
    caret.blinks((9, 9, 11, 11), a)                                  # forgets (5, 5, 7, 7), not it
    assert caret.blinks((0, 0, 2, 2), a) is True


def test_the_frames_scale_is_the_last_the_source_said():
    gate, base = notice(), blank()
    assert gate.notice(base).scale is None                            # nothing said yet: the frame's own word stands
    typed = drawn(base, (40, 40, 46, 50))
    assert gate.notice(typed, changes(change((40, 40, 6, 10), scale=2.0))).scale == 2.0
    assert gate.notice(blank(9)).scale == 2.0                         # a frame the source said nothing of
    assert gate.notice(blank(), changes(change(changed=False))).scale == 2.0


def test_the_pipeline_stamps_the_frames_scale(monkeypatch):
    from backend.vision.realtime import frame_pipeline as fp
    pipe = fp.FramePipeline(use_sck=False)
    pipe._notice = notice()
    base = blank()
    ring = Ring([base, drawn(base, (40, 40, 46, 50))],
                [changes(change((0, 0, W, H))), changes(change((40, 40, 6, 10), scale=2.0))])
    first, _ = pipe._take_frame(ring)
    pipe._keep_frame(first)
    second, _ = pipe._take_frame(ring)
    assert second.scale_factor == 2.0


def test_a_delivery_that_does_not_say_its_scale_keeps_the_last_one_said():
    """ScreenCaptureKit says each delivery's scale; one that does not (0) is not a 1x screen."""
    gate = cn.ChangeNotice(BOUNDS)
    gate.notice(blank())
    assert gate.notice(blank(5), changes(change((40, 40, 6, 10), scale=2.0))).scale == 2.0
    assert gate.notice(blank(9), changes(change((40, 40, 6, 10), scale=0.0))).scale == 2.0
    assert cn.said(changes(change((1, 1, 2, 2), scale=2.0), change((3, 3, 1, 1), scale=0.0)), (W, H))[2] == 2.0


def test_a_window_dragged_to_a_1x_screen_is_measured_at_1x_from_its_next_frame():
    gate = cn.ChangeNotice(BOUNDS)
    gate.notice(blank())
    assert gate.notice(blank(5), changes(change((40, 40, 6, 10), scale=2.0))).scale == 2.0
    assert gate.notice(blank(9), changes(change((40, 40, 6, 10), scale=1.0))).scale == 1.0


def test_a_source_with_no_ring_keeps_its_frames_own_scale(monkeypatch):
    """The pipeline's other sources set the frame's scale themselves: the notice measures at it and
    never stamps its own default over it."""
    from backend.vision.realtime import frame_pipeline as fp
    pipe = fp.FramePipeline(use_sck=False)
    pipe._notice = notice()
    first = fp.FrameData(data=blank(), width=W, height=H, timestamp=0.0, frame_number=1, scale_factor=2.0)
    pipe._should_process(first)
    assert first.scale_factor == 2.0


def test_until_a_source_says_a_scale_the_frames_own_is_what_regions_are_measured_at():
    """Lines and padding are in points: a frame that says it is 2x, from a delivery that does not
    say, is padded as 2x -- the same regions as had the delivery said 2x itself."""
    base = blank()
    typed = drawn(base, (40, 40, 46, 50))

    def regions(stated: float, own: float):
        gate = notice()
        gate.notice(base)
        return gate.notice(typed, changes(change((40, 40, 6, 10), scale=stated)), own).regions
    assert regions(0.0, 2.0) == regions(2.0, 1.0) != regions(0.0, 1.0)


def test_the_pipeline_measures_a_frame_at_its_own_scale_when_the_source_does_not_say():
    from backend.vision.realtime import frame_pipeline as fp
    base, typed = blank(), drawn(blank(), (40, 40, 46, 50))
    found = []
    for own in (2.0, 1.0):
        pipe = fp.FramePipeline(use_sck=False)
        pipe._notice = notice()
        pipe._notice.notice(base)
        frame = fp.FrameData(data=typed, width=W, height=H, timestamp=0.0, frame_number=2, scale_factor=own)
        pipe._should_process(frame, changes(change((40, 40, 6, 10), scale=0.0)))
        found.append((frame.regions, frame.scale_factor))
    assert found[0][1] == 2.0 and found[1][1] == 1.0 and found[0][0] != found[1][0]

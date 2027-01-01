"""A picture is only sent with proof of what was on the screen when it was taken."""
from __future__ import annotations

from dataclasses import replace

import pytest

from backend.core import policy_file
from backend.core.secure_input import SecureInput
from backend.vision import capture_bracket as cb
from backend.vision.capture_bracket import Bracketed, Limits, NotBracketed, Shot
from backend.vision.sending_rule import Unreadable
from backend.vision.window_facts import Glance, Placed

MS = 1_000_000
BANK, EDITOR = Placed(1, 10, 0, (0.0, 0.0, 50.0, 50.0)), Placed(2, 20, 0, (60.0, 0.0, 50.0, 50.0))
STILL = Glance((BANK, EDITOR), SecureInput(False, None, None, False))
BOUNDS = Limits(max_bracket_ms=100, compose_ms=17, attempts=1, poll_ms=2)


class Screen:
    """A scripted screen: a clock that moves only when something is done, readings, and frames."""

    def __init__(self, *glances, shown=20, took=25, reads=1, spread=0):
        self.spread = spread
        self.now, self.glances, self.shown, self.took, self.reads, self.asked = 0, list(glances), shown, took, reads, []

    def clock(self):
        return self.now

    def glance(self):
        self.now += round(self.reads * MS)
        return self.glances.pop(0) if len(self.glances) > 1 else self.glances[0]

    def take(self, not_before, until):
        self.asked.append((not_before, until))
        shown = None if self.shown is None else self.now + round(self.shown * MS)
        self.now += round(self.took * MS)
        return None if shown is None else Shot("pixels", shown, shown + round(self.spread * MS), None)

    def go(self, bounds=BOUNDS):
        return cb.bracketed(self.take, self.glance, bounds, self.clock)


def refused(screen, bounds=BOUNDS):
    with pytest.raises(NotBracketed) as said:
        screen.go(bounds)
    return said.value.reason


def test_a_frame_shown_between_two_equal_readings_stands():
    screen = Screen(STILL)
    got = screen.go()
    assert isinstance(got, Bracketed) and got.glance == STILL and got.shot.pixels == "pixels"
    assert screen.asked == [(1 * MS + 17 * MS, 100 * MS)]


@pytest.mark.parametrize("shown, reason", [
    (-5000, "stale_frame"), (-0.5, "stale_frame"), (0, "stale_frame"), (16.9, "stale_frame"), (17, None), (25, None),
    (25.1, "frame_after_bracket"), (None, "no_frame_in_time")])
def test_a_frame_is_judged_by_when_the_screen_showed_it(shown, reason):
    """16.9 ms after the reading is still stale: the screen may have been composed before it."""
    screen = Screen(STILL, shown=shown)
    if reason is None:
        assert screen.go().glance == STILL
    else:
        assert refused(screen) == reason


@pytest.mark.parametrize("shown, spread, reason", [
    (17, 8, None), (17, 8.1, "frame_after_bracket"), (16.9, 1, "stale_frame"), (20, -1, "frame_time_unread")])
def test_a_picture_taken_on_request_must_fit_whole(shown, spread, reason):
    """Shown some time between asking and the answer: all of that time must be between the readings."""
    screen = Screen(STILL, shown=shown, spread=spread)
    assert (refused(screen) if reason else screen.go().glance) == (reason or STILL)


@pytest.mark.parametrize("after", [
    (replace(BANK, frame=(0.5, 0.0, 50.0, 50.0)), EDITOR), (EDITOR, BANK), (BANK,), (BANK, EDITOR, Placed(3, 30, 0, (0.0, 0.0, 5.0, 5.0))),
    (replace(BANK, pid=11), EDITOR), (replace(BANK, window_id=9), EDITOR), (replace(BANK, layer=3), EDITOR)])
def test_a_window_that_moved_came_left_or_changed_hands_meanwhile_refuses_it(after):
    assert refused(Screen(STILL, replace(STILL, windows=after))) == "screen_changed"


@pytest.mark.parametrize("now", [SecureInput(True, 20, "Terminal", False), SecureInput(None), SecureInput(False, None, None, True)])
def test_a_password_prompt_that_opened_meanwhile_refuses_it(now):
    assert refused(Screen(STILL, replace(STILL, secure_input=now))) == "screen_changed"


def test_a_bracket_longer_than_the_policy_allows_is_no_proof():
    assert Screen(STILL, took=98).go().glance == STILL                  # 1 + 98 + 1 ms: exactly the limit
    assert refused(Screen(STILL, took=98.1)) == "bracket_too_long"
    assert refused(Screen(STILL, reads=60)) == "bracket_too_long"       # slow readings count too


def test_it_tries_again_on_a_new_picture_as_often_as_the_policy_says():
    moved = replace(STILL, windows=(EDITOR,))
    screen = Screen(moved, STILL, STILL, STILL)
    assert screen.go(replace(BOUNDS, attempts=2)).glance == STILL and len(screen.asked) == 2
    assert screen.asked[1][0] > screen.asked[0][1] - 100 * MS and screen.asked[0] != screen.asked[1]
    never = Screen(STILL, shown=None)
    assert refused(never, replace(BOUNDS, attempts=3)) == "no_frame_in_time" and len(never.asked) == 3


def test_windows_that_cannot_be_read_are_not_tried_again():
    def unreadable():
        raise Unreadable("scripted")
    with pytest.raises(Unreadable):
        cb.bracketed(lambda *_: None, unreadable, BOUNDS)


@pytest.mark.parametrize("said", [
    None, {}, {"poll_ms": None}, {"compose_ms": 0}, {"max_bracket_ms": 17}, {"max_bracket_ms": float("inf")},
    {"max_bracket_ms": float("nan")}, {"attempts": 0}, {"poll_ms": 0}, {"poll_ms": 100}, {"poll_ms": float("nan")}])
def test_without_its_limits_no_picture_is_taken(said, monkeypatch):
    good = {"max_bracket_ms": 100, "compose_ms": 17, "attempts": 1, "poll_ms": 2}
    monkeypatch.setattr(policy_file, "section", lambda name: {"bracket": {**good, **said} if said else said})
    with pytest.raises(Unreadable, match="bracket"):
        cb.limits()


def test_the_shipped_limits_are_read():
    given = cb.limits()
    assert given.attempts >= 2 and given.compose_ms < given.max_bracket_ms


def test_the_smallest_limits_that_can_be_kept_are_taken(monkeypatch):
    monkeypatch.setattr(policy_file, "section", lambda name: {
        "bracket": {"max_bracket_ms": 0.9, "compose_ms": 0.5, "attempts": 1, "poll_ms": 0.5}})
    assert cb.limits() == Limits(0.9, 0.5, 1, 0.5)


def test_the_refusal_says_its_reason():
    assert "stale_frame" in str(NotBracketed("stale_frame"))

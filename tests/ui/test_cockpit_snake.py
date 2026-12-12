"""The five-sense snake: posed from semantic state, still when idle
(cockpit spec §3, §15 feature 1, §17 L3; slice 3)."""

from __future__ import annotations

import pytest

from backend.core.ouroboros.ui.cockpit_render import plain, top_rule
from backend.core.ouroboros.ui.cockpit_snake import (
    SnakeSettings, frame_delay, moving, pose, speed,
)
from backend.core.ouroboros.ui.cockpit_view_model import CockpitViewModel, Pulse, with_status

S = SnakeSettings()


@pytest.mark.parametrize("pulse,working,reduced,want", [
    (Pulse(), False, False, False),
    (Pulse(load=1.0), True, False, True),
    (Pulse(load=1.0, needs_you=True), True, False, False),
    (Pulse(load=1.0), True, True, False),
])
def test_it_moves_only_while_working_unblocked_and_allowed(pulse, working, reduced, want):
    assert moving(pulse, working, reduced) is want


@pytest.mark.parametrize("pulse,working,reduced", [
    (Pulse(), False, False), (Pulse(load=1.0, needs_you=True), True, False), (Pulse(load=0.5), True, True),
])
def test_no_frame_is_due_when_it_is_still(pulse, working, reduced):
    """Zero frames while idle (L3): no timer is armed."""
    assert frame_delay(pulse, working, reduced) is None


def test_the_frame_rate_never_exceeds_the_cap():
    fast = SnakeSettings(max_hz=5.0, min_cells_s=50.0, max_cells_s=100.0)
    assert frame_delay(Pulse(load=1.0), True, False, fast) == pytest.approx(0.2)


def test_one_frame_per_cell_when_slower_than_the_cap():
    assert frame_delay(Pulse(load=0.0), True, False) == pytest.approx(1.0 / S.min_cells_s)


@pytest.mark.parametrize("settings", [SnakeSettings(max_hz=0.0), SnakeSettings(min_cells_s=0.0, max_cells_s=0.0)])
def test_degenerate_settings_draw_no_frame(settings):
    assert frame_delay(Pulse(load=1.0), True, False, settings) is None


@pytest.mark.parametrize("load,want", [(-1, S.min_cells_s), (0, S.min_cells_s), (0.5, 8.0), (1, S.max_cells_s),
                                       (7, S.max_cells_s), ("x", S.min_cells_s)])
def test_speed_follows_the_load(load, want):
    assert speed(Pulse(load=load), S) == pytest.approx(want)


def test_at_rest_the_pose_does_not_depend_on_time():
    poses = {pose(Pulse(senses=0b101), False, False, 80, t) for t in (0.0, 1.3, 99.0)}
    assert len(poses) == 1
    (still,) = poses
    assert (still.head, still.body, still.lit, still.alert) == (S.rest_head, S.segments, 0b101, False)


def test_when_it_needs_you_it_stops_and_the_ball_turns_amber():
    snake = pose(Pulse(load=1.0, needs_you=True), True, False, 80, 3.0)
    assert snake.alert and snake.head == S.rest_head


def test_while_working_it_travels_and_chases_the_ball():
    a, b = pose(Pulse(load=0.5), True, False, 80, 1.0), pose(Pulse(load=0.5), True, False, 80, 2.0)
    assert a.head != b.head
    for snake in (a, b):
        gap = (snake.prey - snake.head) % 80
        assert 1 <= gap <= S.lead and snake.body == S.segments and not snake.alert


def test_it_wraps_round_the_rule():
    snake = pose(Pulse(load=1.0), True, False, 20, 100.0)
    assert 0 <= snake.head < 20 and 0 <= snake.prey < 20


def test_a_rule_too_short_to_travel_shows_it_at_rest():
    assert pose(Pulse(load=1.0), True, False, S.segments + 2, 3.0).head == S.rest_head


def test_only_lit_senses_light_their_segment():
    vm = with_status(CockpitViewModel(), snake=pose(Pulse(senses=0b10001), False, False, 30, 0.0))
    styles = [style for style, text in top_rule(vm, 30) for _ in text]
    body = styles[S.rest_head - S.segments:S.rest_head]
    assert body == ["snake.body.lit", "snake.body", "snake.body", "snake.body", "snake.body.lit"]


def test_the_alert_ball_is_drawn_amber():
    vm = with_status(CockpitViewModel(), snake=pose(Pulse(needs_you=True), True, False, 30, 0.0))
    assert any(style == "snake.prey.alert" for style, _ in top_rule(vm, 30))


def test_the_body_trails_round_the_left_edge():
    vm = with_status(CockpitViewModel(), snake=pose(Pulse(load=1.0), True, False, 20, 0.0))
    line = plain(top_rule(vm, 20))
    assert line[0] == "◉" and line[-S.segments:] == "●" * S.segments


def test_senses_beyond_the_five_are_ignored():
    assert pose(Pulse(senses=0b1100000), False, False, 80, 0).lit == 0
    assert pose(Pulse(senses="?"), False, False, 80, 0).lit == 0

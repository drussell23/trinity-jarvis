"""The audio scope in the live region (cockpit_render.scope_line): one line
above the snake rule, the same in the REPL and ``ov attach``."""
from __future__ import annotations

import dataclasses

import pytest

from backend.core.ouroboros.ui.cockpit_render import cells, plain, render_live, scope_line, scope_segments, top_rule
from backend.core.ouroboros.ui.cockpit_view_model import (
    ACTIVE_VOICE, LISTENING_QUIET, MIC_OFF, STREAM_UNAVAILABLE, AudioScopeView, CockpitViewModel, with_status,
)

BRAILLE = range(0x2800, 0x2900)


def _view(state=ACTIVE_VOICE, plane="user", levels=(0.2, 0.9)):
    return AudioScopeView(state=state, plane=plane if state == ACTIVE_VOICE else "",
                          levels=levels if state == ACTIVE_VOICE else ())


def test_no_scope_leaves_the_live_region_as_it_was():
    vm = CockpitViewModel()
    assert scope_line(vm, 80) is None
    assert render_live(vm, 80) == render_live(with_status(vm, audio_scope=None), 80)


def test_the_scope_is_the_line_above_the_snake_rule():
    vm = with_status(CockpitViewModel(), audio_scope=_view())
    live = render_live(vm, 80)
    rule = live.index(top_rule(vm, 80))
    assert live[rule - 1] == scope_line(vm, 80)
    assert len(live) == len(render_live(CockpitViewModel(), 80)) + 1


@pytest.mark.parametrize("state,plane,style,words", [
    (ACTIVE_VOICE, "user", "scope.user", " you"),
    (ACTIVE_VOICE, "system", "scope.system", " JARVIS"),
    (LISTENING_QUIET, "", "scope.quiet", " listening"),
    (STREAM_UNAVAILABLE, "", "scope.degraded", " no audio stream"),
    (MIC_OFF, "", "scope.off", " mic off · /wake"),
])
def test_each_state_has_its_style_and_words(state, plane, style, words):
    line = scope_segments(_view(state, plane), 60)
    assert line[0] == ("text", "  ")
    assert line[1][0] == style and line[2] == (style, words)


def test_an_unknown_state_reads_as_unavailable():
    line = scope_segments(AudioScopeView(state="weird"), 60)
    assert line[2] == ("scope.degraded", " no audio stream")


def test_an_unknown_plane_reads_as_the_operator():
    line = scope_segments(AudioScopeView(state=ACTIVE_VOICE, plane="?", levels=(0.5,)), 60)
    assert line[2] == ("scope.user", " you")


@pytest.mark.parametrize("width", list(range(1, 30)) + [80, 200])
@pytest.mark.parametrize("unicode", [True, False])
def test_the_scope_fills_but_never_overflows_the_line(width, unicode):
    line = scope_segments(_view(levels=tuple(i / 50 for i in range(50))), width, unicode)
    assert cells(plain(line)) <= max(width, cells("  ● you"))
    if width >= 2 + len(" you") + 1:
        assert cells(plain(line)) == width


def test_the_trace_is_right_aligned_newest_last():
    line = scope_segments(_view(levels=(1.0, 1.0)), 20)
    trace = line[1][1]
    assert trace[-1] == chr(0x28FF), "the newest pair is not at the right"
    assert set(trace[:-1]) == {chr(0x28C0)}, "older cells are not the flat baseline"


def test_two_samples_a_cell():
    line = scope_segments(_view(levels=(0.0, 1.0)), 20)
    assert line[1][1][-1] == chr(0x2800 | 0x40 | 0x80 | 0x20 | 0x10 | 0x08)


def test_a_quiet_scope_is_a_flat_baseline():
    trace = scope_segments(_view(LISTENING_QUIET), 30)[1][1]
    assert set(trace) == {chr(0x28C0)}


def test_ascii_terminals_get_no_braille():
    text = plain(scope_segments(_view(levels=(0.1, 0.5, 0.9, 1.0)), 40, unicode=False))
    assert not any(ord(ch) in BRAILLE for ch in text)
    assert text.rstrip().endswith("you") and "#" in text and "_" in text


def test_reduced_motion_draws_a_still_mark():
    line = scope_segments(_view(), 40, reduced_motion=True)
    assert plain(line) == "  ● you"
    assert scope_segments(_view(), 40, unicode=False, reduced_motion=True)[1] == ("scope.user", "* you")


def test_the_view_models_reduced_motion_reaches_the_scope():
    vm = with_status(CockpitViewModel(), audio_scope=_view(), reduced_motion=True)
    assert plain(scope_line(vm, 40)) == "  ● you"


def test_no_room_for_a_trace_draws_the_mark():
    assert plain(scope_segments(_view(), 6)) == "  ● you"


def test_the_same_view_draws_the_same_line():
    vm = with_status(CockpitViewModel(), audio_scope=_view())
    assert scope_line(vm, 77) == scope_line(dataclasses.replace(vm), 77)


def test_audio_scope_is_a_status_fact():
    vm = with_status(CockpitViewModel(), audio_scope=_view())
    assert vm.audio_scope == _view()
    assert with_status(vm, audio_scope=None).audio_scope == _view(), "None must keep the value"


def test_a_long_history_shows_its_newest_samples():
    line = scope_segments(_view(levels=(0.0,) * 200 + (1.0, 1.0)), 20)
    assert line[1][1][-1] == chr(0x28FF), "the oldest samples were drawn instead of the newest"

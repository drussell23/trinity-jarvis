"""render(view_model, width): the §2 grid, pure (cockpit spec §2, §5, §10, slice 2)."""

from __future__ import annotations

import pytest

from backend.core.ouroboros.ui.cockpit_render import (
    BLOCK_GLYPH, TEXT_COL, cells, hint_fields, hint_line, plain, relative_paths, render,
    render_live, render_transcript, shorten_path, top_rule, wrap,
)
from backend.core.ouroboros.ui.cockpit_view_model import (
    CockpitViewModel, Entry, Snake, echo, fold, with_status,
)

ROOT, HOME = "/repo/jarvis", "/home/example"


def _vm(*entries, **kw):
    return CockpitViewModel(entries=tuple(entries), repo_root=ROOT, home=HOME, **kw)


def _block(text, who="O+V", ref=""):
    return Entry(kind="event", who=who, text=text, ref=ref)


def _texts(lines):
    return [plain(line) for line in lines]


# -- the transcript grid -----------------------------------------------------


def test_a_block_has_its_glyph_at_0_and_its_text_at_2():
    (line,) = render_transcript(_vm(_block("watching")), 80)
    assert plain(line) == "⏺ O+V watching"
    assert plain(line).index(BLOCK_GLYPH) == 0 and plain(line)[TEXT_COL:].startswith("O+V")


def test_the_speaker_is_the_first_word_styled_never_bracketed():
    (line,) = render_transcript(_vm(_block("fix it", who="Body", ref="o-2")), 80)
    assert line[:3] == (("glyph", "⏺ "), ("who", "Body"), ("text", " "))
    assert ("ref", "o-2") in line
    assert "[" not in plain(line)


def test_wrapped_text_returns_to_column_2_never_0():
    lines = _texts(render_transcript(_vm(_block("word " * 40)), 40))
    assert len(lines) > 2
    assert all(row.startswith("  ") and row[2] != " " for row in lines[1:])
    assert all(cells(row) <= 40 for row in lines)


def test_one_blank_line_between_blocks_and_none_at_the_ends():
    lines = _texts(render_transcript(_vm(_block("a"), _block("b"), _block("c")), 80))
    assert lines == ["⏺ O+V a", "", "⏺ O+V b", "", "⏺ O+V c"]


def test_input_is_echoed_once_dim_after_the_prompt():
    vm = echo(_vm(), "why is o-82 slow?")
    lines = render_transcript(vm, 80)
    assert lines == ((("echo", "> why is o-82 slow?"),),)


def test_a_long_echo_wraps_to_column_2():
    lines = _texts(render_transcript(echo(_vm(), "x " * 50), 30))
    assert lines[0].startswith("> ") and all(row.startswith("  ") for row in lines[1:])


# -- paths -------------------------------------------------------------------


@pytest.mark.parametrize("text,want", [
    ("see /repo/jarvis/backend/a.py now", "see backend/a.py now"),
    ("log /home/example/Library/Logs/x.log", "log ~/Library/Logs/x.log"),
    ("root /repo/jarvis", "root ."),
    ("other /usr/bin/env stays", "other /usr/bin/env stays"),
    ("not /repo/jarvis2/a.py", "not /repo/jarvis2/a.py"),
    ("url https://x.org/a/b keeps", "url https://x.org/a/b keeps"),
    ("(/repo/jarvis/a.py)", "(a.py)"),
])
def test_paths_are_relative_to_the_repo_or_home(text, want):
    assert relative_paths(text, ROOT, HOME) == want


def test_no_roots_means_no_change():
    assert relative_paths("/repo/jarvis/a.py", "", "") == "/repo/jarvis/a.py"


@pytest.mark.parametrize("budget", [14, 20, 30])
def test_a_long_path_is_shortened_in_the_middle_keeping_its_name(budget):
    short = shorten_path("backend/core/ouroboros/governance/redaction.py", budget)
    assert cells(short) <= budget and short.endswith("/redaction.py") and "…" in short


def test_a_path_that_fits_is_left_whole():
    assert shorten_path("backend/a.py", 40) == "backend/a.py"


def test_a_name_too_long_for_the_budget_is_cut_with_an_ellipsis():
    short = shorten_path("a/averyveryverylongname.py", 8)
    assert cells(short) <= 8 and short.endswith("…")


def test_a_path_longer_than_the_line_is_shortened_not_split():
    rows = wrap("see backend/core/ouroboros/governance/phase_runners/validate_runner.py", 30, 2)
    assert rows[-1].endswith("/validate_runner.py") and all(cells(r) <= 28 for r in rows)


def test_a_long_word_that_is_not_a_path_is_split_to_fit():
    rows = wrap("x" * 70, 30, 2)
    assert rows == ["x" * 28, "x" * 28, "x" * 14]


def test_wide_characters_are_measured_in_cells():
    rows = wrap("界" * 20, 12, 2)
    assert all(cells(r) <= 10 for r in rows) and "".join(rows) == "界" * 20


# -- the frame ---------------------------------------------------------------


def test_the_frame_is_two_rules_with_the_snake_on_the_top_one():
    live = render_live(_vm(snake=Snake(head=5, body=3, prey=9)), 20)
    top, prompt, bottom, _hint = (plain(line) for line in live)
    assert top == "──●●●◉───+──────────"
    assert prompt == "> "
    assert bottom == "─" * 20
    assert [s for s, _ in live[0]] == ["rule", "snake.body", "snake.head", "rule", "snake.prey", "rule"]


def test_the_snake_has_an_ascii_form():
    assert plain(top_rule(_vm(snake=Snake(head=2, body=2)), 8, unicode=False)) == "ooO-----"


def test_the_snake_stays_on_the_rule_at_any_width():
    for width in (1, 3, 6):
        assert cells(plain(top_rule(_vm(snake=Snake(head=5, body=5, prey=40)), width))) == width


def test_the_draft_sits_between_the_rules():
    live = _texts(render_live(_vm(draft="hello there"), 40))
    assert live[1] == "> hello there"


# -- the hint line -----------------------------------------------------------


def test_idle_hint():
    assert hint_fields(_vm()) == (("watching for work", "? for help"), ())
    assert hint_fields(_vm(backlog=4, expanded=True))[1] == ("4 in backlog",)


def _working(n):
    events = [{"seq": i, "kind": "op.started", "id": f"o-{i}", "say": "s"} for i in range(1, n + 1)]
    return fold(_vm(), events)


def test_working_hint_counts_the_live_ops():
    assert hint_fields(_working(1)) == (("esc to steer", "ctrl+o for details"), ("1 job",))
    assert hint_fields(_working(2))[1] == ("2 jobs",)


def test_the_mode_is_named_only_off_its_resting_rung():
    resting = with_status(_vm(), mode="safe_auto", resting_mode="safe_auto")
    moved = with_status(_vm(), mode="explore", resting_mode="safe_auto")
    assert "safe_auto" not in hint_fields(resting)[0]
    assert hint_fields(moved)[0][:2] == ("explore", "shift+tab to cycle")


def test_the_left_side_starts_at_column_2():
    assert plain(hint_line(_vm(), 40)) == "  watching for work · ? for help"
    assert hint_line(_vm(), 1) == ()
    assert hint_line(_vm(), 0) == ()


def test_the_right_side_is_right_aligned_to_the_last_column():
    line = plain(hint_line(with_status(_working(2), waiting=3), 80))
    assert cells(line) == 80 and line.endswith("2 jobs · 3 in line")


@pytest.mark.parametrize("width", range(1, 70))
def test_each_side_is_cut_at_a_field_boundary(width):
    vm = with_status(_working(2), mode="explore", resting_mode="safe_auto", backlog=3)
    line = plain(hint_line(vm, width))
    left_fields, right_fields = hint_fields(vm)
    assert cells(line) <= width
    parts = [p for p in line.split("  ") if p.strip()]
    for part in parts:
        fields = part.strip().split(" · ")
        assert fields == list(left_fields[:len(fields)]) or fields == list(right_fields[:len(fields)])


# -- the whole screen --------------------------------------------------------


@pytest.mark.parametrize("width", [1, 2, 5, 10, 60, 80, 120, 200])
def test_no_line_is_wider_than_the_terminal(width):
    vm = echo(_vm(_block("word " * 30 + "/repo/jarvis/" + "deep/" * 30 + "f.py", ref="o-1")), "z" * 300)
    assert all(cells(plain(line)) <= width for line in render(vm, width))


def test_render_is_the_transcript_then_the_live_region():
    vm = _vm(_block("a"))
    assert render(vm, 40) == render_transcript(vm, 40) + ((),) + render_live(vm, 40)
    assert render(_vm(), 40) == render_live(_vm(), 40)


def test_render_is_pure():
    vm = _vm(_block("a"))
    assert render(vm, 50) == render(vm, 50)

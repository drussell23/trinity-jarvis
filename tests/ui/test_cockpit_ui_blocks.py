"""Op blocks, Task blocks, tool calls, diffs and the spinner line
(cockpit spec §2.1, §3, §4, §4.1; slice 3)."""

from __future__ import annotations

import pytest

from backend.core.ouroboros.ui import cockpit_blocks as b
from backend.core.ouroboros.ui.cockpit_render import cells, plain, render, render_live
from backend.core.ouroboros.ui.cockpit_view_model import (
    CockpitViewModel, OpView, Spend, Step, ToolCall, fold, with_status,
)

ROOT, HOME = "/repo/jarvis", "/home/example"


def _texts(lines):
    return [plain(line) for line in lines]


def _vm(*ops, **kw):
    return CockpitViewModel(ops=tuple(ops), repo_root=ROOT, home=HOME, **kw)


# -- numbers ----------------------------------------------------------------


@pytest.mark.parametrize("seconds,want", [
    (None, ""), (-1, ""), (0, "0s"), (4.9, "4s"), (59, "59s"), (72, "1m 12s"), (3600, "1h 0m"), (7530, "2h 5m"),
])
def test_durations(seconds, want):
    assert b.duration(seconds) == want


@pytest.mark.parametrize("count,want", [(0, "0"), (312, "312"), (999, "999"), (1000, "1k"), (8400, "8.4k"),
                                        (1_000_000, "1M"), (1_250_000, "1.2M")])
def test_token_counts(count, want):
    assert b.tokens(count) == want


@pytest.mark.parametrize("amount,want", [(0, "$0.00"), (-1, "$0.00"), (0.014, "$0.014"), (0.0999, "$0.100"),
                                         (0.1, "$0.10"), (0.21, "$0.21"), (3, "$3.00")])
def test_money(amount, want):
    assert b.usd(amount) == want


# -- tool calls (§2.1) -------------------------------------------------------


def test_a_call_puts_its_argument_in_the_parentheses_and_its_result_on_its_own_line():
    lines = _texts(b.tool_block("Bash", "python -m pytest -q", ["58 passed in 12.9s"], 80))
    assert lines == ["⏺ Bash(python -m pytest -q)", "  ⎿  58 passed in 12.9s"]


def test_a_long_command_wraps_inside_its_parentheses_under_its_first_character():
    arg = "git grep -n -w -F content[0].text -- backend/core/ouroboros backend/core/anthropic_seam.py"
    lines = _texts(b.call_head("Bash", arg, 60))
    assert lines[0].startswith("⏺ Bash(git grep")
    assert all(row.startswith(" " * 7) and row[7] != " " for row in lines[1:])
    assert lines[-1].endswith(")") and all(cells(r) <= 60 for r in lines)


def test_on_a_narrow_terminal_the_call_wraps_at_column_2():
    lines = _texts(b.call_head("Update", "backend/core/a.py", 16))
    assert lines == ["⏺ Update(", "  …/a.py)"]
    assert all(cells(r) <= 16 for r in lines)


def test_long_output_shows_its_first_lines_then_a_count():
    out = [f"line {n}" for n in range(1, 18)]
    lines = _texts(b.tool_block("Bash", "ls", out, 80))
    assert lines[1:] == ["  ⎿  line 1", "     line 2", "     line 3", "     … +14 lines (ctrl+o to expand)"]


def test_expanded_output_shows_every_line():
    out = [f"line {n}" for n in range(1, 6)]
    assert len(b.tool_block("Bash", "ls", out, 80, expanded=True)) == 1 + 5


def test_a_failure_is_an_error_line_in_red():
    lines = b.tool_block("Bash", "swift build", ["cannot find 'IOSurfaceRef' in scope", "x", "y"], 80, exit_code=1)
    assert plain(lines[1]) == "  ⎿  Error (exit 1): cannot find 'IOSurfaceRef' in scope"
    assert ("error", "Error (exit 1): cannot find 'IOSurfaceRef' in scope") in lines[1]
    assert lines[0][0][0] == "glyph.failed"
    assert plain(lines[-1]).strip() == "… +2 lines (ctrl+o to expand)"


def test_no_output_says_so():
    assert _texts(b.tool_block("Read", "a.py", [], 80))[1] == "  ⎿  (no output)"


def test_wrapped_output_returns_to_column_5():
    lines = _texts(b.tool_block("Bash", "x", ["word " * 30], 40))
    assert all(row.startswith("     ") for row in lines[2:])


# -- diffs -------------------------------------------------------------------


def test_the_diff_summary_counts_in_words():
    assert b.diff_summary("a.py", 1, 1) == "Updated a.py with 1 addition and 1 removal"
    assert b.diff_summary("a.py", 3, 0) == "Updated a.py with 3 additions and 0 removals"


def test_the_gutter_is_fixed_width_and_aligned():
    lines = b.diff_lines([b.DiffLine(239, " ", "running = x()"), b.DiffLine(241, "-", "if a != b:"),
                          b.DiffLine(241, "+", "if not same(a, b):"), b.DiffLine(1000, " ", "")], 80)
    texts = _texts(lines)
    assert texts[0] == "        239   running = x()"
    assert texts[1] == "        241 - if a != b:"
    assert texts[2] == "        241 + if not same(a, b):"
    assert texts[3].rstrip() == "       1000"
    assert [seg[0] for seg in (lines[1][1], lines[2][1], lines[0][1])] == ["diff.remove", "diff.add", "diff.context"]


def test_a_long_diff_line_wraps_under_its_text_column():
    texts = _texts(b.diff_lines([b.DiffLine(7, "+", "word " * 20)], 40))
    col = texts[0].index("word")
    assert all(row.startswith(" " * col) and row[col] != " " for row in texts[1:])


# -- Task blocks (§4) ---------------------------------------------------------


def _op(**kw):
    base = dict(ref="o-82", op_id="op-82", say="move redaction off the loop", phase="generate", started_at=100.0)
    base.update(kw)
    return OpView(**base)


def _calls(n, code=0):
    return tuple(ToolCall(say=f"Read(/repo/jarvis/f{i}.py)", exit_code=code) for i in range(n))


def test_a_live_task_shows_its_latest_calls_and_its_phase():
    op = _op(tools=_calls(5), tool_count=9)
    lines = _texts(b.live_task(op, _vm(op), 80))
    assert lines == ["⏺ Task(o-82 · move redaction off the loop)", "     … +6 tool calls (ctrl+o to expand)",
                     "  ⎿  Read(f2.py)", "  ⎿  Read(f3.py)", "  ⎿  Read(f4.py)", "  ⎿  Weaving…"]


def test_a_live_task_expanded_shows_every_kept_call_and_the_thinking():
    op = _op(tools=_calls(5), tool_count=5)
    vm = with_status(_vm(op), expanded=True, thinking={"op-82": "the loop blocks on a lock"})
    lines = b.live_task(op, vm, 80)
    assert len([ln for ln in _texts(lines) if "Read(" in ln]) == 5
    assert (("thinking", "     the loop blocks on a lock"),) in lines


def test_a_failed_call_says_its_exit_code():
    op = _op(tools=_calls(1, code=2), tool_count=1)
    assert "     Error (exit 2)" in _texts(b.live_task(op, _vm(op), 80))


def test_a_compact_task_is_its_header_and_phase():
    op = _op(tools=_calls(3), tool_count=3, phase="")
    assert _texts(b.live_task(op, _vm(op), 80, compact=True)) == [
        "⏺ Task(o-82 · move redaction off the loop)", "  ⎿  Starting…"]


def test_a_phase_with_no_verb_is_said_as_itself():
    op = _op(phase="dreaming")
    assert _texts(b.live_task(op, _vm(op), 80))[-1] == "  ⎿  Dreaming…"


# -- the finished op (§4.1) --------------------------------------------------


def _finished(**kw):
    base = dict(state="completed", ended_at=172.0, steps=(Step("plan", 100.0), Step("generate", 112.0)),
                tools=_calls(2), tool_count=2, tokens_in=12100, tokens_out=3400)
    base.update(kw)
    return _op(**base)


def test_the_finished_block_has_steps_calls_collapsed_and_one_totals_line():
    op = _finished(outcome="landed", commit="1a2b3c4d5e6f7")
    vm = with_status(_vm(op), spend=Spend(0.014, {"op-82": 0.014}))
    assert _texts(b.finished_task(op, vm, 100)) == [
        "⏺ Task(o-82 · move redaction off the loop)",
        "  ⎿  plan (12s)", "  ⎿  generate (1m 0s)", "  ⎿  2 tool calls (ctrl+o to expand)",
        "  ⎿  landed 1a2b3c4d5e · 1m 12s · ↑ 12.1k ↓ 3.4k tokens · $0.014",
        "  ⎿  /undo o-82 · /why o-82"]


@pytest.mark.parametrize("kw,want", [
    (dict(outcome="landed", commit="abc"), "/undo o-82 · /why o-82"),
    (dict(outcome="landed", commit="abc", held_for_restart=True), "/why o-82"),
    (dict(outcome="landed"), "/why o-82"),
    (dict(outcome="vetoed"), "/why o-82"), (dict(outcome="proposed"), "/why o-82"),
    (dict(outcome="undone", commit="abc"), "/why o-82"), (dict(state="failed"), "/why o-82"),
    (dict(state="cancelled"), ""), (dict(state="completed"), "")])
def test_a_block_offers_undo_for_a_landing_and_why_for_a_decision(kw, want):
    op = _finished(**kw)
    assert b.next_commands(op) == want
    last = b.finished_task(op, _vm(op), 80)[-1]
    assert _texts([last])[0] == (f"  ⎿  {want}" if want else "  ⎿  " + b.totals_text(op, _vm(op)))
    assert not want or last[-1][0] == b.MUTED


@pytest.mark.parametrize("kw,want", [
    (dict(outcome="landed", commit="abc", held_for_restart=True), "landed abc · held for restart"),
    (dict(outcome="landed"), "landed"),
    (dict(outcome="proposed"), "proposed"),
    (dict(outcome="vetoed", rung="explore", reason="no_op_mode_veto"), "vetoed — explore: no_op_mode_veto"),
    (dict(outcome="vetoed", reason="no_op_mode_veto"), "vetoed — no_op_mode_veto"),
    (dict(outcome="undone", undone_why="click rate fell"), "undone — click rate fell"),
    (dict(state="failed", reason="validate_exhausted"), "failed — validate_exhausted"),
    (dict(state="cancelled"), "cancelled — no reason given"),
    (dict(state="completed"), "completed"),
])
def test_outcomes_are_worded_as_the_spec_says(kw, want):
    assert b.outcome_text(_finished(**kw)) == want


def test_a_veto_costs_what_the_governor_says_never_a_constant():
    op = _finished(outcome="vetoed", reason="no_op_mode_veto", tokens_in=0, tokens_out=0)
    assert b.totals_text(op, _vm(op)).endswith(" · 1m 12s · $0.00")
    vm = with_status(_vm(op), spend=Spend(0.02, {"op-82": 0.02}))
    assert b.totals_text(op, vm).endswith("$0.020")


@pytest.mark.parametrize("kw,style", [
    (dict(outcome="landed"), "glyph.landed"), (dict(state="failed"), "glyph.failed"),
    (dict(outcome="proposed"), "glyph.needs"), (dict(outcome="vetoed"), "glyph.dim"),
    (dict(state="completed"), "glyph"),
])
def test_the_glyph_colour_carries_the_outcome(kw, style):
    op = _finished(**kw)
    assert b.finished_task(op, _vm(op), 80)[0][0][0] == style


def test_the_finished_block_expanded_lists_its_calls():
    op = _finished()
    vm = with_status(_vm(op), expanded=True)
    assert [t for t in _texts(b.finished_task(op, vm, 80)) if "Read(" in t] == ["  ⎿  Read(f0.py)", "  ⎿  Read(f1.py)"]


def test_steps_with_no_time_have_no_duration():
    op = _finished(steps=(Step("plan", None),), ended_at=None)
    assert "  ⎿  plan" in _texts(b.finished_task(op, _vm(op), 80))


# -- the spinner line --------------------------------------------------------


def test_no_spinner_when_nothing_runs():
    assert b.spinner_line(_vm(), 80) == ()


def test_the_spinner_line_in_one_parenthesis():
    ops = (_op(), _op(ref="o-83", op_id="op-83", phase="plan", started_at=130.0))
    vm = with_status(_vm(*ops), tokens={"op-82": 8000, "op-83": 400}, spend=Spend(0.014, {"op-82": 0.014}))
    assert plain(b.spinner_line(vm, 100, now=172.0)) == "✻ Planning… (2 ops · 1m 12s · ↓ 8.4k tokens · $0.014 · esc to steer)"


def test_one_op_is_not_counted_and_unknown_figures_are_left_out():
    vm = _vm(_op())
    assert plain(b.spinner_line(vm, 100)) == "✻ Weaving… ($0.00 · esc to steer)"


@pytest.mark.parametrize("width", range(8, 80))
def test_a_narrow_spinner_drops_fields_least_needed_first(width):
    ops = (_op(), _op(ref="o-83", op_id="op-83"))
    vm = with_status(_vm(*ops), tokens={"op-82": 8000})
    text = plain(b.spinner_line(vm, width, now=172.0))
    assert text.startswith("✻ Weaving…")
    if width >= 70:
        assert "2 ops" in text
    if "(" in text:
        assert text.endswith("esc to steer)") and cells(text) <= width


# -- the live region ---------------------------------------------------------


def _running(n):
    events = [{"seq": i, "at": 100.0 + i, "kind": "op.started", "id": f"o-{i}", "say": f"op {i}",
               "data": {"op_id": f"op-{i}"}} for i in range(1, n + 1)]
    return fold(_vm(), events)


def test_the_live_region_fits_its_share_of_the_rows():
    vm = _running(6)
    for rows in (10, 16, 24, 40):
        live = render_live(vm, 80, rows=rows, now=200.0)
        frame = 5
        assert len(live) <= max(frame, rows // 2)


def test_a_crowded_live_region_compacts_then_counts_the_rest():
    vm = _running(6)
    texts = _texts(render_live(vm, 80, rows=20, now=200.0))
    assert texts[0].startswith("  … +") and texts[0].endswith("more running")
    assert "⏺ Task(o-6 · op 6)" in texts


def test_with_no_room_only_the_frame_is_drawn():
    texts = _texts(render_live(_running(3), 80, rows=4, now=200.0))
    assert texts[0].startswith("✻ ") and len(texts) == 5


def test_the_live_region_is_unbounded_without_rows():
    assert len(render_live(_running(6), 80, now=200.0)) == 6 * 3 + 5


def test_every_live_line_fits_the_terminal():
    vm = with_status(_running(4), expanded=True)
    for width in (1, 5, 20, 60):
        assert all(cells(plain(line)) <= width for line in render(vm, width, rows=30, now=200.0))

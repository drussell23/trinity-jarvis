"""CockpitViewModel: built from the event spine's events, one source per fact
(cockpit spec §10-§11, slice 2)."""

from __future__ import annotations

import pytest

from backend.core.ouroboros.ui.cockpit_view_model import (
    CockpitViewModel, Snake, Spend, echo, fold, with_status,
)


def _ev(seq, kind, ref=None, say="something happened", who="O+V", **data):
    event = {"seq": seq, "at": 1000.0 + seq, "kind": kind, "who": who, "say": say}
    if ref:
        event["id"] = ref
    if data:
        event["data"] = data
    return event


def _life(ref="o-1", op_id="op-1"):
    return [
        _ev(1, "op.started", ref, "fix the stall", who="Body", op_id=op_id),
        _ev(2, "op.phase", ref, "generate", op_id=op_id, phase="GENERATE"),
    ]


def test_a_started_op_is_live_with_its_words_and_its_ids():
    vm = fold(CockpitViewModel(), _life())
    (op,) = vm.ops
    assert (op.ref, op.op_id, op.who, op.say, op.phase) == ("o-1", "op-1", "Body", "fix the stall", "generate")
    assert op.live and vm.live_ops == (op,)
    assert op.started_at == 1001.0


@pytest.mark.parametrize("kind,state", [
    ("op.completed", "completed"), ("op.cancelled", "cancelled"), ("op.failed", "failed"),
])
def test_an_ending_ends_the_op_with_its_reason(kind, state):
    vm = fold(CockpitViewModel(), _life() + [_ev(3, kind, "o-1", state, reason="why_not")])
    (op,) = vm.ops
    assert (op.state, op.reason, op.ended_at, op.live) == (state, "why_not", 1003.0, False)
    assert vm.live_ops == ()


def test_a_phase_after_the_end_does_not_reopen_the_op():
    vm = fold(CockpitViewModel(), _life() + [_ev(3, "op.completed", "o-1", "completed"),
                                               _ev(4, "op.phase", "o-1", "verify")])
    assert vm.ops[0].state == "completed" and vm.ops[0].phase == "generate"


def test_a_running_op_whose_start_was_lost_still_counts():
    """Fix 3: an op is counted from its own events, so a reader that lost
    the start still shows the op running, never 0 ops."""
    vm = fold(CockpitViewModel(), [_ev(7, "op.phase", "o-9", "validate", op_id="op-9")], lost=6)
    assert [op.ref for op in vm.live_ops] == ["o-9"]
    assert vm.ops[0].op_id == "op-9" and vm.lost == 6


def test_an_end_with_no_start_closes_an_op_never_seen():
    vm = fold(CockpitViewModel(), [_ev(3, "op.failed", "o-4", "failed", reason="boom")])
    assert vm.ops[0].state == "failed" and vm.live_ops == ()


def test_two_ops_keep_their_own_lives():
    events = _life("o-1", "op-1") + [
        _ev(3, "op.started", "o-2", "second", op_id="op-2"),
        _ev(4, "op.completed", "o-1", "completed"),
    ]
    vm = fold(CockpitViewModel(), events)
    assert [(op.ref, op.state) for op in vm.ops] == [("o-1", "completed"), ("o-2", "running")]


def test_folding_the_same_batch_twice_changes_nothing():
    once = fold(CockpitViewModel(), _life())
    assert fold(once, _life()) == once
    assert once.after == 2


def test_events_that_are_not_mappings_or_have_no_seq_are_skipped():
    vm = fold(CockpitViewModel(), [None, "x", {"kind": "op.started", "id": "o-1", "say": "s"}])
    assert vm.ops == () and vm.entries == ()


def test_blocks_are_the_lives_and_the_backlog_not_the_phases():
    events = _life() + [_ev(3, "backlog.filed", None, "a goal", task_id="t"),
                        _ev(4, "spine.dropped", None, "2 dropped", count=2),
                        _ev(5, "op.completed", "o-1", "completed")]
    vm = fold(CockpitViewModel(), events)
    assert [(e.ref, e.text) for e in vm.entries] == [
        ("o-1", "fix the stall"), ("", "filed a goal"), ("o-1", "completed")]
    assert [e.kind for e in vm.entries] == ["event", "event", "op_end"]


def test_a_backlog_block_says_whether_the_goal_was_filed_or_taken():
    events = [_ev(1, "backlog.filed", None, "a goal", task_id="t"),
              _ev(2, "backlog.taken", None, "a goal", task_id="t")]
    events.append(dict(_ev(3, "backlog.taken", None, "b goal"), refs=["o-4", 7]))
    vm = fold(CockpitViewModel(), events)
    assert [e.text for e in vm.entries] == ["filed a goal", "took a goal", "took b goal as o-4"]


def test_an_event_with_no_words_opens_no_block():
    vm = fold(CockpitViewModel(), [_ev(1, "backlog.filed", None, "   ")])
    assert vm.entries == ()


def test_the_transcript_and_the_ops_are_bounded():
    events = [_ev(n, "op.started", f"o-{n}", f"op {n}") for n in range(1, 8)]
    events += [_ev(8 + n, "op.completed", f"o-{n}", "completed") for n in range(1, 6)]
    vm = fold(CockpitViewModel(max_entries=4), events)
    assert len(vm.entries) == 4 and vm.entries[-1].seq == 13
    assert [op.ref for op in vm.live_ops] == ["o-6", "o-7"]
    assert len(vm.ops) == 4


def test_live_ops_are_kept_past_the_bound():
    events = [_ev(n, "op.started", f"o-{n}", f"op {n}") for n in range(1, 6)]
    vm = fold(CockpitViewModel(max_entries=2), events)
    assert len(vm.live_ops) == 5


def test_input_is_echoed_once_and_empty_input_not_at_all():
    vm = echo(echo(CockpitViewModel(), "why is o-1 slow?"), "   ")
    assert [(e.kind, e.text) for e in vm.entries] == [("echo", "why is o-1 slow?")]


def test_echo_is_bounded_too():
    vm = CockpitViewModel(max_entries=2)
    for n in range(4):
        vm = echo(vm, f"said {n}")
    assert [e.text for e in vm.entries] == ["said 2", "said 3"]


def test_status_facts_change_only_when_given():
    vm = with_status(CockpitViewModel(), mode="explore", resting_mode="safe_auto",
                     spend=Spend(0.25, {"op-1": 0.25}), backlog=4)
    assert (vm.mode, vm.resting_mode, vm.spend.total_usd, vm.backlog) == ("explore", "safe_auto", 0.25, 4)
    assert with_status(vm) is vm
    assert with_status(vm, backlog=0).mode == "explore"


def test_the_model_is_immutable():
    vm = CockpitViewModel()
    with pytest.raises(Exception):
        vm.mode = "watch"  # type: ignore[misc]
    assert vm.snake == Snake()


def test_op_lookup_by_reference():
    vm = fold(CockpitViewModel(), _life())
    assert vm.op("o-1").op_id == "op-1" and vm.op("o-2") is None


# -- slice 3: steps, tool calls, diffs, outcomes -----------------------------


from backend.core.ouroboros.ui.cockpit_view_model import MAX_KEPT_PER_OP, Step  # noqa: E402


def test_each_phase_is_a_step_with_its_time():
    vm = fold(CockpitViewModel(), _life() + [_ev(3, "op.phase", "o-1", "validate", phase="VALIDATE")])
    assert vm.ops[0].steps == (Step("generate", 1002.0), Step("validate", 1003.0))


def test_a_tool_call_is_kept_with_its_figures():
    tool = _ev(3, "op.tool", "o-1", "Bash(pytest -q)", tool="bash", exit_code=1, duration_s="7.9", out_lines=40)
    tool["data"]["ref"] = "t-42"
    (call,) = fold(CockpitViewModel(), _life() + [tool]).ops[0].tools
    assert (call.say, call.tool, call.exit_code, call.duration_s, call.out_lines, call.ref) == (
        "Bash(pytest -q)", "bash", 1, 7.9, 40, "t-42")


@pytest.mark.parametrize("code,want", [(None, None), (0, 0), (-9, -9), ("2", 2), (True, None), ("x", None)])
def test_exit_codes_signals_included(code, want):
    vm = fold(CockpitViewModel(), _life() + [_ev(3, "op.tool", "o-1", "Bash(x)", exit_code=code)])
    assert vm.ops[0].tools[0].exit_code == want


def test_bad_tool_figures_read_as_unknown_or_zero():
    vm = fold(CockpitViewModel(), _life() + [_ev(3, "op.tool", "o-1", "Bash(x)", duration_s="?", out_lines=-4)])
    call = vm.ops[0].tools[0]
    assert (call.duration_s, call.out_lines) == (None, 0)


def test_calls_past_the_bound_are_counted_not_kept():
    calls = [_ev(3 + n, "op.tool", "o-1", f"Read(f{n})") for n in range(MAX_KEPT_PER_OP + 7)]
    op = fold(CockpitViewModel(), _life() + calls).ops[0]
    assert len(op.tools) == MAX_KEPT_PER_OP and op.tool_count == MAX_KEPT_PER_OP + 7
    assert op.tools[-1].say == f"Read(f{MAX_KEPT_PER_OP + 6})"


def test_a_diff_is_kept_with_its_counts():
    diff = _ev(3, "op.diff", "o-1", "Updated a.py with 1 addition and 1 removal", path="a.py", added=1, removed=1)
    diff["data"]["ref"] = "d-7"
    (note,) = fold(CockpitViewModel(), _life() + [diff]).ops[0].diffs
    assert (note.path, note.added, note.removed, note.ref) == ("a.py", 1, 1, "d-7")


def test_after_the_end_calls_and_phases_are_ignored_but_a_diff_is_kept():
    late = [_ev(3, "op.completed", "o-1", "completed"), _ev(4, "op.tool", "o-1", "Read(x)"),
            _ev(5, "op.diff", "o-1", "Updated x"), _ev(6, "op.phase", "o-1", "verify")]
    op = fold(CockpitViewModel(), _life() + late).ops[0]
    assert (op.tools, op.tool_count, len(op.diffs), len(op.steps)) == ((), 0, 1, 1)


def test_the_outcome_is_what_the_ending_says():
    end = _ev(3, "op.completed", "o-1", "completed", outcome="landed", commit="1a2b", held_for_restart=True,
              rung="safe_auto", tokens_in=120, tokens_out="34")
    op = fold(CockpitViewModel(), _life() + [end]).ops[0]
    assert (op.outcome, op.commit, op.held_for_restart, op.rung, op.tokens_in, op.tokens_out) == (
        "landed", "1a2b", True, "safe_auto", 120, 34)


def test_the_outcome_is_never_read_from_the_reason():
    end = _ev(3, "op.completed", "o-1", "completed: no_op_mode_veto", reason="no_op_mode_veto")
    assert fold(CockpitViewModel(), _life() + [end]).ops[0].outcome == ""


def test_held_for_restart_must_be_true_itself():
    end = _ev(3, "op.completed", "o-1", "completed", held_for_restart="yes")
    assert fold(CockpitViewModel(), _life() + [end]).ops[0].held_for_restart is False


def test_an_undo_is_its_own_block_and_leaves_the_finished_block_as_it_was():
    events = _life() + [_ev(3, "op.completed", "o-1", "completed", outcome="landed"),
                        _ev(4, "op.undone", "o-1", "click rate fell", reason="click rate fell")]
    vm = fold(CockpitViewModel(), events)
    op = vm.ops[0]
    assert (op.outcome, op.undone_why) == ("landed", "click rate fell")
    assert [(e.kind, e.text) for e in vm.entries[-2:]] == [("op_end", "completed"),
                                                           ("event", "undone — click rate fell")]


def test_an_undo_with_no_reason_says_so():
    vm = fold(CockpitViewModel(), _life() + [_ev(3, "op.undone", "o-1", "")])
    assert vm.ops[0].undone_why == "no reason given"
    assert vm.entries[-1].text == "undone — no reason given"


def test_status_refuses_a_fact_it_does_not_know():
    with pytest.raises(TypeError):
        with_status(CockpitViewModel(), ops=())
    vm = with_status(CockpitViewModel(), expanded=True, tokens={"op-1": 5}, thinking={"op-1": "t"})
    assert (vm.expanded, vm.tokens, vm.thinking) == (True, {"op-1": 5}, {"op-1": "t"})

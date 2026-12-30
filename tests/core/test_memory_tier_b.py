"""memory_tier_b: when the allocation tracer may be let on, when it must end, and what is read while it is on."""
from __future__ import annotations

import dataclasses
import tracemalloc

import pytest

from backend.core import memory_tier_b as tb

MB = 1024 * 1024
RAW = {"min_settled_turn": 3, "max_turns": 2, "max_windows": 2, "frame_depth": 4, "trigger_mb_per_turn": 2.0,
       "min_resolved_share": 0.5, "max_stall_ms": 500, "max_overhead_ms": 3000, "poll_ms": 100}
CFG = tb.parse(RAW)
#: A look that asks for the tracer: a settled block of two turns that kept 5 MB, a fifth of it named.
ASKS = {"settled": True, "turns": 2, "held_mb": 5.0, "named_mb": 1.0}


@pytest.fixture(autouse=True)
def _untraced():
    tracemalloc.stop()
    yield
    tracemalloc.stop()


# ---------------------------------------------------------------- the settings
def test_the_settings_are_the_policys_own():
    assert CFG == tb.Settings(3, 2, 2, 4, 2.0, 0.5, 500.0, 3000.0, 100.0)
    assert (type(CFG.min_settled_turn), type(CFG.max_turns), type(CFG.max_windows), type(CFG.frame_depth)) == (int,) * 4


@pytest.mark.parametrize("name", sorted(RAW))
def test_a_setting_missing_or_not_above_zero_is_named(name):
    with pytest.raises(ValueError, match=name):
        tb.parse({k: v for k, v in RAW.items() if k != name})
    with pytest.raises(ValueError, match=name):
        tb.parse({**RAW, name: 0})


def test_no_policy_at_all_is_refused():
    with pytest.raises(ValueError):
        tb.parse(None)


# ---------------------------------------------------------------- may a window open?
def test_a_settled_block_that_kept_memory_nobody_is_named_for_opens_one():
    assert tb.refused(CFG, ASKS, opened=0, tripped=False) == ""
    assert tb.refused(CFG, ASKS, opened=1, tripped=False) == ""       # one fewer than the most


def test_warm_up_turns_are_never_traced():
    assert "tier_b.min_settled_turn" in tb.refused(CFG, {**ASKS, "settled": False}, 0, False)
    assert "turn 3" in tb.refused(CFG, {**ASKS, "settled": False}, 0, False)


@pytest.mark.parametrize("held, turns", [(4.0, 2), (2.0, 1), (0.0, 2), (-3.0, 2), (None, 2), (2.0, 0), (6.0, 3)])
def test_a_block_that_kept_no_more_than_the_bound_a_turn_does_not(held, turns):
    assert "tier_b.trigger_mb_per_turn" in tb.refused(CFG, {**ASKS, "held_mb": held, "turns": turns}, 0, False)


def test_just_over_the_bound_does_and_an_idle_block_counts_as_one_turn():
    assert tb.refused(CFG, {**ASKS, "held_mb": 4.01, "turns": 2, "named_mb": 0.0}, 0, False) == ""
    assert tb.refused(CFG, {**ASKS, "held_mb": 2.01, "turns": 0, "named_mb": 0.0}, 0, False) == ""


@pytest.mark.parametrize("named, opens", [(0.0, True), (2.49, True), (2.5, False), (5.0, False)])
def test_a_block_whose_holders_are_named_for_the_policys_share_does_not(named, opens):
    said = tb.refused(CFG, {**ASKS, "named_mb": named}, 0, False)
    assert (said == "") is opens and (opens or "tier_b.min_resolved_share" in said)


def test_no_more_windows_than_the_policy_allows_and_none_after_the_breaker():
    assert "2 window(s)" in tb.refused(CFG, ASKS, opened=2, tripped=False)
    assert "tier_b.max_windows" in tb.refused(CFG, ASKS, opened=3, tripped=False)
    assert "breaker" in tb.refused(CFG, ASKS, opened=0, tripped=True)


def test_the_first_reason_that_holds_is_the_one_said():
    worst = {"settled": False, "turns": 2, "held_mb": 0.0, "named_mb": 0.0}
    assert "breaker" in tb.refused(CFG, worst, opened=9, tripped=True)
    assert "window(s)" in tb.refused(CFG, worst, opened=9, tripped=False)
    assert "min_settled_turn" in tb.refused(CFG, worst, opened=0, tripped=False)


# ---------------------------------------------------------------- must it end?
@pytest.mark.parametrize("stall, spent, said", [(0.0, 0.0, ""), (500.0, 3000.0, ""), (500.5, 0.0, "tier_b.max_stall_ms = 500"),
                                                (0.0, 3000.5, "tier_b.max_overhead_ms = 3000"),
                                                (9000.0, 9000.0, "tier_b.max_stall_ms")])
def test_the_breaker_ends_a_window_over_either_bound_and_says_which(stall, spent, said):
    found = tb.broken(CFG, stall, spent)
    assert said in found and (found == "") is (said == "")


def test_the_breaker_says_what_it_measured():
    assert "away 612 ms" in tb.broken(CFG, 612.4, 0.0) and "took 4100 ms" in tb.broken(CFG, 0.0, 4100.0)


def test_a_window_begins_with_its_turns_and_nothing_spent():
    window = tb.Window(began=12.5, turns_left=2)
    assert (window.began, window.turns_left, window.turns, window.spent_ms, window.post_ms) == (12.5, 2, 0, 0.0, 0.0)


@pytest.mark.parametrize("settled, every, turns, needed", [
    (3, 3, 2, 8),              # the policy's: looks at 3 and 6; the block 4-6 is the first settled one; then 2 turns
    (1, 3, 2, 5),              # settled from the first turn: the look at 3 closes a settled block
    (2, 3, 2, 8),              # the block 1-3 began unsettled
    (4, 3, 2, 8),              # the block 4-6 begins exactly settled
    (5, 3, 2, 11),             # ... and one turn later it does not
    (3, 1, 2, 5),              # a look every turn: the block that is turn 3, then 2 turns
    (3, 3, 5, 11),
    (7, 2, 1, 9),
])
def test_a_phase_needs_the_first_settled_block_and_the_windows_turns(settled, every, turns, needed):
    cfg = dataclasses.replace(CFG, min_settled_turn=settled, max_turns=turns)
    assert tb.turns_needed(cfg, every) == needed


# ---------------------------------------------------------------- read while it is on
def test_what_is_alive_is_read_in_one_call_and_outlives_the_tracer():
    tracemalloc.start(3)
    kept = bytearray(3 * MB)
    traces = tb.alive()
    tracemalloc.stop()                                                 # the reading is plain data: nothing is asked again
    mine = [block for block in traces if block[1] >= 3 * MB]
    assert len(mine) == 1 and mine[0][2][0][0] == __file__ and len(mine[0][2]) <= 3 and kept
    assert tb.stacks(traces, 1)[0]["mb"] == 3.0 and not tracemalloc.is_tracing()


def test_nothing_made_before_the_table_was_cleared_is_in_it():
    tracemalloc.start(1)
    before = bytearray(4 * MB)
    tracemalloc.clear_traces()
    after = bytearray(2 * MB)
    assert [one["mb"] for one in tb.stacks(tb.alive(), 5)] == [2.0] and before and after


def test_what_the_instrument_itself_made_is_not_the_runs():
    assert tb._ours([("x.py", 1), (tb.__file__, 9)]) and not tb._ours([("x.py", 1)])
    assert tracemalloc.__file__ in tb.OWN_FILES and len(tb.OWN_FILES) == 6
    assert all(path.endswith(".py") for path in tb.OWN_FILES)
    from backend.core import memory_attribution, memory_census, memory_retainers, memory_snapshot
    assert {m.__file__ for m in (memory_attribution, memory_census, memory_retainers, memory_snapshot, tb)} < tb.OWN_FILES


def test_the_stacks_that_still_hold_memory_are_told_the_most_first_and_no_more_than_asked():
    tracemalloc.start(1)
    big = bytearray(3 * MB)
    small = [bytearray(MB // 2) for _ in range(2)]
    gone = bytearray(8 * MB)
    del gone
    traces = tb.alive()
    found = tb.stacks(traces, 2)
    assert [one["mb"] for one in found] == [3.0, 1.0]                 # what was freed is not held
    assert all("test_memory_tier_b.py" in one["stack"] for one in found) and len(tb.stacks(traces, 1)) == 1
    del big, small


def test_a_stacks_blocks_are_added_up_and_only_the_largest_stacks_are_told():
    a, b, c = (("a.py", 1), ("z.py", 9)), (("b.py", 2),), (("c.py", 3),)
    traces = [(0, MB, a), (0, 4 * MB, b), (0, 2 * MB, a), (0, 2 * MB, c)]
    assert tb.stacks(traces, 2) == [{"mb": 4.0, "blocks": 1, "stack": "b.py:2"}, {"mb": 3.0, "blocks": 2, "stack": "a.py:1 < z.py:9"}]
    assert [one["stack"] for one in tb.stacks(traces, 3)] == ["b.py:2", "a.py:1 < z.py:9", "c.py:3"]
    assert tb.stacks(iter(traces), 1) == [{"mb": 4.0, "blocks": 1, "stack": "b.py:2"}] and tb.stacks([], 3) == []


def test_a_stack_that_holds_next_to_nothing_is_not_told():
    traces = [(0, 5242, (("a.py", 1),)), (0, 5243, (("b.py", 2),)), (0, 9 * MB, ((tb.__file__, 3), ("c.py", 4)))]
    assert tb.stacks(traces, 5) == [{"mb": 0.01, "blocks": 1, "stack": "b.py:2"}]

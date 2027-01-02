"""The hint line's states and the agent tree under the prompt (cockpit spec
§5, §6; slice 4), on hand-built view models. The priority order is the
policy file's (``cockpit.hint_priority``), read through the real source."""

from __future__ import annotations

import dataclasses

import pytest

from backend.core.ouroboros.ui import cockpit_sources
from backend.core.ouroboros.ui.cockpit_hints import (
    LEFT_RULES, RIGHT_RULES, agent_lines, hint_state, pause_targets, ranked, tab_title, tree_shown,
)
from backend.core.ouroboros.ui.cockpit_render import RESULT_COL, TEXT_COL, _beside_an_alert, cells, hint_line, plain, render_live
from backend.core.ouroboros.ui.cockpit_view_model import (
    CockpitViewModel, ExecutionNode, HintFacts, HintPriority, Money, OpView, with_status,
)

POLICY = cockpit_sources.hint_priority()
MIN_OPS = cockpit_sources.agent_tree_min_ops()
LIVE = (OpView(ref="o-1", op_id="a", state="running"), OpView(ref="o-2", op_id="b", state="running"))
TREE_OPS = (
    OpView(ref="o-82", op_id="x", who="Body", say="move redaction off the event loop", phase="verify",
           state="running", started_at=100.0),
    OpView(ref="o-83", op_id="y", who="Sight", say="cache the Calendar layout", phase="plan",
           state="running", started_at=148.0),
)
WORKERS = {"o-82": (ExecutionNode("w-1", say="stream 1", phase="generate", started_at=160.0),
                    ExecutionNode("w-2", say="stream 2", phase="generate", started_at=161.0,
                                  children=(ExecutionNode("w-3", say="subagent"),)))}
NOW = 170.0


def _vm(priority=POLICY, min_ops=MIN_OPS, **facts) -> CockpitViewModel:
    ops = facts.pop("ops", ())
    hints = HintFacts(**facts.pop("hints", {}))
    vm = dataclasses.replace(CockpitViewModel(), ops=ops, hint_priority=priority or HintPriority(),
                             agent_tree_min_ops=min_ops)
    return with_status(vm, hints=hints, **facts)


def test_the_policy_file_declares_the_order():
    assert POLICY is not None and POLICY.left[0] == "needs_you" and POLICY.right[0] == "credit_low"


# -- each state alone: the spec's §5 table, row by row ---------------------------

ROWS = [
    ("idle", _vm(backlog=4, hints={"senses_watched": 5}), "left",
     ("watching for work", "? for help"), ()),
    ("working", _vm(ops=LIVE[:1]), "left", ("esc to steer", "ctrl+o for details"), ("1 job",)),
    ("agents", _vm(ops=TREE_OPS, workers=WORKERS, backlog=4), "left",
     ("↓ to view agents", "esc to steer"), ("5 agents",)),
    ("jarvis_listening", _vm(hints={"talking": True}), "left", ("JARVIS is listening",), ("Hearing live",)),
    ("needs_you", _vm(hints={"needs_you": 1}), "left", ("1 thing needs you", "tab to see it"), None),
    ("away", _vm(hints={"away_landed": 2, "away_needs_you": 1}), "left",
     ("while you were away: 2 landed", "1 needs you"), None),
    ("autonomous_spent", _vm(hints={"autonomous_spent_resumes": "00:00"}), "right",
     None, ("autonomous budget spent", "resumes 00:00")),
    ("grant", _vm(hints={"grant_in_use": Money(6.40, 20.0)}), "right", None, ("grant $6.40 of $20.00 this month",)),
    ("grant_ceiling", _vm(hints={"grant_ceiling_until": "1 Jan"}), "right",
     None, ("grant ceiling reached", "free lanes only until 1 Jan")),
    ("close_to_cap", _vm(hints={"near_cap": Money(1.38, 1.50)}), "right",
     None, ("$1.38 of $1.50", "autonomous work pauses at the cap")),
    ("credit_low", _vm(hints={"credit_low": "auto-reload on"}), "right", None, ("credit low", "auto-reload on")),
    ("memory_tight", _vm(hints={"memory_shed": 2}), "right", None, ("memory tight", "2 optional parts shed")),
]


@pytest.mark.parametrize("name,vm,side,left,right", ROWS, ids=[r[0] for r in ROWS])
def test_each_state_reads_as_the_spec_shows(name, vm, side, left, right):
    left_name, left_fields, right_name, right_fields = hint_state(vm)
    assert (left_name if side == "left" else right_name) == name
    if left is not None:
        assert left_fields == left
    if right is not None:
        assert right_fields == right


def test_the_policy_names_every_state_and_no_other():
    assert set(POLICY.left) == set(LEFT_RULES) and set(POLICY.right) == set(RIGHT_RULES)


def test_one_of_each_is_singular():
    assert hint_state(_vm(ops=LIVE[:1]))[3] == ("1 job",)
    assert hint_state(_vm(hints={"memory_shed": 1}))[3] == ("memory tight", "1 optional part shed")
    assert hint_state(_vm(expanded=True, hints={"senses_watched": 1}))[3] == ("watching 1 sense",)


def test_an_unknown_fact_shows_nothing():
    """A source that could not answer leaves its fact at the default: no
    invented figure (L1)."""
    assert hint_state(_vm()) == ("idle", ("watching for work", "? for help"), "", ())


# -- priority: the policy's order, alerts never hidden ------------------------------

EVERYTHING = {"needs_you": 2, "away_landed": 3, "talking": True, "senses_watched": 5,
              "autonomous_spent_resumes": "00:00", "grant_ceiling_until": "1 Jan",
              "near_cap": Money(1.0, 1.5), "credit_low": "top up in Console", "memory_shed": 1,
              "grant_in_use": Money(6.4, 20.0)}


def _without(*names):
    return {k: v for k, v in EVERYTHING.items() if k not in names}


@pytest.mark.parametrize("removed,want", [
    ((), "needs_you"),
    (("needs_you",), "jarvis_listening"),
    (("needs_you", "talking"), "away"),
    (("needs_you", "talking", "away_landed"), "agents"),
])
def test_the_left_side_follows_the_policy(removed, want):
    assert hint_state(_vm(ops=TREE_OPS, workers=WORKERS, hints=_without(*removed)))[0] == want


@pytest.mark.parametrize("removed,want", [
    ((), "credit_low"),
    (("credit_low",), "autonomous_spent"),
    (("credit_low", "autonomous_spent_resumes"), "grant_ceiling"),
    (("credit_low", "autonomous_spent_resumes", "grant_ceiling_until"), "close_to_cap"),
    (("credit_low", "autonomous_spent_resumes", "grant_ceiling_until", "near_cap"), "memory_tight"),
    (("credit_low", "autonomous_spent_resumes", "grant_ceiling_until", "near_cap", "memory_shed"), "grant"),
])
def test_the_right_side_follows_the_policy(removed, want):
    assert hint_state(_vm(ops=LIVE, hints=_without(*removed)))[2] == want


def test_agents_beat_plain_work_and_work_beats_idle():
    assert hint_state(_vm(ops=TREE_OPS, workers=WORKERS))[0] == "agents"
    assert hint_state(_vm(ops=TREE_OPS[:1]))[0] == "working"
    assert hint_state(_vm())[0] == "idle"


def test_the_policy_says_how_many_ops_show_the_tree():
    assert MIN_OPS == 2


ONE, TWO = (ExecutionNode("w-1"),), (ExecutionNode("w-1"), ExecutionNode("w-2"))


@pytest.mark.parametrize("ops,workers,min_ops,shown", [
    (TREE_OPS[:1], {}, 2, False),                       # one op, no worker
    (TREE_OPS[:1], {"o-82": ONE}, 2, False),            # one op, one worker
    (TREE_OPS[:1], {"o-82": TWO}, 2, True),             # one op, parallel workers
    (TREE_OPS[:1], {"o-82": (ExecutionNode("w-1", children=ONE),)}, 2, True),   # nested workers count
    (TREE_OPS, {}, 2, True),                            # two single-worker ops
    (TREE_OPS, {}, 3, False),
    (TREE_OPS, {}, None, False),                        # the policy unread: only parallel workers show it
    (TREE_OPS[:1], {}, 0, True),                        # a floor below one is one
])
def test_the_tree_shows_for_enough_ops_or_parallel_workers(ops, workers, min_ops, shown):
    vm = _vm(ops=ops, workers=workers, min_ops=min_ops)
    assert tree_shown(vm) is shown
    assert bool(agent_lines(vm, 90, NOW)) is shown
    assert (hint_state(vm)[0] == "agents") is shown

def test_the_order_is_the_policys_not_the_codes():
    flipped = HintPriority(left=("idle", "needs_you"), right=("idle", "credit_low"))
    _, left, _, right = hint_state(_vm(priority=flipped, expanded=True, backlog=4, hints={"needs_you": 1, "credit_low": "x"}))
    assert left == ("watching for work", "? for help") and right == ("4 in backlog",)


def test_a_state_the_policy_forgets_still_shows_after_the_named_ones():
    assert ranked(LEFT_RULES, ("idle",))[0] == "idle"
    assert set(ranked(LEFT_RULES, ("idle",))) == set(LEFT_RULES)
    assert hint_state(_vm(priority=HintPriority(right=("ops",)), hints={"credit_low": "x"}))[2] == "credit_low"


def test_a_name_no_state_has_is_ignored():
    assert ranked(RIGHT_RULES, ("nonsense", "ops")) == ranked(RIGHT_RULES, ("ops",))


def test_hidden_alerts_are_counted_after_the_winners_first_field():
    _, _, name, right = hint_state(_vm(hints={"credit_low": "auto-reload on", "memory_shed": 2,
                                               "grant_in_use": Money(1.0, 20.0)}))
    assert name == "credit_low" and right == ("credit low", "+1 alert", "auto-reload on")
    _, _, _, many = hint_state(_vm(hints=_without("needs_you")))
    assert many[1] == "+4 alerts"


def test_routine_states_are_not_counted_as_alerts():
    _, _, _, right = hint_state(_vm(ops=LIVE, hints={"memory_shed": 1, "grant_in_use": Money(1.0, 20.0)}))
    assert right == ("memory tight", "1 optional part shed")


def test_the_badge_survives_a_narrow_line():
    vm = _vm(hints={"credit_low": "top up in Console", "memory_shed": 2})
    assert "+1 alert" in plain(hint_line(vm, 40))
    assert "? for help" in plain(hint_line(vm, 120))                   # with room for both, both


def test_an_alert_takes_only_the_room_it_needs():
    vm = _vm(hints={"memory_shed": 2})                                # "memory tight · 2 optional parts shed" is 36 cells
    shown = lambda width: plain(hint_line(vm, width)).split("memory")[0].strip()
    assert shown(2 + 30 + 2 + 36) == "watching for work · ? for help"
    assert shown(2 + 30 + 2 + 35) == "watching for work"
    assert plain(hint_line(vm, 2 + 17 + 2 + 36)).startswith("  watching for work ")
    assert plain(hint_line(vm, 2 + 17 + 2 + 35)).strip() == "memory tight · 2 optional parts shed"


def test_an_alert_is_owed_room_for_its_first_two_fields_alone():
    assert _beside_an_alert(("left", "more"), ("aaaa", "bbbb", "cccc"), 4 + 2 + 11) == ("left",)
    assert _beside_an_alert(("left", "more"), ("aaaa", "bbbb", "cccc"), 4 + 2 + 10) == ()


def test_a_goal_uses_all_the_room_its_row_has():
    row = plain(agent_lines(_vm(ops=(dataclasses.replace(TREE_OPS[0], say="x" * 400), TREE_OPS[1])), 100, NOW)[1])
    assert cells(row) == 100 and "x…   checking" in row


def test_what_needs_you_never_gives_way():
    vm = _vm(hints={"needs_you": 1, "memory_shed": 2})
    assert plain(hint_line(vm, 40)).startswith("  1 thing needs you · tab to see it")


def test_a_narrow_line_cuts_what_is_no_alert_from_the_right():
    vm = _vm(hints={"today": Money(0.34, 3.0)})
    assert plain(hint_line(vm, 40)) == "  watching for work · ? for help"


def test_the_mode_leads_only_off_its_resting_rung():
    resting = _vm(mode="safe_auto", resting_mode="safe_auto", hints={"needs_you": 1})
    moved = _vm(mode="explore", resting_mode="safe_auto", hints={"needs_you": 1})
    assert hint_state(resting)[1][0] == "1 thing needs you"
    assert hint_state(moved)[1][:3] == ("explore", "shift+tab to cycle", "1 thing needs you")


# -- the line: amber, cut at field boundaries ------------------------------------

def test_needs_you_is_drawn_amber_and_nothing_else_is():
    assert any(style == "hint.alert" for style, _ in hint_line(_vm(hints={"needs_you": 1}), 80))
    assert not any(style == "hint.alert" for style, _ in hint_line(_vm(ops=LIVE), 80))


@pytest.mark.parametrize("width", range(1, 90))
def test_the_line_is_cut_only_between_fields(width):
    vm = _vm(hints={"away_landed": 2, "away_needs_you": 1, "near_cap": Money(1.38, 1.5), "memory_shed": 1})
    _, left, _, right = hint_state(vm)
    text = plain(hint_line(vm, width))
    assert cells(text) <= width
    for part in (p for p in text.strip().split("  ") if p.strip()):
        assert all(f.strip() in left + right for f in part.split(" · ")), (width, text)


# -- the agent tree (§6) -----------------------------------------------------------

def _tree(**facts):
    return _vm(ops=TREE_OPS, workers=WORKERS, **facts)


def test_every_running_op_is_a_top_level_node():
    tree = _tree().execution_tree
    assert [n.ref for n in tree] == ["o-82", "o-83"]
    assert [c.ref for c in tree[0].children] == ["w-1", "w-2"] and tree[1].children == ()


def test_one_row_per_op_under_a_blank_line_collapsed():
    lines = agent_lines(_tree(), 90, NOW)
    assert lines[0] == () and len(lines) == 3
    first = plain(lines[1])
    assert first.startswith(" " * TEXT_COL + "⏺ o-82  Body · move redaction off the event loop · 3 workers")
    assert first.endswith("checking · 1m 10s") and cells(first) == 90
    assert plain(lines[2]).rstrip().endswith("planning · 22s")


@pytest.mark.parametrize("width,rows", [(40, 3), (60, 2), (100, 1), (120, 1)])
def test_a_long_goal_is_cut_to_its_row_until_it_is_selected(width, rows):
    wordy = dataclasses.replace(TREE_OPS[0], say="word " * 80)
    vm = _vm(ops=(wordy,), workers=WORKERS)
    shown = [plain(line) for line in agent_lines(vm, width, NOW)[1:]]
    assert len(shown) <= rows and all(cells(row) <= width for row in shown)
    assert "word… · 3 workers" in " ".join(" ".join(shown).split()) and ("checking · 1m 10s" in shown[0]) is (rows < 3)
    chosen = agent_lines(dataclasses.replace(vm, agent_cursor="o-82"), width, NOW)
    assert " ".join(map(plain, chosen)).count("word") == 80


def test_each_row_names_the_sense_that_started_it():
    texts = [plain(line).strip() for line in agent_lines(_tree(), 90, NOW)[1:]]
    assert [t.split("  ", 2)[1].split(" · ")[0] for t in texts] == ["Body", "Sight"]


def test_the_selected_row_opens_its_workers_nested():
    lines = agent_lines(_tree(agent_cursor="o-82"), 90, NOW)
    texts = [plain(line) for line in lines[1:]]
    assert lines[1][0][0] == "agent.selected" and lines[-1][0][0] == "glyph"
    assert texts[1].startswith(" " * RESULT_COL + "⎿ w-1  stream 1") and texts[1].rstrip().endswith("writing the change · 10s")
    assert texts[2].startswith(" " * RESULT_COL + "⎿ w-2")
    assert texts[3].startswith(" " * (RESULT_COL + 2) + "⎿ w-3  subagent")
    assert texts[4].lstrip().startswith("⏺ o-83")


def test_ops_without_workers_draw_no_tree():
    """A lone op's Task block already says all there is."""
    assert agent_lines(_vm(ops=TREE_OPS[:1]), 80, NOW) == []
    assert agent_lines(_vm(), 80, NOW) == []


def test_without_a_clock_the_time_is_left_out():
    assert plain(agent_lines(_tree(), 100)[1]).rstrip().endswith("checking")


@pytest.mark.parametrize("width", range(16, 100, 3))
def test_rows_fit_and_wrap_at_their_text(width):
    for line in agent_lines(_tree(agent_cursor="o-82"), width, NOW)[1:]:
        assert cells(plain(line)) <= width


def test_when_narrow_the_doing_part_goes_before_the_purpose_is_cut():
    rows = " ".join(plain(line).strip() for line in agent_lines(_tree(), 30, NOW)[1:])
    assert "checking" not in rows and "move redaction off the event loop" in rows


def test_the_tree_is_drawn_under_the_hint_line():
    live = [plain(line) for line in render_live(_tree(), 90, now=NOW)]
    hint = next(i for i, t in enumerate(live) if "↓ to view agents" in t)
    assert [i for i, t in enumerate(live) if "⏺ o-8" in t and i > hint] == [hint + 2, hint + 3]


def test_a_terminal_that_draws_its_own_prompt_keeps_the_whole_tree():
    whole = render_live(_tree(), 90, now=NOW)
    at = next(i for i, line in enumerate(whole) if any(style == "prompt" for style, _ in line))
    bare = render_live(_tree(), 90, now=NOW, prompt=False)
    assert bare == whole[:at] + whole[at + 2:]                 # the input and its closing rule, nothing else
    assert len(whole[at + 2:]) == 4                            # the hint line, a blank, a row per op


# -- pause cascades -----------------------------------------------------------------

def test_a_pause_reaches_the_op_and_every_worker_under_it():
    assert pause_targets(_tree(), "o-82") == ("o-82", "w-1", "w-2", "w-3")
    assert pause_targets(_tree(), "w-2") == ("w-2", "w-3")
    assert pause_targets(_tree(), "o-83") == ("o-83",)
    assert pause_targets(_tree(), "o-99") == ()


# -- the source ------------------------------------------------------------------------

def test_the_source_reads_none_when_the_section_is_malformed(monkeypatch):
    from backend.core import policy_file
    monkeypatch.setattr(policy_file, "section", lambda name: {"hint_priority": {"left": "needs_you"}})
    assert cockpit_sources.hint_priority() is None


def test_the_source_says_an_unknown_name_and_keeps_the_rest(monkeypatch, caplog):
    from backend.core import policy_file
    monkeypatch.setattr(policy_file, "section", lambda name: {"hint_priority": {"right": ["bogus", "ops"]}})
    found = cockpit_sources.hint_priority()
    assert found.right == ("bogus", "ops") and found.left == ()
    assert "bogus" in caplog.text


@pytest.mark.parametrize("raw", [0, -1, True, "2", 1.5, None])
def test_a_min_ops_that_is_not_a_whole_number_of_at_least_one_is_not_read(monkeypatch, raw):
    from backend.core import policy_file
    monkeypatch.setattr(policy_file, "section", lambda name: {"agent_tree_min_ops": raw})
    assert cockpit_sources.agent_tree_min_ops() is None


def test_the_source_never_raises_when_the_file_cannot_be_read(monkeypatch):
    from backend.core import policy_file

    def broken(name):
        raise OSError("gone")
    monkeypatch.setattr(policy_file, "section", broken)
    assert cockpit_sources.hint_priority() is None and cockpit_sources.agent_tree_min_ops() is None


def test_a_raw_phase_name_reads_as_its_verb():
    node = ExecutionNode("w-9", say="look around", phase="CONTEXT_EXPANSION", started_at=165.0)
    vm = _vm(ops=TREE_OPS[:1], workers={"o-82": (node, ExecutionNode("w-10"))}, agent_cursor="o-82")
    assert plain(agent_lines(vm, 90, NOW)[2]).rstrip().endswith("reading the code · 5s")


def test_a_finished_op_leaves_the_tree():
    done = dataclasses.replace(TREE_OPS[1], state="completed")
    assert [n.ref for n in _vm(ops=(TREE_OPS[0], done), workers=WORKERS).execution_tree] == ["o-82"]



# -- the tab's title (spec §14 row 18, §15 feature 3) --------------------------------------------------------


@pytest.mark.parametrize("root, ops, needs, want", [
    ("/work/jarvis", (), 0, "O+V · jarvis"),
    ("", (), 0, "O+V"),
    ("/work/jarvis/", LIVE[:1], 0, "O+V · jarvis · 1 job"),
    ("/work/jarvis", LIVE, 0, "O+V · jarvis · 2 jobs"),
    ("/work/jarvis", LIVE[:1], 1, "● O+V · jarvis · 1 job · 1 needs you"),
    ("/work/jarvis", (), 3, "● O+V · jarvis · 3 needs you"),
    ("C:\\work\\jarvis\\", (), 0, "O+V · jarvis"),                # the daemon's path, read on another system
])
def test_the_tab_says_who_where_and_what_waits(root, ops, needs, want):
    vm = dataclasses.replace(_vm(ops=ops, hints={"needs_you": needs}), repo_root=root)
    assert tab_title(vm) == want

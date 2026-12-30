"""Spoken-turn blocks in the cockpit (cockpit spec §18.1, slice 4b part 2).

A turn is folded from the events the kernel and the senses really publish
(``turn_spine``: ``turn.opened`` / ``turn.act`` / ``turn.settled``;
``sense_turns``: one ``sense.turn`` per sense, ``refs: [v-N]``), drawn as one
block, live until it is whole and then in the transcript exactly once.

Pure functions on hand-built event dicts; the expected lines are written by
hand from the grid (text at column 2, results at column 5, a sense's words at
column 5 + the name column). Structure only: no fixture here carries words a
person spoke, because the spine never does.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
from types import SimpleNamespace

import pytest

from backend.core import policy_file, turn_trace
from backend.core.ouroboros.ui import cockpit_blocks as b
from backend.core.ouroboros.ui import cockpit_live, cockpit_mode, cockpit_screen, cockpit_sources
from backend.core.ouroboros.ui.cockpit_hints import hint_state
from backend.core.ouroboros.ui.cockpit_render import (
    BLOCK_GLYPH, RESULT_COL, TEXT_COL, cells, plain, render, render_live, render_transcript,
)
from backend.core.ouroboros.ui.cockpit_view_model import (
    Act, CockpitViewModel, SenseLine, Stage, TurnView, fold, from_wire, show_due, to_wire, turn_said, turns_due,
    with_status,
)

SENSES = ("hearing", "body", "sight", "promise", "hands")       # as senses.declared orders them
PAD = len("Hearing") + b.LABEL_GAP                               # the name column: 10 cells
WORDS_COL = RESULT_COL + PAD                                     # a sense's words: column 15
WIDTHS = (60, 80, 120, 200)
ACTS = [{"at_ms": 900.0, "action": "open_app", "ok": True, "continues": False, "app": "Calendar"},
        {"at_ms": 1900.0, "action": "check_calendar", "ok": True, "continues": False}]
STAGES = [{"name": "voice_gate", "start_ms": 0.0, "ms": 400.0, "status": "ok", "id": "a", "parent": None},
          {"name": "hands.op", "start_ms": 100.0, "ms": 600.0, "status": "ok", "id": "b", "parent": None},
          {"name": "screen.capture", "start_ms": 500.0, "ms": 300.0, "status": "ok", "id": "c", "parent": None},
          {"name": "vision.read", "start_ms": 800.0, "ms": 1900.0, "status": "ok", "id": "d", "parent": None},
          {"name": "intent_classify", "start_ms": 0.0, "ms": 50.0, "status": "ok", "id": "e", "parent": None}]
OWN = {"hearing": ("voice_gate",), "hands": ("hands.", "app."), "sight": ("screen.", "vision.")}
HEAD = "⏺ You spoke to JARVIS → open_app(Calendar), check_calendar"
WHOLE = [HEAD,
         "  ⎿  Hearing   checked your voice in 0.4s",
         "  ⎿  Sight     looked in 2.3s (usually 1.2s in Calendar)",
         "  ⎿  Hands     worked in 0.6s",
         "  ⎿  Body ok · Promise —"]


def _ev(seq, kind, ref="", say="said", who="JARVIS", **data):
    event = {"seq": seq, "at": 1000.0 + seq, "kind": kind, "who": who, "say": say}
    if ref:
        event["id"] = ref
    if data:
        event["data"] = data
    return event


def _opened(seq, ref="v-212", session="run-1"):
    return _ev(seq, "turn.opened", ref, "a spoken turn began", turn_id="cmd-1", utterance="utt-1", session=session)


def _act(seq, action, app="", ref="v-212", **more):
    data = dict({"at_ms": 100.0 * seq, "action": action, "ok": True, "continues": False}, **more)
    return _ev(seq, "turn.act", ref, f"{action} done", **dict(data, **({"app": app} if app else {})))


def _settled(seq, ref="v-212", acts=(), outcome="answered", **more):
    data = {"turn_id": "cmd-1", "utterance": "utt-1", "session": "run-1", "outcome": outcome,
            "milestones": {"first_sound": 1500.0, "done": 2000.0}, "unattributed": [], "late": [], "looks": [],
            "acts": list(acts), "stages": STAGES}
    return _ev(seq, "turn.settled", ref, f"turn {outcome} in 2.0s", **dict(data, **more))


def _sense(seq, sense, say="ok", state="ok", surprise=False, of=4, ref="v-212"):
    event = _ev(seq, "sense.turn", "", say, who=sense, sense=sense, state=state, surprise=surprise, of=of)
    return dict(event, refs=[ref])


def _turn(ref="v-212", start=1):
    """A whole turn as it is published: opened, two actions, settled, then each sense's line."""
    return [_opened(start, ref), _act(start + 1, "open_app", "Calendar", ref),
            _act(start + 2, "check_calendar", ref=ref), _settled(start + 3, ref, ACTS),
            _sense(start + 4, "hearing", "checked your voice in 0.4s", "said", ref=ref),
            _sense(start + 5, "body", ref=ref),
            _sense(start + 6, "sight", "looked in 2.3s (usually 1.2s in Calendar)", "said", True, ref=ref),
            _sense(start + 7, "hands", "worked in 0.6s", "said", ref=ref)]


def _vm(events=(), lost=0, **kw):
    return fold(CockpitViewModel(senses=kw.pop("senses", SENSES), **kw), events, lost)


def _texts(lines):
    return [plain(line) for line in lines]


def _transcript(vm, width=80):
    return _texts(render_transcript(vm, width))


# -- the view model: one turn, joined by its v-N ----------------------------------------------------------


def test_a_whole_turn_is_one_block_named_by_what_it_ran():
    vm = _vm(_turn())
    (entry,), (turn,) = vm.entries, vm.turns
    assert (entry.kind, entry.ref, entry.text, entry.seq) == ("turn", "v-212", HEAD[2:], 8)
    assert turn.state == "shown" and turn.acts == (Act("open_app", "Calendar"), Act("check_calendar"))
    assert [(line.sense, line.spoke, line.surprise) for line in turn.lines] == [
        ("hearing", True, False), ("body", False, False), ("sight", True, True), ("hands", True, False)]
    assert (turn.of, turn.settled_at, turn.outcome, turn.admitted, vm.appended) == (4, 1004.0, "answered", True, 1)


@pytest.mark.parametrize("seen,talking,live,blocks", [
    (3, True, 1, 0), (4, False, 1, 0), (7, False, 1, 0), (8, False, 0, 1)])
def test_a_turn_is_live_until_it_has_settled_and_every_line_is_there(seen, talking, live, blocks):
    vm = _vm(_turn()[:seen])
    assert (vm.talking, len(vm.live_turns), len(vm.entries)) == (talking, live, blocks)


def test_the_block_reaches_the_transcript_once_and_is_never_changed_after():
    vm = _vm(_turn())
    late = [_sense(9, "promise", "kept in 0.1s", "said", of=5), _settled(10, acts=[], outcome="cancelled"),
            _act(11, "quit_app", "Calendar"), _opened(12)]
    after = fold(vm, late)
    assert after.entries == vm.entries and after.turns == vm.turns and after.appended == 1


def test_a_turn_that_ran_nothing_says_only_that_you_spoke():
    vm = _vm([_opened(1), _settled(2), _sense(3, "hearing", "checked your voice in 0.4s", "said", of=1)])
    assert vm.entries[0].text == "You spoke to JARVIS"


def test_each_capability_is_named_once_and_only_an_app_goes_in_the_brackets():
    events = [_opened(1), _act(2, "type_text"), _act(3, "type_text"), _act(4, "open_app", "Notes"),
              _act(5, "open_app", "Safari"), _act(6, "open_file", window="WINDOW-MARK", path="FILE-MARK")]
    vm = _vm(events)
    assert turn_said(vm.turns[0]) == "You spoke to JARVIS → type_text, open_app(Notes), open_app(Safari), open_file"
    assert "WINDOW-MARK" not in json.dumps(to_wire(vm)) and "FILE-MARK" not in json.dumps(to_wire(vm))


def test_the_settling_says_what_the_turn_ran_whole():
    """Its list wins over the actions seen one by one: some may have run
    before this cockpit read the spine."""
    vm = _vm([_opened(1), _act(2, "check_calendar"), _settled(3, acts=ACTS)])
    assert vm.turns[0].acts == (Act("open_app", "Calendar"), Act("check_calendar"))
    bare = dict(_ev(3, "turn.settled", "v-212", "turn answered in 2.0s"))             # too big: kept without data
    assert _vm([_opened(1), _act(2, "check_calendar"), bare]).turns[0].acts == (Act("check_calendar"),)


def test_a_sense_says_its_line_once_and_a_line_settles_a_turn_still_open():
    events = [_opened(1), _sense(2, "hearing", "checked your voice in 0.4s", "said", of=2),
              _sense(3, "hearing", "checked your voice in 9.9s", "said", of=2)]
    vm = _vm(events)
    (turn,) = vm.turns
    assert (turn.state, turn.settled_at, len(turn.lines), vm.talking) == ("settled", 1002.0, 1, False)


def test_a_milestone_or_a_look_of_a_turn_changes_no_block():
    more = [_ev(2, "turn.milestone", "v-212", "first_sound at 1.5s", name="first_sound", at_ms=1500.0),
            _ev(3, "turn.look", "v-9", "looked at the screen for vision: read, answered", caller="vision", ok=True)]
    vm = _vm([_opened(1)] + more)
    assert vm.turns == _vm([_opened(1)]).turns and vm.entries == ()


def test_a_sense_line_that_names_no_turn_is_ignored():
    stray = {k: v for k, v in _sense(2, "hearing").items() if k != "refs"}
    vm = _vm([_opened(1), stray, dict(_sense(3, "hearing"), refs="v-212")])
    assert vm.turns[0].lines == () and vm.entries == () and vm.talking


def test_the_model_keeps_structure_only():
    assert {f.name for f in dataclasses.fields(TurnView)} == {
        "ref", "state", "session", "settled_at", "acts", "outcome", "admitted", "cut_at_ms", "continues", "lines",
        "of", "stages", "seq"}
    assert {f.name for f in dataclasses.fields(Act)} == {"action", "app"}
    wire = json.dumps(to_wire(_vm(_turn())))
    assert "utt-1" not in wire and "cmd-1" not in wire                    # not even the ids of the words


def test_turns_are_bounded_like_ops_and_a_live_one_is_kept_past_the_bound():
    events = [e for n in range(4) for e in _turn(f"v-{n + 1}", 1 + 10 * n)] + [_opened(50, "v-9")]
    vm = _vm(events, max_entries=2)
    assert [turn.ref for turn in vm.turns] == ["v-4", "v-9"] and [e.ref for e in vm.entries] == ["v-3", "v-4"]
    assert _transcript(vm) == [HEAD, ""] + WHOLE                           # v-3 is no longer kept: its first line


# -- attached mid-turn, lost events, a kernel that restarted ------------------------------------------------


def test_an_action_of_a_turn_never_seen_opens_nothing():
    vm = _vm([_act(5, "open_app", "Calendar")])
    assert vm.turns == () and vm.entries == () and not vm.talking


def test_a_turn_first_seen_as_it_settles_is_shown_from_its_settling():
    vm = _vm([_act(5, "open_app", "Calendar")] + _turn(start=3)[3:])
    assert [e.kind for e in vm.entries] == ["turn"] and _transcript(vm) == WHOLE


def test_sense_lines_of_a_turn_never_seen_are_one_turn_not_shown():
    vm = _vm([_sense(1, "hearing", "checked your voice in 0.4s", "said", ref="v-7"), _sense(2, "body", ref="v-7")])
    assert [e.text for e in vm.entries] == ["1 turn not shown"] and vm.turns[0].state == "missed"
    assert _transcript(vm) == ["⏺ 1 turn not shown"] and vm.live_turns == ()
    again = fold(vm, [_sense(3, "hearing", ref="v-8"), _sense(4, "sight", ref="v-7")])
    assert [e.text for e in again.entries] == ["1 turn not shown"] * 2


def test_lost_events_close_the_turns_left_open_as_not_shown_never_a_silent_gap():
    vm = _vm([_opened(1, "v-1"), _opened(2, "v-2")])
    after = fold(vm, [_opened(9, "v-3")], lost=6)
    assert [e.text for e in after.entries] == ["2 turns not shown"] and after.lost == 6
    assert [(t.ref, t.state) for t in after.turns] == [("v-1", "missed"), ("v-2", "missed"), ("v-3", "open")]
    later = fold(after, _turn("v-1", start=10)[3:])
    assert [e.kind for e in later.entries] == ["event"]                   # said not shown: it stays not shown


def test_one_turn_lost_is_said_in_the_singular():
    assert _vm([_opened(1)]).talking is True
    after = fold(_vm([_opened(1)]), [], lost=1)
    assert [e.text for e in after.entries] == ["1 turn not shown"] and after.talking is False


def test_lost_events_leave_a_settled_turn_and_one_that_settles_after_them():
    settled = fold(_vm(_turn()[:4]), [], lost=2)
    assert settled.entries == () and settled.turns[0].state == "settled"
    caught = fold(_vm(_turn()[:3]), _turn()[3:], lost=3)
    assert [e.kind for e in caught.entries] == ["turn"]


def test_a_turn_the_kernel_left_open_when_it_restarted_closes_as_unfinished():
    vm = _vm([_opened(1, "v-1"), _act(2, "open_app", "Calendar", "v-1"), _opened(3, "v-2", session="run-2")])
    assert [(e.kind, e.ref) for e in vm.entries] == [("turn", "v-1")] and vm.talking is True
    assert _transcript(vm) == ["⏺ You spoke to JARVIS → open_app(Calendar)",
                               "  ⎿  Hearing — · Body — · Sight — · Promise — · Hands —",
                               "  ↳  unfinished"]


def test_a_second_turn_of_the_same_run_closes_nothing():
    vm = _vm([_opened(1, "v-1"), _opened(2, "v-2")])
    assert vm.entries == () and len(vm.live_turns) == 2


# -- lines that never come: the clock, passed in -----------------------------------------------------------


def test_a_settled_turn_waits_for_its_lines_then_is_shown_as_it_stands():
    vm = _vm(_turn()[:5])                                                  # settled at 1004.0, 1 line of 4
    assert turns_due(vm, 1005.0, 5.0) == 4.0 and show_due(vm, 1008.5, 5.0) is vm
    done = show_due(vm, 1009.0, 5.0)
    assert [e.kind for e in done.entries] == ["turn"] and done.appended == 1 and turns_due(done, 1009.0, 5.0) is None
    assert _transcript(done) == [HEAD, "  ⎿  Hearing   checked your voice in 0.4s",
                                 "  ⎿  Body — · Sight — · Promise — · Hands —"]
    late = fold(done, [_sense(9, "hands", "worked in 0.6s", "said")])
    assert late.entries == done.entries and late.turns == done.turns


def test_the_clock_never_closes_a_turn_still_open_and_idle_arms_no_timer():
    vm = _vm([_opened(1)])
    assert turns_due(vm, 1e9, 5.0) is None and show_due(vm, 1e9, 5.0) is vm
    assert turns_due(CockpitViewModel(), 0.0, 5.0) is None


def test_a_settling_with_no_time_is_shown_at_once():
    settled = {k: v for k, v in _settled(2, acts=ACTS).items() if k != "at"}
    vm = _vm([_opened(1), settled])
    assert turns_due(vm, 50.0, 5.0) == 0.0 and [e.kind for e in show_due(vm, 50.0, 5.0).entries] == ["turn"]


# -- the wire ----------------------------------------------------------------------------------------------


def test_turns_travel_whole_and_come_back_as_their_types():
    events = _turn() + [_opened(20, "v-300"), _act(21, "open_app", "Notes", "v-300"), _sense(22, "hearing", ref="v-9")]
    vm = fold(CockpitViewModel(senses=SENSES, sense_stages=OWN), events)
    back = from_wire(json.loads(json.dumps(to_wire(vm))))
    assert back == vm and [turn.state for turn in back.turns] == ["shown", "open", "missed"]
    turn = back.turns[0]
    assert isinstance(turn, TurnView) and isinstance(turn.acts[0], Act) and isinstance(turn.lines[0], SenseLine)
    assert isinstance(turn.stages[0], Stage) and back.senses == SENSES and back.sense_stages == OWN


def test_a_patch_carries_the_turns_block_to_a_reader_once():
    before = _vm(_turn()[:7])
    after = fold(before, _turn()[7:])
    patch = to_wire(after, since=before.appended)
    assert [e["kind"] for e in patch["entries"]] == ["turn"] and from_wire(patch, before) == after


# -- the block (the grid, by hand at 80 columns) -----------------------------------------------------------


def test_a_whole_turn_at_80_columns():
    assert _transcript(_vm(_turn())) == WHOLE


def test_usually_is_set_apart_only_when_the_event_says_the_turn_is_a_surprise():
    said = "looked in 2.3s (usually 1.2s in Calendar)"
    (odd,) = b.sense_line(SenseLine("sight", True, said, True), 80, PAD)
    assert odd == (("rail", "  ⎿  "), ("who", "Sight"), ("text", "     looked in 2.3s"),
                   ("turn.usual", " (usually 1.2s in Calendar)"))
    (plainly,) = b.sense_line(SenseLine("sight", True, said, False), 80, PAD)
    assert plain(plainly) == plain(odd) and "turn.usual" not in {style for style, _ in plainly}


def test_quiet_senses_are_folded_into_one_dim_line_in_declared_order():
    quiet = [_sense(3 + n, sense) for n, sense in enumerate(("hearing", "body", "sight", "hands"))]
    lines = render_transcript(_vm([_opened(1), _settled(2)] + quiet), 80)
    folded = "Hearing ok · Body ok · Sight ok · Promise — · Hands ok"
    assert _texts(lines) == ["⏺ You spoke to JARVIS", "  ⎿  " + folded]
    assert lines[1] == (("rail", "  ⎿  "), ("muted", folded))


def test_a_speaker_not_let_through_is_not_you_and_gets_the_senses_lines_only():
    events = [_opened(1), _settled(2, outcome=turn_trace.speaker_not_admitted("ask_again")),
              _sense(3, "hearing", "checked your voice in 0.3s", "said"), _sense(4, "body"), _sense(5, "sight"),
              _sense(6, "hands")]
    lines = render_transcript(_vm(events), 80)
    assert _texts(lines) == ["⏺ Someone spoke; not your voice. Words not kept.",
                             "  ⎿  Hearing   checked your voice in 0.3s"]
    assert lines[0][0] == ("glyph.dim", "⏺ ")


def test_a_turn_cut_in_on_says_when_and_the_turn_that_goes_on_names_it():
    cut = {"kind": "barge_in", "at_ms": 3100.0}
    events = [_opened(1), _settled(2, outcome="interrupted", interrupted=cut),
              _sense(3, "hearing", "checked your voice in 0.4s", "said", of=1),
              _opened(4, "v-213"), _settled(5, "v-213", continues="v-212"),
              _sense(6, "hearing", "checked your voice in 0.2s", "said", of=1, ref="v-213")]
    rows = _transcript(_vm(events))
    assert rows[3:5] == ["  ↳  you cut in at 3.1s · v-212", ""] and rows[-1] == "  ↳  continues v-212"


def test_ctrl_o_draws_each_senses_own_stages_under_its_line():
    vm = with_status(fold(CockpitViewModel(senses=SENSES, sense_stages=OWN), _turn()), expanded=True)
    assert vm.turns[0].stages == (Stage("hearing", "voice_gate", 400.0), Stage("hands", "hands.op", 600.0),
                                  Stage("sight", "screen.capture", 300.0), Stage("sight", "vision.read", 1900.0))
    gap = " " * WORDS_COL
    assert _transcript(vm) == [WHOLE[0], WHOLE[1], gap + "└ voice_gate  0.4s",
                               WHOLE[2], gap + "├ screen.capture  0.3s", gap + "└ vision.read     1.9s",
                               WHOLE[3], gap + "└ hands.op  0.6s", WHOLE[4]]


def test_a_sixth_sense_needs_no_cockpit_code():
    events = _turn()[:4] + [_sense(5, "nose", "smelled smoke in 0.2s", "said", of=2), _sense(6, "hands", of=2)]
    rows = _transcript(_vm(events, senses=SENSES + ("nose",)))
    assert rows[1:] == ["  ⎿  Nose      smelled smoke in 0.2s",
                        "  ⎿  Hearing — · Body — · Sight — · Promise — · Hands ok"]


# -- the grid at every width --------------------------------------------------------------------------------


def _wordy(extra=()):
    """A turn whose every part is long enough to wrap at 60 columns."""
    acts = [{"action": f"capability_number_{n}", "ok": True, "app": "Calendar"} for n in range(6)]
    of = 3 + len(extra)                                                    # hearing, sight, hands and the extra
    lines = [_sense(3, "hearing", "checked your voice in 0.4s " + "and then again " * 6, "said", of=of),
             _sense(4, "sight", "looked in 2.3s " + "slowly " * 9 + "(usually 1.2s in Calendar)", "said", True, of)]
    quiet = [_sense(5 + n, sense, of=of) for n, sense in enumerate(("hands",) + tuple(extra))]
    cut = {"kind": "barge_in", "at_ms": 3100.0}
    return [_opened(1), _settled(2, acts=acts, interrupted=cut, continues="v-200")] + lines + quiet


@pytest.mark.parametrize("width", WIDTHS + (20, 26, 27, 40))
def test_no_line_of_a_turn_block_is_wider_than_the_terminal(width):
    vm = with_status(fold(CockpitViewModel(senses=SENSES, sense_stages=OWN), _wordy() + _turn("v-300", 20)),
                     expanded=True)
    assert len(vm.entries) == 2 and all(cells(row) <= width for row in _transcript(vm, width))


@pytest.mark.parametrize("width", WIDTHS)
def test_every_line_of_a_turn_block_holds_to_the_grid(width):
    for row in _transcript(_vm(_wordy()), width):
        if row.startswith(BLOCK_GLYPH):
            assert row[1] == " " and row[2] != " "
        elif row.startswith(("  ⎿  ", "  ↳  ")):
            assert row[RESULT_COL] != " "
        else:
            assert len(row) - len(row.lstrip(" ")) in (TEXT_COL, RESULT_COL, WORDS_COL), row


@pytest.mark.parametrize("width", WIDTHS)
def test_the_name_column_is_aligned_and_words_wrap_under_their_first_character(width):
    turn = _vm(_wordy()).turns[0]
    for line in (line for line in turn.lines if line.spoke):
        first, *rest = _texts(b.sense_line(line, width, PAD))
        assert first[RESULT_COL:WORDS_COL].rstrip() == line.sense.capitalize()
        assert first[WORDS_COL - 1] == " " and first[WORDS_COL] != " "
        assert all(row.startswith(" " * WORDS_COL) and row[WORDS_COL] != " " for row in rest)
    assert len(b.sense_line(turn.lines[0], 60, PAD)) > 1                   # it did wrap


@pytest.mark.parametrize("width", WIDTHS)
def test_the_folded_line_is_one_line_or_wraps_at_column_5_between_senses(width):
    extra = tuple(f"sense{n}" for n in range(8))
    vm = _vm(_wordy(extra), senses=SENSES + extra)
    rows = _texts(b.quiet_line(vm.turns[0], vm, width))
    assert rows[0].startswith("  ⎿  ") and all(row.startswith(" " * RESULT_COL) for row in rows[1:])
    fields = [field for row in rows for field in row[RESULT_COL:].split(" · ")]
    assert fields == ["Body —", "Promise —", "Hands ok"] + [f"Sense{n} ok" for n in range(8)]
    assert (len(rows) == 1) == (width >= 130) and all(cells(row) <= width for row in rows)   # 130 cells whole


# -- when it is shown: the live region, then the transcript -------------------------------------------------


def _op(seq, ref="o-1"):
    return _ev(seq, "op.started", ref, "fix the stall", who="Body", op_id="op-1")


def test_an_open_turn_is_a_live_block_and_its_lines_join_it_as_they_come():
    assert _texts(render_live(_vm(_turn()[:2]), 80))[:2] == ["⏺ You spoke to JARVIS → open_app(Calendar)", ""]
    assert _texts(render_live(_vm(_turn()[:5]), 80))[:3] == [HEAD, "  ⎿  Hearing   checked your voice in 0.4s", ""]
    whole = _texts(render_live(_vm(_turn()), 80))
    assert not any(row.startswith(BLOCK_GLYPH) for row in whole)           # it left the live region


def test_a_turn_while_ops_run_is_ordered_by_spine_number_and_never_splits_a_task():
    task = ["⏺ Task(o-1 · fix the stall)", "  ⎿  Starting…", ""]
    said = ["⏺ You spoke to JARVIS", ""]
    assert _texts(render_live(_vm([_op(1), _opened(2)]), 80))[:5] == task + said
    assert _texts(render_live(_vm([_opened(1), _op(2)]), 80))[:5] == said + task


def test_a_turn_that_ends_while_an_op_runs_is_its_own_block_between_the_ops():
    vm = _vm([_op(1)] + _turn(start=2) + [_ev(20, "op.completed", "o-1", "completed", who="O+V")])
    assert [e.kind for e in vm.entries] == ["event", "turn", "op_end"]
    rows = _transcript(vm)
    at = rows.index(HEAD)
    assert rows[at - 1] == "" and rows[at:at + 6] == WHOLE + [""] and rows[at + 6].startswith("⏺ Task(o-1")


def test_a_crowded_live_region_shows_a_turns_first_line_alone():
    (turn,) = _vm(_turn()[:5]).turns
    assert _texts(b.turn_block(turn, _vm(), 80, compact=True)) == [HEAD]


def test_the_screen_prints_a_whole_turn_once_and_never_again():
    printed = []
    screen = cockpit_screen.Screen(printed.append, lambda: 80)
    vm = _vm(_turn()[:7])
    screen.show(vm)
    assert printed == []
    done = fold(vm, _turn()[7:])
    screen.show(done)
    first = list(printed)
    screen.show(fold(done, [_sense(9, "promise", "kept in 0.1s", "said")]))
    assert len(first) == len(WHOLE) and "You spoke to JARVIS" in first[0] and printed == first


def test_every_style_of_a_turn_block_has_a_theme_token():
    stranger = _settled(41, "v-400", outcome=turn_trace.speaker_not_admitted("drop"))
    events = _wordy() + _turn("v-300", 20) + [_opened(40, "v-400"), stranger]
    vm = with_status(fold(CockpitViewModel(senses=SENSES, sense_stages=OWN), events), expanded=True)
    styles = {style for line in render(vm, 80) for style, _ in line}
    assert {"turn.usual", "who", "rail", "muted", "glyph.dim"} <= styles <= set(cockpit_screen.STYLE_TOKENS)


# -- wired live: the hint line, the declared senses, the clock ------------------------------------------------


class _Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    """Each test says its own policy problems, and reads no trust ladder."""
    monkeypatch.setattr(cockpit_sources, "current_mode", lambda: None)
    monkeypatch.setattr(cockpit_sources, "resting_mode", lambda: None)
    cockpit_mode.reset_for_tests()
    yield
    cockpit_mode.reset_for_tests()


def _live(wall, **changes):
    found = dataclasses.replace(cockpit_mode.policy(), turn_commit_s=5.0, **changes)
    return cockpit_live.CockpitLive("shadow", found, clock=lambda: 100.0, wall=wall, roster=lambda: [])


def _batch(events):
    return SimpleNamespace(events=tuple(events), lost=0)


def test_the_policy_says_how_long_a_turn_waits_for_its_lines():
    assert cockpit_mode.policy().turn_commit_s > 0


@pytest.mark.parametrize("bad", [0, -1, True, "5", None])
def test_a_wait_that_does_not_hold_makes_the_cockpit_legacy(bad):
    section = dict(policy_file.section("cockpit"), turn_commit_s=bad)
    if bad is None:
        del section["turn_commit_s"]
    assert cockpit_mode.parse(section) is None


def test_talking_is_on_while_a_turn_is_open_and_off_once_it_settles():
    live = _live(_Clock(1001.0))
    live.refresh()
    assert live.vm.hints.talking is False
    live.on_batch(_batch([_opened(1)]))
    live.refresh()
    assert live.vm.hints.talking is True and hint_state(live.vm)[0::2] == ("jarvis_listening", "hearing_live")
    live.on_batch(_batch([_settled(2)]))
    live.refresh()
    assert live.vm.hints.talking is False and hint_state(live.vm)[0] == "idle"


def test_the_refresh_carries_the_declared_senses_and_their_stages():
    live = _live(_Clock(1001.0))
    live.refresh()
    assert live.vm.senses == live.policy.motion.senses and len(live.vm.senses) >= 1
    assert live.vm.sense_stages == cockpit_sources.sense_stages() and live.vm.sense_stages
    assert set(live.vm.sense_stages) <= set(live.vm.senses)                # no sense the registry does not declare


def test_a_turn_whose_lines_did_not_come_is_shown_when_its_wait_is_over():
    wall = _Clock(1004.0)
    live = _live(wall)
    live.on_batch(_batch(_turn()[:5]))
    live.refresh()
    assert live.turn_due() == pytest.approx(5.0) and live.vm.entries == ()
    wall.now = 1009.0
    assert live.refresh() is True and [e.kind for e in live.vm.entries] == ["turn"]
    assert live.turn_due() is None and live.waiting


def test_the_loop_wakes_to_show_a_turn_whose_lines_did_not_come():
    wall = _Clock(1004.0)
    live = _live(wall, poll_min_s=4.0, poll_max_s=8.0)
    live.on_batch(_batch(_turn()[:4]))

    async def sleep(seconds):
        wall.now += seconds
        if wall.now >= 1009.0:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(cockpit_live._pace(live, sleep))
    assert wall.now == pytest.approx(1009.0)                               # not at the next poll, 1016

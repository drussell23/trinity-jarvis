"""The view-model cockpit, wired live (operator lock 2026-12-08: Option 1).

``cockpit.mode: legacy | shadow | v2`` (``ov --cockpit=<mode>`` wins for one
run) decides whether the daemon builds the model (``cockpit_live``), and
whether the operator sees it (``cockpit_screen``, ``view`` frames on the
attach bridge). Pinned here against the real modules with harmless fakes: no
terminal is driven, no cursor moves, nothing outside a temporary directory is
written.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.core.ouroboros.ui import cockpit_live, cockpit_mode, cockpit_screen, cockpit_snake
from backend.core.ouroboros.ui import cockpit_view_model as vmm
from backend.core.ouroboros.ui.cockpit_render import render
from backend.core.ouroboros.ui.cockpit_view_model import (
    CockpitViewModel, Entry, Spend, echo, fold, from_wire, to_wire, with_status,
)

GOLDEN = Path(__file__).parent / "golden" / "cockpit_session.jsonl"


def _section(**changes):
    raw = {"mode": "shadow", "max_hz": 10, "turn_commit_s": 5, "status_poll_min_s": 0.5, "status_poll_max_s": 8,
           "snapshot_entries": 200, "shadow_width": 120, "parity_spend_usd": 0.005,
           "max_live_region_ratio": 0.5, "motion": _motion(), "away": {"min_s": 120, "hint_s": 300}}
    raw.update(changes)
    return {k: v for k, v in raw.items() if v is not None}


def _motion(**changes):
    raw = {"reduced_motion": False, "sense_lit_s": 3,
           "full_load_ops": 2, "snake_max_hz": 12, "snake_min_cells_s": 4, "snake_max_cells_s": 12}
    raw.update(changes)
    return {k: v for k, v in raw.items() if v is not None}


def _policy(**changes):
    found = cockpit_mode.parse(_section(**changes))
    assert found is not None
    return found


def _ev(seq, kind, ref="", who="O+V", say="said", **data):
    event = {"seq": seq, "kind": kind, "who": who, "say": say, "at": 1000.0 + seq}
    if ref:
        event["id"] = ref
    if data:
        event["data"] = data
    return event


#: What ``ov``'s screens would have written as the tab's title in this test.
TITLES: list = []


class _ExitHooks:
    """Stands in for ``atexit`` in ``ov``: what would run when it exits."""

    def __init__(self) -> None:
        self.hooks: list = []

    def register(self, fn) -> None:
        self.hooks.append(fn)

    def unregister(self, fn) -> None:
        self.hooks = [hook for hook in self.hooks if hook is not fn]


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    from backend.core.ouroboros.battle_test import repl_input_polish
    from backend.core.ouroboros.cli import ov
    cockpit_mode.reset_for_tests()
    monkeypatch.delenv(cockpit_mode.ENV, raising=False)
    # No test names the real terminal's tab, or leaves an exit hook behind.
    del TITLES[:]
    monkeypatch.setattr(repl_input_polish, "set_terminal_title", TITLES.append)
    monkeypatch.setattr(ov, "atexit", _ExitHooks())
    yield
    cockpit_mode.reset_for_tests()


@pytest.fixture()
def warned(monkeypatch):
    said = []
    for module in (cockpit_mode, cockpit_live):
        monkeypatch.setattr(module.logger, "warning", lambda msg, *a, **k: said.append(msg % a if a else msg))
    return said


# -- the switch ------------------------------------------------------------------------------------------


def test_the_real_policy_holds_and_shows_the_new_cockpit():
    found = cockpit_mode.policy()
    assert found is not None and found.mode == cockpit_mode.V2
    assert found.max_hz > 0 and found.poll_min_s <= found.poll_max_s
    assert 0 < found.max_live_ratio <= 1


@pytest.mark.parametrize("changes", [
    {"mode": "fancy"}, {"mode": None}, {"max_hz": 0}, {"max_hz": True}, {"max_hz": "10"},
    {"status_poll_min_s": 9}, {"status_poll_min_s": -1}, {"snapshot_entries": 2.5},
    {"snapshot_entries": 0}, {"shadow_width": 0}, {"parity_spend_usd": -0.01}, {"parity_spend_usd": False},
    {"shadow_width": None}, {"max_live_region_ratio": 0}, {"max_live_region_ratio": 1.01},
    {"max_live_region_ratio": True}, {"max_live_region_ratio": None},
])
def test_a_cockpit_section_that_does_not_hold_is_refused_and_said_once(changes, warned):
    assert cockpit_mode.parse(_section(**changes)) is None
    assert cockpit_mode.parse(_section(**changes)) is None
    assert len(warned) == 1 and "legacy" in warned[0]


def test_a_section_that_is_not_a_mapping_is_refused():
    assert cockpit_mode.parse(None) is None and cockpit_mode.parse(["mode"]) is None


def test_the_mode_is_read_whatever_its_case_and_a_zero_tolerance_is_allowed():
    found = cockpit_mode.parse(_section(mode=" V2 ", parity_spend_usd=0))
    assert found.mode == cockpit_mode.V2 and found.spend_tolerance_usd == 0.0
    assert isinstance(found.snapshot_entries, int) and isinstance(found.max_hz, float)


def test_the_run_wins_over_the_policy():
    assert cockpit_mode.resolve({cockpit_mode.ENV: "v2"}, _policy()) == ("v2", _policy())
    assert cockpit_mode.resolve({cockpit_mode.ENV: " Legacy "}, _policy())[0] == "legacy"
    assert cockpit_mode.resolve({}, _policy(mode="v2"))[0] == "v2"


def test_a_run_value_that_is_not_a_mode_is_ignored_and_said(warned):
    assert cockpit_mode.resolve({cockpit_mode.ENV: "bogus"}, _policy())[0] == "shadow"
    assert cockpit_mode.resolve({cockpit_mode.ENV: "bogus"}, _policy())[0] == "shadow"
    assert len(warned) == 1 and "bogus" in warned[0]


def test_without_a_policy_the_cockpit_is_legacy_whatever_the_run_asked(monkeypatch):
    monkeypatch.setattr(cockpit_mode, "policy", lambda: None)
    assert cockpit_mode.resolve({cockpit_mode.ENV: "v2"}) == ("legacy", None)


def test_an_unreadable_policy_file_is_legacy_and_said(monkeypatch, warned):
    from backend.core import policy_file

    def broken(name):
        raise OSError("gone")
    monkeypatch.setattr(policy_file, "section", broken)
    assert cockpit_mode.policy() is None and cockpit_mode.policy() is None
    assert len(warned) == 1


@pytest.mark.parametrize("tokens, mode, rest", [
    (["--cockpit=v2", "attach"], "v2", ["attach"]),
    (["run", "--cockpit", "shadow", "-v"], "shadow", ["run", "-v"]),
    (["--cockpit=LEGACY"], "legacy", []),
    (["attach", "--reconnect"], None, ["attach", "--reconnect"]),
])
def test_the_flag_is_taken_out_and_the_rest_kept_in_order(tokens, mode, rest):
    assert cockpit_mode.take_flag(tokens) == (mode, rest, "")


@pytest.mark.parametrize("tokens", [["--cockpit=fancy"], ["--cockpit"], ["--cockpit", ""]])
def test_a_flag_without_a_mode_is_an_error(tokens):
    mode, _rest, error = cockpit_mode.take_flag(tokens)
    assert mode is None and "--cockpit takes one of legacy, shadow, v2" in error


def test_ov_makes_the_flag_the_runs_choice_and_refuses_a_bad_one(monkeypatch, capsys):
    from backend.core.ouroboros.cli import ov
    assert ov._cockpit_flag(["--cockpit=v2", "attach"]) == ["attach"]
    assert os.environ[cockpit_mode.ENV] == "v2"
    with pytest.raises(SystemExit) as refused:
        ov._cockpit_flag(["--cockpit=nope"])
    assert refused.value.code == 64 and "--cockpit" in capsys.readouterr().err


def test_ov_main_strips_the_flag_before_routing(monkeypatch):
    from backend.core.ouroboros.cli import ov
    seen = []
    monkeypatch.setattr(ov, "resolve", lambda tokens: seen.append(list(tokens)) or ov.Invocation("version"))
    monkeypatch.setattr(ov, "apply_arming", lambda inv: None)
    assert ov.main(["--cockpit=shadow", "--version"]) == 0
    assert seen == [["--version"]] and os.environ[cockpit_mode.ENV] == "shadow"


# -- the wire --------------------------------------------------------------------------------------------


def _session():
    events = [json.loads(line) for line in GOLDEN.read_text().splitlines() if line]
    vm = fold(CockpitViewModel(repo_root="/repo/jarvis", home="/home/example"), events)
    return with_status(echo(vm, "why did o-83 fail?"), mode="explore", resting_mode="safe_auto", backlog=4,
                       spend=Spend(total_usd=0.25, by_op={"op-1": 0.25}))


def test_every_added_entry_is_counted_even_past_the_bound():
    vm = CockpitViewModel(max_entries=2)
    vm = fold(vm, [_ev(1, "op.started", "o-1"), _ev(2, "op.completed", "o-1"), _ev(3, "finding.opened", "f-1")])
    vm = echo(vm, "hi")
    assert vm.appended == 3 and len(vm.entries) == 2
    assert fold(vm, [_ev(4, "op.phase", "o-2")]).appended == 3         # a phase opens no block
    assert echo(vm, "   ").appended == 3


def test_a_snapshot_round_trips_and_is_json():
    vm = _session()
    wire = json.loads(json.dumps(to_wire(vm)))
    assert wire["snapshot"] is True and from_wire(wire) == vm


def test_a_snapshot_carries_at_most_the_limit():
    vm = _session()
    wire = to_wire(vm, limit=2)
    assert [e["text"] for e in wire["entries"]] == [e.text for e in vm.entries[-2:]]
    assert from_wire(wire).entries == vm.entries[-2:]
    assert to_wire(vm, limit=0)["entries"] == []


def test_a_patch_carries_only_what_was_added_and_applies_to_what_came_before():
    before = _session()
    after = fold(before, [_ev(99, "finding.opened", "f-9", say="new")])
    patch = to_wire(after, since=before.appended)
    assert patch["snapshot"] is False and [e["text"] for e in patch["entries"]] == ["new"]
    assert from_wire(patch, before) == after
    assert to_wire(after, since=after.appended)["entries"] == []


def test_a_patch_that_does_not_follow_is_refused():
    base = CockpitViewModel()
    one = echo(base, "a")
    three = echo(echo(one, "b"), "c")
    gap = to_wire(three, since=2)                                       # only "c"; the reader has just "a"
    assert from_wire(gap, one) is None
    assert from_wire(to_wire(three, since=0), None) is None              # no model to patch


def test_a_patch_the_reader_partly_has_adds_nothing_twice():
    two = echo(echo(CockpitViewModel(), "a"), "b")
    three = echo(two, "c")
    patch = to_wire(three, since=1)                                       # "b", "c"; the reader has "a", "b"
    assert [e.text for e in from_wire(patch, two).entries] == ["a", "b", "c"]
    stale = to_wire(two, since=1)                                         # older than what it has
    assert [e.text for e in from_wire(stale, three).entries] == ["a", "b", "c"]


def test_an_unknown_field_from_a_newer_daemon_is_ignored():
    wire = to_wire(_session())
    wire["future"] = 1
    wire["entries"][0]["colour"] = "x"
    wire["ops"][0]["eta"] = 3
    assert from_wire(wire) == _session()


@pytest.mark.parametrize("bad", [None, [], {"v": 2}, {"v": 1, "snapshot": True, "entries": [{"who": "x"}]},
                                 {"v": 1, "snapshot": False, "entries": []}, "x"])
def test_what_is_not_a_model_is_none(bad):
    assert from_wire(bad, None) is None


# -- the daemon's model ----------------------------------------------------------------------------------


class _Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def _live(mode="shadow", legacy=None, **kw):
    clock = _Clock()
    published, shown = [], []
    live = cockpit_live.CockpitLive(mode, _policy(**kw), publish=published.append, local=shown.append,
                                    legacy=legacy, clock=clock)
    return live, clock, published, shown


def _batch(events=(), lost=0):
    return SimpleNamespace(events=tuple(events), lost=lost)


def test_an_idle_cockpit_draws_nothing():
    live, clock, _, _ = _live()
    assert live.tick() is True
    for _ in range(5):
        clock.now += 10
        assert live.tick() is False
    assert live.health()["frames"] == 1


def test_frames_are_coalesced_to_the_policys_rate():
    live, clock, _, _ = _live(max_hz=4)
    assert live.tick()
    live.on_batch(_batch([_ev(1, "op.started", "o-1")]))
    clock.now += 0.2
    assert live.tick() is False and live.waiting and live.due_in() == pytest.approx(0.05)
    clock.now += 0.05
    assert live.tick() is True and not live.waiting and live.due_in() == pytest.approx(0.25)


def test_before_any_frame_nothing_waits_on_the_rate():
    live, _, _, _ = _live()
    assert live.due_in() == 0.0


def test_shadow_renders_off_screen_and_shows_no_one(monkeypatch):
    drawn = []
    monkeypatch.setattr(cockpit_live, "render", lambda vm, width, **k: drawn.append(width) or ())
    live, _, published, shown = _live(shadow_width=77)
    live.on_batch(_batch([_ev(1, "op.started", "o-1")]))
    assert live.tick()
    assert drawn == [77] and published == [] and shown == []


def test_v2_publishes_patches_from_what_was_sent_and_shows_its_own_screen():
    live, clock, published, shown = _live(mode="v2")
    live.on_batch(_batch([_ev(1, "op.started", "o-1")]))
    assert live.tick()
    first = published[-1]
    assert first["snapshot"] is False and first["entries"] == [] and [op["ref"] for op in first["ops"]] == ["o-1"] and shown[-1].appended == 0
    live.on_batch(_batch([_ev(2, "finding.opened", "f-1")]))
    clock.now += 1
    assert live.tick()
    assert [e["ref"] for e in published[-1]["entries"]] == ["f-1"] and live.health()["published"] == 2


def test_a_snapshot_is_the_whole_model_up_to_the_limit():
    live, _, _, _ = _live(snapshot_entries=1)
    live.on_batch(_batch([_ev(1, "op.started", "o-1"), _ev(2, "finding.opened", "f-1")]))
    snap = live.snapshot()
    assert snap["snapshot"] is True and [e["ref"] for e in snap["entries"]] == ["f-1"]


def test_a_reader_that_fell_behind_is_told_how_many_it_missed(warned):
    live, _, _, _ = _live()
    live.on_batch(_batch([_ev(9, "op.started", "o-9")], lost=7))
    live.on_batch(_batch([], lost=2))
    assert live.vm.lost == 9 and live.health()["lost"] == 9
    assert sum("missed" in w for w in warned) == 2 and "missed 7 event" in warned[0] and "9 in all" in warned[1]


def test_a_batch_that_cannot_be_folded_never_raises():
    live, _, _, _ = _live()
    live.on_batch(object())
    live.on_batch(_batch([_ev(1, "op.started", "o-1")], lost="many"))
    assert live.health()["lost"] == 0


def test_the_non_event_facts_come_from_one_source_each(monkeypatch):
    from backend.core.ouroboros.ui import cockpit_sources
    monkeypatch.setattr(cockpit_sources, "current_mode", lambda: "explore")
    monkeypatch.setattr(cockpit_sources, "resting_mode", lambda: "approval_required")
    tally = SimpleNamespace(spend=lambda: Spend(total_usd=0.5))
    clock = _Clock()
    live = cockpit_live.CockpitLive("shadow", _policy(), tally=tally, clock=clock)
    assert live.tick()
    assert live.refresh() is True and live.waiting
    assert (live.vm.mode, live.vm.resting_mode, live.vm.spend.total_usd) == ("explore", "approval_required", 0.5)
    clock.now += 1
    assert live.tick()
    assert live.refresh() is False and not live.waiting


def test_without_a_tally_the_spend_is_kept(monkeypatch):
    from backend.core.ouroboros.ui import cockpit_sources
    monkeypatch.setattr(cockpit_sources, "current_mode", lambda: None)
    monkeypatch.setattr(cockpit_sources, "resting_mode", lambda: None)
    live = cockpit_live.CockpitLive("shadow", _policy(), clock=_Clock())
    live.vm = with_status(live.vm, spend=Spend(total_usd=1.0))
    live.refresh()                                                         # the snake takes its resting pose
    live.tick()
    assert live.refresh() is False and live.vm.spend.total_usd == 1.0


def test_the_model_starts_at_this_checkout_and_home(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    live = cockpit_live.CockpitLive("shadow", _policy())
    assert live.vm.repo_root == str(tmp_path) and live.vm.home == os.path.expanduser("~")


# -- parity with the legacy surface ----------------------------------------------------------------------


def test_the_legacy_reading_is_the_status_lines_and_the_dials():
    status = {"primary_op_id": "op-1", "extra_op_count": 2, "cost_spent_usd": 0.12}
    assert cockpit_live.legacy_reading(status, "notify_apply") == {"mode": "notify_apply", "spend": 0.12, "ops": 3}
    assert cockpit_live.legacy_reading({"extra_op_count": -4}, None) == {"mode": "", "spend": 0.0, "ops": 0}


def test_the_legacy_reading_is_none_without_a_status_line(monkeypatch):
    from backend.core.ouroboros.battle_test import status_line
    monkeypatch.setattr(status_line, "get_status_line_builder", lambda: None)
    assert cockpit_live.read_legacy() is None


def test_the_legacy_reading_reads_the_live_status_line(monkeypatch):
    from backend.core.ouroboros.battle_test import status_line
    from backend.core.ouroboros.governance import trust_repl
    snap = status_line.StatusSnapshot(cost_spent_usd=0.3, primary_op_id="op-1", extra_op_count=1)
    monkeypatch.setattr(status_line, "get_status_line_builder", lambda: SimpleNamespace(snapshot=lambda: snap))
    monkeypatch.setattr(trust_repl, "current_floor", lambda: "watch")
    assert cockpit_live.read_legacy() == {"mode": "watch", "spend": 0.3, "ops": 2}


def _diverging(theirs):
    live, clock, _, _ = _live(legacy=lambda: theirs)
    live.vm = with_status(fold(live.vm, [_ev(1, "op.started", "o-1")]), mode="explore",
                          spend=Spend(total_usd=0.25))
    return live, clock


def test_parity_holds_within_the_spend_tolerance(warned):
    live, _ = _diverging({"mode": "explore", "spend": 0.254, "ops": 1})
    live.tick()
    assert live.health()["parity_checks"] == 1 and warned == []
    assert all(live.health()[f"divergence_{k}"] == 0 for k in cockpit_live.PARITY_KINDS)


def test_jobs_in_line_count_as_the_legacy_line_counts_them(warned):
    live, _ = _diverging({"mode": "explore", "spend": 0.25, "ops": 3})
    live.vm = dataclasses.replace(live.vm, waiting=2)
    live.check_parity(live.vm)
    assert live.health()["divergence_ops"] == 0


def test_a_divergence_is_said_once_per_kind_and_counted_every_time(warned):
    theirs = {"mode": "safe_auto", "spend": 0.0, "ops": 0}
    live, clock = _diverging(theirs)
    for n in range(3):
        live.vm = dataclasses.replace(live.vm, after=n + 10)                # a change, so a frame is drawn
        live._changed = True
        clock.now += 1
        assert live.tick()
    health = live.health()
    assert [health[f"divergence_{k}"] for k in cockpit_live.PARITY_KINDS] == [3, 3, 3]
    assert len(warned) == 3 and health["open_divergence"] == ["mode", "ops", "spend"]
    assert any("explore" in w and "safe_auto" in w for w in warned)


def test_a_divergence_that_closed_is_said_again_when_it_reopens(warned):
    theirs = {"mode": "safe_auto", "spend": 0.25, "ops": 1}
    live, clock = _diverging(theirs)
    live.tick()
    theirs["mode"] = "explore"
    live._changed, clock.now = True, clock.now + 1
    live.tick()
    assert live.health()["open_divergence"] == []
    theirs["mode"] = "watch"
    live._changed, clock.now = True, clock.now + 1
    live.tick()
    assert len(warned) == 2 and live.health()["divergence_mode"] == 2


def test_a_spend_difference_just_past_the_tolerance_diverges(warned):
    live, _ = _diverging({"mode": "explore", "spend": 0.2549, "ops": 1})
    live.policy = _policy(parity_spend_usd=0.0049)
    live.tick()
    assert live.health()["divergence_spend"] == 1


@pytest.mark.parametrize("legacy", [lambda: None, lambda: {}, lambda: 1 / 0])
def test_no_legacy_reading_is_no_check_and_never_raises(legacy):
    live, _, _, _ = _live(legacy=legacy)
    assert live.tick() and live.health()["parity_checks"] == 0


# -- the loop --------------------------------------------------------------------------------------------


def test_the_loop_backs_off_while_nothing_changes_and_returns_at_once_on_a_change():
    live, clock, _, _ = _live(status_poll_min_s=1, status_poll_max_s=8, max_hz=1000)
    changes = iter([False] * 5 + [True] + [False] * 2)
    live.refresh = lambda: next(changes)
    slept = []

    async def sleep(seconds):
        slept.append(seconds)
        clock.now += seconds
        if len(slept) == 8:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(cockpit_live._pace(live, sleep))
    assert slept == [1, 2, 4, 8, 8, 1, 2, 4]


def test_a_change_waiting_on_the_rate_is_drawn_as_soon_as_it_may_be():
    live, clock, _, _ = _live(status_poll_min_s=1, status_poll_max_s=8, max_hz=2,
                              motion=_motion(reduced_motion=True))         # a still snake arms no timer
    live.refresh = lambda: False
    slept = []

    async def sleep(seconds):
        slept.append(seconds)
        if len(slept) == 1:
            live.on_batch(_batch([_ev(1, "op.started", "o-1")]))           # arrives just after a frame
            clock.now += 0.1
        else:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(cockpit_live._pace(live, sleep))
    assert slept[1] == pytest.approx(0.4)


def test_legacy_builds_nothing(monkeypatch):
    monkeypatch.setattr(cockpit_mode, "resolve", lambda: ("legacy", _policy()))
    monkeypatch.setattr(cockpit_live, "_follow", lambda live: pytest.fail("a reader was started"))
    asyncio.run(cockpit_live.serve())
    assert cockpit_live.current() is None


def test_serve_runs_the_model_and_cleans_up_when_cancelled(monkeypatch):
    monkeypatch.setattr(cockpit_mode, "resolve", lambda: ("v2", _policy()))
    from backend.core.ouroboros.ui import cockpit_sources
    tallies, closed, seen = [], [], []

    class _Tally:
        def __init__(self, governor):
            self.governor = governor
            tallies.append(self)

        def spend(self):
            return None
    monkeypatch.setattr(cockpit_sources, "SpendTally", _Tally)
    monkeypatch.setattr(cockpit_live, "_follow", lambda live: SimpleNamespace(close=lambda: closed.append(1)))

    async def sleep(_seconds):
        seen.append(cockpit_live.current())
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(cockpit_live.serve(sleep=sleep))
    assert isinstance(seen[0], cockpit_live.CockpitLive) and seen[0].mode == "v2"
    assert isinstance(tallies[0].governor, cockpit_live._LateGovernor)
    assert closed == [1] and cockpit_live.current() is None


def test_a_cockpit_that_breaks_stops_and_says_so(monkeypatch, warned):
    monkeypatch.setattr(cockpit_mode, "resolve", lambda: ("shadow", _policy()))

    def broken(live):
        raise OSError("spine folder gone")
    monkeypatch.setattr(cockpit_live, "_follow", broken)
    asyncio.run(cockpit_live.serve())
    assert any("stopped" in w for w in warned) and cockpit_live.current() is None


def test_the_reader_starts_where_the_ring_stands(monkeypatch, tmp_path):
    from backend.core import event_spine
    s = event_spine.parse(__import__("backend.core.policy_file", fromlist=["x"]).section("event_spine"))
    assert s is not None
    monkeypatch.setattr(event_spine, "settings", lambda: s)
    monkeypatch.setattr(event_spine, "directory", lambda: tmp_path)
    ring = event_spine.Ring(tmp_path, s)
    ring.append([{"seq": 0, "kind": "op.started", "id": "o-1", "who": "O+V", "say": "old", "at": 1.0}])
    live, _, _, _ = _live()
    follower = cockpit_live._follow(live)
    try:
        assert event_spine.saved_position(tmp_path, cockpit_live.READER) == ring.last_seq() > 0
    finally:
        follower.close()
    assert live.vm.entries == ()


def test_no_spine_policy_is_no_reader(monkeypatch):
    from backend.core import event_spine
    monkeypatch.setattr(event_spine, "settings", lambda: None)
    assert cockpit_live._follow(None) is None


def test_the_late_governor_is_the_registered_one_when_there_is_one(monkeypatch):
    from backend.core.ouroboros.governance import cost_governor
    monkeypatch.setattr(cost_governor, "get_default_cost_governor", lambda: None)
    late = cockpit_live._LateGovernor()
    assert late.spend_by_op() == {}
    real = SimpleNamespace(spend_by_op=lambda: {"op": 1.0})
    monkeypatch.setattr(cost_governor, "get_default_cost_governor", lambda: real)
    assert late.spend_by_op() == {"op": 1.0}


# -- the screen ------------------------------------------------------------------------------------------


def _screen(width=80):
    printed, asked = [], []
    screen = cockpit_screen.Screen(printed.append, lambda: width, ask_snapshot=lambda: asked.append(1))
    return screen, printed, asked


def test_every_style_the_renderer_draws_has_a_theme_token():
    styles = {style for line in render(_session(), 80) for style, _ in line}
    assert styles and styles <= set(cockpit_screen.STYLE_TOKENS)


def test_a_line_is_theme_markup_with_inert_text():
    out = cockpit_screen.markup((("who", "Sight"), ("text", " [bold]x[/] "), ("unknown", "y"), ("text", "")))
    assert out == "[heading]Sight[/][body] \\[bold]x\\[/] [/][body]y[/]"


def test_a_snapshot_prints_its_blocks_once():
    screen, printed, _ = _screen()
    frame = {"view": to_wire(_session())}
    assert screen.on_frame(frame)
    first = list(printed)
    assert first and "why did o-83 fail?" in "".join(first)
    assert screen.on_frame(frame) and printed == first


def test_a_patch_prints_only_the_new_block_after_a_blank_line():
    screen, printed, _ = _screen()
    before = _session()
    screen.on_frame({"view": to_wire(before)})
    count = len(printed)
    after = fold(before, [_ev(99, "finding.opened", "f-9", who="Sight", say="new thing")])
    screen.on_frame({"view": to_wire(after, since=before.appended)})
    assert printed[count] == "" and "new thing" in printed[count + 1] and len(printed) == count + 2


def test_a_patch_it_cannot_follow_asks_for_the_whole_model():
    screen, printed, asked = _screen()
    three = echo(echo(echo(CockpitViewModel(), "a"), "b"), "c")
    assert screen.on_frame({"view": to_wire(three, since=2)}) is False
    assert asked == [1] and printed == [] and screen.vm is None


def test_a_broken_frame_never_raises():
    screen, _, _ = _screen()
    screen.ask = lambda: 1 / 0
    assert screen.on_frame({"view": {"v": 1, "snapshot": False}}) is False
    assert screen.on_frame(None) is False


def test_the_daemons_own_screen_takes_the_model_itself():
    screen, printed, _ = _screen()
    vm = _session()
    screen.show(vm)
    screen.show(vm)
    assert screen.printed == vm.appended and len([p for p in printed if "o-83" in p]) >= 1
    screen.show(None)                                                     # never raises


def test_the_toolbar_is_the_hint_line_once_a_model_arrived():
    screen, _, _ = _screen(width=120)
    assert screen.toolbar() == ""
    screen.show(_session())
    assert "explore" in screen.toolbar() and "[muted]" in screen.toolbar()


def test_blocks_are_drawn_at_the_terminals_width_now():
    widths = iter([30, 200])
    printed = []
    screen = cockpit_screen.Screen(printed.append, lambda: next(widths))
    vm = echo(CockpitViewModel(), "word " * 20)
    screen.show(vm)
    narrow = len(printed)
    screen.show(echo(vm, "word " * 20))
    assert narrow > 1 and len(printed) - narrow == 2                       # blank + one wide line


# -- the bridge and the client ---------------------------------------------------------------------------


def test_the_caps_record_carries_the_view_version():
    from backend.core.ouroboros.battle_test.terminal_capabilities import TerminalCapabilities
    assert TerminalCapabilities.from_wire({"cols": 80, "rows": 24, "view": 1}).view == 1
    assert TerminalCapabilities.from_wire({"cols": 80, "rows": 24, "view": -3}).view == 0
    assert TerminalCapabilities.from_wire({"cols": 80, "rows": 24}).view == 0


def test_a_client_declares_the_view_only_when_it_renders_one(monkeypatch):
    from backend.core.ouroboros.battle_test.cockpit_attach import CockpitAttachClient
    monkeypatch.setattr(os, "get_terminal_size", lambda *a, **k: os.terminal_size((100, 30)))
    sent = []
    writer = SimpleNamespace(is_closing=lambda: False, write=lambda b: sent.append(json.loads(b)))
    for on_view, expected in ((lambda f: None, vmm.WIRE_VERSION), (None, None)):
        client = CockpitAttachClient(on_view=on_view)
        client._writer, client.connected = writer, True
        assert client.send_caps()
        assert sent[-1].get("view") == expected


def test_a_client_asks_for_a_snapshot_and_says_when_it_cannot():
    from backend.core.ouroboros.battle_test.cockpit_attach import CockpitAttachClient
    sent = []
    client = CockpitAttachClient()
    assert client.request_view() is False
    client._writer = SimpleNamespace(is_closing=lambda: False, write=lambda b: sent.append(json.loads(b)))
    client.connected = True
    assert client.request_view() and sent[-1]["type"] == "view_request"
    client._writer = SimpleNamespace(is_closing=lambda: False, write=lambda b: 1 / 0)
    assert client.request_view() is False


def test_view_frames_reach_the_handler_and_one_that_raises_costs_only_itself():
    from backend.core.ouroboros.battle_test.cockpit_attach import CockpitAttachClient

    async def run(on_view):
        reader = asyncio.StreamReader()
        reader.feed_data(b'{"type":"view","view":{"v":1}}\n{"type":"line","text":"after"}\n')
        reader.feed_eof()
        lines = []
        client = CockpitAttachClient(on_view=on_view, on_line=lines.append)
        client._reader = reader
        await client._read_loop()
        return lines

    got = []
    assert asyncio.run(run(got.append)) == ["after"] and got[0]["view"] == {"v": 1}
    assert asyncio.run(run(lambda f: 1 / 0)) == ["after"]
    assert asyncio.run(run(None)) == ["after"]


def test_every_frame_the_table_takes_reaches_its_handler():
    from backend.core.ouroboros.battle_test.cockpit_attach import CockpitAttachClient
    got = {}
    names = ("autonomy_state", "rewind_list", "prompt", "transcript", "acoustic", "telemetry",
             "lane_history", "session_mode", "view")
    kwargs = {f"on_{n}": (lambda name: (lambda f: got.__setitem__(name, f)))(n) for n in names}
    client = CockpitAttachClient(**kwargs)
    for n in names:
        assert client._dispatch_frame(n, {"type": n, "x": 1}) is True
    assert sorted(got) == sorted(names) and all(v == {"type": k, "x": 1} for k, v in got.items())
    assert client._dispatch_frame("line", {}) is False


def _bridge_with(monkeypatch, caps_by_session):
    from backend.core.ouroboros.battle_test import cockpit_attach, terminal_capabilities
    bridge = cockpit_attach.CockpitAttachBridge(path=Path("/nonexistent/sock"))
    sent = []
    monkeypatch.setattr(bridge, "_send", lambda w, data, kind: sent.append((w, json.loads(data), kind)))
    monkeypatch.setattr(terminal_capabilities, "capabilities_for",
                        lambda sid: caps_by_session.get(sid))
    return bridge, sent


def test_view_frames_go_only_to_cockpits_that_render_them(monkeypatch):
    v2, old = SimpleNamespace(view=1), SimpleNamespace(view=0)
    bridge, sent = _bridge_with(monkeypatch, {"a": v2, "b": old})
    wa, wb, wc = object(), object(), object()
    bridge._clients = {wa, wb, wc}
    bridge._sessions = {"a": wa, "b": wb}
    bridge._broadcast_view({"type": "view", "view": {"v": 1}})
    assert [w for w, _, _ in sent] == [wa] and bridge.stats["views_published"] == 1


def test_a_cockpit_declaring_the_view_gets_the_model_whole(monkeypatch):
    from backend.core.ouroboros.battle_test import terminal_capabilities
    bridge, sent = _bridge_with(monkeypatch, {})
    declared = []
    monkeypatch.setattr(terminal_capabilities, "declare", lambda sid, caps: declared.append(sid))
    live, _, _, _ = _live()
    live.on_batch(_batch([_ev(1, "op.started", "o-1")]))
    monkeypatch.setattr(cockpit_live, "current", lambda: live)
    writer = object()
    bridge._on_caps({"cols": 80, "rows": 24, "view": 1}, writer, "s1")
    bridge._on_caps({"cols": 80, "rows": 24}, writer, "s2")
    bridge._on_caps({"cols": 0, "rows": 0, "view": 1}, writer, "s3")             # malformed: dropped
    assert declared == ["s1", "s2"] and len(sent) == 1
    assert sent[0][1]["type"] == "view" and sent[0][1]["view"]["snapshot"] is True
    monkeypatch.setattr(cockpit_live, "current", lambda: None)
    bridge._send_view_snapshot(writer)
    assert len(sent) == 1                                                          # no model: nothing


def test_publish_view_is_a_no_op_without_a_loop_or_a_cockpit(monkeypatch):
    bridge, sent = _bridge_with(monkeypatch, {})
    bridge.publish_view({"v": 1})
    bridge._loop = asyncio.new_event_loop()
    try:
        bridge.publish_view({"v": 1})
        assert sent == []
    finally:
        bridge._loop.close()


def test_publish_view_from_another_thread_is_marshalled_onto_the_loop(monkeypatch):
    bridge, sent = _bridge_with(monkeypatch, {"a": SimpleNamespace(view=1)})
    writer = object()
    bridge._clients, bridge._sessions = {writer}, {"a": writer}

    async def run():
        bridge._loop = asyncio.get_running_loop()
        bridge.publish_view({"v": 1})                                          # on the loop: at once
        await asyncio.to_thread(bridge.publish_view, {"v": 2})                 # off it: scheduled
        await asyncio.sleep(0.05)
    asyncio.run(run())
    assert [msg["view"]["v"] for _, msg, _ in sent] == [1, 2]


# -- ov attach and the daemon ----------------------------------------------------------------------------


def test_ov_builds_a_screen_only_for_v2(monkeypatch):
    from backend.core.ouroboros.cli import ov
    console = SimpleNamespace(width=90)
    monkeypatch.setattr(cockpit_mode, "resolve", lambda: ("shadow", _policy()))
    assert ov._v2_screen(console) is None
    monkeypatch.setattr(cockpit_mode, "resolve", lambda: ("v2", _policy()))
    drawn = []
    monkeypatch.setattr(ov, "_render_markup_frame", lambda text, c: drawn.append((text, c)))
    screen = ov._v2_screen(console)
    screen.show(echo(CockpitViewModel(), "hello"))
    assert drawn and drawn[0][1] is console and "hello" in drawn[0][0]


def test_ov_without_a_mode_resolver_has_no_screen(monkeypatch):
    from backend.core.ouroboros.cli import ov

    def broken():
        raise RuntimeError("no")
    monkeypatch.setattr(cockpit_mode, "resolve", broken)
    assert ov._v2_screen(SimpleNamespace(width=80)) is None


def test_in_v2_the_toolbar_is_the_view_models_hint_line(monkeypatch):
    from backend.core.ouroboros.cli import ov
    from backend.core.ouroboros.ui import markup_ansi
    monkeypatch.setattr(markup_ansi, "toolbar_fragments", lambda text: ("fragments", text))
    screen = SimpleNamespace(toolbar=lambda: "[muted]explore[/]")
    ui = SimpleNamespace(cockpit_screen=screen, toolbar=lambda: pytest.fail("legacy toolbar drawn"))
    assert ov._toolbar_renderable(ui) == ("fragments", "[muted]explore[/]")
    legacy = SimpleNamespace(toolbar=lambda: ["frag"])
    assert ov._toolbar_renderable(legacy) == ["frag"]


def _toolbar_text(renderable):
    from prompt_toolkit.formatted_text import fragment_list_to_text, to_formatted_text
    return fragment_list_to_text(to_formatted_text(renderable)).split("\n")


def test_in_v2_the_command_list_opens_under_the_input(monkeypatch):
    from backend.core.ouroboros.battle_test import palette_render
    from backend.core.ouroboros.cli import ov
    completing = []
    monkeypatch.setattr(palette_render, "palette_fragments", lambda max_rows=None: list(completing))
    screen, _ = _live_screen(rows=200)
    screen.show(_session())
    ui = SimpleNamespace(cockpit_screen=screen, palette_in_toolbar=True,
                         toolbar=lambda: pytest.fail("legacy toolbar drawn"))
    idle = _toolbar_text(ov._toolbar_renderable(ui))
    assert "explore" in idle[-1] and not any("/help" in line for line in idle)
    completing.extend([("class:row", "  /help    what O+V can do"), ("", "\n"),
                       ("class:row", "  /health  how it is running")])
    bar = _toolbar_text(ov._toolbar_renderable(ui))
    assert bar[:2] == ["  /help    what O+V can do", "  /health  how it is running"]   # directly under the input
    assert bar[2:] == idle                                                              # then the live region, whole
    floats = SimpleNamespace(cockpit_screen=screen, palette_in_toolbar=False)
    assert _toolbar_text(ov._toolbar_renderable(floats)) == idle                        # a floated list is drawn once


def test_in_v2_the_command_list_alone_before_the_first_model(monkeypatch):
    from backend.core.ouroboros.battle_test import palette_render
    from backend.core.ouroboros.cli import ov
    listed = [("class:row", "  /help    what O+V can do")]
    monkeypatch.setattr(palette_render, "palette_fragments", lambda max_rows=None: list(listed))
    screen, _ = _live_screen()
    ui = SimpleNamespace(cockpit_screen=screen, palette_in_toolbar=True)
    assert ov._toolbar_renderable(ui) == listed


def test_a_command_list_fault_leaves_the_live_region(monkeypatch):
    from backend.core.ouroboros.battle_test import palette_render
    from backend.core.ouroboros.cli import ov

    def broken(max_rows=None):
        raise RuntimeError("no")
    monkeypatch.setattr(palette_render, "palette_fragments", broken)
    screen, _ = _live_screen()
    screen.show(_session())
    ui = SimpleNamespace(cockpit_screen=screen, palette_in_toolbar=True)
    assert "explore" in _toolbar_text(ov._toolbar_renderable(ui))[-1]


def test_a_daemon_line_on_the_cockpit(monkeypatch, capsys):
    from backend.core.ouroboros.cli import ov
    from backend.core.ouroboros.battle_test import bipartite_layout
    from backend.core.ouroboros.ui.session_router import SIDELINE
    monkeypatch.setattr(bipartite_layout, "get_active_canvas", lambda: None)
    ov._print_line(SimpleNamespace(route_line=lambda t: "fore"), "plain [x]")
    ov._print_line(SimpleNamespace(route_line=lambda t: SIDELINE), "hidden")
    assert capsys.readouterr().out == "plain [x]\n"
    pushed = []
    monkeypatch.setattr(bipartite_layout, "get_active_canvas", lambda: SimpleNamespace(push_raw=pushed.append))
    ov._print_line(SimpleNamespace(route_line=lambda t: "fore"), "a [b]")
    assert pushed == ["a \\[b]"]


def _harness(headless):
    from backend.core.ouroboros.battle_test.harness import BattleTestHarness
    harness = BattleTestHarness.__new__(BattleTestHarness)
    harness._config = SimpleNamespace(resolve_headless=lambda: headless)
    return harness


def test_the_daemon_draws_the_model_itself_only_with_a_repl(monkeypatch):
    printed = []
    console = SimpleNamespace(width=70, print=lambda text, **k: printed.append(text))
    harness = _harness(headless=True)
    harness._flow = SimpleNamespace(console=console)
    assert harness._cockpit_local_screen() is None
    harness = _harness(headless=False)
    assert harness._cockpit_local_screen() is None                       # no flow yet
    harness._flow = SimpleNamespace(console=console)
    show = harness._cockpit_local_screen()
    show(echo(CockpitViewModel(), "local"))
    assert any("local" in p for p in printed)


def test_the_heartbeat_and_the_cockpit_run_as_one_task_and_stop_together():
    harness = _harness(headless=True)
    started, cancelled = [], []

    async def loop(name):
        started.append(name)
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            cancelled.append(name)
            raise

    harness._attach_heartbeat_loop = lambda bridge: loop("heartbeat")
    harness._cockpit_live_loop = lambda bridge: loop("cockpit")

    async def run():
        task = harness._arm_attach_loops(object())
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(run())
    assert sorted(started) == sorted(cancelled) == ["cockpit", "heartbeat"]
    assert _harness(True)._arm_attach_loops(object()) is None               # no running loop


def test_the_daemons_cockpit_loop_serves_through_the_bridge(monkeypatch):
    harness = _harness(headless=True)
    harness._flow = None
    calls = []

    async def serve(publish, local):
        calls.append((publish, local))
    monkeypatch.setattr(cockpit_live, "serve", serve)
    bridge = SimpleNamespace(publish_view=lambda v: None)
    asyncio.run(harness._cockpit_live_loop(bridge))
    assert calls == [(bridge.publish_view, None)]

    async def broken(publish, local):
        raise RuntimeError("x")
    monkeypatch.setattr(cockpit_live, "serve", broken)
    asyncio.run(harness._cockpit_live_loop(bridge))                         # never raises


def test_no_cockpit_module_is_unreached():
    from backend.core.ouroboros.battle_test import surface_reachability as sr
    orphans = {m.module.rsplit(".", 1)[-1] for m in sr.audit().orphans()}
    assert not {o for o in orphans if o.startswith("cockpit_")}, orphans


@pytest.mark.parametrize("fgbg, theme", [("15;0", "dark"), ("0;6", "dark"), ("0;8", "dark"), ("0;7", "light"),
                                         ("0;9", "light"), ("0;x", "unknown"), ("15", "unknown"), ("", "unknown")])
def test_the_caps_theme_is_what_the_terminal_says(monkeypatch, fgbg, theme):
    from backend.core.ouroboros.battle_test import cockpit_attach
    monkeypatch.setenv("COLORFGBG", fgbg)
    assert cockpit_attach._display_theme() == theme


@pytest.mark.parametrize("colorterm, term, depth", [("truecolor", "xterm", 16_777_216), ("24BIT", "", 16_777_216),
                                                    ("", "xterm-256color", 256), ("", "xterm", 8), ("", "", 0)])
def test_the_caps_depth_is_what_the_terminal_says(monkeypatch, colorterm, term, depth):
    from backend.core.ouroboros.battle_test import cockpit_attach
    monkeypatch.setenv("COLORTERM", colorterm)
    monkeypatch.setenv("TERM", term)
    assert cockpit_attach._color_depth() == depth


def test_in_v2_the_ambient_legacy_frame_is_not_drawn_twice(monkeypatch):
    """The attach sink, exactly as shipped (as test_cockpit_transcript_mirror
    builds it): with a v2 screen the view model is the transcript, so an
    unaddressed legacy frame reaches the deck only."""
    from backend.core.ouroboros.cli import ov as O
    from backend.core.ouroboros.battle_test import bipartite_layout as bl
    from backend.core.ouroboros.ui.session_router import SIDELINE, SessionRouter
    src = Path(O.__file__).read_text(encoding="utf-8")
    start = src.index("        def _markup_sink(text: str, addressed: bool = False, routed: bool = False)")
    body = "\n".join(line[8:] for line in src[start:src.index("        client = CockpitAttachClient(", start)].splitlines())
    monkeypatch.setattr(bl, "get_active_canvas", lambda: object())       # a transcript exists to receive it
    monkeypatch.setattr(O, "_ambient_transcript_enabled", lambda: True)
    for screen, expect in ((object(), []), (None, ["autonomous work"])):
        rendered, decked = [], []
        ui = SimpleNamespace(on_ambient=lambda t, **k: decked.append(t), turn_spinner=None, cockpit_screen=screen)
        ns = {"ui": ui, "console": None, "_render_markup_frame": lambda t, c=None: rendered.append(t),
              "_ambient_transcript_enabled": O._ambient_transcript_enabled, "router": SessionRouter(),
              "SIDELINE": SIDELINE}
        exec(body, ns)  # noqa: S102 -- the repo's own source under test
        ns["_markup_sink"]("autonomous work")
        assert decked == ["autonomous work"] and rendered == expect


# -- slice 3: the live region, the snake and its timer --------------------------------------------------


@pytest.mark.parametrize("changes", [
    {"senses": ["hearing", "body", "sight", "promise", "hands"]}, {"senses": []},
    {"reduced_motion": "no"}, {"reduced_motion": None},
    {"snake_min_cells_s": 13}, {"snake_max_hz": 0}, {"full_load_ops": 1.5}, {"sense_lit_s": 0},
])
def test_a_motion_block_that_does_not_hold_makes_the_cockpit_legacy(changes, warned):
    assert cockpit_mode.parse(_section(motion=_motion(**changes))) is None
    assert len(warned) == 1


def test_the_motion_policy_is_read_whole():
    motion = _policy(motion=_motion(snake_max_hz=6, full_load_ops=4)).motion
    assert motion.snake.max_hz == 6.0 and motion.full_load_ops == 4
    assert (motion.snake.min_cells_s, motion.snake.max_cells_s, motion.lit_s, motion.reduced) == (4.0, 12.0, 3.0, False)


def test_the_snake_has_one_segment_per_declared_sense_in_the_declared_order():
    """The senses are THE list (``senses.declared``), never a copy in the
    cockpit's section: the live policy's body is the registry's ids."""
    from backend.core.ouroboros.governance import sense_registry
    declared = sense_registry.declared_ids()
    assert declared == tuple(sense_registry.ids()) and len(declared) >= 1
    live = cockpit_mode.policy().motion
    assert live.senses == declared and live.snake.segments == len(declared)


def test_a_new_sense_grows_the_body_and_a_lost_one_shrinks_it(monkeypatch):
    from backend.core.ouroboros.governance import sense_registry
    for declared in (("hearing", "sight"), ("a", "b", "c", "d", "e", "f", "g")):
        monkeypatch.setattr(sense_registry, "declared_ids", lambda d=declared: d)
        motion = _policy().motion
        assert motion.senses == declared and motion.snake.segments == len(declared)
        snake = cockpit_snake.pose(vmm.Pulse(senses=(1 << 9) - 1), False, False, 80, 0.0, motion.snake)
        assert snake.body == len(declared) and snake.lit == (1 << len(declared)) - 1


def _approving(ref="o-1"):
    return _ev(2, "op.phase", ref, say="approve", phase="APPROVE")


def test_the_pulse_is_load_senses_and_needs_you():
    motion = _policy().motion
    vm = fold(CockpitViewModel(), [_ev(1, "op.started", "o-1"), _ev(3, "op.started", "o-2"), _ev(4, "op.started", "o-3")])
    order = motion.senses
    heard = {order[1]: 99.0, order[4]: 96.0, order[2]: 97.01, "nose": 100.0}
    pulse = cockpit_live.pulse_of(vm, heard, 100.0, motion)
    assert pulse.load == 1.0 and pulse.senses == 0b00110 and pulse.needs_you is False
    one = fold(CockpitViewModel(), [_ev(1, "op.started", "o-1"), _approving()])
    assert cockpit_live.pulse_of(one, {}, 0.0, motion) == vmm.Pulse(load=0.5, senses=0, needs_you=True)
    assert cockpit_live.pulse_of(CockpitViewModel(), {}, 0.0, motion) == vmm.Pulse()


def test_a_sense_speaking_lights_its_segment_from_the_events_own_time():
    wall = _Clock()
    policy = _policy()
    bit = 1 << policy.motion.senses.index("sight")
    live = cockpit_live.CockpitLive("shadow", policy, clock=_Clock(), wall=wall)
    live.on_batch(_batch([dict(_ev(1, "finding.opened", "f-1", who=" Sight "), at=99.0), "junk",
                          dict(_ev(2, "finding.opened", "f-2", who="Nose"), at=99.0)]))
    live.refresh()
    assert live.vm.pulse.senses == bit and live.vm.snake.lit == bit
    assert live.snake_due() == pytest.approx(2.0)                         # the light goes out at 99 + 3
    wall.now = 102.5
    live.refresh()
    assert live.vm.pulse.senses == 0 and live.snake_due() is None


@pytest.mark.parametrize("who", ["O+V", "JARVIS", "", None, 5, "sense", "sights"])
def test_a_speaker_that_is_no_declared_sense_lights_nothing(who):
    live = cockpit_live.CockpitLive("shadow", _policy(), clock=_Clock(), wall=_Clock())
    live.on_batch(_batch([dict(_ev(1, "op.started", "o-1", who=who), at=99.0)]))
    live.refresh()
    assert live.vm.pulse.senses == 0 and live.vm.snake.lit == 0


def test_every_declared_sense_lights_its_own_segment():
    policy = _policy()
    for n, sense in enumerate(policy.motion.senses):
        live = cockpit_live.CockpitLive("shadow", policy, clock=_Clock(), wall=_Clock())
        live.on_batch(_batch([dict(_ev(1, "finding.opened", "f-1", who=sense.upper()), at=99.0)]))
        live.refresh()
        assert live.vm.snake.lit == 1 << n, sense


def test_an_idle_snake_arms_no_timer_and_draws_nothing():
    live, clock, _, _ = _live()
    live.refresh()
    assert live.tick() and live.snake_due() is None
    for _ in range(5):
        clock.now += 30
        assert live.refresh() is False and live.tick() is False
    assert live.health()["frames"] == 1


def test_a_working_snake_moves_at_its_rate_and_is_drawn():
    live, clock, _, _ = _live(motion=_motion(snake_max_hz=4, snake_min_cells_s=1, snake_max_cells_s=1))
    live.on_batch(_batch([_ev(1, "op.started", "o-1")]))
    live.refresh()
    assert live.snake_due() == pytest.approx(1.0)                        # one cell a second, under 4 Hz
    first = live.vm.snake
    clock.now += 1
    assert live.refresh() is True and live.vm.snake.head != first.head


@pytest.mark.parametrize("motion, events", [
    (_motion(reduced_motion=True), [_ev(1, "op.started", "o-1")]),
    (_motion(), [_ev(1, "op.started", "o-1"), _approving()]),
])
def test_reduced_motion_or_needing_you_stills_the_snake(motion, events):
    live, clock, _, _ = _live(motion=motion)
    live.on_batch(_batch(events))
    live.refresh()
    still = live.vm.snake
    clock.now += 5
    live.refresh()
    assert live.snake_due() is None and live.vm.snake == still
    assert live.vm.reduced_motion is motion["reduced_motion"]


def test_a_phase_change_or_an_end_is_drawn_at_once():
    live, clock, _, _ = _live(max_hz=1)
    live.tick()
    clock.now += 0.1
    live.on_batch(_batch([_ev(1, "finding.opened", "f-1")]))
    assert live.tick() is False and live.due_in() > 0
    for n, kind in enumerate(sorted(cockpit_live.URGENT)):
        live.on_batch(_batch([_ev(10 + n, kind, "o-1")]))
        assert live.due_in() == 0.0 and live.tick() is True
        assert live.tick() is False                                        # the flush is spent


def test_the_loop_wakes_for_the_snake_while_it_moves():
    live, clock, _, _ = _live(status_poll_min_s=1, status_poll_max_s=8, max_hz=1000,
                              motion=_motion(snake_max_hz=4, snake_min_cells_s=2, snake_max_cells_s=2))
    live.on_batch(_batch([_ev(1, "op.started", "o-1")]))
    slept = []

    async def sleep(seconds):
        slept.append(seconds)
        clock.now += seconds
        if len(slept) == 2:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(cockpit_live._pace(live, sleep))
    assert slept == [pytest.approx(0.5)] * 2


def test_every_frame_draws_the_live_region_at_the_events_clock(monkeypatch):
    seen = []
    monkeypatch.setattr(cockpit_live, "render", lambda vm, width, **k: seen.append(k) or ())
    live = cockpit_live.CockpitLive("shadow", _policy(), clock=_Clock(), wall=lambda: 1234.0)
    live.tick()
    assert seen == [{"now": 1234.0}]


def _live_screen(rows=40):
    printed = []
    screen = cockpit_screen.Screen(printed.append, lambda: 100, rows=lambda: rows, clock=lambda: 1100.0)
    return screen, printed


def test_the_toolbar_is_the_live_region_less_the_prompt():
    screen, _ = _live_screen()
    assert screen.toolbar() == ""
    vm = with_status(_session(), pulse=vmm.Pulse(load=1.0), snake=vmm.Snake(head=10, prey=20))
    screen.show(vm)
    bar = screen.toolbar().split("\n")
    assert not any("[accent]> [/]" in line for line in bar)                 # the terminal's prompt draws it
    assert "explore" in bar[-1] and "[rule]" in bar[-2] and "[accent]" in bar[-2]   # snake rule, then hint
    assert any("cache the Calendar layout" in line for line in bar) and "" in bar                # task blocks, blank between
    assert bar.count(bar[-2]) == 1                                           # one rule: the bottom one is the prompt's


def test_the_live_region_gives_way_to_short_terminals():
    tall, _ = _live_screen(rows=200)
    short, _ = _live_screen(rows=8)
    for screen in (tall, short):
        screen.show(_session())
    assert len(short.toolbar().split("\n")) < len(tall.toolbar().split("\n"))


def test_the_task_blocks_give_way_to_rows_taken_under_the_prompt():
    screen, _ = _live_screen(rows=200)
    screen.show(_session())
    whole = screen.toolbar().split("\n")
    assert screen.toolbar(taken=0).split("\n") == whole
    crowded = screen.toolbar(taken=192).split("\n")
    assert len(crowded) < len(whole) and crowded[-2:] == whole[-2:]         # the frame is never cut


def test_the_agent_tree_is_whole_under_the_terminals_own_prompt():
    from backend.core.ouroboros.ui import cockpit_hints
    vm = with_status(_session(), agent_tree_min_ops=1)
    screen, _ = _live_screen(rows=200)
    screen.show(vm)
    bar = screen.toolbar().split("\n")
    tree = [cockpit_screen.markup(line) for line in cockpit_hints.agent_lines(vm, 100, 1100.0)]
    rows = len(tree)
    assert rows >= 3 and bar[-rows:] == tree                                # a blank, then every running op
    assert "explore" in bar[-rows - 1] and "[rule]" in bar[-rows - 2]       # under the hint line and the snake's rule
    assert sum("[rule]" in line for line in bar) == 1                       # the closing rule is the prompt's
    assert not any("[accent]> [/]" in line for line in bar)


def test_a_frame_that_changed_the_screen_repaints_the_prompt():
    screen, _ = _live_screen()
    painted = []
    screen.redraw = lambda: painted.append(1)
    screen.on_frame({"view": to_wire(_session())})
    screen.on_frame({"view": {"v": 9}})                                     # refused: no repaint
    assert painted == [1]


def test_ov_repaints_its_own_prompt_and_sizes_the_live_region(monkeypatch):
    from backend.core.ouroboros.cli import ov
    monkeypatch.setattr(cockpit_mode, "resolve", lambda: ("v2", _policy()))
    ui = SimpleNamespace(_invalidate=lambda: None)
    screen = ov._v2_screen(SimpleNamespace(width=90, height=33), ui)
    assert screen.redraw == ui._invalidate and screen._rows() == 33 and screen._width() == 90
    assert ov._v2_screen(SimpleNamespace(width=90, height=33)).redraw is None


def test_every_live_style_has_a_theme_token():
    vm = with_status(_session(), snake=vmm.Snake(head=10, prey=20, lit=0b11111, alert=True), expanded=True)
    styles = {style for line in render(vm, 120, now=1100.0) for style, _ in line}
    assert {"snake.body.lit", "snake.prey.alert", "spinner"} <= styles
    assert styles <= set(cockpit_screen.STYLE_TOKENS)


def test_an_ops_tools_diffs_and_steps_travel_whole():
    vm = with_status(_session(), pulse=vmm.Pulse(load=0.5, senses=3, needs_you=True),
                     snake=vmm.Snake(head=9, prey=None, lit=2, alert=True), waiting=3, limits=vmm.Limits(60.0, 3))
    assert any(op.tools for op in vm.ops) and any(op.diffs for op in vm.ops) and any(op.steps for op in vm.ops)
    back = from_wire(json.loads(json.dumps(to_wire(vm))))
    assert back == vm and isinstance(back.ops[0].steps, tuple) and isinstance(back.ops[0].steps[0], vmm.Step)


@pytest.mark.parametrize("field, junk", [("snake", "x"), ("ops", [{"ref": "o-1", "tools": [1]}]), ("pulse", 3)])
def test_a_nested_field_that_is_not_its_type_is_no_model(field, junk):
    wire = to_wire(_session())
    wire[field] = junk
    assert from_wire(wire) is None


# -- slice 4: the hint line's facts and order, and the agent tree ---------------------------------------


class _Agent:
    """An agent roster entry's shape (``agent_roster.AgentEntry``), harmless."""

    def __init__(self, agent_id, op_id="", parent_id="", kind="explore", goal="map callers", started=10.0,
                 running=True):
        self.agent_id, self.op_id, self.parent_id = agent_id, op_id, parent_id
        self.kind, self.goal, self.started, self.running = kind, goal, started, running

    def elapsed(self, now):
        return max(0.0, now - self.started)


def _two_ops():
    return fold(CockpitViewModel(), [_ev(1, "op.started", "o-1", op_id="op-a"), _ev(2, "op.started", "o-2", op_id="op-b"),
                                     _ev(3, "op.started", "o-3", op_id="op-c"), _ev(4, "op.completed", "o-3")])


def test_each_live_op_gets_its_running_workers_nested_by_parent():
    roster = [_Agent("w1", "op-a"), _Agent("w2", "op-a", parent_id="w1", started=15.0), _Agent("w3", "op-a", parent_id="w2"),
              _Agent("w4", "op-b", running=False), _Agent("w5", "op-c"), _Agent("w6", "op-zz"), _Agent("w7", "")]
    tree = cockpit_live.workers_of(_two_ops(), roster, wall_now=1000.0, mono_now=20.0)
    assert list(tree) == ["o-1"]                                             # finished ops, idle agents, strangers: none
    (w1,) = tree["o-1"]
    assert (w1.ref, w1.who, w1.say, w1.phase, w1.started_at) == ("w1", "explore", "map callers", "explore", 990.0)
    assert [c.ref for c in w1.children] == ["w2"] and w1.children[0].started_at == 995.0
    assert [c.ref for c in w1.children[0].children] == ["w3"]


def test_a_worker_whose_parent_finished_stands_at_the_top_and_a_parent_loop_is_not_shown():
    roster = [_Agent("w1", "op-a", parent_id="gone"), _Agent("x", "op-a", parent_id="y"), _Agent("y", "op-a", parent_id="x"),
              _Agent("self", "op-a", parent_id="self")]
    tree = cockpit_live.workers_of(_two_ops(), roster, 1000.0, 20.0)
    assert [n.ref for n in tree["o-1"]] == ["w1"]


def test_the_roster_is_read_from_the_daemon_and_never_raises(monkeypatch):
    from backend.core.ouroboros.battle_test import agent_roster
    roster = agent_roster.AgentRoster(max_rows=5)
    roster.spawn("w1", kind="explore", goal="map", op_id="op-a")
    monkeypatch.setattr(agent_roster, "get_agent_roster", lambda: roster)
    assert [e.agent_id for e in cockpit_live.roster_entries()] == ["w1"]
    monkeypatch.setattr(agent_roster, "get_agent_roster", lambda: 1 / 0)
    assert cockpit_live.roster_entries() == []


def test_waiting_ops_are_the_ones_in_approve():
    vm = fold(_two_ops(), [_ev(5, "op.phase", "o-1", say="approve", phase="APPROVE"),
                           _ev(6, "op.phase", "o-2", say="generate", phase="GENERATE")])
    assert cockpit_live.waiting_on_you(vm) == 1 and cockpit_live.waiting_on_you(_two_ops()) == 0


def test_the_refresh_carries_the_hint_facts_their_order_and_the_tree(monkeypatch):
    from backend.core.ouroboros.ui import cockpit_sources
    order = vmm.HintPriority(left=("needs_you",), left_alerts=("needs_you",))
    monkeypatch.setattr(cockpit_sources, "hint_priority", lambda: order)
    monkeypatch.setattr(cockpit_sources, "agent_tree_min_ops", lambda: 2)
    roster = [_Agent("w1", "op-a", started=95.0), _Agent("w2", "op-a", parent_id="w1")]
    live = cockpit_live.CockpitLive("shadow", _policy(), clock=lambda: 100.0, wall=lambda: 5000.0,
                                    roster=lambda: roster)
    live.on_batch(_batch(_two_ops_events := [_ev(1, "op.started", "o-1", op_id="op-a"),
                                              _ev(2, "op.phase", "o-1", say="approve", phase="APPROVE")]))
    assert live.refresh() is True
    vm = live.vm
    assert vm.hints.needs_you == 1 and vm.hint_priority == order and vm.agent_tree_min_ops == 2
    assert vm.workers["o-1"][0].started_at == 4995.0 and vm.execution_tree[0].children[0].ref == "w1"
    roster.clear()
    assert live.refresh() is True and live.vm.workers == {}


def test_an_unread_hint_order_keeps_what_the_model_had(monkeypatch):
    from backend.core.ouroboros.ui import cockpit_sources
    order = vmm.HintPriority(right=("ops",))
    monkeypatch.setattr(cockpit_sources, "hint_priority", lambda: None)
    monkeypatch.setattr(cockpit_sources, "agent_tree_min_ops", lambda: None)
    live = cockpit_live.CockpitLive("shadow", _policy(), clock=_Clock(), roster=lambda: [])
    live.vm = with_status(live.vm, hint_priority=order, agent_tree_min_ops=3)
    live.refresh()
    assert live.vm.hint_priority == order and live.vm.agent_tree_min_ops == 3


def test_the_tree_and_the_alert_travel_and_are_drawn_on_the_attach_screen(monkeypatch):
    from backend.core.ouroboros.ui import cockpit_sources
    monkeypatch.setattr(cockpit_sources, "hint_priority", lambda: vmm.HintPriority(left_alerts=("needs_you",)))
    monkeypatch.setattr(cockpit_sources, "agent_tree_min_ops", lambda: 1)
    roster = [_Agent("w1", "op-a", goal="map ov completion", started=90.0),
              _Agent("w2", "op-a", goal="refute the fix", started=95.0)]
    live = cockpit_live.CockpitLive("v2", _policy(), clock=lambda: 100.0, wall=lambda: 5000.0, roster=lambda: roster)
    live.on_batch(_batch([_ev(1, "op.started", "o-1", op_id="op-a", say="move redaction off the loop"),
                          _ev(2, "op.phase", "o-1", say="approve", phase="APPROVE")]))
    live.refresh()
    screen, _ = _live_screen(rows=60)
    screen.on_frame({"view": json.loads(json.dumps(live.snapshot()))})
    assert screen.vm.execution_tree == live.vm.execution_tree
    bar = screen.toolbar()
    assert "o-1" in bar and "2 workers" in bar and "[warning]" in bar       # the tree, and amber "needs you"


def test_the_live_regions_share_is_the_policys_and_travels_to_every_cockpit():
    live = cockpit_live.CockpitLive("v2", _policy(max_live_region_ratio=0.25), roster=lambda: [])
    assert live.vm.max_live_ratio == 0.25
    live.on_batch(_batch([_ev(n, "op.started", f"o-{n}", op_id=f"op-{n}", say="move redaction off the loop")
                          for n in range(1, 7)]))
    quarter, _ = _live_screen(rows=40)
    quarter.on_frame({"view": json.loads(json.dumps(live.snapshot()))})
    assert quarter.vm.max_live_ratio == 0.25
    half, _ = _live_screen(rows=40)
    half.show(dataclasses.replace(quarter.vm, max_live_ratio=0.5))
    assert len(quarter.toolbar().split("\n")) <= 40 * 0.25 < len(half.toolbar().split("\n")) <= 40 * 0.5


def test_the_backlog_count_reaches_the_hint_line():
    waiting = [4]
    live = cockpit_live.CockpitLive("v2", _policy(), clock=lambda: 100.0, wall=lambda: 5000.0, roster=lambda: [],
                                    backlog=lambda: waiting[0])
    assert live.refresh() and live.vm.backlog == 4
    live.vm = with_status(live.vm, expanded=True)
    assert "4 in backlog" in " ".join(text for line in render(live.vm, 120, now=5000.0) for _, text in line)
    waiting[0] = None                                                         # unread: the last count is kept
    live.refresh()
    assert live.vm.backlog == 4
    waiting[0] = 0
    assert live.refresh() and live.vm.backlog == 0
    assert cockpit_live.CockpitLive("v2", _policy(), roster=lambda: []).vm.backlog is None   # no source: not shown


def test_every_hint_style_has_a_theme_token():
    vm = with_status(_session(), hints=vmm.HintFacts(needs_you=1), agent_tree_min_ops=1, agent_cursor="o-84",
                     workers={"o-84": (vmm.ExecutionNode("w1", children=(vmm.ExecutionNode("w2"),)),)})
    styles = {style for line in render(vm, 120, now=1100.0) for style, _ in line}
    assert {"hint.alert", "agent.selected", "glyph.dim"} <= styles <= set(cockpit_screen.STYLE_TOKENS)


# -- waveform: this cockpit's audio scope on the same seam ----------------------------------------------


def _voice():
    return vmm.AudioScopeView(state=vmm.ACTIVE_VOICE, plane="system", levels=(0.2, 0.9) * 20)


def test_the_live_region_draws_this_terminals_scope_over_the_daemons_model():
    printed = []
    screen = cockpit_screen.Screen(printed.append, lambda: 100, rows=lambda: 40, clock=lambda: 1100.0,
                                   local=lambda vm: with_status(vm, audio_scope=_voice()))
    screen.show(_session())
    bar = screen.toolbar()
    assert "JARVIS" in bar and "[success]" in bar                            # Karen speaking, green
    assert screen.vm.audio_scope is None                                     # the daemon's model is untouched
    bare = cockpit_screen.Screen(printed.append, lambda: 100, rows=lambda: 40, clock=lambda: 1100.0)
    bare.show(_session())
    assert "JARVIS" not in bare.toolbar().split("\n")[-3]


def test_ov_lays_the_cockpits_own_scope_over_the_model(monkeypatch):
    from backend.core.ouroboros.cli import ov
    from backend.core.ouroboros.ui import scope_tracker
    monkeypatch.setattr(scope_tracker, "cockpit_tracker", lambda: SimpleNamespace(view=_voice))
    assert ov._with_cockpit_scope(CockpitViewModel()).audio_scope == _voice()
    monkeypatch.setattr(scope_tracker, "cockpit_tracker", lambda: SimpleNamespace(view=lambda: None))
    assert ov._with_cockpit_scope(CockpitViewModel()) == CockpitViewModel()
    monkeypatch.setattr(scope_tracker, "cockpit_tracker", lambda: 1 / 0)
    assert ov._with_cockpit_scope(CockpitViewModel()) == CockpitViewModel()
    monkeypatch.setattr(cockpit_mode, "resolve", lambda: ("v2", _policy()))
    assert ov._v2_screen(SimpleNamespace(width=80, height=24))._local is ov._with_cockpit_scope


@pytest.mark.parametrize("state, plane", [(vmm.ACTIVE_VOICE, "user"), (vmm.ACTIVE_VOICE, "system"),
                                          (vmm.LISTENING_QUIET, ""), (vmm.STREAM_UNAVAILABLE, "")])
def test_every_scope_style_has_a_theme_token(state, plane):
    vm = with_status(_session(), audio_scope=vmm.AudioScopeView(state=state, plane=plane, levels=(0.5,) * 8))
    styles = {style for line in render(vm, 120, now=1100.0) for style, _ in line}
    assert any(s.startswith("scope.") for s in styles) and styles <= set(cockpit_screen.STYLE_TOKENS)


def test_the_scope_travels_whole():
    vm = with_status(_session(), audio_scope=_voice())
    assert from_wire(json.loads(json.dumps(to_wire(vm)))) == vm


def test_a_spend_difference_exactly_at_the_tolerance_is_rounding(warned):
    live, _ = _diverging({"mode": "explore", "spend": 0.125, "ops": 1})
    live.policy = _policy(parity_spend_usd=0.125)                         # 0.25 - 0.125 == 0.125, exactly
    live.tick()
    assert live.health()["divergence_spend"] == 0 and warned == []


def test_the_op_count_checked_is_the_live_ops_not_the_finished_ones(warned):
    live, _ = _diverging({"mode": "explore", "spend": 0.25, "ops": 1})
    live.vm = fold(live.vm, [_ev(2, "op.started", "o-2"), _ev(3, "op.completed", "o-2")])
    live.tick()
    assert live.health()["divergence_ops"] == 0 and warned == []


def test_a_model_from_another_wire_version_is_refused_even_when_whole():
    wire = to_wire(_session())
    assert from_wire(wire) is not None
    wire["v"] = vmm.WIRE_VERSION + 1
    assert from_wire(wire) is None


def test_a_view_published_off_the_loop_is_sent_on_the_loops_thread(monkeypatch):
    import threading
    bridge, sent = _bridge_with(monkeypatch, {"a": SimpleNamespace(view=1)})
    threads = []
    monkeypatch.setattr(bridge, "_send", lambda w, data, kind: threads.append(threading.get_ident()))
    writer = object()
    bridge._clients, bridge._sessions = {writer}, {"a": writer}

    async def run():
        bridge._loop = asyncio.get_running_loop()
        await asyncio.to_thread(bridge.publish_view, {"v": 2})
        await asyncio.sleep(0.05)
        return threading.get_ident()
    loop_thread = asyncio.run(run())
    assert threads == [loop_thread]


def test_the_load_counts_only_live_ops():
    motion = _policy().motion                                               # full_load_ops = 2
    vm = fold(CockpitViewModel(), [_ev(1, "op.started", "o-1"), _ev(2, "op.started", "o-2"), _ev(3, "op.completed", "o-2")])
    assert cockpit_live.pulse_of(vm, {}, 0.0, motion).load == 0.5


def test_a_patch_without_a_model_is_refused_by_its_own_check(monkeypatch):
    patch = to_wire(echo(CockpitViewModel(), "a"), since=0)
    assert from_wire(patch, None) is None
    assert from_wire(dict(patch, appended="x"), CockpitViewModel()) is None   # a bad count is no model


def test_a_speaker_that_is_no_sense_arms_no_timer():
    wall = _Clock()
    live = cockpit_live.CockpitLive("shadow", _policy(), clock=_Clock(), wall=wall)
    live.on_batch(_batch([dict(_ev(1, "finding.opened", "f-1", who="Sight"), at=99.0),
                          dict(_ev(2, "finding.opened", "f-2", who="Nose"), at=98.0)]))
    live.refresh()
    assert live.snake_due() == pytest.approx(2.0)                         # Sight's light, not Nose's


def test_after_a_flush_an_ordinary_change_waits_for_the_rate_again():
    live, clock, _, _ = _live(max_hz=1)
    live.tick()
    clock.now += 0.1
    live.on_batch(_batch([_ev(1, "op.phase", "o-1")]))
    assert live.tick() is True
    clock.now += 0.1
    live.on_batch(_batch([_ev(2, "finding.opened", "f-1")]))
    assert live.tick() is False and live.due_in() > 0


def test_the_live_regions_elapsed_times_are_read_against_the_screens_clock():
    early, _ = _live_screen()
    late = cockpit_screen.Screen(lambda _l: None, lambda: 100, rows=lambda: 40, clock=lambda: 1700.0)
    for screen in (early, late):
        screen.show(_session())
    assert early.toolbar() != late.toolbar()


def test_an_op_without_a_pipeline_id_claims_no_worker_without_one():
    vm = fold(CockpitViewModel(), [_ev(1, "op.started", "o-1")])            # no op_id yet
    assert vm.live_ops[0].op_id == ""
    assert cockpit_live.workers_of(vm, [_Agent("w7", "")], 1000.0, 20.0) == {}


def test_a_hint_that_needs_the_operator_is_drawn_amber_and_a_chosen_agent_in_the_accent():
    from backend.core.ouroboros.ui.theme import Token
    assert cockpit_screen.markup([("hint.alert", "approve o-1")]) == f"[{Token.WARNING.value}]approve o-1[/]"
    assert cockpit_screen.markup([("agent.selected", "w1")]) == f"[{Token.ACCENT.value}]w1[/]"


# -- the tab's title (spec §15 feature 3) ----------------------------------------------------------------


def _titled(**given):
    said = []
    return cockpit_screen.Screen(lambda _l: None, lambda: 80, title=said.append, **given), said


def test_the_screen_names_the_tab_only_when_its_title_changes():
    screen, said = _titled()
    idle = dataclasses.replace(CockpitViewModel(), repo_root="/work/jarvis")
    busy = fold(idle, [_ev(1, "op.started", "o-1")])
    for vm in (idle, idle, busy, with_status(busy, draft="typing"), idle):
        screen.show(vm)
    assert said == ["O+V · jarvis", "O+V · jarvis · 1 job", "O+V · jarvis"]


def test_a_frame_from_the_daemon_names_the_tab_too():
    screen, said = _titled()
    waiting = with_status(dataclasses.replace(CockpitViewModel(), repo_root="/work/jarvis"),
                          hints=vmm.HintFacts(needs_you=2))
    assert screen.on_frame({"view": to_wire(waiting)}) is True
    assert said == ["● O+V · jarvis · 2 needs you"]


def test_a_screen_that_does_not_own_the_tab_names_nothing_and_a_failed_write_keeps_the_frame():
    plain = cockpit_screen.Screen(lambda _l: None, lambda: 80)
    plain.show(CockpitViewModel())                                  # no writer: nothing to call
    assert plain.vm == CockpitViewModel()
    broken = cockpit_screen.Screen(lambda _l: None, lambda: 80, title=lambda _t: 1 / 0)
    broken.show(echo(CockpitViewModel(), "hello"))
    assert broken.vm is not None and broken.printed == 1


def test_ov_names_its_own_tab_and_gives_it_back_once(monkeypatch):
    from backend.core.ouroboros.battle_test import repl_input_polish
    from backend.core.ouroboros.cli import ov
    monkeypatch.setattr(cockpit_mode, "resolve", lambda: ("v2", _policy()))
    monkeypatch.setattr(ov, "_render_markup_frame", lambda text, c: None)
    for _ in range(2):                                              # attached, then attached again
        screen = ov._v2_screen(SimpleNamespace(width=90, height=33))
    screen.show(dataclasses.replace(CockpitViewModel(), repo_root="/work/jarvis"))
    assert TITLES == ["O+V · jarvis"]
    assert ov.atexit.hooks == [repl_input_polish.clear_terminal_title]

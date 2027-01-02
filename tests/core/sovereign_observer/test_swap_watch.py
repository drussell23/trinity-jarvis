"""The swapping alarm: it says when the machine was writing a lot of memory out to swap while under
pressure. It changes no tier. In mode "hold" the verdict also asks O+V to start no new work meanwhile."""
from __future__ import annotations

import json
import mmap
from pathlib import Path

import pytest

from backend.core import policy_file
from backend.core.sovereign_observer import swap_watch as sw
from backend.core.sovereign_observer import verdict
from backend.core.sovereign_observer.observer import Observer
from backend.core.sovereign_observer.report import alarms, report
from backend.core.sovereign_observer.settings import parse

from .conftest import FakeBackend, policy_settings
from .test_observer_lifecycle import Clock, Rows, Script

STATE = policy_file.section("memory_sovereign")["state"]
SECTION = {"mode": "record", "swapouts_mb_s": 10, "window_s": 20, "clear_s": 30, "pressure_above": 1}
PAGES = 1024 * 1024 / mmap.PAGESIZE                             # pages in one MB, on this machine


def watch(*readings, section=None):
    """The changes said for (second, MB a second swapped out, pressure level)."""
    watching = sw.SwapWatch(sw.parse(section or SECTION))
    said = [(at, watching.observe({"swapouts_per_s": mb if mb is None else mb * PAGES, "pressure_level": level}, at))
            for at, mb, level in readings]
    return [(at, row) for at, row in said if row]


def test_it_is_said_once_when_the_average_over_the_window_passes_the_limit():
    (at, row), = watch((0, None, 2), (10, 20, 2), (20, 20, 2), (30, 20, 2))
    assert at == 20                                            # at 10 s: 20 MB/s for half the window is exactly 10
    assert row == {"kind": "alarm", "alarm": "swapping", "on": True, "swapouts_mb_s": 20.0, "pressure_level": 2,
                   "holds": False}


def test_a_rate_counts_only_for_the_part_of_its_time_that_is_in_the_window():
    assert watch((0, None, 2), (100, 9, 2)) == []              # 100 s of 9 MB/s is 9, not 45
    (at, row), = watch((0, None, 2), (15, 12, 2), (25, 4, 2), (30, 30, 2))
    assert (at, row["swapouts_mb_s"]) == (30, 12.5)            # 5 s of 12, 10 s of 4, 5 s of 30, over 20 s


def test_swapping_without_pressure_is_not_an_alarm_and_a_system_without_a_level_goes_by_the_rate():
    assert watch((0, None, 1), (20, 50, 1)) == []
    assert [row["pressure_level"] for _, row in watch((0, None, None), (20, 50, None))] == [None]


def test_a_system_that_does_not_count_swap_outs_never_alarms():
    assert watch((0, None, 2), (20, None, 2), (40, None, 2)) == []


def test_the_first_reading_has_no_time_behind_it_and_a_long_calm_says_nothing():
    assert watch((0, 999, 2)) == []
    assert watch((0, None, 2), (10, 0, 2), (40, 0, 2), (80, 0, 2)) == []


def test_figures_are_said_to_a_tenth_and_pages_are_this_machine_s():
    on, off = watch((0, None, 2), (20, 50000.16, 2), (40.26, 0, 2), (75, 0, 2))
    assert on[1]["swapouts_mb_s"] == 50000.2 and off[1]["lasted_s"] == 20.3


def test_it_ends_after_a_whole_quiet_spell_and_says_how_long_the_swapping_went_on():
    found = watch((0, None, 2), (20, 50, 2), (40, 0, 2), (69, 0, 2), (70, 0, 2), (80, 0, 2))
    assert [(at, row["on"]) for at, row in found] == [(20, True), (70, False)]
    assert found[1][1]["lasted_s"] == 20.0


def test_swapping_again_before_the_quiet_spell_is_over_is_the_same_alarm():
    found = watch((0, None, 2), (20, 50, 2), (40, 0, 2), (60, 50, 2), (80, 0, 2), (109, 0, 2), (110, 0, 2), (130, 50, 2))
    assert [(at, row["on"]) for at, row in found] == [(20, True), (110, False), (130, True)]


@pytest.mark.parametrize("change", [{"mode": "act"}, {"mode": None}, {"swapouts_mb_s": 0}, {"window_s": "15"},
                                    {"clear_s": True}, {"clear_s": -1}, {"pressure_above": None}])
def test_a_section_that_does_not_hold_is_refused_and_named(change):
    with pytest.raises(ValueError, match=f"swapping.{next(iter(change))}"):
        sw.parse({**SECTION, **change})


def test_off_or_absent_watches_nothing():
    assert sw.parse(None) is None and sw.parse({**SECTION, "mode": "off"}) is None
    assert sw.parse({**SECTION, "mode": False}) is None        # a bare off in YAML


def test_a_section_that_is_not_a_mapping_is_refused():
    with pytest.raises(ValueError, match="^memory_sovereign.state.swapping is not a mapping$"):
        sw.parse("record")


def test_the_shipped_policy_holds_new_work_and_a_wrong_one_stops_the_observer_at_its_settings(tmp_path):
    assert sw.parse(STATE["swapping"]) is not None and STATE["swapping"]["mode"] == "hold"
    raw = {**policy_file.section("memory_sovereign")["observer"],
           "state": {**STATE, "swapping": {**SECTION, "window_s": 0}}}
    with pytest.raises(ValueError, match="swapping.window_s"):
        parse(raw, out_dir=str(tmp_path), lock_path=str(tmp_path / "l"))


def _run(tmp_path, swapping):
    """The observer over a machine that swaps heavily at every sample."""
    clock, b, rows = Clock(), FakeBackend(), Rows()
    b.add(100, 1, ["/r/unified_supervisor.py"], footprint_mb=500)
    b.boot_session, count, calm = (lambda: "boot-x"), [0], b.memory

    def memory():
        count[0] += 10 ** 9
        return {**calm(), "free_mb": 9000.0, "inactive_mb": 0.0, "speculative_mb": 0.0, "available_mb": 9000.0,
                "swap_used_mb": 7.0, "pressure_level": 2,
                "counters": {"pageins": 0, "pageouts": 0, "swapins": 0, "swapouts": count[0]}}
    b.memory, b.watch = memory, Script(clock, [set(), set(), {"exit"}])
    state = {**{k: v for k, v in STATE.items() if k != "swapping"}, **({"swapping": swapping} if swapping else {})}
    s = policy_settings(tmp_path, roles={"kernel": "unified_supervisor"}, readings=("procs", "system"),
                        postmortem_tail_s=0.5, state=state, state_path=str(tmp_path / "state.json"))
    Observer(s, b, rows, kernel_pid=100, clock=clock, pause=clock.pause).run()
    return rows.rows, verdict.decode((tmp_path / "state.json").read_text())


def test_recorded_only_the_verdict_everyone_reads_is_unchanged(tmp_path):
    (tmp_path / "a").mkdir(), (tmp_path / "b").mkdir()
    rows, state = _run(tmp_path / "a", {**SECTION, "window_s": 0.01})
    found, = [row for row in rows if row["kind"] == "alarm"]
    assert found["on"] and "mono_ns" in found and json.dumps(found)
    without, plain = _run(tmp_path / "b", None)
    assert not [row for row in without if row["kind"] == "alarm"]
    assert state.pressure_tier == plain.pressure_tier == STATE["calm_tier"] and state.reclaim_directives == []


def test_a_sample_whose_memory_reading_failed_raises_no_alarm_and_ends_nothing(tmp_path):
    s = policy_settings(tmp_path, state={**STATE, "swapping": SECTION})
    watching = Observer(s, FakeBackend(), Rows())
    assert watching._alarms({"procs": []}, 1.0) == [] and watching._alarms({"system": {}}, 2.0) == []


def test_the_report_lists_each_alarm_and_whether_new_work_was_held():
    def row(at, on, **more):
        return {"kind": "alarm", "alarm": "swapping", "mono_ns": at * 10 ** 9, "on": on, "swapouts_mb_s": 33.0,
                "pressure_level": 2, **more}
    rows = [{"kind": "sample", "why": "first"}, {"kind": "sample", "why": "calm", "mono_ns": 5 * 10 ** 9, "since_s": 0.0}, row(7, True),
            row(50, False, lasted_s=12.0), row(65, True, holds=True)]
    lines = [line.split() for line in alarms(rows).splitlines()]
    assert ["2.0", "12.0", "33.0", "2", "no"] in lines and ["60.0", "-", "33.0", "2", "yes"] in lines
    assert len(lines) == len(alarms([rows[1], row(7, True)]).splitlines()) + 1       # an end is not a line
    for words in ("Swapping alarms", "began s", "lasted s", "MB/s", "level", "new work held"):
        assert words in alarms(rows)
    assert alarms([rows[1], row(100005, True)]).split()[-5] == "100000.0"
    assert alarms(rows) in report(rows, "x")
    assert "nothing recorded" in alarms([]) and "nothing recorded" in alarms(rows[2:])


# -- mode "hold" ----------------------------------------------------------------------------------------------

HOLD = {**SECTION, "mode": "hold"}


def _swap(watching, at, mb):
    return watching.observe({"swapouts_per_s": None if mb is None else mb * PAGES, "pressure_level": 2}, at)


def test_new_work_is_held_exactly_while_the_alarm_is_on():
    watching = sw.SwapWatch(sw.parse(HOLD))
    assert watching.directives() == [] and _swap(watching, 0, 50) is None and watching.directives() == []
    assert _swap(watching, 20, 50)["holds"] is True
    assert watching.directives() == [{"action": verdict.HOLD_NEW_WORK, "tier": 2, "why": sw.WHY}]
    _swap(watching, 45, 0)
    assert watching.directives()                                            # quiet, but not for long enough yet
    assert _swap(watching, 75, 0)["on"] is False and watching.directives() == []


def test_recording_only_asks_nobody_for_anything():
    watching = sw.SwapWatch(sw.parse(SECTION))
    _swap(watching, 0, 50)
    assert _swap(watching, 20, 50)["holds"] is False and watching.directives() == []


def test_a_hold_rests_on_a_reading_not_on_the_lack_of_one():
    watching = sw.SwapWatch(sw.parse(HOLD))
    _swap(watching, 0, 50), _swap(watching, 20, 50)
    assert _swap(watching, 25, None) is None and watching.directives() == []
    _swap(watching, 30, 50)
    assert watching.directives()


def test_the_verdict_carries_the_hold_and_the_same_tier(tmp_path):
    rows, state = _run(tmp_path, {**HOLD, "window_s": 0.01})
    assert [row["holds"] for row in rows if row["kind"] == "alarm"] == [True]
    assert state.pressure_tier == STATE["calm_tier"] and verdict.held(state) == sw.WHY


@pytest.mark.parametrize("directives", [[], [{"action": "stop", "tier": 3, "why": "idle"}], ["hold_new_work"], [{}]])
def test_any_other_directive_holds_nothing(directives):
    fixture = json.loads((Path(__file__).parents[2] / "fixtures/sovereign_state/v1.json").read_text())
    assert verdict.held(verdict.decode(json.dumps({**fixture, "reclaim_directives": directives}))) == ""


def test_no_verdict_holds_nothing_and_a_hold_without_its_reason_is_still_one():
    fixture = json.loads((Path(__file__).parents[2] / "fixtures/sovereign_state/v1.json").read_text())
    bare = {**fixture, "reclaim_directives": [{"action": "stop"}, {"action": "hold_new_work"}]}
    assert verdict.held(None) == "" and verdict.held(verdict.decode(json.dumps(bare))) == "hold_new_work"


def test_it_says_how_long_the_machine_has_been_swapping_and_not_how_long_the_alarm_is_on():
    watch = sw.SwapWatch(sw.Rules(swapouts_mb_s=1e-9, window_s=1, clear_s=3, pressure_above=1, holds=True))
    said = []
    for at, rate in enumerate((0, 9, 9, 0, 9, 0, 0, 0, 0)):
        watch.observe({"swapouts_per_s": rate, "pressure_level": 2}, at)
        said.append(watch.hot_s())
    assert said == [None, 0, 1, None, 3, None, None, None, None]


def test_swap_outs_that_are_no_longer_counted_are_not_swapping():
    watch = sw.SwapWatch(sw.Rules(swapouts_mb_s=1e-9, window_s=1, clear_s=3, pressure_above=1, holds=True))
    assert watch.hot_s() is None
    for at in (0, 1):
        watch.observe({"swapouts_per_s": 9, "pressure_level": 2}, at)
    assert watch.hot_s() == 0
    watch.observe({"pressure_level": 2}, 2)
    assert watch.hot_s() is None

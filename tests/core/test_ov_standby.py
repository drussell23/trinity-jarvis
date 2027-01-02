"""O+V standby, watch only (Memory Sovereign A7, spec of 2026-12-26, PR 2).

Nothing here stops or starts O+V. The kernel marks what O+V was granted and
when it worked in the memory recording; the report replays a recording and
says when O+V would have gone on standby, and when it would have come back.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List

import pytest

from backend.core import ov_standby as st
from backend.core import policy_file
from backend.core.sovereign_observer import launch, protocol
from backend.core.sovereign_observer.report import stages
from tests.core.test_ov_sibling import POLICY, sleeper, world  # noqa: F401 -- the sibling's own fixture
from tests.core.test_ov_work_burst import LeasingBroker, by_hand  # noqa: F401

S = 1_000_000_000
SHIPPED = policy_file.section                                               # the fixture `world` puts a stand-in in its place
STATE = {"file_name": "x.json", "lease_missed_samples": 3, "stale_posture": "DEGRADED_STALE", "calm_tier": "GREEN",
         "headroom_terms": {"darwin": ["free_mb"], "linux": ["free_mb"], "win32": ["free_mb"]},
         "tiers": [{"name": "HIGH", "enter_below_mb": 1500, "exit_above_mb": 2500},
                   {"name": "CRITICAL", "enter_below_mb": 700, "exit_above_mb": 1200}],
         "min_dwell_s": 2, "ewma_alpha": 0.3, "attack_mb_s": 100000, "busy_wait_ms": 1}
RULES = st.Rules(mode="observe", enter_at="CRITICAL", roles=("ov_engine", "aegis"), headroom=1.25, cooldown_s=60,
                 idle_tried_s=(10.0, 60.0))


def sample(at: int, free: float, ov: float = 0, held: float = 0, extra: float = 0) -> Dict[str, Any]:
    procs = [{"pid": 1, "role": "kernel", "footprint_mb": 2000, "resident_mb": 500}]
    if ov:
        procs += [{"pid": 2, "role": "ov_engine", "footprint_mb": ov, "resident_mb": held},
                  {"pid": 3, "role": "ov_engine/python3", "footprint_mb": extra, "resident_mb": 0},
                  {"pid": 4, "role": "ov_engines", "footprint_mb": 9999, "resident_mb": 9999}]
    return {"kind": "sample", "mono_ns": at * S, "procs": procs, "system": {"free_mb": free}}


def marked(at: int, *facts: Any) -> Dict[str, Any]:
    return {"kind": "marker", "mono_ns": at * S, "at_mono_ns": at * S, "stage": st.stage(*facts)}


def replay(rows: List[Dict[str, Any]], rules: st.Rules = RULES) -> st.Replay:
    return st.replay(rows, rules, STATE, calm_interval_s=10)


# -- what a recording says ------------------------------------------------------------------------------

def test_a_reading_joins_what_o_v_holds_with_what_it_was_granted_and_whether_it_worked():
    rows = [marked(1, "granted", 800), marked(3, "working", 1), sample(2, 5000, 600, 400, 50), sample(4, 5000, 900, 500)]
    first, second = replay(rows).readings
    assert (first.charged_mb, first.resident_mb, first.granted_mb, first.working) == (650, 400, 800, None)
    assert (second.charged_mb, second.resident_mb, second.granted_mb, second.working) == (900, 500, 800, True)
    assert first.tier == "GREEN" and first.headroom_mb == 5000


def test_a_sample_without_its_processes_or_its_memory_is_not_a_reading():
    bare = [{"kind": "sample", "mono_ns": S, "procs": []}, {"kind": "sample", "mono_ns": S, "system": {"free_mb": 1}},
            {"kind": "sample", "mono_ns": S, "procs": [], "system": {}}, {"kind": "session_start"}]
    assert replay(bare).readings == []


def test_a_mark_of_something_else_or_not_a_number_is_passed_over():
    rows = [{"kind": "marker", "at_mono_ns": 0, "stage": "initializing"}, {"kind": "marker", "at_mono_ns": 0, "stage": "ov:granted:x"},
            {"kind": "marker", "at_mono_ns": 0, "stage": "ov:granted"}, {"kind": "marker", "at_mono_ns": 0, "stage": "tv:granted:7"}, sample(1, 5000, 10)]
    assert replay(rows).readings[0].granted_mb is None


# -- when it would have gone, and come back ----------------------------------------------------------------

def test_at_the_tier_it_would_drain_to_the_next_quiet_moment_and_come_back_when_it_fits():
    rows = [marked(0, "working", 1), sample(1, 5000, 1000), sample(2, 600, 1000), sample(3, 600, 1000),
            marked(4, "working", 0), sample(5, 600, 1000), sample(6, 1400, 1000), sample(7, 1500, 1000)]
    cycle, = replay(rows).cycles
    assert (cycle.why, cycle.at_ns, cycle.charged_mb, cycle.safe_after_s) == (st.CRITICAL_MEMORY, 2 * S, 1000, 3.0)
    # Gone, it leaves 1,000 MB more free; back, it needs 1,250 and the exit band of 1,200 left: 2,450 in all.
    assert cycle.back_after_s == 5.0


def test_one_that_never_reached_a_quiet_moment_or_never_fitted_again_says_so():
    busy = replay([marked(0, "working", 1), sample(1, 600, 1000), sample(2, 600, 1000)]).cycles
    assert [(c.safe_after_s, c.back_after_s) for c in busy] == [(None, None)]
    full = replay([sample(1, 600, 1000), sample(2, 600, 1000)]).cycles
    assert [(c.safe_after_s, c.back_after_s) for c in full] == [(0.0, None)]


def test_it_is_not_back_before_it_was_safe_to_go_and_an_exact_fit_is_a_fit():
    rows = [marked(0, "working", 1), sample(1, 600, 1000), sample(2, 9000, 1000), marked(3, "working", 0),
            sample(3, 1449, 1000), sample(4, 1450, 1000), sample(5, 9000, 1000)]
    assert [(c.safe_after_s, c.back_after_s) for c in replay(rows).cycles] == [(2.0, 3.0)]


def test_it_may_fit_again_at_the_very_moment_it_is_safe_to_go():
    rows = [marked(0, "working", 1), sample(1, 600, 1000), marked(2, "working", 0), sample(2, 9000, 1000)]
    assert [(c.safe_after_s, c.back_after_s) for c in replay(rows).cycles] == [(1.0, 1.0)]


def test_one_critical_stretch_is_one_cycle_whenever_o_v_came_or_went_in_it():
    came_late = replay([sample(1, 600), sample(2, 600, 1000), sample(3, 600, 1000)]).cycles
    assert [c.at_ns for c in came_late] == [2 * S]
    went_and_came = replay([sample(1, 600, 1000), sample(2, 600), sample(3, 600, 1000)]).cycles
    assert [c.at_ns for c in went_and_came] == [S]


def test_without_o_v_nothing_would_have_gone():
    assert replay([sample(1, 100), sample(2, 100)]).cycles == []


def test_holding_more_than_granted_is_counted_apart_and_never_called_critical():
    rows = [sample(0, 5000, 900), marked(1, "granted", 800), sample(2, 5000, 800), sample(3, 5000, 801), sample(5, 5000, 950),
            sample(6, 5000, 700), sample(8, 5000, 900)]
    found = replay(rows)
    assert found.cycles == []
    assert [(o.at_ns, o.lasted_s, o.most_over_mb) for o in found.over] == [(3 * S, 3.0, 150), (8 * S, 0.0, 100)]


def test_a_stretch_over_the_grant_that_the_recording_cuts_off_lasts_to_its_end():
    found = replay([marked(0, "granted", 800), sample(1, 5000, 800.5), sample(4, 5000, 800.5)])
    assert found.over == [st.Over(S, 3.0, 0.5)]
    again = replay([marked(0, "granted", 800), sample(1, 5000, 950), sample(2, 5000, 10), sample(3, 5000, 800.5)])
    assert [o.most_over_mb for o in again.over] == [150, 0.5]              # each stretch has its own most
    assert replay([sample(1, 5000, 900)]).over == []                       # no grant known: nothing is over it


def test_the_cooldown_is_what_keeps_cycles_apart():
    swing = [row for n in range(6) for row in (sample(10 * n + 1, 600, 1000), sample(10 * n + 2, 3000, 1000),
                                               sample(10 * n + 6, 3000, 1000), sample(10 * n + 9, 3000, 1000))]
    found = replay(swing)
    assert (len(found.cycles), found.cycles_with_cooldown) == (6, 1)
    assert replay(swing, RULES._replace(cooldown_s=20)).cycles_with_cooldown == 3


# -- the report ----------------------------------------------------------------------------------------------

def test_the_report_says_each_figure_and_that_it_is_an_estimate():
    rows = [marked(0, "granted", 800), sample(1, 5000, 900, 300), sample(2, 600, 1000, 400), sample(3, 1500, 1000, 400), sample(200, 5000), sample(361, 600, 500)]
    assert st.say(replay(rows), "a.jsonl", RULES) == (
        "a.jsonl: O+V ran in 4 of 5 readings\n"
        "  most charged 1000 MB (resident 400 MB then)\n"
        "  most granted 800 MB; over its grant: 1 time(s), 199 s in all, by up to 200 MB\n"
        "  would have gone on standby 2 time(s) at CRITICAL (2 with the 60 s cooldown); an estimate:\n"
        "    at 0.0 min, freeing 1000 MB: safe to stop after 0 s, back after 1 s\n"
        "    at 6.0 min, freeing 500 MB: safe to stop after 0 s, back never in this recording\n"
        "  whether it worked was not recorded\n")


def test_a_grant_never_exceeded_is_said_as_none_over():
    said = st.say(replay([marked(0, "granted", 800), sample(1, 5000, 10)]), "a.jsonl", RULES)
    assert "over its grant: 0 time(s), 0 s in all, by up to 0 MB" in said


def test_a_recording_with_no_o_v_in_it_says_only_that():
    assert st.say(replay([sample(1, 5000)]), "a.jsonl", RULES) == "a.jsonl: O+V did not run\n"


def test_an_old_recording_without_marks_says_the_grant_is_not_known():
    assert "its grant was not recorded" in st.say(replay([sample(1, 5000, 10)]), "a.jsonl", RULES)


def test_the_command_reads_the_shipped_policy_and_each_file(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(policy_file, "section", SHIPPED)
    path = tmp_path / "one.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in [sample(1, 5000, 10)]) + "\ntorn")
    assert st.main([str(path), str(path)]) == 0
    assert capsys.readouterr().out.count("one.jsonl") == 2
    assert st.main([]) == 2
    assert "CAPTURE" in capsys.readouterr().err


def test_the_swapping_alarm_is_replayed_and_counted_apart_from_standby():
    watched = {**STATE, "swapping": {"mode": "record", "swapouts_mb_s": 1, "window_s": 1, "clear_s": 5, "pressure_above": 1}}

    def swaps(at, rate, ov):
        row = sample(at, 5000, ov)
        row["system"].update({"swapouts_per_s": rate, "pressure_level": 2})
        return row
    rows = [swaps(1, None, 0), swaps(2, 10 ** 6, 1000), swaps(4, 0, 1000), swaps(9, 0, 1000), swaps(20, 10 ** 6, 0),
            marked(21, "working", 0), {"kind": "sample", "mono_ns": 22 * S, "procs": []}, {"kind": "session_end"}]
    del rows[4]["procs"]                                                   # its list of processes failed
    found = st.replay(rows, RULES, watched, calm_interval_s=10)
    assert found.swapping == [st.Swapping(2 * S, 2.0, 1000), st.Swapping(20 * S, None, 0)] and found.cycles == []
    assert st.say(found, "a.jsonl", RULES).endswith("  swapping alarm: 2 time(s), 1 with O+V running\n")
    assert replay(rows).swapping is None and "swapping" not in st.say(replay(rows), "a.jsonl", RULES)


# -- the policy ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("change", [{"mode": "act"}, {"mode": None}, {"enter_at_tier": ""}, {"enter_at_tier": 3}, {"counted_roles": []},
                                    {"counted_roles": "ov_engine"}, {"counted_roles": [""]}, {"counted_roles": [3]}])
def test_rules_that_do_not_hold_are_refused_and_named(monkeypatch, change):
    section = json.loads(json.dumps(POLICY))
    section["standby"].update({"mode": "observe", "enter_at_tier": "CRITICAL", "counted_roles": ["ov_engine"], "idle_tried_s": [60], **change})
    with pytest.raises(ValueError, match=f"standby.{next(iter(change))}"):
        st.rules(section)


def test_the_shipped_policy_only_watches_and_counts_the_engine_and_what_it_starts():
    found = st.rules(SHIPPED("ov_sibling"))
    assert found.mode == "observe" and found.enter_at == "CRITICAL" and "ov_engine" in found.roles
    assert found.enter_at in [t["name"] for t in SHIPPED("memory_sovereign")["state"]["tiers"]]


def test_a_bare_off_in_yaml_is_off():
    section = json.loads(json.dumps(POLICY))
    section["standby"].update({"mode": False, "enter_at_tier": "CRITICAL", "counted_roles": ["ov_engine"], "idle_tried_s": [60]})
    assert st.rules(section) == st.Rules("off", "CRITICAL", ("ov_engine",), 1.25, 0.0, (60.0,))


# -- the marks -----------------------------------------------------------------------------------------------

def test_every_mark_is_one_the_recorder_can_carry_and_the_report_reads_back():
    for facts in (("granted", 4315.6), ("working", True), ("working", 0)):
        line = protocol.mark_line(st.stage(*facts), 5)
        assert line is not None
        name, _ = protocol.parse_mark(line.strip())                         # type: ignore[misc]
        assert st.fact(name) == (facts[0], float(int(facts[1])))


def test_o_v_marks_are_not_boot_stages():
    rows = [{"kind": "marker", "stage": "initializing", "at_mono_ns": S}, marked(2, "granted", 5), sample(3, 5000)]
    assert "initializing" in stages(rows) and "granted" not in stages(rows)


@pytest.fixture
def marks(monkeypatch):
    made: List[str] = []
    monkeypatch.setattr(launch, "mark", lambda stage: made.append(stage) or True)
    return made


@pytest.mark.parametrize("mode", ["observe", "off"])
def test_the_kernel_marks_each_change_of_grant_and_work_only_while_it_watches(world, marks, by_hand, monkeypatch, mode):  # noqa: F811
    import asyncio

    from backend.core import ov_sibling as ovs
    world["policy"]["standby"].update({"mode": mode, "enter_at_tier": "CRITICAL", "counted_roles": ["ov_engine"], "idle_tried_s": [60]})
    world["broker"] = LeasingBroker()
    monkeypatch.setattr(ovs, "tree_rss", lambda pid: 1200 * 1024 * 1024)
    started = sleeper()

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        await sibling.burst_to(True)
        await sibling.burst_to(True)                                       # nothing changed: no mark
        await sibling.measure()
        await sibling.burst_to(False)
        await sibling.stop()
    asyncio.run(go())
    for proc in started.procs:
        proc.wait()
    wanted = ["ov:granted:800", "ov:working:1", "ov:granted:1100", "ov:granted:1200", "ov:working:0", "ov:granted:900",
              "ov:granted:1200", "ov:granted:0"]
    assert marks == (wanted if mode == "observe" else [])


# -- idle stretches ------------------------------------------------------------------------------------------

def _idle_recording() -> List[Dict[str, Any]]:
    """O+V runs from 0 to 100 s: idle 10-40 s, works 40-50 s, idle 50-58 s, works, and is idle from 70 s on."""
    rows = [sample(at, 9000, 1000 if at < 20 else 600) for at in range(0, 100, 10)] + [sample(58, 9000, 600)]
    return rows + [marked(9, "working", 0), marked(39, "working", 1), marked(49, "working", 0),
                   marked(57, "working", 1), marked(69, "working", 0), sample(100, 9000)]


def test_each_stretch_without_work_is_found_with_what_o_v_was_charged_in_it():
    found = replay(_idle_recording()).idle
    assert found is not None
    assert [(i.at_ns // S, i.lasted_s) for i in found] == [(10, 30), (50, 8), (70, 30)]
    assert found[0].charged == ((0, 10, 1000), (10, 10, 600), (20, 10, 600))


def test_closing_after_a_quiet_spell_counts_only_what_comes_after_it():
    short, long = replay(_idle_recording()).away
    assert short == st.Away(10.0, 2, 40.0, 600.0) and long == st.Away(60.0, 0, 0.0, 0.0)
    assert st._away(replay(_idle_recording()).idle, 5.0) == st.Away(5.0, 3, 53.0, pytest.approx((5 * 1000 + 48 * 600) / 53))
    assert st._away(replay(_idle_recording()).idle, 30.0).times == 0               # work came just then: it stayed


def test_time_nobody_marked_is_not_called_idle():
    result = replay([sample(at, 9000, 500) for at in (1, 20, 40)])
    assert result.idle is None and result.away == []
    assert "whether it worked was not recorded" in st.say(result, "x", RULES)
    late = replay([sample(1, 9000, 500), sample(20, 9000, 500), sample(40, 9000, 500), marked(15, "working", 0)])
    assert [(i.at_ns // S, i.lasted_s) for i in late.idle] == [(20, 20)]


def test_an_o_v_that_is_gone_is_not_idle():
    rows = [marked(0, "working", 0), sample(1, 9000, 500), sample(11, 9000), sample(21, 9000), sample(31, 9000, 500)]
    assert [(i.at_ns // S, i.lasted_s) for i in replay(rows).idle] == [(1, 10), (31, 0)]


def test_the_report_says_how_long_it_idled_and_what_closing_would_have_freed():
    said = st.say(replay(_idle_recording()), "x", RULES)
    lines = ["  idle (no job working): 3 time(s), 1.1 min in all, the longest 0.5 min",
             "    closed after 10 s without work: 2 time(s), 0.7 min away, 600 MB freed on average",
             "    closed after 60 s without work: 0 time(s), 0.0 min away, 0 MB freed on average"]
    assert said.splitlines()[-3:] == lines
    hours = replay(_idle_recording())._replace(idle=[st.Idle(0, 36000, ())], away=[st.Away(60, 1, 35940, 700)])
    assert st.say(hours, "x", RULES).splitlines()[-2:] == [
        "  idle (no job working): 1 time(s), 600.0 min in all, the longest 600.0 min",
        "    closed after 60 s without work: 1 time(s), 599.0 min away, 700 MB freed on average"]
    always = st.say(replay([marked(0, "working", 1), sample(1, 9000, 500)]), "x", RULES)
    assert "  idle (no job working): 0 time(s), 0.0 min in all, the longest 0.0 min" in always


@pytest.mark.parametrize("value", [None, [], 60, [0], [True], ["60"], [60, -1]])
def test_idle_limits_that_do_not_hold_are_refused(value):
    section = {**SHIPPED("ov_sibling")}
    section["standby"] = {**section["standby"], "idle_tried_s": value}
    with pytest.raises(ValueError, match="^standby.idle_tried_s is a list of seconds above 0$"):
        st.rules(section)


def test_the_shipped_policy_tries_idle_limits_and_closes_nothing():
    found = st.rules(SHIPPED("ov_sibling"))
    assert found.mode == st.OBSERVE and len(found.idle_tried_s) >= 2
    assert st._idle_tried([0.5]) == (0.5,)


def test_a_mark_made_after_it_had_gone_says_nothing_of_the_time_it_ran():
    assert replay([sample(1, 9000, 500), marked(5, "working", 0), sample(10, 9000)]).idle is None

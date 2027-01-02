"""The order JARVIS lets go in when memory runs short, watch only (spec of 2027-01-01, build step 1).

Nothing here stops or frees anything: the table is checked against the operator's tier0 zone, and a replay says when
each step would have been on in a recording.
"""
from __future__ import annotations

import ast
import copy
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from backend.core import policy_file, shed_ladder as sl, sovereign_state
from backend.core.ouroboros.governance import protected_zones
from backend.core.sovereign_observer import swap_watch

S = 1_000_000_000
STATE = sovereign_state.parse(
    {"file_name": "x.json", "lease_missed_samples": 3, "stale_posture": "STALE", "calm_tier": "GREEN",
     "headroom_terms": {"here": ["free_mb", "spare_mb"]}, "min_dwell_s": 2, "ewma_alpha": 0.3, "attack_mb_s": 1e9, "busy_wait_ms": 1,
     "tiers": [{"name": "LOW", "enter_below_mb": 3000, "exit_above_mb": 4000},
               {"name": "HIGH", "enter_below_mb": 1500, "exit_above_mb": 2500},
               {"name": "CRITICAL", "enter_below_mb": 700, "exit_above_mb": 1200}]}, 10, "here")
SWAP = swap_watch.Rules(swapouts_mb_s=1e-9, window_s=1, clear_s=1, pressure_above=1, holds=True)
ZONE = ("ear", "wall")
POLICY: Dict[str, Any] = {
    "memory_sovereign": {"judges": {"embedder": {"shed_at_tier": "HIGH"}}, "ladder": {
        "tier0_roles": {"ear": ["audiod"], "wall": ["aegis", "kernel"]},
        "steps": {"ov": {"tier": 3, "how": "end", "roles": ["ov_engine"], "at": "CRITICAL"},
                  "embedder": {"tier": 2, "how": "end", "roles": ["embedder"],
                               "at_from": "memory_sovereign.judges.embedder.shed_at_tier"},
                  "new_work": {"tier": 2, "how": "wait", "roles": ["ov_engine"], "at": "HIGH", "swapping_after_s": 0},
                  "models": {"tier": 1, "how": "release", "roles": ["kernel"], "at": "LOW", "swapping_after_s": 0}}}}}


def policy(step: str = "ov", drop: Optional[str] = None, **changes: Any) -> Dict[str, Any]:
    out = copy.deepcopy(POLICY)
    row = out["memory_sovereign"]["ladder"]["steps"].setdefault(step, {})
    row.update(changes)
    row.pop(drop, None)
    return out


def steps(found: Dict[str, Any] = POLICY) -> List[sl.Step]:
    return sl.parse(found, ZONE, STATE)


# ------------------------------------------------------------------ the table
def test_the_table_is_read_first_to_go_first():
    assert steps() == [sl.Step("models", 1, "release", "LOW", 1, 0, ("kernel",)),
                       sl.Step("embedder", 2, "end", "HIGH", 2, None, ("embedder",)),
                       sl.Step("new_work", 2, "wait", "HIGH", 2, 0, ("ov_engine",)),
                       sl.Step("ov", 3, "end", "CRITICAL", 3, None, ("ov_engine",))]


@pytest.mark.parametrize("changes, said", [
    ({"tier": 4}, "tier is one of"), ({"tier": 0}, "tier is one of"), ({"tier": True}, "tier is one of"),
    ({"how": "pause"}, "how one of"), ({"swapping_after_s": -1}, "swapping_after_s is"), ({"swapping_after_s": True}, "swapping_after_s is"),
    ({"swapping_after_s": "60"}, "swapping_after_s is"), ({"swapping": True}, "key no row has"),
    ({"at": "GREEN"}, "above the calm one"), ({"at": "PURPLE"}, "PURPLE"), ({"at": 3}, "names no tier"),
    ({"at_from": "memory_sovereign.judges.embedder.shed_at_tier"}, "needs one of at and at_from"),
    ({"roles": []}, "needs a role"), ({"roles": "ov_engine"}, "roles is not a list"),
    ({"roles": [""]}, "roles is not a list"), ({"roles": [1]}, "roles is not a list"), ({"mb": 9}, "key no row has")])
def test_a_row_that_does_not_hold_is_refused_by_name(changes, said):
    with pytest.raises(ValueError, match=said) as caught:
        steps(policy(**changes))
    assert "ov" in str(caught.value) or "PURPLE" in str(caught.value)


@pytest.mark.parametrize("key", ["at", "roles", "tier", "how"])
def test_a_row_with_something_missing_is_refused(key):
    with pytest.raises(ValueError):
        steps(policy(drop=key))


@pytest.mark.parametrize("line", ["memory_sovereign.judges.gone.shed_at_tier", "memory_sovereign.judges.embedder",
                                  "memory_sovereign.judges.embedder.shed_at_tier.deeper", ""])
def test_a_row_that_points_at_a_policy_line_that_is_not_there_is_refused(line):
    with pytest.raises(ValueError, match="names no tier"):
        steps(policy("embedder", at_from=line))


@pytest.mark.parametrize("row", [None, "HIGH", ["at"]])
def test_a_row_that_is_no_row_is_refused(row):
    found = policy()
    found["memory_sovereign"]["ladder"]["steps"]["ov"] = row
    with pytest.raises(ValueError, match="ov is not a row"):
        steps(found)


def test_what_is_wrong_is_said_with_its_place_in_the_policy():
    with pytest.raises(ValueError, match=r"^memory_sovereign\.ladder\.steps\.ov\.roles is not"):
        steps(policy(roles=3))
    found = policy()
    found["memory_sovereign"]["ladder"]["tier0_roles"]["wall"] = 3
    with pytest.raises(ValueError, match=r"^memory_sovereign\.ladder\.tier0_roles\.wall is not"):
        steps(found)


def test_a_step_never_goes_before_one_of_a_lower_tier():
    with pytest.raises(ValueError, match="^a step goes before one of a lower tier$"):
        steps(policy("ov", at="LOW"))


@pytest.mark.parametrize("role", ["audiod", "aegis", "kernel"])
def test_a_process_that_holds_something_of_tier_0_is_never_ended(role):
    with pytest.raises(ValueError, match="never let go"):
        steps(policy("ov", roles=["ov_engine", role]))
    assert steps(policy("models", roles=[role]))                # something inside it may be released


def test_a_step_may_not_carry_a_tier_0_name():
    with pytest.raises(ValueError, match="ear is tier0"):
        steps(policy("ear", tier=3, how="release", roles=["sight"], at="CRITICAL"))


@pytest.mark.parametrize("placed", [None, {}, {"ear": ["audiod"]}, {"ear": ["audiod"], "wall": ["aegis"], "more": ["x"]},
                                    {"ear": ["audiod"], "wall": "aegis"}])
def test_every_tier_0_component_is_placed_and_no_other(placed):
    found = policy()
    found["memory_sovereign"]["ladder"]["tier0_roles"] = placed
    with pytest.raises(ValueError, match="tier0_roles"):
        steps(found)


def test_with_no_tier_0_zone_there_is_no_table():
    found = policy()
    found["memory_sovereign"]["ladder"]["tier0_roles"] = {}
    with pytest.raises(ValueError, match="tier0_roles"):
        sl.parse(found, (), STATE)


@pytest.mark.parametrize("section", [{}, {"memory_sovereign": None}, {"memory_sovereign": {"ladder": None}},
                                     {"memory_sovereign": {"ladder": {"steps": {}}}}, {"memory_sovereign": {"ladder": {"steps": []}}},
                                     {"memory_sovereign": {"ladder": {"steps": ["ov"]}}}])
def test_no_table_is_said(section):
    with pytest.raises(ValueError, match="steps is missing"):
        steps(section)


# ------------------------------------------------------------------ the shipped table
def test_the_shipped_table_holds_against_the_operators_zone():
    found = sl.configured()
    assert {"ov", "shared_embedder", "code_map"} <= {s.name for s in found} and {s.tier for s in found} == {1, 2, 3}
    roles = set(policy_file.section("memory_sovereign")["observer"]["roles"]) | {"sampler"}
    placed = policy_file.section("memory_sovereign")["ladder"]["tier0_roles"]
    assert {r for s in found for r in s.roles} | {r for some in placed.values() for r in some} <= roles


def test_the_shipped_table_falls_with_the_zone(monkeypatch):
    zones = protected_zones.manifest()
    monkeypatch.setattr(protected_zones, "manifest", lambda: zones._replace(zones=()) if hasattr(zones, "_replace")
                        else type(zones)(**{**zones.__dict__, "zones": ()}))
    with pytest.raises(ValueError, match="tier0_roles"):
        sl.configured()


def test_only_the_tier0_zone_says_what_tier_0_is(monkeypatch):
    zones = protected_zones.manifest()
    other = type(zones.zones[0])(**{**zones.zones[0].__dict__, "components": ("something_else",)})
    monkeypatch.setattr(protected_zones, "manifest", lambda: type(zones)(**{**zones.__dict__, "zones": (*zones.zones, other)}))
    assert sl.configured()


def test_nothing_acts_on_the_table_yet():
    """Watch only: the module imports nothing that could stop or start anything, and no other module imports it."""
    root = Path(sl.__file__).resolve().parents[2]
    text = Path(sl.__file__).read_text()
    named = {a.name for n in ast.walk(ast.parse(text)) if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names}
    assert named == {"annotations", "math", "sys", "Any", "Dict", "Iterable", "List", "Mapping", "NamedTuple", "Optional", "Sequence",
                     "Tuple", "sovereign_state", "report", "swap_watch", "policy_file", "protected_zones"}
    users = [p for p in (root / "backend").rglob("*.py") if b"shed_ladder" in p.read_bytes()]
    assert [p.name for p in users] == ["shed_ladder.py"]


# ------------------------------------------------------------------ the replay
def sample(at: float, free: float, swapouts: float = 0, **roles: Any) -> Dict[str, Any]:
    roles = {"kernel": 2000, **roles}
    return {"kind": "sample", "mono_ns": int(at * S), "system": {"free_mb": free - 100, "spare_mb": 100,
            "swapouts_per_s": swapouts, "pressure_level": 2},
            "procs": [{"pid": i, "role": role.replace("__", "/"), "footprint_mb": mb} for i, (role, mb) in enumerate(roles.items())]}


def replay(*rows: Dict[str, Any]) -> Any:
    return sl.replay(rows, steps(), STATE, SWAP)


def test_each_step_goes_at_its_rung_and_comes_back_in_reverse():
    up = [sample(t, 9000, ov_engine=900, embedder=400) for t in (17, 20, 23, 26, 29)]
    recorded, went = replay(sample(10, 9000, ov_engine=900, embedder=400), sample(11, 2900, ov_engine=900, embedder=400),
                            sample(12, 1400, ov_engine=1000, embedder=410), sample(13, 600, ov_engine=1100, embedder=420), *up)
    assert recorded == 19
    assert [(w.step, w.after_s, w.charged_mb) for w in went] == [
        ("models", 1, None), ("embedder", 2, 410), ("new_work", 2, None), ("ov", 3, 1100)]
    ends = {w.step: w.after_s + w.lasted_s for w in went}
    assert ends["ov"] < ends["new_work"] == ends["embedder"] < ends["models"] < recorded


def test_a_step_still_on_at_the_end_lasts_until_then():
    assert replay(sample(0, 9000), sample(4, 2000), sample(9, 2000)) == (9, [sl.Went("models", 4, 5, None)])


def test_a_program_that_does_not_run_has_nothing_to_let_go():
    went = replay(sample(0, 500), sample(1, 500, ov_engine=700, ov_engine__git=50, ov_engines=9999), sample(3, 500))[1]
    assert went == [sl.Went("models", 0, 3, None), sl.Went("new_work", 1, 2, None), sl.Went("ov", 1, 2, 750)]


def test_a_process_that_could_not_be_read_makes_the_figure_unknown_not_small():
    went = replay(sample(0, 500, ov_engine=700, ov_engine__git=None))[1]
    assert sl.Went("ov", 0, 0, None) in went


def listening(after_s: float) -> List[sl.Step]:
    found = policy("embedder", swapping_after_s=0)
    found["memory_sovereign"]["ladder"]["steps"]["ov"]["swapping_after_s"] = after_s
    return steps(found)


def swapped(after_s: float, *hot: int, until: int = 12) -> Any:
    """Plenty of room throughout; the machine swaps at the seconds in *hot*."""
    rows = [sample(t, 9000, 1000 if t in hot else 0, ov_engine=100 + t) for t in range(until)]
    return [w for w in sl.replay(rows, listening(after_s), STATE, SWAP)[1] if w.step == "ov"]


def test_a_step_may_wait_until_the_swapping_has_lasted():
    assert swapped(3, 1, 2, 3, 4, 5, 6) == [sl.Went("ov", 4, 4, 104)]         # alarm at 1, closed at 4, clear at 8
    assert swapped(5, 1, 2, 3, 4, 5, 6) == [sl.Went("ov", 6, 2, 106)]
    assert swapped(6, 1, 2, 3, 4, 5, 6) == []
    assert swapped(0, 1) == [sl.Went("ov", 1, 2, 101)]


def test_swapping_that_has_just_stopped_closes_nothing():
    """The alarm stays on a while after the last swap-out: that while is not swapping."""
    assert swapped(2, 1, 2) == []
    assert swapped(3, 1, 2, 4) == [sl.Went("ov", 4, 2, 104)]                  # it began again before the alarm was over


def test_every_spell_of_swapping_is_timed_afresh():
    assert swapped(3, 1, 2, 3, 6, 7, 8) == []


def test_with_the_alarm_off_in_the_policy_no_step_waits_for_it():
    assert sl.replay([sample(t, 9000, 1000, ov_engine=1) for t in range(5)], listening(0), STATE, None)[1] == []


def test_swapping_never_closes_a_later_tier_before_an_earlier_one():
    assert listening(0)
    with pytest.raises(ValueError, match="^a step goes before one of a lower tier when the machine swaps$"):
        steps(policy("ov", swapping_after_s=60))                                     # the embedder would stay
    found = policy("ov", swapping_after_s=60)
    found["memory_sovereign"]["ladder"]["steps"]["embedder"]["swapping_after_s"] = 61
    with pytest.raises(ValueError, match="when the machine swaps"):
        steps(found)


def test_swapping_alone_turns_on_only_the_steps_that_listen_for_it():
    rows = [sample(0, 9000, ov_engine=1), sample(1, 9000, 1000, ov_engine=1), sample(2, 9000, ov_engine=1),
            sample(4, 9000, ov_engine=1), sample(6, 9000, ov_engine=1)]
    recorded, went = replay(*rows)
    assert [(w.step, w.after_s) for w in went] == [("models", 1), ("new_work", 1)] and went[0].lasted_s < recorded - 1
    assert sl.replay(rows, steps(), STATE, None) == (6, [])


def test_samples_are_taken_in_the_order_of_the_clock_and_broken_ones_left_out():
    torn = [{"kind": "sample", "mono_ns": 99 * S, "procs": []}, {"kind": "marker", "mono_ns": 99 * S},
            {"kind": "sample", "mono_ns": 99 * S, "system": {"free_mb": 1, "spare_mb": 1}},
            {"kind": "sample", "mono_ns": 99 * S, "procs": [], "system": {"free_mb": 1}}]
    assert replay(sample(5, 2000), *torn, sample(1, 9000)) == (4, [sl.Went("models", 4, 0, None)])
    assert replay(*torn) == (0.0, []) and replay() == (0.0, [])


# ------------------------------------------------------------------ the report
def cells(said: str) -> Dict[str, List[str]]:
    return {line.split()[1]: line.split() for line in said.splitlines() if line.strip()[:1].isdigit() and "  " in line.strip()}


def test_the_report_adds_up_every_recording_and_keeps_unknown_apart_from_none():
    went = [sl.Went("ov", 0, 30, 1000.0), sl.Went("ov", 90, 60, 3000.0), sl.Went("ov", 200, 0, None), sl.Went("models", 0, 60, None)]
    said = sl.text("T", steps(), [(300.0, went), (300.0, [sl.Went("ov", 0, 30, 2000.0)])])
    assert "\nT: 10 minutes recorded\n" in said
    assert cells(said)["ov"] == ["3", "ov", "end", "CRITICAL", "4", "2.0", "20", "%", "2000.0", "3000.0"]
    assert cells(said)["models"] == ["1", "models", "release", "LOW", "or", "swapping", "1", "1.0", "10", "%", "unknown", "unknown"]
    assert cells(said)["embedder"] == ["2", "embedder", "end", "HIGH", "0", "0.0", "0", "%", "-", "-"]
    assert said.splitlines()[2].split() == ["tier", "part", "how", "at", "times", "min", "on", "of", "it", "MB", "median", "MB", "most"]
    odd = sl.text("T", steps(), [(7200.0, [sl.Went("ov", 0, 3700, 5.0)])])
    assert "\nT: 120 minutes recorded\n" in odd and cells(odd)["ov"][4:8] == ["1", "61.7", "51", "%"]
    assert cells(said)["new_work"][3:7] == ["HIGH", "or", "swapping", "0"]     # 0 times
    assert "swapping 0 s" not in said
    assert "CRITICAL or swapping 60 s" in sl.text("T", listening(60), [(1.0, [])])


def test_nothing_recorded_gives_no_share():
    assert cells(sl.text("T", steps(), [(0.0, [])]))["ov"][6] == "-"


def capture(path: Path, *rows: Dict[str, Any]) -> str:
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return str(path)


def test_the_command_reads_recordings_under_the_shipped_policy(tmp_path, capsys):
    terms = sovereign_state.settings().headroom_terms
    rows = [{"kind": "sample", "mono_ns": at * 60 * S, "system": {term: 1.0 for term in terms},
             "procs": [{"role": "ov_engine", "footprint_mb": 4000.0}]} for at in (0, 1)]
    one, two = capture(tmp_path / "1", *rows), capture(tmp_path / "2", *rows)
    assert sl.main([one]) == 0
    said = capsys.readouterr().out
    assert said.count("minutes recorded") == 1 and cells(said)["ov"][-1] == "4000.0"
    assert sl.main([one, two]) == 0
    said = capsys.readouterr().out
    assert said.count("minutes recorded") == 3 and "All 2 recordings: 2 minutes recorded" in said


def test_the_command_watches_for_swapping_as_the_policy_says(tmp_path, capsys):
    terms = sovereign_state.settings().headroom_terms
    rows = [{"kind": "sample", "mono_ns": at * 60 * S, "procs": [{"role": "ov_engine", "footprint_mb": 4000.0}],
             "system": {**{term: 9000.0 for term in terms}, "swapouts_per_s": 1e6, "pressure_level": 4}} for at in (0, 1, 2)]
    assert sl.main([capture(tmp_path / "1", *rows)]) == 0
    found = cells(capsys.readouterr().out)
    assert found["ov_new_work"][6] == "1" and found["ov"][3:6] == ["CRITICAL", "or", "swapping"]


def test_the_command_says_why_it_could_not_look(tmp_path, capsys, monkeypatch):
    assert sl.main([]) == 2 and "CAPTURE" in capsys.readouterr().err
    assert sl.main([str(tmp_path / "none")]) == 2 and capsys.readouterr().err.startswith("shed_ladder: ")
    monkeypatch.setattr(sl, "configured", lambda: steps(policy(tier=9)))
    assert sl.main([capture(tmp_path / "1")]) == 2 and "tier is one of" in capsys.readouterr().err

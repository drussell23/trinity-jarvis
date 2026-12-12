"""A bias weight is applied only to a list it was measured on.

2026-11-20: the weight 9 was measured with 7 wake phrases. 2026-11-30: it was still applied to a list of 256, and
"now's" came out as "notes". Nothing here runs a bench; the ledgers are in a folder of the test's own.
"""
from __future__ import annotations

import json
import logging
import os
import stat
from typing import Any, Dict, List

import pytest

from backend.voice import asr_bias_calibration as cal
from tests.voice.bias_support import bias_policy, ledgers  # noqa: F401 -- fixtures

P = "UID-1|built_in|48000"
GUARD = {"max_list_size_ratio": 1.25, "max_unmeasured_fraction": 0.25, "safe_fallback_weight": 0.5}
WAKE = ["jarvis", "hey jarvis", "karen", "o v", "ouroboros", "javis", "jervis"]


def C(phrases: List[str], weight: float, **kw: Any) -> cal.Calibration:
    return cal.Calibration(profile=kw.pop("profile", P), phrases=frozenset(phrases), weight=weight, **kw)


def many(n: int, prefix: str = "app") -> List[str]:
    return [f"{prefix}{i}" for i in range(n)]


# ------------------------------------------------------------------ what a ledger calibrates

def test_an_older_record_calibrates_its_phrases_and_a_stamped_one_each_states_list():
    found = cal.calibrations([
        {"profile": P, "phrases": WAKE, "weight_per_token": 9, "at": "a"},
        {"profile": P, "at": "b", "model_id": "m", "weight_per_token": 0.5,
         "lists": {"wake_only_idle": {"phrases": ["jarvis"], "weight_per_token": 6},
                   "active_command_apps": {"phrases": ["jarvis", "xcode"], "weight_per_token": 1, "memory_slots": 48}}},
    ])
    assert [(c.size, c.weight, c.state, c.memory_slots, c.model, c.order) for c in found] == [
        (7, 9.0, "", 0, "", 0), (1, 6.0, "wake_only_idle", 0, "m", 1), (2, 1.0, "active_command_apps", 48, "m", 1)]


@pytest.mark.parametrize("record", [
    {"phrases": WAKE, "weight_per_token": 9},                              # keyed by a device name: not a profile
    {"profile": P, "phrases": WAKE, "weight_per_token": -1},
    {"profile": P, "phrases": WAKE, "weight_per_token": True},
    {"profile": P, "phrases": WAKE, "weight_per_token": float("nan")},
    {"profile": P, "phrases": [], "weight_per_token": 2},
    {"profile": P, "weight_per_token": 2},
    {"profile": P, "lists": {"s": {"phrases": ["a"], "weight_per_token": "x"}}},
    {"profile": P, "lists": {"s": "junk"}},
])
def test_a_record_that_measures_nothing_calibrates_nothing(record):
    assert cal.calibrations([record]) == []


def test_memory_slots_must_be_a_positive_count():
    [c] = cal.calibrations([{"profile": P, "lists": {"s": {"phrases": ["a"], "weight_per_token": 1, "memory_slots": -3}}}])
    assert c.memory_slots == 0


def test_the_ledger_is_read_line_by_line_and_a_bad_line_is_skipped(tmp_path):
    path = tmp_path / "l.jsonl"
    path.write_text('{"profile": "x"}\nnot json\n[1, 2]\n{"profile": "y"}\n')
    assert [r["profile"] for r in cal.records(path)] == ["x", "y"] and cal.records(tmp_path / "none") == []


def test_what_the_latest_stamped_record_saw_inserted():
    found = [{"profile": P, "inserted": ["slack"]}, {"profile": "other", "inserted": ["mail"]},
             {"profile": P, "phrases": WAKE, "weight_per_token": 9}, {"profile": P, "inserted": ["preview"]}]
    assert cal.measured_insertions(found, P) == frozenset({"preview"})
    assert cal.measured_insertions(found[:3], P) == frozenset({"slack"})       # a record with none recorded says nothing
    assert cal.measured_insertions(found, "nobody") == frozenset()


# ------------------------------------------------------------------ coverage

def test_the_live_case_the_wake_list_keeps_its_weight_and_the_long_list_does_not_inherit_it():
    known = [C(WAKE, 9.0, at="2026-11-20")]
    idle = cal.choose(["jarvis", "hey jarvis"], profile=P, known=known, found=GUARD)
    assert (idle.weight, idle.basis) == (9.0, cal.CALIBRATED) and idle.calibration is known[0]
    live = cal.choose(WAKE + many(249), profile=P, known=known, found=GUARD)
    assert (live.weight, live.basis) == (0.5, cal.FALLBACK)
    assert live.drift == {"live_size": 256, "calibrated_size": 7, "size_ratio": round(256 / 7, 3),
                          "unmeasured_fraction": round(249 / 256, 3), "calibrated_at": "2026-11-20"}
    assert "256" in live.why and "7 phrases" in live.why


def test_of_the_calibrations_that_cover_a_list_the_tightest_then_the_latest():
    wide, tight = C(WAKE + many(249), 0.5, order=3), C(WAKE, 9.0, order=1)
    assert cal.choose(["jarvis"], profile=P, known=[wide, tight], found=GUARD).weight == 9.0
    older, newer = C(WAKE, 9.0, order=1), C(WAKE, 6.0, order=2)
    assert cal.choose(["jarvis"], profile=P, known=[older, newer], found=GUARD).weight == 6.0
    assert cal.choose(["jarvis"], profile=P, known=[newer, older], found=GUARD).weight == 6.0


def test_a_list_may_grow_only_by_the_policys_ratio():
    measured = many(100)
    assert cal.choose(measured + many(25, "new"), profile=P, known=[C(measured + many(25, "new"), 2.0)],
                      found=GUARD).basis == cal.CALIBRATED
    grown = cal.choose(many(126), profile=P, known=[C(many(100), 2.0)], found={**GUARD, "max_unmeasured_fraction": 1.0})
    assert grown.basis == cal.FALLBACK                                   # 1.26 times: past 1.25
    assert cal.choose(many(125), profile=P, known=[C(many(100), 2.0)],
                      found={**GUARD, "max_unmeasured_fraction": 1.0}).basis == cal.CALIBRATED


def test_at_most_the_policys_share_of_a_list_may_be_unmeasured():
    measured = many(100)
    at_bound = measured[:75] + many(25, "new")
    assert cal.choose(at_bound, profile=P, known=[C(measured, 2.0)], found=GUARD).basis == cal.CALIBRATED
    past = measured[:74] + many(26, "new")
    assert cal.choose(past, profile=P, known=[C(measured, 2.0)], found=GUARD).basis == cal.FALLBACK


def test_remembered_names_are_covered_by_the_made_up_names_that_stood_for_them():
    measured = many(60) + many(48, "madeup")
    names = many(48, "friend")
    live = many(60) + names
    with_slots, without = C(measured, 1.0, memory_slots=48), C(measured, 1.0)
    assert cal.choose(live, profile=P, memory=names, known=[with_slots], found=GUARD).basis == cal.CALIBRATED
    assert cal.choose(live, profile=P, memory=names, known=[without], found=GUARD).basis == cal.FALLBACK
    one_more = live + ["friend-too-many"]
    over = cal.choose(one_more, profile=P, memory=names + ["friend-too-many"], known=[with_slots],
                      found={**GUARD, "max_unmeasured_fraction": 0.0})
    assert over.basis == cal.FALLBACK                                    # 49 names, 48 slots
    # A name that is not said to be remembered is an unmeasured phrase like any other.
    assert cal.choose(live, profile=P, known=[with_slots], found=GUARD).basis == cal.FALLBACK


def test_a_calibration_is_for_its_microphone_and_its_model():
    known = [C(WAKE, 9.0, profile="other"), C(WAKE, 4.0, model="m1")]
    assert cal.choose(["jarvis"], profile=P, model="m1", known=known, found=GUARD).weight == 4.0
    assert cal.choose(["jarvis"], profile=P, model="m2", known=known, found=GUARD).basis == cal.FALLBACK
    assert cal.choose(["jarvis"], profile=P, model="", known=known, found=GUARD).weight == 4.0   # nothing claimed
    unknown = cal.choose(["jarvis"], profile="nobody", known=known, found=GUARD)
    assert unknown.basis == cal.FALLBACK and unknown.drift == {"live_size": 1, "calibrated_size": 0}
    assert "nobody" in unknown.why


def test_an_empty_list_has_no_weight_to_measure():
    chosen = cal.choose([], profile=P, known=[C(WAKE, 9.0)], found=GUARD)
    assert (chosen.weight, chosen.basis, chosen.drift) == (0.5, cal.FALLBACK, {})


def test_the_nearest_calibration_is_named_when_none_covers():
    far, near = C(many(10), 9.0, at="far"), C(many(200), 1.0, at="near")
    chosen = cal.choose(many(200) + many(80, "new"), profile=P, known=[far, near], found=GUARD)
    assert chosen.drift["calibrated_at"] == "near" and chosen.drift["calibrated_size"] == 200


# ------------------------------------------------------------------ drift is noted once

def test_a_fallback_is_noted_once_per_microphone_and_state(ledgers, caplog):
    caplog.set_level(logging.WARNING, logger="JARVIS.AsrBiasCalibration")
    chosen = cal.choose(many(50), profile=P, known=[C(WAKE, 9.0, at="then")], found=GUARD)
    assert cal.note_drift(P, "active_command_apps", chosen, session="s1") is True
    assert cal.note_drift(P, "active_command_apps", chosen, session="s1") is False
    assert cal.note_drift(P, "wake_only_idle", chosen, session="s1") is True
    assert cal.note_drift("other", "active_command_apps", chosen, session="s1") is True
    assert caplog.text.count("The safe weight 0.5 is in force") == 3
    notes = cal.drift_records()
    assert len(notes) == 3 and notes[0] == {**notes[0], "schema": cal.DRIFT_SCHEMA, "profile": P, "session": "s1",
                                             "state": "active_command_apps", "weight": 0.5, "live_size": 50,
                                             "calibrated_size": 7}
    assert "app1" not in (ledgers / cal.DRIFT_LEDGER).read_text()         # never a phrase
    assert stat.S_IMODE(os.stat(ledgers / cal.DRIFT_LEDGER).st_mode) == 0o600


def test_a_calibrated_weight_is_not_a_drift(ledgers):
    chosen = cal.choose(["jarvis"], profile=P, known=[C(WAKE, 9.0)], found=GUARD)
    assert cal.note_drift(P, "wake_only_idle", chosen) is False and cal.drift_records() == []


def test_a_drift_that_cannot_be_written_is_still_said(ledgers, caplog, monkeypatch):
    caplog.set_level(logging.WARNING, logger="JARVIS.AsrBiasCalibration")

    def full(path, record):
        raise OSError("disk full")
    monkeypatch.setattr(cal, "_append", full)
    chosen = cal.choose(many(50), profile=P, known=[], found=GUARD)
    assert cal.note_drift(P, "s", chosen) is True and "The safe weight" in caplog.text


def test_only_drift_records_are_read_back(tmp_path):
    path = tmp_path / "d.jsonl"
    path.write_text(json.dumps({"schema": cal.DRIFT_SCHEMA, "profile": P}) + "\n" + json.dumps({"schema": "x"}) + "\n")
    assert [r["profile"] for r in cal.drift_records(path)] == [P]


# ------------------------------------------------------------------ the bench's choice

BENCH = {"min_negative_clips": 12, "cliff_safety_margin": 0.25, "tie_z": 1.0}


def row(weight: float, recalled: int, inserted: int = 0, positives: int = 20, negatives: int = 19, **kw: Any) -> Dict[str, Any]:
    return {"weight_per_token": weight, "recalled": recalled, "positives": positives, "false_insertions": inserted,
            "negatives": negatives, **kw}


def test_the_measured_sweep_picks_the_lowest_weight_level_with_the_best_below_the_cliff():
    """The MacBook microphone on 2026-11-30: clean and level from 0.5 to 4, insertions from 4.5."""
    sweep = [row(0.5, 16), row(1, 16), row(2.25, 16), row(3, 16), row(4, 16), row(4.5, 17, 2), row(9, 16, 2)]
    picked = cal.select(sweep, BENCH)
    assert picked["weight"] == 0.5 and picked["cliff"] == 4.5 and picked["bound"] == pytest.approx(3.375)
    assert picked["recalled"] == 16 and "insertions begin at 4.5" in picked["reason"]


def test_a_weight_inside_the_cliffs_margin_is_never_picked():
    sweep = [row(1, 5), row(3, 12), row(4, 19), row(4.5, 19, 1)]          # 4 hears far more, but is 11% from the cliff
    assert cal.select(sweep, BENCH)["weight"] == 3
    assert cal.select(sweep, {**BENCH, "cliff_safety_margin": 0.0})["weight"] == 4
    assert cal.select([row(4, 19), row(4.5, 19, 1)], BENCH)["weight"] is None
    assert "safety margin" in cal.select([row(4, 19), row(4.5, 19, 1)], BENCH)["reason"]


def test_a_clean_weight_above_a_dirty_one_is_not_trusted():
    assert cal.select([row(1, 10), row(2, 12, 1), row(3, 20)], BENCH)["weight"] == 1


def test_recall_within_the_tie_is_level_and_past_it_is_not():
    # 20 clips at 16/20: one standard error is 2.5 clips.
    assert cal.select([row(1, 14), row(2, 16)], BENCH)["weight"] == 1     # two clips: level
    assert cal.select([row(1, 13), row(2, 16)], BENCH)["weight"] == 2     # three: not
    assert cal.select([row(1, 15), row(2, 16)], {**BENCH, "tie_z": 0.0})["weight"] == 2
    assert cal.select([row(1, 20), row(2, 20)], BENCH)["weight"] == 1     # perfect recall: no spread, the lowest


def test_with_no_weight_inserting_anything_there_is_no_cliff():
    picked = cal.select([row(2, 16), row(1, 16)], BENCH)                  # read in order of weight, whatever theirs
    assert picked["weight"] == 1 and picked["cliff"] is None and picked["bound"] is None
    assert "no weight tried inserted anything" in picked["reason"]


def test_too_few_sentences_or_no_target_or_nothing_measured_picks_nothing():
    assert cal.select([row(1, 16, negatives=11)], BENCH)["weight"] is None
    assert "12 are needed" in cal.select([row(1, 16, negatives=11)], BENCH)["reason"]
    assert cal.select([row(1, 16, negatives=12)], BENCH)["weight"] == 1
    assert cal.select([row(1, 0, positives=0)], BENCH)["weight"] is None
    assert cal.select([], BENCH)["weight"] is None and cal.select([{"weight_per_token": "x"}], BENCH)["weight"] is None


def done(phrase, accepted=True):
    """One completion as bench-bias reports it (2026-12-01, a real run)."""
    return {"phrase": phrase, "accepted": accepted, "at_token": 3, "deficit_per_letter": 0.4, "start_frame": 33,
            "end_frame": 39}


def test_the_phrases_a_sweep_saw_inserted():
    """bench-bias reports completions as records; the first filing (2026-12-01)
    wrote those records whole into the ledger as strings."""
    sweep = [row(1, 1, files=[{"false_insertion": False, "completions": [done("jarvis")]}]),
             row(5, 1, 2, files=[{"false_insertion": True, "completions": [done("slack")]},
                                 {"false_insertion": True, "completions": [done("preview"), done("loom", False),
                                                                           done("slack"), done(""), "junk"]}])]
    assert cal.inserted_phrases(sweep) == ["slack", "preview"]
    assert cal.inserted_phrases([row(1, 1, files=[{"false_insertion": True, "completions": None}])]) == []


# ------------------------------------------------------------------ what a bench files

def test_a_stamp_says_what_was_measured_and_keeps_the_daemons_weight_safe(ledgers):
    record = cal.stamp(profile=P, device="MacBook Pro Microphone", model="m1", inserted=["slack"],
                       daemon_state="active_command_apps",
                       lists={"wake_only_idle": {"phrases": ["jarvis", "hey jarvis"], "weight_per_token": 6.0},
                              "active_command_apps": {"phrases": ["jarvis", "xcode"], "weight_per_token": 1.0,
                                                      "memory_slots": 48}})
    assert record["schema"] == cal.SCHEMA and record["weight_per_token"] == 1.0          # the ACTIVE list's
    assert record["tier_weights"] == {"wake_only_idle": 6.0, "active_command_apps": 1.0}
    active = record["lists"]["active_command_apps"]
    assert active["bias_list_size"] == 2 and active["bias_list_fingerprint"] == cal.fingerprint(["jarvis", "xcode"])
    assert active["memory_slots"] == 48 and record["model_id"] == "m1" and record["inserted"] == ["slack"]
    assert cal.fingerprint(["xcode", "jarvis"]) != active["bias_list_fingerprint"]       # order is part of a list
    path = cal.append(record)
    assert path == ledgers / cal.LEDGER and stat.S_IMODE(os.stat(path).st_mode) == 0o600
    by_state = {c.state: c for c in cal.calibrations(cal.records())}
    idle, act = by_state["wake_only_idle"], by_state["active_command_apps"]
    assert idle.weight == 6.0 and (act.weight, act.memory_slots, act.model) == (1.0, 48, "m1")
    assert cal.measured_insertions(cal.records(), P) == frozenset({"slack"})


def test_filing_tightens_a_ledger_that_was_readable_by_others(ledgers):
    path = ledgers / cal.LEDGER
    path.write_text("")
    os.chmod(path, 0o644)
    cal.append({"profile": P})
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


# ------------------------------------------------------------------ the policy

def test_the_shipped_bounds_hold():
    guard, bench = cal.drift_policy(), cal.bench_policy()
    assert guard["max_list_size_ratio"] >= 1 and 0 <= guard["max_unmeasured_fraction"] <= 1
    assert bench["sweep"] == sorted(bench["sweep"]) and bench["synthetic_memory_slots"] == 48
    assert bench["min_negative_clips"] >= 1 and 0 <= bench["cliff_safety_margin"] < 1


@pytest.mark.parametrize("section,change", [
    ("drift_guard", {"max_list_size_ratio": 0.9}), ("drift_guard", {"max_unmeasured_fraction": 1.5}),
    ("drift_guard", {"max_unmeasured_fraction": -0.1}), ("drift_guard", {"safe_fallback_weight": -1}),
    ("drift_guard", {"safe_fallback_weight": "x"}), ("drift_guard", {"max_list_size_ratio": True}),
    ("bench_selection", {"sweep": []}), ("bench_selection", {"sweep": [1, 0]}),
    ("bench_selection", {"min_negative_clips": 0}), ("bench_selection", {"cliff_safety_margin": 1.0}),
    ("bench_selection", {"tie_z": -1}), ("bench_selection", {"synthetic_memory_slots": -1}),
    ("bench_selection", {"min_free_memory_mb": float("inf")}),
])
def test_a_bound_that_does_not_hold_is_refused(bias_policy, section, change):
    bias_policy[section].update(change)
    with pytest.raises((ValueError, KeyError, TypeError)):
        (cal.drift_policy if section == "drift_guard" else cal.bench_policy)()


def test_zero_is_a_bound_too(bias_policy):
    bias_policy["drift_guard"].update(max_list_size_ratio=1, max_unmeasured_fraction=0, safe_fallback_weight=0)
    assert cal.drift_policy() == {"max_list_size_ratio": 1.0, "max_unmeasured_fraction": 0.0, "safe_fallback_weight": 0.0}
    bias_policy["bench_selection"].update(synthetic_memory_slots=0, min_free_memory_mb=0, tie_z=0, cliff_safety_margin=0)
    assert cal.bench_policy()["synthetic_memory_slots"] == 0


def test_the_models_identity_is_its_lock_files_digest(tmp_path, monkeypatch):
    from backend.audio import mac_audio_daemon as mad
    lock = tmp_path / "models.lock"
    monkeypatch.setattr(mad, "models_lock_path", lambda: lock)
    assert cal.model_id() == ""
    lock.write_text("a")
    first = cal.model_id()
    lock.write_text("b")
    assert len(first) == 16 and cal.model_id() != first


@pytest.mark.parametrize("entry", [{"weight_per_token": 1}, {"phrases": [], "weight_per_token": 1},
                                   {"phrases": "jarvis", "weight_per_token": 1}])
def test_a_state_that_names_no_list_calibrates_nothing(entry):
    assert cal.calibrations([{"profile": P, "lists": {"s": entry}}]) == []


def test_a_remembered_name_that_was_measured_needs_no_slot():
    measured = many(60) + ["friend0"]
    known = [C(measured, 1.0)]                                             # no made-up slots at all
    chosen = cal.choose(many(60) + ["friend0"], profile=P, memory=["friend0"], known=known,
                        found={**GUARD, "max_unmeasured_fraction": 0.0})
    assert chosen.basis == cal.CALIBRATED

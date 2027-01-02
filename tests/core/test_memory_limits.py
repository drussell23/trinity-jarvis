"""backend/core/memory_limits.py: a recording held against the policy's limits, report only."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend.core import memory_limits as ml
from backend.core import policy_file


def proc(role, mb):
    return {"pid": 1, "role": role, "footprint_mb": mb}


def sample(at, *procs):
    return {"kind": "sample", "mono_ns": at, "since_s": at, "procs": [proc(*p) for p in procs]}


STARTED = {"kind": "marker", "stage": "complete", "t": 1.0, "mono_ns": 12, "at_mono_ns": 10}


def parts(**raw):
    return ml.parse({"parts": raw})


def verdicts(rows, **raw):
    return {(f.part, f.measure): (f.value, f.verdict) for f in ml.check(rows, parts(**raw)) if f.measure.endswith("_mb")}


SEC = 1_000_000_000
PAGED = "page_ins_per_s"


def paged(at_s, *procs):
    """A sample *at_s* seconds in; each process is (pid, role, page-ins per second)."""
    return {"kind": "sample", "mono_ns": at_s * SEC, "procs": [
        {"pid": pid, "role": role, "footprint_mb": 1.0, "pageins_per_s": rate} for pid, role, rate in procs]}


def page_ins(rows, started_s=0, **raw):
    begun = {"kind": "marker", "stage": "complete", "t": started_s, "mono_ns": started_s * SEC,
             "at_mono_ns": started_s * SEC}
    raw = raw or {"kernel": {"roles": ["kernel"], PAGED: 100}}
    return next((f.value, f.verdict) for f in ml.check([begun, *rows], parts(**raw)) if f.measure == PAGED)


def steady(start, end, *procs, step=5):
    return [paged(at, *procs) for at in range(start, end + 1, step)]


def test_page_ins_are_averaged_over_the_window_by_time():
    rows = [paged(0, (1, "kernel", 0.0)), paged(5, (1, "kernel", 300.0)), paged(15, (1, "kernel", 0.0))]
    assert page_ins(rows) == (100.0, ml.WITHIN)
    rows[1] = paged(5, (1, "kernel", 303.0))
    assert page_ins(rows) == (101.0, ml.OVER)


def test_the_busiest_window_counts_wherever_it_is():
    rows = steady(0, 60, (1, "kernel", 0.0)) + steady(65, 75, (1, "kernel", 90.0)) + steady(80, 200, (1, "kernel", 0.0))
    assert page_ins(rows) == (90.0, ml.WITHIN)


def test_start_up_reads_files_and_is_left_out():
    """The reading at 35 s began before start-up ended, so it belongs to start-up too."""
    rows = steady(0, 35, (1, "kernel", 5000.0)) + steady(40, 60, (1, "kernel", 2.0))
    assert page_ins(rows, started_s=32) == (2.0, ml.WITHIN)


def test_a_helper_that_just_started_does_not_hide_the_others():
    rows = [paged(at, (1, "kernel", 40.0), (100 + at, "kernel/git", None)) for at in range(0, 31, 5)]
    assert page_ins(rows) == (40.0, ml.WITHIN)


def test_a_process_whose_page_ins_are_not_counted_is_not_judged():
    """Windows counts none per process: that is not "within"."""
    assert page_ins(steady(0, 60, (1, "kernel", None))) == (None, ml.NOT_RECORDED)
    half = steady(0, 60, (1, "kernel", 5.0), (2, "kernel/x", None))
    assert page_ins(half) == (None, ml.NOT_RECORDED)


def test_less_than_a_window_is_not_judged_and_a_gap_does_not_join_two():
    assert page_ins(steady(0, 10, (1, "kernel", 900.0), step=5)[1:]) == (None, ml.NOT_RECORDED)
    rows = steady(5, 10, (1, "kernel", 900.0)) + [paged(15, (2, "sight", 0.0))] + steady(20, 25, (1, "kernel", 900.0))
    assert page_ins(rows) == (None, ml.NOT_RECORDED)


def test_without_a_finished_start_up_page_ins_are_not_judged():
    found = ml.check(steady(0, 60, (1, "kernel", 5.0)), parts(kernel={"roles": ["kernel"], PAGED: 100}))
    assert {f.verdict for f in found if f.measure == PAGED} == {ml.NOT_RECORDED}


def test_total_page_ins_leave_the_recorder_out():
    rows = steady(0, 30, (1, "kernel", 5.0), (2, "new/x", 6.0), (3, "sampler", 900.0))
    assert page_ins(rows, total={PAGED: 11}) == (11.0, ml.WITHIN)


def test_children_are_charged_to_their_part():
    rows = [STARTED, sample(11, ("ov_engine", 100.0), ("ov_engine/python3", 50.0), ("kernel", 7.0))]
    found = verdicts(rows, ov={"roles": ["ov_engine"], "peak_mb": 149})
    assert found[("ov", "peak_mb")] == (150.0, ml.OVER)


def test_a_role_that_only_begins_alike_is_another_part():
    rows = [STARTED, sample(11, ("ov_engine", 100.0), ("ov_engine2", 50.0))]
    assert verdicts(rows, ov={"roles": ["ov_engine"]})[("ov", "peak_mb")][0] == 100.0


def test_at_the_limit_is_within():
    rows = [STARTED, sample(11, ("kernel", 100.0))]
    found = verdicts(rows, kernel={"roles": ["kernel"], "peak_mb": 100, "settled_mb": 99.9})
    assert found == {("kernel", "settled_mb"): (100.0, ml.OVER), ("kernel", "peak_mb"): (100.0, ml.WITHIN)}


def test_settled_leaves_start_up_out_and_peak_does_not():
    rows = [sample(5, ("kernel", 900.0)), STARTED, sample(10, ("kernel", 20.0)), sample(11, ("kernel", 10.0)),
            sample(12, ("kernel", 30.0))]
    found = verdicts(rows, kernel={"roles": ["kernel"]})
    assert (found[("kernel", "settled_mb")][0], found[("kernel", "peak_mb")][0]) == (20.0, 900.0)


def test_what_was_not_recorded_is_never_within():
    limits = {"roles": ["sight"], "settled_mb": 1, "peak_mb": 1}
    assert {v for _, v in verdicts([STARTED, sample(11, ("kernel", 1.0))], sight=limits).values()} == {ml.NOT_RECORDED}
    never_started = verdicts([sample(5, ("sight", 0.5))], sight=limits)
    assert never_started == {("sight", "settled_mb"): (None, ml.NOT_RECORDED), ("sight", "peak_mb"): (0.5, ml.WITHIN)}


def test_a_sample_with_an_unread_process_is_left_out():
    rows = [STARTED, sample(11, ("kernel", 5.0)), sample(12, ("kernel", 9.0), ("kernel/child", None))]
    assert verdicts(rows, kernel={"roles": ["kernel"]})[("kernel", "peak_mb")] == (5.0, ml.NO_LIMIT)


def test_the_total_counts_every_part_but_the_recorder():
    rows = [STARTED, sample(11, ("kernel", 5.0), ("new_helper/x", 3.0), ("sampler", 100.0))]
    assert verdicts(rows, total={"peak_mb": 8})[("total", "peak_mb")] == (8.0, ml.WITHIN)
    assert ml.unlisted(rows, parts(total={}, kernel={"roles": ["kernel"]})) == ["new_helper"]


#: Start-up was done at 100 s on the wall clock; its marker was written 2 s later.
DONE = {"kind": "marker", "stage": "complete", "t": 102.0, "mono_ns": 12 * SEC, "at_mono_ns": 10 * SEC}


def paused(*found):
    """A sample with the pauses read in it; each is (role, what, when it ended, ms)."""
    return {"kind": "sample", "mono_ns": 20 * SEC, "procs": [],
            "pauses": [{"pid": 1, "role": role, "what": what, "t": t, "ms": ms} for role, what, t, ms in found]}


def pauses(rows, name="kernel", **limits):
    raw = {"total": limits} if name == "total" else {name: {"roles": [name], **limits}}
    return {f.measure: (f.value, f.verdict) for f in ml.check(rows, parts(**raw)) if f.measure in ml.PAUSES}


def test_the_longest_freeze_and_clean_up_are_held_against_their_own_limits():
    rows = [DONE, paused(("kernel", "stall", 110, 900.0), ("kernel", "collection", 111, 80.0)),
            paused(("kernel", "stall", 120, 700.0), ("ov", "stall", 121, 5000.0))]
    assert pauses(rows, freeze_ms=899, collection_ms=80) == {
        "freeze_ms": (900.0, ml.OVER), "collection_ms": (80.0, ml.WITHIN)}
    assert pauses(rows, "total")["freeze_ms"] == (5000.0, ml.NO_LIMIT)


def test_a_freeze_that_began_in_start_up_belongs_to_it():
    began_before, began_after = ("kernel", "stall", 101.0, 1001.0), ("kernel", "stall", 101.0, 1000.0)
    assert pauses([DONE, paused(began_before)], freeze_ms=5)["freeze_ms"] == (0.0, ml.WITHIN)
    assert pauses([DONE, paused(began_after)], freeze_ms=5)["freeze_ms"] == (1000.0, ml.OVER)


def test_a_part_that_never_wrote_a_pause_is_not_called_within():
    unknown = {m: (None, ml.NOT_RECORDED) for m in ml.PAUSES}
    limits = {"freeze_ms": 5, "collection_ms": 5}
    assert pauses([DONE, paused(("ov", "stall", 110, 1.0))], **limits) == unknown
    assert pauses([DONE, {**paused(), "pauses": None}, sample(1)], **limits) == unknown
    assert pauses([paused(("kernel", "stall", 110, 1.0))], **limits) == unknown, "start-up never ended"


def test_what_has_neither_a_figure_nor_a_limit_is_counted_and_not_listed():
    listed = ml.text("x", [STARTED, sample(11, ("kernel", 1.0))], parts(kernel={"roles": ["kernel"]}, sight={"roles": ["sight"], "freeze_ms": 9}))
    assert "0 over, 10 not judged" in listed and "clean-up ms" not in listed
    assert [line.split()[:2] for line in listed.splitlines() if line.startswith("  sight")] == [["sight", "freeze"]]


@pytest.mark.parametrize("raw", [
    None, {}, {"parts": {}}, {"parts": {"a": 3}}, {"parts": {"a": {"roles": []}}}, {"parts": {"a": {"roles": [""]}}},
    {"parts": {"a": {"roles": "kernel"}}}, {"parts": {"total": {"roles": ["kernel"]}}},
    {"parts": {"a": {"roles": ["k"], "peek_mb": 5}}}, {"parts": {"a": {"roles": ["k"], "peak_mb": 0}}},
    {"parts": {"a": {"roles": ["k"], "peak_mb": True}}}, {"parts": {"a": {"roles": ["k"], "peak_mb": "5"}}},
    {"parts": {"a": {"roles": ["k"], "peak_mb": float("nan")}}}, {"parts": {"a": {"roles": ["k"], "peak_mb": float("inf")}}},
    {"parts": {"a": {"roles": ["k"]}, "b": {"roles": ["k"]}}},
])
def test_a_policy_it_cannot_use_is_refused(raw):
    with pytest.raises(ValueError):
        ml.parse(raw)


def test_the_shipped_policy_names_roles_the_recorder_knows():
    shipped = ml.parse(policy_file.section(ml.SECTION))
    known = set(policy_file.section("memory_sovereign")["observer"]["roles"])
    assert {r for p in shipped for r in p.roles} <= known
    assert "total" in {p.name for p in shipped}


def capture(folder: Path, rows) -> str:
    path = folder / "capture.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows) + '\n{"torn', encoding="utf-8")
    return str(path)


def test_over_is_said_and_is_not_a_failure(tmp_path, capsys):
    path = capture(tmp_path, [STARTED, sample(11, ("kernel", 99999.0), ("odd", 1.0))])
    assert ml.main([path]) == 0
    said = capsys.readouterr().out
    assert "OVER" in said and "4 over" in said and "in the total only: odd." in said
    assert "page-ins/s" in said and "not swapping" in said


def test_it_says_when_it_could_not_look(tmp_path, capsys, monkeypatch):
    good = capture(tmp_path, [STARTED, sample(11, ("kernel", 1.0))])
    assert ml.main([str(tmp_path / "gone.jsonl"), good]) == 2
    both = capsys.readouterr()
    assert "gone.jsonl" in both.err and "within" in both.out
    assert ml.main([]) == 2
    monkeypatch.setattr(policy_file, "section", lambda name: {})
    assert ml.main([good]) == 2

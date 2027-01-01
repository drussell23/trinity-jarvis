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


STARTED = {"kind": "marker", "stage": "complete", "mono_ns": 12, "at_mono_ns": 10}


def parts(**raw):
    return ml.parse({"parts": raw})


def verdicts(rows, **raw):
    return {(f.part, f.measure): (f.mb, f.verdict) for f in ml.check(rows, parts(**raw))}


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


def test_it_says_when_it_could_not_look(tmp_path, capsys, monkeypatch):
    good = capture(tmp_path, [STARTED, sample(11, ("kernel", 1.0))])
    assert ml.main([str(tmp_path / "gone.jsonl"), good]) == 2
    both = capsys.readouterr()
    assert "gone.jsonl" in both.err and "within" in both.out
    assert ml.main([]) == 2
    monkeypatch.setattr(policy_file, "section", lambda name: {})
    assert ml.main([good]) == 2

"""Tests for Exercise 11.5. Run: pytest docs/architecture/paper_assets/exercises/part-xi -k ex_11_5"""
from __future__ import annotations

import dataclasses
import json
import random

import pytest

from _exlib import load

m = load("ex_11_5_summary_reader")

# A v1 file: Session O's stats as §63.2 reports them (no schema_version, no ops_digest).
SESSION_O_V1 = {"session_id": "bt-2026-04-15-175547", "stop_reason": "idle_timeout", "duration_s": 4217,
                "stats": {"attempted": 0, "completed": 0, "failed": 0}, "cost_total": 0.351537,
                "cost_breakdown": {"claude": 0.351537}}


def test_v1_file_degrades_to_defaults():
    rec, missing = m.normalise(SESSION_O_V1)
    assert missing == [] and set(rec) == set(m.RECORD_FIELDS)
    assert rec["duration_s"] == 4217.0 and isinstance(rec["duration_s"], float)
    assert rec["stats_attempted"] == 0 and rec["stats_queued"] == 0
    assert rec["cost_breakdown"] == (("claude", 0.351537),)
    assert rec["last_apply_mode"] is None and rec["last_apply_files"] is None and rec["last_commit_hash"] == ""
    assert rec["drift_ratio"] is None and rec["branch_commits"] == 0


def test_v2_partial_summary_with_ops_digest():
    raw = {"schema_version": 2, "session_id": "bt-2026-04-15-230849", "stop_reason": "wall_clock_cap+atexit_fallback",
           "session_outcome": "in_flight_shutdown_wal_second", "duration_s": "3645", "stats": None,
           "cost_breakdown": {"z": None, "claude-api": "0.320061"}, "branch_stats": [1, 2],
           "strategic_drift": {"ratio": "0.25", "status": "ok"},
           "ops_digest": {"last_apply_mode": "multi", "last_apply_files": 4, "last_verify_tests_passed": "20",
                          "last_verify_tests_total": -1, "last_commit_hash": "0890a7b6f0"}}
    rec, missing = m.normalise(raw)
    assert missing == []                                # stats is present (null), so it is not missing
    assert rec["stop_reason"] == "wall_clock_cap+atexit_fallback" and rec["duration_s"] == 3645.0
    assert rec["cost_breakdown"] == (("claude-api", 0.320061), ("z", 0.0))
    assert (rec["branch_commits"], rec["drift_ratio"], rec["drift_status"]) == (0, 0.25, "ok")
    assert (rec["last_apply_mode"], rec["last_apply_files"], rec["last_verify_tests_passed"],
            rec["last_verify_tests_total"], rec["last_commit_hash"]) == ("multi", 4, 20, None, "0890a7b6f0")


def test_missing_order_and_rejections():
    assert m.normalise({"session_id": "bt-1"})[1] == ["stats", "stop_reason", "duration_s"]
    assert m.normalise({"stop_reason": "x"}) == (None, ["stats", "session_id", "duration_s", "session_id_empty"])
    assert m.normalise([1, 2]) == (None, ["not_a_dict"])
    assert m.normalise({"session_id": "bt-1", "stats": {"attempted": "3.5"}, "stop_reason": "", "duration_s": 1}) == \
        (None, ["type_mismatch"])
    assert m.normalise({"session_id": "bt-1", "stats": {"attempted": 3.9}})[0]["stats_attempted"] == 3
    rec, _ = m.normalise({"session_id": "bt-1", "ops_digest": {"last_apply_mode": "MULTI",
                                                               "last_apply_files": "x"},
                          "strategic_drift": {"ratio": "n/a"}})
    assert rec["last_apply_mode"] is None and rec["last_apply_files"] is None and rec["drift_ratio"] is None


def test_never_raises_where_the_real_reader_does():
    assert m.normalise({"session_id": "bt-1", "cost_breakdown": {"claude": "n/a"}}) == (None, ["stats", "type_mismatch"])
    assert m.normalise({"session_id": "bt-1", "cost_breakdown": {"claude": [1]}})[1][-1] == "type_mismatch"
    rec, missing = m.read_summary('{"session_id": "bt-1", "stats": {"attempted": 1e999}}')
    assert rec is None and missing[-1] == "type_mismatch"


def test_file_layer():
    assert m.read_summary(None) == (None, ["file_missing"])
    assert m.read_summary('{"session_id": "bt-1", "stop') == (None, ["parse_failed"])   # cut mid-write
    assert m.read_summary(json.dumps(SESSION_O_V1)) == m.normalise(SESSION_O_V1)


def test_pick_dirs():
    entries = [("bt-2026-04-15-175547", True), ("bt-2026-04-15-230849", True), ("bt-2026-04-15-211616", False),
               ("bt-iso-1783096698", True), ("notes", True), ("bt-2026-04-15-223631", True)]
    # bt-iso-* sorts above bt-2026-* ("i" > "2"): the autonomy plane reads it first.
    assert m.pick_dirs(entries, None, 3) == ["bt-iso-1783096698", "bt-2026-04-15-230849", "bt-2026-04-15-223631"]
    assert m.pick_dirs(entries, "bt-iso-1783096698", 10) == \
        ["bt-2026-04-15-230849", "bt-2026-04-15-223631", "bt-2026-04-15-175547"]
    assert m.pick_dirs(entries, None, 0) == [] and m.pick_dirs(iter(entries), None, 1) == ["bt-iso-1783096698"]


def junk(rng, depth=0):
    choices = [None, True, 0, -3, 2.5, 1e308, "", "x", "12", "-1", "n/a", [], [1], {}]
    if depth < 2 and rng.random() < 0.4:
        return {k: junk(rng, depth + 1) for k in rng.sample(
            ["session_id", "stop_reason", "duration_s", "stats", "attempted", "cost_breakdown", "claude",
             "ops_digest", "last_apply_mode", "last_apply_files", "strategic_drift", "ratio", "status",
             "branch_stats", "commits", "cost_total", "convergence_state"], rng.randint(0, 8))}
    return rng.choice(choices)


def test_random_junk_never_raises():
    rng = random.Random(1105)
    for _ in range(3000):
        raw = junk(rng)
        rec, missing = m.normalise(raw)
        assert isinstance(missing, list)
        if rec is not None:
            assert set(rec) == set(m.RECORD_FIELDS) and rec["session_id"]
            assert all(isinstance(rec[k], int) for k in m.RECORD_FIELDS if k.startswith(("stats_", "branch_")))


# ---- oracle: the real reader on files in a temp dir ---------------------------------------------

WORDS = ["idle_timeout", "wall_clock_cap", "claude-api", "doubleword-397b", "IMPROVING", "ok", "multi",
         "single", "none", "bt-2026-04-15-230849", "op-019d9368", "0890a7b6f0", ""]


def wellformed(rng):
    raw = {}
    for k, gen in [("session_id", lambda: rng.choice(WORDS[9:11] + [""])), ("stop_reason", lambda: rng.choice(WORDS)),
                   ("duration_s", lambda: rng.choice([None, 0, 12, 3645.5, "17"])),
                   ("stats", lambda: rng.choice([None, [], {"attempted": rng.choice([0, 3, 2.9, "4", None])}])),
                   ("cost_total", lambda: rng.choice([None, 0.32, "1.5"])),
                   ("cost_breakdown", lambda: rng.choice([None, "x", {w: rng.choice([0.1, None, "2"])
                                                                         for w in rng.sample(WORDS[2:4], 2)}])),
                   ("branch_stats", lambda: rng.choice([None, {"commits": rng.choice([0, 2, "3", "y"])}])),
                   ("strategic_drift", lambda: rng.choice([None, {"ratio": rng.choice([None, 0.5, "0.1", "q"]),
                                                                  "status": rng.choice(WORDS)}])),
                   ("convergence_state", lambda: rng.choice(WORDS)),
                   ("ops_digest", lambda: rng.choice([None, 7, {"last_apply_mode": rng.choice(WORDS + [3]),
                                                                "last_apply_files": rng.choice([4, -1, "x", None]),
                                                                "last_commit_hash": rng.choice(WORDS)}]))]:
        if rng.random() < 0.8:
            raw[k] = gen()
    return raw


@pytest.mark.oracle
def test_oracle_matches_last_session_summary(tmp_path):
    lss = pytest.importorskip("backend.core.ouroboros.governance.last_session_summary")
    rng = random.Random(15)
    p = tmp_path / "summary.json"
    for _ in range(600):
        raw = wellformed(rng)
        p.write_text(json.dumps(raw))
        real, real_missing = lss._parse_summary(p)
        mine, my_missing = m.normalise(raw)
        assert my_missing == real_missing
        real_rec = None if real is None else {f.name: getattr(real, f.name) for f in dataclasses.fields(real)}
        assert real_rec == mine
    p.write_text('{"session_id": "bt-1", "stop')
    assert lss._parse_summary(p) == m.read_summary(p.read_text())
    root = tmp_path / "sessions"
    root.mkdir()
    entries = []
    for name in ["bt-2026-04-15-175547", "bt-2026-04-15-230849", "bt-iso-1783096698", "bt-2026-04-15-211616",
                 "other", "bt-2026-04-15-223631"]:
        (root / name).mkdir()
        has = rng.random() < 0.7
        if has:
            (root / name / "summary.json").write_text("{}")
        entries.append((name, has))
    for active in [None, "bt-iso-1783096698", "bt-2026-04-15-230849"]:
        for n in range(0, 4):
            real = [s.rsplit("/", 1)[-1] for s in lss._lex_max_session_dirs_worker(str(root), active, n)]
            assert real == m.pick_dirs(entries, active, n)

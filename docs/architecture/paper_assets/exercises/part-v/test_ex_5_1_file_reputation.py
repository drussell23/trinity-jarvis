"""Tests for Exercise 5.1. Run: pytest docs/architecture/paper_assets/exercises/part-v -k ex_5_1"""
from __future__ import annotations

import asyncio
import random

import pytest

from _exlib import load

m = load("ex_5_1_file_reputation")


def test_extractor_reads_every_row_and_keeps_first_seen_order():
    rows = [
        ("planned", {"target_file": "single.py"}),                   # singular key: not read
        ("applying", {"files": ["b.py", "a.py"], "patch": {"c.py": "...", "": "x"}}),
        ("applied", {"changed_files": ("a.py", "d.py", ""), "patch_files": "e.py"}),
        ("failed", None),
    ]
    assert m.extract_target_files(rows) == ("b.py", "a.py", "c.py", "d.py", "e.py")


def test_extractor_type_handling():
    rows = [("applied", {"target_files": [3, None, "x.py"], "files": 7, "patch": ["not", "a", "dict"]})]
    assert m.extract_target_files(rows) == ("3", "x.py")
    assert m.extract_target_files([]) == ()


def test_classify_last_terminal_row_wins():
    assert m.classify([("planned", {}), ("applying", {})]) is None
    assert m.classify([("failed", {}), ("applied", {"proof": 1})]) == "success_pattern"   # §27.2: FAILED -> APPLIED receipt
    assert m.classify([("applied", {}), ("rolled_back", {})]) == "failure_pattern"
    assert m.classify([("blocked", {"target_files": ["a"]})]) == "failure_pattern"


def test_paper_worked_examples():
    s = m.ReputationStore()
    for ok in (True, False, False):                     # 1 success out of 3, single-file ops
        s.record(["p.py"], ok)
    r = s.reputation("p.py")
    assert r.success_rate == pytest.approx(1 / 3)
    assert r.fragility_score == pytest.approx(0.6 * 2 / 3 + 0.25 * 0.1 + 0.15 * 3 / 20)   # 0.4475, "0.45"
    s2 = m.ReputationStore()
    files = [f"f{i}.py" for i in range(12)]
    for _ in range(25):                                 # failed 25 times in 12-file ops
        s2.record(files, False)
    r2 = s2.reputation("f0.py")
    assert (r2.success_rate, r2.fragility_score, r2.avg_blast_radius) == (0.0, 1.0, 12)


def test_unknown_file_and_zero_total():
    s = m.ReputationStore()
    assert tuple(s.reputation("new.py")) == ("new.py", 0, 1.0, 0, (), 0.0)
    assert m.fragility(0, 0, 0, 0) == 0.0
    assert m.fragility(40, 40, 0, 400) == pytest.approx(0.25 + 0.15)   # never fails, still 0.4
    assert m.fragility(40, 0, 40, 400) == pytest.approx(1.0)


def test_ingest_paths_and_quiet_exits():
    s = m.ReputationStore()
    assert s.ingest([("planned", {"target_files": ["a.py"]})]) is None
    assert s.reputation("a.py").change_count == 0       # no terminal row: nothing written
    assert s.ingest([("planned", {"target_file": "a.py"}), ("failed", {"target_file": "a.py"})]) == "failure_pattern"
    assert s.reputation("a.py").change_count == 0       # §27.2 probe: insight but no counters
    assert s.ingest([("applying", {"files": ["a.py", "b.py"]}), ("applied", {})]) == "success_pattern"
    ra = s.reputation("a.py")
    assert (ra.change_count, ra.success_rate, ra.avg_blast_radius) == (1, 1.0, 2)


def test_co_failures_rank_ties_by_first_insertion_and_cap_at_five():
    s = m.ReputationStore()
    s.update(["a", "z", "y"], False, 3)
    s.update(["a", "b", "c", "d", "e", "f"], False, 6)
    s.update(["a", "c"], False, 2)
    s.update(["a", "y"], True, 2)                        # a success adds no co-failure
    assert s.reputation("a").common_co_failures == ("c", "z", "y", "b", "d")


def test_duplicates_are_kept_on_the_record_path_and_rounding_is_half_even():
    s = m.ReputationStore()
    s.record(["a", "a"], False)
    r = s.reputation("a")
    assert (r.change_count, r.common_co_failures) == (2, ())
    t = m.ReputationStore()
    t.update(["q"], True, 2)
    t.update(["q"], True, 3)                            # 5 / 2 = 2.5 -> 2
    assert t.reputation("q").avg_blast_radius == 2
    t.update(["q"], True, 2)
    t.update(["q"], True, 7)                            # 14 / 4 = 3.5 -> 4
    assert t.reputation("q").avg_blast_radius == 4
    t.record(None, False)
    t.record(["", None], False)                         # nothing to record, never raises
    assert t.reputation("q").change_count == 4


def _model(ops):
    """A direct model: recompute every counter from the op list."""
    stats = {}
    for files, ok, blast in ops:
        for f in files:
            st = stats.setdefault(f, [0, 0, 0])
            st[0 if ok else 1] += 1
            st[2] += blast
    return stats


def test_randomized_against_counting_model():
    rng = random.Random(51)
    names = [f"m{i}.py" for i in range(8)]
    s, ops = m.ReputationStore(), []
    for _ in range(400):
        files = rng.sample(names, rng.randint(1, 4))
        ok = rng.random() < 0.6
        blast = rng.choice([None, rng.randint(0, 30)])
        s.record(files, ok, blast)
        ops.append((files, ok, len(files) if blast is None else blast))
    for f, (succ, fail, blast_total) in _model(ops).items():
        r = s.reputation(f)
        total = succ + fail
        assert r.change_count == total
        assert r.success_rate == pytest.approx(succ / total)
        assert r.fragility_score == pytest.approx(min(1.0, 0.6 * fail / total
                                                      + 0.25 * min(1, blast_total / total / 10)
                                                      + 0.15 * min(1, total / 20)))
        assert 0.0 <= r.fragility_score <= 1.0


# ---------------------------------------------------------------- oracle: the real MemoryEngine

def _real():
    return pytest.importorskip("backend.core.ouroboros.consciousness.memory_engine")


@pytest.mark.oracle
def test_constants_match_the_real_engine():
    me = _real()
    assert {s.value for s in me._TERMINAL_STATES} == m.TERMINAL_STATES


@pytest.mark.oracle
def test_extractor_and_classifier_agree_with_the_real_helpers():
    me = _real()
    from backend.core.ouroboros.governance.ledger import LedgerEntry, OperationState
    rng = random.Random(9)
    states = [s.value for s in OperationState][:9]
    keys = list(m.FILE_KEYS) + ["patch", "target_file", "other"]
    for _ in range(300):
        rows = []
        for _ in range(rng.randint(0, 5)):
            data = {}
            for k in rng.sample(keys, rng.randint(0, 3)):
                pick = rng.random()
                names = [rng.choice(["a.py", "b.py", "c.py", ""]) for _ in range(rng.randint(0, 3))]
                if k == "patch":
                    data[k] = {n: "x" for n in names} if pick < 0.7 else names
                else:
                    data[k] = names if pick < 0.5 else (tuple(names) if pick < 0.7 else (names[0] if names else ""))
            rows.append((rng.choice(states), data or None))
        entries = [LedgerEntry(op_id="op-x", state=OperationState(st), data=d or {}) for st, d in rows]
        assert m.extract_target_files(rows) == me._extract_target_files(entries)
        want = me._classify_category(entries)
        assert m.classify(rows) == (None if want == "unknown" else want)


@pytest.mark.oracle
def test_store_agrees_with_the_real_engine_on_random_outcomes(tmp_path, monkeypatch):
    me = _real()
    monkeypatch.setenv("JARVIS_MEMORY_REPUTATION_FLUSH_EVERY", "1000000")
    eng = me.MemoryEngine(ledger=None, persistence_dir=tmp_path / "mem", repo_path=str(tmp_path))
    s = m.ReputationStore()
    rng = random.Random(27)
    names = [f"r{i}.py" for i in range(7)]
    for _ in range(300):
        files = [rng.choice(names) for _ in range(rng.randint(0, 4))]
        ok = rng.random() < 0.5
        blast = rng.choice([None, rng.randint(0, 25)])
        eng.record_file_outcome(files, ok, blast)
        s.record(files, ok, blast)
    for f in names + ["never.py"]:
        real = eng.get_file_reputation(f)
        mine = s.reputation(f)
        assert (mine.file_path, mine.change_count, mine.avg_blast_radius, mine.common_co_failures) == (
            real.file_path, real.change_count, real.avg_blast_radius, real.common_co_failures)
        assert mine.success_rate == pytest.approx(real.success_rate)
        assert mine.fragility_score == pytest.approx(real.fragility_score)

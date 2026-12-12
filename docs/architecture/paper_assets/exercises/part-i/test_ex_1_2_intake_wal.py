"""Tests for Exercise 1.2. Run: pytest docs/architecture/paper_assets/exercises/part-i -k ex_1_2"""
from __future__ import annotations

import json
import random
from datetime import datetime, timedelta, timezone

import pytest

from _exlib import load

m = load("ex_1_2_intake_wal")

NOW = datetime(2026, 11, 6, 12, 0, tzinfo=timezone.utc)


def _iso(days_ago: float) -> str:
    return (NOW - timedelta(days=days_ago)).isoformat()


def _entry(lid, days_ago=0.0, body=None):
    return m.WALEntry(lid, body or {"source": "test_failure", "lid": lid}, "pending", 100.0, _iso(days_ago))


def _ack(w, lid, status="acked", days_ago=0.0):
    w.update_status(lid, status, ts_monotonic=100.0, ts_utc=_iso(days_ago))


def test_missing_file(tmp_path):
    w = m.WAL(tmp_path / "sub" / "intake_wal.jsonl")
    assert w.pending_entries() == []
    assert w.compact(now_utc=NOW, now_monotonic=0.0) == 0
    assert not (tmp_path / "sub" / "intake_wal.jsonl").exists() and (tmp_path / "sub").is_dir()


def test_ack_and_dead_letter_resolve_a_lease(tmp_path):
    w = m.WAL(tmp_path / "w.jsonl")
    for lid in ("a", "b", "c"):
        assert w.append(_entry(lid)) is True
    _ack(w, "a")
    _ack(w, "c", "dead_letter")
    got = w.pending_entries()
    assert [e.lease_id for e in got] == ["b"] and got[0].envelope_dict == {"source": "test_failure", "lid": "b"}
    line = json.loads((tmp_path / "w.jsonl").read_text().splitlines()[0])
    assert line == {"v": 1, "lease_id": "a", "envelope": {"source": "test_failure", "lid": "a"},
                    "status": "pending", "ts_monotonic": 100.0, "ts_utc": _iso(0)}


def test_pending_cannot_be_written_back(tmp_path):
    p = tmp_path / "w.jsonl"
    w = m.WAL(p)
    w.append(_entry("a"))
    before = p.read_text()
    for bad in ("pending", "done", ""):
        with pytest.raises(ValueError):
            w.update_status("a", bad, ts_monotonic=1.0, ts_utc=_iso(0))
    assert p.read_text() == before                      # refused before anything was written


def test_fold_rules(tmp_path):
    p = tmp_path / "w.jsonl"
    lines = [
        {"v": 1, "lease_id": "x", "status": "acked", "ts_monotonic": 1, "ts_utc": _iso(0), "_type": "status_update"},
        {"v": 1, "lease_id": "x", "envelope": {"n": 1}, "status": "pending", "ts_monotonic": 1, "ts_utc": _iso(0)},
        "{not json",
        "",
        {"v": 1, "envelope": {"n": 9}, "status": "pending"},                 # no lease id: skipped
        {"v": 1, "lease_id": "y", "envelope": {"n": 2}, "status": "pending"},
        {"v": 1, "lease_id": "z", "envelope": {"n": 3}, "status": "pending"},
        {"v": 1, "lease_id": "y", "envelope": {"n": 4}, "status": "pending"},  # replaces y's body, keeps y's place
        {"v": 1, "lease_id": "ghost", "status": "acked", "_type": "status_update"},
        {"v": 1, "lease_id": "z", "status": "acked", "_type": "status_update"},
        {"v": 1, "lease_id": "z", "_type": "status_update"},                  # no status field: back to pending
    ]
    p.write_text("\n".join(l if isinstance(l, str) else json.dumps(l) for l in lines) + "\n")
    got = m.WAL(p).pending_entries()
    assert [(e.lease_id, e.envelope_dict) for e in got] == [("y", {"n": 4}), ("z", {"n": 3})]


def test_compact_keeps_owed_work_and_young_lines(tmp_path):
    p = tmp_path / "w.jsonl"
    w = m.WAL(p)
    w.append(_entry("old_pending", days_ago=30))
    w.append(_entry("old_acked", days_ago=30))
    w.append(_entry("young_acked", days_ago=1))
    _ack(w, "old_acked", days_ago=29)
    _ack(w, "young_acked", days_ago=1)
    with p.open("a") as f:
        f.write("garbage\n\n")
    removed = w.compact(now_utc=NOW, now_monotonic=0.0)
    assert removed == 3                                   # old envelope, its old tombstone, the garbage line
    kept = [json.loads(l)["lease_id"] for l in p.read_text().splitlines()]
    assert kept == ["old_pending", "young_acked", "young_acked"]
    assert [e.lease_id for e in w.pending_entries()] == ["old_pending"]
    assert not list(tmp_path.glob("*.tmp"))


def test_compact_age_fallbacks(tmp_path):
    p = tmp_path / "w.jsonl"
    recs = [
        {"lease_id": "z", "envelope": {}, "status": "pending", "ts_utc": "2026-10-01T00:00:00Z"},   # Z suffix
        {"lease_id": "z", "status": "acked", "ts_utc": "2026-11-05T00:00:00Z", "_type": "status_update"},
        {"lease_id": "n", "envelope": {}, "status": "pending", "ts_utc": "2026-10-01T00:00:00",     # naive
         "ts_monotonic": 10.0},
        {"lease_id": "n", "status": "acked", "ts_utc": "bad", "ts_monotonic": 999_990.0, "_type": "status_update"},
        {"lease_id": "q", "envelope": {}, "status": "pending", "ts_utc": ""},                       # no clock at all
        {"lease_id": "q", "status": "dead_letter", "ts_utc": "", "_type": "status_update"},
        {"v": 1, "note": "no lease id"},                                                              # counts as pending
    ]
    p.write_text("".join(json.dumps(r) + "\n" for r in recs))
    removed = m.WAL(p).compact(now_utc=NOW, now_monotonic=1_000_000.0)
    kept = [json.loads(l) for l in p.read_text().splitlines()]
    # z's envelope is 36 days old by ts_utc; n's envelope is 999,990 s old by ts_monotonic (> 7 days);
    # n's tombstone is 10 s old; q's lines have neither clock, so their age is 0.
    assert removed == 2
    assert [(r.get("lease_id"), r.get("_type")) for r in kept] == [
        ("z", "status_update"), ("n", "status_update"), ("q", None), ("q", "status_update"), (None, None)]


def test_randomised_against_a_dict_model(tmp_path):
    rng = random.Random(1729)
    w = m.WAL(tmp_path / "w.jsonl")
    model = {}
    for i in range(400):
        if model and rng.random() < 0.45:
            lid = rng.choice(list(model))
            st = rng.choice(sorted(m.TERMINAL_STATUSES))
            _ack(w, lid, st)
            model[lid] = st
        else:
            lid = f"lse-{i}"
            w.append(_entry(lid))
            model[lid] = "pending"
    assert [e.lease_id for e in w.pending_entries()] == [k for k, v in model.items() if v == "pending"]
    w.compact(now_utc=NOW + timedelta(days=30), now_monotonic=0.0)
    assert [e.lease_id for e in w.pending_entries()] == [k for k, v in model.items() if v == "pending"]
    assert all(json.loads(l)["lease_id"] in model and model[json.loads(l)["lease_id"]] == "pending"
               for l in (tmp_path / "w.jsonl").read_text().splitlines())


def test_unserialisable_entry_is_refused_not_raised(tmp_path):
    w = m.WAL(tmp_path / "w.jsonl")
    bad = m.WALEntry("a", {"k": float("nan")}, "pending", 0.0, _iso(0))
    assert w.append(bad) is True                    # NaN is valid for json.dumps (allow_nan)
    circ = {}
    circ["self"] = circ
    assert w.append(m.WALEntry("b", circ, "pending", 0.0, _iso(0))) is False
    assert [e.lease_id for e in w.pending_entries()] == ["a"]


@pytest.mark.oracle
def test_files_are_interchangeable_with_the_real_wal(tmp_path):
    real = pytest.importorskip("backend.core.ouroboros.governance.intake.wal")
    rng = random.Random(42)
    for trial in range(6):
        p = tmp_path / f"t{trial}.jsonl"
        r, mine = real.WAL(p), m.WAL(p)
        lids = []
        for i in range(60):
            if lids and rng.random() < 0.4:
                lid, st = rng.choice(lids), rng.choice(["acked", "dead_letter"])
                if rng.random() < 0.5:
                    r.update_status(lid, st)
                else:
                    mine.update_status(lid, st, ts_monotonic=1.0, ts_utc=datetime.now(timezone.utc).isoformat())
            else:
                lid = f"lse-{trial}-{i}"
                lids.append(lid)
                args = (lid, {"i": i}, "pending", 1.0, datetime.now(timezone.utc).isoformat())
                (r.append(real.WALEntry(*args)) if rng.random() < 0.5 else mine.append(m.WALEntry(*args)))
        assert [(e.lease_id, e.envelope_dict) for e in mine.pending_entries()] == \
               [(e.lease_id, e.envelope_dict) for e in r.pending_entries()]
        with pytest.raises(ValueError):
            r.update_status(lids[0], "pending")


@pytest.mark.oracle
def test_compaction_agrees_with_the_real_wal(tmp_path):
    real = pytest.importorskip("backend.core.ouroboros.governance.intake.wal")
    now = datetime.now(timezone.utc)
    rng = random.Random(8)
    recs = []
    for i in range(80):
        age = timedelta(days=rng.choice([0.5, 3, 6.9, 7.5, 20]))
        recs.append({"v": 1, "lease_id": f"l{i}", "envelope": {"i": i}, "status": "pending",
                     "ts_monotonic": 1.0, "ts_utc": (now - age).isoformat()})
        if rng.random() < 0.6:
            recs.append({"v": 1, "lease_id": f"l{i}", "status": rng.choice(["acked", "dead_letter"]),
                         "ts_monotonic": 1.0, "ts_utc": (now - age / 2).isoformat(), "_type": "status_update"})
    rng.shuffle(recs)
    text = "".join(json.dumps(r) + "\n" for r in recs) + "corrupt line\n"
    a, b = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    a.write_text(text)
    b.write_text(text)
    n_real = real.WAL(a).compact()
    n_mine = m.WAL(b).compact(now_utc=datetime.now(timezone.utc), now_monotonic=0.0)
    assert n_mine == n_real and b.read_text() == a.read_text()

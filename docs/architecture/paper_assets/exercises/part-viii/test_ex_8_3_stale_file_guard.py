"""Tests for Exercise 8.3. Run: pytest docs/architecture/paper_assets/exercises/part-viii -k ex_8_3"""
from __future__ import annotations

import hashlib
import random

import pytest

from _exlib import load

m = load("ex_8_3_stale_file_guard")


def _h(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


@pytest.mark.parametrize("raw, want", [
    (None, True), ("true", True), (" ON ", True), ("1", True), ("Yes", True),
    ("false", False), ("0", False), ("", False), ("enabled", False),
])
def test_flags(raw, want):
    assert m.flag_enabled(raw) is want


def test_the_four_probe_cases_of_s53(tmp_path):
    (tmp_path / "a.py").write_text("x = 1\n")
    base = m.snapshot(tmp_path, ["a.py"])
    assert base == (("a.py", _h(b"x = 1\n")),)
    assert m.should_block_apply(base, tmp_path) == (False, [])                 # unchanged
    (tmp_path / "a.py").write_text("x = 2\n")
    assert m.should_block_apply(base, tmp_path) == (True, ["a.py"])            # edited
    assert m.should_block_apply(base, tmp_path, "false") == (False, ["a.py"])  # verify off: log only
    (tmp_path / "a.py").unlink()
    assert m.should_block_apply(base, tmp_path) == (False, [])                 # deleted: not drift


def test_new_file_baseline_is_never_drift(tmp_path):
    base = m.snapshot(tmp_path, ["new.py", "sub"])
    (tmp_path / "sub").mkdir()
    assert base == (("new.py", ""), ("sub", ""))
    (tmp_path / "new.py").write_text("someone else's file\n")
    assert m.detect_drift(base, tmp_path) == []


def test_aba_and_malformed_entries(tmp_path):
    p = tmp_path / "a.py"
    p.write_text("v1")
    base = m.snapshot(tmp_path, ["a.py"])
    p.write_text("v2")
    p.write_text("v1")                                  # changed and changed back: content hash agrees
    assert m.detect_drift(base, tmp_path) == []
    assert m.detect_drift([("a.py",), "bad", ("a.py", "0" * 64)], tmp_path) == ["a.py"]
    assert m.detect_drift(None, tmp_path) == [] and m.detect_drift(base, None) == []
    assert m.file_sha256(tmp_path) is None and m.file_sha256(tmp_path / "nope") is None


def test_realignment_text():
    assert m.build_realignment_feedback([]) == "" and m.build_realignment_feedback(["", ""]) == ""
    t = m.build_realignment_feedback(["a.py", "", "b/c.py"])
    assert t.startswith("## STATE=CONTEXT_DRIFTED -- mandatory re-alignment\n")
    assert "\n  - a.py\n  - b/c.py\n" in t and t.endswith("a blind patch will corrupt the file.")


def test_generate_entry_realigns_then_resnapshots(tmp_path):
    p = tmp_path / "a.py"
    p.write_text("before")
    text, h1 = m.generate_entry((), tmp_path, ["a.py"])
    assert text == "" and h1 == (("a.py", _h(b"before")),)
    p.write_text("human patch")                         # the op is suspended; a human edits
    text, h2 = m.generate_entry(h1, tmp_path, ["a.py"])
    assert "  - a.py" in text and h2 == (("a.py", _h(b"human patch")),)
    # After the re-snapshot the APPLY gate sees no drift, whatever the model then generates.
    assert m.apply_gate(h2, tmp_path) == ("proceed", [])
    text, h3 = m.generate_entry(h1, tmp_path, ["a.py"], reconcile_raw="off")
    assert text == "" and h3 == h2
    assert m.generate_entry(h1, tmp_path, [])[1] == h1   # no targets: the old baseline is kept


def test_apply_gate_rows(tmp_path):
    (tmp_path / "a.py").write_text("1")
    (tmp_path / "b.py").write_text("1")
    h = m.snapshot(tmp_path, ["a.py", "b.py"])
    assert m.apply_gate((), tmp_path) == ("proceed", [])
    (tmp_path / "b.py").write_text("2")
    out, rows = m.apply_gate(h, tmp_path)
    assert out == "postmortem"
    assert rows == [("APPLYING", {"event": "stale_exploration_detected", "stale_files": ["b.py"]}),
                    ("FAILED", {"reason": "state_drift_unreconciled", "stale_files": ["b.py"]})]
    out, rows = m.apply_gate(h, tmp_path, verify_raw="no")
    assert out == "proceed" and [r[0] for r in rows] == ["APPLYING"]


def test_random_edit_histories_against_a_model(tmp_path):
    rng = random.Random(14)
    names = [f"f{i}.py" for i in range(6)]
    for trial in range(60):
        d = tmp_path / f"t{trial}"
        d.mkdir()
        present = {}
        for n in names:
            if rng.random() < 0.7:
                present[n] = rng.choice([b"a", b"b", b"c"])
                (d / n).write_bytes(present[n])
        base = m.snapshot(d, names)
        later = dict(present)
        for n in names:
            r = rng.random()
            if r < 0.3:
                later[n] = rng.choice([b"a", b"b", b"c"])
                (d / n).write_bytes(later[n])
            elif r < 0.4 and n in later:
                del later[n]
                (d / n).unlink()
        want = [n for n in names if n in present and n in later and present[n] != later[n]]
        assert m.detect_drift(base, d) == want


# ---------------------------------------------------------------------------- oracle

@pytest.mark.oracle
def test_agrees_with_real_state_drift(tmp_path, monkeypatch):
    sd = pytest.importorskip("backend.core.ouroboros.governance.state_drift")
    assert (m.STATE_CONTEXT_DRIFTED, m.STATE_DRIFT_UNRECONCILED) == (sd.STATE_CONTEXT_DRIFTED,
                                                                     sd.STATE_DRIFT_UNRECONCILED)
    for files in ([], ["a.py"], ["a.py", "", "x/y.py"]):
        assert m.build_realignment_feedback(files) == sd.build_realignment_feedback(files)
    rng = random.Random(248)
    for trial in range(30):
        d = tmp_path / f"o{trial}"
        d.mkdir()
        names = [f"f{i}.py" for i in range(4)]
        for n in names:
            if rng.random() < 0.7:
                (d / n).write_text(rng.choice("abc"))
        base = m.snapshot(d, names)
        for n in names:
            r = rng.random()
            if r < 0.4:
                (d / n).write_text(rng.choice("abc"))
            elif r < 0.5 and (d / n).exists():
                (d / n).unlink()
        for raw in (None, "true", "false", " On "):
            if raw is None:
                monkeypatch.delenv("JARVIS_STATE_DRIFT_VERIFY_ENABLED", raising=False)
            else:
                monkeypatch.setenv("JARVIS_STATE_DRIFT_VERIFY_ENABLED", raw)
            assert m.should_block_apply(base, d, raw) == sd.should_block_apply(base, d)
            assert m.flag_enabled(raw) == sd.state_drift_verify_enabled()
        assert m.detect_drift(base, d) == sd.detect_drift(base, d)
        for n in names:
            assert m.file_sha256(d / n) == sd.file_sha256(d / n)

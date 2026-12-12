"""One writer at a time for a JSON state file, and a cost store that cannot be poisoned.

The second live capture (2026-12-06) lost a learned load cost: every write of
``load_costs.json`` used one fixed temporary name, so two loads finishing together
collided, and the read-modify-write was unlocked, so one could undo the other.
Several costs also read 0.0: modules already loaded were "measured" again.

* ``state_dirs.atomic_update_json``: one locked read-modify-write for every
  thread and process, a unique private temporary file, nothing written on failure.
* ``load_costs``: learns through it, refuses readings at or below
  ``min_learned_mb`` (the earlier estimate stands), drops kept entries at or
  below it, and never measures a module that is already loaded.
* ``cross_process_jsonl.flock_critical_section``: an exception raised inside the
  block now passes through as it is (it came out as "generator didn't stop").
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from backend.core import load_costs, state_dirs
from backend.core.ouroboros.governance.cross_process_jsonl import flock_critical_section

REPO = Path(__file__).resolve().parents[2]
MB = 1024 * 1024
S = load_costs.parse({"loads": {"priority": "BOOT_OPTIONAL", "margin": 0.25, "authority_wait_s": 5,
                                "unknown_cost_mb": 256, "learn_weight": 0.5, "min_learned_mb": 2,
                                "measured_mb": {"torch": 156}}})
assert S is not None


def _count(raw):
    return {"n": (raw or {}).get("n", 0) + 1}


def _leftovers(folder: Path):
    return sorted(p.name for p in folder.iterdir() if p.name.endswith(".tmp"))


# -- the shared update ----------------------------------------------------------------------------------

def test_a_first_update_sees_nothing_and_writes_a_private_file(tmp_path):
    path = tmp_path / "state" / "x.json"
    seen = []
    assert state_dirs.atomic_update_json(path, lambda raw: seen.append(raw) or {"a": 1}) == {"a": 1}
    assert seen == [None] and json.loads(path.read_text()) == {"a": 1}
    assert oct(path.stat().st_mode & 0o777) == "0o600" and oct(path.parent.stat().st_mode & 0o777) == "0o700"
    assert _leftovers(path.parent) == []


def test_a_file_that_is_not_json_is_seen_as_nothing(tmp_path):
    path = tmp_path / "x.json"
    path.write_text("{half")
    seen = []
    state_dirs.atomic_update_json(path, lambda raw: seen.append(raw) or {"b": 2})
    assert seen == [None] and json.loads(path.read_text()) == {"b": 2}


def test_eight_threads_lose_no_update(tmp_path):
    path = tmp_path / "x.json"
    threads = [threading.Thread(target=lambda: [state_dirs.atomic_update_json(path, _count) for _ in range(25)])
               for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert json.loads(path.read_text()) == {"n": 200} and _leftovers(tmp_path) == []


_CHILD = """
import sys
from backend.core import state_dirs
for _ in range(int(sys.argv[2])):
    state_dirs.atomic_update_json(sys.argv[1], lambda raw: {"n": (raw or {}).get("n", 0) + 1})
"""


def test_two_processes_lose_no_update(tmp_path):
    path = tmp_path / "x.json"
    env = {**os.environ, "PYTHONPATH": str(REPO)}
    children = [subprocess.Popen([sys.executable, "-c", _CHILD, str(path), "40"], cwd=str(REPO), env=env,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(2)]
    for child in children:
        _, err = child.communicate(timeout=120)
        assert child.returncode == 0, err.decode()[-2000:]
    assert json.loads(path.read_text()) == {"n": 80} and _leftovers(tmp_path) == []


@pytest.mark.parametrize("failure", [ValueError("bad"), KeyboardInterrupt()])
def test_a_failing_change_writes_nothing_and_frees_the_lock(tmp_path, failure):
    path = tmp_path / "x.json"
    state_dirs.atomic_update_json(path, lambda raw: {"kept": 1})

    def fail(raw):
        raise failure
    with pytest.raises(type(failure)):
        state_dirs.atomic_update_json(path, fail)
    assert json.loads(path.read_text()) == {"kept": 1} and _leftovers(tmp_path) == []
    assert state_dirs.atomic_update_json(path, lambda raw: {**raw, "next": 2}) == {"kept": 1, "next": 2}


def test_a_lock_held_elsewhere_too_long_writes_nothing(tmp_path):
    path = tmp_path / "x.json"
    state_dirs.atomic_update_json(path, lambda raw: {"kept": 1})
    held, release = threading.Event(), threading.Event()

    def holder():
        with flock_critical_section(path) as ok:
            assert ok
            held.set()
            release.wait(10)
    t = threading.Thread(target=holder)
    t.start()
    try:
        assert held.wait(10)
        with pytest.raises(state_dirs.StateDirError, match="locked by another writer"):
            state_dirs.atomic_update_json(path, lambda raw: {"lost": 1}, timeout_s=0.2)
    finally:
        release.set()
        t.join()
    assert json.loads(path.read_text()) == {"kept": 1}


# -- the shared lock passes the caller's exception through ---------------------------------------------------

def test_the_lock_passes_the_blocks_own_exception_through_and_is_freed(tmp_path):
    path = tmp_path / "x.jsonl"
    with pytest.raises(ValueError, match="caller's own"):
        with flock_critical_section(path) as ok:
            assert ok
            raise ValueError("caller's own")
    with flock_critical_section(path, timeout_s=0.5) as ok:
        assert ok is True


def test_a_lock_that_cannot_be_set_up_yields_false(tmp_path):
    blocker = tmp_path / "a-file"
    blocker.write_text("")
    with flock_critical_section(blocker / "inside" / "x.jsonl") as ok:
        assert ok is False


# -- the cost store ---------------------------------------------------------------------------------------------

@pytest.fixture
def kept(tmp_path, monkeypatch):
    path = tmp_path / "memory" / "load_costs.json"
    monkeypatch.setattr(load_costs, "_path", lambda: path)
    monkeypatch.setattr(load_costs, "settings", lambda: S)
    return path


@pytest.mark.parametrize("mb", [2, 0, -40])
def test_a_reading_at_or_below_the_floor_is_refused_and_the_estimate_stands(kept, mb, caplog):
    caplog.set_level("INFO", logger=load_costs.logger.name)
    assert load_costs.record("m", 100 * MB, S) == 100.0
    before = kept.read_text()
    assert load_costs.record("m", mb * MB, S) is None
    assert kept.read_text() == before and load_costs.learned(S) == {"m": 100.0}
    assert "is not learned" in caplog.text


def test_a_reading_just_above_the_floor_is_learned(kept):
    assert load_costs.record("m", int(2.2 * MB), S) == 2.2


def test_kept_entries_at_or_below_the_floor_are_ignored_then_dropped(kept):
    kept.parent.mkdir(parents=True)
    kept.write_text(json.dumps({"zero": 0.0, "low": 2.0, "torch": 0.1, "ok": 50.0, "bad": "x"}))
    assert load_costs.learned(S) == {"ok": 50.0}
    assert load_costs.cost_bytes("torch", S) == 156 * MB                     # the policy's, not the poisoned 0.1
    load_costs.record("ok", 60 * MB, S)
    assert json.loads(kept.read_text()) == {"ok": 55.0}


def test_two_loads_finishing_together_both_count(kept):
    names = [f"m{i}" for i in range(8)]
    threads = [threading.Thread(target=load_costs.record, args=(n, 10 * MB, S)) for n in names]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert load_costs.learned(S) == {n: 10.0 for n in names} and _leftovers(kept.parent) == []


def test_a_module_already_loaded_is_not_measured(kept, monkeypatch):
    def never():
        raise AssertionError("a loaded module was measured")
    monkeypatch.setattr(load_costs, "resident_bytes", never)
    assert asyncio.run(load_costs.load("json")) is sys.modules["json"]
    assert not kept.exists()


def test_a_refused_reading_from_a_load_is_not_said_as_a_cost(kept, monkeypatch, tmp_path, caplog):
    name = f"k1_floor_{tmp_path.name.replace('-', '_')}"
    (tmp_path / f"{name}.py").write_text("VALUE = 1\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    readings = iter([100 * MB, 101 * MB])
    monkeypatch.setattr(load_costs, "resident_bytes", lambda: next(readings))
    caplog.set_level("DEBUG", logger=load_costs.logger.name)
    try:
        asyncio.run(load_costs.load(name))
    finally:
        sys.modules.pop(name, None)
    assert load_costs.learned(S) == {}
    assert not any("now expected" in str(r.msg) for r in caplog.records)    # unformatted: a None cost fails to format

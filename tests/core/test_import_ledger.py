"""import_ledger: each module's time and memory, and an import that behaves exactly as before."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from backend.core import import_ledger as il
from backend.core import measured_run

REPO = Path(il.__file__).resolve().parents[2]


def _ledger(rows, real, sizes=None, **over):
    given = iter(sizes) if sizes is not None else None
    return il.ImportLedger(rows.append, real, over_ms=over.get("ms", 0.0), over_mb=over.get("mb", 0.0),
                           footprint=(lambda: next(given)) if given else (lambda: None))


def test_a_nested_import_is_charged_once_and_named_under_its_asker():
    rows = []

    def real(name, import_):
        if name == "outer":
            ledger("inner", import_)
        return name
    ledger = _ledger(rows, real, sizes=[100.0, 110.0, 150.0, 155.0])       # outer in, inner in, inner out, outer out
    assert ledger("outer", None) == "outer"
    inner, outer = rows
    assert (inner["module"], inner["under"], inner["mb"], inner["self_mb"]) == ("inner", "outer", 40.0, 40.0)
    assert (outer["module"], outer["under"], outer["mb"], outer["self_mb"]) == ("outer", "", 55.0, 15.0)
    assert outer["shared"] is False and ledger._importing == 0


def test_a_failed_import_raises_what_it_raised_and_leaves_the_ledger_whole():
    rows = []

    def real(name, import_):
        raise ModuleNotFoundError(name)
    ledger = _ledger(rows, real)
    with pytest.raises(ModuleNotFoundError):
        ledger("gone", None)
    assert ledger._mine.stack == [] and ledger._importing == 0 and rows[0]["module"] == "gone"


def test_a_broken_reader_never_fails_an_import():
    rows, calls = [], []

    def size():
        calls.append(1)
        if len(calls) > 1:
            raise OSError("gone")
        return 1.0
    ledger = il.ImportLedger(rows.append, lambda name, import_: "module", over_ms=0, over_mb=0, footprint=size)
    assert ledger("x", None) == "module" and rows == []


def test_only_what_costs_something_is_kept():
    rows = []
    _ledger(rows, lambda n, i: n, sizes=[1.0, 1.1], ms=10_000, mb=0.5)("small", None)
    _ledger(rows, lambda n, i: n, sizes=[1.0, 9.0], ms=10_000, mb=0.5)("large", None)
    assert [r["module"] for r in rows] == ["large"]


def test_off_outside_a_measured_run(monkeypatch):
    import importlib

    monkeypatch.delenv(measured_run.ENV, raising=False)
    before = importlib._bootstrap._find_and_load
    assert il.install().startswith("off") and importlib._bootstrap._find_and_load is before


def test_a_real_process_agrees_with_pythons_own_import_timer(tmp_path):
    """The same import, timed by ``-X importtime`` in the same process; and the memory is real."""
    code = ("from backend.core import import_ledger; print(import_ledger.install())\n"
            "import sqlite3, decimal, xml.dom.minidom\n"
            "try:\n import no_such_module_here\nexcept ModuleNotFoundError as e: print('missing', e.name)\n")
    env = {**os.environ, measured_run.ENV: str(tmp_path), "PYTHONPATH": str(REPO)}
    done = subprocess.run([sys.executable, "-X", "importtime", "-c", code], cwd=REPO, env=env, capture_output=True,
                          text=True, timeout=100)
    assert "armed ->" in done.stdout and "missing no_such_module_here" in done.stdout, done.stdout + done.stderr[-800:]
    rows = {r["module"]: r for r in map(json.loads, (tmp_path / "imports.jsonl").read_text().splitlines())}
    python = {p[2].strip(): int(p[1]) / 1000.0 for p in (line.split("|") for line in done.stderr.splitlines()) if len(p) == 3
              and p[1].strip().isdigit()}
    both = [name for name in rows if name in python]
    assert both, (rows, list(python)[-5:])
    for name in both:
        assert rows[name]["ms"] >= python[name] * 0.9                     # ours is around Python's, so never less
        assert rows[name]["ms"] <= python[name] * 1.5 + 25.0
    if sys.platform == "darwin":
        assert all(isinstance(r["mb"], float) for r in rows.values())

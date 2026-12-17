"""tools/dead_code/import_audit: opt-in, crash-proof per-process import record."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from tools.dead_code import import_audit as ia

REPO = Path(__file__).resolve().parents[2]


def _child(tmp_path: Path, code: str, audit: bool = True) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in (ia.ENV, "PYTHONPATH")}
    if audit:
        env[ia.ENV] = str(tmp_path / "audit")
    env["PYTHONPATH"] = str(REPO)  # so the repo's sitecustomize loads
    return subprocess.run([sys.executable, "-c", code], env=env, cwd=tmp_path,
                          capture_output=True, text=True, timeout=120)


def _records(folder: Path) -> dict:
    out = {}
    for p in folder.glob("*.imports"):
        lines = p.read_text().splitlines()
        out[json.loads(lines[0])["pid"]] = (json.loads(lines[0]), lines[1:])
    return out


def test_off_without_the_variable(tmp_path, monkeypatch):
    monkeypatch.delenv(ia.ENV, raising=False)
    assert ia.install() is None
    assert ia.install("") is None


def test_records_imports_and_survives_os_exit(tmp_path):
    code = "import os, colorsys\nos._exit(3)"
    res = _child(tmp_path, code)
    assert res.returncode == 3, res.stderr
    (header, mods), = _records(tmp_path / "audit").values()
    assert header["argv"] == ["-c"] and "colorsys" in mods
    assert len(mods) == len(set(mods))  # each module once


def test_children_are_recorded_too(tmp_path):
    code = ("import subprocess, sys\n"
            "subprocess.run([sys.executable, '-c', 'import colorsys'], check=True)")
    res = _child(tmp_path, code)
    assert res.returncode == 0, res.stderr
    recs = _records(tmp_path / "audit")
    assert len(recs) == 2
    child = next(h for h, _ in recs.values() if h["ppid"] in recs)
    assert "colorsys" in recs[child["pid"]][1]


def test_nothing_written_when_off(tmp_path):
    res = _child(tmp_path, "import colorsys", audit=False)
    assert res.returncode == 0, res.stderr
    assert not (tmp_path / "audit").exists()


def test_share_with_children_prepends_once(monkeypatch, tmp_path):
    monkeypatch.setenv("PYTHONPATH", f"a{os.pathsep}b")
    ia._share_with_children(tmp_path)
    ia._share_with_children(tmp_path)
    assert os.environ["PYTHONPATH"] == os.pathsep.join([str(tmp_path), "a", "b"])


def test_recorder_ignores_other_events_and_repeats():
    class Out(list):
        def write(self, s):
            self.append(s)
    out = Out()
    rec = ia._Recorder(out)
    for ev, args in [("open", ("x",)), ("import", ()), ("import", ("a",)),
                     ("import", ("a",)), ("import", (None,)), ("import", ("b", None))]:
        rec(ev, args)
    assert out == ["a\n", "b\n"]


def _install_in_child(tmp_path: Path, folder: Path, extra: str = "") -> list:
    """Call install() directly in a clean child (no sitecustomize audit)."""
    code = ("import os, sys\n"
            "from tools.dead_code.import_audit import install\n"
            f"p = install({str(folder)!r})\n"
            "print(p)\n"
            "print(os.environ['PYTHONPATH'])\n" + extra)
    env = {k: v for k, v in os.environ.items() if k not in (ia.ENV, "PYTHONPATH")}
    env["PYTHONPATH"] = "elsewhere"  # tools imports from cwd; install must add the repo
    res = subprocess.run([sys.executable, "-c", code], env=env, cwd=REPO,
                         capture_output=True, text=True, timeout=120)
    assert res.returncode == 0, res.stderr
    return res.stdout.splitlines()


def test_install_returns_its_file_and_shares_the_repo_root(tmp_path):
    folder = tmp_path / "a" / "b" / "audit"  # parents are made
    path, pythonpath = _install_in_child(tmp_path, folder)[:2]
    assert Path(path).parent == folder and Path(path).name.endswith(".imports")
    assert pythonpath.split(os.pathsep) == [str(REPO), "elsewhere"]
    lines = Path(path).read_text().splitlines()
    assert json.loads(lines[0])["argv"] == ["-c"]
    assert {"os", "sys", "json"} <= set(lines[1:])  # loaded before the hook
    assert all(line and "XX" not in line for line in lines[1:])


def test_a_module_reimported_after_install_is_not_written_twice(tmp_path):
    folder = tmp_path / "audit"
    extra = "del sys.modules['json']\nimport json\nimport colorsys\n"
    path = _install_in_child(tmp_path, folder, extra)[0]
    mods = Path(path).read_text().splitlines()[1:]
    assert mods.count("json") == 1 and mods.count("colorsys") == 1

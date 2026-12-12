"""Which Python runs the kernel is decided by what each can import of the
modules the kernel declares it needs -- not by a venv directory existing
(``backend/core/interpreter_fitness``, ``unified_supervisor._ensure_venv_python``)."""
from __future__ import annotations

import stat
import sys
from pathlib import Path
from typing import Sequence

import pytest

from backend.core import interpreter_fitness as fit

REPO = Path(__file__).resolve().parents[2]
SUPERVISOR = REPO / "unified_supervisor.py"


def fake_python(tmp_path: Path, name: str, body: str) -> Path:
    """An "interpreter" that answers the probe with *body* (a shell script)."""
    p = tmp_path / name
    p.write_text("#!/bin/sh\n" + body + "\n")
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return p


def lacking(tmp_path: Path, name: str, modules: Sequence[str]) -> Path:
    listed = ", ".join(f'"{m}"' for m in modules)
    return fake_python(tmp_path, name, f"echo '[{listed}]'")


def test_the_kernels_own_declarations_are_the_evidence() -> None:
    declared = fit.declared_imports(SUPERVISOR, REPO)
    # What the supervisor guards with a severity, third-party only...
    assert declared.get("aiohttp") == "CRITICAL" and declared.get("uvicorn") == "CRITICAL"
    assert set(declared.values()) <= set(fit.SEVERITIES)
    # ...never the repo's own modules: they are the same in every interpreter.
    assert not any(m in declared for m in ("backend", "core", "intelligence", "voice"))
    # Every one of them is a real declaration in the file (nothing typed twice).
    text = SUPERVISOR.read_text(errors="replace")
    assert all(f'"{m}' in text for m in declared)


def test_declarations_are_read_with_their_strongest_severity(tmp_path: Path) -> None:
    src = tmp_path / "kernel.py"
    (tmp_path / "ours").mkdir()
    (tmp_path / "backend").mkdir()
    (tmp_path / "backend" / "inner.py").write_text("")
    src.write_text('''
_record_import_failure("A_AVAILABLE", "alpha", _ie, "LOW")
_record_import_failure("A2_AVAILABLE", "alpha.sub", e, "HIGH", alias="a")
_record_import_failure( "B_AVAILABLE" , "beta", _ie, "CRITICAL", symbols=["X"])
_record_import_failure("O_AVAILABLE", "ours.thing", _ie, "CRITICAL")
_record_import_failure("I_AVAILABLE", "inner", _ie, "CRITICAL")
_record_import_failure("Z_AVAILABLE", "zeta", _ie, "URGENT")
''')
    assert fit.declared_imports(src, tmp_path) == {"alpha": "HIGH", "beta": "CRITICAL"}
    assert fit.declared_imports(tmp_path / "missing.py", tmp_path) == {}


def test_an_interpreter_says_what_it_cannot_find_without_importing_it(tmp_path: Path) -> None:
    mods = ["json", "definitely_not_installed_xyz", "os"]
    assert fit.missing_here(mods) == ["definitely_not_installed_xyz"]
    assert "definitely_not_installed_xyz" not in sys.modules
    assert fit.missing_in(Path(sys.executable), mods) == ["definitely_not_installed_xyz"]   # a real one, asked
    assert fit.missing_in(Path(sys.executable), []) == []
    # One that cannot answer could not run the kernel either: everything is missing.
    for broken in (fake_python(tmp_path, "crash", "exit 3"), fake_python(tmp_path, "babble", "echo hello"),
                   fake_python(tmp_path, "notalist", "echo '{}'"), tmp_path / "absent"):
        assert fit.missing_in(broken, mods) == mods
    noexec = tmp_path / "noexec"
    noexec.write_text("#!/bin/sh\necho '[]'\n")
    assert fit.missing_in(noexec, mods) == mods


def test_a_slow_interpreter_is_bounded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVIS_VENV_PROBE_TIMEOUT_S", "0.2")
    assert fit.probe_timeout_s() == 0.2
    assert fit.missing_in(fake_python(tmp_path, "hang", "sleep 5; echo '[]'"), ["json"]) == ["json"]
    for bad in ("0", "-1", "soon"):
        monkeypatch.setenv("JARVIS_VENV_PROBE_TIMEOUT_S", bad)
        assert fit.probe_timeout_s() > 1


DECLARED = {"json": "CRITICAL", "os": "HIGH", "definitely_not_installed_xyz": "LOW"}


def test_a_stale_venv_does_not_capture_a_complete_interpreter(tmp_path: Path) -> None:
    """2026-08-15 and 2026-11-09: a Python 3.9 `.venv` with a handful of
    packages took the kernel from a complete interpreter, and it died on its
    first third-party import."""
    stale = lacking(tmp_path, "stale", ["json", "definitely_not_installed_xyz"])
    c = fit.choose(Path(sys.executable), stale, DECLARED)
    assert not c.switch and c.python == Path(sys.executable)
    assert "json (critical)" in c.reason and str(stale) in c.reason
    assert c.venv_missing == ["json", "definitely_not_installed_xyz"]
    assert c.current_missing == ["definitely_not_installed_xyz"]


def test_the_project_venv_keeps_its_precedence_when_it_is_as_fit(tmp_path: Path) -> None:
    complete = lacking(tmp_path, "complete", [])
    c = fit.choose(Path(sys.executable), complete, DECLARED)
    assert c.switch and c.python == complete
    # Equally unfit (the same module missing in both): still the venv.
    same = lacking(tmp_path, "same", ["definitely_not_installed_xyz"])
    assert fit.choose(Path(sys.executable), same, DECLARED).switch
    # No evidence to judge by: the venv, as before.
    assert fit.choose(Path(sys.executable), same, {}).switch


def test_severity_decides_before_count() -> None:
    declared = {"a": "CRITICAL", "b": "LOW", "c": "LOW", "d": "LOW"}
    assert fit.score([], declared) == (0, 0, 0, 0)
    assert fit.score(["a"], declared) > fit.score(["b", "c", "d"], declared)   # one critical outweighs three low
    assert fit.score(["b"], declared) < fit.score(["b", "c"], declared)


def test_the_trampoline_asks_before_it_leaves_its_interpreter(tmp_path, monkeypatch) -> None:
    """The fitness check decides the relaunch, an explicit JARVIS_BODY_VENV is
    not second-guessed, and a less fit venv never captures the process
    (``body_interpreter.ensure``, shared by the kernel and ``ov``)."""
    from backend.core import body_interpreter as bi
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin" / "python3").write_text("")
    monkeypatch.setattr(bi, "venv_python_candidates", lambda d: [venv / "bin" / "python3"])
    monkeypatch.setattr(bi, "sync_body_environment", lambda *a: None)
    monkeypatch.delenv(bi.SKIP_ENV, raising=False)
    monkeypatch.delenv(bi.REEXEC_ENV, raising=False)
    monkeypatch.delenv("JARVIS_BODY_VENV", raising=False)
    asked, handed = [], []
    monkeypatch.setattr(bi, "hand_terminal_to", lambda argv, env=None: handed.append(argv) or 0)
    monkeypatch.setattr(bi.os, "_exit", lambda code: (_ for _ in ()).throw(SystemExit(code)))

    class Stay:
        switch, reason = False, "the venv lacks what this interpreter has"
    monkeypatch.setattr(bi, "fittest_interpreter", lambda *a: asked.append(a) or Stay())
    bi.ensure(tmp_path, ["x.py"], label="T")
    assert asked and handed == []                                  # asked, and stayed

    class Go:
        switch, reason = True, "fitter"
    asked.clear()
    monkeypatch.setattr(bi, "fittest_interpreter", lambda *a: asked.append(a) or Go())
    with pytest.raises(SystemExit):
        bi.ensure(tmp_path, ["x.py", "--flag"], label="T")
    assert asked and handed[-1][0] == str(venv / "bin" / "python3") and handed[-1][-2:] == ["x.py", "--flag"]

    handed.clear()
    asked.clear()
    monkeypatch.delenv(bi.REEXEC_ENV, raising=False)
    monkeypatch.setenv("JARVIS_BODY_VENV", str(venv))
    with pytest.raises(SystemExit):
        bi.ensure(tmp_path, ["x.py"], label="T")
    assert asked == [] and handed                                  # the operator's word: not second-guessed


# -- the hermetic venv is a candidate, from its one definition --------------------------

def _supervisor_functions(*names):
    """The trampoline's own definitions (``backend/core/body_interpreter``,
    which the kernel loads by path before anything is importable)."""
    from backend.core import body_interpreter as bi
    table = {"_hermetic_venv_root": bi.hermetic_venv_root,
             "_venv_python_candidates": bi.venv_python_candidates}
    return {name: table[name] for name in names}


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX venv layout")
def test_a_bare_launch_finds_the_hermetic_venv_where_trinity_env_says(tmp_path, monkeypatch):
    from backend.core.ouroboros.cli import trinity_env

    ns = _supervisor_functions("_hermetic_venv_root", "_venv_python_candidates")
    monkeypatch.delenv("JARVIS_BODY_VENV", raising=False)
    monkeypatch.setenv("JARVIS_VENV_DIR", str(tmp_path / "hermetic"))
    assert ns["_hermetic_venv_root"](REPO) == trinity_env.venv_dir() == tmp_path / "hermetic"
    candidates = ns["_venv_python_candidates"](REPO)
    hermetic = [c for c in candidates if c.parent.parent == tmp_path / "hermetic"]
    repo_local = [c for c in candidates if c.parent.parent in (REPO / "venv", REPO / ".venv")]
    assert hermetic and repo_local
    assert candidates.index(hermetic[0]) < candidates.index(repo_local[0])   # the designed environment first


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX venv layout")
def test_an_explicit_body_venv_is_still_the_operators_word(tmp_path, monkeypatch):
    ns = _supervisor_functions("_hermetic_venv_root", "_venv_python_candidates")
    monkeypatch.setenv("JARVIS_BODY_VENV", str(tmp_path / "mine"))
    monkeypatch.setenv("JARVIS_VENV_DIR", str(tmp_path / "hermetic"))
    candidates = ns["_venv_python_candidates"](REPO)
    assert candidates[0].parent.parent == tmp_path / "mine"
    assert not any(c.parent.parent == tmp_path / "hermetic" for c in candidates)


def test_without_trinity_env_the_repo_local_candidates_remain(tmp_path, monkeypatch):
    ns = _supervisor_functions("_hermetic_venv_root", "_venv_python_candidates")
    monkeypatch.delenv("JARVIS_BODY_VENV", raising=False)
    assert ns["_hermetic_venv_root"](tmp_path) is None          # no trinity_env under this root
    roots = {c.parent.parent for c in ns["_venv_python_candidates"](tmp_path)}
    assert {tmp_path / "venv", tmp_path / ".venv"} <= roots

"""Native extensions are compiled for the environment's OWN interpreter.

2026-11-10: the capture engine shipped as prebuilt cpython-39/312 binaries;
the kernel runs 3.11, so `fast_capture` / `fast_capture_stream` never
loaded ("No module named 'fast_capture'", "Ferrari Engine failed"). A
compiled module is tied to one Python ABI -- `trinity bootstrap-env` now
builds each active shard's declared CMake project against the interpreter
it just built.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.core.ouroboros.cli import trinity_env as te

REPO = Path(__file__).resolve().parents[2]
NATIVE = REPO / "backend" / "native_extensions"


def test_the_vision_shard_declares_its_native_project(monkeypatch):
    vision = next(s for s in te._SHARDS if s.name == "vision")
    assert vision.native == ("backend/native_extensions",)
    for toggle in vision.toggles:
        monkeypatch.setenv(toggle, "false")
    assert te.native_projects() == []                       # vision off: nothing to build
    monkeypatch.setenv(vision.toggles[0], "true")
    assert te.native_projects() == [NATIVE.resolve()]


def test_the_interpreter_is_passed_explicitly_and_modules_land_in_the_project(tmp_path):
    (tmp_path / "CMakeLists.txt").write_text("project(x)\n")
    calls = []

    def runner(argv, **kw):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    py = Path("/some/venv/bin/python")
    lines = te.build_native_extensions(py, runner=runner, build_root=tmp_path / "b", projects=[tmp_path])
    configure, build = calls
    assert f"-DPython_EXECUTABLE={py}" in configure           # not PYTHON_EXECUTABLE: find_package(Python) reads this
    assert f"-DCMAKE_LIBRARY_OUTPUT_DIRECTORY={tmp_path}" in configure
    assert build[1] == "--build" and lines == [f"native {tmp_path.name}: built for {py}"]


def test_missing_cmake_or_a_failed_build_is_reported_never_raised(tmp_path, monkeypatch):
    (tmp_path / "CMakeLists.txt").write_text("project(x)\n")
    monkeypatch.setattr(te.shutil, "which", lambda name: None)
    assert "cmake not found" in te.build_native_extensions(Path("py"), projects=[tmp_path])[0]
    monkeypatch.setattr(te.shutil, "which", lambda name: "/usr/bin/cmake")

    def failing(argv, **kw):
        return SimpleNamespace(returncode=1, stdout="", stderr="error: no compiler")
    assert "build failed -- error: no compiler" in te.build_native_extensions(Path("py"), runner=failing,
                                                                             projects=[tmp_path])[0]

    def exploding(argv, **kw):
        raise OSError("disk full")
    assert "build failed -- OSError: disk full" in te.build_native_extensions(Path("py"), runner=exploding,
                                                                             projects=[tmp_path])[0]
    assert "no CMakeLists.txt" in te.build_native_extensions(Path("py"), projects=[tmp_path / "nothing"])[0]


def test_no_compiled_binary_is_tracked():
    tracked = subprocess.run(["git", "ls-files", "backend/native_extensions"], capture_output=True, text=True,
                             cwd=REPO).stdout.split()
    assert [f for f in tracked if f.endswith((".so", ".dylib", ".pyd"))] == []


@pytest.mark.skipif(sys.platform != "darwin" or not shutil.which("cmake"), reason="needs macOS + cmake")
def test_a_real_build_produces_modules_for_this_interpreter(tmp_path):
    pybind11 = pytest.importorskip("pybind11")
    project = tmp_path / "backend" / "native_extensions"
    project.mkdir(parents=True)
    # The capture engine it compiles lives in the Swift package (one copy, CMakeLists.txt).
    engine = Path("JARVIS-Apple/JARVISKit/Sources/CSightCapture")
    shutil.copytree(REPO / engine, tmp_path / engine)
    for part in ("CMakeLists.txt", "src", "include"):
        src = NATIVE / part
        if src.is_dir():
            shutil.copytree(src, project / part)
        else:
            shutil.copy2(src, project / part)
    lines = te.build_native_extensions(Path(sys.executable), build_root=tmp_path / "build", projects=[project])
    assert lines and "built for" in lines[0], lines
    import sysconfig

    suffix = sysconfig.get_config_var("EXT_SUFFIX")
    assert (project / f"fast_capture{suffix}").is_file() and (project / f"fast_capture_stream{suffix}").is_file()


@pytest.mark.parametrize("module", ["fast_capture", "fast_capture_stream"])
def test_the_type_stubs_describe_the_built_module(module):
    """The .pyi beside each native module is what editors read (they cannot
    look inside a compiled module). Regenerate with pybind11-stubgen when the
    bindings change; this fails if the stub and the build disagree."""
    import ast
    import importlib

    stub = NATIVE / f"{module}.pyi"
    assert stub.is_file()
    tree = ast.parse(stub.read_text())
    declared = next(set(ast.literal_eval(n.value)) for n in tree.body
                    if isinstance(n, (ast.Assign, ast.AnnAssign))
                    and getattr(getattr(n, "target", None) or n.targets[0], "id", "") == "__all__")
    try:
        built = importlib.import_module(f"backend.native_extensions.{module}")
    except ImportError:
        pytest.skip(f"{module} is not built for this interpreter (trinity bootstrap-env builds it)")
    public = {n for n in dir(built) if not n.startswith("_")}
    assert declared == public

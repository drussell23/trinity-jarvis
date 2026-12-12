"""The screen capture extension is loaded one way, never stale, and a rebuild after it is loaded is said at once.

Live session 2026-11-27 (reports/2026-11-27-live-session-problems.md, L5):
"what's on my screen" read the frame ring at 22:54:34 and so imported the
build on disk, older than its sources; 17 s later the frame pipeline rebuilt
it, but a native module loaded in a process cannot be replaced, and JARVIS's
display could not be seen for the rest of the session ("StreamConfig object
has no attribute skip_idle_frames"). The capture thread's error was only
logged, so the starter waited out its 5 s and said the wrong reason, and the
pipeline's own task raised into nothing ("Unhandled task exception").

The native module is never loaded here: the build's state and the module are stand-ins.
"""
from __future__ import annotations

import ast
import asyncio
import logging
import sys
import time
import types
from pathlib import Path

import pytest

from backend.core import native_build
from backend.vision import capture_extension as ce

REPO = Path(__file__).resolve().parents[2]


class Build:
    """What the build on disk is: stale or not, and its stamp."""

    def __init__(self, stale="", stamp="aaaa1111"):
        self.stale, self.stamp, self.ensured = stale, stamp, 0
        self.ensure_ok, self.ensure_reason = True, "current"


@pytest.fixture
def build(monkeypatch):
    found = Build()
    imported = []
    monkeypatch.delitem(sys.modules, ce.MODULE, raising=False)
    monkeypatch.setattr(native_build, "stale_reason", lambda artifact, current=None: found.stale)
    monkeypatch.setattr(native_build, "stamped", lambda artifact: found.stamp)
    monkeypatch.setattr(ce, "_artifact", lambda: object())

    async def ensure(artifact):
        found.ensured += 1
        if found.ensure_ok:
            found.stale = ""
        return native_build.BuildResult(found.ensure_ok, found.ensure_ok, found.ensure_reason)
    monkeypatch.setattr(native_build, "ensure", ensure)

    def import_module(name):
        assert name == ce.MODULE
        module = types.ModuleType(name)
        module.RingReader = object
        sys.modules[name] = module
        imported.append(module)
        return module
    monkeypatch.setattr(ce.importlib, "import_module", import_module)
    found.imported = imported
    ce.reset_for_tests()
    yield found
    ce.reset_for_tests()
    sys.modules.pop(ce.MODULE, None)


# ------------------------------------------------------------------ never a stale build
def test_a_build_older_than_its_sources_is_never_imported(build):
    build.stale = "its sources changed since it was built"
    module, why = ce.load()
    assert module is None and build.imported == [] and ce.MODULE not in sys.modules
    assert why == "the screen capture extension is not current here (its sources changed since it was built)"


def test_a_current_build_is_imported_once_and_its_build_is_known(build, caplog):
    caplog.set_level(logging.INFO, logger="backend.vision.capture_extension")
    first, why = ce.load()
    again, _ = ce.load()
    assert first is again and why == "" and len(build.imported) == 1 and ce._LOADED_STAMP == "aaaa1111"
    assert any("loaded the build of aaaa1111" in r.getMessage() for r in caplog.records)


def test_a_build_that_cannot_be_imported_says_why(build, monkeypatch):
    monkeypatch.setattr(ce.importlib, "import_module", lambda name: (_ for _ in ()).throw(ImportError("bad ABI")))
    module, why = ce.load()
    assert module is None and why == "the screen capture extension could not be loaded (ImportError: bad ABI)"


# ------------------------------------------------------------------ a rebuild after it is loaded
def test_a_rebuild_after_it_was_loaded_is_said_as_needing_a_restart_at_once(build):
    ce.load()
    build.stamp = "bbbb2222"                                           # rebuilt on disk, this process keeps the old
    module, why = ce.load()
    assert module is None and "restart JARVIS to use it" in why
    with pytest.raises(ce.Unavailable) as raised:
        asyncio.run(ce.ensure_loaded())
    assert raised.value.terminal is True and build.ensured == 0       # no rebuild into a loaded module


def test_a_module_someone_imported_directly_is_known_by_the_build_on_disk_then(build):
    sys.modules[ce.MODULE] = types.ModuleType(ce.MODULE)
    module, why = ce.load()
    assert module is sys.modules[ce.MODULE] and ce._LOADED_STAMP == "aaaa1111"
    build.stamp = "cccc3333"
    assert ce.load()[0] is None


def test_a_build_with_no_stamp_is_not_called_rebuilt(build):
    ce.load()
    build.stamp = ""
    assert ce.load()[0] is not None


# ------------------------------------------------------------------ ensure_loaded
def test_ensure_builds_a_stale_extension_and_then_loads_the_current_build(build):
    build.stale = "its sources changed since it was built"
    module = asyncio.run(ce.ensure_loaded())
    assert module is build.imported[0] and build.ensured == 1


def test_a_build_that_fails_is_said_and_is_not_terminal(build):
    build.stale, build.ensure_ok, build.ensure_reason = "not built", False, "cmake not found"
    with pytest.raises(ce.Unavailable) as raised:
        asyncio.run(ce.ensure_loaded())
    assert raised.value.terminal is False and raised.value.reason == (
        "the screen capture extension is not available: cmake not found")
    assert build.imported == []


def test_once_loaded_ensure_does_not_build_again(build):
    asyncio.run(ce.ensure_loaded())
    asyncio.run(ce.ensure_loaded())
    assert build.ensured == 1 and len(build.imported) == 1


def test_its_public_names_are_exactly_what_it_exports():
    assert set(ce.__all__) == {"MODULE", "Unavailable", "ensure_loaded", "load", "reset_for_tests"}
    assert all(hasattr(ce, name) for name in ce.__all__)


# ------------------------------------------------------------------ the readers ask it
def test_the_ring_reader_asks_the_loader_and_says_its_reason(build):
    from backend.vision import shm_frame_reader
    build.stale = "not built"
    extension, why = shm_frame_reader._extension()
    assert extension is None and "not current here (not built)" in why and build.imported == []


def _imports_of(path: Path) -> list:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and any(a.name == "fast_capture_stream" for a in node.names):
            found.append(node.lineno)
        elif isinstance(node, ast.ImportFrom) and (node.module or "").endswith("fast_capture_stream"):
            found.append(node.lineno)
        elif isinstance(node, ast.Import) and any(a.name.endswith("fast_capture_stream") for a in node.names):
            found.append(node.lineno)
    return found


def test_nothing_in_the_backend_imports_the_extension_but_its_loader():
    """The direct-run branch of macos_sck_stream and the hand-run
    native_extensions/test_sck_* scripts load it beside themselves, outside the package."""
    allowed = {"backend/vision/capture_extension.py", "backend/native_extensions/macos_sck_stream.py"}
    import subprocess
    named = subprocess.run(["git", "grep", "-l", "-F", "fast_capture_stream", "--", "backend/*.py"], cwd=REPO,
                           capture_output=True, text=True, check=False).stdout.split()
    assert "backend/vision/capture_extension.py" in named              # the search itself reaches files
    offenders = []
    for rel in named:
        path = REPO / rel
        if rel in allowed or rel.startswith("backend/native_extensions/test_sck_"):
            continue
        if _imports_of(path):
            offenders.append(rel)
    assert offenders == []
    source = (REPO / "backend/native_extensions/macos_sck_stream.py").read_text(encoding="utf-8")
    package_branch = source[source.index("if __package__:"):source.index("else:")]
    assert "capture_extension.load()" in package_branch and "import fast_capture_stream" not in package_branch


# ------------------------------------------------------------------ the pipeline
def _pipeline():
    from backend.vision.realtime.frame_pipeline import FramePipeline
    return FramePipeline(use_sck=True, display_id=16)


def test_a_capture_thread_that_fails_says_why_at_once_instead_of_waiting_out_its_bound(monkeypatch):
    pipeline = _pipeline()

    class StaleConfig:
        def __setattr__(self, name, value):
            if name == "skip_idle_frames":
                raise AttributeError("'StreamConfig' object has no attribute 'skip_idle_frames'")
            object.__setattr__(self, name, value)
    pipeline._extension = types.SimpleNamespace(StreamConfig=StaleConfig)
    monkeypatch.setenv("VISION_SHM_START_S", "5")
    began = time.monotonic()
    assert pipeline._start_sck_background_thread(15, 3) is False
    assert time.monotonic() - began < 1.0
    assert pipeline._start_error == ("the capture stream could not be set up: AttributeError: 'StreamConfig' "
                                     "object has no attribute 'skip_idle_frames'")


def test_a_stream_that_needs_a_restart_fails_terminally_and_is_never_retried(monkeypatch):
    pipeline = _pipeline()

    async def needs_restart():
        raise ce.Unavailable("rebuilt after JARVIS loaded it: restart JARVIS to use it", terminal=True)
    monkeypatch.setattr(ce, "ensure_loaded", needs_restart)
    with pytest.raises(RuntimeError, match="restart JARVIS"):
        asyncio.run(pipeline._shm_capture_loop())
    assert pipeline.failure_terminal is True


def test_a_build_that_is_not_available_yet_is_not_terminal(monkeypatch):
    pipeline = _pipeline()

    async def not_built():
        raise ce.Unavailable("the screen capture extension is not available: cmake not found", terminal=False)
    monkeypatch.setattr(ce, "ensure_loaded", not_built)
    with pytest.raises(RuntimeError):
        asyncio.run(pipeline._shm_capture_loop())
    assert pipeline.failure_terminal is False


def test_the_pipelines_own_task_says_its_failure_and_raises_into_nothing(monkeypatch):
    pipeline = _pipeline()

    async def fails():
        raise RuntimeError("the capture stream did not start")
    monkeypatch.setattr(pipeline, "_sck_capture_loop", fails)
    asyncio.run(pipeline._run_capture())                               # no exception escapes the task
    assert pipeline.failure == "the capture stream did not start"
    pipeline.failure = "said first"
    asyncio.run(pipeline._run_capture())
    assert pipeline.failure == "said first"                            # the first reason is kept


def test_the_pipelines_own_task_still_ends_when_cancelled(monkeypatch):
    pipeline = _pipeline()

    async def waits():
        await asyncio.sleep(60)
    monkeypatch.setattr(pipeline, "_sck_capture_loop", waits)

    async def go():
        task = asyncio.ensure_future(pipeline._run_capture())
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(go())
    assert pipeline.failure is None


def test_the_pipeline_starts_its_capture_through_the_task_that_reports():
    source = (REPO / "backend/vision/realtime/frame_pipeline.py").read_text(encoding="utf-8")
    start = source[source.index("    async def start(self)"):source.index("    async def stop(")]
    assert "self._run_capture()" in start and "self._sck_capture_loop()," not in start


# ------------------------------------------------------------------ what the gaps in the first run left open
def test_the_module_it_loads_is_the_one_the_build_makes(build):
    """The name the C++ declares and CMake builds, in the package beside the build script."""
    import re
    bindings = (REPO / "backend/native_extensions/src/python_stream_bindings.cpp").read_text(encoding="utf-8")
    cmake = (REPO / "backend/native_extensions/CMakeLists.txt").read_text(encoding="utf-8")
    declared = re.search(r"PYBIND11_MODULE\((\w+),", bindings).group(1)
    assert re.search(rf"pybind11_add_module\({declared}\b", cmake)
    assert ce.MODULE == f"backend.native_extensions.{declared}"


def test_a_reason_is_the_exceptions_own_words():
    raised = ce.Unavailable("restart JARVIS to use it", terminal=True)
    assert str(raised) == "restart JARVIS to use it" and raised.reason == str(raised) and raised.terminal is True


def test_a_rebuild_after_loading_is_logged_once_said(build, caplog):
    ce.load()
    build.stamp = "bbbb2222"
    caplog.set_level(logging.WARNING, logger="backend.vision.capture_extension")
    with pytest.raises(ce.Unavailable):
        asyncio.run(ce.ensure_loaded())
    assert [r.levelno for r in caplog.records if "restart JARVIS" in r.getMessage()] == [logging.WARNING]


def test_a_build_that_still_will_not_load_after_ensure_is_not_terminal(build, monkeypatch):
    """Built and current, yet not importable (or still said stale): a retry
    after a fix can help -- only a rebuild into a loaded module cannot."""
    monkeypatch.setattr(ce.importlib, "import_module", lambda name: (_ for _ in ()).throw(ImportError("bad ABI")))
    with pytest.raises(ce.Unavailable) as raised:
        asyncio.run(ce.ensure_loaded())
    assert raised.value.terminal is False and "could not be loaded" in raised.value.reason
    monkeypatch.setattr(native_build, "stale_reason", lambda artifact, current=None: "still older than its sources")
    with pytest.raises(ce.Unavailable) as raised:
        asyncio.run(ce.ensure_loaded())
    assert raised.value.terminal is False and "not current here" in raised.value.reason


def test_reset_forgets_the_build_it_loaded(build):
    ce.load()
    assert ce._LOADED_STAMP == "aaaa1111"
    ce.reset_for_tests()
    assert ce._LOADED_STAMP is None


@pytest.fixture
def stream_module():
    """macos_sck_stream loaded afresh for one test and gone after it. What a test loads under the
    stand-in build must not be what the next test finds: loaded here for the first time, the
    module used to stay behind saying capture is not available."""
    import backend.native_extensions as package
    name, short = "backend.native_extensions.macos_sck_stream", "macos_sck_stream"
    before, had = sys.modules.pop(name, None), package.__dict__.pop(short, None)

    def load():
        __import__(name)                # not importlib.import_module: the stand-in build replaces it
        return sys.modules[name]

    yield load
    sys.modules.pop(name, None)
    package.__dict__.pop(short, None)
    if before is not None:
        sys.modules[name] = before
    if had is not None:
        setattr(package, short, had)


def test_the_stream_module_says_whether_capture_is_available_from_the_loader(build, stream_module, caplog):
    import importlib
    build.stale = "its sources changed since it was built"
    sck = stream_module()
    caplog.set_level(logging.WARNING)
    sys.modules.pop(ce.MODULE, None)
    ce.reset_for_tests()
    stale = importlib.reload(sck)
    assert stale.SCK_AVAILABLE is False and stale.fast_capture_stream is None
    assert any("not available: the screen capture extension is not current here" in r.getMessage()
               for r in caplog.records)
    build.stale = ""
    current = importlib.reload(sck)
    assert current.SCK_AVAILABLE is True and current.fast_capture_stream is build.imported[-1]


def test_the_build_it_asks_about_is_native_builds_capture_stream(monkeypatch):
    marker = object()
    monkeypatch.setattr(native_build, "capture_stream", lambda: marker)
    assert ce._artifact() is marker

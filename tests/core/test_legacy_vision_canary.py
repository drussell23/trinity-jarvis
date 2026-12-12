"""The legacy-vision canary: which legacy vision modules a process loaded, read from sys.modules alone.

The operator's acceptance check for a live session is "0 legacy vision
modules loaded after boot" (Ferrari PR 2). ``backend.core.legacy_vision`` is
that check: the kernel logs it once its boot settles (STARTUP_COMPLETE), and
the backend answers it in ``/health`` (``legacy_vision``). Reading it never
imports or constructs anything.

No kernel is booted and no server is started: the module maps are stand-ins,
and the two wirings are read from the source.
"""
from __future__ import annotations

import ast
import logging
import subprocess
import sys
import types
from pathlib import Path

import pytest

from backend.core import legacy_vision as lv

REPO = Path(__file__).resolve().parents[2]
VMA = "backend.neural_mesh.agents.visual_monitor_agent"
FRAME = "backend.vision.frame_server"


def mod():
    return types.ModuleType("m")


# ------------------------------------------------------------------ the reading
def test_nothing_loaded_is_clean():
    assert lv.loaded({}) == []
    assert lv.snapshot({}) == {"clean": True, "loaded": {}, "watched": len(lv.LEGACY_VISION)}
    assert lv.report("kernel", {}) == f"[LegacyVision] kernel: 0 of {len(lv.LEGACY_VISION)} legacy vision modules loaded"


@pytest.mark.parametrize("spelling", [VMA, "neural_mesh.agents.visual_monitor_agent"])
def test_a_legacy_module_is_found_under_either_import_root(spelling):
    assert lv.loaded({spelling: mod()}) == [VMA]                       # named canonically
    shot = lv.snapshot({spelling: mod()})
    assert shot["clean"] is False and list(shot["loaded"]) == [VMA] and "PR2-8" in shot["loaded"][VMA]


def test_the_report_names_each_one_loaded_and_the_slice_that_removes_it():
    line = lv.report("backend", {FRAME: mod(), VMA: mod()})
    assert line == (f"[LegacyVision] backend: 2 of {len(lv.LEGACY_VISION)} legacy vision modules loaded: "
                    f"{FRAME} (removed by Ferrari PR2-3), {VMA} (removed by Ferrari PR2-8)")


def test_a_none_entry_and_a_neighbour_are_not_loaded():
    present = {VMA: None, "backend.neural_mesh.agents.visual_monitor_agent_v2": mod(),
               "backend.vision.frame_server_utils": mod(), "backend.vision": mod()}
    assert lv.loaded(present) == []


def test_it_reads_the_live_process_by_default(monkeypatch):
    monkeypatch.setitem(sys.modules, VMA, mod())
    assert VMA in lv.loaded() and lv.snapshot()["clean"] is False


def test_the_report_is_logged_once_info_when_clean_warning_when_not(caplog):
    log = logging.getLogger("canary-test")
    caplog.set_level(logging.INFO, logger="canary-test")
    assert lv.log_report(log, "kernel", {}).endswith("0 of 2 legacy vision modules loaded")
    lv.log_report(log, "kernel", {VMA: mod()})
    levels = [(r.levelno, r.getMessage().split(":")[1].strip()) for r in caplog.records]
    assert levels == [(logging.INFO, "0 of 2 legacy vision modules loaded"),
                      (logging.WARNING, "1 of 2 legacy vision modules loaded")]


def test_the_log_line_never_raises_and_a_failed_reading_says_so(caplog):
    class Broken(dict):
        def get(self, key, default=None):
            raise RuntimeError("modules unreadable")

    log = logging.getLogger("canary-test")
    caplog.set_level(logging.INFO, logger="canary-test")
    line = lv.log_report(log, "kernel", Broken())
    assert line == "[LegacyVision] kernel: could not be read (RuntimeError: modules unreadable)"
    assert [(r.levelno, r.getMessage()) for r in caplog.records] == [(logging.WARNING, line)]

    class Verbose(dict):
        def get(self, key, default=None):
            raise RuntimeError("x" * 1000)
    long_line = lv.log_report(log, "kernel", Verbose())
    assert len(long_line) == 300 and long_line.startswith("[LegacyVision] kernel: could not be read")

    class NoLog:
        def info(self, line):
            raise OSError("log closed")
        warning = info
    assert lv.log_report(NoLog(), "kernel", {}).endswith("0 of 2 legacy vision modules loaded")


def test_reading_it_imports_nothing():
    """In a fresh interpreter: asking the canary loads nothing more (its
    package's own ``__init__`` is the package's), and no legacy module."""
    code = ("import sys; from backend.core import legacy_vision as lv; "
            "mid=set(sys.modules); lv.snapshot(); lv.report('x'); "
            "assert set(sys.modules) == mid, set(sys.modules) - mid; "
            "assert not any(s in sys.modules for m in lv.LEGACY_VISION for s in lv._spellings(m))")
    done = subprocess.run([sys.executable, "-c", code], cwd=REPO, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]


# ------------------------------------------------------------------ the list stays true
def test_each_legacy_module_still_exists_or_has_a_tombstone():
    """A legacy module deleted without a tombstone could come back unseen."""
    from tests import host_paths as hp
    stones = {stone.module for stone in getattr(hp, "TOMBSTONES", ())}
    for module in lv.LEGACY_VISION:
        path = REPO / (module.replace(".", "/") + ".py")
        assert path.exists() or module in stones, f"{module} is gone without a tombstone"


# ------------------------------------------------------------------ wired where the operator reads it
def _function(path: str, name: str):
    tree = ast.parse((REPO / path).read_text(encoding="utf-8"))
    return next(n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)


def test_the_kernel_reports_it_once_its_boot_settles():
    handler = ast.unparse(_function("unified_supervisor.py", "_report_legacy_vision"))
    assert "event.event_type != SupervisorEventType.STARTUP_COMPLETE" in handler
    assert "log_report(self.logger, 'kernel')" in handler
    source = (REPO / "unified_supervisor.py").read_text(encoding="utf-8")
    assert source.count("_event_bus.subscribe(_report_legacy_vision)") == 1


def test_the_backends_health_answers_it():
    health = ast.unparse(_function("backend/main.py", "health_check"))
    assert "'legacy_vision': _legacy_vision_snapshot()" in health
    source = (REPO / "backend/main.py").read_text(encoding="utf-8")
    assert "from backend.core.legacy_vision import snapshot as _legacy_vision_snapshot" in source


def test_its_public_names_are_exactly_what_it_exports():
    assert set(lv.__all__) == {"LEGACY_VISION", "loaded", "log_report", "report", "snapshot"}
    assert all(hasattr(lv, name) for name in lv.__all__)

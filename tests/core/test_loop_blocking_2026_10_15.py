"""Regression tests for the event-loop stalls sampled on 2026-10-15.

loop-stalls.log (11:20-11:24) caught the loop thread inside:
  1. backend/main.py health_check -- synchronous probes in the /health body
  2. situational_awareness/core_engine._get_system_metadata -- subprocess.run
     of the macOS-only ``sw_vers`` every scan
  3. coding_council/trinity/message_queue._get_conn -- sqlite3 on the loop
and the boot log showed process_cleanup_manager:
  4. rmtree of the live interpreter's own __pycache__ (WinError 145 race)
  5. a ``python -c`` learning-engine "shutdown" that could only fail or no-op
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import os
import sqlite3
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# 2. Situational awareness: no subprocess for the OS version
# ---------------------------------------------------------------------------

def test_system_metadata_spawns_no_subprocess(monkeypatch):
    pytest.importorskip("numpy")
    pytest.importorskip("PIL")
    from backend.vision.situational_awareness import core_engine
    import subprocess

    def forbid(*_a: Any, **_k: Any):
        raise AssertionError("subprocess spawned from _get_system_metadata")

    monkeypatch.setattr(subprocess, "run", forbid)
    monkeypatch.setattr(subprocess, "Popen", forbid)
    core_engine._os_version.cache_clear()

    engine = core_engine.SituationalAwarenessEngine.__new__(
        core_engine.SituationalAwarenessEngine
    )
    meta = asyncio.run(engine._get_system_metadata())
    assert isinstance(meta["os_version"], str) and meta["os_version"]

    src = inspect.getsource(core_engine.SituationalAwarenessEngine._get_system_metadata)
    code = "\n".join(ln for ln in src.splitlines() if not ln.strip().startswith("#"))
    assert "sw_vers" not in code and "subprocess" not in code


# ---------------------------------------------------------------------------
# 1. /health: sync probes off-loop, and they only read built state
# ---------------------------------------------------------------------------

def _main_functions(*names: str):
    """Compile selected top-level functions from backend/main.py in isolation
    (importing main builds the whole FastAPI app)."""
    tree = ast.parse((REPO_ROOT / "backend" / "main.py").read_text(encoding="utf-8"))
    nodes = {n.name: n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    return nodes, [nodes[n] for n in names]


def test_health_check_offloads_sync_probes():
    nodes, _ = _main_functions()
    health = nodes["health_check"]
    src = ast.unparse(health) if hasattr(ast, "unparse") else ""
    calls = [
        n for n in ast.walk(health)
        if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "call_off_loop"
    ]
    assert calls, "health_check must run its synchronous probes via call_off_loop"
    assert calls[0].args[0].id == "_collect_sync_health_details"
    for forbidden in ("get_self_healer", "current_pressure", "os.path.exists"):
        assert forbidden not in src, f"{forbidden} back on the loop in health_check"


def test_sync_health_details_are_pure_reads():
    _, fn_nodes = _main_functions("_collect_sync_health_details")
    module = ast.Module(body=fn_nodes, type_ignores=[])
    ns: dict = {"os": os, "sys": sys, "Any": Any}
    exec(compile(module, "backend/main.py", "exec"), ns)

    details = ns["_collect_sync_health_details"](SimpleNamespace())
    assert details == {
        "ml_audio_system": {},
        "voice_unlock": {"enabled": False, "initialized": False},
        "component_manager": {"enabled": False},
    }


# ---------------------------------------------------------------------------
# 4 + 5. process_cleanup_manager
# ---------------------------------------------------------------------------

def _cleanup_manager(tmp_path):
    from backend.process_cleanup_manager import ProcessCleanupManager
    manager = ProcessCleanupManager.__new__(ProcessCleanupManager)
    manager.backend_path = tmp_path
    return manager


def test_cache_prune_keeps_live_pycache_and_removes_stale(tmp_path):
    pkg = tmp_path / "pkg"
    cache = pkg / "__pycache__"
    cache.mkdir(parents=True)
    (pkg / "live.py").write_text("x = 1\n")
    live_pyc = cache / "live.cpython-311.pyc"
    live_pyc.write_bytes(b"live")
    live_opt = cache / "live.cpython-39.opt-1.pyc"
    live_opt.write_bytes(b"live-opt")
    orphan_pyc = cache / "gone.cpython-311.pyc"
    orphan_pyc.write_bytes(b"orphan")
    legacy_sourceless = pkg / "deleted_module.pyc"
    legacy_sourceless.write_bytes(b"legacy")

    removed = _cleanup_manager(tmp_path)._clear_python_cache()

    assert live_pyc.exists() and live_opt.exists(), "live bytecode must be kept"
    assert cache.is_dir()
    assert not orphan_pyc.exists()
    assert not legacy_sourceless.exists()
    assert removed == 2


def test_cache_prune_tolerates_unremovable_entry(tmp_path, monkeypatch):
    cache = tmp_path / "__pycache__"
    cache.mkdir()
    stale = cache / "gone.cpython-311.pyc"
    stale.write_bytes(b"x")
    real_unlink = Path.unlink

    def locked(self, *a: Any, **k: Any):
        if self == stale:
            raise PermissionError(32, "in use")
        return real_unlink(self, *a, **k)

    monkeypatch.setattr(Path, "unlink", locked)
    assert _cleanup_manager(tmp_path)._clear_python_cache() == 0


def test_code_change_cleanup_spawns_no_learning_engine_subprocess():
    from backend.process_cleanup_manager import ProcessCleanupManager
    src = inspect.getsource(ProcessCleanupManager.cleanup_old_instances_on_code_change)
    code_lines = [ln for ln in src.splitlines() if not ln.strip().startswith("#")]
    body = "\n".join(code_lines)
    assert "shutdown_learning_engine" not in body
    assert "sys.executable" not in body

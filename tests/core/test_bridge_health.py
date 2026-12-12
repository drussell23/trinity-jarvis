"""/health reads the bridges that run -- it never imports, builds or starts one.

The first /health of the 2026-11-25 boot wedged the event loop 6.03 s importing
``backend.core.configuration`` (loop-stalls.log 10:52:11), for a getter that
did not exist; the Trinity bridge adapter was STARTED by a health read, and
the vision orchestrator could be built by one. Now each bridge is read from
its module's global, only if that module is already loaded.
"""
from __future__ import annotations

import ast
import sys
import types
from enum import Enum, auto
from pathlib import Path

import pytest

from backend.core import bridge_health as bh

ROOT = Path(__file__).resolve().parents[2]


class State(Enum):
    UNINITIALIZED = auto()
    INITIALIZING = auto()
    RUNNING = auto()
    DEGRADED = auto()
    SHUTTING_DOWN = auto()
    SHUTDOWN = auto()
    ERROR = auto()


def loaded(monkeypatch, bridge: bh.Bridge, instance, *, root: str = "") -> types.ModuleType:
    """Pretend *bridge*'s module is loaded (under *root*) holding *instance*;
    its getters would explode if anything called them."""
    module = types.ModuleType(root + bridge.module)
    setattr(module, bridge.attr, instance)

    def never(*_a, **_k):
        raise AssertionError("a health read must not call a getter")
    for getter in ("get_progress_bridge", "get_integration_bridge", "get_config_supervisor",
                   "get_security_supervisor", "get_resource_management_supervisor", "get_trinity_bridge"):
        setattr(module, getter, never)
    monkeypatch.setitem(sys.modules, root + bridge.module, module)
    return module


def bridge(key: str) -> bh.Bridge:
    return next(b for b in bh.BRIDGES if b.key == key)


@pytest.fixture
def nothing_loaded(monkeypatch):
    for b in bh.BRIDGES:
        for name in (b.module, f"backend.{b.module}"):
            monkeypatch.delitem(sys.modules, name, raising=False)


# -- nothing imported, nothing started ---------------------------------------------------------------------

def test_a_bridge_whose_module_was_never_imported_is_unavailable_and_stays_unimported(nothing_loaded):
    out = bh.snapshot()
    assert out == {"overall": "unavailable",
                   "bridges": {b.key: {"status": "unavailable", "initialized": False} for b in bh.BRIDGES}}
    for b in bh.BRIDGES:
        assert b.module not in sys.modules and f"backend.{b.module}" not in sys.modules


def test_a_loaded_module_with_no_instance_is_unavailable(nothing_loaded, monkeypatch):
    loaded(monkeypatch, bridge("trinity_bridge"), None)
    assert bh.read(bridge("trinity_bridge")) == {"status": "unavailable", "initialized": False}


def test_the_instance_is_found_under_either_import_root(nothing_loaded, monkeypatch):
    loaded(monkeypatch, bridge("context_integration"), object(), root="backend.")
    assert bh.read(bridge("context_integration")) == {"status": "healthy", "initialized": True}


def test_the_rows_name_the_globals_the_real_modules_keep():
    """Each row's module really keeps its running instance in that global
    (read from the source: no import)."""
    for b in bh.BRIDGES:
        source = (ROOT / "backend" / (b.module.replace(".", "/") + ".py")).read_text()
        tree = ast.parse(source)
        names = {t.id for n in tree.body if isinstance(n, (ast.Assign, ast.AnnAssign))
                 for t in (n.targets if isinstance(n, ast.Assign) else [n.target]) if isinstance(t, ast.Name)}
        assert b.attr in names, (b.module, b.attr)


# -- how each bridge reads ---------------------------------------------------------------------------------

@pytest.mark.parametrize("ready, expected", [(True, ("healthy", True)), (False, ("degraded", False))])
def test_the_progress_bridge_by_its_initialised_flag(nothing_loaded, monkeypatch, ready, expected):
    loaded(monkeypatch, bridge("supervisor_progress"), types.SimpleNamespace(_initialized=ready))
    got = bh.read(bridge("supervisor_progress"))
    assert (got["status"], got["initialized"]) == expected


@pytest.mark.parametrize("key", ["configuration", "security", "resource_management"])
@pytest.mark.parametrize("state, expected", [
    (State.RUNNING, ("healthy", True)), (State.DEGRADED, ("degraded", True)),
    (State.INITIALIZING, ("degraded", True)), (State.ERROR, ("error", True)),
    (State.UNINITIALIZED, ("unavailable", False)), (State.SHUTTING_DOWN, ("unavailable", False)),
    (State.SHUTDOWN, ("unavailable", False))])
def test_a_supervisor_coordinator_by_its_own_state(nothing_loaded, monkeypatch, key, state, expected):
    loaded(monkeypatch, bridge(key), types.SimpleNamespace(state=state))
    got = bh.read(bridge(key))
    assert (got["status"], got["initialized"]) == expected


@pytest.mark.parametrize("flag, expected", [(True, "healthy"), (False, "degraded"),
                                            (lambda: True, "healthy"), (lambda: False, "degraded")])
def test_the_trinity_bridge_by_its_health_flag_or_method(nothing_loaded, monkeypatch, flag, expected):
    loaded(monkeypatch, bridge("trinity_bridge"), types.SimpleNamespace(is_healthy=flag))
    assert bh.read(bridge("trinity_bridge")) == {"status": expected, "initialized": True}


def test_a_bridge_whose_health_cannot_be_read_is_an_error_and_the_others_still_read(nothing_loaded, monkeypatch):
    class Broken:
        @property
        def is_healthy(self):
            raise RuntimeError("x" * 300)
    loaded(monkeypatch, bridge("trinity_bridge"), Broken())
    loaded(monkeypatch, bridge("context_integration"), object())
    out = bh.snapshot()
    assert out["bridges"]["trinity_bridge"] == {"status": "error", "initialized": False, "error": "x" * 100}
    assert out["bridges"]["context_integration"]["status"] == "healthy"
    assert out["overall"] == "degraded"


@pytest.mark.parametrize("statuses, overall", [
    ([], "unavailable"), (["unavailable", "error"], "unavailable"), (["healthy", "unavailable"], "healthy"),
    (["healthy", "degraded"], "degraded"), (["healthy", "error"], "degraded"), (["healthy"], "healthy")])
def test_the_overall_status(statuses, overall):
    assert bh.overall({str(i): {"status": s} for i, s in enumerate(statuses)}) == overall


# -- /health itself: no import, no construction ------------------------------------------------------------

def _function(tree: ast.Module, name: str) -> ast.AST:
    return next(n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                and n.name == name)


def test_the_health_handlers_import_nothing_and_build_nothing():
    tree = ast.parse((ROOT / "backend" / "main.py").read_text())
    for name in ("health_check", "health_bridges", "_collect_bridge_health"):
        fn = _function(tree, name)
        imports = [n for n in ast.walk(fn) if isinstance(n, (ast.Import, ast.ImportFrom))]
        assert imports == [], (name, [ast.unparse(i) for i in imports])
        called = {getattr(c.func, "attr", None) or getattr(c.func, "id", None)
                  for c in ast.walk(fn) if isinstance(c, ast.Call)}
        assert not called & {"get_orchestrator", "get_trinity_bridge", "get_progress_bridge",
                             "get_config_supervisor", "get_security_supervisor",
                             "get_resource_management_supervisor", "import_module", "__import__"}, name


def test_an_instance_without_its_health_attribute_reads_degraded(nothing_loaded, monkeypatch):
    loaded(monkeypatch, bridge("supervisor_progress"), object())
    loaded(monkeypatch, bridge("trinity_bridge"), object())
    assert bh.read(bridge("supervisor_progress")) == {"status": "degraded", "initialized": False}
    assert bh.read(bridge("trinity_bridge")) == {"status": "degraded", "initialized": True}

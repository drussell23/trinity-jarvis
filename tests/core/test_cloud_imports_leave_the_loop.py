"""Google's cloud library is imported off the event loop when JARVIS starts.

``google.api_core`` reads the metadata of every installed package when it is
imported on a Python version Google is retiring: 3.34 s on the loop at the
start of 2026-12-31 01:45:14 (``loop-stalls.log``), reached through the
imports at the top of ``cloud_ml_router`` and ``gcp_vm_manager``.
"""
from __future__ import annotations

import asyncio
import importlib.abc
import importlib.util
import sys
import threading
from types import SimpleNamespace

import pytest

from backend.core.parallel_initializer import ParallelInitializer

_SOURCES = {
    "core.cloud_ml_router": """
async def get_cloud_ml_router():
    return SimpleNamespace(_current_backend=SimpleNamespace(value="local"))
""",
    "core.gcp_vm_manager": """
class VMManagerConfig(SimpleNamespace):
    pass

async def get_gcp_vm_manager(config):
    async def initialize():
        return None
    return SimpleNamespace(config=config, initialize=initialize)
""",
}
STEPS = [("_init_cloud_ml_router", "core.cloud_ml_router", "cloud_ml_router"),
         ("_init_gcp_vm_manager", "core.gcp_vm_manager", "gcp_vm_manager")]


class _StandIns(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """Stands for the cloud modules and notes which thread imported each."""

    def __init__(self, broken: bool = False) -> None:
        self.threads, self._broken = {}, broken

    def find_spec(self, name, path=None, target=None):
        return importlib.util.spec_from_loader(name, self) if name in _SOURCES else None

    def exec_module(self, module) -> None:
        self.threads[module.__name__] = threading.get_ident()
        if self._broken:
            raise ImportError("google-cloud-compute is not installed")
        module.SimpleNamespace = SimpleNamespace
        exec(_SOURCES[module.__name__], module.__dict__)


def _start(monkeypatch, step: str, finder: _StandIns):
    """Run one start-up step; ``(the app's state, the loop's thread)``."""
    for name in _SOURCES:
        # Recorded first, so what the stand-in leaves behind is taken out again.
        monkeypatch.setitem(sys.modules, name, None)
        del sys.modules[name]
    monkeypatch.setattr(sys, "meta_path", [finder, *sys.meta_path])
    state = SimpleNamespace()

    async def run() -> int:
        await getattr(ParallelInitializer, step)(SimpleNamespace(app=SimpleNamespace(state=state)))
        return threading.get_ident()

    return state, asyncio.run(run())


@pytest.mark.parametrize("step, module, kept", STEPS)
def test_the_cloud_library_is_not_imported_on_the_loop(monkeypatch, step, module, kept):
    finder = _StandIns()
    state, loop_thread = _start(monkeypatch, step, finder)
    assert getattr(state, kept) is not None
    assert finder.threads[module] != loop_thread


@pytest.mark.parametrize("step, module, kept", STEPS)
def test_a_start_without_the_cloud_library_goes_on(monkeypatch, step, module, kept):
    finder = _StandIns(broken=True)
    state, _ = _start(monkeypatch, step, finder)
    assert module in finder.threads
    assert getattr(state, kept, None) is None

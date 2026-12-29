"""A model registered ``lazy`` loads at its first use, once.

Until 2026-12-29 nothing started that load: ``register_model(lazy=True)`` made
the stand-in and queued nothing, so the first use waited out the queue timeout
and failed (YOLO, screen OCR and goal inference at boot).
"""
from __future__ import annotations

import ast
import asyncio
import subprocess
import sys
from pathlib import Path

import pytest

from backend.core import ai_loader

REPO = Path(__file__).resolve().parents[2]


class _Model:
    def hello(self, name: str) -> str:
        return f"hi {name}"

    def __call__(self, number: int) -> int:
        return number + 1


def _with_model(use, *, lazy: bool = True, loader=None):
    """Run *use(manager, proxy, loads)* on a registered model; the loads it caused."""
    loads: list = []

    def load():
        loads.append(1)
        return loader() if loader else _Model()

    async def run():
        manager = ai_loader.AsyncModelManager()
        proxy = manager.register_model("first_use", load, lazy=lazy, quantize=False)
        try:
            await asyncio.wait_for(use(manager, proxy, loads), 20)
        finally:
            await manager.shutdown()

    asyncio.run(run())
    return loads


def test_a_method_call_loads_the_model_and_answers():
    async def use(_manager, proxy, _loads):
        assert await proxy.hello("Derek") == "hi Derek"
        assert await proxy.wait_ready(5) and proxy.hello("again") == "hi again"

    assert len(_with_model(use)) == 1


def test_a_direct_call_loads_the_model_and_answers():
    async def use(_manager, proxy, _loads):
        assert await proxy(41) == 42

    assert len(_with_model(use)) == 1


def test_asking_for_it_to_be_loaded_loads_it():
    async def use(manager, _proxy, _loads):
        assert await manager.ensure_loaded("first_use", timeout=5)

    assert len(_with_model(use)) == 1


def test_many_first_uses_at_once_load_it_once():
    async def use(_manager, proxy, _loads):
        assert await asyncio.gather(*(proxy.hello(str(n)) for n in range(8))) == [f"hi {n}" for n in range(8)]

    assert len(_with_model(use)) == 1


def test_looking_at_it_does_not_load_it():
    """Status pages and contract checks read a model without using it."""
    async def use(_manager, proxy, loads):
        assert callable(proxy.hello) and repr(proxy) and proxy.metrics
        await asyncio.sleep(0)
        assert loads == [] and proxy.status is ai_loader.ModelStatus.GHOST

    assert _with_model(use) == []


def test_a_model_not_registered_lazy_loads_without_being_used():
    async def use(_manager, proxy, _loads):
        assert await asyncio.wait_for(proxy._ready_event.wait(), 5)

    assert len(_with_model(use, lazy=False)) == 1


def test_a_first_use_that_cannot_load_says_why_and_is_not_repeated():
    def broken():
        raise ValueError("no weights here")

    async def use(_manager, proxy, _loads):
        for _ in range(2):
            with pytest.raises(ValueError, match="no weights here"):
                await proxy.hello("x")

    assert len(_with_model(use, loader=broken)) == 1


def test_a_call_with_no_running_loop_is_refused_and_the_next_use_still_loads():
    loads: list = []

    async def register():
        manager = ai_loader.AsyncModelManager()
        return manager, manager.register_model("no_loop", lambda: (loads.append(1), _Model())[1],
                                               lazy=True, quantize=False)

    async def later(manager, proxy):
        assert await proxy.hello("x") == "hi x"
        await manager.shutdown()

    manager, proxy = asyncio.run(register())
    with pytest.raises(RuntimeError, match="no running event loop"):
        proxy(1)
    assert not proxy._pending_queue and loads == []
    asyncio.run(asyncio.wait_for(later(manager, proxy), 20))
    assert loads == [1]


def test_the_old_vision_analyzer_is_registered_for_first_use():
    """Boot builds none: it was built in every session and used in none (audit, 2026-12-29)."""
    tree = ast.parse((REPO / "backend/core/parallel_initializer.py").read_text(encoding="utf-8"))
    found = [{k.arg: k.value for k in node.keywords} for node in ast.walk(tree)
             if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "register_model"]
    mine = [k for k in found if isinstance(k.get("name"), ast.Constant) and k["name"].value == "vision_analyzer"]
    assert len(mine) == 1 and isinstance(mine[0].get("lazy"), ast.Constant) and mine[0]["lazy"].value is True


# ------------------------------------------------------------ looking for the engines
_LOOK = """
import sys
sys.path[:0] = [{repo!r}, {backend!r}]
class NoSound:
    def find_spec(self, name, path=None, target=None):
        if name == "sounddevice":
            raise OSError("this machine has no sound")
sys.meta_path.insert(0, NoSound())
from backend.core import ai_loader
print(ai_loader.OptimizationRouter()._probe_rust_engine(), [n for n in sys.modules if n.split(".")[0] == "voice_unlock"])
"""


def test_looking_for_the_rust_engine_loads_no_voice_code_and_needs_no_sound():
    """Any model's registration asks this. It used to import the old voice-unlock package, which opens
    the sound system, so a machine without one could register no model at all (GitHub, 2026-12-29)."""
    code = _LOOK.format(repo=str(REPO), backend=str(REPO / "backend"))
    ran = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, cwd=REPO)
    assert ran.returncode == 0, ran.stderr[-1500:]
    assert ran.stdout.strip().splitlines()[-1] == "(False, 'Rust extensions not compiled') []"


def test_the_rust_engine_is_there_when_its_extension_is_installed(monkeypatch, tmp_path):
    (tmp_path / "jarvis_rust_extensions.py").write_text("raise RuntimeError('looked for, never loaded')")
    monkeypatch.syspath_prepend(str(tmp_path))
    assert ai_loader.OptimizationRouter()._probe_rust_engine() == (True, None)

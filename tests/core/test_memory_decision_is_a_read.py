"""Asking whether memory is tight changes nothing.

``MLConfig.check_memory_pressure`` forced a full ``gc.collect()`` whenever
available RAM was under the local threshold, and the boot asks it on the
event loop. In the loop's stall dumps (2026-11-15..18) that frame is the one
named most often, and in three boots the first stall is the registry's whole
start-up time (1.65 s, 3.31 s, 5.42 s). A collection holds the interpreter
lock throughout, so it stalls the loop from any thread: the fix is that a
question does not collect.
"""
from __future__ import annotations

import ast
import asyncio
import gc
import inspect
import re
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.voice_unlock import ml_engine_registry as registry
from backend.voice_unlock.ml_engine_registry import MLConfig

REPO = Path(__file__).resolve().parents[2]
GB = 1024 ** 3


@pytest.fixture
def machine(monkeypatch):
    """A machine whose memory the test sets: ``machine(available, total)``."""
    import psutil

    state = SimpleNamespace(available=9.0, total=16.0, readings=0)

    def virtual_memory():
        state.readings += 1
        return SimpleNamespace(available=state.available * GB, total=state.total * GB, percent=50.0)
    monkeypatch.setattr(psutil, "virtual_memory", virtual_memory)
    monkeypatch.setattr(MLConfig, "RAM_THRESHOLD_LOCAL", 6.0)
    monkeypatch.setattr(MLConfig, "RAM_THRESHOLD_CRITICAL", 2.0)

    def set_to(available, total=16.0):
        state.available, state.total = available, total
        return state
    set_to.state = state
    return set_to


@pytest.fixture
def nothing_is_done(monkeypatch):
    """Every act the old "relief" performed, made loud."""
    done = []

    def collected(*_a, **_k):
        done.append("gc.collect")
        return 0

    def loop_started(*_a, **_k):
        done.append("new_event_loop")
        raise AssertionError("a memory question started an event loop")
    monkeypatch.setattr(gc, "collect", collected)
    monkeypatch.setattr(asyncio, "new_event_loop", loop_started)   # (asyncio.run builds its loop through asyncio.events)
    return done


def test_the_answer_follows_what_is_available_and_nothing_is_collected(machine, nothing_is_done):
    machine(9.0)
    assert MLConfig.check_memory_pressure() == (False, 9.0, "Sufficient RAM: 9.0GB >= 6.0GB")
    machine(4.5)                                   # the band the old relief ran in: every boot of a 16 GB Mac
    assert MLConfig.check_memory_pressure() == (True, 4.5, "Low RAM: 4.5GB < 6.0GB")
    machine(1.7)                                   # ...and its lower edge (0.8 x critical)
    assert MLConfig.check_memory_pressure() == (True, 1.7, "Critical RAM: 1.7GB < 2.0GB")
    machine(0.4)
    assert MLConfig.check_memory_pressure() == (True, 0.4, "Critical RAM: 0.4GB < 2.0GB")
    assert nothing_is_done == []


def test_asked_on_the_event_loop_it_is_still_only_a_reading(machine, nothing_is_done):
    state = machine(4.5)

    async def on_the_loop():
        return MLConfig.check_memory_pressure(), registry.get_ml_routing_status()["memory_pressure"]
    asked, status = asyncio.run(on_the_loop())
    assert asked == status == (True, 4.5, "Low RAM: 4.5GB < 6.0GB")
    assert nothing_is_done == [] and state.readings >= 2       # a status query collects nothing either


def test_asked_from_a_thread_with_no_loop_it_starts_none(machine, nothing_is_done):
    """Off the loop the old relief built an event loop of its own and ran the
    memory fallback's relief in it: a question that freed caches."""
    import threading

    machine(4.5)
    answers = []
    worker = threading.Thread(target=lambda: answers.append(MLConfig.check_memory_pressure()))
    worker.start()
    worker.join(30)
    assert answers == [(True, 4.5, "Low RAM: 4.5GB < 6.0GB")] and nothing_is_done == []


def test_one_reading_answers_both_figures(machine, nothing_is_done):
    state = machine(4.5)
    MLConfig.check_memory_pressure()
    assert state.readings == 1                                  # available and total come from the same instant


@pytest.mark.parametrize("total, available, expected", [
    (4.0, 3.1, (False, 3.1, "Sufficient RAM: 3.1GB >= 3.0GB")),         # under 8 GB: half the thresholds
    (4.0, 1.6, (True, 1.6, "Low RAM: 1.6GB < 3.0GB")),
    (4.0, 0.7, (True, 0.7, "Critical RAM: 0.7GB < 1.0GB")),
    (12.0, 4.6, (False, 4.6, "Sufficient RAM: 4.6GB >= 4.5GB")),         # under 16 GB: three quarters
    (12.0, 1.4, (True, 1.4, "Critical RAM: 1.4GB < 1.5GB")),
    (32.0, 5.9, (True, 5.9, "Low RAM: 5.9GB < 6.0GB")),
])
def test_the_thresholds_still_scale_with_the_machine(machine, nothing_is_done, total, available, expected):
    machine(available, total)
    assert MLConfig.check_memory_pressure() == expected and nothing_is_done == []


def test_thrashing_still_overrides_a_comfortable_figure(machine, nothing_is_done, monkeypatch):
    import backend.core.memory_quantizer as quantizer

    machine(9.0)
    monkeypatch.setattr(quantizer, "_memory_quantizer_instance",
                        SimpleNamespace(_thrash_state="emergency", _pagein_rate=4200.0), raising=False)
    use_cloud, available, reason = MLConfig.check_memory_pressure()
    assert use_cloud and available == 9.0 and "thrash EMERGENCY" in reason and "4200" in reason
    monkeypatch.setattr(quantizer, "_memory_quantizer_instance",
                        SimpleNamespace(_thrash_state="healthy", _pagein_rate=3.0), raising=False)
    assert MLConfig.check_memory_pressure() == (False, 9.0, "Sufficient RAM: 9.0GB >= 6.0GB")


def test_a_reading_that_fails_says_so_and_keeps_the_local_answer(monkeypatch, nothing_is_done):
    import psutil

    def broken():
        raise OSError("no reading")
    monkeypatch.setattr(psutil, "virtual_memory", broken)
    use_cloud, available, reason = MLConfig.check_memory_pressure()
    assert (use_cloud, available) == (False, 0.0) and "no reading" in reason and nothing_is_done == []


def test_nobody_can_ask_the_question_to_relieve_memory():
    """The parameter that asked for relief is gone: there is one answer to
    "is memory tight", whoever asks."""
    for method in (MLConfig.check_memory_pressure, MLConfig._memory_asks_for_cloud):
        assert list(inspect.signature(method).parameters) == []


def test_the_question_holds_no_act():
    """Read from the source: no collection, no event loop, no relief, no
    process -- in the question itself or in anything it is written with."""
    tree = ast.parse((REPO / "backend/voice_unlock/ml_engine_registry.py").read_text(encoding="utf-8"))
    config = next(n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == "MLConfig")
    asked = {fn.name: fn for fn in config.body if isinstance(fn, ast.FunctionDef)
             and fn.name in ("check_memory_pressure", "_memory_asks_for_cloud")}
    assert set(asked) == {"check_memory_pressure", "_memory_asks_for_cloud"}
    acts = {"collect", "new_event_loop", "run_until_complete", "attempt_local_relief", "get_local_memory_fallback",
            "run", "Popen", "check_output", "create_subprocess_exec", "sleep"}
    for name, fn in asked.items():
        called = {getattr(n.func, "attr", getattr(n.func, "id", "")) for n in ast.walk(fn) if isinstance(n, ast.Call)}
        imported = {a.name.split(".")[0] for n in ast.walk(fn) if isinstance(n, ast.Import) for a in n.names} | {
            (n.module or "").split(".")[-1] for n in ast.walk(fn) if isinstance(n, ast.ImportFrom)}
        assert not called & acts, (name, called & acts)
        assert not imported & {"gc", "subprocess", "asyncio", "gcp_vm_manager"}, (name, imported)


def _kernel_method(name: str) -> ast.AsyncFunctionDef:
    """One method of the kernel, parsed alone: the kernel is too big to parse whole."""
    kernel = (REPO / "unified_supervisor.py").read_text(encoding="utf-8")
    start = kernel.index(f"    async def {name}(")
    end = re.search(r"\n    (?:async )?def ", kernel[start + 1:]).start() + start + 1
    return ast.parse(textwrap.dedent(kernel[start:end])).body[0]


def test_relief_still_has_its_owner():
    """Relief was not deleted with the side effect: the kernel's self-heal
    owns it and still collects, and no longer reaches a cloud fallback."""
    heal = _kernel_method("_heal_memory_pressure")
    called = {getattr(n.func, "attr", getattr(n.func, "id", "")) for n in ast.walk(heal) if isinstance(n, ast.Call)}
    assert "collect" in called
    assert not called & {"attempt_local_relief", "get_local_memory_fallback"}, called

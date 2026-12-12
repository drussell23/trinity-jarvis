"""The in-process ML engines never run torch on the event loop, and load at boot only what policy asks.

2026-11-25 boot: Whisper's load (5.85 s, 10:52:04-10) and its warmup (part of
the 6.03 s at 10:52:10-16) ran ON the event loop -- ``_load_sync()`` and
``_warmup_sync()`` called inline -- for a model nothing had asked for (live
speech is the audio daemon's; in-process Whisper's one user is O+V's command
node). Now every engine's torch work runs on THE PyTorch thread
(``core.pytorch_executor``, which ECAPA's warmup already used), and whether an
engine loads at boot is policy (``ml_engines``) judged on the memory tier: one
held back is DEFERRED -- not awaited, not counted -- and loads on first use.
"""
from __future__ import annotations

import ast
import asyncio
import sys
import threading
import types
from pathlib import Path
from typing import List

import pytest

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = ROOT / "backend" / "voice_unlock" / "ml_engine_registry.py"


@pytest.fixture
def mer():
    from backend.voice_unlock import ml_engine_registry as module
    return module


@pytest.fixture
def registry(mer, monkeypatch):
    monkeypatch.setattr(mer.MLEngineRegistry, "_instance", None)
    made = mer.MLEngineRegistry()
    yield made
    mer.MLEngineRegistry._instance = None


# -- the boot plan ------------------------------------------------------------------------------------------

def test_an_engine_without_a_policy_row_loads_at_boot_as_before(mer):
    assert mer.boot_plan(["ecapa_tdnn"], rows={}, tier="critical") == {"ecapa_tdnn": "boot"}


def test_an_empty_boot_tier_list_never_loads_it_at_boot(mer):
    plan = mer.boot_plan(["whisper"], rows={"whisper": {"boot_tiers": []}}, tier="abundant")
    assert plan["whisper"] != "boot" and "never at boot" in plan["whisper"]


@pytest.mark.parametrize("tier, at_boot", [("abundant", True), ("ABUNDANT", True), ("optimal", True),
                                          ("elevated", False), (None, False)])
def test_listed_tiers_load_it_at_boot_and_any_other_or_unknown_does_not(mer, tier, at_boot):
    rows = {"whisper": {"boot_tiers": ["Abundant", "optimal"]}}
    verdict = mer.boot_plan(["whisper"], rows=rows, tier=tier)["whisper"]
    assert (verdict == "boot") is at_boot
    if not at_boot:
        assert f"memory {tier or 'unknown'}" in verdict and "abundant, optimal" in verdict


def test_an_unreadable_policy_loads_every_engine_at_boot(mer, monkeypatch):
    from backend.core import policy_file

    def broken(_name):
        raise OSError("no policy file")
    monkeypatch.setattr(policy_file, "section", broken)
    assert mer.boot_plan(["whisper", "ecapa_tdnn"]) == {"whisper": "boot", "ecapa_tdnn": "boot"}


def test_the_shipped_policy_holds_whisper_back_from_boot():
    from backend.core.policy_file import section
    assert section("ml_engines")["whisper"]["boot_tiers"] == []


def test_the_memory_tier_is_read_from_the_quantizer_never_measured(mer, monkeypatch):
    import backend.core.memory_quantizer as mq
    monkeypatch.setattr(mq, "_memory_quantizer_instance", None)
    assert mer.current_memory_tier() == (None, "unknown")
    fake = types.SimpleNamespace(current_tier=mq.MemoryTier.ELEVATED, _thrash_state="healthy")
    monkeypatch.setattr(mq, "_memory_quantizer_instance", fake)
    assert mer.current_memory_tier() == ("elevated", "healthy")


def test_the_ecapa_admission_reads_the_same_tier(registry, monkeypatch):
    import backend.core.memory_quantizer as mq
    for tier, allowed in ((mq.MemoryTier.CRITICAL, False), (mq.MemoryTier.EMERGENCY, False),
                          (mq.MemoryTier.ELEVATED, True)):
        monkeypatch.setattr(mq, "_memory_quantizer_instance",
                            types.SimpleNamespace(current_tier=tier, _thrash_state="healthy"))
        ok, reason = registry._is_local_startup_backend_allowed()
        assert ok is allowed and tier.value in reason
    monkeypatch.setattr(mq, "_memory_quantizer_instance",
                        types.SimpleNamespace(current_tier=mq.MemoryTier.ABUNDANT, _thrash_state="emergency"))
    assert registry._is_local_startup_backend_allowed() == (False, "memory_blocked_local:thrash=emergency")


# -- a deferred engine: not awaited, not counted, loaded on first use -----------------------------------------

def _deferring(mer, monkeypatch, names=("whisper",)):
    monkeypatch.setattr(mer, "boot_plan", lambda engines, **k: {
        n: ("loads on first use (test)" if n in names else "boot") for n in engines})


def test_a_deferred_engine_is_not_loaded_counted_or_awaited_by_the_prewarm(mer, registry, monkeypatch):
    if "whisper" not in registry._engines:
        pytest.skip("whisper is not enabled here")
    _deferring(mer, monkeypatch)
    loaded: List[str] = []
    for name, engine in registry._engines.items():
        async def load(*a, _n=name, _e=engine, **k):
            loaded.append(_n)
            _e._engine = object()
            _e.metrics.state = mer.EngineState.READY
            return True
        monkeypatch.setattr(engine, "load", load)
    monkeypatch.setattr(mer.MLConfig, "SKIP_PREWARM", False)
    monkeypatch.setattr(mer.MLConfig, "CLOUD_FIRST_MODE", False)
    monkeypatch.setattr(mer.MLConfig, "check_memory_pressure", classmethod(lambda cls: (False, 32.0, "plenty")))

    async def go():
        return await registry.prewarm_all_blocking(startup_decision=None)
    status = asyncio.run(go())
    assert "whisper" not in loaded and loaded                         # the rest loaded, whisper did not
    assert registry._engines["whisper"].metrics.state == mer.EngineState.DEFERRED
    assert status.total_count == len(registry._engines) - 1 == status.ready_count
    assert registry.is_ready and status.is_ready


def test_the_first_use_of_a_deferred_engine_loads_it_once(mer, registry, monkeypatch):
    if "whisper" not in registry._engines:
        pytest.skip("whisper is not enabled here")
    engine = registry._engines["whisper"]
    engine.metrics.state = mer.EngineState.DEFERRED
    loads: List[int] = []
    model = object()

    async def load(*a, **k):
        async with engine._lock:
            if engine.is_loaded:
                return True
            loads.append(1)
            await asyncio.sleep(0)
            engine._engine = model
            engine.metrics.state = mer.EngineState.READY
            return True
    monkeypatch.setattr(engine, "load", load)

    async def go():
        return await asyncio.gather(*(registry.engine_on_demand("whisper") for _ in range(5)))
    got = asyncio.run(go())
    assert loads == [1] and all(g is model for g in got)


def test_an_engine_that_is_not_enabled_or_cannot_load_is_said(mer, registry, monkeypatch):
    with pytest.raises(RuntimeError, match="not enabled"):
        asyncio.run(registry.engine_on_demand("no_such_engine"))
    if "whisper" not in registry._engines:
        return
    engine = registry._engines["whisper"]

    async def fail(*a, **k):
        engine.metrics.last_error = "no model file"
        return False
    monkeypatch.setattr(engine, "load", fail)
    with pytest.raises(RuntimeError, match="no model file"):
        asyncio.run(registry.engine_on_demand("whisper"))


# -- torch work on THE PyTorch thread -------------------------------------------------------------------------

def test_torch_work_runs_on_the_pytorch_thread_never_the_loop(mer):
    async def go():
        loop_thread = threading.get_ident()
        ran_on = await mer.on_pytorch_thread(threading.get_ident, op="INFERENCE", model_name="test")
        return loop_thread, ran_on
    loop_thread, ran_on = asyncio.run(go())
    assert ran_on != loop_thread


def test_the_op_name_maps_to_the_executors_own_op_type(mer, monkeypatch):
    from backend.core import async_offload
    seen = []

    class Executor:
        async def run(self, fn, *, op_type, model_name):
            seen.append((op_type, model_name))
            return fn()

    async def fake_import(dotted, *names):
        assert dotted == "backend.core.pytorch_executor" and names == ("pytorch_executor", "OpType")
        return Executor(), types.SimpleNamespace(MODEL_LOAD="model_load", INFERENCE="inference")
    monkeypatch.setattr(async_offload, "import_off_loop", fake_import)
    assert asyncio.run(mer.on_pytorch_thread(lambda: 7, op="MODEL_LOAD", model_name="whisper")) == 7
    assert seen == [("model_load", "whisper")]


def test_no_engine_calls_its_torch_work_inline():
    """In every engine wrapper, a ``*_sync`` function is HANDED to the
    PyTorch thread, never called in the async method itself."""
    tree = ast.parse(REGISTRY.read_text())
    for cls in (n for n in tree.body if isinstance(n, ast.ClassDef) and n.name.endswith("Wrapper")):
        for method in (m for m in cls.body if isinstance(m, ast.AsyncFunctionDef)
                       and m.name in ("_load_impl", "_warmup_impl")):
            inner = {f.name for f in ast.walk(method) if isinstance(f, ast.FunctionDef) and f.name.endswith("_sync")}
            inline = [c.func.id for c in ast.walk(method) if isinstance(c, ast.Call)
                      and isinstance(c.func, ast.Name) and c.func.id in inner]
            assert inline == [], f"{cls.name}.{method.name} runs {inline} on the loop"
    for name in ("WhisperWrapper", "SpeechBrainSTTWrapper"):
        source = ast.get_source_segment(REGISTRY.read_text(), next(
            n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == name)) or ""
        assert source.count("on_pytorch_thread(") == 2, name                 # its load and its warmup


def test_no_engine_load_or_warmup_is_bounded_by_a_number_written_in_code():
    """The engines' loads and warmups are bounded where they run (the
    PyTorch thread's adaptive timeout), not by a literal."""
    source = REGISTRY.read_text()
    tree = ast.parse(source)
    for cls in (n for n in tree.body if isinstance(n, ast.ClassDef) and n.name.endswith("Wrapper")):
        for call in (c for c in ast.walk(cls) if isinstance(c, ast.Call)):
            for kw in call.keywords:
                assert not (kw.arg == "timeout" and isinstance(kw.value, ast.Constant)), \
                    (cls.name, ast.unparse(call)[:80])


def test_the_pytorch_executor_is_one_module_under_both_names():
    import importlib
    a = importlib.import_module("backend.core.pytorch_executor")
    b = importlib.import_module("core.pytorch_executor")
    assert a is b and a.pytorch_executor is b.pytorch_executor


# -- the one in-process user loads it on first use, on the PyTorch thread ----------------------------------

def test_the_command_nodes_transcription_loads_whisper_on_first_use_off_the_loop(mer, monkeypatch):
    from backend.core.ouroboros.governance.command_node import semantic_phrase_match as spm
    asked, ran = [], []

    class Model:
        def transcribe(self, pcm, language, fp16):
            ran.append(threading.get_ident())
            return {"text": "hello there"}

    async def on_demand(name):
        asked.append(name)
        return Model()
    fake = types.SimpleNamespace(engine_on_demand=on_demand)
    monkeypatch.setattr(mer, "get_ml_registry_sync", lambda auto_create=True: fake)

    async def go():
        return threading.get_ident(), await spm._default_transcribe_fn(b"\x00\x01" * 800, 16000)
    loop_thread, text = asyncio.run(go())
    assert text == "hello there" and asked == ["whisper"] and ran and ran[0] != loop_thread


# -- the edges the mutation run found unpinned ------------------------------------------------------------

def test_a_tier_without_a_value_and_a_missing_thrash_state_still_read(mer, monkeypatch):
    import backend.core.memory_quantizer as mq
    monkeypatch.setattr(mq, "_memory_quantizer_instance", types.SimpleNamespace(current_tier="optimal"))
    assert mer.current_memory_tier() == ("optimal", "unknown")


def test_the_plan_reads_the_ml_engines_section(mer, monkeypatch):
    from backend.core import policy_file
    asked = []
    monkeypatch.setattr(policy_file, "section", lambda name: asked.append(name) or {"whisper": {"boot_tiers": []}})
    assert mer.boot_plan(["whisper"])["whisper"] != "boot" and asked == ["ml_engines"]


def test_a_deferred_engine_says_why_it_waits(mer, registry, monkeypatch):
    if "whisper" not in registry._engines:
        pytest.skip("whisper is not enabled here")
    _deferring(mer, monkeypatch)
    registry._apply_boot_plan()
    whisper = registry._engines["whisper"].metrics
    assert whisper.state == mer.EngineState.DEFERRED and whisper.last_error == "loads on first use (test)"
    assert "whisper" not in registry._due_at_boot()


def test_a_due_engine_not_loaded_is_not_ready(mer, registry, monkeypatch):
    engines = registry._engines
    if "whisper" not in engines or "ecapa_tdnn" not in engines:
        pytest.skip("whisper and ECAPA are not both enabled here")
    ecapa = engines["ecapa_tdnn"]
    ecapa._engine, ecapa.metrics.state = object(), mer.EngineState.READY
    assert not registry.is_ready                                       # whisper is due and not loaded
    engines["whisper"].metrics.state = mer.EngineState.DEFERRED
    assert registry.is_ready                                           # deferred: not awaited
    ecapa.metrics.state = mer.EngineState.UNINITIALIZED
    assert not registry.is_ready                                       # ECAPA is always awaited

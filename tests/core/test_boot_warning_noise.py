"""Two boot warnings that reported nothing wrong (2026-10-19).

* "Attempting executor recovery..." on every boot: the PyTorch executor is
  lazy, so its first job found no executor and an unset health flag and
  "recovered" it -- a first start logged as a fault.
* "Requested Pretrainer collection using symlinks on Windows": SpeechBrain
  defaults to symlinking cached model files, which Windows only allows with
  admin rights or developer mode.
"""
from __future__ import annotations

import logging
import sys

import pytest


# ------------------------------------------------------- the PyTorch executor
def _fresh_executor():
    from backend.core import pytorch_executor as pe
    ex = object.__new__(pe.PyTorchExecutor) if hasattr(pe, "PyTorchExecutor") else None
    if ex is None:
        cls = next(v for v in vars(pe).values()
                   if isinstance(v, type) and hasattr(v, "_maybe_recover"))
        ex = object.__new__(cls)
    import threading
    ex._lock = threading.RLock()
    ex._executor = None
    ex._thread_healthy = False
    created = []

    def create():
        created.append(True)
        ex._executor = object()
        ex._thread_healthy = True
        return ex._executor

    ex._create_executor = create
    ex._stats = type("S", (), {"recoveries": 0, "thread_restarts": 0})()
    return ex, created


def test_a_first_start_is_not_a_recovery(caplog):
    ex, created = _fresh_executor()
    with caplog.at_level(logging.WARNING):
        assert ex._maybe_recover() is True
    assert created == [True]
    assert ex._stats.recoveries == 0
    assert not [r for r in caplog.records if "recovery" in r.getMessage()]


def test_a_broken_executor_is_still_recovered(caplog):
    ex, created = _fresh_executor()
    ex._executor = object()                    # existed, then went unhealthy
    ex._check_health = lambda: True
    with caplog.at_level(logging.WARNING):
        assert ex._maybe_recover() is True
    assert ex._stats.recoveries == 1
    assert any("Attempting executor recovery" in r.getMessage() for r in caplog.records)


# ---------------------------------------------------- SpeechBrain file strategy
@pytest.fixture
def sb(monkeypatch):
    """The real SpeechBrain where installed; otherwise a stand-in with the
    same LocalStrategy members (the WSL test venv has no SpeechBrain; the
    live Windows load is verified separately)."""
    import enum
    import types
    pytest.importorskip("torchaudio", reason="speechbrain_engine needs the voice ML stack")
    try:
        from speechbrain.utils.fetching import LocalStrategy
    except ImportError:
        LocalStrategy = enum.Enum("LocalStrategy", "SYMLINK COPY COPY_SKIP_CACHE NO_LINK")
        fetching = types.ModuleType("speechbrain.utils.fetching")
        fetching.LocalStrategy = LocalStrategy
        for name, mod in (("speechbrain", types.ModuleType("speechbrain")),
                          ("speechbrain.utils", types.ModuleType("speechbrain.utils")),
                          ("speechbrain.utils.fetching", fetching)):
            monkeypatch.setitem(sys.modules, name, mod)
    from backend.voice.engines import speechbrain_engine
    return speechbrain_engine, LocalStrategy


def test_windows_copies_instead_of_symlinking(monkeypatch, sb):
    engine, LocalStrategy = sb
    monkeypatch.delenv("JARVIS_SPEECHBRAIN_LOCAL_STRATEGY", raising=False)
    monkeypatch.setattr(engine.sys, "platform", "win32")
    assert engine._default_local_strategy() is LocalStrategy.COPY


def test_other_platforms_keep_speechbrains_default(monkeypatch, sb):
    engine, _ = sb
    monkeypatch.delenv("JARVIS_SPEECHBRAIN_LOCAL_STRATEGY", raising=False)
    monkeypatch.setattr(engine.sys, "platform", "linux")
    assert engine._default_local_strategy() is None


def test_the_operator_can_choose(monkeypatch, sb):
    engine, LocalStrategy = sb
    monkeypatch.setenv("JARVIS_SPEECHBRAIN_LOCAL_STRATEGY", "copy_skip_cache")
    assert engine._default_local_strategy() is LocalStrategy.COPY_SKIP_CACHE
    monkeypatch.setenv("JARVIS_SPEECHBRAIN_LOCAL_STRATEGY", "nonsense")
    monkeypatch.setattr(engine.sys, "platform", "win32")
    assert engine._default_local_strategy() is LocalStrategy.COPY


def test_every_load_gets_the_strategy_unless_the_caller_chose(monkeypatch, sb):
    engine, LocalStrategy = sb
    seen = []

    class Model:
        @classmethod
        def from_hparams(cls, **kwargs):
            seen.append(kwargs.get("local_strategy"))
            return cls()

    monkeypatch.setattr(engine, "ensure_speechbrain_patches_applied", lambda: None)
    monkeypatch.setattr(engine, "_load_with_meta_tensor_recovery", lambda fn, name: fn())
    monkeypatch.setattr(engine, "_default_local_strategy", lambda: LocalStrategy.COPY)
    engine.safe_from_hparams(Model, model_name="m", source="s")
    engine.safe_from_hparams(Model, model_name="m", source="s", local_strategy=LocalStrategy.SYMLINK)
    assert seen == [LocalStrategy.COPY, LocalStrategy.SYMLINK]

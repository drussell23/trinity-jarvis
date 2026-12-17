"""The voice stack's boot warnings of 2026-10-14 20:08, each traced to a wrong answer.

* "'GhostModelProxy' object has no attribute '_lazy_initialized'": the AI
  Loader's proxy was installed AS the speaker verification service, and an
  adapter wrote a marker attribute nothing reads onto it.
* "Model speaker_verification failed to load" (bridge x3 + ERROR, AGI OS
  degraded): the loader returned None when no learning DB was attached yet,
  and the manager materialised None as "ready".

(The mesh bridge and its voice adapter, which the third warning came from,
were removed with the mesh runtime on 2026-12-16.)
"""
from __future__ import annotations

import asyncio
import importlib
import logging
import sys

import pytest

from backend.core import ai_loader


def test_a_loader_that_produces_nothing_is_unavailable_not_ready(caplog):
    manager = ai_loader.AsyncModelManager()
    proxy = ai_loader.GhostModelProxy("vad_silero")
    manager._proxies["vad_silero"] = proxy
    with caplog.at_level(logging.INFO, logger="jarvis.ai_loader"):
        asyncio.run(manager._background_load("vad_silero", lambda: None, ai_loader.ModelPriority.NORMAL))
    assert proxy.status == ai_loader.ModelStatus.UNAVAILABLE and not proxy.is_ready
    assert not any("materialized" in r.message or "ready!" in r.message for r in caplog.records)
    assert not any(r.levelno >= logging.ERROR for r in caplog.records)

    async def call():
        return await proxy.initialize()
    with pytest.raises(ai_loader.ModelUnavailable):
        asyncio.run(call())


def test_the_loader_module_is_one_module_under_both_names():
    sys.path.insert(0, "backend")
    try:
        bare = importlib.import_module("core.ai_loader")
    finally:
        sys.path.remove("backend")
    assert bare is ai_loader and bare.ModelUnavailable is ai_loader.ModelUnavailable


def test_the_service_accessor_never_returns_a_stand_in(monkeypatch):
    from backend.voice import speaker_verification_service as svs
    monkeypatch.setattr(svs, "_global_speaker_service", ai_loader.GhostModelProxy("speaker_verification"))
    monkeypatch.setattr(svs, "_speaker_verification_service", None)
    service = svs.speaker_verification_service_instance()
    assert isinstance(service, svs.SpeakerVerificationService)

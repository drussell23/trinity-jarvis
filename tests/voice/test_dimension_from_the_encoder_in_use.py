"""The speaker-embedding dimension is measured from the encoder that scores.

Every SLIM-mode boot (2026-11-16 and before) warned "SpeechBrain engine not
initialized — cannot detect dimension, using 192D fallback" -- about an engine
the service had just chosen not to have ("SpeechBrain SKIPPED"), while the
shared ECAPA encoder it scores with was loaded and never asked.
"""
from __future__ import annotations

import asyncio
import logging

import numpy as np

from backend.voice import speaker_verification_service as svs


def _service(*, registry_encoder: bool, embedding=None, engine=None):
    service = object.__new__(svs.SpeakerVerificationService)
    service.current_model_dimension = None
    service.speechbrain_engine = engine
    service._use_registry_encoder = registry_encoder
    asked = []

    async def extract(audio: bytes):
        asked.append(len(audio))
        return embedding
    service._extract_speaker_embedding = extract
    return service, asked


def test_with_no_engine_of_its_own_the_shared_encoder_is_measured(caplog):
    for embedding, dimension in ((np.zeros(192, dtype=np.float32), 192), (np.zeros((1, 256), dtype=np.float32), 256)):
        service, asked = _service(registry_encoder=True, embedding=embedding)
        with caplog.at_level(logging.WARNING, logger=svs.logger.name):
            caplog.clear()
            assert asyncio.run(service._detect_current_model_dimension()) == dimension
        assert asked and service.current_model_dimension == dimension      # measured, and kept
        assert not caplog.records                                          # nothing to warn about


def test_an_encoder_that_is_not_answering_yet_is_asked_again_next_time(caplog):
    service, asked = _service(registry_encoder=True, embedding=None)
    with caplog.at_level(logging.WARNING, logger=svs.logger.name):
        assert asyncio.run(service._detect_current_model_dimension()) == 192
    assert service.current_model_dimension is None and not caplog.records   # not assumed for good; not a fault
    service._extract_speaker_embedding = _service(registry_encoder=True, embedding=np.zeros(192))[0]._extract_speaker_embedding
    assert asyncio.run(service._detect_current_model_dimension()) == 192 and service.current_model_dimension == 192


def test_its_own_engine_is_measured_when_it_has_one():
    class Engine:
        async def extract_speaker_embedding(self, audio: bytes):
            return np.zeros((1, 512), dtype=np.float32)
    service, asked = _service(registry_encoder=True, engine=Engine())
    assert asyncio.run(service._detect_current_model_dimension()) == 512 and asked == []


def test_no_encoder_at_all_is_still_said(caplog, monkeypatch):
    monkeypatch.setattr(svs, "_ML_INIT_FAILURE", "", raising=False)
    service, asked = _service(registry_encoder=False)
    with caplog.at_level(logging.WARNING, logger=svs.logger.name):
        assert asyncio.run(service._detect_current_model_dimension()) == 192
    assert asked == [] and "not initialized" in caplog.text

"""Loading the stored speaker profile into the verifier.

Since the marks became derived per capture channel (``threshold = None`` at
load), two log lines still formatted the old per-profile threshold as a
number. The format raised, the ``except`` around each profile swallowed it,
and the verifier ran with ZERO profiles: every comparison was refused as
"no_profiles_loaded", the voice gate could verify nobody, and the barge-in
speaker match could never find the owner (2026-11-09: 36 refusals in one
session, "Found 1 profiles in database but failed to load any")."""
from __future__ import annotations

import asyncio
import logging
import sys
import types
from typing import Any, Dict, List

import numpy as np
import pytest

from backend.voice import speaker_verification_service as svs


class _DB:
    _initialized = True

    def __init__(self, profiles: List[Dict[str, Any]]) -> None:
        self._profiles = profiles

    async def get_all_speaker_profiles(self) -> List[Dict[str, Any]]:
        return self._profiles


def _profile(**extra: Any) -> Dict[str, Any]:
    emb = np.linspace(-1.0, 1.0, 192, dtype=np.float32)
    return {"speaker_name": "Owner", "speaker_id": 1, "voiceprint_embedding": emb.tobytes(),
            "total_samples": 272, "is_primary_user": True, "security_level": "standard", **extra}


def _service(debug: bool) -> Any:
    async def nothing(*_: Any, **__: Any) -> None:
        return None

    s = types.SimpleNamespace(
        learning_db=None, _owns_learning_db=True, enable_auto_migration=False, current_model_dimension=192,
        debug_mode=debug, speaker_profiles={}, profile_quality_scores={}, deferred=0,
        _detect_current_model_dimension=nothing, _project_voiceprints=nothing)
    s._schedule_deferred_profile_load = lambda: setattr(s, "deferred", s.deferred + 1)
    return s


@pytest.mark.parametrize("debug", [True, False])
def test_a_stored_profile_loads_whatever_is_logged(monkeypatch: pytest.MonkeyPatch, debug: bool,
                                                   caplog: pytest.LogCaptureFixture) -> None:
    db = _DB([_profile(pitch_mean_hz=118.0)])            # has acoustic features: the summary line is reached

    async def get_db() -> Any:
        return db
    monkeypatch.setitem(sys.modules, "intelligence.learning_database",
                        types.SimpleNamespace(get_learning_database=get_db))
    s = _service(debug)
    with caplog.at_level(logging.INFO, logger=svs.logger.name):
        asyncio.run(svs.SpeakerVerificationService._load_speaker_profiles(s))
    assert "Error loading profile" not in caplog.text and "failed to load any" not in caplog.text
    assert list(s.speaker_profiles) == ["Owner"] and s.deferred == 0
    p = s.speaker_profiles["Owner"]
    assert p["is_primary_user"] and p["embedding"].shape == (192,)
    # No per-profile threshold: the channel's derived mark decides, at verification.
    assert p["threshold"] is None and s.profile_quality_scores["Owner"]["threshold"] is None

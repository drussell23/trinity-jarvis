"""How aware JARVIS is between requests is ONE decision, the operator's
(JARVIS_AMBIENT_MODE): under "context" (their choice, 2026-11-13) nothing
captures the screen continuously and nothing is said unasked. 2026-11-14
07:37: the vision cortex captured every 3 s and said "app changed -- WhatsApp"
in macOS say's voice beside JARVIS's."""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from backend.core import ambient_context as ac


@pytest.mark.parametrize("value, continuous", [(None, False), ("context", False), ("CONTINUOUS", True),
                                               ("contnuous", False), ("", False)])
def test_the_policy_is_context_unless_the_operator_says_continuous(monkeypatch, value, continuous):
    if value is None:
        monkeypatch.delenv("JARVIS_AMBIENT_MODE", raising=False)
    else:
        monkeypatch.setenv("JARVIS_AMBIENT_MODE", value)
    assert ac.continuous_vision_allowed() is continuous
    assert ac.unprompted_speech_allowed() is continuous


def _cortex_event(monkeypatch, mode, narration=None):
    from backend.vision.realtime import vision_cortex as vc

    monkeypatch.setenv("JARVIS_AMBIENT_MODE", mode)
    if narration is None:
        monkeypatch.delenv("JARVIS_VISION_NARRATION_ENABLED", raising=False)
    else:
        monkeypatch.setenv("JARVIS_VISION_NARRATION_ENABLED", narration)
    cortex = vc.VisionCortex()
    with patch.object(vc, "_safe_say", new_callable=AsyncMock) as say:
        asyncio.run(cortex._narrate_event("app_changed", {"app_name": "WhatsApp"}))
    return say.await_count


def test_the_vision_cortex_says_nothing_unasked_under_context(monkeypatch):
    assert _cortex_event(monkeypatch, "context") == 0
    assert _cortex_event(monkeypatch, "continuous") == 1
    assert _cortex_event(monkeypatch, "context", narration="true") == 1      # the operator's explicit say
    assert _cortex_event(monkeypatch, "continuous", narration="false") == 0


def test_the_kernel_starts_continuous_vision_only_under_the_policy():
    import pathlib

    src = (pathlib.Path(__file__).resolve().parents[2] / "unified_supervisor.py").read_text()
    start = src.index('if _get_env_bool("JARVIS_VISION_CORTEX_ENABLED",')
    assert "continuous_vision_allowed()" in src[start:start + 120]

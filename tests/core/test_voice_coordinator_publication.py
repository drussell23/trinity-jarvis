"""The voice coordinator is published only once it is initialized.

2026-11-11: ``get_voice_coordinator`` assigned the global instance and THEN
awaited ``initialize()``. A second caller arriving in that window took the
fast path and got a coordinator with no engines and no personalities; the
flight check's voice probe did exactly that and reported
``Voice -- KeyError: <VoiceContext.RUNTIME: 'runtime'>``.
"""
from __future__ import annotations

import asyncio

import pytest

from backend.core import trinity_voice_coordinator as tvc


@pytest.fixture(autouse=True)
def _no_global(monkeypatch):
    monkeypatch.setattr(tvc, "_coordinator", None)
    yield


class _SlowCoordinator:
    """Initialization that takes a while, as the real one does (engine
    discovery, voice detection)."""

    def __init__(self, config=None):
        self.initialized = False

    async def initialize(self):
        await asyncio.sleep(0.2)
        self.initialized = True
        return True


async def test_a_caller_arriving_during_initialization_waits_for_it(monkeypatch):
    monkeypatch.setattr(tvc, "TrinityVoiceCoordinator", _SlowCoordinator)
    first = asyncio.ensure_future(tvc.get_voice_coordinator())
    await asyncio.sleep(0.05)                               # the first caller is mid-initialize
    assert tvc._coordinator is None                         # nothing is published yet
    second = await tvc.get_voice_coordinator()
    assert second.initialized is True
    assert await first is second                            # one coordinator, initialized once


async def test_a_failed_initialization_publishes_nothing(monkeypatch):
    class _Broken(_SlowCoordinator):
        async def initialize(self):
            raise RuntimeError("no audio device")
    monkeypatch.setattr(tvc, "TrinityVoiceCoordinator", _Broken)
    with pytest.raises(RuntimeError):
        await tvc.get_voice_coordinator()
    assert tvc._coordinator is None                         # the next caller tries again
    monkeypatch.setattr(tvc, "TrinityVoiceCoordinator", _SlowCoordinator)
    assert (await tvc.get_voice_coordinator()).initialized is True


def test_an_unknown_or_unloaded_context_never_raises():
    """render / announcements ask ``_get_personality``; indexing the table
    directly raised when it was empty."""
    coordinator = tvc.TrinityVoiceCoordinator.__new__(tvc.TrinityVoiceCoordinator)
    coordinator._personality_profiles = {}
    coordinator._detect_best_voice = lambda: "Daniel"
    personality = coordinator._get_personality(tvc.VoiceContext.RUNTIME)
    assert personality.voice_name == "Daniel"
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(tvc))
    direct = [n.lineno for n in ast.walk(tree)
              if isinstance(n, ast.Subscript) and isinstance(n.ctx, ast.Load)
              and ast.unparse(n.value) == "self._personality_profiles"]
    assert direct == [], f"direct index of the personality table at lines {direct}"

"""A turn that carries audio, in an audio test, never loads the real speaker model.

Its check goes through the real voice gate, whose ``VoiceIdentity.identify``
starts warming the model lazily. That load ran on after the test that
started it, and beside faiss's OpenMP runtime (loaded by an earlier test)
it crashed the run in libomp or hung it on the loader thread
(``tests/audio/conftest.py``). Here the real service's ``initialize`` -- the
model load -- refuses, and the turn's warm-up is awaited to its end.
"""
from __future__ import annotations

import asyncio

import pytest



def _wav() -> bytes:
    import io
    import wave
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x10\x00" * 16000)
    return out.getvalue()


def test_a_turn_with_audio_starts_no_load_of_the_real_speaker_model(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.hud import voice_identity as vi
    from backend.voice import speaker_verification_service as svs

    loads = []

    async def initialize(self, *a, **k):
        loads.append("initialize")
        raise AssertionError("an audio test loaded the real speaker model")
    monkeypatch.setattr(svs.SpeakerVerificationService, "initialize", initialize)
    vi.reset_voice_identity()                     # a fresh identity: cold, so the turn starts its warm-up

    async def go() -> None:
        # What the voice gate asks of a turn that carries audio (voice_gate._ask).
        identity = vi.get_voice_identity()
        await identity.identify(_wav(), sample="test")
        task = identity._warm_task
        assert task is not None, "identify did not start the warm-up"
        await asyncio.wait_for(task, timeout=5)
    try:
        asyncio.run(go())
    finally:
        vi.reset_voice_identity()
    assert loads == []

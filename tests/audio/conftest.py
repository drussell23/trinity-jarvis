"""Audio tests never load the real speaker model.

Two ways a test could: the voice loop pins it (``backend.voice_unlock.
model_pinning``) whenever a voice surface comes up, and a unit test's
surface is not one; and any turn that carries audio is checked by the real
voice gate, whose ``VoiceIdentity.identify`` starts warming the model
lazily (``start_warming`` -> ``_warm``: torch, speechbrain, ECAPA on a
loader thread). That second load ran on in the background of whichever test
started it. Beside another library's OpenMP runtime already in the process
(faiss, loaded by the learning database's sync in ``test_mac_audio_link``)
two OpenMP runtimes ran at once, and the run died (SIGSEGV in libomp) or
hung on the loader thread, depending on timing.

So here the warm-up loads nothing: the identity stays warming, and a turn's
check answers NOT_READY -- what it answered before, since the real load
never landed inside a test. Tests of the pin build their own
``VoiceModelPin``; tests of a ready identity stand one in."""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _no_real_model_pin(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("JARVIS_VOICE_PIN_ENABLED", "false")
    from backend.voice_unlock import model_pinning, tap_shadow

    model_pinning.reset_voice_model_pin()
    tap_shadow.reset_tap_shadow()
    from backend.hud import voice_identity

    async def _warm_loads_nothing(self) -> None:
        return None
    monkeypatch.setattr(voice_identity.VoiceIdentity, "_warm", _warm_loads_nothing)
    yield
    model_pinning.reset_voice_model_pin()
    tap_shadow.reset_tap_shadow()

"""The speaker model is loaded, locked in RAM and kept warm while a voice
surface is live (``backend.voice_unlock.model_pinning``)."""
from __future__ import annotations

import asyncio
import types
import wave
import io
from typing import Any, List, Optional

import pytest

from backend.voice_unlock import model_pinning as mp

torch = pytest.importorskip("torch")


class Encoder:
    """Shaped like SpeechBrain's EncoderClassifier: its modules are in ``mods``."""

    def __init__(self) -> None:
        self.mods = torch.nn.ModuleDict({"embedding_model": torch.nn.Sequential(
            torch.nn.Linear(64, 128), torch.nn.BatchNorm1d(128), torch.nn.Linear(128, 32))})


class Service:
    def __init__(self, delays: Optional[List[float]] = None, emb: Any = 1) -> None:
        self.calls: List[bytes] = []
        self.delays = list(delays or [])
        self.emb = emb

    async def _extract_speaker_embedding(self, clip: bytes) -> Any:
        self.calls.append(clip)
        if self.delays:
            await asyncio.sleep(self.delays.pop(0))
        return self.emb


class Voice:
    """Stands in for VoiceIdentity: ``service()`` joins the warm-up."""

    def __init__(self, svc: Any, fail_first: int = 0) -> None:
        self.svc, self.fail_first, self.asked = svc, fail_first, 0
        self._detail = "initialize() exceeded 5s"

    async def service(self) -> Any:
        self.asked += 1
        return None if self.asked <= self.fail_first else self.svc


@pytest.fixture(autouse=True)
def _fast(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("JARVIS_VOICE_PIN_ENABLED", "true")
    monkeypatch.setenv("JARVIS_VOICE_PIN_TOUCH_S", "1")
    monkeypatch.setenv("JARVIS_VOICE_PIN_RETRY_S", "0.1")
    monkeypatch.setattr(mp, "touch_interval_s", lambda: 0.02)
    monkeypatch.setattr(mp, "retry_base_s", lambda: 0.01)


async def until(cond: Any, seconds: float = 3.0) -> None:
    for _ in range(int(seconds / 0.01)):
        if cond():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition not reached")


def test_every_weight_is_found_once_and_locked_in_whole_pages() -> None:
    enc = Encoder()
    ranges, off_cpu = mp.tensor_ranges(enc)
    wanted = sum(t.numel() * t.element_size() for t in list(enc.mods.parameters()) + list(enc.mods.buffers())
                 if t.numel())
    assert off_cpu == 0 and sum(n for _, n in ranges) == wanted and len({a for a, _ in ranges}) == len(ranges)
    assert mp.tensor_ranges(enc.mods)[0] == ranges                       # a bare module is itself
    done, failed, err = mp.lock_ranges(ranges)
    assert failed == 0 and err == "" and done >= wanted                  # widened to pages: at least the weights
    undone, failed, _ = mp.lock_ranges(ranges, lock=False)
    assert failed == 0 and undone == done
    # An address that is not memory: refused, counted, never raised.
    assert mp.lock_ranges([(1 << 46, 4096)])[1] == 1


def test_engaged_it_loads_locks_and_keeps_touching() -> None:
    async def go() -> None:
        enc, svc = Encoder(), Service()
        voice = Voice(svc)
        pin = mp.VoiceModelPin(identity=voice, encoder=lambda: enc)
        pin.engage()
        pin.engage()                                                     # idempotent: one task
        await until(lambda: pin.touches >= 3)
        st = pin.status()
        assert st["state"] == mp.STATE_PINNED and st["locked_mb"] > 0 and "locked in RAM" in st["detail"]
        assert voice.asked == 1 and st["ready_after_s"] is not None and st["last_touch_ms"] is not None
        # A touch is what a match is: the verifier's shortest audio, through its extractor.
        with wave.open(io.BytesIO(svc.calls[0]), "rb") as w:
            assert w.getframerate() == 16000 and abs(w.getnframes() / 16000 - mp.touch_clip_s()) < 0.01
        pin.release()
        assert pin.status()["state"] == mp.STATE_IDLE and pin.locked_bytes == 0
        n = pin.touches
        await asyncio.sleep(0.08)
        assert pin.touches == n                                          # released: nothing touches it
    asyncio.run(go())


def test_a_warm_up_that_fails_is_tried_again_until_it_holds() -> None:
    async def go() -> None:
        voice = Voice(Service(), fail_first=2)
        pin = mp.VoiceModelPin(identity=voice, encoder=lambda: Encoder())
        pin.engage()
        await until(lambda: pin.state == mp.STATE_FAILED)
        assert "exceeded" in pin.detail
        await until(lambda: pin.touches >= 1)
        assert voice.asked == 3 and pin.state == mp.STATE_PINNED
        pin.release()
    asyncio.run(go())


def test_weights_that_cannot_be_locked_are_still_kept_warm_and_say_so() -> None:
    async def go() -> None:
        pin = mp.VoiceModelPin(identity=Voice(Service()), encoder=lambda: None)   # embeddings come from elsewhere
        pin.engage()
        await until(lambda: pin.touches >= 2)
        assert pin.state == mp.STATE_RESIDENT and pin.locked_bytes == 0 and "not locked" in pin.detail
        pin.release()
    asyncio.run(go())


def test_an_encoder_that_appears_later_is_locked_then() -> None:
    async def go() -> None:
        box: List[Any] = [None]                                          # the registry has not settled yet
        pin = mp.VoiceModelPin(identity=Voice(Service()), encoder=lambda: box[0])
        pin.engage()
        await until(lambda: pin.state == mp.STATE_RESIDENT and pin.touches >= 1)
        box[0] = Encoder()
        await until(lambda: pin.state == mp.STATE_PINNED)
        assert pin.locked_bytes > 0
        pin.release()
    asyncio.run(go())


def test_a_slow_touch_is_reported_with_the_memory_state(caplog: pytest.LogCaptureFixture) -> None:
    async def go() -> None:
        svc = Service(delays=[0, 0, 0, 0, 0.25])
        pin = mp.VoiceModelPin(identity=Voice(svc), encoder=lambda: Encoder())
        pin.engage()
        await until(lambda: pin.touches >= 6)
        assert (pin.worst_touch_ms or 0) >= 200
        pin.release()
    with caplog.at_level("WARNING", logger=mp.logger.name):
        asyncio.run(go())
    assert "not resident" in caplog.text and "memory" in caplog.text


def test_disabled_it_does_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    async def go() -> None:
        monkeypatch.setenv("JARVIS_VOICE_PIN_ENABLED", "false")
        voice = Voice(Service())
        pin = mp.VoiceModelPin(identity=voice, encoder=lambda: Encoder())
        pin.engage()
        await asyncio.sleep(0.05)
        assert voice.asked == 0 and pin.status()["state"] == mp.STATE_IDLE and pin.detail == "disabled"
    asyncio.run(go())

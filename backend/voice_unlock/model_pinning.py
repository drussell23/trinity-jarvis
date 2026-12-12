"""
model_pinning - the speaker model is loaded, locked in RAM and kept warm for
as long as JARVIS is listening.

WHY
---
The fast speaker match on a barge-in has a deadline measured in hundreds of
milliseconds. Two things made it miss (2026-11-09):

* ``VoiceIdentity`` warmed lazily, on the first command that needed a voice
  check. The ECAPA engine itself had been loaded 73 s into the session, but
  the layer that verifies with it was still COLD twelve minutes later, so
  the first match answered "not ready" and started loading it then -- during
  the very turn that needed it.
* Under memory pressure macOS pages out what is not being touched. A model
  that is loaded but idle is exactly that, and its first inference then waits
  on the disk.

WHAT THIS DOES
--------------
While a voice surface is live (``mac_voice_loop.install`` engages it; the
microphone is open from then on), one background task:

1. warms the voice authority NOW (``VoiceIdentity.start_warming``: imports
   off the event loop, the model through the one ECAPA facade) and waits for
   it, retrying with backoff if it fails;
2. locks the model's weights in physical memory (``mlock`` over every CPU
   tensor of the encoder, page-aligned): the kernel may not page them out;
3. keeps the inference path resident and MEASURED: every
   ``JARVIS_VOICE_PIN_TOUCH_S`` it embeds a short synthetic clip through the
   same extractor a match uses. The code pages, the allocator's arenas and
   the thread pool cannot be ``mlock``-ed piecemeal; touching them keeps them
   in the working set, and the latency of each touch is the evidence of
   whether a match would have been fast (logged when it is not).

WHAT IT DOES NOT CLAIM
----------------------
* The model is PyTorch on the CPU. It is not on the Apple Neural Engine;
  nothing here moves it there.
* ``mlock`` covers the weights, not the interpreter or libtorch. A touch
  that comes back slow says so; it cannot be made impossible from here.
* Weights on a GPU device are not lockable host memory and are reported so.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import ctypes
import ctypes.util
import io
import logging
import math
import mmap
import os
import struct
import time
import wave
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

STATE_IDLE = "idle"
STATE_WARMING = "warming"
STATE_PINNED = "pinned"          # loaded, weights locked
STATE_RESIDENT = "resident"      # loaded, kept warm, weights NOT lockable (see detail)
STATE_FAILED = "failed"


def _env_float(name: str, default: float, lo: float, hi: float) -> float:
    from backend.voice.voiceprint_enrollment import _env_float as env

    return env(name, default, lo, hi)


def pinning_enabled() -> bool:
    """``JARVIS_VOICE_PIN_ENABLED`` (default on)."""
    return (os.environ.get("JARVIS_VOICE_PIN_ENABLED", "") or "true").strip().lower() not in (
        "0", "false", "no", "off")


def touch_interval_s() -> float:
    """How often the inference path is exercised (``JARVIS_VOICE_PIN_TOUCH_S``)."""
    return _env_float("JARVIS_VOICE_PIN_TOUCH_S", 20.0, 1.0, 3600.0)


def touch_clip_s() -> float:
    """Length of the synthetic clip a touch embeds: the verifier's own
    shortest audio (``JARVIS_VOICE_VERIFY_MIN_S``) -- the size of a real match."""
    return _env_float("JARVIS_VOICE_VERIFY_MIN_S", 0.5, 0.05, 30.0)


def retry_base_s() -> float:
    """First wait before warming is tried again after a failure; doubles
    each time (``JARVIS_VOICE_PIN_RETRY_S``), up to the touch interval."""
    return _env_float("JARVIS_VOICE_PIN_RETRY_S", 2.0, 0.1, 600.0)


def synthetic_clip(seconds: float, rate: int = 16000) -> bytes:
    """A deterministic speech-band clip (16-bit WAV): a few harmonics under a
    syllable envelope. It only has to drive the whole extractor; its
    embedding is discarded."""
    n = max(1, int(seconds * rate))
    samples = []
    for i in range(n):
        t = i / rate
        v = sum(math.sin(2 * math.pi * 140 * h * t + h) / h for h in range(1, 6)) / 2.3
        samples.append(int(max(-1.0, min(1.0, 0.1 * (0.55 + 0.45 * math.sin(2 * math.pi * 4 * t)) * v)) * 32767))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(struct.pack(f"<{n}h", *samples))
    return buf.getvalue()


def _modules(encoder: Any) -> List[Any]:
    """The torch modules an encoder object holds (a SpeechBrain
    ``EncoderClassifier`` keeps them in ``mods``; a bare module is itself)."""
    import torch

    if isinstance(encoder, torch.nn.Module):
        return [encoder]
    found = [m for m in vars(encoder).values() if isinstance(m, torch.nn.Module)] if hasattr(encoder, "__dict__") else []
    mods = getattr(encoder, "mods", None)
    if isinstance(mods, torch.nn.Module) and not any(m is mods for m in found):
        found.append(mods)
    return found


def tensor_ranges(encoder: Any) -> Tuple[List[Tuple[int, int]], int]:
    """``([(address, bytes)], bytes_not_on_cpu)`` for every parameter and
    buffer of *encoder*, each storage once."""
    seen = set()
    ranges: List[Tuple[int, int]] = []
    off_cpu = 0
    for m in _modules(encoder):
        for t in list(m.parameters()) + list(m.buffers()):
            n = int(t.numel()) * int(t.element_size())
            if n == 0:
                continue
            if t.device.type != "cpu":
                off_cpu += n
                continue
            addr = int(t.data_ptr())
            if addr in seen:
                continue
            seen.add(addr)
            ranges.append((addr, n))
    return ranges, off_cpu


def lock_ranges(ranges: Iterable[Tuple[int, int]], *, lock: bool = True) -> Tuple[int, int, str]:
    """``mlock`` (or ``munlock``) each range, widened to whole pages.
    ``(bytes_done, ranges_failed, first_error)``. NEVER raises."""
    try:
        libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
        fn = libc.mlock if lock else libc.munlock
        fn.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        fn.restype = ctypes.c_int
    except Exception as exc:  # noqa: BLE001
        return 0, 0, f"{type(exc).__name__}: {exc}"
    page = mmap.PAGESIZE  # == resource.getpagesize() on POSIX; resource does not exist on Windows
    done, failed, first = 0, 0, ""
    for addr, n in ranges:
        start = addr & ~(page - 1)
        length = ((addr + n + page - 1) & ~(page - 1)) - start
        if fn(ctypes.c_void_p(start), ctypes.c_size_t(length)) == 0:
            done += length
        else:
            failed += 1
            first = first or os.strerror(ctypes.get_errno())
    return done, failed, first


class VoiceModelPin:
    """Keeps the speaker model loaded, locked and warm while engaged."""

    def __init__(self, *, identity: Any = None, encoder: Any = None) -> None:
        self._identity = identity
        self._encoder_fn = encoder
        self._task: Optional["asyncio.Task[Any]"] = None
        self._ranges: List[Tuple[int, int]] = []
        self.state = STATE_IDLE
        self.detail = ""
        self.locked_bytes = 0
        self.touches = 0
        self.last_touch_ms: Optional[float] = None
        self.worst_touch_ms: Optional[float] = None
        self.ready_after_s: Optional[float] = None
        from backend.core.ouroboros.governance.link_transport import RttEstimator

        #: Touch latencies (Jacobson/Karels): what "slow" is measured against.
        self.touch_latency = RttEstimator()

    def _voice(self) -> Any:
        if self._identity is None:
            from backend.hud.voice_identity import get_voice_identity

            return get_voice_identity()
        return self._identity

    def _encoder(self) -> Any:
        if self._encoder_fn is not None:
            return self._encoder_fn()
        # The ECAPA engine itself, as soon as IT is loaded. Not
        # ``get_ecapa_encoder_sync``: that answers None until every engine the
        # registry owns is ready, and the weights were left unlocked while the
        # model was already in use (live, 2026-11-09 19:38).
        from backend.voice_unlock.ml_engine_registry import get_ml_registry_sync

        registry = get_ml_registry_sync(auto_create=False)
        wrapper = registry.get_wrapper("ecapa_tdnn") if registry is not None else None
        if wrapper is None or not wrapper.is_loaded:
            return None
        return wrapper.get_engine()

    def engage(self) -> None:
        """A voice surface is live: load, lock and keep warm. Idempotent;
        restarts a task that ended. NEVER raises."""
        try:
            if not pinning_enabled():
                self.state, self.detail = STATE_IDLE, "disabled"
                return
            if self._task is not None and not self._task.done():
                return
            self._task = asyncio.get_event_loop().create_task(self._run())
        except Exception:  # noqa: BLE001 -- no loop, or shutting down
            logger.debug("[VoicePin] could not engage", exc_info=True)

    def release(self) -> None:
        """No voice surface any more: stop touching, unlock the weights."""
        if self._task is not None:
            self._task.cancel()
            self._task = None
        if self._ranges:
            lock_ranges(self._ranges, lock=False)
            self._ranges, self.locked_bytes = [], 0
        self.state = STATE_IDLE

    async def _run(self) -> None:
        t0 = time.monotonic()
        wait = retry_base_s()
        try:
            while True:
                self.state = STATE_WARMING
                voice = self._voice()
                svc = await voice.service()            # starts the warm-up and joins it
                if svc is not None:
                    break
                self.state, self.detail = STATE_FAILED, str(getattr(voice, "_detail", "") or "verifier did not load")
                logger.warning("[VoicePin] the speaker model is not loaded (%s); trying again in %.0f s",
                               self.detail, wait)
                await asyncio.sleep(wait)
                wait = min(wait * 2, touch_interval_s())
            self.ready_after_s = time.monotonic() - t0
            await self._lock()
            logger.info("[VoicePin] speaker model %s %.1f s after the voice surface came up: %s",
                        self.state, self.ready_after_s, self.detail)
            clip = synthetic_clip(touch_clip_s())
            while True:
                await self._touch(svc, clip)
                await asyncio.sleep(touch_interval_s())
                if self.state != STATE_PINNED:
                    # The encoder was not there to lock (its registry still
                    # settling): look again, and say so when it changes.
                    before = self.state
                    await self._lock()
                    if self.state != before:
                        logger.info("[VoicePin] speaker model now %s: %s", self.state, self.detail)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self.state, self.detail = STATE_FAILED, f"{type(exc).__name__}: {exc}"
            logger.warning("[VoicePin] stopped: %s", self.detail)

    async def _lock(self) -> None:
        """Lock the encoder's weights (off the loop: it walks the model)."""
        def work() -> Tuple[List[Tuple[int, int]], int, int, int, str]:
            encoder = self._encoder()
            if encoder is None:
                return [], 0, 0, 0, "no local encoder (embeddings come from another backend)"
            ranges, off_cpu = tensor_ranges(encoder)
            done, failed, err = lock_ranges(ranges)
            return ranges, off_cpu, done, failed, err

        try:
            ranges, off_cpu, done, failed, err = await asyncio.get_running_loop().run_in_executor(None, work)
        except Exception as exc:  # noqa: BLE001 -- not lockable: still kept warm
            ranges, off_cpu, done, failed, err = [], 0, 0, 0, f"{type(exc).__name__}: {exc}"
        self._ranges, self.locked_bytes = ranges, done
        if done and not failed:
            self.state = STATE_PINNED
            self.detail = f"{done / 1e6:.1f} MB of weights locked in RAM ({len(ranges)} tensors)"
        else:
            self.state = STATE_RESIDENT
            why = err or ("weights are not on the CPU" if off_cpu else "nothing to lock")
            self.detail = (f"kept warm, weights not locked: {why}"
                           + (f" ({done / 1e6:.1f} MB locked, {failed} range(s) refused)" if done else "")
                           + (f"; {off_cpu / 1e6:.1f} MB on a device" if off_cpu else ""))

    async def _touch(self, svc: Any, clip: bytes) -> None:
        t0 = time.monotonic()
        try:
            emb = await svc._extract_speaker_embedding(clip)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            emb = None
            logger.warning("[VoicePin] touch failed: %s: %s", type(exc).__name__, exc)
        ms = (time.monotonic() - t0) * 1000.0
        usual = self.touch_latency.srtt
        bound = None if usual is None else (usual + 4.0 * self.touch_latency._rttvar) * 1000.0
        self.touches += 1
        self.last_touch_ms = ms
        self.worst_touch_ms = max(self.worst_touch_ms or 0.0, ms)
        if emb is None:
            logger.warning("[VoicePin] the speaker model returned nothing for a %.0f ms touch", ms)
        elif bound is not None and ms > bound:
            logger.warning("[VoicePin] a touch took %.0f ms (usually within %.0f ms): the inference path was "
                           "not resident; memory %s", ms, bound, _memory_state())
        self.touch_latency.observe(ms / 1000.0)

    def status(self) -> Dict[str, Any]:
        return {"enabled": pinning_enabled(), "state": self.state, "detail": self.detail,
                "locked_mb": round(self.locked_bytes / 1e6, 1), "ready_after_s": self.ready_after_s,
                "touches": self.touches, "last_touch_ms": self.last_touch_ms,
                "worst_touch_ms": self.worst_touch_ms, "touch_interval_s": touch_interval_s()}


def _memory_state() -> str:
    try:
        from backend.audio.mac_voice_loop import memory_state

        return memory_state()
    except Exception:  # noqa: BLE001
        return "unknown"


_PIN: Optional[VoiceModelPin] = None


def get_voice_model_pin() -> VoiceModelPin:
    global _PIN
    if _PIN is None:
        _PIN = VoiceModelPin()
    return _PIN


def reset_voice_model_pin() -> None:
    """Testing seam."""
    global _PIN
    if _PIN is not None:
        _PIN.release()
    _PIN = None


__all__ = ["STATE_FAILED", "STATE_IDLE", "STATE_PINNED", "STATE_RESIDENT", "STATE_WARMING", "VoiceModelPin",
           "get_voice_model_pin", "lock_ranges", "pinning_enabled", "reset_voice_model_pin", "synthetic_clip",
           "tensor_ranges", "touch_interval_s"]

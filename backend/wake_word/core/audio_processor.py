"""Wake-word audio ingestion with resilient fallback capture."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

from ..config import get_config

logger = logging.getLogger(__name__)


@dataclass
class AudioFrame:
    """Single audio frame emitted by the processor."""

    data: bytes
    timestamp: float


class AudioProcessor:
    """
    Lightweight audio capture for wake-word detection.

    If `pyaudio` is unavailable, runs a deterministic silent fallback stream so
    wake-word service lifecycle remains healthy without hard import failure.
    """

    def __init__(self, callback: Optional[Callable[[AudioFrame], None]] = None) -> None:
        self._config = get_config().audio
        self._callback = callback
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._noise_floor = 0.0

    def calibrate_noise(self) -> bool:
        """Calibrate background noise (best-effort placeholder)."""
        self._noise_floor = 0.0
        return True

    def start(self) -> bool:
        """Start audio frame production."""
        if self._running:
            return True
        self._running = True
        self._thread = threading.Thread(
            target=self._capture_loop,
            name="wake_word_audio",
            daemon=True,
        )
        self._thread.start()
        return True

    def stop(self) -> None:
        """Stop audio frame production and join worker."""
        self._running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._thread = None

    def _capture_loop(self) -> None:
        chunk_size = int(self._config.chunk_size or 512)
        sample_rate = int(self._config.sample_rate or 16000)
        chunk_duration_s = max(0.005, chunk_size / float(sample_rate))

        try:
            import pyaudio  # type: ignore
        except Exception:
            logger.info("[WakeWord] pyaudio unavailable - using silent fallback stream")
            self._silent_loop(chunk_size, chunk_duration_s)
            return

        pa = None
        stream = None
        try:
            pa = pyaudio.PyAudio()
            stream = pa.open(
                format=pyaudio.paInt16,
                channels=int(self._config.channels or 1),
                rate=sample_rate,
                input=True,
                frames_per_buffer=chunk_size,
            )
            while self._running:
                data = stream.read(chunk_size, exception_on_overflow=False)
                if self._callback:
                    self._callback(AudioFrame(data=data, timestamp=time.time()))
        except Exception as exc:
            logger.warning("[WakeWord] Audio capture degraded: %s", exc)
            self._silent_loop(chunk_size, chunk_duration_s)
        finally:
            try:
                if stream is not None:
                    stream.stop_stream()
                    stream.close()
            except Exception:
                pass
            try:
                if pa is not None:
                    pa.terminate()
            except Exception:
                pass

    def _silent_loop(self, chunk_size: int, chunk_duration_s: float) -> None:
        """Fallback emitter to keep service lifecycle stable without audio backend."""
        silent = b"\x00\x00" * chunk_size
        while self._running:
            if self._callback:
                self._callback(AudioFrame(data=silent, timestamp=time.time()))
            time.sleep(chunk_duration_s)


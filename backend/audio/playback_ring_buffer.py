"""
Playback Ring Buffer for Real-Time Audio
=========================================

Ring buffer feeding audio to the sounddevice output callback. The callback
plays queued audio when there is some and silence when there is none. One
producer (the thread writing TTS audio) and one consumer (the callback).

Architecture:
    TTS / AudioBus  ──write()──▶  RingBuffer  ──read()──▶  sounddevice callback
                                                            (fills outdata)

Two forms, one interface:

* with the DSP extension (``backend.audio.dsp_core`` -> ``jarvis_dsp_core.PcmRing``,
  Rust) the ring is lock-free: neither side ever waits for the other, so the
  callback cannot be held up by the thread that feeds it;
* without it, this module's own NumPy ring under a lock, as before.

A barge-in (:meth:`PlaybackRingBuffer.flush`) no longer drops the voice at
whatever sample it had reached -- a step from the signal's value to silence,
heard as a pop. Told the stream's sample rate, it plays a short faded tail of
what was queued (``dsp_core.stop_fade_samples``: ``JARVIS_AUDIO_STOP_FADE_MS``,
ending on a zero crossing) and discards the rest. Not told a rate, it cuts as
it always did.
"""

from __future__ import annotations

import logging
import threading
from typing import Optional

import numpy as np

from backend.audio import dsp_core

logger = logging.getLogger(__name__)


class PlaybackRingBuffer:
    """
    Fixed-capacity ring buffer for float32 mono audio frames.

    Thread-safety: one writer thread (AudioBus) and one reader thread (the
    sounddevice callback). With the DSP extension neither waits for the other
    (:attr:`lock_free`); without it a lock serialises them.

    Overflow policy: frames that do not fit are not written (``write`` says
    how many were) -- audio not yet played is never written over.
    """

    def __init__(self, capacity_frames: int = 96000):
        """
        Args:
            capacity_frames: Total buffer capacity in samples.
                Default 96000 = 2 seconds at 48 kHz.
        """
        self._capacity = capacity_frames
        # One slot stays free, as it always has (``free_space`` counts on it).
        self._native = dsp_core.new_ring(capacity_frames - 1)
        self._buf = np.zeros(capacity_frames if self._native is None else 0, dtype=np.float32)
        self._write_pos = 0
        self._read_pos = 0
        self._lock = threading.Lock()
        #: A block the callback's output is read through when it cannot be
        #: borrowed as it is (a strided view of a multi-channel block).
        self._scratch = np.zeros(0, dtype=np.float32)

    @property
    def lock_free(self) -> bool:
        """Whether this ring is the DSP extension's (no lock on either side)."""
        return self._native is not None

    @property
    def capacity(self) -> int:
        return self._capacity

    @property
    def available(self) -> int:
        """Number of frames that will still be played."""
        if self._native is not None:
            return int(self._native.available)
        with self._lock:
            return self._available_unlocked()

    def _available_unlocked(self) -> int:
        diff = self._write_pos - self._read_pos
        if diff < 0:
            diff += self._capacity
        return diff

    @property
    def free_space(self) -> int:
        """Number of frames that can be written before overflow."""
        if self._native is not None:
            return int(self._native.free)
        return self._capacity - self.available - 1

    def write(self, data: np.ndarray) -> int:
        """
        Write audio frames into the buffer.

        Args:
            data: float32 mono audio array.

        Returns:
            Number of frames actually written (may be less than len(data)
            if buffer is nearly full).
        """
        n = len(data)
        if n == 0:
            return 0
        if self._native is not None:
            if not dsp_core._borrowable(data, writable=False):
                data = np.ascontiguousarray(data, dtype=np.float32)
            return int(self._native.write(data))

        with self._lock:
            free = self._capacity - self._available_unlocked() - 1
            if free <= 0:
                return 0

            to_write = min(n, free)
            wp = self._write_pos

            # How many frames fit before wrap-around?
            first_chunk = min(to_write, self._capacity - wp)
            self._buf[wp:wp + first_chunk] = data[:first_chunk]

            remainder = to_write - first_chunk
            if remainder > 0:
                self._buf[:remainder] = data[first_chunk:first_chunk + remainder]

            self._write_pos = (wp + to_write) % self._capacity
            return to_write

    def read(self, out: np.ndarray) -> int:
        """
        Read frames into the provided output array.

        Fills `out` with buffered audio. If fewer frames are available
        than requested, the remainder of `out` is zero-filled (silence).

        Args:
            out: Pre-allocated float32 array to fill.

        Returns:
            Number of actual audio frames copied (rest is silence).
        """
        n = len(out)
        if self._native is not None:
            if dsp_core._borrowable(out, writable=True):
                return int(self._native.read(out, True))
            if len(self._scratch) < n:
                self._scratch = np.zeros(n, dtype=np.float32)
            block = self._scratch[:n]
            got = int(self._native.read(block, True))
            out[:] = block
            return got
        with self._lock:
            avail = self._available_unlocked()
            to_read = min(n, avail)

            if to_read == 0:
                out[:] = 0.0
                return 0

            rp = self._read_pos
            first_chunk = min(to_read, self._capacity - rp)
            out[:first_chunk] = self._buf[rp:rp + first_chunk]

            remainder = to_read - first_chunk
            if remainder > 0:
                out[first_chunk:first_chunk + remainder] = self._buf[:remainder]

            # Zero-fill the rest
            if to_read < n:
                out[to_read:] = 0.0

            self._read_pos = (rp + to_read) % self._capacity
            return to_read

    def peek(self, n: int) -> np.ndarray:
        """
        Read up to `n` frames without advancing the read pointer.
        Used by AEC to get the most recent output reference.

        Returns:
            Copy of buffered audio (may be shorter than `n`).
        """
        if self._native is not None:
            result = np.empty(max(0, int(n)), dtype=np.float32)
            return result[:int(self._native.peek(result))]
        with self._lock:
            avail = self._available_unlocked()
            to_peek = min(n, avail)
            if to_peek == 0:
                return np.zeros(0, dtype=np.float32)

            rp = self._read_pos
            first_chunk = min(to_peek, self._capacity - rp)
            result = np.empty(to_peek, dtype=np.float32)
            result[:first_chunk] = self._buf[rp:rp + first_chunk]

            remainder = to_peek - first_chunk
            if remainder > 0:
                result[first_chunk:] = self._buf[:remainder]

            return result

    def flush(self, sample_rate: Optional[float] = None) -> int:
        """
        Stop what is queued. Used for barge-in.

        Args:
            sample_rate: the rate the callback plays at. Given, the voice ends
                in a short fade (``dsp_core.stop_fade_samples``) instead of
                at whatever sample it had reached; None cuts.

        Returns:
            Number of queued frames that will not be played in full.
        """
        fade, snap = dsp_core.stop_fade_samples(sample_rate) if sample_rate else (0, 0)
        if self._native is not None:
            return int(self._native.flush(fade, snap))
        with self._lock:
            queued = self._available_unlocked()
            tail = min(fade, queued)
            if tail:
                # The tail is faded where it lies, and the ring ends after it.
                at = (self._read_pos + np.arange(tail)) % self._capacity
                block = self._buf[at]
                dsp_core.fade_out(block, 0, tail, min(snap, tail))
                self._buf[at] = block
            self._write_pos = (self._read_pos + tail) % self._capacity
            return queued

    def get_last_output_frame(self, frame_size: int) -> np.ndarray:
        """
        Get the most recently *read* frame for AEC reference.
        Returns the last `frame_size` samples that were consumed by the
        output callback.

        If not enough history, returns zero-padded array.
        """
        if self._native is not None:
            result = np.empty(frame_size, dtype=np.float32)
            self._native.last_read(result)
            return result
        with self._lock:
            # The read pointer points to the NEXT frame to read.
            # The last consumed frame ends at read_pos.
            end = self._read_pos
            start = (end - frame_size) % self._capacity

            result = np.empty(frame_size, dtype=np.float32)
            if start < end:
                actual = end - start
                result[:actual] = self._buf[start:end]
                if actual < frame_size:
                    result[actual:] = 0.0
            else:
                first_part = self._capacity - start
                if first_part >= frame_size:
                    result[:] = self._buf[start:start + frame_size]
                else:
                    result[:first_part] = self._buf[start:]
                    remainder = frame_size - first_part
                    result[first_part:first_part + remainder] = self._buf[:remainder]

            return result

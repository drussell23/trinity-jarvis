"""Work the 2026-11-15 boots ran on the event loop, moved to where it belongs.

* the speaker model's dimension probe hands the decoder headerless PCM; the
  container decoders were tried first and librosa was IMPORTED on the loop
  (4.0 s, 08:47:40) only to refuse it;
* the hot-reload watcher walked the repository for its file types on the loop
  (08:49:07) -- the hashing beside it was already off;
* the vision handler's subsystems: tests/core/test_vision_handler_off_loop.py
  (its own process state: the speech engine's import-time torchvision shim
  must not precede it).
"""
from __future__ import annotations

import asyncio
import struct
import threading

import numpy as np
import pytest


def test_headerless_samples_have_no_container_and_real_containers_do():
    from backend.voice.engines.speechbrain_engine import audio_container

    pcm = (np.sin(np.linspace(0, 400, 16000)) * 8000).astype(np.int16).tobytes()
    assert audio_container(pcm) is None and audio_container(b"") is None
    wav = b"RIFF" + struct.pack("<I", 36) + b"WAVEfmt "
    assert audio_container(wav) == "wav"
    assert audio_container(b"fLaC\x00") == "flac" and audio_container(b"OggS\x00") == "ogg"
    assert audio_container(b"\x00\x00\x00\x20ftypM4A ") == "mp4"


def test_headerless_samples_go_straight_to_the_raw_reading(monkeypatch):
    from backend.voice.engines import speechbrain_engine as se

    engine = se.SpeechBrainEngine.__new__(se.SpeechBrainEngine)
    tried = []

    def refusing(name):
        async def decode(_data):
            tried.append(name)
            return None, None
        return decode

    for name in ("_try_soundfile_decode", "_try_pydub_decode", "_try_librosa_decode"):
        monkeypatch.setattr(engine, name, refusing(name), raising=False)
    pcm = (np.random.default_rng(0).standard_normal(16000) * 3000).astype(np.int16).tobytes()

    async def run():
        return await engine._audio_bytes_to_tensor(pcm)

    tensor, rate = asyncio.run(run())
    assert tried == [] and rate == 16000 and tensor is not None

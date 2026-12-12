"""Every caller finds the same ffmpeg -- the operator's, PATH's, or the bundled one.

2026-10-15: two decoders looked for ffmpeg on PATH alone; this Windows host
has none, so every web-app voice clip failed to decode and no voiceprint
could be built or checked.
"""
from __future__ import annotations

import sys
import types

import pytest

from backend.core import media_tools


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    media_tools.ffmpeg_executable.cache_clear()
    monkeypatch.delenv("JARVIS_FFMPEG", raising=False)
    yield
    media_tools.ffmpeg_executable.cache_clear()


def test_the_operators_choice_wins(monkeypatch, tmp_path):
    binary = tmp_path / "ffmpeg-custom.exe"
    binary.write_bytes(b"")
    monkeypatch.setenv("JARVIS_FFMPEG", str(binary))
    monkeypatch.setattr(media_tools.shutil, "which", lambda _n: "/usr/bin/ffmpeg")
    assert media_tools.ffmpeg_executable() == str(binary)


def test_a_missing_named_binary_falls_through_to_path(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_FFMPEG", str(tmp_path / "nope.exe"))
    monkeypatch.setattr(media_tools.shutil, "which", lambda _n: "/usr/bin/ffmpeg")
    assert media_tools.ffmpeg_executable() == "/usr/bin/ffmpeg"


def test_without_a_system_ffmpeg_the_bundled_one_is_used(monkeypatch, tmp_path):
    bundled = tmp_path / "ffmpeg-win-x86_64.exe"
    bundled.write_bytes(b"")
    monkeypatch.setattr(media_tools.shutil, "which", lambda _n: None)
    monkeypatch.setitem(sys.modules, "imageio_ffmpeg",
                        types.SimpleNamespace(get_ffmpeg_exe=lambda: str(bundled)))
    assert media_tools.ffmpeg_executable() == str(bundled)


def test_no_ffmpeg_anywhere_is_none_and_the_decoder_says_so(monkeypatch):
    import asyncio
    from backend.utils import fork_safe_subprocess as fss

    monkeypatch.setattr(media_tools.shutil, "which", lambda _n: None)

    def broken():
        raise RuntimeError("no binary for this platform")

    monkeypatch.setitem(sys.modules, "imageio_ffmpeg", types.SimpleNamespace(get_ffmpeg_exe=broken))
    assert media_tools.ffmpeg_executable() is None
    out, err = asyncio.run(fss.run_ffmpeg_async(b"\x1aE\xdf\xa3", input_format="webm"))
    assert out is None and "no ffmpeg" in err

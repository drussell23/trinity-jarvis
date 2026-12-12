"""
media_tools - where JARVIS finds the media tools it runs.

Decoding the web app's voice audio (webm/opus) needs ffmpeg. Two decoders
each looked for it on PATH alone -- one by shutil.which, one by running the
bare name -- and on a host with no system ffmpeg (Windows, no admin rights)
every voice clip failed to decode, so no voiceprint could be built or
checked (2026-10-15). One resolver now answers for every caller, in order:

1. ``JARVIS_FFMPEG`` -- an operator's explicit choice;
2. ``ffmpeg`` on PATH -- the system's;
3. the binary bundled with the ``imageio-ffmpeg`` package (declared in
   backend/requirements-windows.txt), which needs no installation.

None when none exists: callers report "no decoder", never guess.
"""
from __future__ import annotations

import functools
import logging
import os
import shutil
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


@functools.lru_cache(maxsize=1)
def ffmpeg_executable() -> Optional[str]:
    """The ffmpeg to run, or None when this host has none (resolved once)."""
    named = os.environ.get("JARVIS_FFMPEG", "").strip()
    if named:
        if Path(named).is_file():
            return named
        logger.warning("[MediaTools] JARVIS_FFMPEG=%r is not a file; looking further", named)
    on_path = shutil.which("ffmpeg")
    if on_path:
        return on_path
    try:
        import imageio_ffmpeg

        bundled = imageio_ffmpeg.get_ffmpeg_exe()
        if bundled and Path(bundled).is_file():
            return bundled
    except Exception as exc:  # noqa: BLE001 -- not installed / no binary for this platform
        logger.debug("[MediaTools] no bundled ffmpeg: %s", exc)
    return None


__all__ = ["ffmpeg_executable"]

"""On macOS the kernel tells JARVIS when files change (kqueue), so nothing has to look on a timer.

Kept apart from the watch's own tests, which are skipped where kqueue is
missing: here a Mac that reported "no kqueue" -- every follower silently back
on its timed look -- FAILS instead of skipping.
"""
from __future__ import annotations

import select
import sys

import pytest

from backend.core import file_watch


@pytest.mark.skipif(sys.platform != "darwin", reason="the Mac is where the followers run")
def test_this_mac_can_watch_files():
    assert file_watch.available() is True


def test_available_is_whether_the_system_has_kqueue(monkeypatch):
    assert file_watch.available() is hasattr(select, "kqueue")
    monkeypatch.delattr(select, "kqueue", raising=False)
    assert file_watch.available() is False

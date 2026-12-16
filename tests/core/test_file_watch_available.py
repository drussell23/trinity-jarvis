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


def test_available_is_whether_the_system_has_kqueue_or_inotify(monkeypatch):
    assert file_watch.available() is (hasattr(select, "kqueue") or file_watch._inotify() is not None)
    monkeypatch.delattr(select, "kqueue", raising=False)
    monkeypatch.setitem(file_watch._libc, "lib", None)
    assert file_watch.available() is False


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux's notifier")
def test_linux_can_watch_files():
    assert file_watch._kind() == "inotify" and file_watch.available() is True

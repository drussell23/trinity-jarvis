"""Run only by tests/test_guards_trip_after_cached_startup.py, in a session of its own
(the name keeps it out of collection). Each test below does what a guard must stop and
swallows the refusal, as code under test usually does; the guard must fail it anyway.
The subjects are harmless if a guard did not fire: a name lookup, a file with an
obvious name that the parent removes, ``gh --version``."""
from __future__ import annotations

import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

TAG = os.environ.get("GUARD_TRIP_TAG", "")
pytestmark = pytest.mark.skipif(not TAG, reason="run by tests/test_guards_trip_after_cached_startup.py only")
REPO = Path(__file__).resolve().parents[1]


def test_a_paid_lookup_is_swallowed():
    try:
        socket.getaddrinfo("api.anthropic.com", 443)
    except OSError:
        pass


def test_a_write_to_the_checkouts_state_is_swallowed():
    try:
        (REPO / ".jarvis" / f"guard-trip-{TAG}.txt").write_text("x")
    except OSError:
        pass


def test_a_write_to_the_home_state_is_swallowed():
    try:
        (Path.home() / ".jarvis" / f"guard-trip-{TAG}.txt").write_text("x")
    except OSError:
        pass


def test_a_real_gh_is_refused():
    with pytest.raises(PermissionError):
        subprocess.run(["gh", "--version"], capture_output=True, check=False)


def test_the_session_ran_from_what_was_kept():
    if os.environ.get("GUARD_TRIP_WARM") == "1":
        # The guard's hosts came from what was kept: the module it would import to ask is not loaded
        # (the Anthropic SDK is, by an installed pytest plugin, so it proves nothing here).
        assert "backend.core.ouroboros.governance.doubleword_provider" not in sys.modules

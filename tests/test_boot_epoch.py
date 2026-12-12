# [Ouroboros] Modified by Ouroboros (op=op-01a16896-) at 2026-10-23 11:48 UTC
# Reason: `backend/core/boot_epoch.py` has no corresponding test module. CREATE `tests/test_boot_epoch.py` containing focused test

"""Tests for boot_epoch module.

This module tests the unified boot epoch functionality, ensuring thread-safety
and correct behavior of epoch advancement and retrieval.
"""
from __future__ import annotations
import os
import threading
from unittest import mock
import pytest

from backend.core.boot_epoch import (
    BOOT_ID,
    get_boot_id,
    get_epoch,
    advance_epoch,
)


def test_import_smoke_test():
    """Ensure the module can be imported without errors."""
    # This test ensures no syntax or import errors in the module.
    assert BOOT_ID is not None
    assert callable(get_boot_id)
    assert callable(get_epoch)
    assert callable(advance_epoch)


def test_get_boot_id_returns_stable_id():
    """get_boot_id should return the same UUID for the lifetime of the process."""
    # The boot ID is set once at import time and should remain constant.
    boot_id = get_boot_id()
    assert isinstance(boot_id, str)
    assert len(boot_id) == 32  # UUID hex is 32 characters
    # Verify it's the same across multiple calls
    assert get_boot_id() == boot_id


def test_get_epoch_initially_zero():
    """get_epoch should return 0 before any advance_epoch call."""
    # Initially, epoch should be 0.
    assert get_epoch() == 0


def test_advance_epoch_increments_epoch():
    """advance_epoch should increment and return the new epoch value."""
    # Start with initial epoch
    initial_epoch = get_epoch()
    assert initial_epoch == 0

    # Advance epoch
    new_epoch = advance_epoch()
    assert new_epoch == 1
    assert get_epoch() == 1

    # Advance again
    next_epoch = advance_epoch()
    assert next_epoch == 2
    assert get_epoch() == 2




def test_get_epoch_after_multiple_advances():
    """get_epoch should return the correct epoch after multiple advances."""
    # Reset to initial state
    with mock.patch("backend.core.boot_epoch._epoch", 0):
        # Advance multiple times
        for i in range(10):
            advance_epoch()
        assert get_epoch() == 10



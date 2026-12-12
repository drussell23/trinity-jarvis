# [Ouroboros] Modified by Ouroboros (op=op-01a16960-) at 2026-10-23 15:30 UTC
# Reason: `backend/core/voice_mute.py` has no corresponding test module. CREATE `tests/test_voice_mute.py` containing focused test

from __future__ import annotations
import os
import tempfile
import pytest
from backend.core.voice_mute import (
    sentinel_paths,
    voice_muted,
    is_urgent,
    mute,
    unmute,
)


def test_sentinel_paths_no_exception():
    """Ensure sentinel_paths() never raises."""
    paths = sentinel_paths()
    assert isinstance(paths, tuple)
    assert len(paths) == 2


def test_voice_muted_env_var_true():
    """Test voice_muted returns True when env var is set to truthy value."""
    with pytest.MonkeyPatch().context() as mp:
        mp.setenv("JARVIS_VOICE_MUTED", "1")
        assert voice_muted() is True


def test_voice_muted_env_var_false():
    """Test voice_muted returns False when env var is set to falsy value."""
    with pytest.MonkeyPatch().context() as mp:
        mp.setenv("JARVIS_VOICE_MUTED", "0")
        assert voice_muted() is False


def test_voice_muted_sentinel_file():
    """Test voice_muted returns True when sentinel file exists."""
    with tempfile.TemporaryDirectory() as tmpdir:
        # Create a fake sentinel file
        sentinel = os.path.join(tmpdir, ".jarvis", "voice_muted")
        os.makedirs(os.path.dirname(sentinel), exist_ok=True)
        with open(sentinel, "w") as f:
            f.write("test\n")
        
        # Patch sentinel_paths to return our fake path
        with pytest.MonkeyPatch().context() as mp:
            mp.setattr("backend.core.voice_mute.sentinel_paths", lambda: (sentinel, ""))
            assert voice_muted() is True


def test_voice_muted_no_files():
    """Test voice_muted returns False when no mute conditions are met."""
    with pytest.MonkeyPatch().context() as mp:
        mp.setenv("JARVIS_VOICE_MUTED", "0")
        # Patch sentinel_paths to return non-existent paths
        mp.setattr("backend.core.voice_mute.sentinel_paths", lambda: ("/nonexistent/path1", "/nonexistent/path2"))
        assert voice_muted() is False


def test_is_urgent_critical_priority():
    """Test is_urgent returns True when priority is CRITICAL."""
    assert is_urgent(priority="CRITICAL") is True


def test_is_urgent_critical_priority_case_insensitive():
    """Test is_urgent returns True when priority is critical (lowercase)."""
    assert is_urgent(priority="critical") is True


def test_is_urgent_with_metadata():
    """Test is_urgent returns True when metadata contains urgent key."""
    assert is_urgent(metadata={"urgent": True}) is True


def test_is_urgent_no_conditions():
    """Test is_urgent returns False when no conditions are met."""
    assert is_urgent() is False


def test_mute_repo_scope():
    """Test mute with repo scope creates sentinel file in repo location."""
    with tempfile.TemporaryDirectory() as tmpdir:
        original_cwd = os.getcwd()
        try:
            os.chdir(tmpdir)
            result = mute(scope="repo")
            assert result != ""
            # Check that the file was created
            assert os.path.exists(result)
            # Check it's in the repo location
            assert ".jarvis/voice_muted" in result
        finally:
            os.chdir(original_cwd)


def test_mute_home_scope():
    """Test mute with home scope creates sentinel file in home location."""
    with tempfile.TemporaryDirectory() as tmpdir:
        # Mock the home directory
        with pytest.MonkeyPatch().context() as mp:
            mp.setenv("HOME", tmpdir)
            result = mute(scope="home")
            assert result != ""
            # Check that the file was created
            assert os.path.exists(result)
            # Check it's in the home location
            assert ".jarvis/voice_muted" in result


def test_unmute_no_files():
    """Test unmute returns 0 when no sentinel files exist."""
    with pytest.MonkeyPatch().context() as mp:
        # Patch sentinel_paths to return non-existent paths
        mp.setattr("backend.core.voice_mute.sentinel_paths", lambda: ("/nonexistent/path1", "/nonexistent/path2"))
        assert unmute() == 0


def test_unmute_with_files():
    """Test unmute removes all sentinel files and returns count."""
    with tempfile.TemporaryDirectory() as tmpdir:
        # Create two fake sentinel files
        path1 = os.path.join(tmpdir, ".jarvis", "voice_muted")
        path2 = os.path.join(os.path.expanduser("~"), ".jarvis", "voice_muted")
        os.makedirs(os.path.dirname(path1), exist_ok=True)
        os.makedirs(os.path.dirname(path2), exist_ok=True)
        with open(path1, "w") as f:
            f.write("test\n")
        with open(path2, "w") as f:
            f.write("test\n")
        
        # Patch sentinel_paths to return our fake paths
        with pytest.MonkeyPatch().context() as mp:
            mp.setattr("backend.core.voice_mute.sentinel_paths", lambda: (path1, path2))
            result = unmute()
            assert result == 2
            assert not os.path.exists(path1)
            assert not os.path.exists(path2)

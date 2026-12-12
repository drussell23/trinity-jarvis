# [Ouroboros] Modified by Ouroboros (op=op-01a169b4-) at 2026-10-23 17:02 UTC
# Reason: `backend/core/split_brain_guard.py` has no corresponding test module. CREATE `tests/test_split_brain_guard.py` containin

#
# Copyright 2024 JARVIS Software, LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""
Tests for backend/core/split_brain_guard.py
"""
from __future__ import annotations
import json
import os
import tempfile
from pathlib import Path
from unittest.mock import patch, mock_open

import pytest

from backend.core.split_brain_guard import (
    canonical_lock_dir,
    canonical_cross_repo_lock_dir,
    validate_lock_dir_writeable,
    LockCanary,
    CrossDirectorySweep,
    PersistentFencingToken,
    KeepaliveBreachSignal,
)


def test_import_smoke():
    # Ensure all public functions/classes can be imported
    assert callable(canonical_lock_dir)
    assert callable(canonical_cross_repo_lock_dir)
    assert callable(validate_lock_dir_writeable)
    assert LockCanary
    assert CrossDirectorySweep
    assert PersistentFencingToken
    assert KeepaliveBreachSignal


def test_canonical_lock_dir_with_env_var(tmp_path):
    # Test with environment variable set
    with patch.dict(os.environ, {"JARVIS_LOCK_DIR": str(tmp_path)}):
        result = canonical_lock_dir()
        assert result == tmp_path




def test_canonical_cross_repo_lock_dir():
    # Test that cross repo dir is created correctly
    with patch("backend.core.split_brain_guard.canonical_lock_dir") as mock_canonical:
        mock_canonical.return_value = Path("/tmp/test")
        result = canonical_cross_repo_lock_dir()
        assert result == Path("/tmp/test/cross_repo")
        # Check that mkdir was called
        assert result.parent.exists()


def test_validate_lock_dir_writeable_success(tmp_path):
    # Test successful validation
    with patch("backend.core.split_brain_guard.uuid.uuid4") as mock_uuid:
        mock_uuid.return_value.hex = "testtoken123"
        result = validate_lock_dir_writeable(tmp_path)
        assert result is True


def test_validate_lock_dir_writeable_failure(tmp_path):
    # Test validation failure due to OSError
    with patch("backend.core.split_brain_guard.Path.mkdir") as mock_mkdir:
        mock_mkdir.side_effect = OSError("Permission denied")
        result = validate_lock_dir_writeable(tmp_path)
        assert result is False


def test_lock_canary_write_verify_cleanup(tmp_path):
    # Test canary write and verify functionality
    lock_file = tmp_path / "test.lock"
    
    # Write a canary
    token = LockCanary.write(lock_file)
    assert isinstance(token, str)
    assert len(token) > 0
    
    # Verify it works
    canary_path = lock_file.with_name(lock_file.name + LockCanary._SUFFIX)
    assert canary_path.exists()
    
    # Verify with correct token
    result = LockCanary.verify(lock_file, token)
    assert result is True
    
    # Verify with wrong token
    result = LockCanary.verify(lock_file, "wrongtoken")
    assert result is False
    
    # Cleanup
    LockCanary.cleanup(lock_file)
    assert not canary_path.exists()


def test_lock_canary_verify_missing_file(tmp_path):
    # Test verification when canary file doesn't exist
    lock_file = tmp_path / "test.lock"
    result = LockCanary.verify(lock_file, "anytoken")
    assert result is False


def test_cross_directory_sweep_disabled():
    # Test sweep disabled by default
    with patch("backend.core.split_brain_guard._sweep_enabled") as mock_enabled:
        mock_enabled.return_value = False
        result = CrossDirectorySweep.sweep("test_lock", 1234)
        assert result is None


def test_cross_directory_sweep_no_competing_lock(tmp_path):
    # Test sweep when no competing lock found
    with patch("backend.core.split_brain_guard._sweep_enabled") as mock_enabled:
        mock_enabled.return_value = True
        with patch("backend.core.split_brain_guard._build_candidate_dirs") as mock_build:
            mock_build.return_value = [tmp_path]
            with patch("backend.core.split_brain_guard._read_pid_from_lock") as mock_read_pid:
                mock_read_pid.return_value = None  # No lock file exists
                result = CrossDirectorySweep.sweep("test_lock", 1234)
                assert result is None

def test_cross_directory_sweep_competing_lock(tmp_path):
    # Test sweep when competing lock found
    with patch("backend.core.split_brain_guard._sweep_enabled") as mock_enabled:
        mock_enabled.return_value = True
        with patch("backend.core.split_brain_guard._build_candidate_dirs") as mock_build:
            mock_build.return_value = [tmp_path]
            with patch("backend.core.split_brain_guard._read_pid_from_lock") as mock_read_pid:
                mock_read_pid.return_value = 5678  # Different PID
                with patch("backend.core.split_brain_guard._pid_alive") as mock_alive:
                    mock_alive.return_value = True  # Process is alive
                    
                    lock_file = tmp_path / "test_lock"
                    with patch("pathlib.Path.exists") as mock_exists:
                        mock_exists.return_value = True
                        result = CrossDirectorySweep.sweep("test_lock", 1234)
                        assert isinstance(result, dict)
                        assert result["lock_name"] == "test_lock"
                        assert result["competing_pid"] == 5678


def test_persistent_fencing_token_initialization(tmp_path):
    # Test token initialization with custom path
    token_file = tmp_path / "custom_counter"
    token = PersistentFencingToken(path=token_file)
    assert token.path == token_file


def test_persistent_fencing_token_next_token(tmp_path):
    # Test next_token functionality
    token_file = tmp_path / "counter"
    token = PersistentFencingToken(path=token_file)
    
    # First call should return 1
    value1 = token.next_token()
    assert value1 == 1
    
    # Second call should return 2
    value2 = token.next_token()
    assert value2 == 2


def test_persistent_fencing_token_current_value(tmp_path):
    # Test current_value functionality
    token_file = tmp_path / "counter"
    token = PersistentFencingToken(path=token_file)
    
    # Initially should be 0
    assert token.current_value() == 0
    
    # After incrementing
    token.next_token()
    assert token.current_value() == 1


def test_keepalive_breach_signal_operations(tmp_path):
    # Test breach signal and check operations
    with patch("backend.core.split_brain_guard.canonical_lock_dir") as mock_canonical:
        mock_canonical.return_value = tmp_path
        breach_signal = KeepaliveBreachSignal()
        
        # Test signal breach
        breach_signal.signal_breach("test_lock")
        
        # Check that breach file exists
        breach_file = tmp_path / "test_lock.breach"
        assert breach_file.exists()
        
        # Check breach exists
        assert breach_signal.check_breach("test_lock") is True
        
        # Read breach details
        breach_details = breach_signal.read_breach("test_lock")
        assert isinstance(breach_details, dict)
        assert breach_details["lock_name"] == "test_lock"
        
        # Clear breach
        breach_signal.clear_breach("test_lock")
        assert not breach_file.exists()
        assert breach_signal.check_breach("test_lock") is False

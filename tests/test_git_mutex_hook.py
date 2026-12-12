# [Ouroboros] Modified by Ouroboros (op=op-01a16941-) at 2026-10-23 14:58 UTC
# Reason: `backend/core/git_mutex_hook.py` has no corresponding test module. CREATE `tests/test_git_mutex_hook.py` containing focu

# Generated test file for backend/core/git_mutex_hook.py
# Based on the structure of tests/core/test_owner.py
from __future__ import annotations
import os
import sys
from typing import Sequence
import pytest
from unittest.mock import patch, MagicMock

# Import the module under test
from backend.core import git_mutex_hook


def test_import_smoke():
    # Ensure the module can be imported without errors
    assert git_mutex_hook is not None
    assert hasattr(git_mutex_hook, 'decide')
    assert hasattr(git_mutex_hook, 'main')
    assert hasattr(git_mutex_hook, 'ALLOW')
    assert hasattr(git_mutex_hook, 'BLOCK')


def test_decide_when_disabled():
    # Test that when JARVIS_GIT_HOOK_ENABLED is False, we allow the operation
    with patch.dict(os.environ, {'JARVIS_GIT_HOOK_ENABLED': 'false'}):
        assert git_mutex_hook.decide('reference-transaction', ['prepared']) == git_mutex_hook.ALLOW


def test_decide_reference_transaction_non_prepared():
    # Test that non-prepared reference transactions are allowed
    with patch.dict(os.environ, {'JARVIS_GIT_HOOK_ENABLED': 'true'}):
        assert git_mutex_hook.decide('reference-transaction', ['committed']) == git_mutex_hook.ALLOW
        assert git_mutex_hook.decide('reference-transaction', ['aborted']) == git_mutex_hook.ALLOW
        assert git_mutex_hook.decide('reference-transaction', []) == git_mutex_hook.ALLOW


def test_decide_reference_transaction_prepared_allowed():
    # Test that prepared reference transactions are allowed when no lock is held by another
    with patch.dict(os.environ, {'JARVIS_GIT_HOOK_ENABLED': 'true'}):
        with patch('backend.core.git_transaction_lock.probe_lock') as mock_probe:
            mock_probe.return_value.held_by_other = False
            assert git_mutex_hook.decide('reference-transaction', ['prepared']) == git_mutex_hook.ALLOW


def test_decide_reference_transaction_prepared_blocked():
    # Test that prepared reference transactions are blocked when a lock is held by another
    with patch.dict(os.environ, {'JARVIS_GIT_HOOK_ENABLED': 'true'}):
        with patch('backend.core.git_transaction_lock.probe_lock') as mock_probe:
            mock_probe.return_value.held_by_other = True
            mock_probe.return_value.owner = 'another_process'
            result = git_mutex_hook.decide('reference-transaction', ['prepared'])
            assert result == git_mutex_hook.BLOCK


def test_decide_non_reference_transaction_allowed():
    # Test that non-reference transactions are allowed by default
    with patch.dict(os.environ, {'JARVIS_GIT_HOOK_ENABLED': 'true'}):
        assert git_mutex_hook.decide('post-receive', []) == git_mutex_hook.ALLOW


def test_decide_non_reference_transaction_blocked():
    # Test that non-reference transactions are blocked when lock is held by another
    with patch.dict(os.environ, {'JARVIS_GIT_HOOK_ENABLED': 'true'}):
        with patch('backend.core.git_transaction_lock.probe_lock') as mock_probe:
            mock_probe.return_value.held_by_other = True
            mock_probe.return_value.owner = 'another_process'
            result = git_mutex_hook.decide('post-receive', [])
            assert result == git_mutex_hook.BLOCK


def test_decide_internal_error_strict():
    # Test that internal errors are blocked when strict mode is enabled
    with patch.dict(os.environ, {'JARVIS_GIT_HOOK_ENABLED': 'true', 'JARVIS_GIT_HOOK_STRICT': 'true'}):
        with patch('backend.core.git_transaction_lock.probe_lock') as mock_probe:
            mock_probe.side_effect = Exception("Test exception")
            result = git_mutex_hook.decide('reference-transaction', ['prepared'])
            assert result == git_mutex_hook.BLOCK


def test_decide_internal_error_non_strict():
    # Test that internal errors are allowed when strict mode is not enabled
    with patch.dict(os.environ, {'JARVIS_GIT_HOOK_ENABLED': 'true', 'JARVIS_GIT_HOOK_STRICT': 'false'}):
        with patch('backend.core.git_transaction_lock.probe_lock') as mock_probe:
            mock_probe.side_effect = Exception("Test exception")
            result = git_mutex_hook.decide('reference-transaction', ['prepared'])
            assert result == git_mutex_hook.ALLOW


def test_main_no_args():
    # Test main function with no arguments
    result = git_mutex_hook.main([])
    assert result == git_mutex_hook.ALLOW


def test_main_with_hook_name():
    # Test main function with a hook name argument
    with patch('backend.core.git_mutex_hook.decide') as mock_decide:
        mock_decide.return_value = git_mutex_hook.BLOCK
        result = git_mutex_hook.main(['reference-transaction', 'prepared'])
        assert result == git_mutex_hook.BLOCK

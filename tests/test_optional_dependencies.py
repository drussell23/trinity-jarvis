#!/usr/bin/env python3
# [Ouroboros] Modified by Ouroboros (op=op-01a16ad5-) at 2026-10-23 22:18 UTC
# Reason: `backend/core/optional_dependencies.py` has no corresponding test module. CREATE `tests/test_optional_dependencies.py` c

"""
Tests for optional_dependencies module.
"""

from __future__ import annotations

import importlib
import logging
import os
import sys
import threading
from typing import Any, Dict, List, Optional
from unittest.mock import patch, MagicMock

import pytest

from backend.core.optional_dependencies import (
    DependencyCategory,
    DependencyInfo,
    OptionalDependencyManager,
    get_dependency_manager,
    is_available,
    get_optional_module,
    is_torch_available,
    is_coreml_available,
    is_mlx_available,
    is_transformers_available,
    is_speechbrain_available,
    is_whisper_available,
    is_spacy_available,
    is_asyncpg_available,
    is_gpu_available,
    is_mps_available,
    is_cuda_available,
    get_ml_capabilities,
    note_missing,
    missing_extras,
    log_missing_summary,
    optional_dependency,
)


def test_import_smoke_test() -> None:
    """Test that the module can be imported without errors."""
    # This is a basic smoke test to ensure no import-time errors
    assert OptionalDependencyManager is not None
    assert is_available is not None
    assert get_optional_module is not None


def test_dependency_manager_singleton() -> None:
    """Test that OptionalDependencyManager is a singleton."""
    manager1 = get_dependency_manager()
    manager2 = get_dependency_manager()
    assert manager1 is manager2


def test_check_dependency_available() -> None:
    """An installed dependency is available -- found by the import system,
    NOT imported to find out (importing coremltools to answer "is it
    there?" put its native code in the kernel, and the next SentencePiece
    load aborted the process, 2026-11-17)."""
    with patch('backend.core.optional_dependencies.importlib.util.find_spec') as mock_spec, \
         patch('backend.core.optional_dependencies.importlib.import_module') as mock_import:
        mock_spec.return_value = MagicMock()

        manager = get_dependency_manager()
        manager.KNOWN_DEPENDENCIES['torch']._checked = False
        result = manager.check_dependency('torch')
        assert result is True
        assert mock_spec.called and not mock_import.called


def test_check_dependency_unavailable() -> None:
    """Not installed: unavailable, and nothing is imported."""
    with patch('backend.core.optional_dependencies.importlib.util.find_spec') as mock_spec, \
         patch('backend.core.optional_dependencies.importlib.import_module') as mock_import:
        mock_spec.return_value = None

        manager = get_dependency_manager()
        result = manager.check_dependency('nonexistent')
        assert result is False
        assert mock_spec.called and not mock_import.called


def test_check_unknown_dependency() -> None:
    """Test checking an unknown dependency."""
    with patch.dict(os.environ, {}, clear=True):
        manager = get_dependency_manager()
        # This should not raise an exception
        result = manager.check_dependency('unknown_package', force_recheck=True)
        assert isinstance(result, bool)  # Should return a boolean








def test_get_capabilities_cached() -> None:
    """Test that capabilities are cached."""
    manager = get_dependency_manager()
    
    # First call
    caps1 = manager.get_capabilities()
    
    # Second call should return the same dict (cached)
    caps2 = manager.get_capabilities()
    
    assert caps1 is caps2


def test_is_available_functions() -> None:
    """Test the convenience is_* functions."""
    # Test that all is_* functions exist and are callable
    assert callable(is_available)
    assert callable(is_torch_available)
    assert callable(is_coreml_available)
    assert callable(is_mlx_available)
    assert callable(is_transformers_available)
    assert callable(is_speechbrain_available)
    assert callable(is_whisper_available)
    assert callable(is_spacy_available)
    assert callable(is_asyncpg_available)
    assert callable(is_gpu_available)
    assert callable(is_mps_available)
    assert callable(is_cuda_available)


def test_get_ml_capabilities() -> None:
    """Test getting ML capabilities."""
    caps = get_ml_capabilities()
    assert isinstance(caps, dict)
    assert 'ml_available' in caps
    assert 'gpu_available' in caps
    assert 'mps_available' in caps
    assert 'cuda_available' in caps


def test_note_missing() -> None:
    """Test noting a missing dependency."""
    # Clear any existing missing extras
    with patch('backend.core.optional_dependencies._missing_extras', {}):
        note_missing('test_package', 'test_feature')
        
        # Check that it was recorded
        extras = missing_extras()
        assert 'test_package' in extras


def test_optional_dependency_context_manager() -> None:
    """Test the optional_dependency context manager."""
    with patch('backend.core.optional_dependencies.importlib.import_module') as mock_import:
        mock_import.return_value = MagicMock()
        
        # Test successful import
        with optional_dependency('torch') as torch:
            if torch:
                assert torch is not None
            else:
                assert False, "Should have imported successfully"




def test_dependency_category_enum() -> None:
    """Test that DependencyCategory enum works properly."""
    assert DependencyCategory.ML_CORE is not None
    assert DependencyCategory.APPLE_ML is not None
    assert DependencyCategory.DATABASE is not None


def test_dependency_info_dataclass() -> None:
    """Test that DependencyInfo dataclass works properly."""
    info = DependencyInfo(
        name="Test",
        import_name="test_module",
        category=DependencyCategory.ML_CORE,
        description="A test dependency",
    )
    assert info.name == "Test"
    assert info.import_name == "test_module"
    assert info.category == DependencyCategory.ML_CORE
    assert info.description == "A test dependency"

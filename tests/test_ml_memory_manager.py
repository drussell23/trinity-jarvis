#!/usr/bin/env python3
# [Ouroboros] Modified by Ouroboros (op=op-01a13587-) at 2026-10-13 13:57 UTC
# Reason: [auto] uncovered_module: test_ml_memory_manager.py  `backend/ml_memory_manager.py` has no corresponding test module. CRE

"""
Tests for Intelligent ML Memory Manager
======================================

This file contains focused tests for backend/ml_memory_manager.py
that cover:
1. Import smoke test
2. Public function behavior
3. Edge cases in key functions
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch, call
import pytest
from typing import Any, Dict, List, Optional

# Test imports
from backend.ml_memory_manager import (
    ModelPriority,
    ModelConfig,
    ModelState,
    ContextAwareModelLoader,
    IntelligentMLMemoryManager,
    get_ml_memory_manager,
    load_model_for_context,
    get_ml_memory_stats,
)


class TestImportSmoke:
    """Test that the module imports correctly and exports expected items."""

    def test_module_imports(self):
        # Basic import should work without errors
        assert hasattr(IntelligentMLMemoryManager, '__init__')
        assert hasattr(ContextAwareModelLoader, '__init__')
        assert hasattr(ModelPriority, 'CRITICAL')
        
    def test_function_exports(self):
        # Check that expected functions are exported
        assert callable(get_ml_memory_manager)
        assert callable(load_model_for_context)
        assert callable(get_ml_memory_stats)


class TestModelConfig:
    """Test ModelConfig dataclass behavior."""

    def test_model_config_creation(self):
        config = ModelConfig(
            name="test",
            path="/path/to/test",
            size_mb=100.0,
            priority=ModelPriority.HIGH,
            load_time_ms=500,
            context_triggers=["trigger1", "trigger2"]
        )
        
        assert config.name == "test"
        assert config.path == "/path/to/test"
        assert config.size_mb == 100.0
        assert config.priority == ModelPriority.HIGH
        assert config.load_time_ms == 500
        assert config.context_triggers == ["trigger1", "trigger2"]


class TestModelState:
    """Test ModelState dataclass behavior."""

    def test_model_state_creation(self):
        config = ModelConfig(
            name="test",
            path="/path/to/test",
            size_mb=100.0,
            priority=ModelPriority.HIGH,
            load_time_ms=500
        )
        
        state = ModelState(config=config)
        
        assert state.config == config
        assert not state.loaded
        assert state.memory_usage_mb == 0.0


class TestContextAwareModelLoader:
    """Test context-aware model loader functionality."""

    def test_context_update(self):
        loader = ContextAwareModelLoader()
        loader.update_context(["context1", "context2"])
        
        assert loader.current_context == {"context1", "context2"}
        
    def test_predict_needed_models_no_matches(self):
        loader = ContextAwareModelLoader()
        loader.update_context(["unknown"])
        
        # Mock some model configs
        mock_configs = {
            "model1": ModelConfig(
                name="model1",
                path="/path/to/model1",
                size_mb=50.0,
                priority=ModelPriority.MEDIUM,
                load_time_ms=200,
                context_triggers=["trigger1"]
            )
        }
        
        result = loader.predict_needed_models(mock_configs)
        assert result == []

    def test_predict_needed_models_with_matches(self):
        loader = ContextAwareModelLoader()
        loader.update_context(["trigger1"])
        
        # Mock some model configs
        mock_configs = {
            "model1": ModelConfig(
                name="model1",
                path="/path/to/model1",
                size_mb=50.0,
                priority=ModelPriority.MEDIUM,
                load_time_ms=200,
                context_triggers=["trigger1"]
            ),
            "model2": ModelConfig(
                name="model2",
                path="/path/to/model2",
                size_mb=30.0,
                priority=ModelPriority.LOW,
                load_time_ms=100,
                context_triggers=["trigger2"]
            )
        }
        
        result = loader.predict_needed_models(mock_configs)
        assert "model1" in result
        # model2 is not predicted since trigger1 doesn't match its triggers


class TestIntelligentMLMemoryManager:
    """Test main memory manager functionality."""

    @patch('backend.ml_memory_manager.psutil')
    def test_init(self, mock_psutil):
        # Mock psutil to avoid system calls
        mock_mem = MagicMock()
        mock_mem.total = 16 * 1024 ** 3
        mock_mem.available = 8 * 1024 ** 3
        mock_mem.percent = 50.0
        mock_psutil.virtual_memory.return_value = mock_mem
        
        manager = IntelligentMLMemoryManager(memory_budget_mb=2048)
        
        assert hasattr(manager, 'models')
        assert len(manager.models) == 5  # Should have all models from MODEL_CONFIGS
        assert manager.memory_budget_mb == 2048
        
    @patch('backend.ml_memory_manager.psutil')
    def test_get_memory_usage(self, mock_psutil):
        # Mock psutil to avoid system calls
        mock_mem = MagicMock()
        mock_mem.total = 16 * 1024 ** 3
        mock_mem.available = 8 * 1024 ** 3
        mock_mem.percent = 50.0
        mock_psutil.virtual_memory.return_value = mock_mem
        
        manager = IntelligentMLMemoryManager(memory_budget_mb=2048)
        
        # Mock some model states to have memory usage
        with patch.object(manager, 'models') as mock_models:
            state1 = MagicMock()
            state1.loaded = True
            state1.memory_usage_mb = 50.0
            
            state2 = MagicMock()
            state2.loaded = False
            state2.memory_usage_mb = 30.0
            
            mock_models.values.return_value = [state1, state2]
            
            result = manager.get_memory_usage()
            
            assert 'total_mb' in result
            assert 'available_mb' in result
            assert 'ml_models_mb' in result
            assert 'system_percent' in result
        
    @patch('backend.ml_memory_manager.psutil')
    def test_load_model_unknown(self, mock_psutil):
        # Mock psutil to avoid system calls
        mock_mem = MagicMock()
        mock_mem.total = 16 * 1024 ** 3
        mock_mem.available = 8 * 1024 ** 3
        mock_mem.percent = 50.0
        mock_psutil.virtual_memory.return_value = mock_mem
        
        manager = IntelligentMLMemoryManager(memory_budget_mb=2048)
        
        # Should return None for unknown model
        result = asyncio.run(manager.load_model("nonexistent"))
        assert result is None
        
    @patch('backend.ml_memory_manager.psutil')
    @patch('backend.ml_memory_manager.RUST_AVAILABLE', False)
    def test_load_model_success(self, mock_psutil):
        # Mock psutil to avoid system calls
        mock_mem = MagicMock()
        mock_mem.total = 16 * 1024 ** 3
        mock_mem.available = 8 * 1024 ** 3
        mock_mem.percent = 50.0
        mock_psutil.virtual_memory.return_value = mock_mem
        
        manager = IntelligentMLMemoryManager(memory_budget_mb=2048)
        
        # Mock the model loading and return a fake model
        with patch.object(manager, '_can_load_model', return_value=True), \
             patch.object(manager, '_load_with_python', return_value=MagicMock()) as mock_load:
            
            result = asyncio.run(manager.load_model("embeddings"))
            assert result is not None  # Should have returned the loaded model
            
    @patch('backend.ml_memory_manager.psutil')
    def test_unload_model_unknown(self, mock_psutil):
        # Mock psutil to avoid system calls
        mock_mem = MagicMock()
        mock_mem.total = 16 * 1024 ** 3
        mock_mem.available = 8 * 1024 ** 3
        mock_mem.percent = 50.0
        mock_psutil.virtual_memory.return_value = mock_mem
        
        manager = IntelligentMLMemoryManager(memory_budget_mb=2048)
        
        # Should return False for unknown model
        result = asyncio.run(manager.unload_model("nonexistent"))
        assert result is False
        
    @patch('backend.ml_memory_manager.psutil')
    def test_unload_model_success(self, mock_psutil):
        # Mock psutil to avoid system calls
        mock_mem = MagicMock()
        mock_mem.total = 16 * 1024 ** 3
        mock_mem.available = 8 * 1024 ** 3
        mock_mem.percent = 50.0
        mock_psutil.virtual_memory.return_value = mock_mem
        
        manager = IntelligentMLMemoryManager(memory_budget_mb=2048)
        
        # Set up a model to be loaded and then unload it
        with patch.object(manager.models['embeddings'], 'loaded', True):
            result = asyncio.run(manager.unload_model("embeddings"))
            assert result is True
            
    def test_update_context(self):
        manager = IntelligentMLMemoryManager(memory_budget_mb=2048)
        
        # This should not raise an exception (creates a task which needs event loop)
        with patch('asyncio.create_task') as mock_create_task:
            manager.update_context(["test_context"])
            # The method creates an async task, but doesn't run it in the test
            assert mock_create_task.called


class TestGlobalFunctions:
    """Test global utility functions."""

    def test_get_ml_memory_manager(self):
        manager = get_ml_memory_manager()
        assert isinstance(manager, IntelligentMLMemoryManager)
        
        # Second call should return same instance (singleton)
        manager2 = get_ml_memory_manager()
        assert manager is manager2
        
    @patch('backend.ml_memory_manager.psutil')
    def test_get_ml_memory_stats(self, mock_psutil):
        # Mock psutil to avoid system calls
        mock_mem = MagicMock()
        mock_mem.total = 16 * 1024 ** 3
        mock_mem.available = 8 * 1024 ** 3
        mock_mem.percent = 50.0
        mock_psutil.virtual_memory.return_value = mock_mem
        
        stats = get_ml_memory_stats()
        assert isinstance(stats, dict)
        assert 'total_mb' in stats
        

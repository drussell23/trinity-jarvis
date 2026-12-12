# [Ouroboros] Modified by Ouroboros (op=op-01a1570f-) at 2026-10-20 02:24 UTC
# Reason: `backend/memory/optimization_config.py` has no corresponding test module. CREATE `tests/test_optimization_config.py` con

import pytest
from unittest.mock import patch

# Import the module under test
from backend.memory.optimization_config import (
    AppProfile,
    OptimizationConfig,
    optimization_config
)

class TestOptimizationConfig:
    """Tests for optimization configuration module."""

    def test_import_smoke(self):
        """Importing the module should work without errors."""
        # Verify we can access the expected symbols
        assert AppProfile
        assert OptimizationConfig
        assert optimization_config

    def test_optimization_config_initialization(self):
        """OptimizationConfig initializes with correct default values."""
        config = OptimizationConfig()
        
        assert config.target_memory_percent == 45
        assert config.aggressive_mode_threshold == 55
        assert len(config.high_priority_apps) > 0
        assert len(config.suspendable_apps) > 0
        assert "browsers" in config.browser_config
        assert len(config.helper_patterns) > 0
        assert len(config.protected_patterns) > 0

    def test_get_app_profile_returns_correct_profile(self):
        """get_app_profile returns correct AppProfile for matching process names."""
        config = OptimizationConfig()
        
        # Test high priority apps
        profile = config.get_app_profile("cursor")
        assert profile is not None
        assert profile.name == "Cursor"
        
        profile = config.get_app_profile("code helper")
        assert profile is not None
        assert profile.name == "Visual Studio Code"
        
        # Test suspendable apps
        profile = config.get_app_profile("spotify")
        assert profile is not None
        assert profile.name == "Spotify"
        
        # Test non-matching process
        profile = config.get_app_profile("nonexistent")
        assert profile is None

    def test_get_app_profile_case_insensitive(self):
        """get_app_profile handles case-insensitive pattern matching."""
        config = OptimizationConfig()
        
        # Test with uppercase process name
        profile = config.get_app_profile("CURSOR")
        assert profile is not None
        assert profile.name == "Cursor"
        
        # Test with mixed case
        profile = config.get_app_profile("Code Helper")
        assert profile is not None
        assert profile.name == "Visual Studio Code"

    def test_is_protected_returns_true_for_protected_processes(self):
        """is_protected returns True for protected processes."""
        config = OptimizationConfig()
        
        # Test protected patterns
        protected_processes = ["kernel", "launchd", "systemd", "python"]
        for proc in protected_processes:
            assert config.is_protected(proc) is True

    def test_is_protected_returns_false_for_non_protected_processes(self):
        """is_protected returns False for non-protected processes."""
        config = OptimizationConfig()
        
        # Test non-protected processes
        non_protected = ["notepad", "chrome", "firefox"]
        for proc in non_protected:
            assert config.is_protected(proc) is False

    def test_is_helper_returns_true_for_helper_processes(self):
        """is_helper returns True for helper processes."""
        config = OptimizationConfig()
        
        # Test helper patterns
        helper_processes = ["chrome helper", "gpu process", "utility"]
        for proc in helper_processes:
            assert config.is_helper(proc) is True

    def test_is_helper_returns_false_for_protected_processes(self):
        """is_helper returns False for protected processes."""
        config = OptimizationConfig()
        
        # Test that protected processes are not considered helpers
        protected_processes = ["kernel", "python"]
        for proc in protected_processes:
            assert config.is_helper(proc) is False

    def test_is_helper_returns_false_for_non_helper_processes(self):
        """is_helper returns False for non-helper processes."""
        config = OptimizationConfig()
        
        # Test non-helper processes
        non_helpers = ["notepad", "chrome", "firefox"]
        for proc in non_helpers:
            assert config.is_helper(proc) is False

    def test_should_close_for_langchain_returns_false_for_protected_processes(self):
        """should_close_for_langchain returns False for protected processes."""
        config = OptimizationConfig()
        
        # Protected processes should never be closed
        assert config.should_close_for_langchain("kernel", 10.0) is False
        assert config.should_close_for_langchain("python", 5.0) is False

    def test_should_close_for_langchain_returns_false_for_non_matching_apps(self):
        """should_close_for_langchain returns False for non-matching apps."""
        config = OptimizationConfig()
        
        # Non-matching processes should not be closed
        assert config.should_close_for_langchain("notepad", 3.0) is False
        assert config.should_close_for_langchain("firefox", 2.0) is False

    def test_should_close_for_langchain_returns_true_for_high_priority_apps(self):
        """should_close_for_langchain returns True for high priority apps with sufficient memory."""
        config = OptimizationConfig()
        
        # Test cursor (high priority, should close)
        assert config.should_close_for_langchain("cursor", 3.0) is True
        
        # Test with exactly min_memory_percent
        assert config.should_close_for_langchain("code", 3.0) is True

    def test_should_close_for_langchain_returns_false_for_low_priority_apps(self):
        """should_close_for_langchain returns False for low priority apps."""
        config = OptimizationConfig()
        
        # Test app with priority < 6 (should not close)
        assert config.should_close_for_langchain("messages", 2.0) is False

    def test_should_close_for_langchain_returns_false_for_insufficient_memory(self):
        """should_close_for_langchain returns False when memory usage is insufficient."""
        config = OptimizationConfig()
        
        # Test with insufficient memory for high priority app
        assert config.should_close_for_langchain("cursor", 0.5) is False

    def test_should_close_for_langchain_returns_true_for_browsers(self):
        """should_close_for_langchain returns True for browsers using lots of memory."""
        config = OptimizationConfig()
        
        # Test browser with high memory usage
        assert config.should_close_for_langchain("chrome", 6.0) is True
        assert config.should_close_for_langchain("firefox", 5.5) is True

    def test_should_close_for_langchain_returns_false_for_browsers_below_threshold(self):
        """should_close_for_langchain returns False for browsers below memory threshold."""
        config = OptimizationConfig()
        
        # Test browser with low memory usage
        assert config.should_close_for_langchain("chrome", 4.0) is False
        assert config.should_close_for_langchain("safari", 4.5) is False

    def test_should_close_for_langchain_edge_case_memory_threshold(self):
        """should_close_for_langchain handles edge case memory threshold calculations."""
        config = OptimizationConfig()
        
        # Test exact boundary conditions
        # For cursor, min_memory_percent=2.0, so 2.0 * 0.5 = 1.0
        assert config.should_close_for_langchain("cursor", 1.0) is True
        assert config.should_close_for_langchain("cursor", 0.9) is False

    def test_optimization_config_singleton(self):
        """optimization_config global instance works correctly."""
        # Test that the global instance exists and has correct type
        assert isinstance(optimization_config, OptimizationConfig)
        
        # Test that it has the same methods as a regular instance
        assert hasattr(optimization_config, 'get_app_profile')
        assert hasattr(optimization_config, 'is_protected')
        assert hasattr(optimization_config, 'is_helper')
        assert hasattr(optimization_config, 'should_close_for_langchain')
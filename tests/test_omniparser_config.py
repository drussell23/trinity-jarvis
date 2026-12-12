# [Ouroboros] Modified by Ouroboros (op=op-01a16e03-) at 2026-10-24 13:07 UTC
# Reason: `backend/vision/omniparser_config.py` has no corresponding test module. CREATE `tests/test_omniparser_config.py` contain

from __future__ import annotations
import json
import os
from pathlib import Path
import pytest
from unittest.mock import patch, mock_open
from backend.core.interactive_brain_router import policy_model
from backend.vision.omniparser_config import (
    OmniParserConfig,
    OmniParserConfigManager,
    get_config_manager,
    get_config,
    update_config,
    is_enabled,
    get_preferred_mode,
    is_cache_enabled,
    get_device,
    cli_show_config,
    cli_reset_config,
    cli_update_config,
)

class TestOmniParserConfig:
    def test_config_defaults(self):
        """Test that default configuration values are set correctly."""
        config = OmniParserConfig()
        assert config.enabled is True
        assert config.auto_mode_selection is True
        assert config.preferred_mode == "auto"
        assert config.cache_enabled is True
        assert config.cache_size == 1000
        assert config.cache_ttl_seconds == 3600
        assert config.max_workers == 4
        assert config.parse_timeout == 10.0
        assert config.omniparser_device == "cpu"
        assert config.omniparser_model_version == "v2"
        assert config.claude_vision_model == policy_model("hands_vision")
        assert config.ocr_confidence_threshold == 50.0
        assert config.min_element_confidence == 0.5
        assert config.detect_buttons is True
        assert config.detect_icons is True
        assert config.detect_text is True
        assert config.detect_inputs is True
        assert config.detect_menus is True
        assert config.share_cache_across_repos is True
        assert config.emit_events_to_bridge is True
        assert config.log_level == "INFO"
        assert config.log_parse_times is True

    def test_config_to_dict(self):
        """Test conversion to dictionary."""
        config = OmniParserConfig(enabled=False, cache_enabled=True)
        data = config.to_dict()
        assert data["enabled"] is False
        assert data["cache_enabled"] is True

    def test_config_from_dict(self):
        """Test creation from dictionary."""
        data = {
            "enabled": False,
            "cache_enabled": True,
            "preferred_mode": "claude_vision",
            "omniparser_device": "cuda",
        }
        config = OmniParserConfig.from_dict(data)
        assert config.enabled is False
        assert config.cache_enabled is True
        assert config.preferred_mode == "claude_vision"
        assert config.omniparser_device == "cuda"

    def test_config_save_load(self, tmp_path):
        """Test saving and loading configuration."""
        config = OmniParserConfig(enabled=False, cache_enabled=True)
        filepath = tmp_path / "test_config.json"
        config.save(filepath)

        loaded_config = OmniParserConfig.load(filepath)
        assert loaded_config.enabled is False
        assert loaded_config.cache_enabled is True

    def test_config_load_nonexistent(self, tmp_path):
        """Test loading when config file doesn't exist."""
        filepath = tmp_path / "nonexistent.json"
        config = OmniParserConfig.load(filepath)
        assert isinstance(config, OmniParserConfig)
        # Should have default values
        assert config.enabled is True

    def test_config_load_corrupted(self, tmp_path):
        """Test loading when config file is corrupted."""
        filepath = tmp_path / "corrupted.json"
        filepath.write_text("{invalid json}")
        config = OmniParserConfig.load(filepath)
        assert isinstance(config, OmniParserConfig)
        # Should have default values
        assert config.enabled is True


class TestOmniParserConfigManager:
    def test_get_config_manager_singleton(self):
        """Test that get_config_manager returns the same instance."""
        manager1 = get_config_manager()
        manager2 = get_config_manager()
        assert manager1 is manager2


    def test_update_config(self):
        """Test updating configuration at runtime."""
        manager = get_config_manager()
        original_config = manager.get_config()
        
        # Update a value
        manager.update_config(enabled=False)
        
        updated_config = manager.get_config(reload=True)
        assert updated_config.enabled is False
        assert updated_config.cache_enabled is True  # Should remain default

    def test_reset_to_defaults(self):
        """Test resetting configuration to defaults."""
        manager = get_config_manager()
        manager.update_config(enabled=False)
        
        manager.reset_to_defaults()
        
        config = manager.get_config(reload=True)
        assert config.enabled is True

    def test_get_stats(self):
        """Test getting configuration statistics."""
        manager = get_config_manager()
        stats = manager.get_stats()
        assert "initialized" in stats
        assert "config_file" in stats
        assert "config_exists" in stats
        assert "enabled" in stats
        assert "preferred_mode" in stats
        assert "cache_enabled" in stats

    def test_env_overrides(self, monkeypatch):
        """Test environment variable overrides."""
        # Set environment variables
        monkeypatch.setenv("OMNIPARSER_ENABLED", "false")
        monkeypatch.setenv("OMNIPARSER_MODE", "ocr")
        monkeypatch.setenv("OMNIPARSER_CACHE_ENABLED", "false")
        monkeypatch.setenv("OMNIPARSER_DEVICE", "cuda")
        monkeypatch.setenv("OMNIPARSER_LOG_LEVEL", "DEBUG")

        manager = get_config_manager()
        config = manager.get_config(reload=True)
        
        assert config.enabled is False
        assert config.preferred_mode == "ocr"
        assert config.cache_enabled is False
        assert config.omniparser_device == "cuda"
        assert config.log_level == "DEBUG"

    def test_env_overrides_missing(self, monkeypatch):
        """Test that missing environment variables don't override."""
        # Clear any existing env vars
        monkeypatch.delenv("OMNIPARSER_ENABLED", raising=False)
        monkeypatch.delenv("OMNIPARSER_MODE", raising=False)
        
        manager = get_config_manager()
        config = manager.get_config(reload=True)
        
        # Should use defaults
        assert config.enabled is True
        assert config.preferred_mode == "auto"


class TestConvenienceFunctions:
    def test_is_enabled(self):
        """Test is_enabled function."""
        assert is_enabled() is True  # Default should be True

    def test_get_preferred_mode(self):
        """Test get_preferred_mode function."""
        assert get_preferred_mode() == "auto"  # Default should be "auto"

    def test_is_cache_enabled(self):
        """Test is_cache_enabled function."""
        assert is_cache_enabled() is True  # Default should be True

    def test_get_device(self):
        """Test get_device function."""
        assert get_device() == "cpu"  # Default should be "cpu"


class TestCLI:
    def test_cli_show_config(self, capsys):
        """Test CLI show config."""
        cli_show_config()
        captured = capsys.readouterr()
        assert "OMNIPARSER CONFIGURATION" in captured.out
        assert "enabled" in captured.out
        assert "cache_enabled" in captured.out

    def test_cli_reset_config(self, capsys):
        """Test CLI reset config."""
        cli_reset_config()
        captured = capsys.readouterr()
        assert "✅ Configuration reset to defaults" in captured.out

    def test_cli_update_config(self, capsys):
        """Test CLI update config with different value types."""
        # Test boolean
        cli_update_config("enabled", "false")
        captured = capsys.readouterr()
        assert "✅ Updated enabled = False" in captured.out
        
        # Test integer
        cli_update_config("cache_size", "2000")
        captured = capsys.readouterr()
        assert "✅ Updated cache_size = 2000" in captured.out
        
        # Test float
        cli_update_config("ocr_confidence_threshold", "75.5")
        captured = capsys.readouterr()
        assert "✅ Updated ocr_confidence_threshold = 75.5" in captured.out

    def test_cli_update_config_invalid_value(self, capsys):
        """Test CLI update config with invalid value (should remain string)."""
        cli_update_config("preferred_mode", "invalid_mode")
        captured = capsys.readouterr()
        assert "✅ Updated preferred_mode = invalid_mode" in captured.out

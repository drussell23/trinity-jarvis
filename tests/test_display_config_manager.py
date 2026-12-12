#!/usr/bin/env python3
# [Ouroboros] Modified by Ouroboros (op=op-01a16d4c-) at 2026-10-24 09:47 UTC
# Reason: `backend/display/display_config_manager.py` has no corresponding test module. CREATE `tests/test_display_config_manager.

"""
Display Configuration Manager Tests
==================================

Tests for DisplayConfigManager functionality.
"""

import json
import tempfile
import shutil
from pathlib import Path
from unittest.mock import patch, MagicMock

from backend.display.display_config_manager import DisplayConfigManager, DisplayConfigVersion


def test_import_smoke_test():
    """Test that the module can be imported and basic classes are accessible."""
    assert DisplayConfigManager is not None
    assert DisplayConfigVersion is not None




def test_init_loads_existing_config():
    """Test that init loads existing config file."""
    with tempfile.TemporaryDirectory() as tmpdir:
        config_path = Path(tmpdir) / 'config.json'
        
        # Create a mock config
        mock_config = {
            'version': '2.0',
            'display_monitoring': {'enabled': False},
            'last_updated': '2025-01-01T00:00:00'
        }
        
        with open(config_path, 'w') as f:
            json.dump(mock_config, f)
        
        manager = DisplayConfigManager(config_path=str(config_path))
        assert manager.config['display_monitoring']['enabled'] is False


def test_load_valid_config():
    """Test loading a valid configuration file."""
    with tempfile.TemporaryDirectory() as tmpdir:
        config_path = Path(tmpdir) / 'config.json'
        
        # Create a valid config
        valid_config = {
            'version': '2.0',
            'display_monitoring': {'enabled': True, 'check_interval_seconds': 15.0},
            'last_updated': '2025-01-01T00:00:00'
        }
        
        with open(config_path, 'w') as f:
            json.dump(valid_config, f)
        
        manager = DisplayConfigManager(config_path=str(config_path))
        loaded_config = manager.load()
        
        assert loaded_config['display_monitoring']['enabled'] is True
        assert loaded_config['display_monitoring']['check_interval_seconds'] == 15.0
        assert loaded_config['version'] == '2.0'


def test_save_config():
    """Test saving configuration to file."""
    with tempfile.TemporaryDirectory() as tmpdir:
        config_path = Path(tmpdir) / 'config.json'
        manager = DisplayConfigManager(config_path=str(config_path))
        
        # Modify config
        manager.set('display_monitoring.enabled', False)
        
        # Save it
        success = manager.save()
        assert success is True
        
        # Verify file was written
        assert config_path.exists()
        
        # Read back and verify
        with open(config_path, 'r') as f:
            saved_config = json.load(f)
        
        assert saved_config['display_monitoring']['enabled'] is False


def test_get_config_value():
    """Test getting configuration values by key."""
    with tempfile.TemporaryDirectory() as tmpdir:
        config_path = Path(tmpdir) / 'config.json'
        manager = DisplayConfigManager(config_path=str(config_path))
        
        # Test default value
        enabled = manager.get('display_monitoring.enabled', False)
        assert enabled is True
        
        # Test setting and getting
        manager.set('display_monitoring.check_interval_seconds', 20.0)
        interval = manager.get('display_monitoring.check_interval_seconds')
        assert interval == 20.0
        
        # Test missing key with default
        nonexistent = manager.get('nonexistent.key', 'default_value')
        assert nonexistent == 'default_value'
        
        # Test missing key without default
        none_result = manager.get('nonexistent.key')
        assert none_result is None




def test_add_display():
    """Test adding a display to configuration."""
    with tempfile.TemporaryDirectory() as tmpdir:
        config_path = Path(tmpdir) / 'config.json'
        manager = DisplayConfigManager(config_path=str(config_path))
        
        # Add a display
        display_config = {
            'id': 'test_display_1',
            'name': 'Test Display 1',
            'display_type': 'external'
        }
        
        success = manager.add_display(display_config)
        assert success is True
        
        # Verify it was added
        displays = manager.get_monitored_displays()
        assert len(displays) == 1
        assert displays[0]['id'] == 'test_display_1'
        assert displays[0]['name'] == 'Test Display 1'
        
        # Test updating existing display
        updated_config = {
            'id': 'test_display_1',
            'name': 'Updated Test Display 1',
            'display_type': 'external'
        }
        
        success = manager.add_display(updated_config)
        displays = manager.get_monitored_displays()
        assert len(displays) == 1  # Should still be one
        assert displays[0]['name'] == 'Updated Test Display 1'


def test_remove_display():
    """Test removing a display from configuration."""
    with tempfile.TemporaryDirectory() as tmpdir:
        config_path = Path(tmpdir) / 'config.json'
        manager = DisplayConfigManager(config_path=str(config_path))
        
        # Add a display
        display_config = {
            'id': 'test_display_1',
            'name': 'Test Display 1',
            'display_type': 'external'
        }
        manager.add_display(display_config)
        
        # Remove it
        success = manager.remove_display('test_display_1')
        assert success is True
        
        # Verify it was removed
        displays = manager.get_monitored_displays()
        assert len(displays) == 0
        
        # Try to remove non-existent display
        success = manager.remove_display('nonexistent')
        assert success is False  # Should return False but not crash


def test_get_monitored_displays():
    """Test getting list of monitored displays."""
    with tempfile.TemporaryDirectory() as tmpdir:
        config_path = Path(tmpdir) / 'config.json'
        manager = DisplayConfigManager(config_path=str(config_path))
        
        # Initially should be empty
        displays = manager.get_monitored_displays()
        assert isinstance(displays, list)
        assert len(displays) == 0
        
        # Add a display
        display_config = {
            'id': 'test_display_1',
            'name': 'Test Display 1',
            'display_type': 'external'
        }
        manager.add_display(display_config)
        
        # Should now have one
        displays = manager.get_monitored_displays()
        assert len(displays) == 1
        assert displays[0]['id'] == 'test_display_1'


def test_apply_preset():
    """Test applying configuration presets."""
    with tempfile.TemporaryDirectory() as tmpdir:
        config_path = Path(tmpdir) / 'config.json'
        manager = DisplayConfigManager(config_path=str(config_path))
        
        # Apply a preset
        success = manager.apply_preset('performance')
        assert success is True
        
        # Verify it was applied
        interval = manager.get('display_monitoring.check_interval_seconds')
        assert interval == 5.0
        
        # Try to apply unknown preset
        success = manager.apply_preset('unknown_preset')
        assert success is False


def test_reset_to_defaults():
    """Test resetting configuration to defaults."""
    with tempfile.TemporaryDirectory() as tmpdir:
        config_path = Path(tmpdir) / 'config.json'
        manager = DisplayConfigManager(config_path=str(config_path))
        
        # Modify some values
        manager.set('display_monitoring.enabled', False)
        manager.set('voice_integration.enabled', False)
        
        # Add a display
        display_config = {
            'id': 'test_display_1',
            'name': 'Test Display 1',
            'display_type': 'external'
        }
        manager.add_display(display_config)
        
        # Reset to defaults
        success = manager.reset_to_defaults()
        assert success is True
        
        # Verify defaults were restored
        enabled = manager.get('display_monitoring.enabled')
        assert enabled is True  # Should be default
        
        # But displays should still be there (reset doesn't touch them)
        displays = manager.get_monitored_displays()
        assert len(displays) == 1
        assert displays[0]['id'] == 'test_display_1'


def test_export_import_config():
    """Test exporting and importing configuration."""
    with tempfile.TemporaryDirectory() as tmpdir:
        config_path = Path(tmpdir) / 'config.json'
        manager = DisplayConfigManager(config_path=str(config_path))
        
        # Export to another file
        export_path = Path(tmpdir) / 'exported.json'
        success = manager.export_config(str(export_path))
        assert success is True
        
        # Verify export file exists
        assert export_path.exists()
        
        # Import it back
        import_path = Path(tmpdir) / 'imported.json'
        shutil.copy(export_path, import_path)
        
        # Create new manager and import
        new_manager = DisplayConfigManager(config_path=str(import_path))
        success = new_manager.import_config(str(export_path))
        assert success is True






def test_migrate_config_from_v1_to_v2():
    """Test config migration from v1.0 to v2.0."""
    with tempfile.TemporaryDirectory() as tmpdir:
        config_path = Path(tmpdir) / 'config.json'
        
        # Create a v1.0 config
        old_config = {
            'version': '1.0',
            'display_monitoring': {'enabled': True},
            'last_updated': '2025-01-01T00:00:00'
        }
        
        with open(config_path, 'w') as f:
            json.dump(old_config, f)
        
        manager = DisplayConfigManager(config_path=str(config_path))
        
        # Should have been migrated to v2.0
        assert manager.config['version'] == '2.0'
        assert manager.config['display_monitoring']['enabled'] is True


def test_validation_and_migrate_missing_sections():
    """Test that missing config sections are added during validation."""
    with tempfile.TemporaryDirectory() as tmpdir:
        config_path = Path(tmpdir) / 'config.json'
        
        # Create a config without some sections
        partial_config = {
            'version': '2.0',
            'display_monitoring': {'enabled': True},
            'last_updated': '2025-01-01T00:00:00'
        }
        
        with open(config_path, 'w') as f:
            json.dump(partial_config, f)
        
        manager = DisplayConfigManager(config_path=str(config_path))
        
        # Should have added missing sections
        assert 'displays' in manager.config
        assert 'voice_integration' in manager.config
        assert 'applescript' in manager.config
        assert 'coregraphics' in manager.config
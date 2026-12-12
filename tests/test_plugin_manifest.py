# [Ouroboros] Modified by Ouroboros (op=op-01a16a27-) at 2026-10-23 19:09 UTC
# Reason: `backend/core/ouroboros/plugins/plugin_manifest.py` has no corresponding test module. CREATE `tests/test_plugin_manifest

from __future__ import annotations
import json
import logging
from pathlib import Path
from typing import Any, Dict
import pytest
from backend.core.ouroboros.plugins.plugin_manifest import (
    PluginManifest,
    PluginManifestError,
    parse_manifest,
    discover_manifests,
    _valid_name,
)

test_dir = Path(__file__).parent / "test_data"

class TestPluginManifest:
    def test_valid_name(self):
        assert _valid_name("valid_name")
        assert _valid_name("valid-name")
        assert _valid_name("valid_name123")
        assert not _valid_name("")
        assert not _valid_name("a" * 65)  # too long
        assert not _valid_name("invalid.name")  # dot not allowed
        assert not _valid_name("invalid name")  # space not allowed

        
    def test_parse_manifest_json(self, tmp_path):
        manifest_dir = tmp_path / "test_plugin"
        manifest_dir.mkdir()
        manifest_file = manifest_dir / "manifest.json"
        manifest_file.write_text(
            json.dumps({
                "name": "test_plugin",
                "type": "gate",
                "entry_module": "handler",
                "entry_class": "TestGate",
                "version": "2.0.0",
                "description": "A test gate plugin",
                "author": "Test Author",
                "tick_interval_s": 45.0
            }), encoding="utf-8"
        )
        
        manifest = parse_manifest(manifest_dir)
        assert manifest.name == "test_plugin"
        assert manifest.type == "gate"
        assert manifest.entry_module == "handler"
        assert manifest.entry_class == "TestGate"
        assert manifest.version == "2.0.0"
        assert manifest.description == "A test gate plugin"
        assert manifest.author == "Test Author"
        assert manifest.tick_interval_s == 45.0
        
        
        
    def test_parse_manifest_invalid_type(self, tmp_path):
        manifest_dir = tmp_path / "test_plugin"
        manifest_dir.mkdir()
        manifest_file = manifest_dir / "manifest.yaml"
        manifest_file.write_text(
            """name: test_plugin
            type: invalid_type
            entry_module: handler
            entry_class: TestSensor
            """, encoding="utf-8"
        )
        
        with pytest.raises(PluginManifestError) as excinfo:
            parse_manifest(manifest_dir)
        assert "type" in str(excinfo.value)
        
        
        
        
    def test_parse_manifest_no_manifest_file(self, tmp_path):
        manifest_dir = tmp_path / "test_plugin"
        manifest_dir.mkdir()
        
        with pytest.raises(PluginManifestError) as excinfo:
            parse_manifest(manifest_dir)
        assert "no manifest.yaml or manifest.json" in str(excinfo.value)
        
        
        
        
    def test_qualified_name(self):
        manifest = PluginManifest(
            name="test_plugin",
            type="sensor",
            entry_module="handler",
            entry_class="TestSensor",
            plugin_dir=Path("/fake/path"),
        )
        assert manifest.qualified_name == "plugin.test_plugin"

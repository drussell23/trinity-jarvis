# [Ouroboros] Modified by Ouroboros (op=op-01a16c13-) at 2026-10-24 04:05 UTC
# Reason: `backend/core/intent/intent_registry.py` has no corresponding test module. CREATE `tests/test_intent_registry.py` contai

import json
import logging
from pathlib import Path

import pytest

from backend.core.intent.intent_registry import (
    IntentDefinition,
    IntentRegistry,
    create_default_registry,
)


def test_import_smoke_test():
    """Test that the module can be imported without errors."""
    assert IntentRegistry is not None
    assert IntentDefinition is not None
    assert create_default_registry is not None


def test_intent_registry_init_with_config_file(tmp_path):
    """Test registry initialization with existing config file."""
    # Create a mock config file
    config_data = {
        "intents": [
            {
                "label": "greeting",
                "patterns": ["hello", "hi"],
                "examples": ["Hello there!"],
                "metadata": {"category": "social"}
            }
        ]
    }
    config_file = tmp_path / "intents.json"
    with open(config_file, "w") as f:
        json.dump(config_data, f)

    # Initialize registry
    registry = IntentRegistry(config_file)
    
    # Check that intent was loaded
    intent = registry.get_intent("greeting")
    assert intent is not None
    assert intent["label"] == "greeting"
    assert intent["patterns"] == ["hello", "hi"]


def test_intent_registry_init_without_config_file(tmp_path):
    """Test registry initialization without config file."""
    # Initialize registry with non-existent path
    registry = IntentRegistry(tmp_path / "nonexistent.json")
    
    # Should be empty
    assert len(registry.intent_labels) == 0


def test_load_from_file_success(tmp_path):
    """Test successful loading from file."""
    config_data = {
        "intents": [
            {
                "label": "farewell",
                "patterns": ["bye", "goodbye"],
                "examples": ["Goodbye!"],
                "metadata": {"category": "social"}
            }
        ]
    }
    config_file = tmp_path / "intents.json"
    with open(config_file, "w") as f:
        json.dump(config_data, f)

    registry = IntentRegistry()
    registry.load_from_file(config_file)
    
    intent = registry.get_intent("farewell")
    assert intent is not None
    assert intent["label"] == "farewell"
    assert intent["patterns"] == ["bye", "goodbye"]






def test_register_intent_basic(tmp_path):
    """Test basic intent registration."""
    registry = IntentRegistry()
    
    registry.register_intent(
        label="test_intent",
        patterns=["pattern1", "pattern2"],
        examples=["example1", "example2"],
        metadata={"category": "test"}
    )
    
    intent = registry.get_intent("test_intent")
    assert intent is not None
    assert intent["label"] == "test_intent"
    assert intent["patterns"] == ["pattern1", "pattern2"]
    assert intent["examples"] == ["example1", "example2"]
    assert intent["metadata"] == {"category": "test"}


def test_register_intent_overwrite(tmp_path):
    """Test that registering an intent with same label overwrites it."""
    registry = IntentRegistry()
    
    # Register first time
    registry.register_intent(
        label="overwrite_test",
        patterns=["old_pattern"]
    )
    
    # Register again with different patterns
    registry.register_intent(
        label="overwrite_test",
        patterns=["new_pattern"]
    )
    
    intent = registry.get_intent("overwrite_test")
    assert intent is not None
    assert intent["patterns"] == ["new_pattern"]


def test_get_all_patterns(tmp_path):
    """Test getting all patterns."""
    registry = IntentRegistry()
    
    registry.register_intent(
        label="intent1",
        patterns=["pattern1", "pattern2"]
    )
    registry.register_intent(
        label="intent2",
        patterns=["pattern3"]
    )
    
    all_patterns = registry.get_all_patterns()
    assert "intent1" in all_patterns
    assert "intent2" in all_patterns
    assert all_patterns["intent1"] == ["pattern1", "pattern2"]
    assert all_patterns["intent2"] == ["pattern3"]


def test_get_all_embeddings(tmp_path):
    """Test getting all embeddings."""
    registry = IntentRegistry()
    
    # Register intent with embeddings
    registry.register_intent(
        label="intent_with_embeddings",
        patterns=["test"],
        embeddings=[[1.0, 2.0], [3.0, 4.0]]
    )
    
    # Register intent without embeddings
    registry.register_intent(
        label="intent_without_embeddings",
        patterns=["test"]
    )
    
    embeddings = registry.get_all_embeddings()
    assert "intent_with_embeddings" in embeddings
    assert "intent_without_embeddings" not in embeddings
    assert embeddings["intent_with_embeddings"] == [[1.0, 2.0], [3.0, 4.0]]




def test_reload_with_config_path(tmp_path):
    """Test reload functionality with valid config file."""
    config_data = {
        "intents": [
            {
                "label": "reload_test",
                "patterns": ["test"]
            }
        ]
    }
    config_file = tmp_path / "intents.json"
    with open(config_file, "w") as f:
        json.dump(config_data, f)

    registry = IntentRegistry(config_file)
    
    # Verify initial state
    intent = registry.get_intent("reload_test")
    assert intent is not None
    
    # Modify config file
    new_config_data = {
        "intents": [
            {
                "label": "reload_test",
                "patterns": ["modified"]
            }
        ]
    }
    with open(config_file, "w") as f:
        json.dump(new_config_data, f)
    
    # Reload
    registry.reload()
    
    intent = registry.get_intent("reload_test")
    assert intent is not None
    assert intent["patterns"] == ["modified"]


def test_intent_labels(tmp_path):
    """Test getting all intent labels."""
    registry = IntentRegistry()
    
    registry.register_intent("intent1", ["pattern1"])
    registry.register_intent("intent2", ["pattern2"])
    
    labels = registry.intent_labels
    assert len(labels) == 2
    assert "intent1" in labels
    assert "intent2" in labels


def test_export_to_file(tmp_path):
    """Test exporting to file."""
    registry = IntentRegistry()
    
    registry.register_intent(
        label="export_test",
        patterns=["pattern1"],
        examples=["example1"]
    )
    
    export_file = tmp_path / "exported_intents.json"
    registry.export_to_file(export_file)
    
    # Verify the file was created and contains expected data
    with open(export_file, "r") as f:
        data = json.load(f)
    
    assert "intents" in data
    assert len(data["intents"]) == 1
    assert data["intents"][0]["label"] == "export_test"
    assert data["intents"][0]["patterns"] == ["pattern1"]


def test_create_default_registry():
    """Test creating default registry."""
    registry = create_default_registry()
    
    # Should have at least the default intents
    labels = registry.intent_labels
    assert len(labels) >= 2  # Should have at least 'follow_up' and 'vision'
    
    # Check that follow_up intent exists
    follow_up_intent = registry.get_intent("follow_up")
    assert follow_up_intent is not None
    assert "yes" in follow_up_intent["patterns"]
    
    # Check that vision intent exists
    vision_intent = registry.get_intent("vision")
    assert vision_intent is not None
    assert "terminal" in vision_intent["patterns"]
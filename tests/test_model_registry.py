# [Ouroboros] Modified by Ouroboros (op=op-01a13479-) at 2026-10-13 08:59 UTC
# Reason: [auto] uncovered_module: test_model_registry.py  `backend/intelligence/model_registry.py` has no corresponding test modu

"""
Model Registry - Unit Tests
=========================

Tests for the model registry functionality including:
- Import behavior
- Model definition validation
- Capability indexing
- Backend deployment checks
- State management
- Performance estimation
"""

from __future__ import annotations
import ast
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, List
import pytest
from unittest.mock import patch, MagicMock

# Import the module under test
from backend.intelligence.model_registry import (
    ModelDeployment,
    ModelState,
    ResourceProfile,
    PerformanceProfile,
    ModelDefinition,
    ModelRegistry,
    get_model_registry,
)


def test_import_smoke_test():
    """Test that the module can be imported without errors"""
    # This test ensures all imports work correctly
    assert ModelDeployment is not None
    assert ModelState is not None
    assert ResourceProfile is not None
    assert PerformanceProfile is not None
    assert ModelDefinition is not None
    assert ModelRegistry is not None
    assert get_model_registry is not None


def test_model_definition_equality_and_hash():
    """Test that ModelDefinition instances can be used in sets and as dict keys"""
    model1 = ModelDefinition(
        name="test_model",
        display_name="Test Model",
        model_type="vision",
        capabilities={"vision_capture"},
        deployment=ModelDeployment.LOCAL_ONLY,
        resources=ResourceProfile(ram_gb=0.5, disk_gb=0),
        performance=PerformanceProfile(latency_ms=100, quality_score=0.95),
    )
    
    model2 = ModelDefinition(
        name="test_model",
        display_name="Test Model 2",
        model_type="vision",
        capabilities={"vision_capture"},
        deployment=ModelDeployment.LOCAL_ONLY,
        resources=ResourceProfile(ram_gb=0.5, disk_gb=0),
        performance=PerformanceProfile(latency_ms=100, quality_score=0.95),
    )
    
    # Models with same name should be equal
    assert model1 == model2
    
    # But they should have the same hash (since they're equal)
    assert hash(model1) == hash(model2)
    
    # Test usage in set
    model_set = {model1, model2}
    assert len(model_set) == 1


def test_model_definition_can_deploy_on():
    """Test the can_deploy_on method with various deployment types and backends"""
    # Test API deployment
    api_model = ModelDefinition(
        name="api_model",
        display_name="API Model",
        model_type="llm",
        capabilities={"llm_inference"},
        deployment=ModelDeployment.API,
        resources=ResourceProfile(ram_gb=0.0, disk_gb=0.0),
        performance=PerformanceProfile(latency_ms=100, quality_score=0.95),
    )
    
    assert api_model.can_deploy_on("api", 16) is True
    assert api_model.can_deploy_on("local", 16) is False
    assert api_model.can_deploy_on("gcp", 32) is False
    
    # Test LOCAL_ONLY deployment
    local_model = ModelDefinition(
        name="local_model",
        display_name="Local Model",
        model_type="vision",
        capabilities={"vision_capture"},
        deployment=ModelDeployment.LOCAL_ONLY,
        resources=ResourceProfile(ram_gb=0.5, disk_gb=0, min_ram_backend_gb=16),
        performance=PerformanceProfile(latency_ms=100, quality_score=0.95),
    )
    
    assert local_model.can_deploy_on("local", 16) is True
    assert local_model.can_deploy_on("local", 8) is False  # Not enough RAM
    assert local_model.can_deploy_on("gcp", 32) is False
    
    # Test GCP_ONLY deployment
    gcp_model = ModelDefinition(
        name="gcp_model",
        display_name="GCP Model",
        model_type="vision",
        capabilities={"object_detection"},
        deployment=ModelDeployment.GCP_ONLY,
        resources=ResourceProfile(ram_gb=3.0, disk_gb=6.0, min_ram_backend_gb=32),
        performance=PerformanceProfile(latency_ms=33, quality_score=0.85),
    )
    
    assert gcp_model.can_deploy_on("gcp", 32) is True
    assert gcp_model.can_deploy_on("gcp", 16) is False  # Not enough RAM
    assert gcp_model.can_deploy_on("local", 16) is False
    
    # Test BOTH deployment
    both_model = ModelDefinition(
        name="both_model",
        display_name="Both Model",
        model_type="vision",
        capabilities={"object_detection"},
        deployment=ModelDeployment.BOTH,
        resources=ResourceProfile(ram_gb=3.0, disk_gb=6.0, min_ram_backend_gb=16),
        performance=PerformanceProfile(latency_ms=33, quality_score=0.85),
    )
    
    assert both_model.can_deploy_on("local", 16) is True
    assert both_model.can_deploy_on("gcp", 32) is True
    assert both_model.can_deploy_on("gcp", 8) is False  # Not enough RAM


def test_model_definition_supports_capability():
    """Test the supports_capability method"""
    model = ModelDefinition(
        name="test_model",
        display_name="Test Model",
        model_type="vision",
        capabilities={"vision_capture", "screenshot"},
        deployment=ModelDeployment.LOCAL_ONLY,
        resources=ResourceProfile(ram_gb=0.5, disk_gb=0),
        performance=PerformanceProfile(latency_ms=100, quality_score=0.95),
    )
    
    assert model.supports_capability("vision_capture") is True
    assert model.supports_capability("screenshot") is True
    assert model.supports_capability("llm_inference") is False


def test_model_definition_get_load_time_estimate():
    """Test the get_load_time_estimate method with different states"""
    # Test LOADED and ACTIVE states (should return 0.0)
    loaded_model = ModelDefinition(
        name="loaded_model",
        display_name="Loaded Model",
        model_type="vision",
        capabilities={"vision_capture"},
        deployment=ModelDeployment.LOCAL_ONLY,
        resources=ResourceProfile(ram_gb=0.5, disk_gb=0),
        performance=PerformanceProfile(latency_ms=100, quality_score=0.95),
        current_state=ModelState.LOADED,
    )
    
    assert loaded_model.get_load_time_estimate() == 0.0
    
    # Test CACHED state
    cached_model = ModelDefinition(
        name="cached_model",
        display_name="Cached Model",
        model_type="vision",
        capabilities={"vision_capture"},
        deployment=ModelDeployment.LOCAL_ONLY,
        resources=ResourceProfile(ram_gb=0.5, disk_gb=0),
        performance=PerformanceProfile(latency_ms=100, quality_score=0.95, load_from_cache_seconds=20.0),
        current_state=ModelState.CACHED,
    )
    
    assert cached_model.get_load_time_estimate() == 20.0
    
    # Test ARCHIVED state
    archived_model = ModelDefinition(
        name="archived_model",
        display_name="Archived Model",
        model_type="vision",
        capabilities={"vision_capture"},
        deployment=ModelDeployment.LOCAL_ONLY,
        resources=ResourceProfile(ram_gb=0.5, disk_gb=0),
        performance=PerformanceProfile(latency_ms=100, quality_score=0.95, load_from_archive_seconds=90.0),
        current_state=ModelState.ARCHIVED,
    )
    
    assert archived_model.get_load_time_estimate() == 90.0
    
    # Test LOADING state
    loading_model = ModelDefinition(
        name="loading_model",
        display_name="Loading Model",
        model_type="vision",
        capabilities={"vision_capture"},
        deployment=ModelDeployment.LOCAL_ONLY,
        resources=ResourceProfile(ram_gb=0.5, disk_gb=0),
        performance=PerformanceProfile(latency_ms=100, quality_score=0.95),
        current_state=ModelState.LOADING,
    )
    
    assert loading_model.get_load_time_estimate() == 10.0
    
    # Test default case (should return 0.0)
    model = ModelDefinition(
        name="default_model",
        display_name="Default Model",
        model_type="vision",
        capabilities={"vision_capture"},
        deployment=ModelDeployment.LOCAL_ONLY,
        resources=ResourceProfile(ram_gb=0.5, disk_gb=0),
        performance=PerformanceProfile(latency_ms=100, quality_score=0.95),
        current_state=ModelState.ERROR,
    )
    
    assert model.get_load_time_estimate() == 0.0


def test_model_registry_initialization():
    """Test that ModelRegistry can be initialized without errors"""
    # This test ensures basic initialization works
    registry = ModelRegistry()
    assert registry is not None
    assert isinstance(registry, ModelRegistry)


def test_get_model_registry_singleton_pattern():
    """Test that get_model_registry returns the same instance"""
    registry1 = get_model_registry()
    registry2 = get_model_registry()
    
    assert registry1 is registry2


def test_model_registry_get_model():
    """Test getting models from the registry"""
    registry = ModelRegistry()
    
    # Test getting existing model
    model = registry.get_model("vision_capture")
    assert model is not None
    assert model.name == "vision_capture"
    
    # Test getting non-existing model
    model = registry.get_model("nonexistent_model")
    assert model is None


def test_model_registry_get_models_for_capability():
    """Test getting models for a specific capability"""
    registry = ModelRegistry()
    
    # Test with a capability that exists
    models = registry.get_models_for_capability("vision_capture")
    assert len(models) >= 1
    assert any(model.name == "vision_capture" for model in models)
    
    # Test with a capability that doesn't exist
    models = registry.get_models_for_capability("nonexistent_capability")
    assert len(models) == 0


def test_model_registry_get_models_for_backend():
    """Test getting models for a specific backend"""
    registry = ModelRegistry()
    
    # Test with local backend
    models = registry.get_models_for_backend("local")
    assert len(models) >= 1
    
    # Test with gcp backend
    models = registry.get_models_for_backend("gcp")
    assert len(models) >= 1


def test_model_registry_get_loaded_models():
    """Test getting loaded models"""
    registry = ModelRegistry()
    
    # Test that we can get loaded models (should be at least some)
    loaded_models = registry.get_loaded_models()
    assert isinstance(loaded_models, list)




def test_model_registry_update_model_state():
    """Test updating model state"""
    registry = ModelRegistry()
    
    # Test updating a model's state
    original_state = registry.get_model("vision_capture").current_state
    registry.update_model_state("vision_capture", ModelState.ACTIVE)
    
    new_state = registry.get_model("vision_capture").current_state
    assert new_state == ModelState.ACTIVE
    
    # Restore original state for other tests
    registry.update_model_state("vision_capture", original_state)


def test_model_registry_record_query():
    """Test recording a query"""
    registry = ModelRegistry()
    
    # Test recording a query
    model = registry.get_model("vision_capture")
    original_queries = model.total_queries
    original_cost = model.total_cost_usd
    
    registry.record_query("vision_capture", cost_usd=0.01)
    
    updated_model = registry.get_model("vision_capture")
    assert updated_model.total_queries == original_queries + 1
    assert updated_model.total_cost_usd == original_cost + 0.01


def test_model_registry_get_status():
    """Test getting registry status"""
    registry = ModelRegistry()
    
    # Test that we can get status
    status = registry.get_status()
    assert isinstance(status, dict)
    assert "total_models" in status
    assert "loaded_models" in status
    assert "total_ram_gb" in status
    assert "models" in status

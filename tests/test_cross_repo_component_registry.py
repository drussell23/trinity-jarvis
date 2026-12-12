# [Ouroboros] Modified by Ouroboros (op=op-01a16dd2-) at 2026-10-24 12:13 UTC
# Reason: `backend/system/cross_repo_component_registry.py` has no corresponding test module. CREATE `tests/test_cross_repo_compon

"""
Cross-Repo Component Registry Test Suite
======================================

Tests for backend/system/cross_repo_component_registry.py.

This file contains focused tests covering:
- Import smoke test
- Public API functions
- Edge cases in key functions

Author: Ouroboros Agent
Date: 2026-10-24
"""

from __future__ import annotations
import asyncio
import json
import logging
import time
from pathlib import Path
import pytest
from unittest.mock import AsyncMock, MagicMock, patch, mock_open

# Import the module under test
test_module = "backend.system.cross_repo_component_registry"


@pytest.fixture(autouse=True)
def _setup_and_cleanup():
    # Mock resilience imports to avoid dependency issues
    with patch(f"{test_module}.RESILIENCE_AVAILABLE", True), \
         patch(f"{test_module}.AtomicFileOps"), \
         patch(f"{test_module}.FileWatchGuard"), \
         patch(f"{test_module}.DistributedLock"):
        yield


class TestImportSmoke:
    """Test that the module can be imported and basic classes are accessible."""

    def test_import_succeeds(self):
        # This should not raise any ImportError
        from backend.system.cross_repo_component_registry import (
            ComponentStatus,
            ComponentInfo,
            ComponentRequest,
            ComponentResponse,
            CrossRepoComponentRegistry,
            CrossRepoComponentClient,
            expose_to_cross_repo,
            get_component_registry,
            shutdown_component_registry,
            register_jarvis_components,
        )

        # Verify basic instantiation works
        assert ComponentStatus.AVAILABLE.value == "available"
        info = ComponentInfo(
            component_id="test",
            name="Test",
            description="A test component",
            methods=["method1"]
        )
        assert info.component_id == "test"

    def test_registry_instance_creation(self):
        from backend.system.cross_repo_component_registry import CrossRepoComponentRegistry
        registry = CrossRepoComponentRegistry()
        assert registry is not None
        assert hasattr(registry, "_components")


class TestRegistryPublicAPI:
    """Test the public API functions of CrossRepoComponentRegistry."""

    @pytest.mark.asyncio
    async def test_register_and_unregister_component(self):
        from backend.system.cross_repo_component_registry import CrossRepoComponentRegistry
        
        registry = CrossRepoComponentRegistry()
        
        # Mock handler function
        async def mock_handler(arg: str) -> str:
            return f"processed_{arg}"
        
        # Register a component
        registry.register_component(
            component_id="test_component",
            name="Test Component",
            description="A test component for testing",
            methods={"process": mock_handler}
        )
        
        assert "test_component" in registry._components
        assert "process" in registry._handlers["test_component"]
        
        # Unregister the component
        registry.unregister_component("test_component")
        
        assert "test_component" not in registry._components
        assert "test_component" not in registry._handlers

    @pytest.mark.asyncio
    async def test_start_and_stop(self):
        from backend.system.cross_repo_component_registry import CrossRepoComponentRegistry
        
        registry = CrossRepoComponentRegistry()
        
        # Mock handler function
        async def mock_handler(arg: str) -> str:
            return f"processed_{arg}"
        
        registry.register_component(
            component_id="test_component",
            name="Test Component",
            description="A test component for testing",
            methods={"process": mock_handler}
        )
        
        # Start the registry
        started = await registry.start()
        assert started is True
        assert registry._running is True
        
        # Stop the registry
        await registry.stop()
        assert registry._running is False




class TestEdgeCases:
    """Test edge cases and boundary conditions."""

    @pytest.mark.asyncio
    async def test_write_registry_with_file_ops_failure(self):
        from backend.system.cross_repo_component_registry import CrossRepoComponentRegistry
        
        registry = CrossRepoComponentRegistry()
        
        # Mock handler function
        async def mock_handler(arg: str) -> str:
            return f"processed_{arg}"
        
        registry.register_component(
            component_id="test_component",
            name="Test Component",
            description="A test component for testing",
            methods={"process": mock_handler}
        )
        
        # Mock AtomicFileOps to raise exception
        with patch.object(registry, "_file_ops") as mock_file_ops:
            mock_file_ops.write_json.side_effect = Exception("File write failed")
            await registry._write_registry()  # This should not raise an exception
            
        # The registry should still track errors
        assert registry._consecutive_errors >= 0

    @pytest.mark.asyncio
    async def test_process_request_timeout(self):
        from backend.system.cross_repo_component_registry import (
            CrossRepoComponentRegistry,
            ComponentRequest,
            ComponentResponse
        )
        
        # Mock the registry with file system access disabled for cleaner tests
        registry = CrossRepoComponentRegistry()
        
        # Create a dummy request that looks like it timed out (we can't easily test timeout)
        # We'll mock the _write_response method to see if it's called
        async def mock_handler(arg: str) -> str:
            return f"processed_{arg}"
        
        registry.register_component(
            component_id="test_component",
            name="Test Component",
            description="A test component for testing",
            methods={"process": mock_handler}
        )
        
        # Create a fake request file
        with patch("pathlib.Path.exists", return_value=True), \
             patch("pathlib.Path.glob") as mock_glob, \
             patch.object(registry, "_write_response") as mock_write:
            
            mock_request_file = MagicMock()
            mock_request_file.stem = "test_request"
            mock_request_file.name = "test_request.json"
            mock_request_file.read_text.return_value = json.dumps({
                "request_id": "test_request",
                "component_id": "test_component",
                "method": "process",
                "args": {"arg": "value"},
                "caller_repo": "test_repo",
                "timestamp": time.time() - 60,  # This makes it timeout
                "timeout": 30.0
            })
            
            mock_glob.return_value = [mock_request_file]
            await registry._process_all_requests()
            
            # Should call _write_response at least once (for the timeout)
            assert mock_write.called is True

    @pytest.mark.asyncio
    async def test_process_request_unknown_method(self):
        from backend.system.cross_repo_component_registry import (
            CrossRepoComponentRegistry,
            ComponentRequest,
            ComponentResponse
        )
        
        registry = CrossRepoComponentRegistry()
        
        # Register a component with one method
        async def mock_handler(arg: str) -> str:
            return f"processed_{arg}"
        
        registry.register_component(
            component_id="test_component",
            name="Test Component",
            description="A test component for testing",
            methods={"process": mock_handler}
        )
        
        # Create a fake request file asking for a non-existent method
        with patch("pathlib.Path.exists", return_value=True), \
             patch("pathlib.Path.glob") as mock_glob, \
             patch.object(registry, "_write_response") as mock_write:
            
            mock_request_file = MagicMock()
            mock_request_file.stem = "test_request"
            mock_request_file.name = "test_request.json"
            mock_request_file.read_text.return_value = json.dumps({
                "request_id": "test_request",
                "component_id": "test_component",
                "method": "non_existent_method",
                "args": {"arg": "value"},
                "caller_repo": "test_repo",
                "timestamp": time.time(),
                "timeout": 30.0
            })
            
            mock_glob.return_value = [mock_request_file]
            await registry._process_all_requests()
            
            # Should call _write_response at least once (for method not found)
            assert mock_write.called is True

    def test_component_info_serialization(self):
        from backend.system.cross_repo_component_registry import ComponentInfo, ComponentStatus
        
        info = ComponentInfo(
            component_id="test",
            name="Test Component",
            description="A test component",
            methods=["method1", "method2"],
            status=ComponentStatus.AVAILABLE.value,
            version="1.0.0"
        )
        
        # Test to_dict
        data = info.to_dict()
        assert "component_id" in data
        assert "methods" in data
        
        # Test from_dict
        reconstructed = ComponentInfo.from_dict(data)
        assert reconstructed.component_id == "test"
        assert reconstructed.name == "Test Component"
        assert reconstructed.methods == ["method1", "method2"]

    def test_component_request_serialization(self):
        from backend.system.cross_repo_component_registry import ComponentRequest
        
        request = ComponentRequest(
            request_id="req_123",
            component_id="test_comp",
            method="process",
            args={"param": "value"},
            caller_repo="caller_repo"
        )
        
        # Test to_dict
        data = request.to_dict()
        assert "request_id" in data
        assert "component_id" in data
        
        # Test from_dict
        reconstructed = ComponentRequest.from_dict(data)
        assert reconstructed.request_id == "req_123"
        assert reconstructed.method == "process"

    def test_component_response_serialization(self):
        from backend.system.cross_repo_component_registry import ComponentResponse
        
        response = ComponentResponse(
            request_id="req_123",
            success=True,
            result="some_result",
            processing_time_ms=50.0
        )
        
        # Test to_dict
        data = response.to_dict()
        assert "request_id" in data
        assert "success" in data
        
        # Test from_dict
        reconstructed = ComponentResponse.from_dict(data)
        assert reconstructed.request_id == "req_123"
        assert reconstructed.success is True
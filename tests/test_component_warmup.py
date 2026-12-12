# [Ouroboros] Modified by Ouroboros (op=op-01a1684c-) at 2026-10-23 10:30 UTC
# Reason: `backend/core/component_warmup.py` has no corresponding test module. CREATE `tests/test_component_warmup.py` containing 

import asyncio
import time
from unittest.mock import AsyncMock, patch, MagicMock
from backend.core.component_warmup import (
    ComponentPriority,
    ComponentStatus,
    ComponentMetrics,
    ComponentDefinition,
    ComponentWarmupSystem,
    get_warmup_system,
    register_component,
    warmup_all_components,
)

class TestComponentWarmupSystem:

    def test_get_warmup_system_singleton(self):
        """Test that get_warmup_system returns the same instance."""
        system1 = get_warmup_system()
        system2 = get_warmup_system()
        assert system1 is system2


    def test_register_component_defaults(self):
        """Test component registration with default parameters."""
        system = get_warmup_system()
        
        async def mock_loader():
            return "loaded"
        
        # Register a component with defaults
        system.register_component(
            name="default_component",
            loader=mock_loader,
        )
        
        # Check default values
        assert "default_component" in system.components
        component = system.components["default_component"]
        assert component.priority == ComponentPriority.MEDIUM  # Default
        assert component.health_check is None
        assert component.dependencies == []
        assert component.timeout == 30.0  # Default
        assert component.retry_count == 2  # Default
        assert component.required is True  # Default

            


    async def test_wait_for_critical(self):
        """Test waiting for critical components."""
        system = get_warmup_system()
        
        # Mock loader function
        async def mock_loader():
            await asyncio.sleep(0.01)
            return "loaded"
        
        # Register a component
        system.register_component("critical_comp", mock_loader, ComponentPriority.CRITICAL)
        
        with patch("psutil.virtual_memory") as mock_mem:
            mock_mem.return_value.percent = 50.0
            mock_mem.return_value.available = 8 * (1024**3)  # 8 GB
            mock_mem.return_value.total = 16 * (1024**3)  # 16 GB
            
            # Start warmup in background
            task = asyncio.create_task(system.warmup_all())
            
            # Wait for critical components to be ready
            await system.wait_for_critical()
            
            # Task should still be running but critical components are done
            assert not task.done()  # Still loading non-critical
            
            # Cancel the task
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def test_wait_for_component(self):
        """Test waiting for a specific component."""
        system = get_warmup_system()
        
        # Mock loader function
        async def mock_loader():
            await asyncio.sleep(0.01)
            return "loaded"
        
        # Register a component
        system.register_component("test_comp", mock_loader, ComponentPriority.MEDIUM)
        
        with patch("psutil.virtual_memory") as mock_mem:
            mock_mem.return_value.percent = 50.0
            mock_mem.return_value.available = 8 * (1024**3)  # 8 GB
            mock_mem.return_value.total = 16 * (1024**3)  # 16 GB
            
            # Start warmup in background
            task = asyncio.create_task(system.warmup_all())
            
            # Wait for specific component to be ready
            await system.wait_for_component("test_comp")
            
            # Task should still be running
            assert not task.done()  # Still loading other components
            
            # Cancel the task
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

            
    def test_is_ready(self):
        """Test checking if a component is ready."""
        system = get_warmup_system()
        
        # Mock loader function
        async def mock_loader():
            return "loaded"
        
        # Register and load component
        system.register_component("test_comp", mock_loader, ComponentPriority.CRITICAL)
        
        with patch("psutil.virtual_memory") as mock_mem:
            mock_mem.return_value.percent = 50.0
            mock_mem.return_value.available = 8 * (1024**3)  # 8 GB
            mock_mem.return_value.total = 16 * (1024**3)  # 16 GB
            
            result = system.is_ready("test_comp")
            assert not result  # Not ready yet since warmup not run
            
            # Run warmup
            asyncio.run(system.warmup_all())
            
            result = system.is_ready("test_comp")
            assert result is True

    def test_get_status(self):
        """Test getting component status."""
        system = get_warmup_system()
        
        # Mock loader function
        async def mock_loader():
            return "loaded"
        
        # Register component
        system.register_component("test_comp", mock_loader, ComponentPriority.CRITICAL)
        
        status = system.get_status("test_comp")
        assert status == ComponentStatus.PENDING
        
    def test_convenience_functions(self):
        """Test convenience functions."""
        # Mock loader function
        async def mock_loader():
            return "loaded"
        
        # Test register_component convenience function
        register_component("test_convenience", mock_loader)
        
        system = get_warmup_system()
        assert "test_convenience" in system.components
        
        # Test warmup_all_components convenience function
        with patch.object(system, 'warmup_all', new_callable=AsyncMock) as mock_warmup:
            mock_warmup.return_value = {'ready_count': 1, 'total_count': 1}
            result = asyncio.run(warmup_all_components())
            assert result == {'ready_count': 1, 'total_count': 1}

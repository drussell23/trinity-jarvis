# [Ouroboros] Modified by Ouroboros (op=op-01a1699a-) at 2026-10-23 16:33 UTC
# Reason: `backend/core/memory_controller.py` has no corresponding test module. CREATE `tests/test_memory_controller.py` containin

import asyncio
import time
from unittest.mock import AsyncMock, patch, MagicMock
from backend.core.memory_controller import (
    MemoryPressure,
    MemorySnapshot,
    MemoryController
)

class TestMemoryController:

    def test_init_defaults(self):
        """Test controller initialization with defaults."""
        controller = MemoryController()
        
        assert controller.target_percent == 60.0
        assert controller.monitoring_interval == 5.0
        assert controller.thresholds[MemoryPressure.LOW] == 40
        assert controller.thresholds[MemoryPressure.MODERATE] == 60
        assert controller.thresholds[MemoryPressure.HIGH] == 75
        assert controller.thresholds[MemoryPressure.CRITICAL] == 85
        assert len(controller.memory_history) == 0
        assert controller.predicted_pressure == MemoryPressure.MODERATE
        assert controller.prediction_confidence == 0.0
        assert controller.gc_runs == 0
        assert controller.gc_freed_mb == 0
        assert controller.is_monitoring is False
        
    def test_init_with_custom_values(self):
        """Test controller initialization with custom values."""
        controller = MemoryController(target_percent=70.0, monitoring_interval=10.0)
        
        assert controller.target_percent == 70.0
        assert controller.monitoring_interval == 10.0
        
        
        
    @patch('psutil.virtual_memory')
    def test_get_memory_stats(self, mock_mem):
        """Test getting memory statistics."""
        controller = MemoryController()
        
        # Mock psutil return values
        mock_mem.return_value.total = 16 * (1024**3)  # 16 GB
        mock_mem.return_value.available = 8 * (1024**3)  # 8 GB
        mock_mem.return_value.percent = 50.0
        
        stats = controller.get_memory_stats()
        
        assert 'current' in stats
        assert 'history' in stats
        assert 'prediction' in stats
        assert 'optimization' in stats
        
    @patch('psutil.virtual_memory')
    async def test_optimize_memory(self, mock_mem):
        """Test memory optimization."""
        controller = MemoryController()
        
        # Mock psutil return values
        mock_mem.return_value.total = 16 * (1024**3)  # 16 GB
        mock_mem.return_value.available = 8 * (1024**3)  # 8 GB
        mock_mem.return_value.percent = 50.0
        
        result = await controller.optimize_memory()
        
        assert isinstance(result, dict)
        assert 'success' in result
        assert 'start_percent' in result
        assert 'end_percent' in result
        assert 'freed_mb' in result
        assert 'actions' in result
        
        
    def test_should_load_model_ok(self):
        """Test that model loading should be allowed when conditions are good."""
        controller = MemoryController()
        
        with patch.object(controller, '_take_snapshot') as mock_snapshot:
            # Mock snapshot to return sufficient memory and low pressure
            mock_snapshot.return_value.available_mb = 10240.0  # 10GB available
            mock_snapshot.return_value.pressure = MemoryPressure.LOW
            
            # Predicted pressure should also be low
            controller.predicted_pressure = MemoryPressure.LOW
            controller.prediction_confidence = 0.8
            
            can_load, reason = controller.should_load_model(1024)  # 1GB model
            assert can_load is True
            assert reason == 'OK'
            
    def test_should_load_model_insufficient_memory(self):
        """Test that model loading should be denied due to insufficient memory."""
        controller = MemoryController()
        
        with patch.object(controller, '_take_snapshot') as mock_snapshot:
            # Mock snapshot to return insufficient memory
            mock_snapshot.return_value.available_mb = 512.0  # Only 512MB available
            mock_snapshot.return_value.pressure = MemoryPressure.LOW
            
            can_load, reason = controller.should_load_model(1024)  # 1GB model
            assert can_load is False
            assert 'Insufficient memory' in reason
            
    def test_should_load_model_critical_pressure(self):
        """Test that model loading should be denied due to critical pressure."""
        controller = MemoryController()
        
        with patch.object(controller, '_take_snapshot') as mock_snapshot:
            # Mock snapshot to return critical pressure
            mock_snapshot.return_value.available_mb = 10240.0  # 10GB available
            mock_snapshot.return_value.pressure = MemoryPressure.CRITICAL
            
            can_load, reason = controller.should_load_model(1024)  # 1GB model
            assert can_load is False
            assert 'Memory pressure is critical' in reason
            
    def test_should_load_model_high_pressure_large_model(self):
        """Test that large model loading should be denied due to high pressure."""
        controller = MemoryController()
        
        with patch.object(controller, '_take_snapshot') as mock_snapshot:
            # Mock snapshot to return high pressure and large model
            mock_snapshot.return_value.available_mb = 10240.0  # 10GB available
            mock_snapshot.return_value.pressure = MemoryPressure.HIGH
            
            can_load, reason = controller.should_load_model(3072)  # 3GB model (too large)
            assert can_load is False
            assert 'Memory pressure too high for large model' in reason
            
    def test_should_load_model_predicted_critical(self):
        """Test that model loading should be denied due to predicted critical pressure."""
        controller = MemoryController()
        
        with patch.object(controller, '_take_snapshot') as mock_snapshot:
            # Mock snapshot to return normal conditions
            mock_snapshot.return_value.available_mb = 10240.0  # 10GB available
            mock_snapshot.return_value.pressure = MemoryPressure.LOW
            
            # Set predicted pressure to critical with high confidence
            controller.predicted_pressure = MemoryPressure.CRITICAL
            controller.prediction_confidence = 0.8
            
            can_load, reason = controller.should_load_model(1024)  # 1GB model
            assert can_load is False
            assert 'Memory pressure predicted to become critical' in reason
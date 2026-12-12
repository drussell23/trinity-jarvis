#!/usr/bin/env python3
# [Ouroboros] Modified by Ouroboros (op=op-01a13572-) at 2026-10-13 13:44 UTC
# Reason: [auto] uncovered_module: test_vision_memory_safety_config.py  `backend/vision/vision_memory_safety_config.py` has no cor

"""
Tests for vision_memory_safety_config module
"""

import asyncio
import pytest
from unittest.mock import patch, MagicMock
from backend.vision.vision_memory_safety_config import (
    MemorySafetyConfig,
    MemorySafetyMonitor,
    apply_memory_safety_config
)


class TestMemorySafetyConfig:
    
    def test_get_safe_config(self):
        """Test that get_safe_config returns expected configuration"""
        config = MemorySafetyConfig.get_safe_config()
        
        assert 'max_concurrent_requests' in config
        assert 'cache_enabled' in config
        assert 'cache_size_mb' in config
        assert 'max_cache_items' in config
        assert 'memory_threshold_percent' in config
        assert 'max_image_dimension' in config
        assert 'compression_enabled' in config
        assert 'jpeg_quality' in config
        assert 'sliding_window_threshold_pixels' in config
        assert 'enable_memory_efficient_mode' in config
        assert 'enable_dynamic_compression' in config
        assert 'enable_aggressive_gc' in config
        
        # Check specific values
        assert config['max_concurrent_requests'] == 10
        assert config['max_cache_items'] == 50
        assert config['memory_threshold_percent'] == 60.0
        assert config['max_image_dimension'] == 2048
        assert config['compression_enabled'] is True
        assert config['jpeg_quality'] == 85
        
    @patch('psutil.virtual_memory')
    @patch('psutil.Process')
    def test_check_memory_safety_safe(self, mock_process, mock_virtual_memory):
        """Test check_memory_safety when system is safe"""
        # Setup mocks
        mock_mem = MagicMock()
        mock_mem.available = 4 * 1024**3  # 4GB available
        mock_virtual_memory.return_value = mock_mem
        
        mock_proc = MagicMock()
        mock_proc.memory_info().rss = 100 * 1024**2  # 100MB used
        mock_process.return_value = mock_proc
        
        # Test
        result = MemorySafetyConfig.check_memory_safety()
        
        assert result['is_safe'] is True
        assert result['process_mb'] == 100.0
        assert result['system_available_gb'] == 4.0
        
    @patch('psutil.virtual_memory')
    @patch('psutil.Process')
    def test_check_memory_safety_unsafe_process(self, mock_process, mock_virtual_memory):
        """Test check_memory_safety when process memory is too high"""
        # Setup mocks
        mock_mem = MagicMock()
        mock_mem.available = 4 * 1024**3  # 4GB available
        mock_virtual_memory.return_value = mock_mem
        
        mock_proc = MagicMock()
        mock_proc.memory_info().rss = 3000 * 1024**2  # 3GB used (over limit)
        mock_process.return_value = mock_proc
        
        # Test
        result = MemorySafetyConfig.check_memory_safety()
        
        assert result['is_safe'] is False
        assert result['process_mb'] == 3000.0
        
    @patch('psutil.virtual_memory')
    @patch('psutil.Process')
    def test_check_memory_safety_unsafe_system(self, mock_process, mock_virtual_memory):
        """Test check_memory_safety when system memory is too low"""
        # Setup mocks
        mock_mem = MagicMock()
        mock_mem.available = 1 * 1024**3  # 1GB available (under limit)
        mock_virtual_memory.return_value = mock_mem
        
        mock_proc = MagicMock()
        mock_proc.memory_info().rss = 100 * 1024**2  # 100MB used
        mock_process.return_value = mock_proc
        
        # Test
        result = MemorySafetyConfig.check_memory_safety()
        
        assert result['is_safe'] is False
        assert result['system_available_gb'] == 1.0
        
    def test_estimate_memory_usage_small_image(self):
        """Test memory estimation for small image"""
        estimate = MemorySafetyConfig.estimate_memory_usage(640, 480)
        
        assert estimate['size_category'] == 'small'
        assert estimate['base_memory_mb'] == 20
        assert estimate['total_estimate_mb'] == 20  # No concurrent overhead
        
    def test_estimate_memory_usage_medium_image(self):
        """Test memory estimation for medium image"""
        estimate = MemorySafetyConfig.estimate_memory_usage(1920, 1080)
        
        assert estimate['size_category'] == 'medium'
        assert estimate['base_memory_mb'] == 100
        
    def test_estimate_memory_usage_large_image(self):
        """Test memory estimation for large image"""
        estimate = MemorySafetyConfig.estimate_memory_usage(3840, 2160)
        
        assert estimate['size_category'] == 'large'
        assert estimate['base_memory_mb'] == 300
        
    def test_estimate_memory_usage_concurrent_requests(self):
        """Test memory estimation with concurrent requests"""
        estimate = MemorySafetyConfig.estimate_memory_usage(640, 480, concurrent_requests=3)
        
        assert estimate['size_category'] == 'small'
        assert estimate['base_memory_mb'] == 20
        assert estimate['concurrent_memory_mb'] == 20  # (3-1) * 10
        assert estimate['total_estimate_mb'] == 40
        


class TestMemorySafetyMonitor:
    
    def test_monitor_init(self):
        """Test MemorySafetyMonitor initialization"""
        mock_analyzer = MagicMock()
        monitor = MemorySafetyMonitor(mock_analyzer)
        
        assert monitor.analyzer == mock_analyzer
        assert monitor.rejected_requests == 0
        assert monitor.warning_logged is False
        
    @patch('psutil.virtual_memory')
    @patch('psutil.Process')
    async def test_check_before_analysis_safe(self, mock_process, mock_virtual_memory):
        """Test check_before_analysis when safe"""
        # Setup mocks
        mock_mem = MagicMock()
        mock_mem.available = 4 * 1024**3  # 4GB available
        mock_virtual_memory.return_value = mock_mem
        
        mock_proc = MagicMock()
        mock_proc.memory_info().rss = 100 * 1024**2  # 100MB used
        mock_process.return_value = mock_proc
        
        mock_analyzer = MagicMock()
        mock_analyzer._semaphore = MagicMock()
        mock_analyzer._semaphore._value = 1
        
        monitor = MemorySafetyMonitor(mock_analyzer)
        
        # Test
        result = await monitor.check_before_analysis(640, 480)
        assert result is True
        
    @patch('psutil.virtual_memory')
    @patch('psutil.Process')
    async def test_check_before_analysis_unsafe(self, mock_process, mock_virtual_memory):
        """Test check_before_analysis when unsafe"""
        # Setup mocks
        mock_mem = MagicMock()
        mock_mem.available = 1 * 1024**3  # 1GB available (under limit)
        mock_virtual_memory.return_value = mock_mem
        
        mock_proc = MagicMock()
        mock_proc.memory_info().rss = 100 * 1024**2  # 100MB used
        mock_process.return_value = mock_proc
        
        mock_analyzer = MagicMock()
        mock_analyzer._semaphore = MagicMock()
        mock_analyzer._semaphore._value = 1
        
        monitor = MemorySafetyMonitor(mock_analyzer)
        
        # Test
        result = await monitor.check_before_analysis(640, 480)
        assert result is False
        assert monitor.rejected_requests == 1
        
    def test_get_status(self):
        """Test get_status method"""
        with patch('psutil.virtual_memory') as mock_virtual_memory, \
             patch('psutil.Process') as mock_process:
            
            mock_mem = MagicMock()
            mock_mem.available = 4 * 1024**3  # 4GB available
            mock_virtual_memory.return_value = mock_mem
            
            mock_proc = MagicMock()
            mock_proc.memory_info().rss = 100 * 1024**2  # 100MB used
            mock_process.return_value = mock_proc
            
            monitor = MemorySafetyMonitor(MagicMock())
            status = monitor.get_status()
            
            assert 'is_safe' in status
            assert 'process_mb' in status
            assert 'system_available_gb' in status
            assert 'rejected_requests' in status
            assert status['rejected_requests'] == 0


class TestApplyMemorySafetyConfig:
    
    def test_apply_memory_safety_config(self):
        """Test apply_memory_safety_config function"""
        mock_analyzer = MagicMock()
        mock_analyzer.config = MagicMock()
        
        # Mock the config attributes
        for attr in ['max_concurrent_requests', 'cache_enabled', 'cache_size_mb',
                    'max_cache_items', 'memory_threshold_percent', 'max_image_dimension',
                    'compression_enabled', 'jpeg_quality', 'sliding_window_threshold_pixels',
                    'enable_memory_efficient_mode', 'enable_dynamic_compression', 'enable_aggressive_gc']:
            setattr(mock_analyzer.config, attr, 'old_value')
        
        # Apply config
        result = apply_memory_safety_config(mock_analyzer)
        
        # Check that the configuration was applied
        assert result == mock_analyzer
        assert hasattr(result, 'memory_monitor')
        
        # Check that config attributes were updated
        assert mock_analyzer.config.max_concurrent_requests == 10
        assert mock_analyzer.config.max_cache_items == 50
        assert mock_analyzer.config.memory_threshold_percent == 60.0
        assert mock_analyzer.config.max_image_dimension == 2048
        assert mock_analyzer.config.compression_enabled is True
        assert mock_analyzer.config.jpeg_quality == 85
        assert mock_analyzer.config.enable_memory_efficient_mode is True
        assert mock_analyzer.config.enable_dynamic_compression is True
        assert mock_analyzer.config.enable_aggressive_gc is True
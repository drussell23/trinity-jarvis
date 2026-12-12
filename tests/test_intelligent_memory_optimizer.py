# [Ouroboros] Modified by Ouroboros (op=op-01a156fe-) at 2026-10-20 02:05 UTC
# Reason: `backend/memory/intelligent_memory_optimizer.py` has no corresponding test module. CREATE `tests/test_intelligent_memory

from __future__ import annotations
import asyncio
import json
import os
import subprocess
import sys
import pytest
from unittest.mock import AsyncMock, MagicMock, patch, call
from backend.memory.intelligent_memory_optimizer import (
    IntelligentMemoryOptimizer,
    ProcessInfo,
    MemoryOptimizationAPI
)

class _FakeBroker:
    def __init__(self):
        self.latest_snapshot = None


def test_import_smoke_test():
    # This test ensures the module can be imported without errors
    assert IntelligentMemoryOptimizer is not None
    assert ProcessInfo is not None
    assert MemoryOptimizationAPI is not None


def test_process_info_initialization():
    # Test basic ProcessInfo initialization
    proc = ProcessInfo(1234, "TestApp", 5.0, 100.0)
    assert proc.pid == 1234
    assert proc.name == "TestApp"
    assert proc.memory_percent == 5.0
    assert proc.memory_mb == 100.0


def test_process_info_killable_determination():
    # Test that killable processes are correctly identified
    proc = ProcessInfo(1234, "Helper", 5.0, 100.0)
    assert proc.can_kill is True

    # Test that protected processes are not killable
    proc = ProcessInfo(1234, "python", 5.0, 100.0)
    assert proc.can_kill is False

    # Test that unknown processes are not killable
    proc = ProcessInfo(1234, "UnknownApp", 5.0, 100.0)
    assert proc.can_kill is False


def test_process_info_suspendable_determination():
    # Test that suspendable processes are correctly identified
    proc = ProcessInfo(1234, "Slack", 5.0, 100.0)
    assert proc.can_suspend is True

    # Test that non-suspendable processes are not suspendable
    proc = ProcessInfo(1234, "UnknownApp", 5.0, 100.0)
    assert proc.can_suspend is False


def test_optimizer_initialization():
    # Test basic optimizer initialization
    optimizer = IntelligentMemoryOptimizer()
    assert optimizer.target_memory_percent == 45
    assert optimizer.is_macos is (sys.platform == "darwin")


def test_optimizer_register_with_broker():
    # Test broker registration
    optimizer = IntelligentMemoryOptimizer()
    fake_broker = _FakeBroker()
    optimizer.register_with_broker(fake_broker)
    assert optimizer._mcp_active is True
    assert optimizer._broker is fake_broker


def test_optimizer_get_memory_percent_from_broker():
    # Test broker memory percent retrieval
    optimizer = IntelligentMemoryOptimizer()
    fake_broker = _FakeBroker()
    optimizer.register_with_broker(fake_broker)
    
    # Should return None when no snapshot
    assert optimizer._get_memory_percent_from_broker() is None
    
    # Test with valid snapshot
    fake_broker.latest_snapshot = MagicMock()
    fake_broker.latest_snapshot.physical_total = 8000
    fake_broker.latest_snapshot.physical_free = 4000
    result = optimizer._get_memory_percent_from_broker()
    assert result == 50.0  # (8000 - 4000) / 8000 * 100


def test_optimizer_get_memory_snapshot_from_broker():
    # Test broker memory snapshot retrieval
    optimizer = IntelligentMemoryOptimizer()
    fake_broker = _FakeBroker()
    optimizer.register_with_broker(fake_broker)
    
    # Should return None when no snapshot
    assert optimizer._get_memory_snapshot_from_broker() is None
    
    # Test with valid snapshot
    fake_broker.latest_snapshot = MagicMock()
    fake_broker.latest_snapshot.physical_total = 8000
    fake_broker.latest_snapshot.physical_free = 4000
    result = optimizer._get_memory_snapshot_from_broker()
    assert result is not None
    assert result["percent"] == 50.0
    assert result["used"] == 4000
    assert result["total"] == 8000




def test_optimizer_optimize_for_langchain_success_case():
    # Test successful optimization case
    optimizer = IntelligentMemoryOptimizer()
    
    # Mock the broker to return current memory as below target
    with patch.object(optimizer, '_get_memory_percent_from_broker', return_value=40.0):
        success, report = asyncio.run(optimizer.optimize_for_langchain())
        assert success is True
        assert report["success"] is True
        assert report["final_percent"] == 40.0


def test_optimizer_optimize_for_langchain_aggressive_mode():
    # Test aggressive mode optimization
    optimizer = IntelligentMemoryOptimizer()
    
    # Mock the broker to return current memory as above target
    with patch.object(optimizer, '_get_memory_percent_from_broker', return_value=60.0):
        success, report = asyncio.run(optimizer.optimize_for_langchain(aggressive=True))
        assert success is False  # Not enough memory freed in mock
        assert report["aggressive_mode"] is True


def test_optimizer_optimize_python_memory():
    # Test Python memory optimization
    optimizer = IntelligentMemoryOptimizer()
    
    with patch('gc.collect') as mock_collect:
        with patch('gc.get_referents') as mock_get_referents:
            mock_get_referents.return_value = []
            freed_mb = asyncio.run(optimizer._optimize_python_memory())
            assert freed_mb >= 0




def test_optimizer_clear_system_caches():
    # Test system cache clearing
    optimizer = IntelligentMemoryOptimizer()
    
    with patch('subprocess.run') as mock_run:
        mock_run.return_value = MagicMock(returncode=0)
        freed_mb = asyncio.run(optimizer._clear_system_caches())
        assert freed_mb >= 0




def test_optimizer_optimize_browser_memory():
    # Test browser memory optimization
    optimizer = IntelligentMemoryOptimizer()
    
    with patch('psutil.process_iter') as mock_process_iter:
        mock_proc = MagicMock()
        mock_proc.pid = 1234
        mock_proc.name.return_value = "Safari"
        mock_proc.memory_info.return_value = MagicMock(rss=50 * 1024 * 1024)  # 50MB
        mock_process_iter.return_value = [mock_proc]
        
        with patch('psutil.Process') as mock_process:
            mock_process_instance = MagicMock()
            mock_process.return_value = mock_process_instance
            freed_mb = asyncio.run(optimizer._optimize_browser_memory())
            assert freed_mb >= 0


def test_optimizer_suspend_background_apps():
    # Test background app suspension
    optimizer = IntelligentMemoryOptimizer()
    
    with patch('psutil.process_iter') as mock_process_iter:
        mock_proc = MagicMock()
        mock_proc.pid = 1234
        mock_proc.name.return_value = "Slack"
        mock_proc.memory_info.return_value = MagicMock(rss=30 * 1024 * 1024)  # 30MB
        mock_process_iter.return_value = [mock_proc]
        
        with patch('psutil.Process') as mock_process:
            mock_process_instance = MagicMock()
            mock_process.return_value = mock_process_instance
            freed_mb = asyncio.run(optimizer._suspend_background_apps())
            assert freed_mb >= 0


def test_optimizer_purge_inactive_memory():
    # Test inactive memory purging
    optimizer = IntelligentMemoryOptimizer()
    
    with patch('subprocess.run') as mock_run:
        mock_run.return_value = MagicMock(returncode=0)
        freed_mb = asyncio.run(optimizer._purge_inactive_memory())
        assert freed_mb >= 0


def test_optimizer_save_optimization_report():
    # Test report saving
    optimizer = IntelligentMemoryOptimizer()
    
    with patch('builtins.open', new_callable=MagicMock) as mock_open:
        mock_file = MagicMock()
        mock_open.return_value.__enter__.return_value = mock_file
        
        report = {
            "initial_percent": 60.0,
            "target_percent": 45.0,
            "actions_taken": [],
            "memory_freed_mb": 0,
            "final_percent": 60.0,
            "success": False,
            "aggressive_mode": False,
        }
        
        optimizer._save_optimization_report(report)
        mock_file.write.assert_called()


def test_optimizer_get_optimization_suggestions():
    # Test getting optimization suggestions
    optimizer = IntelligentMemoryOptimizer()
    
    with patch('psutil.process_iter') as mock_process_iter:
        mock_proc = MagicMock()
        mock_proc.info = {'name': 'TestApp', 'memory_percent': 5.0}
        mock_process_iter.return_value = [mock_proc]
        
        suggestions = asyncio.run(optimizer.get_optimization_suggestions())
        assert isinstance(suggestions, list)


def test_memory_optimization_api_initialization():
    # Test API initialization
    api = MemoryOptimizationAPI()
    assert api.optimizer is not None


def test_memory_optimization_api_optimize_for_mode_langchain():
    # Test LangChain mode optimization
    api = MemoryOptimizationAPI()
    
    with patch.object(api.optimizer, 'optimize_for_langchain', return_value=(True, {})):
        result = asyncio.run(api.optimize_for_mode('langchain'))
        assert result['success'] is True
        assert 'message' in result


def test_memory_optimization_api_optimize_for_mode_unsupported():
    # Test unsupported mode
    api = MemoryOptimizationAPI()
    
    result = asyncio.run(api.optimize_for_mode('unsupported'))
    assert 'error' in result


def test_memory_optimization_api_get_suggestions():
    # Test getting suggestions via API
    api = MemoryOptimizationAPI()
    
    with patch.object(api.optimizer, 'get_optimization_suggestions', return_value=['Suggestion 1']):
        result = asyncio.run(api.get_suggestions())
        assert 'suggestions' in result
        assert 'current_memory_percent' in result

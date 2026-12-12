# [Ouroboros] Modified by Ouroboros (op=op-01a16837-) at 2026-10-23 10:06 UTC
# Reason: `backend/core/memory_aware_startup.py` has no corresponding test module. CREATE `tests/test_memory_aware_startup.py` con

from __future__ import annotations
from unittest.mock import MagicMock, patch, AsyncMock
import asyncio
import pytest

class MockMemoryStatus:
    def __init__(self, available_gb=8.0, free_gb=6.0, total_gb=16.0, used_gb=10.0,
                 memory_pressure=50.0, page_outs=0):
        self.available_gb = available_gb
        self.free_gb = free_gb
        self.total_gb = total_gb
        self.used_gb = used_gb
        self.memory_pressure = memory_pressure
        self.page_outs = page_outs
        self.compressed_gb = 0.0
        self.wired_gb = 0.0


class MockStartupDecision:
    def __init__(self, mode=None, use_cloud_ml=False, skip_local_whisper=False,
                 skip_local_speechbrain=False, skip_local_ecapa=False,
                 skip_component_warmup=False, skip_neural_mesh=False,
                 gcp_vm_required=False, reason="test", memory_status=None):
        self.mode = mode or "local_full"
        self.use_cloud_ml = use_cloud_ml
        self.skip_local_whisper = skip_local_whisper
        self.skip_local_speechbrain = skip_local_speechbrain
        self.skip_local_ecapa = skip_local_ecapa
        self.skip_component_warmup = skip_component_warmup
        self.skip_neural_mesh = skip_neural_mesh
        self.gcp_vm_required = gcp_vm_required
        self.reason = reason
        self.memory_status = memory_status or MockMemoryStatus()
        self.recommendations = []


def _make_vmem(percent: float) -> MagicMock:
    vm = MagicMock()
    vm.percent = percent
    return vm


@pytest.mark.asyncio
async def test_memory_aware_startup_import_smoke_test():
    """Ensure the module can be imported without errors."""
    from backend.core.memory_aware_startup import (
        MemoryAwareStartup,
        StartupMode,
        MemoryStatus,
        StartupDecision
    )

    # Test that classes are accessible
    assert MemoryAwareStartup
    assert StartupMode
    assert MemoryStatus
    assert StartupDecision


@pytest.mark.asyncio
async def test_get_memory_status_macos_success():
    """Test successful macOS memory status retrieval."""
    from backend.core.memory_aware_startup import MemoryAwareStartup

    # Mock subprocess calls to simulate vm_stat and sysctl output
    with patch("asyncio.create_subprocess_exec") as mock_create_subprocess:
        # First call - vm_stat
        mock_vm_stat = AsyncMock()
        mock_vm_stat.communicate = AsyncMock(return_value=(
            b"Pages free: 123456.\nPages active: 789012.\n",
            b""
        ))
        mock_create_subprocess.return_value = mock_vm_stat
        
        # Second call - sysctl
        mock_sysctl = AsyncMock()
        mock_sysctl.communicate = AsyncMock(return_value=(b"17179869184\n", b""))
        mock_create_subprocess.side_effect = [mock_vm_stat, mock_sysctl]

        startup_manager = MemoryAwareStartup()
        result = await startup_manager.get_memory_status()

        assert hasattr(result, 'available_gb')
        assert hasattr(result, 'total_gb')
        assert hasattr(result, 'memory_pressure')


@pytest.mark.asyncio
async def test_get_memory_status_fallback_to_psutil():
    """Test fallback to psutil when macOS vm_stat fails."""
    from backend.core.memory_aware_startup import MemoryAwareStartup

    with patch("sys.platform", "linux"):
        with patch("psutil.virtual_memory") as mock_vmem:
            mock_vmem.return_value = _make_vmem(75.0)
            startup_manager = MemoryAwareStartup()
            result = await startup_manager.get_memory_status()

            assert hasattr(result, 'available_gb')
            assert hasattr(result, 'memory_pressure')


@pytest.mark.asyncio
async def test_determine_startup_mode_local_full():
    """Test LOCAL_FULL startup mode when sufficient RAM available."""
    from backend.core.memory_aware_startup import MemoryAwareStartup, StartupMode

    with patch.object(MemoryAwareStartup, 'get_memory_status') as mock_get_mem:
        mock_get_mem.return_value = MockMemoryStatus(available_gb=8.0)
        startup_manager = MemoryAwareStartup()
        decision = await startup_manager.determine_startup_mode()

        assert decision.mode == StartupMode.LOCAL_FULL
        assert not decision.use_cloud_ml
        assert not decision.gcp_vm_required


@pytest.mark.asyncio
async def test_determine_startup_mode_cloud_first():
    """Test CLOUD_FIRST startup mode when RAM below full local threshold."""
    from backend.core.memory_aware_startup import MemoryAwareStartup, StartupMode

    with patch.object(MemoryAwareStartup, 'get_memory_status') as mock_get_mem:
        mock_get_mem.return_value = MockMemoryStatus(available_gb=4.0)
        startup_manager = MemoryAwareStartup()
        decision = await startup_manager.determine_startup_mode()

        assert decision.mode == StartupMode.CLOUD_FIRST
        assert decision.use_cloud_ml
        assert decision.gcp_vm_required
        assert decision.skip_local_whisper
        assert decision.skip_local_speechbrain
        assert decision.skip_local_ecapa


@pytest.mark.asyncio
async def test_determine_startup_mode_cloud_only():
    """Test CLOUD_ONLY startup mode when RAM below cloud-only threshold."""
    from backend.core.memory_aware_startup import MemoryAwareStartup, StartupMode

    with patch.object(MemoryAwareStartup, 'get_memory_status') as mock_get_mem:
        mock_get_mem.return_value = MockMemoryStatus(available_gb=1.0)
        startup_manager = MemoryAwareStartup()
        decision = await startup_manager.determine_startup_mode()

        assert decision.mode == StartupMode.CLOUD_ONLY
        assert decision.use_cloud_ml
        assert decision.gcp_vm_required



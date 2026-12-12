# [Ouroboros] Modified by Ouroboros (op=op-01a16910-) at 2026-10-23 14:02 UTC
# Reason: `backend/core/advanced_ram_monitor.py` has no corresponding test module. CREATE `tests/test_advanced_ram_monitor.py` con

from __future__ import annotations
from unittest.mock import MagicMock, patch
import asyncio
import pytest
from datetime import datetime

# Import the module under test
from backend.core.advanced_ram_monitor import (
    RAMSnapshot,
    AdvancedRAMMonitor,
    get_ram_monitor,
)


def _make_vmem(percent: float, available_gb: float = 4.0, total_gb: float = 8.0) -> MagicMock:
    vm = MagicMock()
    vm.percent = percent
    vm.available = available_gb * (1024**3)
    vm.total = total_gb * (1024**3)
    vm.used = (total_gb - available_gb) * (1024**3)
    return vm


def _make_snapshot(
    usage_percent: float,
    page_outs: int = 0,
    is_swapping: bool = False,
    memory_pressure: str = "low",
) -> RAMSnapshot:
    return RAMSnapshot(
        timestamp=datetime.now(),
        total_gb=8.0,
        available_gb=8.0 - usage_percent * 8.0 / 100.0,
        used_gb=usage_percent * 8.0 / 100.0,
        usage_percent=usage_percent,
        memory_pressure=memory_pressure,
        page_outs=page_outs,
        is_swapping=is_swapping,
        can_accept_workload=True,
    )


@pytest.mark.asyncio
async def test_import_smoke_test():
    """Ensure the module can be imported without errors."""
    # This test just checks that we can import the module
    assert AdvancedRAMMonitor is not None
    assert RAMSnapshot is not None
    assert get_ram_monitor is not None




@pytest.mark.asyncio
async def test_get_current_pressure_percent_empty_history():
    """Test get_current_pressure_percent when no history exists."""
    config = {
        "hybrid": {
            "ram_awareness": {
                "monitoring_interval": 5,
                "decision_window": 30,
                "page_outs_threshold": 5000,
                "local_thresholds": {
                    "warning": 70,
                    "critical": 85,
                    "recovery": 60,
                    "optimization": 40,
                }
            }
        }
    }

    monitor = AdvancedRAMMonitor(config)
    pressure_percent = monitor.get_current_pressure_percent()
    assert pressure_percent == 0.0


@pytest.mark.asyncio
async def test_get_current_pressure_percent_with_history():
    """Test get_current_pressure_percent with history data."""
    config = {
        "hybrid": {
            "ram_awareness": {
                "monitoring_interval": 5,
                "decision_window": 30,
                "page_outs_threshold": 5000,
                "local_thresholds": {
                    "warning": 70,
                    "critical": 85,
                    "recovery": 60,
                    "optimization": 40,
                }
            }
        }
    }

    monitor = AdvancedRAMMonitor(config)

    # Add a snapshot to history
    snapshot = _make_snapshot(75.0)
    monitor.local_history.append(snapshot)

    pressure_percent = monitor.get_current_pressure_percent()
    assert pressure_percent == 75.0


@pytest.mark.asyncio
async def test_should_prefer_gcp_false_no_history():
    """Test should_prefer_gcp returns False when no history exists."""
    config = {
        "hybrid": {
            "ram_awareness": {
                "monitoring_interval": 5,
                "decision_window": 30,
                "page_outs_threshold": 5000,
                "local_thresholds": {
                    "warning": 70,
                    "critical": 85,
                    "recovery": 60,
                    "optimization": 40,
                }
            }
        }
    }

    monitor = AdvancedRAMMonitor(config)
    assert monitor.should_prefer_gcp() is False


@pytest.mark.asyncio
async def test_should_prefer_gcp_true_high_pressure():
    """Test should_prefer_gcp returns True when memory pressure is high."""
    config = {
        "hybrid": {
            "ram_awareness": {
                "monitoring_interval": 5,
                "decision_window": 30,
                "page_outs_threshold": 5000,
                "local_thresholds": {
                    "warning": 70,
                    "critical": 85,
                    "recovery": 60,
                    "optimization": 40,
                }
            }
        }
    }

    monitor = AdvancedRAMMonitor(config)

    # Add a snapshot with high pressure
    snapshot = _make_snapshot(80.0, memory_pressure="high")
    monitor.local_history.append(snapshot)

    assert monitor.should_prefer_gcp() is True


@pytest.mark.asyncio
async def test_should_force_gcp_false_no_history():
    """Test should_force_gcp returns False when no history exists."""
    config = {
        "hybrid": {
            "ram_awareness": {
                "monitoring_interval": 5,
                "decision_window": 30,
                "page_outs_threshold": 5000,
                "local_thresholds": {
                    "warning": 70,
                    "critical": 85,
                    "recovery": 60,
                    "optimization": 40,
                }
            }
        }
    }

    monitor = AdvancedRAMMonitor(config)
    assert monitor.should_force_gcp() is False


@pytest.mark.asyncio
async def test_should_force_gcp_true_critical_pressure():
    """Test should_force_gcp returns True when memory pressure is critical."""
    config = {
        "hybrid": {
            "ram_awareness": {
                "monitoring_interval": 5,
                "decision_window": 30,
                "page_outs_threshold": 5000,
                "local_thresholds": {
                    "warning": 70,
                    "critical": 85,
                    "recovery": 60,
                    "optimization": 40,
                }
            }
        }
    }

    monitor = AdvancedRAMMonitor(config)

    # Add a snapshot with critical pressure
    snapshot = _make_snapshot(90.0, memory_pressure="critical")
    monitor.local_history.append(snapshot)

    assert monitor.should_force_gcp() is True


@pytest.mark.asyncio
async def test_can_reclaim_to_local_false_no_history():
    """Test can_reclaim_to_local returns False when no history exists."""
    config = {
        "hybrid": {
            "ram_awareness": {
                "monitoring_interval": 5,
                "decision_window": 30,
                "page_outs_threshold": 5000,
                "local_thresholds": {
                    "warning": 70,
                    "critical": 85,
                    "recovery": 60,
                    "optimization": 40,
                }
            }
        }
    }

    monitor = AdvancedRAMMonitor(config)
    assert monitor.can_reclaim_to_local() is False


@pytest.mark.asyncio
async def test_can_reclaim_to_local_false_insufficient_history():
    """Test can_reclaim_to_local returns False when history has less than 3 entries."""
    config = {
        "hybrid": {
            "ram_awareness": {
                "monitoring_interval": 5,
                "decision_window": 30,
                "page_outs_threshold": 5000,
                "local_thresholds": {
                    "warning": 70,
                    "critical": 85,
                    "recovery": 60,
                    "optimization": 40,
                }
            }
        }
    }

    monitor = AdvancedRAMMonitor(config)

    # Add only 2 snapshots
    monitor.local_history.append(_make_snapshot(30.0))
    monitor.local_history.append(_make_snapshot(35.0))

    assert monitor.can_reclaim_to_local() is False


@pytest.mark.asyncio
async def test_can_reclaim_to_local_false_not_low_pressure():
    """Test can_reclaim_to_local returns False when recent snapshots are not low pressure."""
    config = {
        "hybrid": {
            "ram_awareness": {
                "monitoring_interval": 5,
                "decision_window": 30,
                "page_outs_threshold": 5000,
                "local_thresholds": {
                    "warning": 70,
                    "critical": 85,
                    "recovery": 60,
                    "optimization": 40,
                }
            }
        }
    }

    monitor = AdvancedRAMMonitor(config)

    # Add 3 snapshots with high usage
    monitor.local_history.append(_make_snapshot(70.0))
    monitor.local_history.append(_make_snapshot(75.0))
    monitor.local_history.append(_make_snapshot(80.0))

    assert monitor.can_reclaim_to_local() is False


@pytest.mark.asyncio
async def test_can_reclaim_to_local_true_all_low_pressure():
    """Test can_reclaim_to_local returns True when all recent snapshots show low pressure."""
    config = {
        "hybrid": {
            "ram_awareness": {
                "monitoring_interval": 5,
                "decision_window": 30,
                "page_outs_threshold": 5000,
                "local_thresholds": {
                    "warning": 70,
                    "critical": 85,
                    "recovery": 60,
                    "optimization": 40,
                }
            }
        }
    }

    monitor = AdvancedRAMMonitor(config)

    # Add 3 snapshots with low usage
    monitor.local_history.append(_make_snapshot(20.0))
    monitor.local_history.append(_make_snapshot(25.0))
    monitor.local_history.append(_make_snapshot(30.0))

    assert monitor.can_reclaim_to_local() is True


@pytest.mark.asyncio
async def test_estimate_available_capacity_false_no_history():
    """Test estimate_available_capacity returns False when no history exists."""
    config = {
        "hybrid": {
            "ram_awareness": {
                "monitoring_interval": 5,
                "decision_window": 30,
                "page_outs_threshold": 5000,
                "local_thresholds": {
                    "warning": 70,
                    "critical": 85,
                    "recovery": 60,
                    "optimization": 40,
                }
            }
        }
    }

    monitor = AdvancedRAMMonitor(config)
    assert monitor.estimate_available_capacity(1.0) is False


@pytest.mark.asyncio
async def test_estimate_available_capacity_true_sufficient_capacity():
    """Test estimate_available_capacity returns True when sufficient capacity exists."""
    config = {
        "hybrid": {
            "ram_awareness": {
                "monitoring_interval": 5,
                "decision_window": 30,
                "page_outs_threshold": 5000,
                "local_thresholds": {
                    "warning": 70,
                    "critical": 85,
                    "recovery": 60,
                    "optimization": 40,
                }
            }
        }
    }

    monitor = AdvancedRAMMonitor(config)

    # Add a snapshot with sufficient available memory
    snapshot = _make_snapshot(30.0)
    monitor.local_history.append(snapshot)

    assert monitor.estimate_available_capacity(1.0) is True


@pytest.mark.asyncio
async def test_get_routing_decision_context_empty_history():
    """Test get_routing_decision_context returns context when no history exists."""
    config = {
        "hybrid": {
            "ram_awareness": {
                "monitoring_interval": 5,
                "decision_window": 30,
                "page_outs_threshold": 5000,
                "local_thresholds": {
                    "warning": 70,
                    "critical": 85,
                    "recovery": 60,
                    "optimization": 40,
                }
            }
        }
    }

    monitor = AdvancedRAMMonitor(config)
    context = monitor.get_routing_decision_context()

    assert context["available"] is False
    assert "No RAM data available yet" in context["reason"]


@pytest.mark.asyncio
async def test_get_metrics_empty_history():
    """Test get_metrics returns empty dict when no history exists."""
    config = {
        "hybrid": {
            "ram_awareness": {
                "monitoring_interval": 5,
                "decision_window": 30,
                "page_outs_threshold": 5000,
                "local_thresholds": {
                    "warning": 70,
                    "critical": 85,
                    "recovery": 60,
                    "optimization": 40,
                }
            }
        }
    }

    monitor = AdvancedRAMMonitor(config)
    metrics = monitor.get_metrics()

    assert metrics == {}

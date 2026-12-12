# [Ouroboros] Modified by Ouroboros (op=op-01a169ad-) at 2026-10-23 16:54 UTC
# Reason: `backend/core/intelligent_gcp_optimizer.py` has no corresponding test module. CREATE `tests/test_intelligent_gcp_optimiz

from __future__ import annotations
import asyncio
import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from backend.core.intelligent_gcp_optimizer import (
    PressureScore,
    VMSession,
    CostBudget,
    IntelligentGCPOptimizer,
    get_gcp_optimizer,
    test_optimizer,
)


@dataclass
class _FakeMemorySnapshot:
    platform: str = "linux"
    total_gb: float = 8.0
    available_gb: float = 2.0
    used_gb: float = 6.0
    usage_percent: float = 75.0
    macos_pressure_level: Optional[str] = None
    macos_page_outs: Optional[int] = None
    macos_is_swapping: bool = False
    linux_psi_some_avg10: Optional[float] = None
    linux_psi_full_avg10: Optional[float] = None
    linux_reclaimable_gb: Optional[float] = None
    linux_actual_pressure_gb: Optional[float] = None
    pressure_level: str = "normal"
    gcp_shift_recommended: bool = False
    gcp_shift_urgent: bool = False
    reasoning: str = ""


def _make_mock_pressure_score(
    memory_pressure_score: float = 50.0,
    swap_activity_score: float = 0.0,
    trend_score: float = 50.0,
    workload_type: str = "unknown",
    time_of_day_factor: float = 0.5,
    historical_stability: float = 0.5,
    predicted_pressure_60s: float = 50.0,
    confidence: float = 0.5,
    composite_score: float = 50.0,
    gcp_recommended: bool = False,
    gcp_urgent: bool = False,
    reasoning: str = "test",
) -> PressureScore:
    return PressureScore(
        timestamp=datetime.now(),
        memory_pressure_score=memory_pressure_score,
        swap_activity_score=swap_activity_score,
        trend_score=trend_score,
        workload_type=workload_type,
        time_of_day_factor=time_of_day_factor,
        historical_stability=historical_stability,
        predicted_pressure_60s=predicted_pressure_60s,
        confidence=confidence,
        composite_score=composite_score,
        gcp_recommended=gcp_recommended,
        gcp_urgent=gcp_urgent,
        reasoning=reasoning,
    )


def _make_mock_vm_session(
    vm_id: str = "test-vm-123",
    created_at: datetime = None,
    trigger_reason: str = "test reason",
    initial_cost_estimate: float = 0.029,
) -> VMSession:
    if created_at is None:
        created_at = datetime.now()
    return VMSession(
        vm_id=vm_id,
        created_at=created_at,
        trigger_reason=trigger_reason,
        initial_cost_estimate=initial_cost_estimate,
    )


def _make_mock_cost_budget(
    date: str = "2024-01-01",
    budget_limit: float = 1.0,
    current_spend: float = 0.0,
) -> CostBudget:
    return CostBudget(
        date=date,
        budget_limit=budget_limit,
        current_spend=current_spend,
    )


class TestIntelligentGCPOptimizer:
    def test_import_smoke(self):
        """Test that the module can be imported without errors"""
        assert IntelligentGCPOptimizer is not None
        assert get_gcp_optimizer is not None
        assert test_optimizer is not None

    @pytest.mark.asyncio
    async def test_calculate_pressure_score_memory_pressure_score(self):
        """Test memory pressure score calculation with different platform types"""
        optimizer = IntelligentGCPOptimizer()
        
        # Test macOS critical pressure
        snapshot = _FakeMemorySnapshot(
            platform="darwin",
            macos_pressure_level="critical",
            available_gb=0.5,
        )
        result = await optimizer.calculate_pressure_score(snapshot)
        assert result.memory_pressure_score == 90.0
        
        # Test Linux PSI full pressure
        snapshot = _FakeMemorySnapshot(
            platform="linux",
            linux_psi_full_avg10=6.0,
        )
        result = await optimizer.calculate_pressure_score(snapshot)
        assert result.memory_pressure_score == 95.0
        
        # Test low available memory
        snapshot = _FakeMemorySnapshot(
            platform="linux",
            available_gb=0.8,
        )
        result = await optimizer.calculate_pressure_score(snapshot)
        assert result.memory_pressure_score == 85.0

    @pytest.mark.asyncio
    async def test_calculate_pressure_score_swap_activity_score(self):
        """Test swap activity score calculation"""
        optimizer = IntelligentGCPOptimizer()
        
        # Test macOS swapping
        snapshot = _FakeMemorySnapshot(
            platform="darwin",
            macos_is_swapping=True,
        )
        result = await optimizer.calculate_pressure_score(snapshot)
        assert result.swap_activity_score == 85.0
        
        # Test Linux low memory (should use fallback)
        snapshot = _FakeMemorySnapshot(
            platform="linux",
            available_gb=0.3,
        )
        result = await optimizer.calculate_pressure_score(snapshot)
        assert result.swap_activity_score == 80.0

    @pytest.mark.asyncio
    async def test_calculate_pressure_score_trend_score(self):
        """Test trend score calculation with enough history"""
        optimizer = IntelligentGCPOptimizer()
        
        # Add some pressure scores to history
        for i in range(5):
            score = _make_mock_pressure_score(
                memory_pressure_score=40.0 + i * 10,
                swap_activity_score=0.0,
                trend_score=50.0,
            )
            optimizer.pressure_history.append(score)
        
        # Calculate new score
        snapshot = _FakeMemorySnapshot()
        result = await optimizer.calculate_pressure_score(snapshot)
        assert result.trend_score == 90.0  # Rapidly increasing




    def test_get_cost_report(self):
        """Test cost report generation"""
        optimizer = IntelligentGCPOptimizer()
        
        # Test empty budget
        report = optimizer.get_cost_report()
        assert "current_spend" in report
        assert "budget_limit" in report
        assert "remaining_budget" in report
        assert "vm_creation_count" in report

    @pytest.mark.asyncio
    async def test_load_or_create_daily_budget(self):
        """Test daily budget loading and creation"""
        optimizer = IntelligentGCPOptimizer()
        
        # Should create a new budget for today if none exists
        budget = optimizer._load_or_create_daily_budget()
        assert budget.date == datetime.now().strftime("%Y-%m-%d")
        assert budget.budget_limit == 1.0

    def test_budget_properties(self):
        """Test budget property calculations"""
        budget = _make_mock_cost_budget(
            current_spend=0.5,
            budget_limit=1.0,
        )
        
        assert budget.remaining_budget == 0.5
        assert budget.budget_exhausted is False


    def test_pressure_score_to_dict(self):
        """Test PressureScore to_dict conversion"""
        score = _make_mock_pressure_score()
        data = score.to_dict()
        
        assert "timestamp" in data
        assert "memory_pressure_score" in data
        assert "swap_activity_score" in data
        assert "trend_score" in data
        assert "workload_type" in data
        assert "composite_score" in data
        assert "gcp_recommended" in data


    def test_cost_budget_post_init(self):
        """Test CostBudget __post_init__"""
        budget = CostBudget(
            date="2024-01-01",
            budget_limit=1.0,
        )
        
        assert budget.vm_sessions == []
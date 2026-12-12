#!/usr/bin/env python3
# [Ouroboros] Modified by Ouroboros (op=op-01a16877-) at 2026-10-23 11:16 UTC
# Reason: `backend/core/memory_quantizer.py` has no corresponding test module. CREATE `tests/test_memory_quantizer.py` containing 

"""
Test module for MemoryQuantizer.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from backend.core.memory_quantizer import (
    MemoryTier,
    MemoryPressure,
    OptimizationStrategy,
    MemoryMetrics,
    OptimizationResult,
    MemoryPattern,
    PredictiveMemoryPlanner,
    StrategyYieldLedger,
    MemoryPatternLearner,
    MemoryQuantizer,
)


class TestMemoryQuantizer:
    """Test MemoryQuantizer class."""











    def test_usage_to_tier(self):
        """Test _usage_to_tier with different usage percentages."""
        # Test default behavior
        tier = PredictiveMemoryPlanner._usage_to_tier(30.0)
        assert tier == MemoryTier.ABUNDANT
        
        tier = PredictiveMemoryPlanner._usage_to_tier(45.0)
        assert tier == MemoryTier.OPTIMAL
        
        tier = PredictiveMemoryPlanner._usage_to_tier(80.0)
        assert tier == MemoryTier.CONSTRAINED
        
        tier = PredictiveMemoryPlanner._usage_to_tier(90.0)
        assert tier == MemoryTier.CRITICAL
        
        tier = PredictiveMemoryPlanner._usage_to_tier(96.0)
        assert tier == MemoryTier.EMERGENCY

    def test_strategy_yield_ledger_init(self):
        """Test StrategyYieldLedger initialization."""
        ledger = StrategyYieldLedger(base_s=1.0)
        assert ledger is not None

    def test_strategy_yield_ledger_allows(self):
        """Test StrategyYieldLedger allows method."""
        ledger = StrategyYieldLedger(base_s=1.0)
        
        # Test that a strategy is allowed when not recorded
        result = ledger.allows(OptimizationStrategy.CACHE_PRUNING, 1)
        assert result is True
        
        # Test that a strategy is allowed after effective run
        ledger.record(
            OptimizationStrategy.CACHE_PRUNING,
            freed_process_mb=100.0,
            freed_system_mb=200.0,
            cost_s=0.1,
            jitter=(10.0, 5.0),
            severity=1
        )
        result = ledger.allows(OptimizationStrategy.CACHE_PRUNING, 2)
        assert result is True

    def test_strategy_yield_ledger_record(self):
        """Test StrategyYieldLedger record method."""
        ledger = StrategyYieldLedger(base_s=1.0)
        
        # Test effective run
        result = ledger.record(
            OptimizationStrategy.CACHE_PRUNING,
            freed_process_mb=100.0,
            freed_system_mb=200.0,
            cost_s=0.1,
            jitter=(10.0, 5.0),
            severity=1
        )
        assert result is True
        
        # Test ineffective run
        result = ledger.record(
            OptimizationStrategy.CACHE_PRUNING,
            freed_process_mb=1.0,
            freed_system_mb=2.0,
            cost_s=0.1,
            jitter=(10.0, 5.0),
            severity=1
        )
        assert result is False

    def test_strategy_yield_ledger_snapshot(self):
        """Test StrategyYieldLedger snapshot method."""
        ledger = StrategyYieldLedger(base_s=1.0)
        
        # Test initial snapshot (empty)
        snapshot = ledger.snapshot()
        assert isinstance(snapshot, dict)


    def test_memory_pattern(self):
        """Test MemoryPattern dataclass."""
        pattern = MemoryPattern(
            pattern_id="test-id",
            component="test-component",
            average_memory_mb=100.0,
            peak_memory_mb=200.0,
            memory_growth_rate=10.0,
            usage_count=5,
            last_seen=1000.0,
            confidence=0.9
        )
        
        assert pattern.pattern_id == "test-id"
        assert pattern.component == "test-component"
        assert pattern.average_memory_mb == 100.0
        assert pattern.peak_memory_mb == 200.0
        assert pattern.memory_growth_rate == 10.0
        assert pattern.usage_count == 5
        assert pattern.last_seen == 1000.0
        assert pattern.confidence == 0.9

    def test_optimization_result(self):
        """Test OptimizationResult dataclass."""
        result = OptimizationResult(
            success=True,
            tier_before=MemoryTier.OPTIMAL,
            tier_after=MemoryTier.ELEVATED,
            memory_freed_mb=100.0,
            strategies_applied=["cache_pruning"],
            duration_ms=50.0,
            timestamp=1000.0
        )
        
        assert result.success is True
        assert result.tier_before == MemoryTier.OPTIMAL
        assert result.tier_after == MemoryTier.ELEVATED
        assert result.memory_freed_mb == 100.0
        assert result.strategies_applied == ["cache_pruning"]
        assert result.duration_ms == 50.0
        assert result.timestamp == 1000.0

    def test_memory_metrics(self):
        """Test MemoryMetrics dataclass."""
        metrics = MemoryMetrics(
            timestamp=1000.0,
            process_memory_gb=2.0,
            system_memory_gb=8.0,
            system_memory_percent=25.0,
            system_memory_available_gb=6.0,
            tier=MemoryTier.OPTIMAL,
            pressure=MemoryPressure.NORMAL
        )
        
        assert metrics.timestamp == 1000.0
        assert metrics.process_memory_gb == 2.0
        assert metrics.system_memory_gb == 8.0
        assert metrics.system_memory_percent == 25.0
        assert metrics.system_memory_available_gb == 6.0
        assert metrics.tier == MemoryTier.OPTIMAL
        assert metrics.pressure == MemoryPressure.NORMAL

    def test_predictive_memory_planner(self):
        """Test PredictiveMemoryPlanner initialization and basic methods."""
        planner = PredictiveMemoryPlanner(history_size=100)
        assert planner is not None
        assert planner.history_size == 100

    def test_predictive_memory_planner_add_metrics(self):
        """Test PredictiveMemoryPlanner add_metrics method."""
        planner = PredictiveMemoryPlanner()
        
        # Create a mock metrics object
        metrics = MemoryMetrics(
            timestamp=1000.0,
            process_memory_gb=2.0,
            system_memory_gb=8.0,
            system_memory_percent=25.0,
            system_memory_available_gb=6.0,
            tier=MemoryTier.OPTIMAL,
            pressure=MemoryPressure.NORMAL
        )
        
        planner.add_metrics(metrics)
        assert len(planner.metrics_history) == 1

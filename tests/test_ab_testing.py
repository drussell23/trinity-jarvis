# [Ouroboros] Modified by Ouroboros (op=op-01a127a2-) at 2026-10-10 21:06 UTC
# Reason: `backend/voice_unlock/testing/ab_testing.py` has no corresponding test module. CREATE `tests/test_ab_testing.py` contain

import asyncio
from unittest.mock import patch, MagicMock
import pytest
from backend.voice_unlock.testing.ab_testing import (
    ExperimentStatus,
    ExperimentVariant,
    MetricType,
    WinnerDecision,
    ExperimentConfig,
    VariantMetrics,
    ExperimentResult,
    ABTest,
    StatisticalAnalyzer,
    ABTestingManager,
    get_ab_testing_manager,
    start_ab_test,
)


def test_import_smoke():
    """Test that all public classes and functions can be imported."""
    # This test ensures no import errors in the module
    assert ExperimentStatus
    assert ExperimentVariant
    assert MetricType
    assert WinnerDecision
    assert ExperimentConfig
    assert VariantMetrics
    assert ExperimentResult
    assert ABTest
    assert StatisticalAnalyzer
    assert ABTestingManager
    assert get_ab_testing_manager
    assert start_ab_test


class TestVariantMetrics:
    def test_accuracy_zero_division(self):
        """Test accuracy calculation with zero samples."""
        metrics = VariantMetrics(variant=ExperimentVariant.CONTROL)
        assert metrics.accuracy == 0.0

    def test_precision_zero_division(self):
        """Test precision calculation with zero samples."""
        metrics = VariantMetrics(variant=ExperimentVariant.CONTROL)
        assert metrics.precision == 0.0

    def test_recall_zero_division(self):
        """Test recall calculation with zero samples."""
        metrics = VariantMetrics(variant=ExperimentVariant.CONTROL)
        assert metrics.recall == 0.0

    def test_f1_score_zero_division(self):
        """Test F1 score calculation with zero samples."""
        metrics = VariantMetrics(variant=ExperimentVariant.CONTROL)
        assert metrics.f1_score == 0.0

    def test_avg_latency_zero_samples(self):
        """Test average latency with zero samples."""
        metrics = VariantMetrics(variant=ExperimentVariant.CONTROL)
        assert metrics.avg_latency_ms == 0.0

    def test_avg_confidence_zero_samples(self):
        """Test average confidence with zero samples."""
        metrics = VariantMetrics(variant=ExperimentVariant.CONTROL)
        assert metrics.avg_confidence == 0.0

    def test_false_positive_rate_zero_division(self):
        """Test false positive rate calculation with zero samples."""
        metrics = VariantMetrics(variant=ExperimentVariant.CONTROL)
        assert metrics.false_positive_rate == 0.0

    def test_false_negative_rate_zero_division(self):
        """Test false negative rate calculation with zero samples."""
        metrics = VariantMetrics(variant=ExperimentVariant.CONTROL)
        assert metrics.false_negative_rate == 0.0

    def test_get_metric(self):
        """Test getting a specific metric by type."""
        metrics = VariantMetrics(
            variant=ExperimentVariant.CONTROL,
            true_positives=50,
            true_negatives=40,
            false_positives=10,
            false_negatives=0,
        )
        assert metrics.get_metric(MetricType.ACCURACY) == 0.9

    def test_to_dict(self):
        """Test conversion to dictionary."""
        metrics = VariantMetrics(
            variant=ExperimentVariant.CONTROL,
            true_positives=50,
            true_negatives=40,
            false_positives=10,
            false_negatives=0,
        )
        result = metrics.to_dict()
        assert result["variant"] == "control"
        assert result["accuracy"] == 0.9


class TestStatisticalAnalyzer:
    def test_calculate_z_score_zero_samples(self):
        """Test z-score calculation with zero samples."""
        z = StatisticalAnalyzer.calculate_z_score(0, 0, 0, 0)
        assert z == 0.0

    def test_calculate_p_value(self):
        """Test p-value calculation from z-score."""
        p = StatisticalAnalyzer.calculate_p_value(1.96)
        # Should be approximately 0.05 (two-tailed test)
        assert abs(p - 0.05) < 0.01

    def test_analyze_experiment_insufficient_data(self):
        """Test analysis with insufficient data."""
        config = ExperimentConfig(
            test_id="test_001",
            name="Test Experiment",
            control_version="v1.0",
            treatment_version="v1.1",
            min_samples=100,
        )
        test = ABTest(config=config)
        result = StatisticalAnalyzer.analyze_experiment(test)
        assert result.winner == WinnerDecision.INSUFFICIENT_DATA

    def test_analyze_experiment_no_significant_difference(self):
        """Test analysis with no significant difference."""
        config = ExperimentConfig(
            test_id="test_001",
            name="Test Experiment",
            control_version="v1.0",
            treatment_version="v1.1",
            min_samples=10,
            significance_level=0.05,
        )
        test = ABTest(config=config)
        # Set up metrics with equal accuracy
        test.control_metrics.true_positives = 50
        test.control_metrics.true_negatives = 50
        test.control_metrics.false_positives = 0
        test.control_metrics.false_negatives = 0
        test.treatment_metrics.true_positives = 49
        test.treatment_metrics.true_negatives = 51
        test.treatment_metrics.false_positives = 0
        test.treatment_metrics.false_negatives = 0
        test.control_metrics.samples = 100
        test.treatment_metrics.samples = 100
        result = StatisticalAnalyzer.analyze_experiment(test)
        assert result.winner == WinnerDecision.NO_SIGNIFICANT_DIFFERENCE


class TestABTestingManager:
    @pytest.mark.asyncio
    async def test_get_ab_testing_manager_singleton(self):
        """Test that get_ab_testing_manager returns a singleton."""
        manager1 = await get_ab_testing_manager()
        manager2 = await get_ab_testing_manager()
        assert manager1 is manager2

    @pytest.mark.asyncio
    async def test_start_test_and_get_variant(self):
        """Test starting a test and getting variants."""
        manager = await get_ab_testing_manager()
        # Mock the data directory to avoid file I/O
        with patch.object(manager, '_load_experiments'):
            with patch.object(manager, '_save_experiments'):
                await manager.start_test(
                    test_id="test_001",
                    control_version="v1.0",
                    treatment_version="v1.1",
                    traffic_split=0.5,
                )
                variant = await manager.get_variant("test_001", "user_001")
                assert variant in [ExperimentVariant.CONTROL, ExperimentVariant.TREATMENT]


    @pytest.mark.asyncio
    async def test_complete_test(self):
        """Test completing a test."""
        manager = await get_ab_testing_manager()
        # Mock the data directory to avoid file I/O
        with patch.object(manager, '_load_experiments'):
            with patch.object(manager, '_save_experiments'):
                await manager.start_test(
                    test_id="test_001",
                    control_version="v1.0",
                    treatment_version="v1.1",
                )
                # Complete the test
                await manager.complete_test("test_001")
                test = manager.get_test("test_001")
                assert test.status == ExperimentStatus.COMPLETED


class TestABTest:

    def test_total_samples(self):
        """Test total samples calculation."""
        config = ExperimentConfig(
            test_id="test_001",
            name="Test Experiment",
            control_version="v1.0",
            treatment_version="v1.1",
        )
        test = ABTest(config=config)
        test.control_metrics.samples = 50
        test.treatment_metrics.samples = 30
        assert test.total_samples == 80

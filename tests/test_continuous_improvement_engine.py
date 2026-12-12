# [Ouroboros] Modified by Ouroboros (op=op-01a135b0-) at 2026-10-13 14:40 UTC
# Reason: [auto] uncovered_module: test_continuous_improvement_engine.py  `backend/intelligence/continuous_improvement_engine.py` 

import asyncio
import sys
from pathlib import Path
from unittest.mock import patch, MagicMock
sys.path.insert(0, str(Path(__file__).parent.parent))

from backend.intelligence.continuous_improvement_engine import (
    MetricType,
    ExperimentStatus,
    HypothesisType,
    ImprovementPriority,
    MetricDataPoint,
    MetricSeries,
    Hypothesis,
    ExperimentVariant,
    Experiment,
    ImprovementResult,
    MetricsCollector,
    HypothesisGenerator,
    ExperimentRunner,
    ParameterOptimizer,
    ImprovementTracker,
    ContinuousImprovementEngine,
    get_improvement_engine,
)

async def run_all_tests():
    """Run all tests"""
    print("\n" + "="*80)
    print(" Continuous Improvement Engine - Comprehensive Test Suite")
    print("="*80)

    tests = [
        ("Import Smoke Test", test_import_smoke),
        ("Metric Series Functions", test_metric_series_functions),
        ("Hypothesis Class Functions", test_hypothesis_functions),
        ("Experiment Variant Functions", test_experiment_variant_functions),
        ("Experiment Class Functions", test_experiment_functions),
        ("Metrics Collector Core Functions", test_metrics_collector_core),
        ("Hypothesis Generator Functions", test_hypothesis_generator_functions),
        ("Experiment Runner Functions", test_experiment_runner_functions),
        ("Parameter Optimizer Functions", test_parameter_optimizer_functions),
        ("Improvement Tracker Functions", test_improvement_tracker_functions),
        ("Continuous Improvement Engine Core", test_continuous_improvement_engine_core),
        ("Edge Cases and Error Handling", test_edge_cases),
    ]

    results = []
    for name, test_func in tests:
        try:
            result = await test_func()
            results.append((name, result))
        except Exception as e:
            print(f"\n❌ Test '{name}' FAILED with exception: {e}")
            import traceback
            traceback.print_exc()
            results.append((name, False))

    # Summary
    print("\n" + "="*80)
    print(" TEST SUMMARY")
    print("="*80 + "\n")

    passed = sum(1 for _, result in results if result)
    total = len(results)

    for name, result in results:
        status = "✅ PASSED" if result else "❌ FAILED"
        print(f"{status}: {name}")

    print(f"\nTotal: {passed}/{total} tests passed")

    if passed == total:
        print("\n🎉 ALL TESTS PASSED!\n")
    else:
        print(f"\n⚠️  {total - passed} test(s) failed\n")

    return passed == total


async def test_import_smoke():
    """Test that all imports work correctly"""
    print("\n" + "="*80)
    print(" TEST 1: Import Smoke Test")
    print("="*80 + "\n")

    try:
        # These should not raise ImportError
        assert MetricType is not None
        assert ExperimentStatus is not None
        assert HypothesisType is not None
        assert ImprovementPriority is not None
        assert MetricDataPoint is not None
        assert MetricSeries is not None
        assert Hypothesis is not None
        assert ExperimentVariant is not None
        assert Experiment is not None
        assert ImprovementResult is not None
        assert MetricsCollector is not None
        assert HypothesisGenerator is not None
        assert ExperimentRunner is not None
        assert ParameterOptimizer is not None
        assert ImprovementTracker is not None
        assert ContinuousImprovementEngine is not None
        assert get_improvement_engine is not None
        
        print("✅ All imports successful")
        return True
    except Exception as e:
        print(f"❌ Import smoke test failed: {e}")
        return False


async def test_metric_series_functions():
    """Test MetricSeries functions"""
    print("\n" + "="*80)
    print(" TEST 2: Metric Series Functions")
    print("="*80 + "\n")

    try:
        # Test initialization
        series = MetricSeries(MetricType.ACCURACY, "test_domain")
        assert series is not None
        assert series.metric_type == MetricType.ACCURACY
        assert series.domain == "test_domain"
        
        # Test add function
        series.add(1.0)
        series.add(2.0)
        series.add(3.0)
        
        # Test get_recent
        recent = series.get_recent(2)
        assert len(recent) == 2
        assert recent[0].value == 2.0
        assert recent[1].value == 3.0
        
        # Test mean
        mean_val = series.mean()
        assert mean_val == 2.0
        
        # Test std
        std_val = series.std()
        assert std_val == 1.0
        
        # Test trend
        trend_val = series.trend()
        assert trend_val == 1.0  # Linear trend: 1, 2, 3 -> slope = 1
        
        print("✅ MetricSeries tests passed")
        return True
    except Exception as e:
        print(f"❌ MetricSeries test failed: {e}")
        return False


async def test_hypothesis_functions():
    """Test Hypothesis class functions"""
    print("\n" + "="*80)
    print(" TEST 3: Hypothesis Class Functions")
    print("="*80 + "\n")

    try:
        # Test initialization
        hypothesis = Hypothesis(
            hypothesis_type=HypothesisType.PARAMETER_TUNE,
            description="Test hypothesis",
            target_metric=MetricType.ACCURACY,
            expected_improvement=0.1,
            priority=ImprovementPriority.HIGH
        )
        
        assert hypothesis is not None
        assert hypothesis.hypothesis_type == HypothesisType.PARAMETER_TUNE
        assert hypothesis.description == "Test hypothesis"
        assert hypothesis.target_metric == MetricType.ACCURACY
        assert hypothesis.expected_improvement == 0.1
        assert hypothesis.priority == ImprovementPriority.HIGH
        
        # Test to_dict
        dict_repr = hypothesis.to_dict()
        assert "hypothesis_id" in dict_repr
        assert dict_repr["type"] == "parameter_tune"
        assert dict_repr["description"] == "Test hypothesis"
        
        print("✅ Hypothesis tests passed")
        return True
    except Exception as e:
        print(f"❌ Hypothesis test failed: {e}")
        return False


async def test_experiment_variant_functions():
    """Test ExperimentVariant class functions"""
    print("\n" + "="*80)
    print(" TEST 4: Experiment Variant Functions")
    print("="*80 + "\n")

    try:
        # Test initialization
        variant = ExperimentVariant(
            name="test_variant",
            parameters={"param1": 1.0}
        )
        
        assert variant is not None
        assert variant.name == "test_variant"
        assert variant.parameters["param1"] == 1.0
        
        # Test mean, std, success_rate with empty data
        assert variant.mean() == 0.0
        assert variant.std() == 0.0
        assert variant.success_rate() == 0.0
        
        # Test with some data
        variant.metric_values = [1.0, 2.0, 3.0]
        variant.success_count = 2
        variant.failure_count = 1
        
        assert variant.mean() == 2.0
        assert variant.std() == 1.0
        assert variant.success_rate() == 2.0 / 3.0
        
        print("✅ ExperimentVariant tests passed")
        return True
    except Exception as e:
        print(f"❌ ExperimentVariant test failed: {e}")
        return False


async def test_experiment_functions():
    """Test Experiment class functions"""
    print("\n" + "="*80)
    print(" TEST 5: Experiment Class Functions")
    print("="*80 + "\n")

    try:
        # Test initialization
        experiment = Experiment(
            description="Test experiment",
            target_metric=MetricType.ACCURACY,
            min_samples=10
        )
        
        assert experiment is not None
        assert experiment.description == "Test experiment"
        assert experiment.target_metric == MetricType.ACCURACY
        assert experiment.min_samples == 10
        
        # Test is_ready_for_analysis with insufficient samples
        assert not experiment.is_ready_for_analysis()
        
        # Test duration_hours with no start time
        assert experiment.duration_hours() == 0.0
        
        # Test to_dict
        dict_repr = experiment.to_dict()
        assert "experiment_id" in dict_repr
        assert dict_repr["description"] == "Test experiment"
        
        print("✅ Experiment tests passed")
        return True
    except Exception as e:
        print(f"❌ Experiment test failed: {e}")
        return False


async def test_metrics_collector_core():
    """Test MetricsCollector core functionality"""
    print("\n" + "="*80)
    print(" TEST 6: Metrics Collector Core Functions")
    print("="*80 + "\n")

    try:
        # Test initialization
        collector = MetricsCollector()
        assert collector is not None
        
        # Test _get_key function
        key = collector._get_key(MetricType.ACCURACY, "test_domain")
        assert key == "test_domain:accuracy"
        
        # Test record and get_series
        await collector.record(MetricType.ACCURACY, 1.0, "test_domain")
        series = await collector.get_series(MetricType.ACCURACY, "test_domain")
        assert series is not None
        
        # Test get_current_value
        current_val = await collector.get_current_value(MetricType.ACCURACY, "test_domain")
        assert current_val == 1.0
        
        print("✅ MetricsCollector tests passed")
        return True
    except Exception as e:
        print(f"❌ MetricsCollector test failed: {e}")
        return False


async def test_hypothesis_generator_functions():
    """Test HypothesisGenerator functions"""
    print("\n" + "="*80)
    print(" TEST 7: Hypothesis Generator Functions")
    print("="*80 + "\n")

    try:
        # Test initialization
        collector = MetricsCollector()
        generator = HypothesisGenerator(collector)
        assert generator is not None
        
        # Test generate_hypotheses (should return empty list for now)
        hypotheses = await generator.generate_hypotheses()
        assert isinstance(hypotheses, list)
        
        print("✅ HypothesisGenerator tests passed")
        return True
    except Exception as e:
        print(f"❌ HypothesisGenerator test failed: {e}")
        return False


async def test_experiment_runner_functions():
    """Test ExperimentRunner functions"""
    print("\n" + "="*80)
    print(" TEST 8: Experiment Runner Functions")
    print("="*80 + "\n")

    try:
        # Test initialization
        collector = MetricsCollector()
        runner = ExperimentRunner(collector)
        assert runner is not None
        
        # Test create_experiment (should return an experiment object)
        hypothesis = Hypothesis(
            description="Test hypothesis",
            target_metric=MetricType.ACCURACY
        )
        
        # Mock the experiment creation process
        with patch.object(runner, '_active_experiments', {}):
            experiment = await runner.create_experiment(hypothesis, {}, {})
            assert experiment is not None
            
        print("✅ ExperimentRunner tests passed")
        return True
    except Exception as e:
        print(f"❌ ExperimentRunner test failed: {e}")
        return False


async def test_parameter_optimizer_functions():
    """Test ParameterOptimizer functions"""
    print("\n" + "="*80)
    print(" TEST 9: Parameter Optimizer Functions")
    print("="*80 + "\n")

    try:
        # Test initialization
        collector = MetricsCollector()
        optimizer = ParameterOptimizer(collector)
        assert optimizer is not None
        
        # Test register_parameter and suggest_change (should work without errors)
        optimizer.register_parameter("test_param", 1.0, 0.0, 2.0)
        
        print("✅ ParameterOptimizer tests passed")
        return True
    except Exception as e:
        print(f"❌ ParameterOptimizer test failed: {e}")
        return False


async def test_improvement_tracker_functions():
    """Test ImprovementTracker functions"""
    print("\n" + "="*80)
    print(" TEST 10: Improvement Tracker Functions")
    print("="*80 + "\n")

    try:
        # Test initialization
        tracker = ImprovementTracker()
        assert tracker is not None
        
        # Test get_velocity (should work without errors)
        velocity = tracker.get_velocity()
        assert isinstance(velocity, float)
        
        print("✅ ImprovementTracker tests passed")
        return True
    except Exception as e:
        print(f"❌ ImprovementTracker test failed: {e}")
        return False


async def test_continuous_improvement_engine_core():
    """Test ContinuousImprovementEngine core functionality"""
    print("\n" + "="*80)
    print(" TEST 11: Continuous Improvement Engine Core")
    print("="*80 + "\n")

    try:
        # Test initialization
        engine = ContinuousImprovementEngine()
        assert engine is not None
        
        # Test basic methods exist
        assert hasattr(engine, 'start')
        assert hasattr(engine, 'stop')
        assert hasattr(engine, 'record_metric')
        assert hasattr(engine, 'get_improvement_velocity')
        assert hasattr(engine, 'generate_hypotheses')
        
        print("✅ ContinuousImprovementEngine tests passed")
        return True
    except Exception as e:
        print(f"❌ ContinuousImprovementEngine test failed: {e}")
        return False


async def test_edge_cases():
    """Test edge cases and error handling"""
    print("\n" + "="*80)
    print(" TEST 12: Edge Cases and Error Handling")
    print("="*80 + "\n")

    try:
        # Test empty data points
        series = MetricSeries(MetricType.ACCURACY, "test_domain")
        assert series.mean() == 0.0
        assert series.std() == 0.0
        assert series.trend() == 0.0
        
        # Test with insufficient data for std
        series.add(1.0)
        assert series.std() == 0.0
        
        # Test with insufficient data for trend
        series.add(2.0)
        assert series.trend() == 1.0  # Simple case: 1, 2 -> slope = 1
        
        print("✅ Edge cases tests passed")
        return True
    except Exception as e:
        print(f"❌ Edge cases test failed: {e}")
        return False


if __name__ == "__main__":
    success = asyncio.run(run_all_tests())
    sys.exit(0 if success else 1)
# [Ouroboros] Modified by Ouroboros (op=op-01a16c6e-) at 2026-10-24 05:43 UTC
# Reason: `backend/core/resilience/predictive_provisioning.py` has no corresponding test module. CREATE `tests/test_predictive_pro

import asyncio
import sys
from pathlib import Path
from unittest.mock import patch, MagicMock, AsyncMock
from datetime import datetime
from collections import deque

sys.path.insert(0, str(Path(__file__).parent.parent))

from backend.core.resilience.predictive_provisioning import (
    ScalingAction,
    MetricType,
    MetricPoint,
    Forecast,
    ScalingRecommendation,
    SeasonalPattern,
    HoltWintersForecaster,
    AnomalyDetector,
    PatternDetector,
    PredictiveProvisioner,
    get_predictive_provisioner,
    shutdown_predictive_provisioner,
)

async def run_all_tests():
    """Run all tests"""
    print("\n" + "="*80)
    print(" Predictive Provisioning - Comprehensive Test Suite")
    print("="*80 + "\n")

    tests = [
        ("Import Smoke Test", test_import_smoke),
        ("HoltWintersForecaster Core Functions", test_holt_winters_forecaster_core),
        ("AnomalyDetector Core Functions", test_anomaly_detector_core),
        ("PatternDetector Core Functions", test_pattern_detector_core),
        ("PredictiveProvisioner Core Functions", test_predictive_provisioner_core),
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
        assert ScalingAction is not None
        assert MetricType is not None
        assert MetricPoint is not None
        assert Forecast is not None
        assert ScalingRecommendation is not None
        assert SeasonalPattern is not None
        assert HoltWintersForecaster is not None
        assert AnomalyDetector is not None
        assert PatternDetector is not None
        assert PredictiveProvisioner is not None
        assert get_predictive_provisioner is not None
        assert shutdown_predictive_provisioner is not None
        
        print("✅ All imports successful")
        return True
    except Exception as e:
        print(f"❌ Import smoke test failed: {e}")
        return False


async def test_holt_winters_forecaster_core():
    """Test HoltWintersForecaster core functionality"""
    print("\n" + "="*80)
    print(" TEST 2: HoltWintersForecaster Core Functions")
    print("="*80 + "\n")

    try:
        forecaster = HoltWintersForecaster()
        assert forecaster is not None
        
        # Test update and initialization
        for i in range(100):
            forecaster.update(float(i))
        
        # Test forecast
        forecasts = forecaster.forecast(5)
        assert len(forecasts) == 5
        
        # Test trend direction
        trend, strength = forecaster.get_trend_direction()
        assert trend in ["increasing", "decreasing", "stable"]
        
        print("✅ HoltWintersForecaster core functions work")
        return True
    except Exception as e:
        print(f"❌ HoltWintersForecaster test failed: {e}")
        return False


async def test_anomaly_detector_core():
    """Test AnomalyDetector core functionality"""
    print("\n" + "="*80)
    print(" TEST 3: AnomalyDetector Core Functions")
    print("="*80 + "\n")

    try:
        detector = AnomalyDetector()
        assert detector is not None
        
        # Add some normal data
        for i in range(60):
            detector.update(float(i))
        
        # Test anomaly detection
        is_anomaly = detector.is_anomaly(100.0)
        assert isinstance(is_anomaly, bool)
        
        # Test z-score calculation
        zscore = detector.get_zscore(50.0)
        assert isinstance(zscore, float)
        
        print("✅ AnomalyDetector core functions work")
        return True
    except Exception as e:
        print(f"❌ AnomalyDetector test failed: {e}")
        return False


async def test_pattern_detector_core():
    """Test PatternDetector core functionality"""
    print("\n" + "="*80)
    print(" TEST 4: PatternDetector Core Functions")
    print("="*80 + "\n")

    try:
        detector = PatternDetector()
        assert detector is not None
        
        # Add some data
        for i in range(200):
            detector.update(float(i))
        
        # Test pattern detection
        patterns = detector.detect_patterns()
        assert isinstance(patterns, list)
        
        print("✅ PatternDetector core functions work")
        return True
    except Exception as e:
        print(f"❌ PatternDetector test failed: {e}")
        return False


async def test_predictive_provisioner_core():
    """Test PredictiveProvisioner core functionality"""
    print("\n" + "="*80)
    print(" TEST 5: PredictiveProvisioner Core Functions")
    print("="*80 + "\n")

    try:
        # Test initialization
        provisioner = PredictiveProvisioner()
        assert provisioner is not None
        
        # Test basic methods
        await provisioner.record_metric("cpu_usage", 75.0)
        await provisioner.record_metric("memory_usage", 82.0)
        
        # Test forecast (this requires more data)
        await provisioner.record_metric("request_rate", 1000)
        
        # Test recommendation
        recommendation = await provisioner.get_recommendation()
        assert recommendation is not None
        
        print("✅ PredictiveProvisioner core functions work")
        return True
    except Exception as e:
        print(f"❌ PredictiveProvisioner test failed: {e}")
        return False


async def test_edge_cases():
    """Test edge cases and error handling"""
    print("\n" + "="*80)
    print(" TEST 6: Edge Cases and Error Handling")
    print("="*80 + "\n")

    try:
        # Test forecaster with insufficient data
        forecaster = HoltWintersForecaster()
        forecasts = forecaster.forecast(1)
        assert isinstance(forecasts, list)
        
        # Test anomaly detector with insufficient data
        detector = AnomalyDetector()
        is_anomaly = detector.is_anomaly(50.0)
        assert isinstance(is_anomaly, bool)
        
        # Test pattern detector with insufficient data
        pattern_detector = PatternDetector()
        patterns = pattern_detector.detect_patterns()
        assert isinstance(patterns, list)
        
        print("✅ Edge cases handled correctly")
        return True
    except Exception as e:
        print(f"❌ Edge case test failed: {e}")
        return False


if __name__ == "__main__":
    success = asyncio.run(run_all_tests())
    sys.exit(0 if success else 1)
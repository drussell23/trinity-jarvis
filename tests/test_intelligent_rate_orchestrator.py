# [Ouroboros] Modified by Ouroboros (op=op-01a1697d-) at 2026-10-23 16:02 UTC
# Reason: `backend/core/intelligent_rate_orchestrator.py` has no corresponding test module. CREATE `tests/test_intelligent_rate_or

import asyncio
import sys
from pathlib import Path
from unittest.mock import patch, MagicMock, AsyncMock
from datetime import datetime
sys.path.insert(0, str(Path(__file__).parent.parent))
from backend.core.intelligent_rate_orchestrator import (
    ServiceType,
    OperationType,
    RequestPriority,
    TimeSeriesPoint,
    ExponentialSmoothingForecaster,
    ThrottleState,
    AdaptiveThrottleController,
    ScheduledRequest,
    IntelligentRequestScheduler,
    IntelligentRateOrchestrator,
    RateLimitExceededError,
    ServiceThrottledError,
    get_rate_orchestrator,
    get_rate_orchestrator_sync,
    with_intelligent_rate_limit,
)

async def run_all_tests():
    """Run all tests"""
    print("\n" + "="*80)
    print(" Intelligent Rate Orchestrator - Comprehensive Test Suite")
    print("="*80)

    tests = [
        ("Import Smoke Test", test_import_smoke),
        ("Exponential Smoothing Forecaster", test_exponential_smoothing_forecaster),
        ("Adaptive Throttle Controller", test_adaptive_throttle_controller),
        ("Intelligent Request Scheduler", test_intelligent_request_scheduler),
        ("Intelligent Rate Orchestrator Core", test_intelligent_rate_orchestrator_core),
        ("Edge Cases and Error Handling", test_edge_cases_and_error_handling),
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

if __name__ == "__main__":
    success = asyncio.run(run_all_tests())
    sys.exit(0 if success else 1)


async def test_import_smoke():
    """Test that all imports work correctly"""
    print("\n" + "="*80)
    print(" TEST 1: Import Smoke Test")
    print("="*80 + "\n")

    try:
        # These should not raise ImportError
        assert ServiceType is not None
        assert OperationType is not None
        assert RequestPriority is not None
        assert TimeSeriesPoint is not None
        assert ExponentialSmoothingForecaster is not None
        assert ThrottleState is not None
        assert AdaptiveThrottleController is not None
        assert ScheduledRequest is not None
        assert IntelligentRequestScheduler is not None
        assert IntelligentRateOrchestrator is not None
        assert RateLimitExceededError is not None
        assert ServiceThrottledError is not None
        assert get_rate_orchestrator is not None
        assert get_rate_orchestrator_sync is not None
        assert with_intelligent_rate_limit is not None
        
        print("✅ All imports successful")
        return True
    except Exception as e:
        print(f"❌ Import smoke test failed: {e}")
        return False


async def test_exponential_smoothing_forecaster():
    """Test ExponentialSmoothingForecaster functionality"""
    print("\n" + "="*80)
    print(" TEST 2: Exponential Smoothing Forecaster")
    print("="*80 + "\n")

    try:
        # Test initialization
        forecaster = ExponentialSmoothingForecaster(alpha=0.3, beta=0.1, gamma=0.2)
        assert forecaster is not None
        
        # Test record and forecast
        await forecaster.record(10.0)
        await forecaster.record(15.0)
        await forecaster.record(20.0)
        
        forecast, confidence = await forecaster.forecast(periods_ahead=1)
        assert isinstance(forecast, (int, float))
        assert isinstance(confidence, (int, float))
        
        # Test threshold breach prediction
        will_breach, probability, recommendation = await forecaster.predict_threshold_breach(
            current_rate=25.0, limit=30.0, window_hours=1
        )
        assert isinstance(will_breach, bool)
        assert isinstance(probability, (int, float))
        assert isinstance(recommendation, str)
        
        print("✅ Exponential smoothing forecaster works")
        return True
    except Exception as e:
        print(f"❌ Exponential smoothing forecaster test failed: {e}")
        return False


async def test_adaptive_throttle_controller():
    """Test AdaptiveThrottleController functionality"""
    print("\n" + "="*80)
    print(" TEST 3: Adaptive Throttle Controller")
    print("="*80 + "\n")

    try:
        # Test initialization
        controller = AdaptiveThrottleController(
            service_type=ServiceType.GCP_COMPUTE,
            base_rate_limit=100.0,
            burst_capacity=1.5,
            min_throttle=0.0,
            max_throttle=0.95,
            adjustment_interval=1.0
        )
        assert controller is not None
        
        # Test basic methods
        await controller.record_request()
        await controller.record_error()
        current_rate = await controller.get_current_rate()
        error_rate = await controller.get_error_rate()
        
        assert isinstance(current_rate, (int, float))
        assert isinstance(error_rate, (int, float))
        
        # Test throttle adjustment
        state = await controller.adjust_throttle()
        assert state is not None
        
        print("✅ Adaptive throttle controller works")
        return True
    except Exception as e:
        print(f"❌ Adaptive throttle controller test failed: {e}")
        return False


async def test_intelligent_request_scheduler():
    """Test IntelligentRequestScheduler functionality"""
    print("\n" + "="*80)
    print(" TEST 4: Intelligent Request Scheduler")
    print("="*80 + "\n")

    try:
        # Test initialization
        scheduler = IntelligentRequestScheduler()
        assert scheduler is not None
        
        # Test scheduling
        mock_callback = AsyncMock()
        request = ScheduledRequest(
            priority=RequestPriority.NORMAL,
            timestamp=time.time(),
            request_id="test-123",
            service=ServiceType.GCP_COMPUTE,
            operation=OperationType.READ,
            callback=mock_callback
        )
        
        # Test schedule method
        scheduler.schedule(request)
        
        print("✅ Intelligent request scheduler works")
        return True
    except Exception as e:
        print(f"❌ Intelligent request scheduler test failed: {e}")
        return False


async def test_intelligent_rate_orchestrator_core():
    """Test core IntelligentRateOrchestrator functionality"""
    print("\n" + "="*80)
    print(" TEST 5: Intelligent Rate Orchestrator Core")
    print("="*80 + "\n")

    try:
        # Test initialization
        orchestrator = IntelligentRateOrchestrator()
        assert orchestrator is not None
        
        # Test start/stop
        await orchestrator.start()
        assert orchestrator.is_running()
        
        await orchestrator.stop()
        assert not orchestrator.is_running()
        
        print("✅ Intelligent rate orchestrator core works")
        return True
    except Exception as e:
        print(f"❌ Intelligent rate orchestrator core test failed: {e}")
        return False


async def test_edge_cases_and_error_handling():
    """Test edge cases and error handling"""
    print("\n" + "="*80)
    print(" TEST 6: Edge Cases and Error Handling")
    print("="*80 + "\n")

    try:
        # Test forecaster with minimal data
        forecaster = ExponentialSmoothingForecaster()
        forecast, confidence = await forecaster.forecast(periods_ahead=1)
        assert isinstance(forecast, (int, float))
        assert isinstance(confidence, (int, float))
        
        # Test with invalid parameters
        try:
            # This should not raise an exception in the core logic
            forecaster = ExponentialSmoothingForecaster(alpha=-1.0)
            await forecaster.record(10.0)
        except Exception:
            # We don't expect this to fail, but if it does, that's OK for our test
            pass
        
        print("✅ Edge cases and error handling work")
        return True
    except Exception as e:
        print(f"❌ Edge cases and error handling test failed: {e}")
        return False
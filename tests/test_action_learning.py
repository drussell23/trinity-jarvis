# [Ouroboros] Modified by Ouroboros (op=op-01a157cb-) at 2026-10-20 05:54 UTC
# Reason: `backend/macos_helper/autonomy/action_learning.py` has no corresponding test module. CREATE `tests/test_action_learning.

import asyncio
import sys
from pathlib import Path
from unittest.mock import patch, MagicMock, AsyncMock
from datetime import datetime

sys.path.insert(0, str(Path(__file__).parent.parent))

from backend.macos_helper.autonomy.action_learning import (
    PatternType,
    PredictionConfidence,
    ActionOutcome,
    LearningFeatures,
    PredictionResult,
    LearnedPattern,
    TimingPreference,
    ActionLearningConfig,
    ActionLearningSystem,
    get_action_learning_system,
    start_action_learning_system,
    stop_action_learning_system,
)

# Mock imports to avoid actual system calls
MOCK_ACTION_TYPE = MagicMock()
MOCK_ACTION_CATEGORY = MagicMock()
MOCK_ACTION_RISK_LEVEL = MagicMock()

async def run_all_tests():
    """Run all tests"""
    print("\n" + "="*80)
    print(" Action Learning - Comprehensive Test Suite")
    print("="*80)

    tests = [
        ("Import Smoke Test", test_import_smoke),
        ("Action Learning System Core Functions", test_action_learning_system_core),
        ("Action Learning System Edge Cases", test_action_learning_system_edge_cases),
        ("Prediction Functions", test_prediction_functions),
        ("Data Recording and Retrieval", test_data_recording_retrieval),
        ("Configuration Handling", test_config_handling),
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
        assert PatternType is not None
        assert PredictionConfidence is not None
        assert ActionOutcome is not None
        assert LearningFeatures is not None
        assert PredictionResult is not None
        assert LearnedPattern is not None
        assert TimingPreference is not None
        assert ActionLearningConfig is not None
        assert ActionLearningSystem is not None
        assert get_action_learning_system is not None
        assert start_action_learning_system is not None
        assert stop_action_learning_system is not None
        
        print("✅ All imports successful")
        return True
    except Exception as e:
        print(f"❌ Import smoke test failed: {e}")
        return False


async def test_action_learning_system_core():
    """Test core ActionLearningSystem functionality"""
    print("\n" + "="*80)
    print(" TEST 2: Action Learning System Core Functions")
    print("="*80 + "\n")

    try:
        # Test initialization
        config = ActionLearningConfig(enabled=True)
        system = ActionLearningSystem(config)
        
        assert system is not None
        assert not system.is_running()
        
        # Test start/stop
        await system.start()
        assert system.is_running()
        
        await system.stop()
        assert not system.is_running()
        
        print("✅ Core system functions work")
        return True
    except Exception as e:
        print(f"❌ Core system test failed: {e}")
        return False


async def test_action_learning_system_edge_cases():
    """Test edge cases for ActionLearningSystem"""
    print("\n" + "="*80)
    print(" TEST 3: Action Learning System Edge Cases")
    print("="*80 + "\n")

    try:
        # Test with disabled config
        config = ActionLearningConfig(enabled=False)
        system = ActionLearningSystem(config)
        
        await system.start()
        assert system.is_running()  # Should still start
        
        # Test recording when disabled
        outcome = ActionOutcome(
            action_type=MOCK_ACTION_TYPE,
            success=True,
            execution_time_ms=100.0,
            params={},
            context={}
        )
        await system.record_outcome(outcome)
        
        # Test prediction when disabled
        result = await system.predict_success(MOCK_ACTION_TYPE, {}, {})
        assert result is not None
        
        print("✅ Edge cases handled correctly")
        return True
    except Exception as e:
        print(f"❌ Edge case test failed: {e}")
        return False


async def test_prediction_functions():
    """Test prediction-related functions"""
    print("\n" + "="*80)
    print(" TEST 4: Prediction Functions")
    print("="*80 + "\n")

    try:
        system = ActionLearningSystem()
        
        # Test confidence conversion
        conf = PredictionConfidence.from_score(0.95)
        assert conf == PredictionConfidence.VERY_HIGH
        
        conf = PredictionConfidence.from_score(0.76)
        assert conf == PredictionConfidence.HIGH
        
        conf = PredictionConfidence.from_score(0.51)
        assert conf == PredictionConfidence.MEDIUM
        
        conf = PredictionConfidence.from_score(0.26)
        assert conf == PredictionConfidence.LOW
        
        conf = PredictionConfidence.from_score(0.1)
        assert conf == PredictionConfidence.VERY_LOW
        
        print("✅ Prediction functions work correctly")
        return True
    except Exception as e:
        print(f"❌ Prediction function test failed: {e}")
        return False


async def test_data_recording_retrieval():
    """Test data recording and retrieval functionality"""
    print("\n" + "="*80)
    print(" TEST 5: Data Recording and Retrieval")
    print("="*80 + "\n")

    try:
        system = ActionLearningSystem()
        
        # Test recording outcomes
        outcome1 = ActionOutcome(
            action_type=MOCK_ACTION_TYPE,
            success=True,
            execution_time_ms=100.0,
            params={},
            context={}
        )
        
        await system.record_outcome(outcome1)
        
        # Test getting statistics
        stats = system.get_statistics()
        assert isinstance(stats, dict)
        
        # Test getting action summary
        summary = system.get_action_summary(MOCK_ACTION_TYPE)
        assert isinstance(summary, dict)
        
        print("✅ Data recording and retrieval work correctly")
        return True
    except Exception as e:
        print(f"❌ Data recording test failed: {e}")
        return False


async def test_config_handling():
    """Test configuration handling"""
    print("\n" + "="*80)
    print(" TEST 6: Configuration Handling")
    print("="*80 + "\n")

    try:
        # Test from_env method
        config = ActionLearningConfig.from_env()
        assert isinstance(config, ActionLearningConfig)
        
        # Test default values
        assert config.enabled is True
        assert config.min_samples_for_prediction == 10
        
        print("✅ Configuration handling works correctly")
        return True
    except Exception as e:
        print(f"❌ Configuration test failed: {e}")
        return False
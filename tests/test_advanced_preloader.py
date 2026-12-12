# [Ouroboros] Modified by Ouroboros (op=op-01a15c12-) at 2026-10-21 01:47 UTC
# Reason: `backend/core/advanced_preloader.py` has no corresponding test module. CREATE `tests/test_advanced_preloader.py` contain

import asyncio
import sys
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch
sys.path.insert(0, str(Path(__file__).parent.parent))

from backend.core.advanced_preloader import (
    PreloadPrediction,
    CacheEntry,
    EvictionPolicy,
    AdvancedMLPredictor,
    DependencyResolver,
    SmartComponentCache,
)

async def run_all_tests():
    """Run all tests"""
    print("\n" + "="*80)
    print(" Advanced Preloader - Comprehensive Test Suite")
    print("="*80)

    tests = [
        ("Import Smoke Test", test_import_smoke),
        ("ML Predictor Initialization", test_predictor_initialization),
        ("Predict With Lookahead Basic", test_predict_with_lookahead_basic),
        ("Predict With Lookahead Cache", test_predict_with_lookahead_cache),
        ("Dependency Resolver Basic", test_dependency_resolver_basic),
        ("Cache Entry Creation", test_cache_entry_creation),
        ("Smart Cache Initialization", test_smart_cache_initialization),
        ("Cache Access and Stats", test_cache_access_and_stats),
        ("Eviction Policy Enum", test_eviction_policy_enum),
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
    """Test that the advanced preloader module can be imported without errors."""
    print("Testing import smoke...")
    try:
        # This should not raise any import errors
        from backend.core.advanced_preloader import (
            PreloadPrediction,
            CacheEntry,
            EvictionPolicy,
            AdvancedMLPredictor,
            DependencyResolver,
            SmartComponentCache,
        )
        
        # Verify that we can actually create instances of the imported classes
        assert callable(PreloadPrediction)
        assert callable(CacheEntry)
        assert callable(EvictionPolicy)
        assert callable(AdvancedMLPredictor)
        assert callable(DependencyResolver)
        assert callable(SmartComponentCache)
        
        print("✅ Import smoke test passed")
        return True
    except Exception as e:
        print(f"❌ Import smoke test failed: {e}")
        return False


async def test_predictor_initialization():
    """Test AdvancedMLPredictor initialization with mock classifier."""
    print("Testing ML predictor initialization...")
    
    try:
        # Mock classifier
        mock_classifier = MagicMock()
        mock_classifier.is_trained = True
        
        # Create predictor
        predictor = AdvancedMLPredictor(mock_classifier)
        
        assert predictor.classifier == mock_classifier
        assert len(predictor.context_buffer) == 0
        assert len(predictor.prediction_cache) == 0
        assert predictor.cache_ttl_ms == 5000
        
        print("✅ ML predictor initialization test passed")
        return True
    except Exception as e:
        print(f"❌ ML predictor initialization test failed: {e}")
        return False


async def test_predict_with_lookahead_basic():
    """Test basic predict_with_lookahead functionality."""
    print("Testing predict with lookahead basic...")
    
    try:
        # Mock classifier
        mock_classifier = MagicMock()
        mock_classifier.is_trained = True
        
        # Mock prediction result
        mock_prediction = MagicMock()
        mock_prediction.confidence_scores = {
            "component_a": 0.9,
            "component_b": 0.7
        }
        mock_classifier.predict_async = MagicMock(return_value=mock_prediction)
        
        # Create predictor
        predictor = AdvancedMLPredictor(mock_classifier)
        
        # Add command to context
        predictor.add_to_context("test command")
        
        # Predict
        predictions = await predictor.predict_with_lookahead("test command", steps_ahead=1)
        
        assert len(predictions) == 2
        assert predictions[0].component_name == "component_a"
        assert predictions[0].confidence == 0.9
        assert predictions[1].component_name == "component_b"
        assert predictions[1].confidence == 0.7
        
        print("✅ Predict with lookahead basic test passed")
        return True
    except Exception as e:
        print(f"❌ Predict with lookahead basic test failed: {e}")
        return False


async def test_predict_with_lookahead_cache():
    """Test predict_with_lookahead cache functionality."""
    print("Testing predict with lookahead cache...")
    
    try:
        # Mock classifier
        mock_classifier = MagicMock()
        mock_classifier.is_trained = True
        
        # Create predictor
        predictor = AdvancedMLPredictor(mock_classifier)
        
        # Add command to context
        predictor.add_to_context("test command")
        
        # First call - should not be cached
        predictions1 = await predictor.predict_with_lookahead("test command", steps_ahead=1)
        
        # Second call - should be cached
        predictions2 = await predictor.predict_with_lookahead("test command", steps_ahead=1)
        
        # Check that cache was hit
        assert predictor.cache_hits == 1
        
        print("✅ Predict with lookahead cache test passed")
        return True
    except Exception as e:
        print(f"❌ Predict with lookahead cache test failed: {e}")
        return False


async def test_dependency_resolver_basic():
    """Test basic DependencyResolver functionality."""
    print("Testing dependency resolver basic...")
    
    try:
        # Mock components
        components = {
            "component_a": MagicMock(dependencies=["component_b"]),
            "component_b": MagicMock(dependencies=[]),
            "component_c": MagicMock(dependencies=["component_a"]),
        }
        
        # Create resolver
        resolver = DependencyResolver(components)
        
        # Test load order
        order = resolver.resolve_load_order("component_a")
        assert len(order) >= 1
        
        # Test dependencies
        deps = resolver.get_all_dependencies("component_a")
        assert "component_b" in deps
        
        print("✅ Dependency resolver basic test passed")
        return True
    except Exception as e:
        print(f"❌ Dependency resolver basic test failed: {e}")
        return False


async def test_cache_entry_creation():
    """Test CacheEntry dataclass creation."""
    print("Testing cache entry creation...")
    
    try:
        # Create cache entry
        entry = CacheEntry(
            component_name="test_component",
            loaded_at=100.0,
            last_accessed=200.0,
            access_count=5,
            memory_mb=100,
            predicted_next_access=300.0,
            eviction_score=0.5
        )
        
        assert entry.component_name == "test_component"
        assert entry.loaded_at == 100.0
        assert entry.last_accessed == 200.0
        assert entry.access_count == 5
        assert entry.memory_mb == 100
        assert entry.predicted_next_access == 300.0
        assert entry.eviction_score == 0.5
        
        print("✅ Cache entry creation test passed")
        return True
    except Exception as e:
        print(f"❌ Cache entry creation test failed: {e}")
        return False


async def test_smart_cache_initialization():
    """Test SmartComponentCache initialization."""
    print("Testing smart cache initialization...")
    
    try:
        # Create cache with default settings
        cache = SmartComponentCache()
        
        assert cache.max_memory == 3000
        assert cache.policy == EvictionPolicy.HYBRID
        assert len(cache.entries) == 0
        assert len(cache.lru_order) == 0
        assert len(cache.predicted_components) == 0
        
        # Create cache with custom settings
        cache2 = SmartComponentCache(max_memory_mb=2000, eviction_policy=EvictionPolicy.LRU)
        
        assert cache2.max_memory == 2000
        assert cache2.policy == EvictionPolicy.LRU
        
        print("✅ Smart cache initialization test passed")
        return True
    except Exception as e:
        print(f"❌ Smart cache initialization test failed: {e}")
        return False


async def test_cache_access_and_stats():
    """Test cache access and statistics functionality."""
    print("Testing cache access and stats...")
    
    try:
        # Create cache
        cache = SmartComponentCache()
        
        # Access components
        cache.access("component_a", memory_mb=100)
        cache.access("component_b", memory_mb=200)
        
        # Check stats
        stats = cache.get_stats()
        assert stats["total_entries"] == 2
        assert stats["memory_usage_mb"] >= 300
        
        print("✅ Cache access and stats test passed")
        return True
    except Exception as e:
        print(f"❌ Cache access and stats test failed: {e}")
        return False


async def test_eviction_policy_enum():
    """Test EvictionPolicy enum values."""
    print("Testing eviction policy enum...")
    
    try:
        # Test all enum values
        assert EvictionPolicy.LRU.value == "lru"
        assert EvictionPolicy.LFU.value == "lfu"
        assert EvictionPolicy.HYBRID.value == "hybrid"
        assert EvictionPolicy.PREDICTION_AWARE.value == "prediction"
        
        print("✅ Eviction policy enum test passed")
        return True
    except Exception as e:
        print(f"❌ Eviction policy enum test failed: {e}")
        return False

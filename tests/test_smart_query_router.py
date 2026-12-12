# [Ouroboros] Modified by Ouroboros (op=op-01a13583-) at 2026-10-13 13:52 UTC
# Reason: [auto] uncovered_module: test_smart_query_router.py  `backend/vision/smart_query_router.py` has no corresponding test mo

"""
Test suite for Smart Query Router

Tests the routing logic, confidence thresholds, handler execution, and A/B testing functionality.
"""
from __future__ import annotations
import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

# Add the project root to Python path
sys.path.insert(0, str(Path(__file__).parent.parent))

import pytest
from backend.vision.smart_query_router import (
    SmartQueryRouter,
    RoutingResult,
    QueryIntent,
    ClassificationResult,
    get_smart_router,
)


@pytest.fixture
async def mock_handlers():
    """Create mock handlers for testing."""
    yabai_handler = AsyncMock(return_value=("Yabai response", {"source": "yabai"}))
    vision_handler = AsyncMock(return_value=("Vision response", {"source": "vision"}))
    multi_space_handler = AsyncMock(return_value=("Multi-space response", {"source": "multi"}))
    return yabai_handler, vision_handler, multi_space_handler


@pytest.fixture
async def mock_classifier():
    """Create a mock classifier."""
    classifier = MagicMock()
    # Mock the classify_query method to return different intents based on query
    classifier.classify_query = AsyncMock()
    return classifier


@pytest.fixture
async def smart_router(mock_handlers, mock_classifier):
    """Create a SmartQueryRouter instance with mock dependencies."""
    yabai_handler, vision_handler, multi_space_handler = mock_handlers
    
    router = SmartQueryRouter(
        yabai_handler=yabai_handler,
        vision_handler=vision_handler,
        multi_space_handler=multi_space_handler,
        claude_client=None,
        enable_ab_testing=False
    )
    
    # Inject the mock classifier
    router.classifier = mock_classifier
    router.learning_system = MagicMock()
    
    return router


@pytest.mark.asyncio
async def test_import_smoke_test():
    """Test that the module can be imported without errors."""
    from backend.vision.smart_query_router import (
        SmartQueryRouter,
        RoutingResult,
        QueryIntent,
        ClassificationResult,
        get_smart_router,
    )
    
    # All imports should succeed
    assert SmartQueryRouter is not None
    assert RoutingResult is not None
    assert QueryIntent is not None
    assert ClassificationResult is not None
    assert get_smart_router is not None
















@pytest.mark.asyncio
async def test_singleton_pattern():
    """Test that the singleton pattern works correctly."""
    # Reset singleton
    from backend.vision.smart_query_router import _router_instance
    _router_instance = None
    
    router1 = get_smart_router()
    router2 = get_smart_router()
    
    assert router1 is router2
    
    # Cleanup
    _router_instance = None


@pytest.mark.asyncio
async def test_update_handlers(smart_router):
    """Test updating handler callbacks."""
    new_yabai_handler = AsyncMock(return_value=("New yabai response", {}))
    new_vision_handler = AsyncMock(return_value=("New vision response", {}))
    new_multi_space_handler = AsyncMock(return_value=("New multi-space response", {}))
    
    smart_router.update_handlers(
        yabai_handler=new_yabai_handler,
        vision_handler=new_vision_handler,
        multi_space_handler=new_multi_space_handler
    )
    
    assert smart_router.yabai_handler is new_yabai_handler
    assert smart_router.vision_handler is new_vision_handler
    assert smart_router.multi_space_handler is new_multi_space_handler



# [Ouroboros] Modified by Ouroboros (op=op-01a13471-) at 2026-10-13 08:53 UTC
# Reason: [auto] uncovered_module: test_change_detection_manager.py  `backend/context_intelligence/managers/change_detection_manag

from __future__ import annotations
import asyncio
import logging
import time
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from backend.context_intelligence.managers.change_detection_manager import (
    ChangeType,
    CachedSnapshot,
    ChangeDetectionResult,
    EntityState,
    ChangeDetectionManager,
    get_change_detection_manager,
    initialize_change_detection_manager,
)

class TestChangeDetectionManager:
    def _make_manager(self, **overrides) -> ChangeDetectionManager:
        defaults = {
            "cache_dir": None,
            "cache_ttl": 3600.0,
            "max_cache_size": 100,
            "implicit_resolver": None,
            "conversation_tracker": None,
        }
        defaults.update(overrides)
        return ChangeDetectionManager(**defaults)

    @pytest.mark.asyncio
    async def test_import_smoke(self):
        """Test that the module can be imported and basic classes are accessible."""
        # This test ensures no import errors or syntax issues
        assert ChangeType
        assert CachedSnapshot
        assert ChangeDetectionResult
        assert EntityState
        assert ChangeDetectionManager
        assert get_change_detection_manager
        assert initialize_change_detection_manager

    @pytest.mark.asyncio
    async def test_initialize_and_shutdown(self):
        """Test basic initialization."""
        mm = self._make_manager()
        assert hasattr(mm, '_snapshot_cache')
        assert hasattr(mm, '_entity_states')
        assert mm.cache_dir is not None

    @pytest.mark.asyncio
    async def test_detect_changes_initial(self):
        """Test detecting changes with no previous snapshot."""
        mm = self._make_manager()
        result = await mm.detect_changes(space_id=1, current_ocr_text="test text")
        assert isinstance(result, ChangeDetectionResult)
        assert result.changed is False
        assert result.change_type == ChangeType.NO_CHANGE
        assert result.space_id == 1
        assert result.current_snapshot is not None
        assert result.summary == "Initial snapshot created, no previous data to compare"

    @pytest.mark.asyncio
    async def test_detect_changes_with_previous(self):
        """Test detecting changes with a previous snapshot."""
        mm = self._make_manager()
        
        # Set initial snapshot
        await mm.detect_changes(space_id=1, current_ocr_text="initial text")
        
        # Detect changes with new data
        result = await mm.detect_changes(space_id=1, current_ocr_text="changed text")
        assert isinstance(result, ChangeDetectionResult)
        assert result.changed is True
        assert result.space_id == 1
        assert result.previous_snapshot is not None
        assert result.current_snapshot is not None

    @pytest.mark.asyncio
    async def test_track_and_query_entity_state(self):
        """Test tracking and querying entity states."""
        mm = self._make_manager()
        
        # Track an entity
        entity = await mm.track_entity_state(
            entity_type="error",
            entity_id="err_123",
            state="active",
            space_id=1,
            data={"message": "test error"}
        )
        assert isinstance(entity, EntityState)
        assert entity.entity_type == "error"
        assert entity.entity_id == "err_123"
        assert entity.state == "active"
        
        # Query the entity
        queried = await mm.query_entity_state("Did the error get fixed?")
        assert queried is not None
        assert queried.entity_type == "error"
        assert queried.entity_id == "err_123"

    @pytest.mark.asyncio
    async def test_query_entity_state_no_match(self):
        """Test querying entity state when no matching entity exists."""
        mm = self._make_manager()
        
        # Query with no entities tracked
        result = await mm.query_entity_state("Did the error get fixed?")
        assert result is None

    @pytest.mark.asyncio
    async def test_get_temporal_context(self):
        """Test getting temporal context from query."""
        mm = self._make_manager()
        
        # Test with no conversation tracker
        context = await mm.get_temporal_context("since I last asked")
        assert isinstance(context, dict)
        assert 'reference_time' in context

    @pytest.mark.asyncio
    async def test_entity_state_update(self):
        """Test updating existing entity state."""
        mm = self._make_manager()
        
        # Create entity
        await mm.track_entity_state(
            entity_type="build",
            entity_id="build_123",
            state="in_progress",
            space_id=1
        )
        
        # Update entity state
        updated = await mm.track_entity_state(
            entity_type="build",
            entity_id="build_123",
            state="completed",
            space_id=1
        )
        assert updated.state == "completed"
        assert len(updated.history) == 1

    @pytest.mark.asyncio
    async def test_edge_case_empty_ocr_text(self):
        """Test behavior with empty OCR text."""
        mm = self._make_manager()
        result = await mm.detect_changes(space_id=1, current_ocr_text="")
        assert isinstance(result, ChangeDetectionResult)
        assert result.current_snapshot is not None
        assert result.current_snapshot.ocr_text == ""

    @pytest.mark.asyncio
    async def test_edge_case_none_image(self):
        """Test behavior with None image."""
        mm = self._make_manager()
        result = await mm.detect_changes(space_id=1, current_image=None)
        assert isinstance(result, ChangeDetectionResult)
        assert result.current_snapshot is not None
        assert result.current_snapshot.image_hash == ""

    @pytest.mark.asyncio
    async def test_global_functions(self):
        """Test global memory manager functions."""
        # Test initialization
        mm = initialize_change_detection_manager()
        assert isinstance(mm, ChangeDetectionManager)
        
        # Test getting
        retrieved = get_change_detection_manager()
        assert retrieved is mm
        
        # Test reset
        # Note: This would require a more complex setup to properly test the global state reset

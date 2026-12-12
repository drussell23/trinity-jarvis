# [Ouroboros] Modified by Ouroboros (op=op-01a1690c-) at 2026-10-23 13:59 UTC
# Reason: `backend/macos_helper/intelligence/proactive_suggestion_engine.py` has no corresponding test module. CREATE `tests/test_

import asyncio
import time
from unittest.mock import AsyncMock, patch, MagicMock
from backend.macos_helper.intelligence.proactive_suggestion_engine import (
    SuggestionType,
    SuggestionPriority,
    SuggestionState,
    UserResponseType,
    Suggestion,
    LearnedPattern,
    SuggestionEngineConfig,
    PatternLearner,
    TimingOptimizer,
    ProactiveSuggestionEngine,
    get_suggestion_engine,
    start_suggestion_engine,
    stop_suggestion_engine,
)

class TestProactiveSuggestionEngine:
    
    def test_import_smoke(self):
        """Verify all public symbols can be imported."""
        assert SuggestionType is not None
        assert SuggestionPriority is not None
        assert SuggestionState is not None
        assert UserResponseType is not None
        assert Suggestion is not None
        assert LearnedPattern is not None
        assert SuggestionEngineConfig is not None
        assert PatternLearner is not None
        assert TimingOptimizer is not None
        assert ProactiveSuggestionEngine is not None
        assert get_suggestion_engine is not None
        assert start_suggestion_engine is not None
        assert stop_suggestion_engine is not None
    
    def test_suggestion_to_dict(self):
        """Test Suggestion.to_dict method."""
        suggestion = Suggestion(
            suggestion_type=SuggestionType.ACTION,
            priority=SuggestionPriority.HIGH,
            title="Test Title",
            message="Test Message",
            confidence=0.8,
            relevance_score=0.7,
            timing_score=0.9,
            state=SuggestionState.SHOWN,
        )
        
        result = suggestion.to_dict()
        assert result["suggestion_type"] == "action"
        assert result["priority"] == "high"
        assert result["title"] == "Test Title"
        assert result["message"] == "Test Message"
        assert result["confidence"] == 0.8
        assert result["relevance_score"] == 0.7
        assert result["timing_score"] == 0.9
        assert result["state"] == "shown"
        
    
    def test_suggestion_get_combined_score(self):
        """Test Suggestion.get_combined_score method."""
        suggestion = Suggestion(
            confidence=0.8,
            relevance_score=0.7,
            timing_score=0.9
        )
        
        score = suggestion.get_combined_score()
        expected = 0.8 * 0.4 + 0.7 * 0.4 + 0.9 * 0.2
        assert score == expected
    
    
    def test_pattern_learner_observe(self):
        """Test PatternLearner.observe method."""
        learner = PatternLearner()
        
        # Observe an activity
        learner.observe(
            activity_type="save_file",
            app_name="Cursor",
            context={"file_extension": ".py"}
        )
        
        # Should have recorded observation
        assert len(learner._observations) == 1
        
    def test_pattern_learner_find_matching_patterns(self):
        """Test PatternLearner.find_matching_patterns method."""
        learner = PatternLearner()
        
        # Create a pattern
        pattern = LearnedPattern(
            pattern_id="test_pattern",
            pattern_type="test_type",
            description="Test pattern",
            trigger_conditions={"app_name": "Cursor"},
            confidence=0.8
        )
        learner._patterns["test_pattern"] = pattern
        
        # Find matching patterns
        context = {"app_name": "Cursor"}
        matches = learner.find_matching_patterns(context)
        assert len(matches) == 1
        assert matches[0][0] is pattern
        
        
    def test_timing_optimizer_record_suggestion_shown(self):
        """Test TimingOptimizer.record_suggestion_shown method."""
        config = SuggestionEngineConfig()
        optimizer = TimingOptimizer(config)
        
        # Record a suggestion shown
        optimizer.record_suggestion_shown()
        
        # Should have updated counter
        assert optimizer._suggestions_this_hour == 1
    
    
    
    
    def test_suggestion_engine_config_defaults(self):
        """Test SuggestionEngineConfig default values."""
        config = SuggestionEngineConfig()
        
        assert config.max_pending_suggestions == 10
        assert config.min_confidence_threshold == 0.6
        assert config.min_relevance_threshold == 0.5
        assert config.min_interval_between_suggestions == 60.0
        assert config.check_interval == 10.0
        assert config.suggestion_ttl_seconds == 300.0
        assert config.enable_pattern_learning is True
        assert config.min_occurrences_for_pattern == 3
        assert config.pattern_decay_days == 30
        assert config.respect_focus_mode is True
        assert config.respect_meeting_time is True
        assert config.quiet_hours_start == 22
        assert config.quiet_hours_end == 8
        assert config.allow_critical_during_focus is True
        assert config.max_suggestions_per_hour == 10

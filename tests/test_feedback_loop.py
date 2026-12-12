# [Ouroboros] Modified by Ouroboros (op=op-01a16ad9-) at 2026-10-23 22:23 UTC
# Reason: `backend/core/learning/feedback_loop.py` has no corresponding test module. CREATE `tests/test_feedback_loop.py` containi

import asyncio
import json
import os
import tempfile
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
from backend.core.learning.feedback_loop import (
    UserResponse,
    NotificationPattern,
    FeedbackEvent,
    PatternStats,
    FeedbackLearningLoop,
)

class TestFeedbackEvent:
    def test_pattern_hash(self):
        """Test pattern hash generation."""
        event = FeedbackEvent(
            pattern=NotificationPattern.TERMINAL_ERROR,
            response=UserResponse.ENGAGED,
            timestamp=datetime.now(),
            notification_text="Test error",
            context={"window_type": "editor", "error_type": "syntax"}
        )
        
        hash_result = event.pattern_hash
        assert isinstance(hash_result, str)
        assert len(hash_result) == 12
        
    def test_pattern_hash_consistency(self):
        """Test that same pattern/context produces same hash."""
        event1 = FeedbackEvent(
            pattern=NotificationPattern.TERMINAL_ERROR,
            response=UserResponse.ENGAGED,
            timestamp=datetime.now(),
            notification_text="Test error",
            context={"window_type": "editor", "error_type": "syntax"}
        )
        
        event2 = FeedbackEvent(
            pattern=NotificationPattern.TERMINAL_ERROR,
            response=UserResponse.DISMISSED,
            timestamp=datetime.now(),
            notification_text="Test error",
            context={"window_type": "editor", "error_type": "syntax"}
        )
        
        assert event1.pattern_hash == event2.pattern_hash


class TestPatternStats:
    def test_engagement_rate_no_shows(self):
        """Test engagement rate when no events shown."""
        stats = PatternStats(pattern=NotificationPattern.TERMINAL_ERROR)
        assert stats.engagement_rate == 0.5  # Default to neutral
        
    def test_engagement_rate_with_data(self):
        """Test engagement rate with actual data."""
        stats = PatternStats(pattern=NotificationPattern.TERMINAL_ERROR)
        stats.total_shown = 10
        stats.engaged_count = 8
        assert stats.engagement_rate == 0.8
        
    def test_dismissal_rate_no_shows(self):
        """Test dismissal rate when no events shown."""
        stats = PatternStats(pattern=NotificationPattern.TERMINAL_ERROR)
        assert stats.dismissal_rate == 0.0
        
    def test_dismissal_rate_with_data(self):
        """Test dismissal rate with actual data."""
        stats = PatternStats(pattern=NotificationPattern.TERMINAL_ERROR)
        stats.total_shown = 10
        stats.dismissed_count = 3
        assert stats.dismissal_rate == 0.3
        
    def test_is_valued_false(self):
        """Test is_valued returns False with insufficient data."""
        stats = PatternStats(pattern=NotificationPattern.TERMINAL_ERROR)
        stats.total_shown = 2
        stats.engaged_count = 1
        assert not stats.is_valued
        
    def test_is_valued_true(self):
        """Test is_valued returns True with sufficient data."""
        stats = PatternStats(pattern=NotificationPattern.TERMINAL_ERROR)
        stats.total_shown = 5
        stats.engaged_count = 3
        assert stats.is_valued
        
    def test_is_ignored_false(self):
        """Test is_ignored returns False with insufficient data."""
        stats = PatternStats(pattern=NotificationPattern.TERMINAL_ERROR)
        stats.total_shown = 4
        stats.dismissed_count = 3
        assert not stats.is_ignored
        
    def test_is_ignored_true_by_dismissal_rate(self):
        """Test is_ignored returns True due to dismissal rate."""
        stats = PatternStats(pattern=NotificationPattern.TERMINAL_ERROR)
        stats.total_shown = 10
        stats.dismissed_count = 8
        assert stats.is_ignored
        
    def test_is_ignored_true_by_negative_feedback(self):
        """Test is_ignored returns True due to negative feedback."""
        stats = PatternStats(pattern=NotificationPattern.TERMINAL_ERROR)
        stats.negative_feedback_count = 2
        assert stats.is_ignored
        
    def test_should_suppress_false(self):
        """Test should_suppress returns False with no suppression conditions met."""
        stats = PatternStats(pattern=NotificationPattern.TERMINAL_ERROR)
        stats.total_shown = 5
        stats.engaged_count = 3
        assert not stats.should_suppress
        
    def test_should_suppress_true(self):
        """Test should_suppress returns True when suppression conditions met."""
        stats = PatternStats(pattern=NotificationPattern.TERMINAL_ERROR)
        stats.total_shown = 10
        stats.dismissed_count = 8
        assert stats.should_suppress
        
    def test_importance_multiplier_suppressed(self):
        """Test importance multiplier for suppressed patterns."""
        stats = PatternStats(pattern=NotificationPattern.TERMINAL_ERROR)
        stats.total_shown = 10
        stats.dismissed_count = 8
        assert stats.importance_multiplier == 0.0
        
    def test_importance_multiplier_insufficient_data(self):
        """Test importance multiplier with insufficient data."""
        stats = PatternStats(pattern=NotificationPattern.TERMINAL_ERROR)
        stats.total_shown = 2
        assert stats.importance_multiplier == 1.0
        
    def test_importance_multiplier_highly_valued(self):
        """Test importance multiplier for highly valued patterns."""
        stats = PatternStats(pattern=NotificationPattern.TERMINAL_ERROR)
        stats.total_shown = 10
        stats.engaged_count = 9
        assert stats.importance_multiplier == 1.5
        
    def test_importance_multiplier_valued(self):
        """Test importance multiplier for valued patterns."""
        stats = PatternStats(pattern=NotificationPattern.TERMINAL_ERROR)
        stats.total_shown = 10
        stats.engaged_count = 6
        assert stats.importance_multiplier == 1.2
        
        
    def test_importance_multiplier_neutral(self):
        """Test importance multiplier for neutral patterns."""
        stats = PatternStats(pattern=NotificationPattern.TERMINAL_ERROR)
        stats.total_shown = 10
        stats.engaged_count = 4
        stats.dismissed_count = 3
        assert stats.importance_multiplier == 1.0


class TestFeedbackLearningLoop:
    def setup_method(self):
        """Set up test fixtures before each test method."""
        self.loop = FeedbackLearningLoop()
        # Clear history and stats for clean tests
        self.loop.feedback_history.clear()
        self.loop.pattern_stats.clear()
        
    def test_init_defaults(self):
        """Test initialization with default parameters."""
        assert self.loop.max_history_size == 1000
        assert len(self.loop.feedback_history) == 0
        assert len(self.loop.pattern_stats) == 0
        assert len(self.loop.timing_stats) == 0
        
    async def test_record_feedback_basic(self):
        """Test basic feedback recording."""
        await self.loop.record_feedback(
            pattern=NotificationPattern.TERMINAL_ERROR,
            response=UserResponse.ENGAGED,
            notification_text="Error occurred",
            context={"window_type": "editor"}
        )
        
        assert len(self.loop.feedback_history) == 1
        event = self.loop.feedback_history[0]
        assert event.pattern == NotificationPattern.TERMINAL_ERROR
        assert event.response == UserResponse.ENGAGED
        assert event.notification_text == "Error occurred"
        
    async def test_record_feedback_multiple_events(self):
        """Test recording multiple feedback events."""
        await self.loop.record_feedback(
            pattern=NotificationPattern.TERMINAL_ERROR,
            response=UserResponse.ENGAGED,
            notification_text="Error 1",
            context={}
        )
        
        await self.loop.record_feedback(
            pattern=NotificationPattern.TERMINAL_ERROR,
            response=UserResponse.DISMISSED,
            notification_text="Error 2",
            context={}
        )
        
        assert len(self.loop.feedback_history) == 2
        stats = list(self.loop.pattern_stats.values())[0]
        assert stats.total_shown == 2
        assert stats.engaged_count == 1
        assert stats.dismissed_count == 1
        
    async def test_record_feedback_with_negative_feedback_suppression(self):
        """Test that negative feedback automatically suppresses the pattern."""
        await self.loop.record_feedback(
            pattern=NotificationPattern.TERMINAL_ERROR,
            response=UserResponse.NEGATIVE_FEEDBACK,
            notification_text="Error occurred",
            context={}
        )
        
        assert len(self.loop.feedback_history) == 1
        assert list(self.loop.suppressed_patterns)[0] in self.loop.pattern_stats
        
        
        
        
    def test_should_show_notification_threshold(self):
        """Test should_show_notification threshold checks."""
        # Record feedback to get engagement rate that makes multiplier reduce importance
        asyncio.run(self.loop.record_feedback(
            pattern=NotificationPattern.TERMINAL_ERROR,
            response=UserResponse.DISMISSED,
            notification_text="Error occurred",
            context={}
        ))
        
        should_show, importance = self.loop.should_show_notification(
            pattern=NotificationPattern.TERMINAL_ERROR,
            base_importance=0.3  # Low enough to be suppressed
        )
        
        assert should_show is False  # Because adjusted importance < 0.4
        
    def test_is_good_time_to_notify_insufficient_data(self):
        """Test is_good_time_to_notify with insufficient feedback data."""
        result = self.loop.is_good_time_to_notify(12)
        assert result is True  # Should allow notifications when not enough data
        
    def test_is_good_time_to_notify_sufficient_data(self):
        """Test is_good_time_to_notify with sufficient feedback data."""
        # Add some feedback to create timing stats
        for i in range(50):
            asyncio.run(self.loop.record_feedback(
                pattern=NotificationPattern.TERMINAL_ERROR,
                response=UserResponse.ENGAGED if i % 2 == 0 else UserResponse.DISMISSED,
                notification_text="Error occurred",
                context={}
            ))
        
        # Need to force calculation of best/worst hours
        self.loop._calculate_best_hours()
        
        # Test with a good hour (should be allowed)
        result_good = self.loop.is_good_time_to_notify(12)
        assert result_good is True
        
        # Test with a bad hour (should not be allowed)
        # First, manually set some worst hours to make the test meaningful
        if len(self.loop.timing_stats) > 0:
            self.loop.worst_hours.add(list(self.loop.timing_stats.keys())[0])
            result_bad = self.loop.is_good_time_to_notify(list(self.loop.timing_stats.keys())[0])
            assert result_bad is False
        
    def test_get_pattern_insights_no_data(self):
        """Test get_pattern_insights with no data."""
        insights = self.loop.get_pattern_insights(NotificationPattern.TERMINAL_ERROR)
        assert not insights["has_data"]
        assert insights["recommendation"] == "No data yet - using defaults"
        
    def test_get_pattern_insights_with_data(self):
        """Test get_pattern_insights with existing data."""
        asyncio.run(self.loop.record_feedback(
            pattern=NotificationPattern.TERMINAL_ERROR,
            response=UserResponse.ENGAGED,
            notification_text="Error occurred",
            context={}
        ))
        
        insights = self.loop.get_pattern_insights(NotificationPattern.TERMINAL_ERROR)
        assert insights["has_data"] is True
        assert "recommendation" in insights
        
    async def test_reset_learning(self):
        """Test reset learning functionality."""
        await self.loop.record_feedback(
            pattern=NotificationPattern.TERMINAL_ERROR,
            response=UserResponse.ENGAGED,
            notification_text="Error occurred",
            context={}
        )
        
        # Check that data was stored
        assert len(self.loop.feedback_history) == 1
        assert len(self.loop.pattern_stats) >= 1
        
        await self.loop.reset_learning()
        
        # After reset, should be empty
        assert len(self.loop.feedback_history) == 0
        assert len(self.loop.pattern_stats) == 0
        


def test_import_smoke():
    """Test that the module can be imported without errors."""
    from backend.core.learning.feedback_loop import (
        UserResponse,
        NotificationPattern,
        FeedbackEvent,
        PatternStats,
        FeedbackLearningLoop,
    )

    assert UserResponse is not None
    assert NotificationPattern is not None
    assert FeedbackEvent is not None
    assert PatternStats is not None
    assert FeedbackLearningLoop is not None
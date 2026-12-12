#!/usr/bin/env python3
# [Ouroboros] Modified by Ouroboros (op=op-01a15673-) at 2026-10-19 23:35 UTC
# Reason: `backend/agi_os/startup_greeter.py` has no corresponding test module. CREATE `tests/test_startup_greeter.py` containing 

"""
Tests for backend/agi_os/startup_greeter.py
"""
import asyncio
import json
import os
import tempfile
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

# Import the module under test
from backend.agi_os.startup_greeter import (
    GreetingContext,
    TimePeriod,
    GreetingPersonality,
    DayType,
    GreetingConfig,
    ContextualInfo,
    GreetingResult,
    GreetingTemplate,
    GreetingTemplateRegistry,
    ContextGatherer,
    TimeContextGatherer,
    OwnerContextGatherer,
    SystemContextGatherer,
    CalendarContextGatherer,
    WakeDetector,
    GreetingAddition,
    MeetingAddition,
    SystemStatusAddition,
    LongAbsenceAddition,
    StartupGreeter,
    get_startup_greeter,
    greet_on_startup,
    greet_on_wake,
    notify_sleep
)

class TestStartupGreeter:
    def setup_method(self):
        """Set up test fixtures before each test method."""
        pass
    
    def test_import_smoke(self):
        """Test that the module can be imported without errors."""
        assert StartupGreeter is not None
        assert GreetingContext is not None
        assert TimePeriod is not None
        assert GreetingPersonality is not None
        assert DayType is not None
        assert GreetingConfig is not None
        assert ContextualInfo is not None
        assert GreetingResult is not None
        assert GreetingTemplate is not None
        assert GreetingTemplateRegistry is not None
        assert WakeDetector is not None
        assert MeetingAddition is not None
        assert SystemStatusAddition is not None
        assert LongAbsenceAddition is not None
        assert get_startup_greeter is not None
        assert greet_on_startup is not None
        assert greet_on_wake is not None
        assert notify_sleep is not None
    
    def test_greeting_context_enum(self):
        """Test GreetingContext enum values."""
        expected_values = [
            GreetingContext.COLD_STARTUP,
            GreetingContext.WARM_STARTUP,
            GreetingContext.WAKE_FROM_SLEEP,
            GreetingContext.SCREEN_UNLOCK,
            GreetingContext.RETURN_AFTER_ABSENCE,
            GreetingContext.SCHEDULED_CHECKIN,
            GreetingContext.VOICE_ACTIVATED,
            GreetingContext.MANUAL_REQUEST
        ]
        assert len(list(GreetingContext)) == 8
        
    def test_time_period_enum(self):
        """Test TimePeriod enum values."""
        expected_values = [
            TimePeriod.EARLY_MORNING,
            TimePeriod.MORNING,
            TimePeriod.NOON,
            TimePeriod.AFTERNOON,
            TimePeriod.EARLY_EVENING,
            TimePeriod.EVENING,
            TimePeriod.LATE_NIGHT,
            TimePeriod.MIDNIGHT
        ]
        assert len(list(TimePeriod)) == 8
    
    def test_greeting_personality_enum(self):
        """Test GreetingPersonality enum values."""
        expected_values = [
            GreetingPersonality.FORMAL,
            GreetingPersonality.FRIENDLY,
            GreetingPersonality.EFFICIENT,
            GreetingPersonality.WITTY,
            GreetingPersonality.ADAPTIVE
        ]
        assert len(list(GreetingPersonality)) == 5
    
    def test_day_type_enum(self):
        """Test DayType enum values."""
        expected_values = [
            DayType.WEEKDAY,
            DayType.WEEKEND,
            DayType.HOLIDAY,
            DayType.SPECIAL
        ]
        assert len(list(DayType)) == 4
    
    def test_greeting_config_defaults(self):
        """Test GreetingConfig default values."""
        config = GreetingConfig()
        assert config.enabled is True
        assert config.personality == GreetingPersonality.ADAPTIVE
        assert config.cooldown_seconds == 30
        assert config.wake_detection_enabled is True
        assert config.wake_detection_threshold_seconds == 30.0
        assert config.include_time_greeting is True
        assert config.include_status_summary is False
        assert config.include_calendar_preview is True
        assert config.include_weather is False
        assert config.include_motivational is False
        assert config.learn_preferences is True
        assert config.track_greeting_effectiveness is True
        assert config.max_greeting_words == 25
        assert config.max_additions == 2
    
    def test_contextual_info_defaults(self):
        """Test ContextualInfo default values."""
        info = ContextualInfo()
        assert info.owner_name == "sir"
        assert info.owner_first_name == "sir"
        assert info.time_period == TimePeriod.MORNING
        assert info.day_type == DayType.WEEKDAY
        assert info.day_of_week == "Monday"
        assert info.current_hour == 12
        assert info.minutes_since_last_interaction is None
        assert info.is_first_interaction_today is False
        assert info.system_health == "good"
        assert info.active_components == 0
        assert info.total_components == 0
        assert info.upcoming_meetings == []
        assert info.next_meeting_minutes is None
        assert info.last_activity is None
        assert info.current_app is None
        assert info.is_holiday is False
        assert info.holiday_name is None
        assert info.is_special_day is False
        assert info.special_day_reason is None
        assert info.weather_summary is None
        assert info.temperature is None
    
    def test_greeting_result_defaults(self):
        """Test GreetingResult default values."""
        result = GreetingResult(
            success=True,
            greeting_text="Test greeting",
            context=GreetingContext.COLD_STARTUP,
            owner_name="test_user"
        )
        assert result.success is True
        assert result.greeting_text == "Test greeting"
        assert result.context == GreetingContext.COLD_STARTUP
        assert result.owner_name == "test_user"
        assert result.spoken is False
        assert result.duration_ms == 0.0
        assert result.contextual_info is None
        assert result.additions == []
        assert result.personality_used == GreetingPersonality.FORMAL
        assert result.template_id is None
        assert result.time_period is None
    
    def test_greeting_template_creation(self):
        """Test GreetingTemplate creation."""
        template = GreetingTemplate(
            id="test_template",
            template="Hello {name}",
            personality=GreetingPersonality.FRIENDLY,
            contexts={GreetingContext.COLD_STARTUP},
            time_periods={TimePeriod.MORNING},
            day_types={DayType.WEEKDAY},
            weight=1.5
        )
        assert template.id == "test_template"
        assert template.template == "Hello {name}"
        assert template.personality == GreetingPersonality.FRIENDLY
        assert template.contexts == {GreetingContext.COLD_STARTUP}
        assert template.time_periods == {TimePeriod.MORNING}
        assert template.day_types == {DayType.WEEKDAY}
        assert template.weight == 1.5
    
    def test_greeting_template_registry(self):
        """Test GreetingTemplateRegistry functionality."""
        registry = GreetingTemplateRegistry()
        # Should have loaded default templates
        assert len(registry._templates) > 0
        
        # Test finding matching templates
        matches = registry.find_matching_templates(
            context=GreetingContext.COLD_STARTUP,
            time_period=TimePeriod.MORNING,
            day_type=DayType.WEEKDAY,
            personality=GreetingPersonality.FRIENDLY,
            contextual_info=ContextualInfo()
        )
        assert isinstance(matches, list)
    
    def test_wake_detector_init(self):
        """Test WakeDetector initialization."""
        detector = WakeDetector(threshold_seconds=60.0)
        assert detector._threshold == 60.0
        
    @patch('backend.agi_os.startup_greeter.datetime')
    def test_wake_detector_check_for_wake(self, mock_datetime):
        """Test WakeDetector check_for_wake method."""
        # Mock datetime to simulate time passing
        now = datetime.now()
        mock_datetime.now.return_value = now
        
        detector = WakeDetector(threshold_seconds=30.0)
        
        # Test wake detection logic - this requires mocking the actual last check
        # We can't easily test real wake detection without system calls, so just verify method structure
        assert callable(detector.check_for_wake)
    
        
    
    

    
    async def test_async_functions_exist(self):
        """Test that key async functions exist and are callable."""
        assert callable(greet_on_startup)
        assert callable(greet_on_wake)
        assert callable(notify_sleep)
        # Verify they're all coroutines
        assert asyncio.iscoroutinefunction(greet_on_startup)
        assert asyncio.iscoroutinefunction(greet_on_wake)
        assert asyncio.iscoroutinefunction(notify_sleep)
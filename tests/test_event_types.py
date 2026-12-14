# [Ouroboros] Modified by Ouroboros (op=op-01a15763-) at 2026-10-20 03:41 UTC
# Reason: `backend/macos_helper/event_types.py` has no corresponding test module. CREATE `tests/test_event_types.py` containing fo

import pytest
from datetime import datetime
from unittest.mock import patch
from backend.macos_helper.event_types import (
    MacOSEventType,
    MacOSEventPriority,
    EventCategory,
    MacOSEvent,
    AppEvent,
    WindowEvent,
    SpaceEvent,
    NotificationEvent,
    CalendarEvent,
    FileSystemEvent,
    PermissionEvent,
    UserActivityEvent,
    SystemStateEvent,
    MacOSEventFactory,
)


class TestMacOSEventType:
    """Test MacOSEventType enum values."""

    def test_event_type_values(self):
        """Test that all event types have expected values."""
        assert MacOSEventType.APP_LAUNCHED.value == "app_launched"
        assert MacOSEventType.WINDOW_FOCUSED.value == "window_focused"
        assert MacOSEventType.SPACE_CHANGED.value == "space_changed"
        assert MacOSEventType.NOTIFICATION_RECEIVED.value == "notification_received"


class TestMacOSEventPriority:
    """Test MacOSEventPriority enum values."""

    def test_priority_values(self):
        """Test that all priority levels have expected values."""
        assert MacOSEventPriority.DEBUG.value == 0
        assert MacOSEventPriority.LOW.value == 1
        assert MacOSEventPriority.NORMAL.value == 2
        assert MacOSEventPriority.HIGH.value == 3
        assert MacOSEventPriority.URGENT.value == 4
        assert MacOSEventPriority.CRITICAL.value == 5


class TestEventCategory:
    """Test EventCategory enum values."""

    def test_category_values(self):
        """Test that all categories have expected values."""
        assert EventCategory.APPLICATION.value == "application"
        assert EventCategory.WINDOW.value == "window"
        assert EventCategory.SPACE.value == "space"
        assert EventCategory.NOTIFICATION.value == "notification"


class TestMacOSEvent:
    """Test MacOSEvent base class functionality."""

    def test_event_creation(self):
        """Test basic event creation with defaults."""
        event = MacOSEvent(
            event_type=MacOSEventType.APP_LAUNCHED,
            source="test_source",
        )

        assert event.event_type == MacOSEventType.APP_LAUNCHED
        assert event.source == "test_source"
        assert event.priority == MacOSEventPriority.NORMAL
        assert event.category == EventCategory.SYSTEM
        assert event.event_id != ""
        assert isinstance(event.timestamp, datetime)

    def test_event_id_generation(self):
        """Test that event ID is generated correctly."""
        event1 = MacOSEvent(
            event_type=MacOSEventType.APP_LAUNCHED,
            source="test",
        )

        event2 = MacOSEvent(
            event_type=MacOSEventType.APP_LAUNCHED,
            source="test",
        )

        # IDs should be different due to timestamp
        assert event1.event_id != event2.event_id

    def test_event_to_dict(self):
        """Test event serialization."""
        event = MacOSEvent(
            event_type=MacOSEventType.APP_LAUNCHED,
            source="test_source",
            priority=MacOSEventPriority.HIGH,
            category=EventCategory.APPLICATION,
            data={"key": "value"},
            metadata={"meta": "data"},
        )

        data = event.to_dict()

        assert data["event_type"] == "app_launched"
        assert data["source"] == "test_source"
        assert data["priority"] == 3
        assert data["category"] == "application"
        assert data["data"] == {"key": "value"}
        assert data["metadata"] == {"meta": "data"}

    def test_event_from_dict(self):
        """Test event deserialization."""
        data = {
            "event_type": "app_launched",
            "source": "test_source",
            "timestamp": "2023-01-01T00:00:00",
            "priority": 3,
            "category": "application",
            "data": {"key": "value"},
            "metadata": {"meta": "data"},
        }

        event = MacOSEvent.from_dict(data)

        assert event.event_type == MacOSEventType.APP_LAUNCHED
        assert event.source == "test_source"
        assert event.priority == MacOSEventPriority.HIGH
        assert event.category == EventCategory.APPLICATION
        assert event.data == {"key": "value"}
        assert event.metadata == {"meta": "data"}


class TestAppEvent:
    """Test AppEvent functionality."""

    def test_app_event_creation(self):
        """Test app event creation with all fields."""
        event = AppEvent(
            event_type=MacOSEventType.APP_LAUNCHED,
            source="test",
            app_name="TestApp",
            bundle_id="com.test.app",
            process_id=12345,
            app_path="/Applications/TestApp.app",
            is_frontmost=True,
        )

        assert event.app_name == "TestApp"
        assert event.bundle_id == "com.test.app"
        assert event.process_id == 12345
        assert event.app_path == "/Applications/TestApp.app"
        assert event.is_frontmost is True
        assert event.category == EventCategory.APPLICATION


class TestWindowEvent:
    """Test WindowEvent functionality."""

    def test_window_event_creation(self):
        """Test window event creation with all fields."""
        frame = {"x": 100, "y": 200, "width": 800, "height": 600}
        event = WindowEvent(
            event_type=MacOSEventType.WINDOW_FOCUSED,
            source="test",
            app_name="TestApp",
            window_id=54321,
            window_title="Test Window",
            window_role="AXWindow",
            frame=frame,
            space_id=1,
            is_focused=True,
            is_minimized=False,
            is_fullscreen=True,
        )

        assert event.app_name == "TestApp"
        assert event.window_id == 54321
        assert event.window_title == "Test Window"
        assert event.window_role == "AXWindow"
        assert event.frame == frame
        assert event.space_id == 1
        assert event.is_focused is True
        assert event.is_minimized is False
        assert event.is_fullscreen is True
        assert event.category == EventCategory.WINDOW


class TestSpaceEvent:
    """Test SpaceEvent functionality."""

    def test_space_event_creation(self):
        """Test space event creation with all fields."""
        event = SpaceEvent(
            event_type=MacOSEventType.SPACE_CHANGED,
            source="test",
            space_id=2,
            space_index=1,
            space_label="Work",
            previous_space_id=1,
            display_id=0,
            visible_windows=[100, 101, 102],
        )

        assert event.space_id == 2
        assert event.space_index == 1
        assert event.space_label == "Work"
        assert event.previous_space_id == 1
        assert event.display_id == 0
        assert event.visible_windows == [100, 101, 102]
        assert event.category == EventCategory.SPACE


class TestNotificationEvent:
    """Test NotificationEvent functionality."""

    def test_notification_event_creation(self):
        """Test notification event creation with all fields."""
        event = NotificationEvent(
            event_type=MacOSEventType.NOTIFICATION_RECEIVED,
            source="test",
            notification_id="notif123",
            title="Test Title",
            subtitle="Test Subtitle",
            body="Test Body",
            app_name="TestApp",
            bundle_id="com.test.app",
            category_identifier="test.category",
            thread_identifier="thread123",
            actions=["action1", "action2"],
            user_info={"key": "value"},
            is_silent=False,
        )

        assert event.notification_id == "notif123"
        assert event.title == "Test Title"
        assert event.subtitle == "Test Subtitle"
        assert event.body == "Test Body"
        assert event.app_name == "TestApp"
        assert event.bundle_id == "com.test.app"
        assert event.category_identifier == "test.category"
        assert event.thread_identifier == "thread123"
        assert event.actions == ["action1", "action2"]
        assert event.user_info == {"key": "value"}
        assert event.is_silent is False
        assert event.category == EventCategory.NOTIFICATION
        assert event.requires_agi_processing is True


class TestCalendarEvent:
    """Test CalendarEvent functionality."""

    def test_calendar_event_creation(self):
        """Test calendar event creation with all fields."""
        start_time = datetime(2023, 1, 1, 10, 0)
        end_time = datetime(2023, 1, 1, 11, 0)
        event = CalendarEvent(
            event_type=MacOSEventType.CALENDAR_EVENT_UPCOMING,
            source="test",
            event_id="event123",
            calendar_name="Work Calendar",
            title="Team Meeting",
            start_time=start_time,
            end_time=end_time,
            location="Conference Room",
            notes="Weekly team sync",
            attendees=["user1@example.com", "user2@example.com"],
            is_all_day=False,
            minutes_until_start=5,
        )

        assert event.event_id == "event123"
        assert event.calendar_name == "Work Calendar"
        assert event.title == "Team Meeting"
        assert event.start_time == start_time
        assert event.end_time == end_time
        assert event.location == "Conference Room"
        assert event.notes == "Weekly team sync"
        assert event.attendees == ["user1@example.com", "user2@example.com"]
        assert event.is_all_day is False
        assert event.minutes_until_start == 5
        assert event.category == EventCategory.CALENDAR
        assert event.requires_voice_narration is True


class TestFileSystemEvent:
    """Test FileSystemEvent functionality."""

    def test_filesystem_event_creation(self):
        """Test filesystem event creation with all fields."""
        modification_time = datetime(2023, 1, 1, 10, 0)
        event = FileSystemEvent(
            event_type=MacOSEventType.FILE_MODIFIED,
            source="test",
            path="/Users/example/file.txt",
            old_path="/Users/example/old_file.txt",
            event_flags=123,
            is_directory=False,
            is_symlink=True,
            file_size=1024,
            modification_time=modification_time,
        )

        assert event.path == "/Users/example/file.txt"
        assert event.old_path == "/Users/example/old_file.txt"
        assert event.event_flags == 123
        assert event.is_directory is False
        assert event.is_symlink is True
        assert event.file_size == 1024
        assert event.modification_time == modification_time
        assert event.category == EventCategory.FILE_SYSTEM


class TestPermissionEvent:
    """Test PermissionEvent functionality."""

    def test_permission_event_creation(self):
        """Test permission event creation with all fields."""
        event = PermissionEvent(
            event_type=MacOSEventType.PERMISSION_GRANTED,
            source="test",
            permission_type="accessibility",
            status="granted",
            previous_status="not_determined",
            requires_restart=False,
        )

        assert event.permission_type == "accessibility"
        assert event.status == "granted"
        assert event.previous_status == "not_determined"
        assert event.requires_restart is False
        assert event.category == EventCategory.PERMISSION
        assert event.requires_voice_narration is True


class TestUserActivityEvent:
    """Test UserActivityEvent functionality."""

    def test_user_activity_event_creation(self):
        """Test user activity event creation with all fields."""
        last_input_time = datetime(2023, 1, 1, 10, 0)
        event = UserActivityEvent(
            event_type=MacOSEventType.USER_IDLE_STARTED,
            source="test",
            activity_type="idle_started",
            idle_duration_seconds=300.0,
            last_input_time=last_input_time,
            input_type="keyboard",
        )

        assert event.activity_type == "idle_started"
        assert event.idle_duration_seconds == 300.0
        assert event.last_input_time == last_input_time
        assert event.input_type == "keyboard"
        assert event.category == EventCategory.USER_ACTIVITY


class TestSystemStateEvent:
    """Test SystemStateEvent functionality."""

    def test_system_state_event_creation(self):
        """Test system state event creation with all fields."""
        event = SystemStateEvent(
            event_type=MacOSEventType.SCREEN_LOCKED,
            source="test",
            state_type="screen_locked",
            previous_state="screen_unlocked",
            power_source="battery",
            battery_percentage=75.0,
            display_count=2,
        )

        assert event.state_type == "screen_locked"
        assert event.previous_state == "screen_unlocked"
        assert event.power_source == "battery"
        assert event.battery_percentage == 75.0
        assert event.display_count == 2
        assert event.category == EventCategory.SYSTEM


class TestMacOSEventFactory:
    """Test MacOSEventFactory functionality."""

    def test_create_app_launched(self):
        """Test app launched event creation."""
        event = MacOSEventFactory.create_app_launched(
            app_name="TestApp",
            bundle_id="com.test.app",
            process_id=12345,
        )

        assert isinstance(event, AppEvent)
        assert event.event_type == MacOSEventType.APP_LAUNCHED
        assert event.app_name == "TestApp"
        assert event.bundle_id == "com.test.app"
        assert event.process_id == 12345
        assert event.requires_agi_processing is True
        assert event.data["app_name"] == "TestApp"
        assert event.data["bundle_id"] == "com.test.app"
        assert event.data["process_id"] == 12345

    def test_create_app_activated(self):
        """Test app activated event creation."""
        event = MacOSEventFactory.create_app_activated(
            app_name="TestApp",
            bundle_id="com.test.app",
        )

        assert isinstance(event, AppEvent)
        assert event.event_type == MacOSEventType.APP_ACTIVATED
        assert event.app_name == "TestApp"
        assert event.bundle_id == "com.test.app"
        assert event.is_frontmost is True
        assert event.requires_agi_processing is True
        assert event.data["app_name"] == "TestApp"
        assert event.data["bundle_id"] == "com.test.app"

    def test_create_window_focused(self):
        """Test window focused event creation."""
        event = MacOSEventFactory.create_window_focused(
            app_name="TestApp",
            window_id=54321,
            window_title="Test Window",
        )

        assert isinstance(event, WindowEvent)
        assert event.event_type == MacOSEventType.WINDOW_FOCUSED
        assert event.app_name == "TestApp"
        assert event.window_id == 54321
        assert event.window_title == "Test Window"
        assert event.is_focused is True
        assert event.data["app_name"] == "TestApp"
        assert event.data["window_id"] == 54321
        assert event.data["window_title"] == "Test Window"

    def test_create_space_changed(self):
        """Test space changed event creation."""
        event = MacOSEventFactory.create_space_changed(
            new_space_id=2,
            new_space_index=1,
            previous_space_id=1,
        )

        assert isinstance(event, SpaceEvent)
        assert event.event_type == MacOSEventType.SPACE_CHANGED
        assert event.space_id == 2
        assert event.space_index == 1
        assert event.previous_space_id == 1

    def test_create_notification_received(self):
        """Test notification received event creation."""
        event = MacOSEventFactory.create_notification_received(
            title="Test Title",
            body="Test Body",
            app_name="TestApp",
            bundle_id="com.test.app",
        )

        assert isinstance(event, NotificationEvent)
        assert event.event_type == MacOSEventType.NOTIFICATION_RECEIVED
        assert event.title == "Test Title"
        assert event.body == "Test Body"
        assert event.app_name == "TestApp"
        assert event.bundle_id == "com.test.app"
        assert event.priority == MacOSEventPriority.HIGH
        assert event.requires_agi_processing is True

    def test_create_screen_locked(self):
        """Test screen locked event creation."""
        event = MacOSEventFactory.create_screen_locked()

        assert isinstance(event, SystemStateEvent)
        assert event.event_type == MacOSEventType.SCREEN_LOCKED
        assert event.state_type == "screen_locked"
        assert event.priority == MacOSEventPriority.HIGH

    def test_create_screen_unlocked(self):
        """Test screen unlocked event creation."""
        event = MacOSEventFactory.create_screen_unlocked()

        assert isinstance(event, SystemStateEvent)
        assert event.event_type == MacOSEventType.SCREEN_UNLOCKED
        assert event.state_type == "screen_unlocked"
        assert event.priority == MacOSEventPriority.HIGH

    def test_create_file_modified(self):
        """Test file modified event creation."""
        event = MacOSEventFactory.create_file_modified(path="/test/file.txt")

        assert isinstance(event, FileSystemEvent)
        assert event.event_type == MacOSEventType.FILE_MODIFIED
        assert event.path == "/test/file.txt"

    def test_create_meeting_upcoming(self):
        """Test meeting upcoming event creation."""
        event = MacOSEventFactory.create_meeting_upcoming(
            title="Team Meeting",
            minutes_until_start=5,
            calendar_name="Work Calendar",
        )

        assert isinstance(event, CalendarEvent)
        assert event.event_type == MacOSEventType.CALENDAR_EVENT_UPCOMING
        assert event.title == "Team Meeting"
        assert event.minutes_until_start == 5
        assert event.calendar_name == "Work Calendar"
        assert event.priority == MacOSEventPriority.URGENT

    def test_create_permission_changed(self):
        """Test permission changed event creation."""
        event = MacOSEventFactory.create_permission_changed(
            permission_type="accessibility",
            status="granted",
            previous_status="not_determined",
        )

        assert isinstance(event, PermissionEvent)
        assert event.event_type == MacOSEventType.PERMISSION_GRANTED
        assert event.permission_type == "accessibility"
        assert event.status == "granted"
        assert event.previous_status == "not_determined"
        assert event.priority == MacOSEventPriority.HIGH


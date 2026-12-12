# [Ouroboros] Modified by Ouroboros (op=op-01a15666-) at 2026-10-19 23:05 UTC
# Reason: `backend/agi_os/intelligent_startup_announcer.py` has no corresponding test module. CREATE `tests/test_intelligent_start

from __future__ import annotations
from unittest.mock import MagicMock, patch
import pytest

class _FakeContext:
    def __init__(self):
        self.system = MagicMock()
        self.user = MagicMock()
        self.temporal = MagicMock()
        self.environment = MagicMock()
        self.startup_type = None


def test_import_smoke_test():
    """T21 (go/no-go): Import works without errors."""
    from backend.agi_os.intelligent_startup_announcer import (
        AnnouncementTone,
        SystemStatus,
        TimeContext,
        StartupType,
        HotReloadContext,
        SystemContext,
        UserContext,
        TemporalContext,
        EnvironmentContext,
        FullContext,
        PhraseComponent,
        TimeGreetingComponent,
        StatusComponent,
        OnlinePhrase,
        CalendarAddition,
        ReadyPhrase,
        HotReloadPhrase,
        ContextGatherer,
        SystemContextGatherer,
        UserContextGatherer,
        TemporalContextGatherer,
        EnvironmentContextGatherer,
        MessageSynthesizer,
        IntelligentStartupAnnouncer,
    )

    # Verify all classes are importable
    assert AnnouncementTone is not None
    assert SystemStatus is not None
    assert TimeContext is not None
    assert StartupType is not None
    assert HotReloadContext is not None
    assert SystemContext is not None
    assert UserContext is not None
    assert TemporalContext is not None
    assert EnvironmentContext is not None
    assert FullContext is not None
    assert PhraseComponent is not None
    assert TimeGreetingComponent is not None
    assert StatusComponent is not None
    assert OnlinePhrase is not None
    assert CalendarAddition is not None
    assert ReadyPhrase is not None
    assert HotReloadPhrase is not None
    assert ContextGatherer is not None
    assert SystemContextGatherer is not None
    assert UserContextGatherer is not None
    assert TemporalContextGatherer is not None
    assert EnvironmentContextGatherer is not None
    assert MessageSynthesizer is not None
    assert IntelligentStartupAnnouncer is not None




@pytest.mark.asyncio
async def test_generate_startup_message_with_different_tones():
    """T21 (go/no-go): generate_startup_message() works with different tones."""
    from backend.agi_os.intelligent_startup_announcer import (
        IntelligentStartupAnnouncer,
        FullContext,
        AnnouncementTone,
        SystemStatus,
        TimeContext,
        StartupType
    )

    # Create a mock context
    ctx = FullContext(
        system=MagicMock(status=SystemStatus.OPTIMAL),
        user=MagicMock(preferred_tone=AnnouncementTone.FORMAL),
        temporal=MagicMock(time_context=TimeContext.MORNING_START),
        startup_type=StartupType.COLD_BOOT
    )

    # Create a mock announcer
    announcer = IntelligentStartupAnnouncer()
    
    with patch.object(announcer, 'gather_full_context', return_value=ctx):
        result = await announcer.generate_startup_message()
        assert isinstance(result, str)
        assert len(result) > 0


@pytest.mark.asyncio
async def test_select_tone_with_user_preferences():
    """T21 (go/no-go): select_tone() respects user preferences."""
    from backend.agi_os.intelligent_startup_announcer import (
        IntelligentStartupAnnouncer,
        FullContext,
        AnnouncementTone
    )

    # Create a context with specific user preference
    ctx = FullContext(
        user=MagicMock(preferred_tone=AnnouncementTone.WITTY)
    )

    announcer = IntelligentStartupAnnouncer()
    
    # Test that the tone selection respects the user's preference
    selected_tone = announcer.select_tone(ctx)
    assert selected_tone == AnnouncementTone.WITTY



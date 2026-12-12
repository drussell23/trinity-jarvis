# [Ouroboros] Modified by Ouroboros (op=op-01a13474-) at 2026-10-13 08:52 UTC
# Reason: [auto] uncovered_module: test_voice_profile_sanitizer.py  `backend/voice/voice_profile_sanitizer.py` has no correspondin

from __future__ import annotations
import asyncio
import json
import logging
import os
import sqlite3
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from backend.voice.voice_profile_sanitizer import (
    SanitizationReport,
    VoiceProfileSanitizer,
    default_profile_db_path,
    sanitize_voice_profiles,
    sanitize_at_boot,
)

# Test the import smoke test first

def test_import_smoke_test() -> None:
    """Verify that all expected imports work correctly."""
    assert SanitizationReport is not None
    assert VoiceProfileSanitizer is not None
    assert default_profile_db_path is not None
    assert sanitize_voice_profiles is not None
    assert sanitize_at_boot is not None




class _FakeValidator:
    """A fake validator for testing."""
    def check(self, name: str, value: float) -> None:
        # Simulate a violation for testing purposes
        if value > 1000.0:
            from backend.voice.biological_bounds import Violation
            return Violation(name=name, bound=None, actual=value)
        return None


class _FakeValidatorWithBounds:
    """A fake validator that returns specific bounds for testing."""
    def check(self, name: str, value: float) -> None:
        # Simulate a violation for testing purposes
        if name == 'formant_f1_hz' and value < 150.0:
            from backend.voice.biological_bounds import Violation, Bound
            return Violation(name=name, bound=Bound(name='formant_f1_hz', low=150.0, high=1200.0, unit='Hz', why='test'), actual=value)
        elif name == 'speaking_rate_wpm' and value > 300.0:
            from backend.voice.biological_bounds import Violation, Bound
            return Violation(name=name, bound=Bound(name='speaking_rate_wpm', low=40.0, high=300.0, unit='wpm', why='test'), actual=value)
        return None






def test_the_boot_sweep_can_be_switched_off(tmp_path) -> None:
    """JARVIS_VOICE_PROFILE_SANITIZE_ENABLED=false: nothing is read or written."""
    with patch.dict(os.environ, {'JARVIS_VOICE_PROFILE_SANITIZE_ENABLED': 'false'}):
        assert asyncio.run(sanitize_at_boot(tmp_path / "profiles.db")) is None


def test_voice_profile_sanitizer_run() -> None:
    """Test the core sanitizer run method with mocked database."""
    # Test with non-existent database
    sanitizer = VoiceProfileSanitizer(db_path='/non/existent/path.db')
    report = sanitizer.run()
    assert report.skipped_reason is not None
    assert 'no database' in report.skipped_reason




def test_embedding_is_unusable() -> None:
    """Test the _embedding_is_unusable method."""
    sanitizer = VoiceProfileSanitizer()
    
    # Test with no embedding column
    assert sanitizer._embedding_is_unusable({}, []) is False
    
    # Test with None embedding
    assert sanitizer._embedding_is_unusable({'voiceprint_embedding': None}, ['voiceprint_embedding']) is True
    
    # Test with empty bytes
    assert sanitizer._embedding_is_unusable({'voiceprint_embedding': b''}, ['voiceprint_embedding']) is True
    
    # Test with valid embedding
    assert sanitizer._embedding_is_unusable({'voiceprint_embedding': b'valid'}, ['voiceprint_embedding']) is False




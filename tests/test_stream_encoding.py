# [Ouroboros] Modified by Ouroboros (op=op-01a16a53-) at 2026-10-23 19:55 UTC
# Reason: `backend/core/ouroboros/ui/stream_encoding.py` has no corresponding test module. CREATE `tests/test_stream_encoding.py` 

from __future__ import annotations
from unittest.mock import MagicMock, patch

import pytest

from backend.core.ouroboros.ui.stream_encoding import (
    ensure_glyph_capable_streams,
    stream_can_carry_glyphs,
)


def test_import_smoke_test():
    """Verify the module imports without error."""
    assert stream_can_carry_glyphs is not None
    assert ensure_glyph_capable_streams is not None


class TestStreamCanCarryGlyphs:
    def test_with_none_stream(self):
        """A stream with no encoding attribute should be treated as capable."""
        assert stream_can_carry_glyphs(None) is True

    def test_with_stream_without_encoding(self):
        """A stream without encoding should be treated as capable."""
        stream = MagicMock()
        delattr(stream, 'encoding')
        assert stream_can_carry_glyphs(stream) is True

    def test_with_capable_stream(self):
        """A stream that can encode the probe glyphs should return True."""
        stream = MagicMock()
        stream.encoding = 'utf-8'
        # Mock _probe to return a string that can be encoded in utf-8
        with patch("backend.core.ouroboros.ui.stream_encoding._probe", return_value="●⎿💭-."):
            assert stream_can_carry_glyphs(stream) is True

    def test_with_incapable_stream(self):
        """A stream that cannot encode the probe glyphs should return False."""
        stream = MagicMock()
        stream.encoding = 'ascii'
        # Mock _probe to return a string with unicode characters
        with patch("backend.core.ouroboros.ui.stream_encoding._probe", return_value="●⎿💭-."):
            assert stream_can_carry_glyphs(stream) is False

    def test_with_exception_during_encoding_check(self):
        """An exception during encoding check should return True."""
        stream = MagicMock()
        stream.encoding = 'utf-8'
        # Mock _probe to raise an exception
        with patch("backend.core.ouroboros.ui.stream_encoding._probe", side_effect=Exception()):
            assert stream_can_carry_glyphs(stream) is True


class TestEnsureGlyphCapableStreams:
    def test_with_none_streams(self):
        """Should handle None streams gracefully."""
        result = ensure_glyph_capable_streams(None)
        assert result == []

    def test_with_capable_streams(self):
        """Should not reconfigure streams that can already carry glyphs."""
        stdout_mock = MagicMock()
        stdout_mock.encoding = 'utf-8'
        stderr_mock = MagicMock()
        stderr_mock.encoding = 'utf-8'
        
        with patch("backend.core.ouroboros.ui.stream_encoding._probe", return_value="●⎿💭-."):
            result = ensure_glyph_capable_streams([("stdout", stdout_mock), ("stderr", stderr_mock)])
        assert result == []

    def test_with_incapable_streams(self):
        """Should reconfigure streams that cannot carry glyphs."""
        stdout_mock = MagicMock()
        stdout_mock.encoding = 'ascii'
        # Mock reconfigure method
        stdout_mock.reconfigure = MagicMock()
        
        stderr_mock = MagicMock()
        stderr_mock.encoding = 'ascii'
        stderr_mock.reconfigure = MagicMock()
        
        with patch("backend.core.ouroboros.ui.stream_encoding._probe", return_value="●⎿💭-."):
            result = ensure_glyph_capable_streams([("stdout", stdout_mock), ("stderr", stderr_mock)])
        
        assert len(result) == 2
        assert stdout_mock.reconfigure.called
        assert stderr_mock.reconfigure.called

    def test_with_stream_without_reconfigure(self):
        """Should skip streams without reconfigure method."""
        stdout_mock = MagicMock()
        stdout_mock.encoding = 'ascii'
        # No reconfigure method
        delattr(stdout_mock, 'reconfigure')
        
        with patch("backend.core.ouroboros.ui.stream_encoding._probe", return_value="●⎿💭-."):
            result = ensure_glyph_capable_streams([("stdout", stdout_mock)])
        
        assert result == []
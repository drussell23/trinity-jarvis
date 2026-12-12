# [Ouroboros] Modified by Ouroboros (op=op-01a16a44-) at 2026-10-23 19:39 UTC
# Reason: `backend/core/ouroboros/aegis/ledger_hygiene.py` has no corresponding test module. CREATE `tests/test_ledger_hygiene.py`

import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from backend.core.ouroboros.aegis.ledger_hygiene import (
    HygieneResult,
    _hygiene_enabled,
    _prune_old_backups,
    rotate_aegis_wal_for_battle_test,
)

class TestHygieneResult:
    def test_result_fields(self):
        """HygieneResult has all required fields."""
        result = HygieneResult(
            ok=True,
            skipped=True,
            rotated_path="/path/to/wal.bak-test",
            lock_removed=True,
            pruned_count=2,
            detail="test session",
        )
        assert result.ok is True
        assert result.skipped is True
        assert result.rotated_path == "/path/to/wal.bak-test"
        assert result.lock_removed is True
        assert result.pruned_count == 2
        assert result.detail == "test session"


class TestHygieneEnabled:
    def test_enabled_default_true(self):
        """Default behavior is enabled when env var not set."""
        with patch.dict(os.environ, clear=True):
            assert _hygiene_enabled() is True

    def test_enabled_explicit_false(self):
        """Returns False when explicitly set to false (case insensitive)."""
        for val in ["false", "0", "no", "off"]:
            with patch.dict(os.environ, {"JARVIS_AEGIS_BATTLE_TEST_HYGIENE_ENABLED": val}):
                assert _hygiene_enabled() is False

    def test_enabled_explicit_true(self):
        """Returns True when explicitly set to true (case insensitive)."""
        for val in ["true", "1", "yes", "on"]:
            with patch.dict(os.environ, {"JARVIS_AEGIS_BATTLE_TEST_HYGIENE_ENABLED": val}):
                assert _hygiene_enabled() is True


class TestPruneOldBackups:
    @patch("backend.core.ouroboros.aegis.ledger_hygiene.logger")
    def test_prune_no_backups(self, mock_logger):
        """No backups to prune when max_backups <= 0."""
        with patch("pathlib.Path.glob") as mock_glob:
            mock_glob.return_value = []
            result = _prune_old_backups(Path("/tmp/test.wal"), -1)
            assert result == 0
            mock_logger.warning.assert_not_called()

    @patch("backend.core.ouroboros.aegis.ledger_hygiene.logger")
    def test_prune_no_files(self, mock_logger):
        """No backups to prune when count is below cap."""
        with patch("pathlib.Path.glob") as mock_glob:
            mock_glob.return_value = [Path("/tmp/test.wal.bak-1"), Path("/tmp/test.wal.bak-2")]
            result = _prune_old_backups(Path("/tmp/test.wal"), 5)
            assert result == 0
            mock_logger.warning.assert_not_called()

    @patch("backend.core.ouroboros.aegis.ledger_hygiene.logger")
    def test_prune_some_files(self, mock_logger):
        """Prunes excess backups."""
        with patch("pathlib.Path.glob") as mock_glob:
            mock_glob.return_value = [
                Path("/tmp/test.wal.bak-1"),  # oldest
                Path("/tmp/test.wal.bak-2"),
                Path("/tmp/test.wal.bak-3"),
                Path("/tmp/test.wal.bak-4"),  # newest
            ]
            with patch.object(Path, "stat") as mock_stat:
                mock_stat.side_effect = [
                    MagicMock(st_mtime=100),  # oldest first
                    MagicMock(st_mtime=200),
                    MagicMock(st_mtime=300),
                    MagicMock(st_mtime=400),
                ]
                with patch.object(Path, "unlink") as mock_unlink:
                    result = _prune_old_backups(Path("/tmp/test.wal"), 2)
                    assert result == 2
                    # Should unlink the first two (oldest) backups
                    assert mock_unlink.call_count == 2
                    mock_logger.warning.assert_not_called()

    @patch("backend.core.ouroboros.aegis.ledger_hygiene.logger")
    def test_prune_with_exception(self, mock_logger):
        """Handles OSError during unlink."""
        with patch("pathlib.Path.glob") as mock_glob:
            mock_glob.return_value = [
                Path("/tmp/test.wal.bak-1"),  # oldest
                Path("/tmp/test.wal.bak-2"),
            ]
            with patch.object(Path, "stat") as mock_stat:
                mock_stat.side_effect = [
                    MagicMock(st_mtime=100),
                    MagicMock(st_mtime=200),
                ]
                with patch.object(Path, "unlink") as mock_unlink:
                    mock_unlink.side_effect = OSError("Permission denied")
                    result = _prune_old_backups(Path("/tmp/test.wal"), 1)
                    assert result == 0
                    # Should log the error but not raise
                    mock_logger.warning.assert_called_once()


class TestRotateAegisWalForBattleTest:
    @patch("backend.core.ouroboros.aegis.ledger_hygiene._hygiene_enabled")
    def test_rotation_skipped_when_disabled(self, mock_enabled):
        """Returns skipped result when hygiene is disabled."""
        mock_enabled.return_value = False
        with patch("pathlib.Path.exists", return_value=False):
            result = rotate_aegis_wal_for_battle_test(session_tag="test")
            assert result.ok is True
            assert result.skipped is True
            assert result.rotated_path is None
            assert result.lock_removed is False
            assert result.pruned_count == 0
            assert "JARVIS_AEGIS_BATTLE_TEST_HYGIENE_ENABLED=false" in result.detail

    @patch("backend.core.ouroboros.aegis.ledger_hygiene._hygiene_enabled")
    def test_rotation_no_wal_no_lock(self, mock_enabled):
        """Handles case when neither WAL nor lock exist."""
        mock_enabled.return_value = True
        with patch("pathlib.Path.exists", return_value=False):
            result = rotate_aegis_wal_for_battle_test(session_tag="test")
            assert result.ok is True
            assert result.skipped is False
            assert result.rotated_path is None
            assert result.lock_removed is False
            assert result.pruned_count == 0





# [Ouroboros] Modified by Ouroboros (op=op-01a16a0e-) at 2026-10-23 18:42 UTC
# Reason: `backend/core/ouroboros/cli/ov.py` has no corresponding test module. CREATE `tests/test_ov.py` containing focused tests 

from __future__ import annotations
import asyncio
import os
import sys
from unittest.mock import patch, MagicMock

current_dir = os.path.dirname(os.path.abspath(__file__))
parent_dir = os.path.dirname(current_dir)
sys.path.insert(0, parent_dir)

from backend.core.ouroboros.cli.ov import (
    resolve_version,
    version_line,
    audio_alias_families,
    client_verbs,
    resolve,
    Invocation,
    arm_sentinel,
    arm_production_soak,
    sentinel_is_armed,
    status_digest,
)


def test_import_smoke():
    """Ensure the module imports without errors."""
    assert callable(resolve_version)
    assert callable(version_line)
    assert callable(audio_alias_families)
    assert callable(client_verbs)
    assert callable(resolve)
    assert callable(arm_sentinel)
    assert callable(arm_production_soak)
    assert callable(sentinel_is_armed)
    assert callable(status_digest)


def test_resolve_version_success():
    """Test successful version resolution."""
    with patch("importlib.metadata.version") as mock_version:
        mock_version.return_value = "1.2.3"
        assert resolve_version() == "1.2.3"


def test_resolve_version_fallback_toml():
    """Test version resolution falls back to pyproject.toml."""
    with patch("importlib.metadata.version") as mock_version:
        mock_version.side_effect = Exception("Not found")
        with patch("tomllib.loads") as mock_loads:
            mock_loads.return_value = {"project": {"version": "4.5.6"}}
            with patch("pathlib.Path.read_text") as mock_read:
                mock_read.return_value = "[project]\nversion = \"4.5.6\""
                assert resolve_version() == "4.5.6"


def test_resolve_version_fallback_unknown():
    """Test version resolution falls back to unknown."""
    with patch("importlib.metadata.version") as mock_version:
        mock_version.side_effect = Exception("Not found")
        with patch("tomllib.loads") as mock_loads:
            mock_loads.side_effect = Exception("No pyproject.toml")
            assert resolve_version() == "0.0.0+unknown"


def test_version_line():
    """Test version line generation."""
    with patch("backend.core.ouroboros.cli.ov.resolve_version") as mock_version:
        mock_version.return_value = "1.2.3"
        result = version_line()
        assert result == "ov 1.2.3 “unchained” — ouroboros + venom"


def test_audio_alias_families():
    """Test audio alias families generation."""
    result = audio_alias_families()
    assert isinstance(result, dict)


def test_client_verbs():
    """Test client verbs generation."""
    result = client_verbs()
    assert isinstance(result, dict)
    # Should contain at least the core verbs
    assert "wake" in result
    assert "sleep" in result
    assert "deck" in result
    assert "tasks" in result
    assert "keys" in result
    assert "detach" in result


def test_resolve_help():
    """Test resolve with help tokens."""
    result = resolve(["--help"])
    assert result.action == "help"


def test_resolve_version():
    """Test resolve with version tokens."""
    result = resolve(["--version"])
    assert result.action == "version"


def test_resolve_cockpit_default():
    """Test resolve default to cockpit."""
    result = resolve([])
    assert result.action == "cockpit"


def test_resolve_run():
    """Test resolve with run verb."""
    result = resolve(["run"])
    assert result.action == "headless"


def test_resolve_daemon():
    """Test resolve with daemon verb."""
    result = resolve(["daemon"])
    assert result.action == "headless"


def test_resolve_status():
    """Test resolve with status verb."""
    result = resolve(["status"])
    assert result.action == "status"


def test_resolve_attach():
    """Test resolve with attach verb."""
    result = resolve(["attach"])
    assert result.action == "attach"


def test_arm_sentinel_true():
    """Test arm_sentinel when sentinel is enabled."""
    with patch.dict(os.environ, {"SENTINEL_ARMED": "1"}):
        assert arm_sentinel() is True




def test_arm_production_soak_true():
    """Test arm_production_soak when enabled."""
    with patch.dict(os.environ, {"PRODUCTION_SOAK": "1"}):
        assert arm_production_soak() is True




def test_sentinel_is_armed_true():
    """Test sentinel_is_armed when both flags are enabled."""
    with patch.dict(os.environ, {"SENTINEL_ARMED": "1", "PRODUCTION_SOAK": "1"}):
        assert sentinel_is_armed() is True




def test_status_digest_success():
    """Test status digest generation."""
    def mock_provider():
        return "Mock status"
    result = status_digest(mock_provider)
    assert result == "Mock status"


def test_status_digest_fallback():
    """Test status digest fallback when provider fails."""
    def mock_provider():
        raise Exception("Error")
    result = status_digest(mock_provider)
    assert result == "ov -- status unavailable"

# [Ouroboros] Modified by Ouroboros (op=op-01a16d48-) at 2026-10-24 09:42 UTC
# Reason: `backend/display/tv_monitor_config.py` has no corresponding test module. CREATE `tests/test_tv_monitor_config.py` contai

#
# TV Monitor Configuration Tests
# ==============================
#
# Tests for backend/display/tv_monitor_config.py
#
import os
from unittest.mock import patch

import pytest

from backend.display.tv_monitor_config import TVMonitorConfig


class TestTVMonitorConfigDefaults:
    def test_defaults(self):
        cfg = TVMonitorConfig()
        assert cfg.display_name == "Living Room TV"
        assert cfg.check_interval_seconds == 10.0
        assert cfg.enabled is True
        assert cfg.default_connection_mode == "extend"
        assert cfg.auto_prompt is True
        assert cfg.enable_voice_prompts is True
        assert cfg.voice_name == "Daniel"
        assert cfg.voice_rate == 180
        assert cfg.prompt_timeout_seconds == 30.0
        assert cfg.prompt_cooldown_minutes == 60
        assert cfg.use_applescript_detection is True
        assert cfg.use_core_graphics_fallback is True
        assert cfg.applescript_timeout_seconds == 5.0
        assert cfg.require_permissions_check is True
        assert cfg.debug_mode is False
        assert cfg.log_detection_attempts is False
        assert cfg.additional_displays == []


class TestTVMonitorConfigEnvOverride:
    def test_env_override(self, monkeypatch):
        monkeypatch.setenv("TV_DISPLAY_NAME", "Bedroom TV")
        monkeypatch.setenv("TV_CHECK_INTERVAL", "15.0")
        monkeypatch.setenv("TV_MONITOR_ENABLED", "false")
        monkeypatch.setenv("TV_CONNECTION_MODE", "mirror")
        monkeypatch.setenv("TV_AUTO_PROMPT", "false")
        monkeypatch.setenv("TV_VOICE_PROMPTS", "false")
        monkeypatch.setenv("TV_VOICE_NAME", "Alex")
        monkeypatch.setenv("TV_VOICE_RATE", "200")
        monkeypatch.setenv("TV_PROMPT_TIMEOUT", "45.0")
        monkeypatch.setenv("TV_PROMPT_COOLDOWN", "90")
        monkeypatch.setenv("TV_USE_APPLESCRIPT", "false")
        monkeypatch.setenv("TV_USE_CORE_GRAPHICS", "false")
        monkeypatch.setenv("TV_APPLESCRIPT_TIMEOUT", "7.0")
        monkeypatch.setenv("TV_REQUIRE_PERMISSIONS", "false")
        monkeypatch.setenv("TV_DEBUG", "true")
        monkeypatch.setenv("TV_LOG_DETECTION", "true")

        cfg = TVMonitorConfig.from_env()

        assert cfg.display_name == "Bedroom TV"
        assert cfg.check_interval_seconds == 15.0
        assert cfg.enabled is False
        assert cfg.default_connection_mode == "mirror"
        assert cfg.auto_prompt is False
        assert cfg.enable_voice_prompts is False
        assert cfg.voice_name == "Alex"
        assert cfg.voice_rate == 200
        assert cfg.prompt_timeout_seconds == 45.0
        assert cfg.prompt_cooldown_minutes == 90
        assert cfg.use_applescript_detection is False
        assert cfg.use_core_graphics_fallback is False
        assert cfg.applescript_timeout_seconds == 7.0
        assert cfg.require_permissions_check is False
        assert cfg.debug_mode is True
        assert cfg.log_detection_attempts is True

    def test_env_override_additional_displays(self, monkeypatch):
        monkeypatch.setenv("TV_ADDITIONAL_DISPLAYS", "Display 1, Display 2, Display 3")

        cfg = TVMonitorConfig.from_env()

        assert cfg.additional_displays == ["Display 1", "Display 2", "Display 3"]

    def test_env_override_additional_displays_empty(self, monkeypatch):
        monkeypatch.setenv("TV_ADDITIONAL_DISPLAYS", "")

        cfg = TVMonitorConfig.from_env()

        assert cfg.additional_displays == []


class TestTVMonitorConfigBooleanParsing:
    """Verify all documented truthy and falsy string values are handled."""


    @pytest.mark.parametrize("value", ["false", "False", "FALSE", "0", "no"])
    def test_falsy_values(self, monkeypatch, value):
        monkeypatch.setenv("TV_MONITOR_ENABLED", value)
        cfg = TVMonitorConfig.from_env()
        assert cfg.enabled is False




class TestTVMonitorConfigAdditionalDisplays:
    def test_get_all_monitored_displays(self):
        cfg = TVMonitorConfig()
        displays = cfg.get_all_monitored_displays()
        assert displays == [cfg.display_name]

    def test_get_all_monitored_displays_with_additional(self):
        cfg = TVMonitorConfig()
        cfg.additional_displays = ["Display 1", "Display 2"]
        displays = cfg.get_all_monitored_displays()
        assert displays == [cfg.display_name, "Display 1", "Display 2"]

    def test_to_dict(self):
        cfg = TVMonitorConfig()
        cfg.additional_displays = ["Extra Display"]
        result = cfg.to_dict()
        expected_keys = [
            "display_name",
            "check_interval_seconds",
            "enabled",
            "default_connection_mode",
            "auto_prompt",
            "enable_voice_prompts",
            "voice_name",
            "voice_rate",
            "prompt_timeout_seconds",
            "prompt_cooldown_minutes",
            "use_applescript_detection",
            "use_core_graphics_fallback",
            "applescript_timeout_seconds",
            "require_permissions_check",
            "debug_mode",
            "log_detection_attempts",
            "additional_displays",
            "all_monitored_displays"
        ]
        assert all(key in result for key in expected_keys)
        assert result["all_monitored_displays"] == [cfg.display_name, "Extra Display"]
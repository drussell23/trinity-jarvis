# [Ouroboros] Modified by Ouroboros (op=op-01a16a38-) at 2026-10-23 19:26 UTC
# Reason: `backend/core/ouroboros/plugins/plugin_base.py` has no corresponding test module. CREATE `tests/test_plugin_base.py` con

from __future__ import annotations
import pytest
from unittest.mock import MagicMock, AsyncMock
from backend.core.ouroboros.plugins.plugin_base import (
    PluginType,
    PluginContext,
    Plugin,
    SensorPluginSignal,
    SensorPlugin,
    GatePlugin,
    ReplCommandPlugin,
)

class _FakePlugin(Plugin):
    pass

class _FakeSensorPlugin(SensorPlugin):
    pass

class _FakeGatePlugin(GatePlugin):
    pattern_name = "test_pattern"
    severity = "soft"
    
    def inspect(self, *, file_path: str, old_content: str, new_content: str) -> None:
        return None

class _FakeReplCommandPlugin(ReplCommandPlugin):
    command_name = "test_command"
    summary = "A test command"
    
    async def run(self, args: str) -> str:
        return "test output"


def test_plugin_type_enum_values():
    expected = {"sensor", "gate", "repl"}
    actual = {k.value for k in PluginType}
    assert actual == expected




def test_plugin_base_properties():
    mock_emit_info = MagicMock()
    mock_submit_intent = AsyncMock()
    ctx = PluginContext(
        plugin_name="test_plugin",
        plugin_dir="/tmp/test_plugin",
        repo_root="/tmp/repo",
        emit_info=mock_emit_info,
        submit_intent=mock_submit_intent,
    )
    plugin = _FakePlugin(context=ctx)
    assert plugin.context is ctx
    assert plugin.name == "test_plugin"




def test_sensor_plugin_signal_dataclass():
    signal = SensorPluginSignal(
        description="test signal",
        target_files=("file1.py", "file2.py"),
        urgency="high",
        evidence={"key": "value"},
    )
    assert signal.description == "test signal"
    assert signal.target_files == ("file1.py", "file2.py")
    assert signal.urgency == "high"
    assert signal.evidence == {"key": "value"}









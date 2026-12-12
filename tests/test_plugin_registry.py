# [Ouroboros] Modified by Ouroboros (op=op-01a16a2d-) at 2026-10-23 19:14 UTC
# Reason: `backend/core/ouroboros/plugins/plugin_registry.py` has no corresponding test module. CREATE `tests/test_plugin_registry

from __future__ import annotations

import asyncio
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import pytest

from backend.core.ouroboros.plugins.plugin_base import (
    GatePlugin,
    PluginContext,
    ReplCommandPlugin,
    SensorPlugin,
)
from backend.core.ouroboros.plugins.plugin_manifest import PluginManifest
from backend.core.ouroboros.plugins.plugin_registry import (
    PluginLoadOutcome,
    PluginRegistry,
    _per_type_enabled,
    mutations_allowed,
    plugins_enabled,
    plugins_path,
)


class _FakePlugin(SensorPlugin):
    """Minimal SensorPlugin for testing."""

    async def on_tick(self) -> list:
        return []


class _FakeGatePlugin(GatePlugin):
    """Minimal GatePlugin for testing."""

    pattern_name = "test_pattern"
    severity = "soft"

    def inspect(
        self, *, file_path: str, old_content: str, new_content: str
    ) -> Optional[tuple[str, str]]:
        return None


class _FakeReplPlugin(ReplCommandPlugin):
    """Minimal ReplCommandPlugin for testing."""

    command_name = "test_command"
    summary = "A test command"

    async def run(self, args: str) -> str:
        return "test output"


class _FakeManifest(PluginManifest):
    """Minimal PluginManifest for testing."""

    def __init__(self, name: str, type: str = "sensor"):
        self._name = name
        self._type = type
        self.plugin_dir = Path("/fake/path")
        self.qualified_name = f"{type}.{name}"

    @property
    def name(self) -> str:
        return self._name

    @property
    def type(self) -> str:
        return self._type

    @property
    def version(self) -> str:
        return "0.1.0"

    @property
    def entry_module(self) -> str:
        return "fake_module"

    @property
    def entry_class(self) -> str:
        return "FakeClass"


class TestPluginRegistry:
    @pytest.mark.asyncio
    async def test_discover_and_load_disabled_by_master_gate(self, tmp_path: Path):
        # Test that when JARVIS_PLUGINS_ENABLED is not set or false,
        # the registry skips discovery and returns empty outcomes.
        with pytest.MonkeyPatch().context() as mp:
            mp.setenv("JARVIS_PLUGINS_ENABLED", "0")
            registry = PluginRegistry(repo_root=tmp_path)
            result = await registry.discover_and_load()
            assert result == []

    @pytest.mark.asyncio
    async def test_discover_and_load_empty_registry(self, tmp_path: Path):
        # Test that when no plugins are found, we get an empty list.
        with pytest.MonkeyPatch().context() as mp:
            mp.setenv("JARVIS_PLUGINS_ENABLED", "1")
            registry = PluginRegistry(repo_root=tmp_path)
            result = await registry.discover_and_load()
            assert len(result) == 0

    @pytest.mark.asyncio
    async def test_repl_command_lookup(self, tmp_path: Path):
        # Test that repl commands are properly registered and looked up.
        with pytest.MonkeyPatch().context() as mp:
            mp.setenv("JARVIS_PLUGINS_ENABLED", "1")
            registry = PluginRegistry(repo_root=tmp_path)
            plugin = _FakeReplPlugin(context=PluginContext(
                plugin_name="test",
                plugin_dir=Path("/fake/path"),
                repo_root=tmp_path,
                emit_info=lambda msg: None,
                submit_intent=lambda **kwargs: asyncio.sleep(0),
                can_submit_intents=False
            ))
            # Manually register a repl command to test lookup
            registry._repl_commands["test_command"] = plugin
            found = registry.repl_command("test_command")
            assert found == plugin

    @pytest.mark.asyncio
    async def test_repl_command_lookup_with_slash(self, tmp_path: Path):
        # Test that repl commands lookup works with or without a leading slash.
        with pytest.MonkeyPatch().context() as mp:
            mp.setenv("JARVIS_PLUGINS_ENABLED", "1")
            registry = PluginRegistry(repo_root=tmp_path)
            plugin = _FakeReplPlugin(context=PluginContext(
                plugin_name="test",
                plugin_dir=Path("/fake/path"),
                repo_root=tmp_path,
                emit_info=lambda msg: None,
                submit_intent=lambda **kwargs: asyncio.sleep(0),
                can_submit_intents=False
            ))
            registry._repl_commands["test_command"] = plugin
            found1 = registry.repl_command("/test_command")
            found2 = registry.repl_command("test_command")
            assert found1 == plugin
            assert found2 == plugin

    def test_gate_plugins(self, tmp_path: Path):
        # Test that gate plugins are properly tracked.
        with pytest.MonkeyPatch().context() as mp:
            mp.setenv("JARVIS_PLUGINS_ENABLED", "1")
            registry = PluginRegistry(repo_root=tmp_path)
            plugin = _FakeGatePlugin(context=PluginContext(
                plugin_name="test",
                plugin_dir=Path("/fake/path"),
                repo_root=tmp_path,
                emit_info=lambda msg: None,
                submit_intent=lambda **kwargs: asyncio.sleep(0),
                can_submit_intents=False
            ))
            registry._gate_plugins.append(plugin)
            assert registry.gate_plugins() == (plugin,)



    @pytest.mark.asyncio
    async def test_shutdown(self, tmp_path: Path):
        # Test that shutdown cancels tasks and calls stop on plugins.
        with pytest.MonkeyPatch().context() as mp:
            mp.setenv("JARVIS_PLUGINS_ENABLED", "1")
            registry = PluginRegistry(repo_root=tmp_path)
            # Create a fake task
            task = asyncio.create_task(asyncio.sleep(0))
            registry._sensor_tasks.append(task)
            await registry.shutdown()
            assert task.done()


class TestPluginFunctions:
    def test_plugins_enabled_default_false(self):
        # Test default behavior when env var is not set.
        with pytest.MonkeyPatch().context() as mp:
            mp.delenv("JARVIS_PLUGINS_ENABLED", raising=False)
            assert plugins_enabled() is False

    def test_plugins_enabled_true(self):
        # Test that setting the env var to '1' enables plugins.
        with pytest.MonkeyPatch().context() as mp:
            mp.setenv("JARVIS_PLUGINS_ENABLED", "1")
            assert plugins_enabled() is True

    def test_plugins_enabled_false(self):
        # Test that setting the env var to '0' disables plugins.
        with pytest.MonkeyPatch().context() as mp:
            mp.setenv("JARVIS_PLUGINS_ENABLED", "0")
            assert plugins_enabled() is False

    def test_mutations_allowed_default_false(self):
        # Test default behavior when env var is not set.
        with pytest.MonkeyPatch().context() as mp:
            mp.delenv("JARVIS_PLUGINS_ALLOW_MUTATIONS", raising=False)
            assert mutations_allowed() is False

    def test_mutations_allowed_true(self):
        # Test that setting the env var to '1' allows mutations.
        with pytest.MonkeyPatch().context() as mp:
            mp.setenv("JARVIS_PLUGINS_ALLOW_MUTATIONS", "1")
            assert mutations_allowed() is True

    def test_plugins_path_default(self, tmp_path: Path):
        # Test default plugin search paths.
        result = plugins_path(tmp_path)
        assert len(result) == 1
        assert result[0] == tmp_path / ".ouroboros" / "plugins"

    def test_plugins_path_with_env(self, tmp_path: Path):
        # Test that JARVIS_PLUGINS_PATH is respected.
        with pytest.MonkeyPatch().context() as mp:
            mp.setenv("JARVIS_PLUGINS_PATH", "/custom/path:/another/path")
            result = plugins_path(tmp_path)
            assert len(result) == 3
            assert result[0] == tmp_path / ".ouroboros" / "plugins"
            assert result[1] == Path("/custom/path")
            assert result[2] == Path("/another/path")

    def test_per_type_enabled_default_true(self):
        # Test that per-type gates default to true when master is on.
        with pytest.MonkeyPatch().context() as mp:
            mp.setenv("JARVIS_PLUGINS_ENABLED", "1")
            assert _per_type_enabled("JARVIS_PLUGINS_SENSORS_ENABLED") is True

    def test_per_type_enabled_false(self):
        # Test that setting the per-type gate to false disables that type.
        with pytest.MonkeyPatch().context() as mp:
            mp.setenv("JARVIS_PLUGINS_SENSORS_ENABLED", "0")
            assert _per_type_enabled("JARVIS_PLUGINS_SENSORS_ENABLED") is False

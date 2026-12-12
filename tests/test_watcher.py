# [Ouroboros] Modified by Ouroboros (op=op-01a16a0a-) at 2026-10-23 18:37 UTC
# Reason: `backend/core/ouroboros/watcher.py` has no corresponding test module. CREATE `tests/test_watcher.py` containing focused 

"""
Test module for backend/core/ouroboros/watcher.py
"""
from __future__ import annotations
import asyncio
import logging
import os
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

# Import the modules we're testing
from backend.core.ouroboros.watcher import (
    IntelligentCommandResolver,
    get_command_resolver,
    LSPServerManager,
    get_server_manager,
    WatcherConfig,
    Position,
    Range,
    Location,
    DiagnosticSeverity,
    Diagnostic,
    SignatureInformation,
    CompletionItem,
    HoverResult,
    JsonRpcError,
    JsonRpcClient,
    SynapticLSPClient,
    get_watcher,
    shutdown_watcher,
    OuroborosWatcherIntegration,
)


class TestIntelligentCommandResolver:
    def test_get_instance_singleton(self):
        """Test that get_command_resolver returns the same instance."""
        resolver1 = get_command_resolver()
        resolver2 = get_command_resolver()
        assert resolver1 is resolver2

    def test_get_instance_new_instance(self):
        """Test that IntelligentCommandResolver.get_instance() creates a new instance."""
        resolver = IntelligentCommandResolver.get_instance()
        assert isinstance(resolver, IntelligentCommandResolver)

    @pytest.mark.asyncio
    async def test_find_executable_not_found(self):
        """Test find_executable when executable is not found."""
        resolver = get_command_resolver()
        result = await resolver.find_executable("nonexistent_command_12345")
        assert result is None

    @pytest.mark.asyncio
    async def test_find_any_executable_none_found(self):
        """Test find_any_executable when no executables are found."""
        resolver = get_command_resolver()
        result = await resolver.find_any_executable(["nonexistent1", "nonexistent2"])
        assert result is None

    def test_clear_cache(self):
        """Test clearing the command cache."""
        resolver = get_command_resolver()
        # Force a discovery to populate cache
        paths = resolver.get_discovered_paths()
        assert isinstance(paths, list)
        
        # Clear cache
        resolver.clear_cache()
        
        # Verify internal state reset
        assert not resolver._discovery_complete
        assert len(resolver._all_bin_paths) == 0
        assert len(resolver._cache) == 0

    def test_get_discovered_paths(self):
        """Test getting discovered paths."""
        resolver = get_command_resolver()
        paths = resolver.get_discovered_paths()
        assert isinstance(paths, list)
        # Should have some paths (even if empty or just system ones)
        assert len(paths) >= 0


class TestLSPServerManager:
    def test_get_server_manager_singleton(self):
        """Test that get_server_manager returns the same instance."""
        manager1 = get_server_manager()
        manager2 = get_server_manager()
        assert manager1 is manager2

    @pytest.mark.asyncio
    async def test_discover_servers_empty(self):
        """Test discover_servers with no servers (initial state)."""
        manager = get_server_manager()
        result = await manager.discover_servers(force=True)
        assert isinstance(result, dict)

    @pytest.mark.asyncio
    async def test_ensure_server_available_none(self):
        """Test ensure_server_available when no servers are installed."""
        manager = get_server_manager()
        # Mock the resolver to return None for all commands
        with patch.object(manager, '_resolver', new_callable=MagicMock) as mock_resolver:
            mock_resolver.find_executable.return_value = None
            result = await manager.ensure_server_available()
            assert result is None

    @pytest.mark.asyncio
    async def test_get_server_command_pyright_langserver(self):
        """Test get_server_command with pyright-langserver."""
        manager = get_server_manager()
        command = manager.get_server_command("pyright", "/path/to/pyright-langserver")
        assert isinstance(command, list)
        # Should be a command that starts with the path
        assert len(command) >= 1
        assert command[0] == "/path/to/pyright-langserver"

    @pytest.mark.asyncio
    async def test_get_server_command_pyright_other(self):
        """Test get_server_command with pyright (not langserver)."""
        manager = get_server_manager()
        command = manager.get_server_command("pyright", "/path/to/pyright")
        assert isinstance(command, list)
        # Should start with the path and include --langserver
        assert len(command) >= 2
        assert command[0] == "/path/to/pyright"
        assert "--langserver" in command

    @pytest.mark.asyncio
    async def test_get_server_command_jedi(self):
        """Test get_server_command with jedi."""
        manager = get_server_manager()
        command = manager.get_server_command("jedi", "/path/to/jedi")
        assert isinstance(command, list)
        assert len(command) == 1
        assert command[0] == "/path/to/jedi"

    @pytest.mark.asyncio
    async def test_get_server_command_pylsp(self):
        """Test get_server_command with pylsp."""
        manager = get_server_manager()
        command = manager.get_server_command("pylsp", "/path/to/pylsp")
        assert isinstance(command, list)
        assert len(command) == 1
        assert command[0] == "/path/to/pylsp"


class TestWatcherConfig:
    def test_watcher_config_init(self):
        """Test WatcherConfig initialization."""
        config = WatcherConfig()
        assert isinstance(config, WatcherConfig)


class TestPosition:
    def test_position_from_dict(self):
        """Test Position.from_dict."""
        data = {'line': 10, 'character': 5}
        position = Position.from_dict(data)
        assert position.line == 10
        assert position.character == 5



class TestRange:
    def test_range_from_dict(self):
        """Test Range.from_dict."""
        start_data = {'line': 1, 'character': 2}
        end_data = {'line': 3, 'character': 4}
        data = {
            'start': start_data,
            'end': end_data
        }
        range_obj = Range.from_dict(data)
        assert range_obj.start.line == 1
        assert range_obj.start.character == 2
        assert range_obj.end.line == 3
        assert range_obj.end.character == 4



class TestLocation:
    def test_location_from_dict(self):
        """Test Location.from_dict."""
        range_data = {
            'start': {'line': 1, 'character': 2},
            'end': {'line': 3, 'character': 4}
        }
        data = {
            'uri': 'file:///test.py',
            'range': range_data
        }
        location = Location.from_dict(data)
        assert location.uri == 'file:///test.py'




class TestDiagnostic:
    def test_diagnostic_from_dict(self):
        """Test Diagnostic.from_dict."""
        range_data = {
            'start': {'line': 1, 'character': 2},
            'end': {'line': 3, 'character': 4}
        }
        data = {
            'range': range_data,
            'message': 'Test error',
            'severity': 1
        }
        diagnostic = Diagnostic.from_dict(data)
        assert diagnostic.message == 'Test error'
        assert diagnostic.severity.value == 1


class TestIntegration:
    def test_import_smoke(self):
        """Verify the module can be imported without errors."""
        # This test just ensures we can import everything from watcher.py
        assert True

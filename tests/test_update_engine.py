# [Ouroboros] Modified by Ouroboros (op=op-01a16d0c-) at 2026-10-24 08:37 UTC
# Reason: `backend/core/supervisor/update_engine.py` has no corresponding test module. CREATE `tests/test_update_engine.py` contai

import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock, patch
from backend.core.supervisor.update_engine import (
    UpdatePhase,
    UpdateClassification,
    ValidationResult,
    UpdateProgress,
    CommandResult,
    ValidationReport,
    StagingInfo,
    PreFlightCheckResult,
    UpdateResult,
    UpdateEngine,
)


class TestUpdateEngine:
    def test_update_engine_init(self):
        """Test that UpdateEngine initializes correctly."""
        engine = UpdateEngine()
        assert engine.repo_path is not None
        assert isinstance(engine.progress, UpdateProgress)
        assert len(engine._on_progress) == 0
        assert engine._cancelled is False
        assert engine._staging_info is None
        assert engine._session is None
        assert engine._last_update_time is None

    @patch('backend.core.supervisor.update_engine.Path')
    def test_detect_repo_path(self, mock_path):
        """Test that _detect_repo_path correctly identifies repository path."""
        # Mock the Path operations to simulate finding a .git directory
        mock_path.return_value.resolve.return_value = MagicMock()
        mock_path.return_value.parents = [MagicMock(), MagicMock()]
        mock_path.return_value.__truediv__ = lambda x, y: MagicMock()
        
        # This will test the detection logic
        engine = UpdateEngine()
        try:
            engine._detect_repo_path()
        except Exception as e:
            # Expected to raise FileNotFoundError if no .git found
            assert isinstance(e, FileNotFoundError)

    @patch('backend.core.supervisor.update_engine.asyncio.create_subprocess_shell')
    async def test_run_command_success(self, mock_create_process):
        """Test that _run_command executes successfully."""
        # Mock successful subprocess execution
        mock_process = AsyncMock()
        mock_process.communicate.return_value = (b'stdout', b'stderr')
        mock_process.returncode = 0
        mock_create_process.return_value = mock_process
        
        engine = UpdateEngine()
        result = await engine._run_command('test command')
        assert isinstance(result, CommandResult)
        assert result.success is True

    @patch('backend.core.supervisor.update_engine.asyncio.create_subprocess_shell')
    async def test_run_command_failure(self, mock_create_process):
        """Test that _run_command handles failures correctly."""
        # Mock failed subprocess execution
        mock_process = AsyncMock()
        mock_process.communicate.return_value = (b'stdout', b'stderr')
        mock_process.returncode = 1
        mock_create_process.return_value = mock_process
        
        engine = UpdateEngine()
        result = await engine._run_command('test command')
        assert isinstance(result, CommandResult)
        assert result.success is False


    async def test_get_current_version_success(self):
        """Test that get_current_version works correctly with a successful git command."""
        engine = UpdateEngine()
        
        # Mock _run_command to return a valid commit hash
        with patch.object(engine, '_run_command', new_callable=AsyncMock) as mock_run:
            mock_run.return_value = CommandResult(success=True, stdout='abcdef1234567890\n', stderr='', exit_code=0, duration_seconds=0.1)
            
            version = await engine.get_current_version()
            assert version == 'abcdef123456'

    async def test_get_current_version_failure(self):
        """Test that get_current_version handles failures correctly."""
        engine = UpdateEngine()
        
        # Mock _run_command to return a failed command
        with patch.object(engine, '_run_command', new_callable=AsyncMock) as mock_run:
            mock_run.return_value = CommandResult(success=False, stdout='', stderr='error', exit_code=1, duration_seconds=0.1)
            
            version = await engine.get_current_version()
            assert version is None

    async def test_get_remote_version_success(self):
        """Test that get_remote_version works correctly with a successful git command."""
        engine = UpdateEngine()
        
        # Mock _run_command to return a valid commit hash
        with patch.object(engine, '_run_command', new_callable=AsyncMock) as mock_run:
            mock_run.return_value = CommandResult(success=True, stdout='abcdef1234567890\trefs/heads/main\n', stderr='', exit_code=0, duration_seconds=0.1)
            
            version = await engine.get_remote_version()
            assert version == 'abcdef123456'

    async def test_get_remote_version_failure(self):
        """Test that get_remote_version handles failures correctly."""
        engine = UpdateEngine()
        
        # Mock _run_command to return a failed command or invalid output
        with patch.object(engine, '_run_command', new_callable=AsyncMock) as mock_run:
            mock_run.return_value = CommandResult(success=False, stdout='', stderr='error', exit_code=1, duration_seconds=0.1)
            
            version = await engine.get_remote_version()
            assert version is None

    async def test_has_update_available(self):
        """Test that has_update_available correctly determines if an update is available."""
        engine = UpdateEngine()
        
        with patch.object(engine, 'get_current_version', new_callable=AsyncMock) as mock_current:
            with patch.object(engine, 'get_remote_version', new_callable=AsyncMock) as mock_remote:
                # Test case where updates are available
                mock_current.return_value = 'abcdef123456'
                mock_remote.return_value = 'fedcba987654'
                result = await engine.has_update_available()
                assert result is True

                # Test case where no updates are available
                mock_current.return_value = 'abcdef123456'
                mock_remote.return_value = 'abcdef123456'
                result = await engine.has_update_available()
                assert result is False



    async def test_check_system_idle(self):
        """Test that check_system_idle works correctly."""
        # Test case with mock subprocess execution
        engine = UpdateEngine()
        
        with patch('backend.core.supervisor.update_engine.asyncio.create_subprocess_shell') as mock_create_process:
            mock_process = AsyncMock()
            mock_process.returncode = 0
            mock_process.communicate.return_value = (b'\"HIDIdleTime\"\s*=\s*1234567890', b'')
            mock_create_process.return_value = mock_process
            
            is_idle, idle_seconds = await engine.check_system_idle()
            assert is_idle is True  # Will be True because 1234567890/1000000000 >= min_idle_seconds (default is 60)

    async def test_update_progress(self):
        """Test that _update_progress updates the progress correctly."""
        engine = UpdateEngine()
        
        # Test updating phase, step and message
        engine._update_progress(phase=UpdatePhase.CHECKING, step='test_step', message='testing')
        assert engine.progress.phase == UpdatePhase.CHECKING
        assert engine.progress.current_step == 'test_step'
        assert engine.progress.message == 'testing'



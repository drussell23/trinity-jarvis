# [Ouroboros] Modified by Ouroboros (op=op-01a168fd-) at 2026-10-23 13:42 UTC
# Reason: `backend/core/file_integrity_guardian.py` has no corresponding test module. CREATE `tests/test_file_integrity_guardian.p

import asyncio
import os
import tempfile
import shutil
from pathlib import Path
from unittest.mock import patch, MagicMock

# Import the module under test
from backend.core.file_integrity_guardian import (
    IntegrityStatus,
    TruncationPattern,
    RiskLevel,
    IntegrityReport,
    BatchReport,
    TruncationPatternDetector,
    SyntaxValidator,
    BackupManager,
    FileIntegrityGuardian,
    get_file_integrity_guardian
)

def test_import_smoke():
    """Test that the module can be imported without errors."""
    assert FileIntegrityGuardian is not None
    assert IntegrityStatus is not None
    assert TruncationPattern is not None
    assert RiskLevel is not None
    assert IntegrityReport is not None
    assert BatchReport is not None
    assert TruncationPatternDetector is not None
    assert SyntaxValidator is not None
    assert BackupManager is not None
    assert get_file_integrity_guardian is not None



def test_syntax_validator_validate():
    """Test syntax validation with various inputs."""
    validator = SyntaxValidator()
    
    # Test valid Python syntax
    is_valid, error_msg, error_line = validator.validate("def hello():\n    pass", "test.py")
    assert is_valid is True
    assert error_msg is None
    assert error_line is None
    
    # Test invalid Python syntax
    is_valid, error_msg, error_line = validator.validate("def hello(\n    pass", "test.py")
    assert is_valid is False
    assert error_msg is not None
    assert error_line is not None


def test_backup_manager_create_backup():
    """Test backup creation functionality."""
    with tempfile.TemporaryDirectory() as temp_dir:
        backup_manager = BackupManager(backup_dir=temp_dir)
        
        # Test creating backup of non-existent file
        result = backup_manager.create_backup("/non/existent/file.py")
        assert result is None
        
        # Test creating backup of existing file
        test_file = Path(temp_dir) / "test.py"
        test_file.write_text("print('hello')")
        
        backup_path = backup_manager.create_backup(str(test_file))
        assert backup_path is not None
        assert Path(backup_path).exists()




def test_file_integrity_guardian_check_directory():
    """Test directory checking functionality."""
    guardian = FileIntegrityGuardian()
    
    with tempfile.TemporaryDirectory() as temp_dir:
        # Create test files
        dir_path = Path(temp_dir)
        py_file = dir_path / "test.py"
        py_file.write_text("def hello():\n    pass")
        
        # Test check directory (should not raise exception)
        report = guardian.check_directory(str(dir_path))
        assert isinstance(report, BatchReport)
        assert report.total_files >= 0


def test_file_integrity_guardian_singleton():
    """Test that the singleton pattern works correctly."""
    instance1 = get_file_integrity_guardian()
    instance2 = get_file_integrity_guardian()
    
    assert instance1 is instance2


def test_file_integrity_guardian_stats():
    """Test getting guardian statistics."""
    guardian = FileIntegrityGuardian()
    stats = guardian.get_stats()
    
    assert isinstance(stats, dict)
    assert 'files_checked' in stats
    assert 'problems_detected' in stats
    assert 'backups_created' in stats
    assert 'files_restored' in stats

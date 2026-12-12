# [Ouroboros] Modified by Ouroboros (op=op-01a169ee-) at 2026-10-23 18:05 UTC
# Reason: `backend/core/ouroboros/validator.py` has no corresponding test module. CREATE `tests/test_validator.py` containing focu

"""
Test Validator Module for Ouroboros
=====================================

Tests the validation components of Ouroboros.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.core.ouroboros.validator import (
    CoverageReport,
    CoverageTracker,
    MutationResult,
    MutationTester,
    TestResult,
    TestValidator,
    ValidationResult,
)


class _FakeTestResult:
    def __init__(self, name: str, passed: bool):
        self.name = name
        self.passed = passed


class _FakeCoverageReport:
    def __init__(self, coverage_percent: float = 0.0):
        self.total_lines = 100
        self.covered_lines = int(coverage_percent * 100 / 100)
        self.missing_lines = [1, 2, 3]
        self.coverage_percent = coverage_percent
        self.branch_coverage = 0.0
        self.file_coverages = {"test.py": coverage_percent}


class _FakeMutationResult:
    def __init__(self):
        self.total_mutants = 10
        self.killed_mutants = 8
        self.survived_mutants = 1
        self.timeout_mutants = 1
        self.mutation_score = 0.8
        self.surviving_mutations = ["test mutation"]


@pytest.mark.asyncio
async def test_test_validator_import() -> None:
    """Smoke test for TestValidator import."""
    assert TestValidator is not None


@pytest.mark.asyncio
async def test_validate_success() -> None:
    """Test successful validation."""
    validator = TestValidator()
    
    # Mock subprocess
    with patch("asyncio.create_subprocess_shell") as mock_subproc:
        mock_process = AsyncMock()
        mock_process.communicate = AsyncMock(return_value=(b"1 passed", b"")
)
        mock_process.returncode = 0
        mock_subproc.return_value = mock_process
        
        # Mock env
        with patch("backend.core.ouroboros.validator.os.environ") as mock_env:
            mock_env.copy.return_value = {}
            result = await validator.validate()
            
            assert result.is_success is True
            assert result.passed_tests == 1
            assert result.failed_tests == 0


@pytest.mark.asyncio
async def test_validate_failure() -> None:
    """Test failed validation."""
    validator = TestValidator()
    
    # Mock subprocess
    with patch("asyncio.create_subprocess_shell") as mock_subproc:
        mock_process = AsyncMock()
        mock_process.communicate = AsyncMock(return_value=(b"1 failed", b"")
)
        mock_process.returncode = 1
        mock_subproc.return_value = mock_process
        
        # Mock env
        with patch("backend.core.ouroboros.validator.os.environ") as mock_env:
            mock_env.copy.return_value = {}
            result = await validator.validate()
            
            assert result.is_success is False
            assert result.passed_tests == 0
            assert result.failed_tests == 1


@pytest.mark.asyncio
async def test_validate_timeout() -> None:
    """Test validation timeout."""
    validator = TestValidator(timeout=0.01)
    
    # Mock subprocess
    with patch("asyncio.create_subprocess_shell") as mock_subproc:
        mock_process = AsyncMock()
        mock_process.communicate = AsyncMock(side_effect=asyncio.TimeoutError)
        mock_subproc.return_value = mock_process
        
        result = await validator.validate()
        
        assert result.status.name == "TIMEOUT"


@pytest.mark.asyncio
async def test_validate_exception() -> None:
    """Test validation with exception."""
    validator = TestValidator()
    
    # Mock subprocess to raise exception
    with patch("asyncio.create_subprocess_shell", side_effect=Exception("test error")):
        result = await validator.validate()
        
        assert result.status.name == "ERROR"
        assert "test error" in result.error_message


@pytest.mark.asyncio
async def test_build_test_command() -> None:
    """Test command building."""
    validator = TestValidator()
    
    # Test custom command
    cmd = validator._build_test_command("custom pytest", None, None)
    assert cmd == "custom pytest"
    
    # Test default command
    cmd = validator._build_test_command(None, None, None)
    assert "pytest" in cmd
    assert "-v" in cmd
    assert "--tb=short" in cmd
    assert "-q" in cmd
    assert "--cov" in cmd
    
    # Test with test file
    cmd = validator._build_test_command(None, Path("test_file.py"), None)
    assert "test_file.py" in cmd
    
    # Test with target file
    cmd = validator._build_test_command(None, None, Path("target.py"))
    assert "--cov=" in cmd


@pytest.mark.asyncio
async def test_parse_pytest_output() -> None:
    """Test parsing pytest output."""
    validator = TestValidator()
    
    # Test with passed tests
    output = "test_file.py::test_func PASSED\ntest_file.py::test_func2 FAILED\n1 passed, 1 failed in 0.1s"
    passed, failed, results = validator._parse_pytest_output(output)
    
    assert passed == 1
    assert failed == 1
    assert len(results) == 2
    assert results[0].name == "test_file.py::test_func"
    assert results[0].passed is True
    assert results[1].name == "test_file.py::test_func2"
    assert results[1].passed is False


@pytest.mark.asyncio
async def test_parse_coverage() -> None:
    """Test parsing coverage output."""
    validator = TestValidator()
    
    # Test with coverage data
    output = "TOTAL      100      100      90%\ntest.py      100      100      90%\nMissing        1, 2, 3"
    report = validator._parse_coverage(output)
    
    assert report is not None
    assert report.coverage_percent == 90
    assert len(report.missing_lines) == 3
    assert "test.py" in report.file_coverages




@pytest.mark.asyncio
async def test_coverage_tracker() -> None:
    """Test coverage tracker."""
    tracker = CoverageTracker()
    
    # Test recording
    report = _FakeCoverageReport(80.0)
    await tracker.record(report, "test")
    
    trend = tracker.get_trend()
    assert len(trend) == 1
    assert trend[0] == 80.0
    
    # Test improving
    report2 = _FakeCoverageReport(90.0)
    await tracker.record(report2, "test2")
    
    assert tracker.is_improving() is True


@pytest.mark.asyncio
async def test_mutation_tester() -> None:
    """Test mutation tester."""
    tester = MutationTester()
    
    # Test operators
    assert len(tester._operators) > 0
    
    # Mock file operations
    with patch("asyncio.to_thread") as mock_to_thread:
        mock_to_thread.side_effect = ["original", "mutant"]
        
        # Mock _run_test
        with patch.object(tester, "_run_test", return_value="killed"):
            result = await tester.run(
                source_file=Path("test.py"),
                test_command="pytest",
                working_dir=Path(".")
            )
            
            assert isinstance(result, MutationResult)
            assert result.total_mutants == 0  # This is a mock

# [Ouroboros] Modified by Ouroboros (op=op-01a16bac-) at 2026-10-24 02:13 UTC
# Reason: `backend/core/code_safety/type_checker.py` has no corresponding test module. CREATE `tests/test_type_checker.p

"""
Test module for backend/core/code_safety/type_checker.py
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.core.code_safety.type_checker import (
    MypyIntegration,
    PyrightIntegration,
    TypeCheckResult,
    TypeChecker,
    TypeCheckSeverity,
    TypeIssue,
)


def test_type_issue_to_dict() -> None:
    """Test TypeIssue.to_dict method."""
    issue = TypeIssue(
        severity=TypeCheckSeverity.ERROR,
        message="test error",
        file_path="/path/to/file.py",
        line=10,
        column=5,
        error_code="E123",
    )
    result = issue.to_dict()
    assert result["severity"] == "error"
    assert result["message"] == "test error"
    assert result["file_path"] == "/path/to/file.py"
    assert result["line"] == 10
    assert result["column"] == 5
    assert result["error_code"] == "E123"


def test_type_check_result_to_dict() -> None:
    """Test TypeCheckResult.to_dict method."""
    issue = TypeIssue(
        severity=TypeCheckSeverity.ERROR,
        message="test error",
        file_path="/path/to/file.py",
        line=10,
        column=5,
        error_code="E123",
    )
    result = TypeCheckResult(
        passed=False,
        issues=[issue],
        checker_used="mypy",
        check_time_ms=100.0,
    ).to_dict()
    assert result["passed"] is False
    assert len(result["issues"]) == 1
    assert result["checker_used"] == "mypy"
    assert result["check_time_ms"] == 100.0
    assert result["error_count"] == 1


def test_type_check_result_error_count() -> None:
    """Test TypeCheckResult.error_count property."""
    issue1 = TypeIssue(
        severity=TypeCheckSeverity.ERROR,
        message="test error",
        file_path="/path/to/file.py",
        line=10,
    )
    issue2 = TypeIssue(
        severity=TypeCheckSeverity.WARNING,
        message="test warning",
        file_path="/path/to/file.py",
        line=10,
    )
    result = TypeCheckResult(
        passed=True,
        issues=[issue1, issue2],
    )
    assert result.error_count == 1


@pytest.mark.asyncio
async def test_mypy_integration_is_available_cached() -> None:
    """Test MypyIntegration.is_available with cached results."""
    mypy = MypyIntegration()
    mypy._available = True
    assert await mypy.is_available() is True
    mypy._available = False
    assert await mypy.is_available() is False


@pytest.mark.asyncio
async def test_mypy_integration_is_available_success() -> None:
    """Test MypyIntegration.is_available when mypy exists."""
    with patch("asyncio.create_subprocess_exec") as mock_create_proc:
        proc = AsyncMock()
        proc.returncode = 0
        mock_create_proc.return_value = proc
        mypy = MypyIntegration()
        assert await mypy.is_available() is True
        assert mypy._available is True


@pytest.mark.asyncio
async def test_mypy_integration_is_available_failure() -> None:
    """Test MypyIntegration.is_available when mypy does not exist."""
    with patch("asyncio.create_subprocess_exec") as mock_create_proc:
        proc = AsyncMock()
        proc.returncode = 1
        mock_create_proc.return_value = proc
        mypy = MypyIntegration()
        assert await mypy.is_available() is False
        assert mypy._available is False


@pytest.mark.asyncio
async def test_mypy_integration_is_available_exception() -> None:
    """Test MypyIntegration.is_available when an exception occurs."""
    with patch("asyncio.create_subprocess_exec") as mock_create_proc:
        mock_create_proc.side_effect = Exception("test error")
        mypy = MypyIntegration()
        assert await mypy.is_available() is False
        assert mypy._available is False


@pytest.mark.asyncio
async def test_mypy_integration_check_files_no_mypy() -> None:
    """Test MypyIntegration.check_files when mypy is not available."""
    with patch.object(MypyIntegration, "is_available", return_value=False):
        mypy = MypyIntegration()
        result = await mypy.check_files([], Path("/tmp"), False)
        assert result.passed is True
        assert result.checker_used == "none"




@pytest.mark.asyncio
async def test_mypy_integration_parse_output() -> None:
    """Test MypyIntegration._parse_output method."""
    output = "/tmp/test.py:1:5: error: test error [E123]\n/tmp/test.py:2:10: warning: test warning\n/tmp/test.py:3: error: another error\n"
    mypy = MypyIntegration()
    issues = mypy._parse_output(output)
    assert len(issues) == 3
    assert issues[0].severity == TypeCheckSeverity.ERROR
    assert issues[0].message == "test error"
    assert issues[0].file_path == "/tmp/test.py"
    assert issues[0].line == 1
    assert issues[0].column == 5
    assert issues[0].error_code == "E123"
    
    assert issues[1].severity == TypeCheckSeverity.WARNING
    assert issues[1].message == "test warning"
    assert issues[1].file_path == "/tmp/test.py"
    assert issues[1].line == 2
    assert issues[1].column == 10
    
    assert issues[2].severity == TypeCheckSeverity.ERROR
    assert issues[2].message == "another error"
    assert issues[2].file_path == "/tmp/test.py"
    assert issues[2].line == 3
    assert issues[2].column == 0
    assert issues[2].error_code is None


def test_pyright_integration_init() -> None:
    """Test PyrightIntegration initialization."""
    pyright = PyrightIntegration()
    assert pyright._available is None


@pytest.mark.asyncio
async def test_pyright_integration_is_available_cached() -> None:
    """Test PyrightIntegration.is_available with cached results."""
    pyright = PyrightIntegration()
    pyright._available = True
    assert await pyright.is_available() is True
    pyright._available = False
    assert await pyright.is_available() is False


@pytest.mark.asyncio
async def test_pyright_integration_is_available_success() -> None:
    """Test PyrightIntegration.is_available when pyright exists."""
    with patch("asyncio.create_subprocess_exec") as mock_create_proc:
        proc = AsyncMock()
        proc.returncode = 0
        mock_create_proc.return_value = proc
        pyright = PyrightIntegration()
        assert await pyright.is_available() is True
        assert pyright._available is True


@pytest.mark.asyncio
async def test_pyright_integration_is_available_failure() -> None:
    """Test PyrightIntegration.is_available when pyright does not exist."""
    with patch("asyncio.create_subprocess_exec") as mock_create_proc:
        proc = AsyncMock()
        proc.returncode = 1
        mock_create_proc.return_value = proc
        pyright = PyrightIntegration()
        assert await pyright.is_available() is False
        assert pyright._available is False


@pytest.mark.asyncio
async def test_pyright_integration_is_available_exception() -> None:
    """Test PyrightIntegration.is_available when an exception occurs."""
    with patch("asyncio.create_subprocess_exec") as mock_create_proc:
        mock_create_proc.side_effect = Exception("test error")
        pyright = PyrightIntegration()
        assert await pyright.is_available() is False
        assert pyright._available is False


@pytest.mark.asyncio
async def test_pyright_integration_check_files_no_pyright() -> None:
    """Test PyrightIntegration.check_files when pyright is not available."""
    with patch.object(PyrightIntegration, "is_available", return_value=False):
        pyright = PyrightIntegration()
        result = await pyright.check_files([], Path("/tmp"))
        assert result.passed is True
        assert result.checker_used == "none"




@pytest.mark.asyncio
async def test_pyright_integration_parse_json_output() -> None:
    """Test PyrightIntegration._parse_json_output method."""
    output = json.dumps({
        "generalDiagnostics": [
            {
                "file": "/tmp/test.py",
                "range": {"start": {"line": 0, "character": 5}},
                "severity": "error",
                "message": "test error",
                "rule": "E123"
            },
            {
                "file": "/tmp/test.py",
                "range": {"start": {"line": 1, "character": 0}},
                "severity": "warning",
                "message": "test warning",
                "rule": "W456"
            }
        ]
    })
    pyright = PyrightIntegration()
    issues = pyright._parse_json_output(output)
    assert len(issues) == 2
    
    assert issues[0].severity == TypeCheckSeverity.ERROR
    assert issues[0].message == "test error"
    assert issues[0].file_path == "/tmp/test.py"
    assert issues[0].line == 1
    assert issues[0].column == 5
    assert issues[0].error_code == "E123"
    
    assert issues[1].severity == TypeCheckSeverity.WARNING
    assert issues[1].message == "test warning"
    assert issues[1].file_path == "/tmp/test.py"
    assert issues[1].line == 2
    assert issues[1].column == 0
    assert issues[1].error_code == "W456"


def test_type_checker_init() -> None:
    """Test TypeChecker initialization."""
    checker = TypeChecker(Path("/tmp"))
    assert checker.repo_root == Path("/tmp")
    assert isinstance(checker.mypy, MypyIntegration)
    assert isinstance(checker.pyright, PyrightIntegration)


@pytest.mark.asyncio
async def test_type_checker_check_file_nonexistent() -> None:
    """Test TypeChecker.check_file with non-existent file."""
    checker = TypeChecker(Path("/tmp"))
    result = await checker.check_file("/non/existent/file.py")
    assert result.passed is True


@pytest.mark.asyncio
async def test_type_checker_check_file_non_python() -> None:
    """Test TypeChecker.check_file with non-Python file."""
    checker = TypeChecker(Path("/tmp"))
    result = await checker.check_file("/tmp/file.txt")
    assert result.passed is True


@pytest.mark.asyncio
async def test_type_checker_check_files_no_files() -> None:
    """Test TypeChecker.check_files with no files."""
    checker = TypeChecker(Path("/tmp"))
    result = await checker.check_files([])
    assert result.passed is True






@pytest.mark.asyncio
async def test_type_checker_get_available_checkers() -> None:
    """Test TypeChecker.get_available_checkers."""
    with patch.object(MypyIntegration, "is_available", return_value=True):
        with patch.object(PyrightIntegration, "is_available", return_value=False):
            checker = TypeChecker(Path("/tmp"))
            checkers = await checker.get_available_checkers()
            assert checkers["mypy"] is True
            assert checkers["pyright"] is False

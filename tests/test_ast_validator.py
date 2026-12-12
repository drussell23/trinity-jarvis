# [Ouroboros] Modified by Ouroboros (op=op-01a16e1c-) at 2026-10-24 13:34 UTC
# Reason: `backend/core/code_safety/ast_validator.py` has no corresponding test module. CREATE `tests/test_ast_validator

from __future__ import annotations
import asyncio
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional
import pytest
from backend.core.code_safety.ast_validator import (
    ASTValidator,
    ASTValidationResult,
    ValidationIssue,
    ValidationSeverity,
    DangerousPatternVisitor,
    ComplexityVisitor,
    ImportResolver,
)

class TestASTValidator:
    @pytest.mark.asyncio
    async def test_validate_file_non_py_extension(self, tmp_path: Path):
        # Test that non-Python files are considered valid
        file = tmp_path / "test.txt"
        file.write_text("some content")
        validator = ASTValidator(repo_root=tmp_path)
        result = await validator.validate_file(file)
        assert result.valid is True
        assert len(result.errors) == 0

    @pytest.mark.asyncio
    async def test_validate_file_not_found(self, tmp_path: Path):
        # Test that non-existent files return error
        validator = ASTValidator(repo_root=tmp_path)
        result = await validator.validate_file(tmp_path / "nonexistent.py")
        assert result.valid is False
        assert len(result.errors) == 1
        assert result.errors[0].code == "AST000"

    @pytest.mark.asyncio
    async def test_validate_file_syntax_error(self, tmp_path: Path):
        # Test that syntax errors are caught
        file = tmp_path / "syntax_error.py"
        file.write_text("if True:\n    print('hello'")  # Missing colon
        validator = ASTValidator(repo_root=tmp_path)
        result = await validator.validate_file(file)
        assert result.valid is False
        assert len(result.errors) >= 1

    @pytest.mark.asyncio
    async def test_validate_file_valid_code(self, tmp_path: Path):
        # Test that valid Python code passes validation
        file = tmp_path / "valid.py"
        file.write_text("def hello():\n    return 'world'\n")
        validator = ASTValidator(repo_root=tmp_path)
        result = await validator.validate_file(file)
        assert result.valid is True
        assert len(result.errors) == 0

    @pytest.mark.asyncio
    async def test_validate_files_parallel(self, tmp_path: Path):
        # Test that multiple files can be validated in parallel
        file1 = tmp_path / "file1.py"
        file2 = tmp_path / "file2.py"
        file1.write_text("def f(): pass")
        file2.write_text("x = 1")
        validator = ASTValidator(repo_root=tmp_path)
        results = await validator.validate_files([file1, file2])
        assert len(results) == 2
        assert all(r.valid for r in results.values())

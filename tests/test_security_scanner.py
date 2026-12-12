# [Ouroboros] Modified by Ouroboros (op=op-01a13595-) at 2026-10-13 14:13 UTC
# Reason: [auto] uncovered_module: test_security_scanner.py  `backend/core/code_safety/security_scanner.py` has no corre

from __future__ import annotations
import asyncio
import json
import logging
import os
import re
from pathlib import Path
from typing import List, Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.core.code_safety.security_scanner import (
    SecurityScanner,
    OWASPPatternScanner,
    BanditIntegration,
    DependencyVulnerabilityChecker,
    VulnerabilitySeverity,
    SecurityVulnerability,
    SecurityScanResult,
)

class TestOWASPPatternScanner:
    def test_scan_content_no_vulnerabilities(self):
        scanner = OWASPPatternScanner()
        content = "print('hello')"
        vulnerabilities = scanner.scan_content(content, 'test.py')
        assert len(vulnerabilities) == 0


    def test_scan_content_hardcoded_secret(self):
        scanner = OWASPPatternScanner()
        content = "password = 'secret123'"
        vulnerabilities = scanner.scan_content(content, 'test.py')
        assert len(vulnerabilities) == 1
        assert vulnerabilities[0].vulnerability_type == 'HARDCODED_SECRET'
        assert vulnerabilities[0].severity == VulnerabilitySeverity.HIGH



class TestBanditIntegration:
    @pytest.mark.asyncio
    async def test_is_available_true(self):
        with patch('asyncio.create_subprocess_exec') as mock_create_subprocess:
            mock_process = AsyncMock()
            mock_process.returncode = 0
            mock_create_subprocess.return_value = mock_process
            
            bandit = BanditIntegration()
            result = await bandit.is_available()
            assert result is True

    @pytest.mark.asyncio
    async def test_is_available_false(self):
        with patch('asyncio.create_subprocess_exec') as mock_create_subprocess:
            mock_process = AsyncMock()
            mock_process.returncode = 1
            mock_create_subprocess.return_value = mock_process
            
            bandit = BanditIntegration()
            result = await bandit.is_available()
            assert result is False

    @pytest.mark.asyncio
    async def test_scan_files_bandit_not_available(self):
        with patch('asyncio.create_subprocess_exec') as mock_create_subprocess:
            mock_process = AsyncMock()
            mock_process.returncode = 1
            mock_create_subprocess.return_value = mock_process
            
            bandit = BanditIntegration()
            result = await bandit.scan_files([Path('test.py')], Path('.'))
            assert result == []

    @pytest.mark.asyncio
    async def test_scan_files_with_bandit_output(self):
        with patch('asyncio.create_subprocess_exec') as mock_create_subprocess:
            # Mock successful Bandit execution with valid JSON output
            mock_process = AsyncMock()
            mock_process.returncode = 0
            mock_process.communicate = AsyncMock(
                return_value=(json.dumps({
                    "results": [
                        {
                            "issue_severity": "HIGH",
                            "test_id": "B101",
                            "issue_text": "Potential hardcoded password",
                            "filename": "test.py",
                            "line_number": 1,
                            "code": "password = 'secret'"
                        }
                    ]
                }).encode(), b"")
            )
            mock_create_subprocess.return_value = mock_process
            
            bandit = BanditIntegration()
            result = await bandit.scan_files([Path('test.py')], Path('.'))
            assert len(result) == 1
            assert result[0].vulnerability_type == 'B101'
            assert result[0].severity == VulnerabilitySeverity.HIGH


class TestDependencyVulnerabilityChecker:
    @pytest.mark.asyncio
    async def test_check_requirements_file_not_exists(self):
        checker = DependencyVulnerabilityChecker()
        result = await checker.check_requirements(Path('nonexistent.txt'))
        assert result == []

    @pytest.mark.asyncio
    async def test_check_requirements_with_vulnerabilities(self):
        with patch('asyncio.create_subprocess_exec') as mock_create_subprocess:
            # Mock successful pip-audit execution with vulnerabilities
            mock_process = AsyncMock()
            mock_process.returncode = 0
            mock_process.communicate = AsyncMock(
                return_value=(json.dumps({
                    "dependencies": [
                        {
                            "name": "django",
                            "version": "1.11.0",
                            "vulns": [
                                {
                                    "id": "CVE-2019-19936",
                                    "cwe": {"id": "CWE-123"},
                                    "fix_versions": ["1.11.29"]
                                }
                            ]
                        }
                    ]
                }).encode(), b"")
            )
            mock_create_subprocess.return_value = mock_process
            
            checker = DependencyVulnerabilityChecker()
            result = await checker.check_requirements(Path('requirements.txt'))
            assert len(result) == 1
            assert result[0].vulnerability_type == 'VULNERABLE_DEPENDENCY'
            assert result[0].severity == VulnerabilitySeverity.HIGH


class TestSecurityScanner:
    def test_init(self):
        scanner = SecurityScanner(Path('.'))
        assert scanner.repo_root == Path('.')

    @pytest.mark.asyncio
    async def test_scan_file_not_exists(self):
        scanner = SecurityScanner(Path('.'))
        with patch('pathlib.Path.exists') as mock_exists:
            mock_exists.return_value = False
            result = await scanner.scan_file('nonexistent.py')
            assert result.secure is True
            assert result.files_scanned == 0

    @pytest.mark.asyncio
    async def test_scan_file_not_python(self):
        scanner = SecurityScanner(Path('.'))
        with patch('pathlib.Path.exists') as mock_exists:
            mock_exists.return_value = True
            with patch('pathlib.Path.suffix') as mock_suffix:
                mock_suffix.return_value = '.txt'
                result = await scanner.scan_file('test.txt')
                assert result.secure is True
                assert result.files_scanned == 1


    @pytest.mark.asyncio
    async def test_scan_file_no_vulnerabilities(self):
        scanner = SecurityScanner(Path('.'))
        with patch('pathlib.Path.exists') as mock_exists:
            mock_exists.return_value = True
            with patch('pathlib.Path.suffix') as mock_suffix:
                mock_suffix.return_value = '.py'
                with patch('builtins.open', return_value=MagicMock(read=MagicMock(return_value='print("hello")'))):
                    with patch.object(scanner, 'bandit', new_callable=AsyncMock) as mock_bandit:
                        mock_bandit.is_available = AsyncMock(return_value=False)
                        result = await scanner.scan_file('test.py')
                        assert result.secure is True
                        assert len(result.vulnerabilities) == 0

    @pytest.mark.asyncio
    async def test_scan_files(self):
        scanner = SecurityScanner(Path('.'))
        with patch.object(scanner, 'scan_file', new_callable=AsyncMock) as mock_scan_file:
            mock_scan_file.return_value = SecurityScanResult(secure=True, vulnerabilities=[], files_scanned=1)
            result = await scanner.scan_files(['test.py'])
            assert result.secure is True
            assert result.files_scanned == 1

    @pytest.mark.asyncio
    async def test_scan_repo(self):
        scanner = SecurityScanner(Path('.'))
        with patch('pathlib.Path.rglob') as mock_rglob:
            mock_rglob.return_value = [Path('test.py')]
            with patch.object(scanner, 'scan_file', new_callable=AsyncMock) as mock_scan_file:
                mock_scan_file.return_value = SecurityScanResult(secure=True, vulnerabilities=[], files_scanned=1)
                with patch.object(scanner, 'bandit', new_callable=AsyncMock) as mock_bandit:
                    mock_bandit.is_available = AsyncMock(return_value=False)
                    result = await scanner.scan_repo()
                    assert result.secure is True
                    assert result.files_scanned == 1

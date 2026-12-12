#!/usr/bin/env python3
# [Ouroboros] Modified by Ouroboros (op=op-01a16cd3-) at 2026-10-24 07:35 UTC
# Reason: `backend/core/supervisor/changelog_analyzer.py` has no corresponding test module. CREATE `tests/test_changelog_analyzer.

"""
Changelog Analyzer Tests
========================

Tests for the ChangelogAnalyzer class.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.core.supervisor.changelog_analyzer import (
    ChangeCategory,
    ChangelogAnalyzer,
    CommitSummary,
    ChangelogSummary,
)


class MockSupervisorConfig:
    def __init__(self):
        self.changelog = MagicMock()
        self.changelog.max_commits = 100
        self.changelog.max_length_words = 100


class MockChangelogAnalyzer(ChangelogAnalyzer):
    """Mock implementation to avoid actual git calls."""
    def __init__(self, config=None, repo_path=None):
        super().__init__(config=config, repo_path=repo_path)
        # Override the _run_git_command with a mock
        self._run_git_command = AsyncMock(return_value=(True, ""))


def test_import_smoke_test():
    """Test that the module can be imported and basic classes are accessible."""
    from backend.core.supervisor.changelog_analyzer import (
        ChangeCategory,
        CommitSummary,
        ChangelogSummary,
        ChangelogAnalyzer,
    )

    # Test that we can create instances of the dataclasses
    commit = CommitSummary(
        sha="abc123",
        original_message="fix: test commit",
        summary="Test commit",
        category=ChangeCategory.FIX,
        impact="medium",
        author="Test User",
        date=datetime.now(),
    )

    changelog_summary = ChangelogSummary(
        total_commits=1,
        date_range=(datetime.now(), datetime.now()),
        summary="Test summary",
        highlights=[],
        categories={ChangeCategory.FIX: 1},
        commits=[commit],
    )

    # Test that we can instantiate the analyzer
    config = MockSupervisorConfig()
    analyzer = ChangelogAnalyzer(config=config)
    assert analyzer is not None


@pytest.mark.asyncio
async def test_get_commits_empty_result():
    """Test get_commits with empty result."""
    config = MockSupervisorConfig()
    analyzer = MockChangelogAnalyzer(config=config)

    # Mock git command to return empty result
    analyzer._run_git_command = AsyncMock(return_value=(True, ""))

    commits = await analyzer.get_commits(since="HEAD~10")
    assert commits == []




@pytest.mark.asyncio
async def test_analyze_since_empty():
    """Test analyze_since with no commits."""
    config = MockSupervisorConfig()
    analyzer = MockChangelogAnalyzer(config=config)

    # Mock get_commits to return empty list
    analyzer.get_commits = AsyncMock(return_value=[])

    summary = await analyzer.analyze_since("HEAD~10")
    assert summary.total_commits == 0
    assert summary.summary == "No changes found"
    assert summary.highlights == []
    assert summary.categories == {}
    assert summary.commits == []
    assert summary.security_changes is False
    assert summary.breaking_changes is False


@pytest.mark.asyncio
async def test_analyze_since_with_commits():
    """Test analyze_since with commits."""
    config = MockSupervisorConfig()
    analyzer = MockChangelogAnalyzer(config=config)

    # Mock get_commits to return list of commits
    commit1 = CommitSummary(
        sha="abc123",
        original_message="feat: add new feature",
        summary="Add new feature",
        category=ChangeCategory.FEATURE,
        impact="medium",
        author="Test User",
        date=datetime(2024, 1, 1),
    )
    commit2 = CommitSummary(
        sha="def456",
        original_message="fix: fix a bug",
        summary="Fix a bug",
        category=ChangeCategory.FIX,
        impact="medium",
        author="Test User",
        date=datetime(2024, 1, 2),
    )

    analyzer.get_commits = AsyncMock(return_value=[commit1, commit2])

    summary = await analyzer.analyze_since("HEAD~10")
    assert summary.total_commits == 2
    assert len(summary.commits) == 2
    assert summary.categories[ChangeCategory.FEATURE] == 1
    assert summary.categories[ChangeCategory.FIX] == 1
    assert summary.security_changes is False
    assert summary.breaking_changes is False


@pytest.mark.asyncio
async def test_analyze_since_breaking_change():
    """Test analyze_since with breaking change."""
    config = MockSupervisorConfig()
    analyzer = MockChangelogAnalyzer(config=config)

    # Mock get_commits to return list of commits with breaking change
    commit1 = CommitSummary(
        sha="abc123",
        original_message="feat: add new feature (breaking)",
        summary="Add new feature",
        category=ChangeCategory.FEATURE,
        impact="medium",
        author="Test User",
        date=datetime(2024, 1, 1),
    )

    analyzer.get_commits = AsyncMock(return_value=[commit1])

    summary = await analyzer.analyze_since("HEAD~10")
    assert summary.breaking_changes is True


@pytest.mark.asyncio
async def test_analyze_since_security_change():
    """Test analyze_since with security change."""
    config = MockSupervisorConfig()
    analyzer = MockChangelogAnalyzer(config=config)

    # Mock get_commits to return list of commits with security change
    commit1 = CommitSummary(
        sha="abc123",
        original_message="security: fix vulnerability",
        summary="Fix vulnerability",
        category=ChangeCategory.SECURITY,
        impact="high",
        author="Test User",
        date=datetime(2024, 1, 1),
    )

    analyzer.get_commits = AsyncMock(return_value=[commit1])

    summary = await analyzer.analyze_since("HEAD~10")
    assert summary.security_changes is True
    assert ChangeCategory.SECURITY in summary.categories


@pytest.mark.asyncio
async def test_classify_category():
    """Test _classify_category method."""
    config = MockSupervisorConfig()
    analyzer = ChangelogAnalyzer(config=config)

    # Test feature category
    assert analyzer._classify_category("feat: add new feature") == ChangeCategory.FEATURE
    
    # Test fix category
    assert analyzer._classify_category("fix: fix a bug") == ChangeCategory.FIX
    
    # Test security category
    assert analyzer._classify_category("security: fix vulnerability") == ChangeCategory.SECURITY
    
    # Test unknown category
    assert analyzer._classify_category("unknown: something") == ChangeCategory.UNKNOWN


@pytest.mark.asyncio
async def test_assess_impact():
    """Test _assess_impact method."""
    config = MockSupervisorConfig()
    analyzer = ChangelogAnalyzer(config=config)

    # Test high impact
    assert analyzer._assess_impact("critical: fix security issue") == "high"
    
    # Test medium impact
    assert analyzer._assess_impact("fix: improve performance") == "medium"
    
    # Test low impact
    assert analyzer._assess_impact("typo fix") == "low"


@pytest.mark.asyncio
async def test_extract_summary():
    """Test _extract_summary method."""
    config = MockSupervisorConfig()
    analyzer = ChangelogAnalyzer(config=config)

    # Test conventional commit prefix removal
    assert analyzer._extract_summary("feat: add new feature") == "Add new feature"
    
    # Test long summary truncation
    long_msg = "fix: " + "a" * 150
    result = analyzer._extract_summary(long_msg)
    assert len(result) <= 100
    assert result.endswith("...")


@pytest.mark.asyncio
async def test_generate_highlights():
    """Test _generate_highlights method."""
    config = MockSupervisorConfig()
    analyzer = ChangelogAnalyzer(config=config)

    commit1 = CommitSummary(
        sha="abc123",
        original_message="feat: add new feature",
        summary="Add new feature",
        category=ChangeCategory.FEATURE,
        impact="medium",
        author="Test User",
        date=datetime(2024, 1, 1),
    )
    
    commit2 = CommitSummary(
        sha="def456",
        original_message="fix: fix a bug",
        summary="Fix a bug",
        category=ChangeCategory.FIX,
        impact="medium",
        author="Test User",
        date=datetime(2024, 1, 1),
    )

    commits = [commit1, commit2]
    highlights = analyzer._generate_highlights(commits)
    assert len(highlights) == 2


@pytest.mark.asyncio
async def test_generate_user_summary():
    """Test _generate_user_summary method."""
    config = MockSupervisorConfig()
    analyzer = ChangelogAnalyzer(config=config)

    commit1 = CommitSummary(
        sha="abc123",
        original_message="feat: add new feature",
        summary="Add new feature",
        category=ChangeCategory.FEATURE,
        impact="medium",
        author="Test User",
        date=datetime(2024, 1, 1),
    )
    
    commit2 = CommitSummary(
        sha="def456",
        original_message="fix: fix a bug",
        summary="Fix a bug",
        category=ChangeCategory.FIX,
        impact="medium",
        author="Test User",
        date=datetime(2024, 1, 1),
    )

    commits = [commit1, commit2]
    summary_text = analyzer._generate_user_summary(commits)
    assert "new feature" in summary_text
    assert "bug fix" in summary_text

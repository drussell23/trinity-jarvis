# [Ouroboros] Modified by Ouroboros (op=op-01a127b5-) at 2026-10-10 21:26 UTC
# Reason: `backend/voice_unlock/ci/ledger_reporter.py` has no corresponding test module. CREATE `tests/test_ledger_reporter.py` co

from __future__ import annotations
import os
from datetime import datetime, timezone
from unittest.mock import patch, MagicMock

from backend.voice_unlock.ci.issue_client import Issue
from backend.voice_unlock.ci.ledger_reporter import (
    LedgerContext,
    find_or_update_ledger,
    context_from_env,
    main,
)
from backend.voice_unlock.tests.ci.fakes import FakeIssueClient


def test_import_smoke_test():
    # This test ensures the module can be imported without errors
    from backend.voice_unlock.ci.ledger_reporter import (
        LedgerContext,
        find_or_update_ledger,
        context_from_env,
        main,
    )
    assert find_or_update_ledger is not None
    assert context_from_env is not None
    assert main is not None
    assert LedgerContext is not None


def test_context_from_env_with_all_vars():
    env = {
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_REPOSITORY": "test-org/test-repo",
        "GITHUB_RUN_ID": "12345",
        "LEDGER_STATUS": "failure",
        "LEDGER_DETAIL": "test detail",
    }
    result = context_from_env(env, now_iso="2023-01-01T00:00:00Z")
    expected = LedgerContext(
        run_url="https://github.com/test-org/test-repo/actions/runs/12345",
        timestamp_iso="2023-01-01T00:00:00Z",
        status="failure",
        detail="test detail",
    )
    assert result == expected


def test_context_from_env_with_missing_vars():
    env = {}
    result = context_from_env(env, now_iso="2023-01-01T00:00:00Z")
    expected = LedgerContext(
        run_url="https://github.com",
        timestamp_iso="2023-01-01T00:00:00Z",
        status="passing",
        detail="(no detail provided)",
    )
    assert result == expected


def test_context_from_env_with_empty_repo_and_run_id():
    env = {
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_REPOSITORY": "",
        "GITHUB_RUN_ID": "",
    }
    result = context_from_env(env, now_iso="2023-01-01T00:00:00Z")
    expected = LedgerContext(
        run_url="https://github.com",
        timestamp_iso="2023-01-01T00:00:00Z",
        status="passing",
        detail="(no detail provided)",
    )
    assert result == expected









# [Ouroboros] Modified by Ouroboros (op=op-01a127b0-) at 2026-10-10 21:21 UTC
# Reason: `backend/voice_unlock/ci/purge_phantom_issues.py` has no corresponding test module. CREATE `tests/test_purge_phantom_iss

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from unittest.mock import patch, MagicMock

from backend.voice_unlock.ci.issue_client import Issue
from backend.voice_unlock.ci.purge_phantom_issues import run_purge, main, PurgeResult
from backend.voice_unlock.tests.ci.fakes import FakeIssueClient


def test_import_smoke_test():
    # This test ensures the module can be imported without errors
    from backend.voice_unlock.ci.purge_phantom_issues import run_purge, main, PurgeResult
    assert run_purge is not None
    assert main is not None
    assert PurgeResult is not None


def test_run_purge_no_ledger():
    """Test purge when no ledger exists."""
    client = FakeIssueClient([])
    result = run_purge(client, execute=False, timestamp_iso="2026-06-14T04:00:00Z")
    assert result.ledger_number is None
    assert result.closed_numbers == []
    assert len(client.closed) == 0











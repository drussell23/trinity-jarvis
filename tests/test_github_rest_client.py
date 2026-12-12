# [Ouroboros] Modified by Ouroboros (op=op-01a127b1-) at 2026-10-10 21:23 UTC
# Reason: `backend/voice_unlock/ci/github_rest_client.py` has no corresponding test module. CREATE `tests/test_github_rest_client.

from __future__ import annotations
import json
import urllib.request
from unittest.mock import MagicMock, patch

import pytest

from backend.voice_unlock.ci.github_rest_client import GitHubRestClient, _default_opener, _read_with_retry


def test_import_smoke_test():
    """Verify the module can be imported without errors."""
    assert GitHubRestClient is not None
    assert _default_opener is not None
    assert _read_with_retry is not None


class TestGitHubRestClient:
    @pytest.fixture
    def mock_opener(self):
        return MagicMock()

    @pytest.fixture
    def client(self, mock_opener):
        return GitHubRestClient(token="test-token", repo="owner/repo", opener=mock_opener)

    def test_init_sets_attributes(self, mock_opener):
        client = GitHubRestClient(token="test-token", repo="owner/repo", opener=mock_opener)
        assert client._token == "test-token"
        assert client._repo == "owner/repo"
        assert client._opener == mock_opener

    def test_init_uses_default_opener_when_none(self):
        client = GitHubRestClient(token="test-token", repo="owner/repo")
        assert client._opener == _default_opener


    def test_to_issue_converts_raw_dict_to_issue(self):
        raw = {
            "number": 123,
            "title": "Test Issue",
            "body": "Issue body",
            "user": {"login": "test-user"},
            "labels": [{"name": "bug"}, {"name": "urgent"}],
            "state": "open",
            "created_at": "2023-01-01T00:00:00Z"
        }
        
        issue = GitHubRestClient._to_issue(raw)
        assert issue.number == 123
        assert issue.title == "Test Issue"
        assert issue.body == "Issue body"
        assert issue.user_login == "test-user"
        assert issue.labels == ["bug", "urgent"]
        assert issue.state == "open"
        assert issue.created_at == "2023-01-01T00:00:00Z"

    def test_to_issue_handles_missing_fields(self):
        raw = {
            "number": 456,
            "title": "Minimal Issue",
            "body": None,
            "user": None,
            "labels": [],
        }
        
        issue = GitHubRestClient._to_issue(raw)
        assert issue.number == 456
        assert issue.title == "Minimal Issue"
        assert issue.body == ""
        assert issue.user_login == ""
        assert issue.labels == []
        assert issue.state == "open"
        assert issue.created_at == ""

    def test_list_issues_paginates_correctly(self, client, mock_opener):
        # Mock multiple pages of results
        mock_opener.side_effect = [
            [{"number": 1, "title": "Issue 1"}],
            [{"number": 2, "title": "Issue 2"}],
            []  # Empty page to stop pagination
        ]
        
        issues = client.list_issues()
        assert len(issues) == 2
        assert issues[0].number == 1
        assert issues[1].number == 2
        
        # Verify the opener was called 3 times (2 pages + 1 empty)
        assert mock_opener.call_count == 3


    def test_update_issue_builds_correct_payload(self, client, mock_opener):
        client.update_issue(123, title="New Title", body="New Body", labels=["bug"], state="closed")
        
        mock_opener.assert_called_once()
        args, kwargs = mock_opener.call_args
        request = args[0]
        assert request.get_method() == "PATCH"
        assert request.full_url == "https://api.github.com/repos/owner/repo/issues/123"
        
        payload = json.loads(request.data.decode("utf-8"))
        assert payload["title"] == "New Title"
        assert payload["body"] == "New Body"
        assert payload["labels"] == ["bug"]
        assert payload["state"] == "closed"

    def test_update_issue_handles_none_values(self, client, mock_opener):
        client.update_issue(123)
        
        # Should not make any call when no updates are provided
        mock_opener.assert_not_called()

    def test_close_issue_with_comment(self, client, mock_opener):
        client.close_issue(123, comment="Closing with comment")
        
        # Should make two calls: one for the comment and one for closing
        assert mock_opener.call_count == 2
        
        # First call should be to create a comment
        args1, _ = mock_opener.call_args_list[0]
        request1 = args1[0]
        assert request1.get_method() == "POST"
        assert request1.full_url == "https://api.github.com/repos/owner/repo/issues/123/comments"
        
        # Second call should be to close the issue
        args2, _ = mock_opener.call_args_list[1]
        request2 = args2[0]
        assert request2.get_method() == "PATCH"
        assert request2.full_url == "https://api.github.com/repos/owner/repo/issues/123"

    def test_close_issue_without_comment(self, client, mock_opener):
        client.close_issue(123)
        
        # Should make only one call to close the issue
        mock_opener.assert_called_once()
        args, _ = mock_opener.call_args
        request = args[0]
        assert request.get_method() == "PATCH"
        assert request.full_url == "https://api.github.com/repos/owner/repo/issues/123"
        
        payload = json.loads(request.data.decode("utf-8"))
        assert payload["state"] == "closed"

    def test_create_issue_returns_new_issue_number(self, client, mock_opener):
        mock_opener.return_value = {"number": 456}
        
        issue_number = client.create_issue("Test Title", "Test Body", ["bug", "feature"])
        
        assert issue_number == 456
        
        mock_opener.assert_called_once()
        args, _ = mock_opener.call_args
        request = args[0]
        assert request.get_method() == "POST"
        assert request.full_url == "https://api.github.com/repos/owner/repo/issues"
        
        payload = json.loads(request.data.decode("utf-8"))
        assert payload["title"] == "Test Title"
        assert payload["body"] == "Test Body"
        assert payload["labels"] == ["bug", "feature"]


class TestReadWithRetry:
    @pytest.fixture
    def mock_sleep(self):
        return MagicMock()

    def test_read_with_retry_succeeds_on_first_attempt(self, mock_sleep):
        def successful_call():
            return "success"
        
        result = _read_with_retry(successful_call, idempotent=True)
        assert result == "success"
        mock_sleep.assert_not_called()


    def test_read_with_retry_raises_on_non_idempotent_failure(self):
        def failing_call():
            raise urllib.request.URLError("Permanent error")
        
        with pytest.raises(urllib.request.URLError):
            _read_with_retry(failing_call, idempotent=False)

    def test_read_with_retry_raises_on_max_attempts_exceeded(self, mock_sleep):
        def failing_call():
            raise urllib.request.URLError("Transient error")
        
        with pytest.raises(urllib.request.URLError):
            _read_with_retry(failing_call, idempotent=True, attempts=3)

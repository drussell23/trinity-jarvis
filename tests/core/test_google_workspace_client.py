"""The Google Workspace client's sign-in: what it says with no token, which
tokens it refuses, and one refresh for callers that arrive together."""
from __future__ import annotations

import asyncio
import json
import time
from contextlib import contextmanager
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.system import google_workspace as gw


@pytest.mark.asyncio
async def test_client_returns_structured_auth_missing_for_email_reads():
    """Unauthenticated Gmail reads should return a structured setup error."""
    from backend.system.google_workspace import (
        AuthState,
        GoogleWorkspaceClient,
        GoogleWorkspaceConfig,
        TokenHealthStatus,
    )

    client = GoogleWorkspaceClient(
        GoogleWorkspaceConfig(
            credentials_path="/tmp/test.json",
            token_path="/tmp/token.json",
        )
    )
    client._ensure_authenticated = AsyncMock(return_value=False)
    client._auth_state = AuthState.UNAUTHENTICATED
    client._token_health = TokenHealthStatus.MISSING

    result = await client.fetch_unread_emails(limit=3)

    assert result["error_code"] == "auth_missing"
    assert "connected" in result["error"].lower()
    assert result["emails"] == []


def test_check_token_health_rejects_missing_required_scopes(tmp_path):
    """Token health must fail when required Workspace scopes are missing."""
    from backend.system.google_workspace import (
        GoogleWorkspaceClient,
        GoogleWorkspaceConfig,
        TokenHealthStatus,
    )

    token_path = tmp_path / "token.json"
    token_path.write_text(
        json.dumps(
            {
                "token": "token-value",
                "refresh_token": "refresh-value",
                "client_id": "client-id",
                "client_secret": "client-secret",
                "expiry": "2099-01-01T00:00:00Z",
                "scopes": [
                    "https://www.googleapis.com/auth/gmail.readonly",
                ],
            }
        ),
        encoding="utf-8",
    )

    client = GoogleWorkspaceClient(
        GoogleWorkspaceConfig(token_path=str(token_path))
    )

    assert client._check_token_health() == TokenHealthStatus.PERMANENTLY_INVALID


class _ExpiredCreds:
    refresh_token = "refresh-value"
    expiry = None
    expired = True

    def __init__(self):
        self.refreshes = 0

    def refresh(self, _request):
        self.refreshes += 1
        time.sleep(0.05)


def _signed_in(monkeypatch, tmp_path):
    """A signed-in client with Google, the disk and the state events stood in for."""
    @contextmanager
    def no_lock(**_kwargs):
        yield None

    client = gw.GoogleWorkspaceClient(gw.GoogleWorkspaceConfig(token_path=str(tmp_path / "token.json")))
    client._creds, client._auth_state, client._authenticated = _ExpiredCreds(), gw.AuthState.AUTHENTICATED, True
    client._acquire_token_file_lock_sync = no_lock
    client._load_credentials_from_disk_sync = MagicMock(return_value=False)
    client._persist_credentials_sync = MagicMock(return_value=True)
    client._validate_current_credentials_scopes = MagicMock(return_value=(True, None))
    client._rebuild_services = AsyncMock()
    client._check_token_health = MagicMock(return_value=gw.TokenHealthStatus.HEALTHY)
    monkeypatch.setattr(gw.google_api, "libs", lambda: SimpleNamespace(
        requests=SimpleNamespace(Request=lambda: "request"),
        exceptions=SimpleNamespace(RefreshError=type("RefreshError", (Exception,), {}))))
    return client


def test_callers_that_arrive_together_share_one_refresh(monkeypatch, tmp_path):
    client = _signed_in(monkeypatch, tmp_path)

    async def three():
        return await asyncio.gather(*(client._refresh_token() for _ in range(3)))
    assert asyncio.run(three()) == [True, True, True]
    assert client._creds.refreshes == 1 and client._auth_state is gw.AuthState.AUTHENTICATED


@pytest.mark.parametrize("scopes, saved, state, transient", [
    ((False, "missing scope"), True, "needs_reauth", 0),
    ((True, None), False, "refreshing", 1)])
def test_a_refresh_that_fails_says_which_way(monkeypatch, tmp_path, scopes, saved, state, transient):
    client = _signed_in(monkeypatch, tmp_path)
    client._validate_current_credentials_scopes.return_value = scopes
    client._persist_credentials_sync.return_value = saved
    assert asyncio.run(client._refresh_token()) is False
    assert client._auth_transient_fail_total == transient
    if state == "refreshing":
        assert client._auth_state is gw.AuthState.REFRESHING
    else:
        assert client._auth_state is not gw.AuthState.AUTHENTICATED
        assert "missing scope" in client._last_auth_failure_reason


# ------------------------------------------------------------------ one operation, its retry and its breaker
class _Breaker:
    def __init__(self):
        self.noted = []

    async def can_execute(self, _name):
        return True

    async def record_success(self, _name):
        self.noted.append("ok")

    async def record_failure(self, _name):
        self.noted.append("failed")


def _operation(*outcomes):
    """An API call that ends as each of *outcomes* says, in turn."""
    left = list(outcomes)

    def call():
        outcome = left.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome
    return call


def _execute(monkeypatch, tmp_path, *outcomes, refreshed=True, rebuild=None):
    client, breaker = _signed_in(monkeypatch, tmp_path), _Breaker()
    client._ensure_valid_token = AsyncMock(return_value=True)
    client._refresh_token = AsyncMock(return_value=refreshed)
    client._rebuild_services = AsyncMock(side_effect=rebuild)
    monkeypatch.setattr(gw, "get_api_circuit_breaker", lambda: breaker)
    real_sleep = asyncio.sleep
    monkeypatch.setattr(gw.asyncio, "sleep", lambda _s: real_sleep(0))
    try:
        ended = asyncio.run(client._execute_with_retry(_operation(*outcomes), api_name="gmail"))
    except Exception as error:  # noqa: BLE001 -- what it raised is what is asked about
        ended = error
    return ended, breaker.noted, client


@pytest.mark.parametrize("outcomes, kw, ended, noted", [
    (("mail",), {}, "mail", ["ok"]),
    ((RuntimeError("401 unauthorized"), "mail"), {}, "mail", ["ok"]),
    ((RuntimeError("401"), ValueError("again")), {}, "again", ["failed"]),
    ((RuntimeError("401"),), {"refreshed": False}, "401", ["failed"]),
    ((ConnectionResetError("gone"), "mail"), {}, "mail", ["ok"]),
    ((RuntimeError("wrong version number"), ValueError("still")), {}, "still", ["failed"]),
    ((ConnectionResetError("gone"),), {"rebuild": OSError("no network")}, "no network", ["failed"]),
    ((ValueError("bad request"),), {}, "bad request", ["failed"]),
])
def test_an_operation_is_retried_once_where_the_cause_was_put_right(monkeypatch, tmp_path, outcomes, kw, ended, noted):
    result, recorded, _client = _execute(monkeypatch, tmp_path, *outcomes, **kw)
    assert str(result) == ended and recorded == noted


def test_a_permanent_auth_failure_is_never_retried_nor_counted_by_the_breaker(monkeypatch, tmp_path):
    result, recorded, client = _execute(monkeypatch, tmp_path, RuntimeError("invalid_grant: revoked"))
    assert "permanently failed" in str(result) and gw.OAUTH_SETUP_COMMAND in str(result)
    assert recorded == [] and client._auth_state is not gw.AuthState.AUTHENTICATED
    client._refresh_token.assert_not_awaited()


# ------------------------------------------------------------------ is the token still good
def test_a_dead_sign_in_heals_only_when_a_valid_token_file_replaces_it(monkeypatch, tmp_path):
    client = _signed_in(monkeypatch, tmp_path)
    token = tmp_path / "token.json"
    token.write_text("{}")
    client._credentials_need_refresh = MagicMock(return_value=False)
    client._auth_state, client._token_mtime = gw.AuthState.NEEDS_REAUTH_GUIDED, token.stat().st_mtime
    assert asyncio.run(client._ensure_valid_token()) is False               # the same file
    client._token_mtime -= 10
    client._check_token_health.return_value = gw.TokenHealthStatus.CORRUPT
    assert asyncio.run(client._ensure_valid_token()) is False               # another file, no better
    client._token_mtime -= 10
    client._check_token_health.return_value = gw.TokenHealthStatus.HEALTHY
    assert asyncio.run(client._ensure_valid_token()) is False               # healed: the next request signs in anew
    assert client._auth_autoheal_total == 1 and client._auth_state is gw.AuthState.UNAUTHENTICATED


def test_a_degraded_sign_in_is_tried_again_spaced_out_and_a_bounded_number_of_times(monkeypatch, tmp_path):
    client = _signed_in(monkeypatch, tmp_path)
    client._auth_state, client._last_auth_probe = gw.AuthState.DEGRADED_VISUAL, time.monotonic()
    assert asyncio.run(client._ensure_valid_token()) is False and client._auth_probe_count == 0      # too soon
    client._last_auth_probe = -1e9
    client._auth_probe_count = client._auth_probe_max
    assert asyncio.run(client._ensure_valid_token()) is False                                        # no tries left
    client._auth_probe_count = 0
    client._load_credentials_from_disk_sync.return_value = True
    client._credentials_need_refresh = MagicMock(return_value=False)
    assert asyncio.run(client._ensure_valid_token()) is True
    assert client._auth_state is gw.AuthState.AUTHENTICATED


# ------------------------------------------------------------------ what is read
def test_unread_mail_skips_what_cannot_be_read(monkeypatch, tmp_path):
    client = _signed_in(monkeypatch, tmp_path)
    service = client._gmail_service = MagicMock()
    messages = service.users.return_value.messages.return_value
    messages.list.return_value.execute.return_value = {
        "messages": [{"id": "a"}, {}, {"id": "broken"}], "resultSizeEstimate": 9}

    def get(id, **_kw):
        if id == "broken":
            raise OSError("gone")
        return SimpleNamespace(execute=lambda: {"id": id, "snippet": "x" * 900, "payload": {"headers": [
            {"name": "From", "value": "Ada"}, {"name": "Message-Id", "value": "<1>"}]}})
    messages.get.side_effect = get
    found = client._fetch_unread_sync(5, "INBOX")
    assert (found["count"], found["total_unread"]) == (1, 9)
    mail = found["emails"][0]
    assert (mail["from"], mail["subject"], mail["message_id"], len(mail["snippet"])) == ("Ada", "(no subject)", "<1>", 500)


def test_an_event_keeps_its_day_its_people_and_its_meeting(monkeypatch, tmp_path):
    client = _signed_in(monkeypatch, tmp_path)
    service = client._calendar_service = MagicMock()
    service.events.return_value.list.return_value.execute.return_value = {"items": [
        {"id": "1", "summary": "Holiday", "start": {"date": "2026-10-16"}, "end": {"date": "2026-10-17"}},
        {"id": "2", "start": {"dateTime": "2026-10-16T09:00:00Z"}, "end": {"dateTime": "2026-10-16T10:00:00Z"},
         "attendees": [{"email": "a@example.com", "responseStatus": "accepted"}],
         "hangoutLink": "https://meet.google.com/x"}]}
    start, end = gw.local_day_window(date(2026, 10, 16))
    found = client._get_events_sync(start, end)
    day, call = found["events"]
    assert found["count"] == 2 and day["is_all_day"] and day["start"] == "2026-10-16" and not call["is_all_day"]
    assert call["title"] == "(No title)" and call["attendees"][0]["response"] == "accepted"
    assert call["meeting_platform"] == "meet.google.com"

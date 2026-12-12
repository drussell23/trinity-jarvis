"""JARVIS presents ONE Reactor credential, and a refused write keeps its data."""
from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path

import pytest

from backend.core import reactor_credential as rc
from backend.core.telemetry_emitter import (
    TelemetryConfig, TelemetryEmitter, TelemetryEvent, TelemetryType, DiskBackedQueue,
)

KEY = "reactor-test-key"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv(rc.ENV_API_KEY, raising=False)
    rc.reset_for_tests()
    yield
    rc.reset_for_tests()


class _Resp:
    def __init__(self, status: int):
        self.status_code = status


class _FakeHttpx:
    """The emitter's non-aiohttp branch: ``await client.post(url, content=, headers=)``."""

    def __init__(self, status: int):
        self.status, self.calls = status, []

    async def post(self, url, content=None, headers=None):
        self.calls.append(dict(headers or {}))
        return _Resp(self.status)


def _emitter(tmp_path: Path, status: int) -> TelemetryEmitter:
    cfg = TelemetryConfig(max_retries=3, retry_base_delay=0.0, retry_max_delay=0.0,
                          circuit_failure_threshold=100, enable_compression=False,
                          queue_dir=str(tmp_path / "q"), telemetry_dir=str(tmp_path / "t"))
    em = TelemetryEmitter(cfg)
    em._http_client = _FakeHttpx(status)
    em._disk_queue = DiskBackedQueue(cfg.queue_dir, max_size=100)
    return em


def _events(n: int, kind=TelemetryType.INTERACTION):
    return [TelemetryEvent(event_id=f"e{i}", event_type=kind, timestamp=time.time(),
                           data={"user_input": "u", "response": "r"}) for i in range(n)]


def test_one_lookup_rule(monkeypatch):
    assert rc.auth_headers() == {}
    monkeypatch.setenv(rc.ENV_API_KEY, f"  {KEY} ")
    assert rc.auth_headers() == {"Authorization": f"Bearer {KEY}"}
    from backend.clients.reactor_core_client import ReactorCoreConfig
    assert ReactorCoreConfig().api_key == KEY


def test_the_emitter_presents_the_key(tmp_path, monkeypatch):
    monkeypatch.setenv(rc.ENV_API_KEY, KEY)
    em = _emitter(tmp_path, 200)
    res = asyncio.run(em._emit_batch(_events(2)))
    assert res.success and em._http_client.calls[0]["Authorization"] == f"Bearer {KEY}"


@pytest.mark.parametrize("status", sorted(rc.REFUSAL_STATUSES))
@pytest.mark.parametrize("kind", [TelemetryType.INTERACTION, TelemetryType.CORRECTION,
                                  TelemetryType.FEEDBACK])
def test_a_refused_write_is_not_retried_and_nothing_is_dropped(tmp_path, caplog, status, kind):
    em = _emitter(tmp_path, status)
    caplog.set_level(logging.WARNING)
    res = asyncio.run(em._emit_batch(_events(3, kind)))
    assert not res.success and res.events_failed == 3
    assert len(em._http_client.calls) == 1                 # no pointless retries
    assert asyncio.run(em._disk_queue.size()) == 3          # all three kept for later
    assert rc.ENV_API_KEY in caplog.text and KEY not in caplog.text


def test_the_refusal_is_explained_once(tmp_path, caplog):
    em = _emitter(tmp_path, 401)
    caplog.set_level(logging.WARNING)
    for _ in range(3):
        asyncio.run(em._emit_batch(_events(1)))
    assert caplog.text.count("Reactor-Core refused") == 1


def test_a_wrong_key_is_named_as_a_mismatch(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv(rc.ENV_API_KEY, KEY)
    caplog.set_level(logging.WARNING)
    asyncio.run(_emitter(tmp_path, 401)._emit_batch(_events(1)))
    assert "differ" in caplog.text and KEY not in caplog.text


class _Ctx:
    def __init__(self, status):
        self.status = status

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def text(self):
        return "refused"

    async def json(self):
        return {}


class _Session:
    def __init__(self, status):
        self.status, self.calls = status, []

    def request(self, method, url, json=None, params=None, headers=None):
        self.calls.append(dict(headers or {}))
        return _Ctx(self.status)


def test_the_client_does_not_retry_a_refused_write(monkeypatch):
    from backend.clients.reactor_core_client import ReactorCoreClient, ReactorCoreConfig
    monkeypatch.setenv(rc.ENV_API_KEY, KEY)
    client = ReactorCoreClient(ReactorCoreConfig())
    client._session = _Session(503)
    assert asyncio.run(client._request("POST", "/api/v1/experiences/stream", json={})) is None
    assert len(client._session.calls) == 1
    assert client._session.calls[0]["Authorization"] == f"Bearer {KEY}"

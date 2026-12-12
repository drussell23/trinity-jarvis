"""§107.6 defect 1 -- the DoubleWord webhook accepted unsigned and replayed
deliveries, and was not rate-limited.

Fixed: no secret -> refused (fail closed); the signed ``webhook-timestamp``
must lie within ``JARVIS_DW_WEBHOOK_TOLERANCE_S`` (default 300 s, the
Standard Webhooks reference tolerance) of the clock; a verified
``webhook-id`` settles at most once inside the window (bounded cache); and
the route shares the per-source rate limiter of the GitHub, CI and generic
routes.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any, Dict, List, Optional, Tuple

import pytest

from backend.core.ouroboros.governance import event_channel as ec
from backend.core.ouroboros.governance.event_channel import EventChannelServer

_KEY = b"0123456789abcdef0123456789abcdef"
_SECRET = "whsec_" + base64.b64encode(_KEY).decode()


class _Registry:
    def __init__(self) -> None:
        self.resolved: List[Tuple[str, str]] = []
        self.rejected: List[Tuple[str, str]] = []

    def resolve(self, batch_id: str, output_file_id: str) -> bool:
        self.resolved.append((batch_id, output_file_id))
        return True

    def reject(self, batch_id: str, reason: str) -> bool:
        self.rejected.append((batch_id, reason))
        return True


class _Content:
    def __init__(self, body: bytes) -> None:
        self._body = body

    async def read(self, n: int) -> bytes:
        return self._body[:n]


class _Request:
    def __init__(self, body: bytes, headers: Dict[str, str]) -> None:
        self.content = _Content(body)
        self.headers = headers


def _body(batch_id: str = "b1") -> bytes:
    return json.dumps({
        "type": "batch.completed",
        "data": {"batch_id": batch_id, "output_file_id": "f1"},
    }).encode()


def _sign(wh_id: str, ts: str, body: bytes, key: bytes = _KEY) -> str:
    mac = hmac.new(key, f"{wh_id}.{ts}.".encode() + body, hashlib.sha256)
    return "v1," + base64.b64encode(mac.digest()).decode()


def _request(
    body: bytes,
    *,
    wh_id: str = "msg_1",
    ts: Optional[int] = None,
    sig: Optional[str] = None,
) -> _Request:
    ts_s = str(int(time.time()) if ts is None else ts)
    return _Request(body, {
        "webhook-id": wh_id,
        "webhook-timestamp": ts_s,
        "webhook-signature": sig if sig is not None else _sign(wh_id, ts_s, body),
    })


@pytest.fixture
def server() -> Tuple[EventChannelServer, _Registry]:
    reg = _Registry()
    return EventChannelServer(router=None, batch_registry=reg), reg


@pytest.fixture
def secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ec, "_DW_WEBHOOK_SECRET", _SECRET)


# ---------------------------------------------------------------------------
# Fail closed without a secret
# ---------------------------------------------------------------------------


async def test_unsigned_post_rejected_without_secret(
    server, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(ec, "_DW_WEBHOOK_SECRET", "")
    srv, reg = server
    resp = await srv._handle_doubleword(_Request(_body(), {}))
    assert resp.status == 503
    assert reg.resolved == [] and reg.rejected == []
    assert "DOUBLEWORD_WEBHOOK_SECRET" in caplog.text


# ---------------------------------------------------------------------------
# Signature
# ---------------------------------------------------------------------------


async def test_valid_delivery_resolves(server, secret) -> None:
    srv, reg = server
    resp = await srv._handle_doubleword(_request(_body()))
    assert resp.status == 200
    assert reg.resolved == [("b1", "f1")]


async def test_rotated_keys_any_v1_signature_matches(server, secret) -> None:
    srv, reg = server
    body = _body()
    ts = str(int(time.time()))
    sig = f"{_sign('msg_1', ts, body, key=b'old-key')} {_sign('msg_1', ts, body)}"
    resp = await srv._handle_doubleword(_request(body, ts=int(ts), sig=sig))
    assert resp.status == 200
    assert reg.resolved


@pytest.mark.parametrize("headers", [
    {},
    {"webhook-id": "msg_1", "webhook-timestamp": "1", "webhook-signature": ""},
    {"webhook-id": "", "webhook-timestamp": "1", "webhook-signature": "v1,x"},
])
async def test_missing_headers_rejected(server, secret, headers) -> None:
    srv, reg = server
    resp = await srv._handle_doubleword(_Request(_body(), headers))
    assert resp.status == 401
    assert reg.resolved == []


async def test_bad_signature_rejected(server, secret) -> None:
    srv, reg = server
    resp = await srv._handle_doubleword(_request(_body(), sig="v1,AAAA"))
    assert resp.status == 401
    assert reg.resolved == []


async def test_tampered_body_rejected(server, secret) -> None:
    srv, reg = server
    ts = int(time.time())
    req = _request(_body("b1"), ts=ts, sig=_sign("msg_1", str(ts), _body("b1")))
    req.content = _Content(_body("b2"))
    resp = await srv._handle_doubleword(req)
    assert resp.status == 401
    assert reg.resolved == []


async def test_malformed_timestamp_rejected(server, secret) -> None:
    srv, reg = server
    body = _body()
    req = _Request(body, {
        "webhook-id": "msg_1",
        "webhook-timestamp": "yesterday",
        "webhook-signature": _sign("msg_1", "yesterday", body),
    })
    resp = await srv._handle_doubleword(req)
    assert resp.status == 401
    assert reg.resolved == []


async def test_malformed_secret_fails_closed(
    server, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ec, "_DW_WEBHOOK_SECRET", "whsec_***not base64***")
    srv, reg = server
    resp = await srv._handle_doubleword(_request(_body()))
    assert resp.status == 401
    assert reg.resolved == []


# ---------------------------------------------------------------------------
# Timestamp tolerance
# ---------------------------------------------------------------------------


async def test_old_timestamp_rejected(server, secret) -> None:
    """The probe: a valid signature dated 1970 was accepted."""
    srv, reg = server
    resp = await srv._handle_doubleword(_request(_body(), ts=0))
    assert resp.status == 401
    assert reg.resolved == []


async def test_future_timestamp_rejected(server, secret) -> None:
    srv, reg = server
    ts = int(time.time()) + ec._DW_WEBHOOK_TOLERANCE_S + 60
    resp = await srv._handle_doubleword(_request(_body(), ts=ts))
    assert resp.status == 401


async def test_timestamp_inside_window_accepted(server, secret) -> None:
    srv, reg = server
    ts = int(time.time()) - ec._DW_WEBHOOK_TOLERANCE_S + 30
    resp = await srv._handle_doubleword(_request(_body(), ts=ts))
    assert resp.status == 200


async def test_tolerance_is_configurable(
    server, secret, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ec, "_DW_WEBHOOK_TOLERANCE_S", 10)
    srv, reg = server
    resp = await srv._handle_doubleword(_request(_body(), ts=int(time.time()) - 60))
    assert resp.status == 401


def test_default_tolerance_is_standard_webhooks_five_minutes() -> None:
    assert ec._DW_WEBHOOK_TOLERANCE_S == 300


# ---------------------------------------------------------------------------
# Replay protection
# ---------------------------------------------------------------------------


async def test_replayed_delivery_settles_once(server, secret) -> None:
    srv, reg = server
    req = _request(_body())
    first = await srv._handle_doubleword(req)
    second = await srv._handle_doubleword(_request(
        _body(), ts=int(req.headers["webhook-timestamp"]),
    ))
    assert first.status == 200
    assert second.status == 200 and "duplicate" in second.text
    assert reg.resolved == [("b1", "f1")]


async def test_distinct_ids_each_settle(server, secret) -> None:
    srv, reg = server
    for i in range(3):
        resp = await srv._handle_doubleword(_request(_body(f"b{i}"), wh_id=f"msg_{i}"))
        assert resp.status == 200
    assert len(reg.resolved) == 3


async def test_replay_cache_expires_with_window(server, secret) -> None:
    srv, _ = server
    old = int(time.time()) - ec._DW_WEBHOOK_TOLERANCE_S - 1
    srv._dw_seen_ids["stale"] = old + ec._DW_WEBHOOK_TOLERANCE_S
    await srv._handle_doubleword(_request(_body(), wh_id="fresh"))
    assert "stale" not in srv._dw_seen_ids
    assert "fresh" in srv._dw_seen_ids


async def test_replay_cache_full_fails_closed(
    server, secret, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ec, "_DW_WEBHOOK_REPLAY_CACHE_MAX", 2)
    srv, reg = server
    for i in range(2):
        assert (await srv._handle_doubleword(
            _request(_body(f"b{i}"), wh_id=f"msg_{i}"))).status == 200
    resp = await srv._handle_doubleword(_request(_body("b9"), wh_id="msg_9"))
    assert resp.status == 503
    assert len(reg.resolved) == 2
    assert len(srv._dw_seen_ids) == 2


# ---------------------------------------------------------------------------
# Rate limit
# ---------------------------------------------------------------------------


async def test_rate_limited_like_other_routes(
    server, secret, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ec, "_MAX_EVENTS_PER_MINUTE", 2)
    srv, reg = server
    statuses = [
        (await srv._handle_doubleword(
            _request(_body(f"b{i}"), wh_id=f"msg_{i}"))).status
        for i in range(3)
    ]
    assert statuses == [200, 200, 429]
    assert len(reg.resolved) == 2
    # A rate-limited delivery is not remembered, so the sender's retry works.
    assert "msg_2" not in srv._dw_seen_ids


async def test_unsigned_flood_does_not_spend_rate_budget(
    server, secret, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ec, "_MAX_EVENTS_PER_MINUTE", 1)
    srv, reg = server
    for _ in range(5):
        assert (await srv._handle_doubleword(
            _request(_body(), sig="v1,AAAA"))).status == 401
    assert (await srv._handle_doubleword(_request(_body()))).status == 200

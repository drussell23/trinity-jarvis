"""Every change O+V asks of J-Prime carries J-Prime's control token.

J-Prime's control routes (lease, adapters, evaluation scopes, unload) refuse a
request without it (jarvis_prime/engine/control_auth.py). These tests run
``training_handoff._http`` -- the one client every caller uses -- against a
stdlib server that behaves like the engine: it publishes where its token file
is, and checks the bearer on anything but a GET.
"""
from __future__ import annotations

import asyncio
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend.core.ouroboros.governance.observability import training_handoff as th


class _Engine:
    """A J-Prime stand-in: ``describe`` is what ``GET /v1/control`` answers
    (None: the route does not exist), ``token`` what the gate accepts."""

    def __init__(self, token: str, describe: Any) -> None:
        self.token = token
        self.describe = describe
        self.seen: List[Dict[str, Any]] = []
        engine = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):  # noqa: D401 -- quiet
                pass

            def _reply(self, code: int, body: Dict[str, Any]) -> None:
                raw = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                engine.seen.append({"method": "GET", "path": self.path,
                                    "auth": self.headers.get("Authorization")})
                if self.path == "/v1/control":
                    if engine.describe is None:
                        return self._reply(404, {"detail": "Not Found"})
                    return self._reply(200, engine.describe)
                return self._reply(200, {"state": "serving"})

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(n)
                auth = self.headers.get("Authorization")
                engine.seen.append({"method": "POST", "path": self.path, "auth": auth})
                if auth != f"Bearer {engine.token}":
                    return self._reply(401, {"error": "control routes need the engine's control token"})
                return self._reply(200, {"ok": True})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def posts(self) -> List[Dict[str, Any]]:
        return [s for s in self.seen if s["method"] == "POST"]


def _token_file(tmp_path: Path, token: str, name: str = "control_token", mode: int = 0o600) -> Path:
    f = tmp_path / "jprime-state" / name
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(token + "\n")
    f.chmod(mode)
    return f


def _file_engine(f: Path, token: str) -> Dict[str, Any]:
    return {"scheme": "bearer", "source": "file", "token_env": None,
            "token_file": str(f), "available": True, "reason": None}


@pytest.fixture
def engine(monkeypatch):
    made: List[_Engine] = []

    def make(token: str, describe: Any) -> _Engine:
        e = _Engine(token, describe)
        made.append(e)
        monkeypatch.setenv("JARVIS_PRIME_URL", e.url)
        return e
    monkeypatch.delenv(th._ENV_CONTROL_TOKEN, raising=False)
    monkeypatch.delenv(th._ENV_CONTROL_TOKEN_FILE, raising=False)
    th._advertised_token_file.clear()
    yield make
    th._advertised_token_file.clear()
    for e in made:
        e.server.shutdown()


def _run(coro):
    return asyncio.run(coro)


def test_a_change_carries_the_token_from_the_file_jprime_advertises(engine, tmp_path):
    f = _token_file(tmp_path, "tok-from-file")
    e = engine("tok-from-file", None)
    e.describe = _file_engine(f, "tok-from-file")
    assert _run(th._http("POST", "/v1/lease/acquire", body={"holder": "t"})) == {"ok": True}
    assert e.posts()[0]["auth"] == "Bearer tok-from-file"


def test_a_read_carries_no_token_and_needs_none(engine):
    e = engine("unused", {"available": False, "reason": "whatever"})
    assert _run(th._http("GET", "/v1/lease"))["state"] == "serving"
    assert [s["auth"] for s in e.seen] == [None], "a GET neither asks for nor sends the token"


def test_an_operator_token_in_the_environment_wins(engine, monkeypatch):
    e = engine("tok-env", None)
    monkeypatch.setenv(th._ENV_CONTROL_TOKEN, "tok-env")
    _run(th._http("POST", "/v1/models/m/evaluation", body={"on": True}))
    assert e.posts()[0]["auth"] == "Bearer tok-env"
    assert not [s for s in e.seen if s["path"] == "/v1/control"], "no discovery needed"


def test_an_explicit_token_file_is_read(engine, tmp_path, monkeypatch):
    f = _token_file(tmp_path, "tok-explicit", name="anything-the-operator-chose")
    e = engine("tok-explicit", None)
    monkeypatch.setenv(th._ENV_CONTROL_TOKEN_FILE, str(f))
    _run(th._http("POST", "/v1/adapters/m/reject", body={"version": "v"}))
    assert e.posts()[0]["auth"] == "Bearer tok-explicit"


@pytest.mark.parametrize("describe,expect", [
    (None, "update jarvis-prime"),
    ({"available": True, "source": "env", "token_env": "JPRIME_CONTROL_TOKEN"}, "same value"),
    ({"available": False, "reason": "control token file x is empty"}, "is empty"),
    ({"available": True, "source": "file", "token_file": ""}, "no token file"),
])
def test_no_credential_is_an_infra_error_and_nothing_is_sent(engine, describe, expect):
    e = engine("never", describe)
    with pytest.raises(th.JPrimeControlAuthError) as ei:
        _run(th._http("POST", "/v1/lease/acquire", body={"holder": "t"}))
    assert expect in str(ei.value)
    assert isinstance(ei.value, th.JPrimeError) and ei.value.status == 0
    assert e.posts() == [], "an unauthenticated change is never sent"


def test_an_unreachable_engine_is_an_infra_error(monkeypatch):
    monkeypatch.delenv(th._ENV_CONTROL_TOKEN, raising=False)
    monkeypatch.delenv(th._ENV_CONTROL_TOKEN_FILE, raising=False)
    th._advertised_token_file.clear()
    monkeypatch.setenv("JARVIS_PRIME_URL", "http://127.0.0.1:9")
    with pytest.raises(th.JPrimeControlAuthError):
        _run(th._http("POST", "/v1/lease/release", body={"token": "x"}))


@pytest.mark.parametrize("name,mode,why", [
    ("id_rsa", 0o600, "not a control_token file"),
    ("control_token", 0o644, "not private"),
])
def test_an_advertised_path_is_trusted_only_if_it_is_jprimes_private_token_file(
        engine, tmp_path, name, mode, why):
    """A process squatting on J-Prime's port must not be able to point this
    side at some other secret and receive it as a bearer token."""
    if os.name == "nt" and mode != 0o600:
        pytest.skip("POSIX permission bits")
    f = _token_file(tmp_path, "some-other-secret", name=name, mode=mode)
    e = engine("x", None)
    e.describe = _file_engine(f, "x")
    with pytest.raises(th.JPrimeControlAuthError) as ei:
        _run(th._http("POST", "/v1/lease/acquire", body={"holder": "t"}))
    assert why in str(ei.value)
    assert e.posts() == []
    assert "some-other-secret" not in str(ei.value)


def test_a_rotated_token_is_found_again_once(engine, tmp_path):
    """J-Prime restarted onto a new token file: the first 401 re-asks where
    the file is and retries exactly once."""
    old = _token_file(tmp_path / "old", "tok-old")
    new = _token_file(tmp_path / "new", "tok-new")
    e = engine("tok-new", None)
    e.describe = _file_engine(old, "tok-old")
    th.control_token(e.url)            # caches the old path
    e.describe = _file_engine(new, "tok-new")
    assert _run(th._http("POST", "/v1/lease/renew", body={"token": "x"})) == {"ok": True}
    assert [p["auth"] for p in e.posts()] == ["Bearer tok-old", "Bearer tok-new"]


def test_a_refused_token_is_reported_not_retried_forever(engine, tmp_path):
    f = _token_file(tmp_path, "tok-wrong")
    e = engine("tok-right", None)
    e.describe = _file_engine(f, "tok-wrong")
    with pytest.raises(th.JPrimeError) as ei:
        _run(th._http("POST", "/v1/lease/acquire", body={"holder": "t"}))
    assert ei.value.status == 401
    assert len(e.posts()) == 2
    assert "tok-wrong" not in str(ei.value)

"""native_auth -- the read-only reader of ``jarvis-audiod auth state``.

A stand-in daemon (a shell script named by JARVIS_AUDIOD_BINARY) answers
with canned JSON; no prompt is ever shown and nothing is written."""
from __future__ import annotations

import asyncio
import json
import stat

import pytest

from backend.voice_unlock import native_auth as na

STATE = {"screenLocked": True, "onConsole": True, "biometry": "touchID",
         "policies": {"biometrics": {"available": True}, "watch": {"available": False, "reason": "watch_not_available"},
                      "biometrics_or_watch": {"available": True}, "device_owner": {"available": True}}}


def fake_daemon(tmp_path, monkeypatch, body: str):
    exe = tmp_path / "jarvis-audiod"
    exe.write_text("#!/bin/sh\n" + body + "\n")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("JARVIS_AUDIOD_BINARY", str(exe))
    return exe


def test_the_state_is_read_and_parsed(tmp_path, monkeypatch):
    reply = json.dumps({"ok": True, "state": STATE})
    fake_daemon(tmp_path, monkeypatch, f"[ \"$1 $2\" = \"auth state\" ] || exit 64\ncat <<'J'\n{reply}\nJ")
    r = asyncio.run(na.read_state())
    assert r.why == "" and r.state.screen_locked is True and r.state.biometry == "touchID"
    assert r.state.can("biometrics") and not r.state.can("watch")
    assert r.state.why_not("watch") == "watch_not_available" and r.state.why_not("biometrics") == ""


@pytest.mark.parametrize("body, says", [
    ("echo not json", "unreadable"),
    ("echo '{\"ok\": false, \"error\": \"boom\"}'", "boom"),
    ("sleep 5", "longer than"),
])
def test_an_unreadable_state_says_why_and_never_raises(tmp_path, monkeypatch, body, says):
    monkeypatch.setenv("JARVIS_NATIVE_AUTH_TIMEOUT_S", "0.5")
    fake_daemon(tmp_path, monkeypatch, body)
    r = asyncio.run(na.read_state())
    assert r.state is None and says in r.why


def test_without_the_daemon_built_it_says_so(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_AUDIOD_BINARY", str(tmp_path / "missing"))
    r = asyncio.run(na.read_state())
    assert r.state is None and "not built" in r.why


def test_the_timeout_is_configured_and_positive(monkeypatch):
    monkeypatch.setenv("JARVIS_NATIVE_AUTH_TIMEOUT_S", "3")
    assert na.state_timeout_s() == 3.0
    for bad in ("0", "-1", "x"):
        monkeypatch.setenv("JARVIS_NATIVE_AUTH_TIMEOUT_S", bad)
        assert na.state_timeout_s() == 10.0

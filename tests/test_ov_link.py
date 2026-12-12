# [Ouroboros] Modified by Ouroboros (op=op-01a16a23-) at 2026-10-23 19:03 UTC
# Reason: `backend/core/ouroboros/cli/ov_link.py` has no corresponding test module. CREATE `tests/test_ov_link.py` containing focu

from __future__ import annotations
import asyncio
import os
import pytest
from pathlib import Path
from unittest.mock import MagicMock, patch
from backend.core.ouroboros.cli.ov_link import (
    EX_USAGE,
    EX_CONFIG,
    EX_UNAVAILABLE,
    _Args,
    _hostname,
    _looks_like_a_name,
    parse,
    run_link,
)

class _FakeConsole:
    def __init__(self):
        self.messages = []

    def print(self, text, markup=False, highlight=False):
        self.messages.append(text)


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    monkeypatch.delenv("JARVIS_LINK_TLS_DIR", raising=False)
    monkeypatch.delenv("JARVIS_LINK_SESSION", raising=False)
    monkeypatch.delenv("JARVIS_LINK_NODE", raising=False)
    monkeypatch.delenv("JARVIS_LINK_PORT", raising=False)
    yield


def test_hostname_fallback():
    with patch("socket.gethostname", side_effect=Exception):
        assert _hostname() == "node"


def test_hostname_normal():
    with patch("socket.gethostname", return_value="test-host"):
        assert _hostname() == "test-host"


def test_looks_like_a_name():
    # Valid names
    assert _looks_like_a_name("example.com") is True
    assert _looks_like_a_name("192.168.1.1") is True
    assert _looks_like_a_name("::1") is True
    assert _looks_like_a_name("fe80::1") is True

    # Invalid names
    assert _looks_like_a_name("https://example.com") is False
    assert _looks_like_a_name("example.com:443") is False
    assert _looks_like_a_name("/path/to/file") is False
    assert _looks_like_a_name(" ") is False
    assert _looks_like_a_name("") is False


def test_parse_no_args():
    args = parse([])
    assert args.mode is None
    assert args.error == ""


def test_parse_help():
    args = parse(["--help"])
    assert args.mode == "help"


def test_parse_unknown_flag():
    args = parse(["--unknown"])
    assert args.error != ""


def test_parse_conflicting_modes():
    args = parse(["--issue-certs", "--serve"])
    assert args.error != ""


def test_parse_connect_requires_host():
    args = parse(["--connect"])
    assert args.error != ""


def test_parse_port_requires_value():
    args = parse(["--port"])
    assert args.error != ""


def test_parse_port_out_of_range():
    args = parse(["--port", "70000"])
    assert args.error != ""


def test_parse_valid_args():
    args = parse([
        "--issue-certs",
        "--server-name", "example.com",
        "--client-name", "client.example.com",
        "--dir", "/tmp/test",
        "--host", "127.0.0.1",
        "--port", "8080",
        "--session", "test-session",
        "--node", "test-node",
        "--force"
    ])
    assert args.mode == "issue"
    assert args.server_names == ["example.com"]
    assert args.client_names == ["client.example.com"]
    assert args.directory == Path("/tmp/test")
    assert args.host == "127.0.0.1"
    assert args.port == 8080
    assert args.session == "test-session"
    assert args.node == "test-node"
    assert args.force is True


def test_run_link_help():
    console = _FakeConsole()
    exit_code = run_link(console, ["--help"])
    assert exit_code == 0
    assert len(console.messages) > 0


def test_run_link_unknown_mode():
    console = _FakeConsole()
    exit_code = run_link(console, ["--unknown"])
    assert exit_code == EX_USAGE


def test_run_link_no_mode():
    console = _FakeConsole()
    exit_code = run_link(console, [])
    assert exit_code == EX_USAGE


def test_run_link_issue_missing_server_name():
    console = _FakeConsole()
    exit_code = run_link(console, ["--issue-certs"])
    assert exit_code == EX_USAGE


def test_run_link_issue_invalid_names():
    console = _FakeConsole()
    exit_code = run_link(console, [
        "--issue-certs",
        "--server-name", "https://example.com"
    ])
    assert exit_code == EX_USAGE


def test_run_link_connect_missing_host():
    console = _FakeConsole()
    exit_code = run_link(console, ["--connect"])
    assert exit_code == EX_USAGE


def test_run_link_connect_invalid_host():
    console = _FakeConsole()
    exit_code = run_link(console, [
        "--connect", "https://example.com"
    ])
    assert exit_code == EX_USAGE


def test_run_link_connect_missing_port():
    console = _FakeConsole()
    exit_code = run_link(console, [
        "--connect", "example.com"
    ])
    assert exit_code == EX_USAGE

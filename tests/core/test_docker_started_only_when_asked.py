"""Docker is started when a lane asks for it -- never because a health check found it absent.

2026-11-16 20:01 (Docker Desktop's own logs): the startup resilience check
found no daemon and ran ``open -a Docker``, up to ten times, at every boot --
a virtual machine of several gigabytes launched into a Mac already at 79%
memory, while the kernel was loading, on a host where nothing runs a
container. ``container_runtime`` already held the rule ("never because JARVIS
booted", auto-start off unless configured); the resilience module had its own
probe and its own recovery beside it.
"""
from __future__ import annotations

import asyncio
import types
from typing import Any, List

import pytest

from backend.core import container_runtime
from backend.core.resilience import startup as resilience


class _Logger:
    def __getattr__(self, name: str) -> Any:
        return lambda *args, **kwargs: None


@pytest.fixture(autouse=True)
def _no_auto_start(monkeypatch):
    monkeypatch.delenv("JARVIS_DOCKER_AUTO_START", raising=False)
    monkeypatch.delenv("DOCKER_AUTO_START", raising=False)
    container_runtime.register_provider(None)
    yield
    container_runtime.register_provider(None)


def _started(monkeypatch) -> resilience.StartupResilience:
    async def absent(timeout_s=None):
        return False
    monkeypatch.setattr(container_runtime, "daemon_responsive", absent)
    manager = resilience.StartupResilience(logger=_Logger())
    asyncio.run(manager.start())
    return manager


def test_a_boot_that_may_not_start_docker_has_no_docker_recovery(monkeypatch):
    manager = _started(monkeypatch)
    try:
        assert manager._docker_recovery is None                  # nothing that could launch it exists
        assert asyncio.run(manager.check_docker(force=True)) is False   # absent is an answer, not a job
    finally:
        asyncio.run(manager.stop())


def test_a_boot_configured_to_start_docker_recovers_it_through_the_one_place_that_may(monkeypatch):
    monkeypatch.setenv("JARVIS_DOCKER_AUTO_START", "true")
    asked: List[str] = []

    async def provider(requester: str) -> bool:
        asked.append(requester)
        return True
    container_runtime.register_provider(provider)
    manager = _started(monkeypatch)
    try:
        recovery = manager._docker_recovery
        assert recovery is not None
        assert asyncio.run(recovery.recover_fn()) is True and asked == ["the startup resilience check"]
    finally:
        asyncio.run(manager.stop())


def test_the_recovery_itself_starts_nothing_where_boot_may_not(monkeypatch):
    """Whoever holds a recovery made earlier: the decision is asked each time."""
    asked: List[str] = []

    async def provider(requester: str) -> bool:
        asked.append(requester)
        return True
    container_runtime.register_provider(provider)

    async def absent(timeout_s=None):
        return False
    monkeypatch.setattr(container_runtime, "daemon_responsive", absent)
    recovery = resilience.create_docker_recovery()
    assert asyncio.run(recovery.recover_fn()) is False and asked == []
    monkeypatch.setenv("JARVIS_DOCKER_AUTO_START", "true")
    assert asyncio.run(recovery.recover_fn()) is True and asked == ["the startup resilience check"]


def _daemon(path: str, status: bytes):
    """A local socket that answers ``/_ping`` like a daemon would."""
    import socket
    import threading
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(path)
    server.listen(4)

    def serve():
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            with conn:
                conn.recv(256)
                conn.sendall(b"HTTP/1.1 " + status + b" X\r\nContent-Length: 2\r\n\r\nOK")
    threading.Thread(target=serve, daemon=True).start()
    return server


def _no_process(monkeypatch):
    import subprocess
    from backend.core import bounded_subprocess

    def refuse(*a, **k):
        raise AssertionError("the Docker probe started a process")

    async def refuse_async(*a, **k):
        raise AssertionError("the Docker probe started a process")
    monkeypatch.setattr(bounded_subprocess, "run_bounded_async", refuse_async)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", refuse_async)
    monkeypatch.setattr(subprocess, "Popen", refuse)


def test_there_is_one_probe_and_it_starts_no_process(monkeypatch):
    import tempfile
    folder = tempfile.mkdtemp(prefix="dk", dir="/tmp")          # a unix socket path must stay short
    _no_process(monkeypatch)
    monkeypatch.setenv("DOCKER_HOST", f"unix://{folder}/up.sock")
    server = _daemon(f"{folder}/up.sock", b"200")
    try:
        assert asyncio.run(container_runtime.daemon_responsive(2.0)) is True
        assert asyncio.run(resilience.create_docker_health_check(timeout=3.0)()) is True     # the same probe
    finally:
        server.close()
    monkeypatch.setenv("DOCKER_HOST", f"unix://{folder}/missing.sock")
    assert asyncio.run(container_runtime.daemon_responsive(2.0)) is False                 # not running: no daemon
    sick = _daemon(f"{folder}/sick.sock", b"500")
    monkeypatch.setenv("DOCKER_HOST", f"unix://{folder}/sick.sock")
    try:
        assert asyncio.run(container_runtime.daemon_responsive(2.0)) is False             # answers, but not 200
    finally:
        sick.close()


@pytest.mark.parametrize("host, tls", [("ssh://me@box", ""), ("tcp://10.0.0.5:2376", "1")])
def test_only_a_host_the_socket_cannot_reach_asks_the_cli_bounded_and_off_the_loop(monkeypatch, host, tls):
    from backend.core import bounded_subprocess
    ran: List[Any] = []

    async def bounded(cmd, **options):
        ran.append((list(cmd), options))
        return types.SimpleNamespace(returncode=0)
    monkeypatch.setattr(bounded_subprocess, "run_bounded_async", bounded)
    monkeypatch.setattr(container_runtime, "docker_binary", lambda: "/usr/local/bin/docker")
    monkeypatch.setenv("DOCKER_HOST", host)
    monkeypatch.setenv("DOCKER_TLS_VERIFY", tls)
    assert asyncio.run(container_runtime.daemon_responsive(2.0)) is True
    assert ran == [(["/usr/local/bin/docker", "info"], {"timeout": 2.0, "key": "docker:probe"})]
    monkeypatch.setattr(container_runtime, "docker_binary", lambda: None)
    assert asyncio.run(container_runtime.daemon_responsive()) is False                    # no CLI: not asked


def test_plain_tcp_is_pinged_not_asked_through_the_cli(monkeypatch):
    import socket
    import threading
    _no_process(monkeypatch)
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)

    def serve():
        conn, _ = server.accept()
        with conn:
            conn.recv(256)
            conn.sendall(b"HTTP/1.1 200 OK\r\n\r\nOK")
    threading.Thread(target=serve, daemon=True).start()
    monkeypatch.setenv("DOCKER_HOST", f"tcp://127.0.0.1:{server.getsockname()[1]}")
    monkeypatch.delenv("DOCKER_TLS_VERIFY", raising=False)
    try:
        assert asyncio.run(container_runtime.daemon_responsive(2.0)) is True
    finally:
        server.close()


def test_a_probe_that_hangs_is_bounded(monkeypatch):
    import time
    _no_process(monkeypatch)
    monkeypatch.setattr(container_runtime, "_answers", lambda timeout: time.sleep(5) or True)
    started = time.monotonic()
    assert asyncio.run(container_runtime.daemon_responsive(0.2)) is False
    assert time.monotonic() - started < 3

"""Ctrl+C belongs to the kernel, not to the web server it embeds (2026-10-16 00:13).

uvicorn's ``serve()`` replaced SIGINT/SIGTERM for as long as it ran, so a
Ctrl+C reached uvicorn -- which quietly stopped the backend -- and never the
kernel's SignalDispatcher. These tests serve a real uvicorn on the main thread
and raise a real SIGINT."""
from __future__ import annotations

import asyncio
import signal
from pathlib import Path

import pytest

uvicorn = pytest.importorskip("uvicorn")


async def _app(scope, receive, send):  # minimal ASGI app
    if scope["type"] == "lifespan":
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                await send({"type": "lifespan.shutdown.complete"})
                return


async def _until_serving(server, task) -> None:
    """Wait on the evidence -- the server says it serves -- and fail with the
    serve task's own error if it ended first (uvicorn exits the process,
    SystemExit, when it cannot bind), instead of polling a flag forever."""
    while not server.started:
        done, _ = await asyncio.wait({task}, timeout=0.05)
        if done:
            try:
                task.result()
            except BaseException as exc:  # noqa: BLE001 -- SystemExit included: reported, not raised
                pytest.fail(f"the server ended before it served: {exc!r}")
            pytest.fail("the server ended before it served, without an error")


def _serve_and_interrupt(server_factory):
    """Serve on this (main) thread, raise SIGINT mid-serve, and report who got
    it: the host's handler, and whether the server decided to exit."""
    received = []
    previous = signal.signal(signal.SIGINT, lambda signum, frame: received.append(signum))
    try:
        config = uvicorn.Config(_app, host="127.0.0.1", port=0, log_level="critical",
                                loop="asyncio", lifespan="on")
        server = server_factory(config)

        async def main():
            task = asyncio.ensure_future(server.serve())
            await _until_serving(server, task)
            # A Python-level handler runs inside raise_signal itself, before it
            # returns: whoever took the signal has decided by the next line.
            signal.raise_signal(signal.SIGINT)
            stole = server.should_exit
            server.should_exit = True  # the owner stops it, as the kernel does
            await asyncio.wait_for(task, timeout=10)
            return stole

        stole = asyncio.run(main())
        return received, stole, signal.getsignal(signal.SIGINT)
    finally:
        signal.signal(signal.SIGINT, previous)


def test_a_plain_server_takes_ctrl_c_from_its_host():
    """The defect, pinned: if this stops holding, uvicorn changed and the
    embedded server may no longer be needed."""
    received, stole, _ = _serve_and_interrupt(uvicorn.Server)
    assert stole is True
    assert not received or received == [signal.SIGINT]  # re-raised only after serve ends


def test_an_embedded_server_leaves_ctrl_c_to_its_host():
    from backend.core.embedded_uvicorn import embedded_server

    received, stole, after = _serve_and_interrupt(embedded_server)
    assert received == [signal.SIGINT]
    assert stole is False
    assert callable(after)


def test_every_in_process_server_is_embedded():
    """The kernel's backend, the co-booted gateway and the async system manager
    all run inside a process whose signals belong to someone else."""
    root = Path(__file__).resolve().parents[2]          # the checkout, whatever the working folder
    for rel in ("unified_supervisor.py", "backend/api/observability_gateway.py",
                "backend/core/async_system_manager.py"):
        src = (root / rel).read_text(encoding="utf-8")
        assert "uvicorn.Server(" not in src, rel
        assert "embedded_server(" in src, rel


# -- logging belongs to the host too (2026-11-14 23:30) --------------------------------------

def _root_queue():
    import logging
    from backend.core.log_queue import QueuedSinks
    queued = QueuedSinks(logging.NullHandler())
    logging.getLogger().addHandler(queued)
    return queued


def test_a_plain_config_closes_the_hosts_log_handlers():
    """The defect, pinned: uvicorn's default log_config runs dictConfig,
    which closes every handler in the process and leaves it attached."""
    import logging
    queued = _root_queue()
    try:
        uvicorn.Config(_app, log_level="critical", loop="asyncio")
        assert queued in logging.getLogger().handlers and queued._closed
    finally:
        logging.getLogger().removeHandler(queued)
        queued.close()


def test_an_embedded_config_leaves_the_hosts_logging_alone():
    import logging
    from backend.core.embedded_uvicorn import embedded_config
    queued = _root_queue()
    try:
        config = embedded_config(_app, log_level="warning", loop="asyncio")
        assert not queued._closed
        assert config.log_config is None
        assert logging.getLogger("uvicorn.error").level == logging.WARNING
    finally:
        logging.getLogger().removeHandler(queued)
        queued.close()


def test_no_in_process_server_builds_its_own_uvicorn_config():
    """Every server on the kernel's loop goes through embedded_config. The
    telemetry broker's gateway is its own process and keeps uvicorn's."""
    import re
    root = Path(__file__).resolve().parents[2]
    own_process = {"backend/core/ouroboros/governance/telemetry_broker.py", "backend/core/embedded_uvicorn.py"}
    offenders = []
    for path in [root / "unified_supervisor.py", *sorted((root / "backend" / "core").rglob("*.py"))]:
        rel = path.relative_to(root).as_posix()
        if rel in own_process:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if re.search(r"\buvicorn\.Config\(", text):
            offenders.append(rel)
    assert offenders == []

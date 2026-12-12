"""The live dashboard runs OUT of the kernel's process, over a local feed.

2026-11-10: the dashboard ran on a daemon thread inside the kernel; Textual
could not install its signal handlers there ("signal only works in main
thread"), died as "Driver must be in application mode", and -- had it worked
-- would have taken the kernel's terminal and its Ctrl+C. Now the kernel
serves its TelemetryBus on a Unix socket and the dashboard is its own
process following it.
"""
from __future__ import annotations

import ast
import asyncio
import json
import os
import signal
import stat
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from backend.core import telemetry_feed as feed
from backend.core.telemetry_contract import TelemetryBus, TelemetryEnvelope

REPO = Path(__file__).resolve().parents[2]


def _envelope(n: int, schema: str = "lifecycle.transition@1.0.0", **payload) -> TelemetryEnvelope:
    return TelemetryEnvelope.create(event_schema=schema, source="test", trace_id=f"t{n}", span_id=f"s{n}",
                                    partition_key="test", payload={"n": n, **payload})


@pytest.fixture
def sock(tmp_path):
    # AF_UNIX paths are short (104 bytes on macOS): a short private directory.
    import tempfile

    d = Path(tempfile.mkdtemp(prefix="jtf", dir="/tmp"))
    yield feed.feed_socket_path(d)
    for p in d.iterdir():
        p.unlink()
    d.rmdir()


@pytest.fixture
async def bus():
    b = TelemetryBus()
    await b.start()
    yield b
    await b.stop()


async def _read_json(reader, timeout=5.0):
    line = await asyncio.wait_for(reader.readline(), timeout=timeout)
    assert line, "feed closed"
    return json.loads(line)


async def _settle(bus, emitted):
    for _ in range(100):
        if bus.delivered_count >= emitted:
            return
        await asyncio.sleep(0.01)


# -- the feed contract ------------------------------------------------------------

async def test_replay_then_live_envelopes_owner_only_socket(sock, bus):
    f = feed.TelemetryFeed(sock, bus)
    assert await f.start()
    try:
        assert stat.S_IMODE(os.stat(sock).st_mode) == 0o600
        for n in range(3):
            bus.emit(_envelope(n))
        await _settle(bus, 3)
        reader, writer = await asyncio.open_unix_connection(str(sock))
        hello = feed.check_hello(await _read_json(reader))
        assert hello["replay"] == 3 and hello["kernel_pid"] == os.getpid() and "bus" in hello
        got = [feed.envelope_from_dict((await _read_json(reader))["envelope"]).payload["n"] for _ in range(3)]
        assert got == [0, 1, 2]
        bus.emit(_envelope(3))
        assert feed.envelope_from_dict((await _read_json(reader))["envelope"]).payload["n"] == 3
        writer.close()
    finally:
        await f.stop()
    assert not sock.exists()
    assert bus.unsubscribe("*", f._on_envelope) is False      # stop detached it from the bus


async def test_heartbeats_carry_the_kernels_bus_metrics(sock, bus, monkeypatch):
    monkeypatch.setenv("JARVIS_TELEMETRY_FEED_HEARTBEAT_S", "0.2")
    f = feed.TelemetryFeed(sock, bus)
    assert await f.start()
    try:
        reader, writer = await asyncio.open_unix_connection(str(sock))
        await _read_json(reader)
        beat = await _read_json(reader, timeout=2.0)
        assert "heartbeat" in beat and set(beat["bus"]) >= {"emitted", "delivered", "dropped"}
        writer.close()
    finally:
        await f.stop()


async def test_a_live_feed_is_never_taken_over_and_a_stale_one_is_replaced(sock, bus):
    first = feed.TelemetryFeed(sock, bus)
    assert await first.start()
    second = feed.TelemetryFeed(sock, TelemetryBus())
    assert await second.start() is False                       # someone answers there
    await second.stop()
    assert sock.exists()                                       # ...and its stop leaves it alone
    await first.stop()

    import socket as _s

    stale = _s.socket(_s.AF_UNIX)
    stale.bind(str(sock))
    stale.close()                                              # a file nobody listens on
    third = feed.TelemetryFeed(sock, bus)
    assert await third.start()
    await third.stop()


async def test_a_slow_dashboard_sheds_its_oldest_and_never_holds_the_bus(sock, bus, monkeypatch):
    monkeypatch.setenv("JARVIS_TELEMETRY_FEED_CLIENT_QUEUE", "5")
    f = feed.TelemetryFeed(sock, bus)
    assert await f.start()
    try:
        reader, writer = await asyncio.open_unix_connection(str(sock))
        await _read_json(reader)
        client = next(iter(f._clients))
        for n in range(50):                                     # far more than it may queue
            client.offer(feed.encode_envelope(_envelope(n)))
        assert len(client.queue) == 5 and client.dropped == 45
        assert [json.loads(l)["envelope"]["payload"]["n"] for l in client.queue] == list(range(45, 50))
        writer.close()
    finally:
        await f.stop()


async def test_dashboards_beyond_the_limit_are_told_why(sock, bus, monkeypatch):
    monkeypatch.setenv("JARVIS_TELEMETRY_FEED_MAX_CLIENTS", "1")
    f = feed.TelemetryFeed(sock, bus)
    assert await f.start()
    try:
        r1, w1 = await asyncio.open_unix_connection(str(sock))
        await _read_json(r1)
        r2, w2 = await asyncio.open_unix_connection(str(sock))
        with pytest.raises(ConnectionRefusedError, match="already attached"):
            feed.check_hello(await _read_json(r2))
        w1.close(), w2.close()
    finally:
        await f.stop()


async def test_an_oversize_envelope_is_counted_not_sent(sock, bus, monkeypatch):
    monkeypatch.setenv("JARVIS_TELEMETRY_FEED_MAX_LINE", "4096")
    f = feed.TelemetryFeed(sock, bus)
    assert await f.start()
    try:
        bus.emit(_envelope(1, blob="x" * 10000))
        await _settle(bus, 1)
        assert f.stats["oversize"] == 1 and len(f._replay) == 0
    finally:
        await f.stop()


def test_the_wire_format_refuses_what_is_not_the_feed():
    with pytest.raises(ValueError):
        feed.check_hello({"something": "else"})
    with pytest.raises(ValueError, match="protocol"):
        feed.check_hello({"feed": "telemetry", "version": feed.PROTOCOL_VERSION + 1})
    with pytest.raises(ValueError, match="lacks"):
        feed.envelope_from_dict({"event_schema": "x"})
    env = _envelope(7)
    wire = json.loads(feed.encode_envelope(env))["envelope"]
    assert feed.envelope_from_dict({**wire, "added_by_a_newer_kernel": 1}) == env


# -- the dashboard follows the feed -------------------------------------------------

async def test_the_dashboard_goes_live_applies_envelopes_and_survives_a_kernel_restart(sock, bus, monkeypatch):
    monkeypatch.setenv("JARVIS_TELEMETRY_FEED_HEARTBEAT_S", "0.2")
    monkeypatch.setenv("JARVIS_TELEMETRY_FEED_IO_TIMEOUT_S", "1.0")
    from backend.core.tui.app import JarvisDashboard

    async def until(predicate, timeout=5.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if predicate():
                return True
            await asyncio.sleep(0.05)
        return False

    f = feed.TelemetryFeed(sock, bus)
    assert await f.start()
    app = JarvisDashboard(socket_path=sock)
    async with app.run_test() as pilot:
        assert await until(lambda: app.link.state == "live")
        bus.emit(_envelope(1, to_state="READY"))
        assert await until(lambda: app.status_data.lifecycle_state == "READY")
        assert app.link.received >= 1 and app.link.bus
        await f.stop()                                          # the kernel goes away
        assert await until(lambda: app.link.state in ("lost", "waiting"))
        f2 = feed.TelemetryFeed(sock, bus)                      # ...and comes back
        assert await f2.start()
        assert await until(lambda: app.link.state == "live", timeout=8.0)
        await pilot.press("ctrl+c")
        await f2.stop()
    assert app.return_code in (None, 0)


# -- out of process: Ctrl+C ends the dashboard, never the kernel -------------------------

_KERNEL = textwrap.dedent("""
    import asyncio, signal, sys
    sys.path.insert(0, sys.argv[2])
    from pathlib import Path
    from backend.core.telemetry_contract import TelemetryBus, TelemetryEnvelope
    from backend.core.telemetry_feed import TelemetryFeed

    async def main():
        bus = TelemetryBus(); await bus.start()
        feed = TelemetryFeed(Path(sys.argv[1]), bus)
        assert await feed.start()
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):     # standard POSIX teardown
            loop.add_signal_handler(sig, stop.set)
        print("ready", flush=True)
        n = 0
        while not stop.is_set():
            n += 1
            bus.emit(TelemetryEnvelope.create(event_schema="lifecycle.transition@1.0.0", source="k",
                     trace_id=str(n), span_id=str(n), partition_key="k", payload={"to_state": "READY"}))
            try:
                await asyncio.wait_for(stop.wait(), 0.2)
            except asyncio.TimeoutError:
                pass
        await feed.stop(); await bus.stop()
        print("clean", flush=True)
    asyncio.run(main())
""")

_DASHBOARD = textwrap.dedent("""
    import asyncio, sys
    sys.path.insert(0, sys.argv[2])
    from pathlib import Path
    from backend.core.tui.app import run_dashboard
    sys.exit(asyncio.run(run_dashboard(Path(sys.argv[1]))))
""")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX pseudo-terminal")
def test_ctrl_c_in_the_dashboard_process_leaves_the_kernel_serving(sock, tmp_path):
    import pty

    (tmp_path / "kernel.py").write_text(_KERNEL)
    (tmp_path / "dashboard.py").write_text(_DASHBOARD)
    kernel = subprocess.Popen([sys.executable, str(tmp_path / "kernel.py"), str(sock), str(REPO)],
                              stdout=subprocess.PIPE, text=True)
    try:
        assert kernel.stdout.readline().strip() == "ready"
        master, slave = pty.openpty()
        dash = subprocess.Popen([sys.executable, str(tmp_path / "dashboard.py"), str(sock), str(REPO)],
                                stdin=slave, stdout=slave, stderr=slave, start_new_session=True)
        os.close(slave)
        try:
            screen = b""
            end = time.monotonic() + 20
            while time.monotonic() < end and b"live" not in screen:   # its status bar: "Kernel:<pid> live"
                import select

                if select.select([master], [], [], 0.2)[0]:
                    try:
                        screen += os.read(master, 65536)
                    except OSError:
                        break
            assert b"live" in screen, screen[-400:]
            os.write(master, b"\x03")                                 # Ctrl+C, typed into the dashboard
            assert dash.wait(timeout=15) == 0
        finally:
            if dash.poll() is None:
                dash.kill()
            os.close(master)

        assert kernel.poll() is None                                  # the kernel never noticed
        import socket as _s

        c = _s.socket(_s.AF_UNIX)
        c.settimeout(5)
        c.connect(str(sock))
        assert json.loads(c.makefile().readline())["feed"] == "telemetry"   # and is still serving
        c.close()

        kernel.send_signal(signal.SIGTERM)                            # explicit teardown: graceful
        assert kernel.wait(timeout=15) == 0
        assert kernel.stdout.readline().strip() == "clean"
        assert not sock.exists()
    finally:
        if kernel.poll() is None:
            kernel.kill()


# -- the kernel no longer hosts a terminal app --------------------------------------------

def test_the_kernel_starts_a_feed_never_a_dashboard_thread():
    src = (REPO / "unified_supervisor.py").read_text()
    assert "start_dashboard(" not in src
    assert "TelemetryFeed(feed_socket_path(LOCKS_DIR))" in src
    tree = ast.parse((REPO / "backend/core/tui/app.py").read_text())
    imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    assert "threading" not in imported
    names = {n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    assert "start_dashboard" not in names and "get_driver_class" not in names and "run_dashboard" in names


def test_the_live_dashboard_flag_is_answered_never_a_kernel_and_leaves_dashboard_alone():
    import unified_supervisor as us

    assert "--live-dashboard" in us._ANSWER_AND_EXIT_FLAGS
    src = (REPO / "unified_supervisor.py").read_text()
    assert 'if getattr(args, "live_dashboard", False):\n        return await handle_live_dashboard()' in src
    # the one-shot status report keeps its flag
    assert "if getattr(args, 'dashboard', False):\n        return await handle_dashboard()" in src
    assert us.create_argument_parser().parse_args(["--live-dashboard"]).live_dashboard is True

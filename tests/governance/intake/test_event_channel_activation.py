"""Phase B Slice 2 — EventChannelServer activation + webhook round-trip.

Integration tests that spin up the **real** EventChannelServer on an
ephemeral port, POST a GitHub ``issues`` webhook payload over HTTP, and
verify the sensor short-circuit produces a ``source="github_issue"``
envelope on the router — shape-identical to the poll path.

This is the end-to-end proof for gap #4 at the HTTP boundary: no
polling, just a push arriving at the event channel and ending as an
IntentEnvelope in the intake router.
"""
from __future__ import annotations

import asyncio
import json
import socket
from pathlib import Path
from typing import Any, Dict, List, Optional

import aiohttp
import pytest

from backend.core.ouroboros.governance.event_channel import EventChannelServer
from backend.core.ouroboros.governance.intake.sensors.github_issue_sensor import (
    GitHubIssueSensor,
)


# ---------------------------------------------------------------------------
# Doubles
# ---------------------------------------------------------------------------

class _SpyRouter:
    def __init__(self) -> None:
        self.envelopes: List[Any] = []

    async def ingest(self, envelope: Any) -> str:
        self.envelopes.append(envelope)
        return "enqueued"


def _sensor(router: Any) -> GitHubIssueSensor:
    return GitHubIssueSensor(
        repo="jarvis",
        router=router,
        poll_interval_s=3600.0,
        repos=(
            ("jarvis", "drussell23/JARVIS-AI-Agent", "backend/"),
        ),
    )


def _payload(action: str = "opened", number: int = 7777) -> dict:
    return {
        "action": action,
        "issue": {
            "number": number,
            "title": "Bug: integration test",
            "body": "Traceback from integration test.",
            "labels": [{"name": "bug"}],
            "created_at": "2026-04-19T22:00:00Z",
            "html_url": f"https://github.com/drussell23/JARVIS-AI-Agent/issues/{number}",
        },
        "repository": {"full_name": "drussell23/JARVIS-AI-Agent"},
    }


@pytest.fixture(autouse=True)
def _no_drift_audit(monkeypatch: Any) -> None:
    """These tests are about the webhook paths: the server's invariant-drift
    boot (a real 34-55 s snapshot on the process pool) is switched off. The
    tests of that boot switch it back on with the capture stubbed (``drift``)."""
    from backend.core.ouroboros.governance import invariant_drift_auditor as aud
    monkeypatch.setattr(aud, "invariant_drift_auditor_enabled", lambda: False)


async def _bound_port(server: EventChannelServer) -> int:
    """Read the ephemeral port the server actually bound to."""
    # aiohttp exposes the concrete TCP socket on the site's server.
    site = server._site
    assert site is not None, "server not started"
    sock = site._server.sockets[0]  # type: ignore[attr-defined]
    return int(sock.getsockname()[1])


# ---------------------------------------------------------------------------
# Integration tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_http_post_issues_opens_routes_to_sensor(
    monkeypatch: Any,
) -> None:
    """Real HTTP POST /webhook/github 'issues/opened' -> envelope on router.

    Proves the full gap #4 path: external HTTP push -> EventChannelServer
    short-circuit -> GitHubIssueSensor.ingest_webhook -> envelope with
    source='github_issue' lands in the router (same shape the poll
    path would produce). Zero polling involved.
    """
    monkeypatch.setenv("JARVIS_GITHUB_WEBHOOK_ENABLED", "true")
    monkeypatch.setenv("JARVIS_EVENT_CHANNELS_ENABLED", "true")

    router = _SpyRouter()
    sensor = _sensor(router)
    server = EventChannelServer(
        router=router,
        port=0,  # ask the OS for an ephemeral port
        host="127.0.0.1",
        github_issue_sensor=sensor,
    )

    await server.start()
    try:
        port = await _bound_port(server)
        url = f"http://127.0.0.1:{port}/webhook/github"
        headers = {
            "Content-Type": "application/json",
            "X-GitHub-Event": "issues",
        }
        async with aiohttp.ClientSession() as client:
            async with client.post(
                url, data=json.dumps(_payload(action="opened", number=111)), headers=headers,
            ) as resp:
                assert resp.status == 200, f"expected 200, got {resp.status}"

        assert len(router.envelopes) == 1, (
            f"expected 1 envelope, got {len(router.envelopes)}"
        )
        env = router.envelopes[0]
        assert env.source == "github_issue"
        assert env.evidence.get("category") == "github_issue"
        assert env.evidence.get("issue_number") == 111
        assert env.evidence.get("via") == "webhook"
        assert env.evidence.get("webhook_action") == "opened"
    finally:
        await server.stop()


@pytest.mark.asyncio
async def test_http_post_closed_action_does_not_emit(monkeypatch: Any) -> None:
    """'issues/closed' is a work-complete signal, not new work. No envelope."""
    monkeypatch.setenv("JARVIS_GITHUB_WEBHOOK_ENABLED", "true")

    router = _SpyRouter()
    sensor = _sensor(router)
    server = EventChannelServer(
        router=router, port=0, host="127.0.0.1",
        github_issue_sensor=sensor,
    )

    await server.start()
    try:
        port = await _bound_port(server)
        url = f"http://127.0.0.1:{port}/webhook/github"
        headers = {"Content-Type": "application/json", "X-GitHub-Event": "issues"}
        async with aiohttp.ClientSession() as client:
            async with client.post(
                url, data=json.dumps(_payload(action="closed")), headers=headers,
            ) as resp:
                assert resp.status == 200
        assert router.envelopes == []
    finally:
        await server.stop()


@pytest.mark.asyncio
async def test_http_post_with_flag_off_falls_through_to_generic_path(
    monkeypatch: Any,
) -> None:
    """Flag off -> short-circuit inactive -> envelope goes through the
    generic ``_route_event`` path, producing ``source='runtime_health'``
    (pre-Slice-1 behavior). Proves the flag is the only switch."""
    monkeypatch.setenv("JARVIS_GITHUB_WEBHOOK_ENABLED", "false")

    router = _SpyRouter()
    sensor = _sensor(router)
    server = EventChannelServer(
        router=router, port=0, host="127.0.0.1",
        github_issue_sensor=sensor,
    )

    await server.start()
    try:
        port = await _bound_port(server)
        url = f"http://127.0.0.1:{port}/webhook/github"
        headers = {"Content-Type": "application/json", "X-GitHub-Event": "issues"}
        async with aiohttp.ClientSession() as client:
            async with client.post(
                url, data=json.dumps(_payload()), headers=headers,
            ) as resp:
                assert resp.status == 200

        # Generic path ran: an envelope WAS produced but with the
        # pre-Slice-1 shape (source='runtime_health'). This is the
        # exact behavior we want to NOT regress when the flag is off.
        assert len(router.envelopes) == 1
        env = router.envelopes[0]
        assert env.source == "runtime_health", (
            f"flag-off path must produce runtime_health envelope, got {env.source}"
        )
    finally:
        await server.stop()


@pytest.mark.asyncio
async def test_health_endpoint_reports_webhook_mode(monkeypatch: Any) -> None:
    """/channel/health exposes github_issue_sensor.webhook_mode + counters."""
    monkeypatch.setenv("JARVIS_GITHUB_WEBHOOK_ENABLED", "true")

    router = _SpyRouter()
    sensor = _sensor(router)
    server = EventChannelServer(
        router=router, port=0, host="127.0.0.1",
        github_issue_sensor=sensor,
    )

    await server.start()
    try:
        port = await _bound_port(server)
        # Fire one webhook first so the counters are non-zero
        async with aiohttp.ClientSession() as client:
            await client.post(
                f"http://127.0.0.1:{port}/webhook/github",
                data=json.dumps(_payload(action="opened", number=42)),
                headers={
                    "Content-Type": "application/json",
                    "X-GitHub-Event": "issues",
                },
            )
            async with client.get(f"http://127.0.0.1:{port}/channel/health") as resp:
                assert resp.status == 200
                body = await resp.json()

        ghis = body.get("github_issue_sensor", {})
        assert ghis.get("wired") is True
        assert ghis.get("webhook_mode") is True
        assert ghis.get("webhooks_emitted") == 1
        assert ghis.get("last_webhook_at", 0) > 0
    finally:
        await server.stop()


@pytest.mark.asyncio
async def test_push_fans_out_to_both_sensors_when_both_flags_on(
    monkeypatch: Any,
) -> None:
    """Slice 5 — single push delivery fans out to DocStaleness AND
    CrossRepoDrift via asyncio.gather. Both sensors observe the event
    concurrently, not sequentially. Proves the dispatcher replaced the
    earlier if/elif short-circuit that starved the second handler.
    """
    monkeypatch.setenv("JARVIS_DOC_STALENESS_WEBHOOK_ENABLED", "true")
    monkeypatch.setenv("JARVIS_CROSS_REPO_DRIFT_WEBHOOK_ENABLED", "true")
    monkeypatch.setenv("JARVIS_EVENT_CHANNELS_ENABLED", "true")

    from backend.core.ouroboros.governance.intake.sensors.doc_staleness_sensor import (
        DocStalenessSensor,
    )
    from backend.core.ouroboros.governance.intake.sensors.cross_repo_drift_sensor import (
        CrossRepoDriftSensor,
    )

    router = _SpyRouter()
    doc = DocStalenessSensor(
        repo="jarvis", router=router, poll_interval_s=86400.0,
        project_root=Path("."), scan_paths=("backend/core/",),
    )
    drift = CrossRepoDriftSensor(
        repo="jarvis", router=router, poll_interval_s=3600.0,
        project_root=Path("."),
    )

    doc_calls: List[int] = []
    drift_calls: List[int] = []

    async def _doc_scan() -> list:
        doc_calls.append(1)
        return []

    async def _drift_scan() -> list:
        drift_calls.append(1)
        return []

    doc.scan_once = _doc_scan  # type: ignore[assignment]
    drift.scan_once = _drift_scan  # type: ignore[assignment]

    server = EventChannelServer(
        router=router, port=0, host="127.0.0.1",
        doc_staleness_sensor=doc,
        cross_repo_drift_sensor=drift,
    )

    await server.start()
    try:
        port = await _bound_port(server)
        url = f"http://127.0.0.1:{port}/webhook/github"
        headers = {"Content-Type": "application/json", "X-GitHub-Event": "push"}

        # Payload touches BOTH a doc-watched .py file AND a drift-watched
        # contract file, so both sensors have reason to react.
        payload = {
            "ref": "refs/heads/main",
            "commits": [
                {
                    "id": "fan-out-test",
                    "added": [],
                    "modified": [
                        "backend/core/ouroboros/governance/op_context.py",
                    ],
                    "removed": [],
                }
            ],
            "repository": {"full_name": "drussell23/JARVIS-AI-Agent"},
        }

        async with aiohttp.ClientSession() as client:
            async with client.post(
                url, data=json.dumps(payload), headers=headers,
            ) as resp:
                assert resp.status == 200

        assert doc_calls == [1], (
            f"DocStaleness must run once, got {doc_calls}"
        )
        assert drift_calls == [1], (
            f"CrossRepoDrift must run once, got {drift_calls}"
        )
    finally:
        await server.stop()


@pytest.mark.asyncio
async def test_push_fan_out_respects_independent_flags(
    monkeypatch: Any,
) -> None:
    """Only the sensor whose flag is on is invoked — the other stays
    idle even when wired. Verifies the dispatcher's per-request flag
    re-check instead of a boot-time capture."""
    monkeypatch.setenv("JARVIS_DOC_STALENESS_WEBHOOK_ENABLED", "true")
    monkeypatch.setenv("JARVIS_CROSS_REPO_DRIFT_WEBHOOK_ENABLED", "false")
    monkeypatch.setenv("JARVIS_EVENT_CHANNELS_ENABLED", "true")

    from backend.core.ouroboros.governance.intake.sensors.doc_staleness_sensor import (
        DocStalenessSensor,
    )
    from backend.core.ouroboros.governance.intake.sensors.cross_repo_drift_sensor import (
        CrossRepoDriftSensor,
    )

    router = _SpyRouter()
    doc = DocStalenessSensor(
        repo="jarvis", router=router, poll_interval_s=86400.0,
        project_root=Path("."), scan_paths=("backend/core/",),
    )
    drift = CrossRepoDriftSensor(
        repo="jarvis", router=router, poll_interval_s=3600.0,
        project_root=Path("."),
    )

    doc_calls: List[int] = []
    drift_calls: List[int] = []

    async def _doc_scan() -> list:
        doc_calls.append(1)
        return []

    async def _drift_scan() -> list:
        drift_calls.append(1)
        return []

    doc.scan_once = _doc_scan  # type: ignore[assignment]
    drift.scan_once = _drift_scan  # type: ignore[assignment]

    server = EventChannelServer(
        router=router, port=0, host="127.0.0.1",
        doc_staleness_sensor=doc,
        cross_repo_drift_sensor=drift,
    )

    await server.start()
    try:
        port = await _bound_port(server)
        payload = {
            "ref": "refs/heads/main",
            "commits": [{
                "id": "c1",
                "added": [],
                "modified": ["backend/core/ouroboros/governance/op_context.py"],
                "removed": [],
            }],
            "repository": {"full_name": "drussell23/JARVIS-AI-Agent"},
        }
        async with aiohttp.ClientSession() as client:
            async with client.post(
                f"http://127.0.0.1:{port}/webhook/github",
                data=json.dumps(payload),
                headers={"Content-Type": "application/json", "X-GitHub-Event": "push"},
            ) as resp:
                assert resp.status == 200

        assert doc_calls == [1], "doc flag is on — sensor must fire"
        assert drift_calls == [], (
            f"drift flag is off — sensor must NOT fire, got {drift_calls}"
        )
    finally:
        await server.stop()


@pytest.mark.asyncio
async def test_slow_sensor_does_not_hang_http_request(monkeypatch: Any) -> None:
    """Sensor.ingest_webhook that hangs must be cut by the 30s wait_for.

    Uses a monkeypatched method that sleeps for 2s and a lowered timeout
    via monkeypatching ``asyncio.wait_for`` — if the channel ever forgot
    its timeout wrapper we'd hang the HTTP worker forever. This proves
    the wrapper is in place.
    """
    monkeypatch.setenv("JARVIS_GITHUB_WEBHOOK_ENABLED", "true")

    router = _SpyRouter()
    sensor = _sensor(router)

    # Replace ingest_webhook with one that sleeps longer than we'll wait.
    # Then monkeypatch asyncio.wait_for in the event_channel module to
    # a 0.2s budget so the test completes quickly while exercising the
    # timeout path.
    async def _slow_ingest(payload: Any) -> bool:
        await asyncio.sleep(2.0)
        return True

    sensor.ingest_webhook = _slow_ingest  # type: ignore[assignment]

    from backend.core.ouroboros.governance import event_channel as ec

    real_wait_for = ec.asyncio.wait_for

    async def _fast_timeout(coro: Any, timeout: float) -> Any:
        return await real_wait_for(coro, timeout=0.2)

    monkeypatch.setattr(ec.asyncio, "wait_for", _fast_timeout)

    server = EventChannelServer(
        router=router, port=0, host="127.0.0.1",
        github_issue_sensor=sensor,
    )

    await server.start()
    try:
        port = await _bound_port(server)
        url = f"http://127.0.0.1:{port}/webhook/github"
        headers = {"Content-Type": "application/json", "X-GitHub-Event": "issues"}
        async with aiohttp.ClientSession() as client:
            # Even with the slow ingest, the HTTP response must come back
            # in under 1s (timeout is 0.2s).
            start = asyncio.get_event_loop().time()
            async with client.post(
                url, data=json.dumps(_payload()), headers=headers,
            ) as resp:
                assert resp.status == 200
            elapsed = asyncio.get_event_loop().time() - start
            assert elapsed < 1.0, (
                f"HTTP request should have completed in <1s (timeout cut at "
                f"0.2s), took {elapsed:.2f}s"
            )
        # Timeout path means emitted=False, so no envelope on router
        assert router.envelopes == []
    finally:
        await server.stop()


# ---------------------------------------------------------------------------
# The drift observer the server starts is the server's to stop
# ---------------------------------------------------------------------------

class _Observer:
    """The invariant-drift observer's lifecycle surface, recorded."""

    def __init__(self, running: bool = False) -> None:
        self.running, self.started, self.stopped = running, 0, 0

    def is_running(self) -> bool:
        return self.running

    def start(self) -> None:
        self.running, self.started = True, self.started + 1

    async def stop(self) -> None:
        self.running, self.stopped = False, self.stopped + 1


@pytest.fixture()
def drift(monkeypatch: Any) -> Dict[str, Any]:
    """start() reaches the drift block: auditor and observer on, a recorded
    observer as the process singleton, no snapshot capture, no bridge."""
    from backend.core.ouroboros.governance import event_channel as ec
    from backend.core.ouroboros.governance import invariant_drift_auditor as aud
    from backend.core.ouroboros.governance import invariant_drift_observer as obs
    from backend.core.ouroboros.governance import invariant_drift_store as store
    from backend.core.ouroboros.governance import invariant_drift_auto_action_bridge as bridge
    state: Dict[str, Any] = {"observer": _Observer()}

    async def _none(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(ec, "_ENABLED", True)
    monkeypatch.setattr(aud, "invariant_drift_auditor_enabled", lambda: True)
    monkeypatch.setattr(aud, "capture_snapshot_async", _none)
    monkeypatch.setattr(store, "install_boot_snapshot_async", _none)
    monkeypatch.setattr(obs, "observer_enabled", lambda: True)
    monkeypatch.setattr(obs, "get_default_observer", lambda: state["observer"])
    monkeypatch.setattr(bridge, "bridge_enabled", lambda: False)
    return state


def _server(port: int = 0) -> EventChannelServer:
    return EventChannelServer(router=_SpyRouter(), port=port, host="127.0.0.1")


async def test_stop_releases_the_port_and_the_observer_it_started(drift: Dict[str, Any]) -> None:
    server = _server()
    await server.start()
    port = await _bound_port(server)
    await server.drift_booted()
    assert drift["observer"].running
    await server.stop()
    assert drift["observer"].stopped == 1 and not drift["observer"].running
    with socket.socket() as again:                    # the listening socket is closed
        again.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        again.bind(("127.0.0.1", port))
    await server.stop()                               # a second stop releases nothing twice
    assert drift["observer"].stopped == 1


async def test_a_start_that_cannot_bind_unwinds_what_it_started(drift: Dict[str, Any]) -> None:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        server = _server(taken.getsockname()[1])
        await server.start()                          # said, not raised (as before)
    await asyncio.sleep(0)
    assert not drift["observer"].running and drift["observer"].stopped == drift["observer"].started
    assert server._site is None and server._resources is None


async def test_a_cancelled_start_unwinds_and_stays_cancelled(drift: Dict[str, Any], monkeypatch: Any) -> None:
    from aiohttp import web

    async def _cancelled(_self: Any) -> None:
        raise asyncio.CancelledError
    monkeypatch.setattr(web.TCPSite, "start", _cancelled)
    server = _server()
    with pytest.raises(asyncio.CancelledError):
        await server.start()
    await asyncio.sleep(0)
    assert not drift["observer"].running and drift["observer"].stopped == drift["observer"].started
    assert server._resources is None


async def test_an_observer_someone_else_runs_stays_running(drift: Dict[str, Any]) -> None:
    """The governed loop boots the same singleton; the server only joined it."""
    drift["observer"] = _Observer(running=True)
    server = _server()
    await server.start()
    await server.drift_booted()
    await server.stop()
    assert drift["observer"].stopped == 0 and drift["observer"].running


async def test_one_resource_failing_to_close_does_not_keep_the_rest(drift: Dict[str, Any]) -> None:
    class _Stubborn(_Observer):
        async def stop(self) -> None:
            raise RuntimeError("will not stop")
    drift["observer"] = _Stubborn()
    server = _server()
    await server.start()
    port = await _bound_port(server)
    await server.drift_booted()
    await server.stop()                               # NEVER raises
    with socket.socket() as again:
        again.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        again.bind(("127.0.0.1", port))


# ---------------------------------------------------------------------------
# The drift snapshot comes up beside the server, never in front of it
# ---------------------------------------------------------------------------

@pytest.fixture()
def slow_snapshot(drift: Dict[str, Any], monkeypatch: Any) -> Dict[str, Any]:
    """A boot snapshot that takes as long as the test says (the real one: 34-55 s)."""
    from backend.core.ouroboros.governance import invariant_drift_auditor as aud
    drift["release"], drift["cancelled"] = asyncio.Event(), []

    async def _capture(*_a: Any, **_k: Any) -> None:
        try:
            await drift["release"].wait()
        except asyncio.CancelledError:
            drift["cancelled"].append(1)
            raise
    monkeypatch.setattr(aud, "capture_snapshot_async", _capture)
    return drift


async def test_the_port_is_open_while_the_snapshot_is_still_being_taken(slow_snapshot: Dict[str, Any]) -> None:
    server = _server()
    await asyncio.wait_for(server.start(), 5)         # does not wait for the snapshot
    port = await _bound_port(server)
    with socket.create_connection(("127.0.0.1", port), timeout=5):
        pass                                          # listening already
    assert not slow_snapshot["observer"].running     # the observer follows the snapshot
    slow_snapshot["release"].set()
    await asyncio.wait_for(server.drift_booted(), 5)
    assert slow_snapshot["observer"].running
    await server.stop()
    assert not slow_snapshot["observer"].running


async def test_stop_during_the_snapshot_cancels_it_and_starts_nothing(slow_snapshot: Dict[str, Any]) -> None:
    server = _server()
    await server.start()
    await asyncio.sleep(0)
    await asyncio.wait_for(server.stop(), 5)
    assert slow_snapshot["cancelled"] == [1]
    assert slow_snapshot["observer"].started == 0 and not slow_snapshot["observer"].running
    await asyncio.wait_for(server.drift_booted(), 5)  # a waiter is never left hanging


async def test_a_failed_snapshot_still_brings_the_observer_up(drift: Dict[str, Any], monkeypatch: Any, caplog: Any) -> None:
    from backend.core.ouroboros.governance import invariant_drift_auditor as aud

    async def _broken(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("pool gone")
    monkeypatch.setattr(aud, "capture_snapshot_async", _broken)
    server = _server()
    await server.start()
    await server.drift_booted()
    assert drift["observer"].running and "boot snapshot failed" in caplog.text
    await server.stop()
    assert not drift["observer"].running


async def test_the_bridge_is_installed_before_the_observer_starts(drift: Dict[str, Any], monkeypatch: Any) -> None:
    from backend.core.ouroboros.governance import invariant_drift_auto_action_bridge as bridge
    order: List[str] = []
    monkeypatch.setattr(bridge, "bridge_enabled", lambda: True)
    monkeypatch.setattr(bridge, "install_auto_action_bridge", lambda: order.append("bridge"))
    real_start = drift["observer"].start
    drift["observer"].start = lambda: (order.append("observer"), real_start())
    server = _server()
    await server.start()
    await server.drift_booted()
    await server.stop()
    assert order == ["bridge", "observer"]


async def test_with_the_auditor_off_there_is_no_drift_boot(drift: Dict[str, Any], monkeypatch: Any) -> None:
    from backend.core.ouroboros.governance import invariant_drift_auditor as aud
    monkeypatch.setattr(aud, "invariant_drift_auditor_enabled", lambda: False)
    server = _server()
    await server.start()
    await asyncio.wait_for(server.drift_booted(), 1)
    await server.stop()
    assert drift["observer"].started == 0


async def test_drift_booted_waits_for_the_boot_and_no_longer(slow_snapshot: Dict[str, Any]) -> None:
    server = _server()
    await server.start()
    waiter = asyncio.ensure_future(server.drift_booted())
    for _ in range(5):
        await asyncio.sleep(0)
    assert not waiter.done()                          # the snapshot is still being taken
    slow_snapshot["release"].set()
    await server.drift_booted()                       # awaited directly: no extra ticks lent
    assert slow_snapshot["observer"].running and waiter.done()
    await server.stop()


async def test_the_boot_snapshot_installed_is_the_one_captured(drift: Dict[str, Any], monkeypatch: Any) -> None:
    from backend.core.ouroboros.governance import invariant_drift_auditor as aud
    from backend.core.ouroboros.governance import invariant_drift_store as store
    taken, installed = object(), []

    async def _capture(*_a: Any, **_k: Any) -> Any:
        return taken

    async def _install(*, snapshot: Any) -> None:
        installed.append(snapshot)
    monkeypatch.setattr(aud, "capture_snapshot_async", _capture)
    monkeypatch.setattr(store, "install_boot_snapshot_async", _install)
    server = _server()
    await server.start()
    await server.drift_booted()
    await server.stop()
    assert installed == [taken]


async def test_a_bridge_switched_off_is_not_installed(drift: Dict[str, Any], monkeypatch: Any) -> None:
    from backend.core.ouroboros.governance import invariant_drift_auto_action_bridge as bridge
    installed: List[int] = []
    monkeypatch.setattr(bridge, "install_auto_action_bridge", lambda: installed.append(1))
    server = _server()
    await server.start()
    await server.drift_booted()
    await server.stop()
    assert installed == [] and drift["observer"].started == 1


async def test_an_observer_switched_off_is_not_started(drift: Dict[str, Any], monkeypatch: Any) -> None:
    from backend.core.ouroboros.governance import invariant_drift_observer as obs
    monkeypatch.setattr(obs, "observer_enabled", lambda: False)
    server = _server()
    await server.start()
    await server.drift_booted()
    await server.stop()
    assert drift["observer"].started == 0


async def test_an_observer_that_will_not_stop_is_said(drift: Dict[str, Any], caplog: Any) -> None:
    class _Stubborn(_Observer):
        async def stop(self) -> None:
            raise RuntimeError("will not stop")
    drift["observer"] = _Stubborn()
    server = _server()
    await server.start()
    await server.drift_booted()
    await server.stop()
    assert "observer stop failed" in caplog.text


async def test_a_resource_that_fails_to_close_is_said_and_stop_still_returns(monkeypatch: Any, caplog: Any) -> None:
    from aiohttp import web

    async def _broken(_self: Any) -> None:
        raise RuntimeError("socket will not close")
    monkeypatch.setattr(web.AppRunner, "cleanup", _broken)
    server = _server()
    await server.start()
    await server.stop()                               # NEVER raises
    assert "releasing what stop held failed" in caplog.text and server._resources is None

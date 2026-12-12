"""The cost tracker's redis subscriber survives being idle.

Live, 2026-11-10: ``cost-tracker (optional): Pub/Sub listener error ...
IndexError: string index out of range`` in redis-py's ``handle_message``.
The subscriber shared the command client's 5 s read timeout, so every quiet
5 s it timed out, was torn down, and handed its connection back to the shared
pool mid-reply; a stale string reply then reached the pubsub parser, which
(decoding to str) indexed it as a message.
"""
from __future__ import annotations

import asyncio
import json
import socket
import uuid

import pytest

from backend.core import cost_tracker as ct


def _redis_up() -> bool:
    try:
        with socket.create_connection(("localhost", 6379), timeout=0.5):
            return True
    except OSError:
        return False


needs_redis = pytest.mark.skipif(not _redis_up(), reason="needs a local redis on :6379")


def test_text_is_decoded_and_everything_else_passes_through():
    assert ct._redis_text(b"jarvis:cost:updates") == "jarvis:cost:updates"
    assert ct._redis_text("already") == "already"
    assert ct._redis_text(3) == 3


@pytest.mark.parametrize("raw", ["", "x", "0", "-1"])
def test_a_health_interval_that_is_not_positive_is_the_default(monkeypatch, raw):
    monkeypatch.setenv("JARVIS_REDIS_PUBSUB_HEALTH_S", raw)
    assert ct._positive_float_env("JARVIS_REDIS_PUBSUB_HEALTH_S", 30.0) == 30.0


def test_the_subscriber_never_uses_the_command_clients_pool():
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(ct))
    calls = [ast.unparse(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)]
    assert "self._redis.pubsub" not in calls
    assert "self._redis_sub.pubsub" in calls


class _FreezableProxy:
    """A TCP proxy to the local redis whose EXISTING connections can be
    frozen: sockets stay open, nothing is forwarded either way -- a network
    partition that never closes the connection (half-open). Connections made
    after the freeze forward normally, as a fresh socket would."""

    def __init__(self):
        self.connections = 0
        self._links = []                      # [frozen flag holder]

    async def start(self):
        self._server = await asyncio.start_server(self._accept, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def _accept(self, reader, writer):
        self.connections += 1
        up_r, up_w = await asyncio.open_connection("localhost", 6379)
        link = {"frozen": False}
        self._links.append(link)

        async def pipe(src, dst):
            try:
                while True:
                    data = await src.read(65536)
                    if not data:
                        break
                    while link["frozen"]:
                        await asyncio.sleep(3600)  # held open, never forwarded
                    dst.write(data)
                    await dst.drain()
            except (asyncio.CancelledError, ConnectionError, OSError):
                pass

        await asyncio.gather(pipe(reader, up_w), pipe(up_r, writer))

    def freeze_existing(self):
        for link in self._links:
            link["frozen"] = True

    async def close(self):
        self._server.close()


def _tracker(monkeypatch, *, port=6379, health=0.5, timeout=0.5):
    import redis.asyncio as aioredis

    tracker = ct.CostTracker.__new__(ct.CostTracker)
    tracker.config = type("C", (), {"redis_pubsub_health_s": health, "redis_pubsub_timeout_s": timeout,
                                    "redis_password": None, "redis_host": "127.0.0.1",
                                    "redis_port": port, "redis_db": 0})()
    tracker._aioredis, tracker._redis_sub, tracker._redis, tracker._redis_pubsub = aioredis, None, None, None
    seen, failures = [], []

    async def _broadcast(ch, data):
        return None

    async def _notify(name, data):
        seen.append((name, data))
    tracker._broadcast_to_websockets, tracker._notify_event = _broadcast, _notify
    monkeypatch.setattr(ct, "log_component_failure", lambda *a, **k: failures.append((a, k)))
    return tracker, seen, failures


async def _publish_until_seen(seen, channel, marker, within=8.0):
    import redis.asyncio as aioredis

    pub = aioredis.from_url("redis://localhost:6379/0", decode_responses=True, socket_timeout=5.0)
    try:
        loop = asyncio.get_running_loop()
        end = loop.time() + within
        while loop.time() < end:
            await pub.publish(channel, json.dumps({"marker": marker}))
            for _ in range(5):
                if any(d == {"marker": marker} for _, d in seen):
                    return True
                await asyncio.sleep(0.1)
        return False
    finally:
        await pub.aclose()


async def _stop(tracker, task):
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    await asyncio.wait_for(tracker._shutdown_redis(), 5)


@needs_redis
async def test_an_idle_subscriber_stays_subscribed_and_still_receives(monkeypatch):
    tracker, seen, failures = _tracker(monkeypatch)
    tracker._redis_pubsub = await tracker._new_subscription()
    task = asyncio.create_task(tracker._pubsub_listener_loop())
    try:
        await asyncio.sleep(3.0)          # six ping intervals; the old code timed out at 5 s
        assert await _publish_until_seen(seen, ct.REDIS_CHANNEL_ALERTS, uuid.uuid4().hex, within=2.0)
        assert failures == [] and not task.done()
    finally:
        await _stop(tracker, task)


@needs_redis
async def test_a_half_open_link_is_found_dead_and_rebuilt(monkeypatch, caplog):
    import logging

    proxy = await _FreezableProxy().start()
    tracker, seen, failures = _tracker(monkeypatch, port=proxy.port, health=0.3, timeout=0.3)
    tracker._redis_pubsub = await tracker._new_subscription()
    task = asyncio.create_task(tracker._pubsub_listener_loop())
    try:
        assert await _publish_until_seen(seen, ct.REDIS_CHANNEL_BUDGET, "before", within=3.0)
        before = proxy.connections
        proxy.freeze_existing()              # the partition: open sockets, no bytes
        seen.clear()
        with caplog.at_level(logging.INFO, logger=ct.logger.name):
            # found within health + timeout, rebuilt after the first backoff
            assert await _publish_until_seen(seen, ct.REDIS_CHANNEL_BUDGET, "after", within=8.0)
        assert proxy.connections > before
        said = [r.getMessage() for r in caplog.records]
        assert sum("link lost" in m for m in said) == 1 and any("presumed dead" in m for m in said)
        assert failures == [] and not task.done()
    finally:
        await _stop(tracker, task)
        await proxy.close()


@needs_redis
async def test_shutdown_does_not_wait_on_a_dead_link(monkeypatch):
    proxy = await _FreezableProxy().start()
    tracker, seen, failures = _tracker(monkeypatch, port=proxy.port, health=30.0, timeout=0.3)
    tracker._redis_pubsub = await tracker._new_subscription()
    proxy.freeze_existing()
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    await asyncio.wait_for(tracker._shutdown_redis(), 5)
    assert loop.time() - t0 < 2.0
    await proxy.close()


async def test_a_step_that_never_finishes_is_bounded(monkeypatch):
    tracker, _, _ = _tracker(monkeypatch, timeout=0.05)
    with pytest.raises(asyncio.TimeoutError, match="ping did not finish"):
        await tracker._pubsub_bounded(asyncio.sleep(3600), "ping")


def test_the_subscriber_does_not_use_redis_pys_own_health_check():
    import ast
    import inspect

    src = ast.unparse(ast.parse(inspect.getsource(ct.CostTracker._new_subscription).strip()))
    code_only = src.split('"""')[-1]
    assert "health_check_interval" not in code_only and "ignore_subscribe_messages" not in code_only

"""local_model_residency -- a local model leaves RAM while the Mac thrashes.

2026-11-09: JARVIS's local J-Prime (Ollama, 2.1 GB, mmap off) generated for
45 s and 33 s while the operator heard crackle on a Mac with swap 92% full."""
from __future__ import annotations

import asyncio
import types

import pytest
from aiohttp import web

from backend.core import local_model_residency as lmr


@pytest.fixture(autouse=True)
def _fresh():
    lmr.reset_for_tests()
    yield
    lmr.reset_for_tests()


def test_only_this_machine_is_local():
    assert lmr.is_loopback("127.0.0.1") and lmr.is_loopback("::1") and lmr.is_loopback("localhost")
    assert not lmr.is_loopback("34.45.154.209") and not lmr.is_loopback("")


async def _fake_ollama(loaded):
    unloaded = []

    async def ps(_):
        return web.json_response({"models": [{"name": n} for n in loaded]})

    async def generate(request):
        body = await request.json()
        if body.get("keep_alive") == 0:
            unloaded.append(body["model"])
        return web.json_response({"done": True})
    app = web.Application()
    app.router.add_get("/api/ps", ps)
    app.router.add_post("/api/generate", generate)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return runner, port, unloaded


def test_thrashing_unloads_a_local_ollama_and_parks_it_until_healthy(monkeypatch):
    async def go():
        runner, port, unloaded = await _fake_ollama(["jarvis-prime:latest"])
        monkeypatch.setattr(lmr, "_endpoint", lambda: ("127.0.0.1", port))
        try:
            lmr.on_thrash("thrashing")
            await asyncio.gather(*list(lmr._STATE.tasks))
            assert unloaded == ["jarvis-prime:latest"]
            assert lmr.parked_reason("127.0.0.1").startswith("memory thrashing")
            assert lmr.parked_reason("34.45.154.209") == ""          # a remote J-Prime is never parked
            lmr.on_thrash("emergency")                                # still parked; no second unload
            await asyncio.sleep(0)
            assert unloaded == ["jarvis-prime:latest"] and lmr.status()["parked"]
            lmr.on_thrash("healthy")
            assert lmr.parked_reason("127.0.0.1") == "" and not lmr.status()["parked"]
        finally:
            await runner.cleanup()
    asyncio.run(go())


def test_an_endpoint_that_is_not_an_ollama_is_left_alone(monkeypatch):
    async def go():
        app = web.Application()
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        monkeypatch.setattr(lmr, "_endpoint", lambda: ("127.0.0.1", port))
        try:
            lmr.on_thrash("thrashing")
            await asyncio.gather(*list(lmr._STATE.tasks))
            assert lmr.status()["unloaded"] == []
            assert lmr.parked_reason("127.0.0.1") == ""      # memory alone never parks a local endpoint
        finally:
            await runner.cleanup()
    asyncio.run(go())


def test_it_subscribes_once_per_detector_and_acts_on_a_pressure_already_there(monkeypatch):
    from backend.core import memory_quantizer as mq

    got = []
    q = types.SimpleNamespace(thrash_state="healthy", register_thrash_callback=got.append)
    monkeypatch.setattr(mq, "get_memory_quantizer_instance", lambda: q)
    assert lmr.ensure_registered() and lmr.ensure_registered()
    assert got == [lmr.on_thrash]
    monkeypatch.setattr(mq, "get_memory_quantizer_instance", lambda: None)
    lmr.reset_for_tests()
    assert lmr.ensure_registered() is False


def test_the_prime_client_refuses_a_parked_local_model_at_once():
    from backend.core.prime_client import PrimeClient

    client = PrimeClient.__new__(PrimeClient)
    client._initialized = True
    client._config = types.SimpleNamespace(prime_host="127.0.0.1")
    lmr._STATE.parked, lmr._STATE.reason = True, "memory emergency: the local model is parked"
    with pytest.raises(lmr.LocalModelParked, match="parked"):
        asyncio.run(client._execute_request(types.SimpleNamespace()))


# --------------------------------------------------------------- one composer for web answers

def _agent(monkeypatch):
    from backend.neural_mesh.agents import web_search_agent as wsa

    agent = wsa.WebSearchAgent.__new__(wsa.WebSearchAgent)
    return agent, wsa


REPORT = {"summary": "raw page text", "key_points": []}
SOURCES = [{"url": "https://example.org/a", "title": "A", "content_excerpt": "Reaves scored 40."}]


def test_web_answers_are_composed_by_the_conversations_own_brain(monkeypatch):
    from backend.core import voice_brain_lane as lane

    agent, wsa = _agent(monkeypatch)
    seen = {}

    async def complete(role, messages, *, caller_id, max_tokens=None):
        seen.update(role=role, caller=caller_id, user=messages[-1]["content"])
        return "Reaves scored 40 [1]."
    monkeypatch.setattr(lane, "complete", complete)
    monkeypatch.setattr(lane, "brain_config", lambda role: object())

    async def no_local():
        raise AssertionError("the local model must not be asked")
    monkeypatch.setattr("backend.core.prime_client.get_prime_client", no_local)
    out = asyncio.run(agent._compose_answer("latest NBA", REPORT, SOURCES))
    assert out == "Reaves scored 40 [1]." and seen["role"] == lane.FAST and "Reaves scored 40." in seen["user"]


def test_without_the_lane_the_local_model_then_the_extract_answer(monkeypatch):
    from backend.core import voice_brain_lane as lane

    agent, wsa = _agent(monkeypatch)

    async def off(*a, **k):
        raise lane.BrainFault("lane_off", "switched off")
    monkeypatch.setattr(lane, "complete", off)
    monkeypatch.setattr(lane, "brain_config", lambda role: object())

    async def parked():
        raise lmr.LocalModelParked("memory thrashing: the local model is parked")
    monkeypatch.setattr("backend.core.prime_client.get_prime_client", parked)
    assert asyncio.run(agent._compose_answer("latest NBA", REPORT, SOURCES)) == "raw page text"

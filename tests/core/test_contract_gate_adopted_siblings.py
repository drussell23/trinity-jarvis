"""The boot contract gate and the siblings Trinity adopts.

Live, 2026-11-10: Trinity adopted the Ollama-compatible engine on :11434 as
J-Prime (its declared probe, /api/version, answered), then the contract gate
asked that engine for J-Prime's /health, got 404, and marked the Mind ERROR.
And the Reactor handshake -- a POST -- went without the credential Reactor
demands of every mutation, so it was reported "incompatible" (HTTP 503).
"""
from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

import aiohttp
import pytest
from aiohttp import web

from backend.core import reactor_credential
from backend.core.cross_repo_contract_enforcer import ContractTarget, CrossRepoContractEnforcer
from backend.core.ouroboros.governance import trinity_siblings as ts


@pytest.mark.parametrize("name, key", [("jarvis-prime", "jprime"), ("jarvis_prime", "jprime"),
                                       ("reactor-core", "reactor"), ("REACTOR_CORE", "reactor"),
                                       ("frontend", ""), ("", "")])
def test_one_name_for_a_sibling_in_either_spelling(name, key):
    assert ts.sibling_key_for(name) == key


def test_an_endpoint_is_the_siblings_own_only_at_its_declared_address(monkeypatch):
    monkeypatch.setenv("JARVIS_PRIME_URL", "http://127.0.0.1:11434")
    assert ts.declared_at("jprime", "http://localhost:11434")          # loopback spellings are one host
    assert ts.declared_at("jprime", "http://[::1]:11434/")
    assert not ts.declared_at("jprime", "http://localhost:8000")
    assert not ts.declared_at("jprime", "http://10.0.0.5:11434")
    assert not ts.declared_at("nobody", "http://localhost:11434")


def _kernel(states):
    from unified_supervisor import JarvisSystemKernel

    k = SimpleNamespace(logger=logging.getLogger("test.contract"), _component_status={
        "jarvis_prime": {"readiness": {}}, "reactor_core": {}})
    return k, JarvisSystemKernel._contract_targets_not_adopted


def _target(name, endpoint):
    return ContractTarget(name=name, endpoint=endpoint, health_schema_key="x", min_api_version="0.0.0",
                          max_api_version="9.9.9")


@pytest.mark.parametrize("state, judged_by_gate", [("serving", False), ("lent", False), ("down", True),
                                                    ("unknown", True)])
async def test_an_adopted_sibling_is_judged_by_its_declaration(monkeypatch, state, judged_by_gate):
    monkeypatch.setenv("JARVIS_PRIME_URL", "http://127.0.0.1:11434")
    monkeypatch.setattr(ts, "sibling_runtime_state", lambda key: state)
    kernel, method = _kernel(state)
    targets = [_target("jarvis_prime", "http://localhost:11434")]
    left = await method(kernel, targets, phase="trinity_boot")
    assert (left == targets) is judged_by_gate
    if not judged_by_gate:
        assert kernel._component_status["jarvis_prime"]["readiness"]["contract_proof"] == f"declaration:{state}"


async def test_a_target_elsewhere_than_the_declaration_is_still_checked(monkeypatch):
    monkeypatch.setenv("JARVIS_PRIME_URL", "http://127.0.0.1:11434")
    monkeypatch.setattr(ts, "sibling_runtime_state", lambda key: "serving")
    kernel, method = _kernel("serving")
    targets = [_target("jarvis_prime", "http://34.1.2.3:8000"), _target("frontend", "http://localhost:3000")]
    assert await method(kernel, targets, phase="trinity_boot") == targets


# -- the reactor handshake carries the reactor credential -----------------------

@pytest.fixture
async def reactor():
    seen = []

    async def handshake(request):
        seen.append(request.headers.get("Authorization"))
        if request.headers.get("Authorization") != "Bearer k-123":
            return web.json_response({"error": "mutations disabled: set REACTOR_CORE_API_KEY"}, status=503)
        return web.json_response({"accepted": True, "component_instance_id": "r", "api_version": "1.0.0",
                                  "capabilities": [], "metadata": {}})

    app = web.Application()
    app.router.add_post("/lifecycle/handshake", handshake)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}", seen
    await runner.cleanup()


async def _handshake(endpoint, credential):
    enforcer = CrossRepoContractEnforcer("k", local_protocol_version="0.0.0")
    target = ContractTarget(name="reactor_core", endpoint=endpoint, health_schema_key="reactor:/health",
                            min_api_version="0.0.0", max_api_version="9999.0.0", credential=credential)
    async with aiohttp.ClientSession() as session:
        return await enforcer._perform_handshake(session, target, {})


async def test_the_handshake_presents_the_reactor_credential(reactor, monkeypatch):
    endpoint, seen = reactor
    monkeypatch.setenv("REACTOR_CORE_API_KEY", "k-123")
    result = await _handshake(endpoint, "reactor")
    assert seen == ["Bearer k-123"]
    assert not result[1].startswith("handshake_http_") and "credential" not in result[1]


async def test_a_refused_credential_is_said_as_one(reactor, monkeypatch, caplog):
    endpoint, seen = reactor
    monkeypatch.delenv("REACTOR_CORE_API_KEY", raising=False)
    reactor_credential.reset_for_tests()
    with caplog.at_level(logging.WARNING, logger=reactor_credential.logger.name):
        ok, reason, *_ = await _handshake(endpoint, "reactor")
        await _handshake(endpoint, "reactor")
    assert not ok and reason == "handshake_credential_refused_503"
    said = [r.getMessage() for r in caplog.records if "REACTOR_CORE_API_KEY is unset" in r.getMessage()]
    assert len(said) == 1


async def test_no_other_target_is_handed_the_reactor_credential(reactor, monkeypatch):
    endpoint, seen = reactor
    monkeypatch.setenv("REACTOR_CORE_API_KEY", "k-123")
    await _handshake(endpoint, "")
    assert seen == [None]

"""backend.core.anthropic_seam -- no Anthropic client from ambient credentials,
and no billed request outside a held paid call.

2026-11-27: anthropic 0.125, given no key, falls back to the signed-in ``ant``
CLI profile on this Mac. That would sign in as the operator and make paid
calls. In tests, two clients tried to refresh the operator's OAuth token.

These tests drive the seam against a simulated ambient world: a signed-in
profile folder, ``ANTHROPIC_AUTH_TOKEN``, ``ANTHROPIC_PROFILE`` and no key. Every
request goes to an httpx MockTransport, so nothing reaches the network.
"""
from __future__ import annotations

import ast
import asyncio
import builtins
import json
from pathlib import Path
from typing import Any, Dict, List

import httpx
import pytest

from backend.core import anthropic_seam as seam
from backend.core.paid_lanes import PaidLaneDisabled

REPO = Path(__file__).resolve().parents[2]
KEY = "s" "k-ant-test-the-lane-key"
CONSTRUCTORS = {"Anthropic", "AsyncAnthropic", "AnthropicBedrock", "AsyncAnthropicBedrock",
                "AnthropicVertex", "AsyncAnthropicVertex"}
REPLY = {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-haiku-5-5",
         "content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn", "stop_sequence": None,
         "usage": {"input_tokens": 10, "output_tokens": 2}}


@pytest.fixture
def ambient(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Every ambient credential source a newer SDK reads, set -- and no key."""
    home = tmp_path / "home"
    config = home / ".config" / "anthropic"
    (config / "configs").mkdir(parents=True)
    (config / "active_config").write_text("default")
    (config / "configs" / "default.json").write_text(json.dumps({"auth": {"type": "oauth"}}))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(config))
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "ambient-oauth-token")
    monkeypatch.setenv("ANTHROPIC_PROFILE", "default")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("JARVIS_STANDBY_ANTHROPIC_API_KEY", raising=False)
    return config


class Wire:
    """A MockTransport that records what reached it."""

    def __init__(self) -> None:
        self.seen: List[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        if request.url.path.endswith("/v1/models"):
            return httpx.Response(200, json={"data": [], "has_more": False, "first_id": None, "last_id": None})
        return httpx.Response(200, json=REPLY)


def async_on(wire: Wire, **options: Any) -> Any:
    return seam.async_client(key=KEY, http_client=httpx.AsyncClient(transport=httpx.MockTransport(wire)),
                             max_retries=0, **options)


def sync_on(wire: Wire) -> Any:
    return seam.sync_client(key=KEY, http_client=httpx.Client(transport=httpx.MockTransport(wire)), max_retries=0)


def ask(client: Any) -> Any:
    return client.messages.create(model="claude-haiku-5-5", max_tokens=8, messages=[{"role": "user", "content": "hi"}])


# ------------------------------------------------------------------ gate A
def test_no_key_builds_no_client_and_never_loads_the_sdk(ambient: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    loaded: List[str] = []
    real = builtins.__import__

    def watching(name, *a, **kw):
        if name == "anthropic" or name.startswith("anthropic."):
            loaded.append(name)
        return real(name, *a, **kw)
    monkeypatch.setattr(builtins, "__import__", watching)
    for build in (seam.async_client, seam.sync_client):
        with pytest.raises(PaidLaneDisabled, match="ambient credentials are never used"):
            build()
    assert loaded == []


@pytest.mark.parametrize("blank", ["", "   "])
def test_a_blank_key_is_no_key(ambient: Path, blank: str) -> None:
    with pytest.raises(PaidLaneDisabled):
        seam.resolve_key(blank)


def test_the_lanes_key_is_the_default_and_a_named_key_wins(ambient: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "  sk-ant-the-lanes  ")
    assert seam.resolve_key() == "sk-ant-the-lanes"
    assert seam.resolve_key("sk-ant-named") == "sk-ant-named"


# ------------------------------------------------------------------ gate B
def test_the_client_holds_the_key_and_no_ambient_token(ambient: Path) -> None:
    for client in (async_on(Wire()), sync_on(Wire())):
        assert client.api_key == KEY and client.auth_token == seam.NO_TOKEN == ""


@pytest.mark.parametrize("option", sorted(seam.FORBIDDEN_OPTIONS))
def test_a_caller_cannot_name_another_credential(option: str) -> None:
    # Refused by the seam itself, by name -- not left to the SDK's own TypeError.
    refused = rf"binds the credential and the HTTP client itself; not \['{option}'\]"
    with pytest.raises(TypeError, match=refused):
        seam.async_client(key=KEY, **{option: "x"})
    with pytest.raises(TypeError, match=refused):
        seam.sync_client(key=KEY, **{option: "x"})


@pytest.mark.parametrize("header", ["X-Api-Key", "Authorization", "authorization"])
def test_default_headers_cannot_carry_a_credential(header: str) -> None:
    with pytest.raises(TypeError, match="may not carry a credential"):
        seam.async_client(key=KEY, default_headers={header: "x"})


def test_other_options_pass_through() -> None:
    client = async_on(Wire(), timeout=7.0, default_headers={"x-jarvis": "1"})
    assert client.timeout == 7.0 and client._custom_headers["x-jarvis"] == "1"


def test_a_subclass_is_built_the_same_way() -> None:
    import anthropic

    class Metered(anthropic.AsyncAnthropic):
        pass
    client = seam.async_client(key=KEY, client_class=Metered)
    assert isinstance(client, Metered) and type(client).__name__ == "Metered"
    assert client.api_key == KEY and client.auth_token == ""


# ------------------------------------------------------------------ gate C
def test_a_billed_request_outside_a_held_call_never_leaves(ambient: Path) -> None:
    wire = Wire()
    with pytest.raises(seam.UnheldPaidRequest, match="POST /v1/messages"):
        asyncio.run(ask(async_on(wire)))
    with pytest.raises(seam.UnheldPaidRequest):
        ask(sync_on(wire))
    assert wire.seen == []


def test_inside_a_held_call_it_leaves_with_the_key_and_nothing_else(ambient: Path) -> None:
    wire = Wire()

    async def go() -> Any:
        with seam.held("screen_observation"):
            return await ask(async_on(wire))
    assert asyncio.run(go()).content[0].text == "ok"
    with seam.held("x"):
        assert ask(sync_on(wire)).content[0].text == "ok"
    assert [(r.method, r.url.path) for r in wire.seen] == [("POST", "/v1/messages")] * 2
    for request in wire.seen:
        assert request.headers["x-api-key"] == KEY and "authorization" not in request.headers


def test_a_free_request_needs_no_held_call(ambient: Path) -> None:
    wire = Wire()

    async def listed() -> Any:
        return await async_on(wire).models.list()
    asyncio.run(listed())
    assert [(r.method, r.url.path) for r in wire.seen] == [("GET", "/v1/models")]


def test_a_copy_of_the_client_is_guarded_too(ambient: Path) -> None:
    wire = Wire()
    with pytest.raises(seam.UnheldPaidRequest):
        asyncio.run(ask(async_on(wire).with_options(timeout=5.0)))
    assert wire.seen == []


def test_the_callers_own_hooks_run_after_the_guard() -> None:
    order: List[str] = []

    async def mine(request: httpx.Request) -> None:
        order.append("mine")
    wire = Wire()
    http = httpx.AsyncClient(transport=httpx.MockTransport(wire), event_hooks={"request": [mine]})
    client = seam.async_client(key=KEY, http_client=http, max_retries=0)
    with pytest.raises(seam.UnheldPaidRequest):
        asyncio.run(ask(client))
    assert order == [] and wire.seen == []                                 # refused before any other hook
    with seam.held("x"):
        asyncio.run(ask(client))
    assert order == ["mine"] and len(http.event_hooks["request"]) == 2


@pytest.mark.parametrize("headers, refused", [
    ({"x-api-key": KEY}, None),
    ({"x-api-key": KEY, "authorization": "Bearer ambient"}, "Authorization header"),
    ({"x-api-key": "sk-ant-someone-else"}, "bound key"),
    ({}, "bound key"),
])
def test_the_wire_carries_exactly_the_bound_key(headers: Dict[str, str], refused) -> None:
    request = httpx.Request("GET", "https://api.anthropic.com/v1/models", headers=headers)
    if refused is None:
        seam.check_request(KEY, request.method, request.url.path, request.headers)
    else:
        with pytest.raises(seam.AmbientCredentialRefused, match=refused):
            seam.check_request(KEY, request.method, request.url.path, request.headers)


@pytest.mark.parametrize("method, path, billed", [
    ("POST", "/v1/messages", True), ("post", "/v1/messages/", True), ("POST", "/v1/messages?beta=true", True),
    ("POST", "/proxy/v1/messages", True), ("POST", "/v1/messages/batches", True), ("POST", "/v1/complete", True),
    ("POST", "/v1/messages/count_tokens", False), ("GET", "/v1/messages/batches/b1", False),
    ("GET", "/v1/models", False), ("GET", "/v1/messages", False),
])
def test_what_anthropic_bills(method: str, path: str, billed: bool) -> None:
    assert seam.billed(method, path) is billed


def test_held_is_scoped_and_nests() -> None:
    assert seam.held_job() is None
    with seam.held("outer"):
        assert seam.held_job() == "outer"
        with seam.held(""):
            assert seam.held_job() == "paid call"
        assert seam.held_job() == "outer"
    assert seam.held_job() is None


def test_held_ended_in_another_context_is_forgotten_there() -> None:
    import contextvars
    with seam.held("this context's"):
        ctx = contextvars.copy_context()
        holding = seam.held("x")
        ctx.run(holding.__enter__)
        holding.__exit__(None, None, None)                                 # ended outside the context it began in
        assert seam.held_job() is None                                     # that context forgets it
    assert seam.held_job() is None


# --------------------------------------------------- the paid call holds the request
def test_a_paid_call_is_the_one_way_a_billed_request_leaves(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.core import secret_vault, spend_ledger
    from backend.core import voice_brain_lane as lane
    from backend.core.ouroboros.governance import paid_lanes
    from tests.support import fake_credentials as fake

    monkeypatch.setattr(spend_ledger, "ledger_path", lambda: tmp_path / "spend" / "ledger.db")
    for env in ("JARVIS_CLAUDE_ENABLED", "JARVIS_PROVIDER_CLAUDE_DISABLED", paid_lanes.MASTER_ENV,
                "JARVIS_CLAUDE_DAILY_CAP_USD", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE"):
        monkeypatch.delenv(env, raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", fake.ANTHROPIC_KEY)
    wire = Wire()
    client = seam.async_client(http_client=httpx.AsyncClient(transport=httpx.MockTransport(wire)), max_retries=0)
    monkeypatch.setattr(lane, "claude_client", lambda: client)

    async def go() -> Any:
        with secret_vault.turn_scope():
            return await lane.claude_message("screen_observation", max_tokens=8,
                                             messages=[{"role": "user", "content": "hi"}])
    try:
        assert asyncio.run(go()) == "ok"
        assert [r.headers["x-api-key"] for r in wire.seen] == [fake.ANTHROPIC_KEY]
        with pytest.raises(seam.UnheldPaidRequest):                        # the same client, outside the call
            asyncio.run(ask(client))
        assert len(wire.seen) == 1
    finally:
        asyncio.run(spend_ledger.close_ledger())


def test_both_factories_build_through_the_seam(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.core import voice_brain_lane as lane
    from backend.core.ouroboros.governance import aegis_provider_bridge as bridge
    from backend.core.ouroboros.governance import paid_lanes

    for env in ("JARVIS_CLAUDE_ENABLED", "JARVIS_PROVIDER_CLAUDE_DISABLED", paid_lanes.MASTER_ENV,
                "ANTHROPIC_AUTH_TOKEN"):
        monkeypatch.delenv(env, raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    monkeypatch.setattr(lane, "_CLAUDE_CLIENTS", {})
    for client in (lane.claude_client(), bridge.make_async_anthropic_client()):
        assert client.api_key == KEY and client.auth_token == ""
        assert any(getattr(h, "__qualname__", "").startswith("_async_hook")
                   for h in client._client.event_hooks["request"])
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    monkeypatch.setattr(lane, "_CLAUDE_CLIENTS", {})
    with pytest.raises(PaidLaneDisabled):
        lane.claude_client()


# ------------------------------------------------------------------ the ratchet
def _constructions(path: Path) -> List[int]:
    tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id in CONSTRUCTORS:
            found.append(node.lineno)
        elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id == "anthropic" \
                and func.attr in CONSTRUCTORS | {"Client", "AsyncClient"}:
            found.append(node.lineno)
        elif isinstance(func, ast.Call) and getattr(func.func, "id", getattr(func.func, "attr", "")) == "metered_class":
            found.append(node.lineno)                                     # metered_class()(...) -- around the seam
    return found


def test_no_module_but_the_seam_constructs_an_anthropic_client() -> None:
    offenders = []
    for root in (REPO / "backend", REPO / "scripts", REPO / "unified_supervisor.py"):
        for path in ([root] if root.is_file() else root.rglob("*.py")):
            rel = path.relative_to(REPO).as_posix()
            if "/tests/" in rel or "/venv/" in rel or rel == "backend/core/anthropic_seam.py":
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            if "anthropic" not in text.lower() and "metered_class" not in text:
                continue
            try:
                offenders += [f"{rel}:{line}" for line in _constructions(path)]
            except SyntaxError:
                continue
    assert offenders == [], "build Anthropic clients through backend.core.anthropic_seam:\n" + "\n".join(offenders)


def test_the_ratchet_sees_every_way_a_client_is_constructed(tmp_path: Path) -> None:
    sample = tmp_path / "m.py"
    sample.write_text("import anthropic\nfrom anthropic import AsyncAnthropic as A\n"
                      "a = anthropic.Anthropic(api_key='k')\nb = AsyncAnthropic()\nc = anthropic.Client()\n"
                      "d = metered_class()(api_key='k')\ne = AnthropicBedrock()\nf = anthropic.messages\n")
    assert _constructions(sample) == [3, 4, 5, 6, 7]


def test_what_the_module_offers_is_all_there() -> None:
    assert {"async_client", "sync_client", "held", "check_request", "resolve_key"} <= set(seam.__all__)
    assert all(hasattr(seam, name) for name in seam.__all__)


# ------------------------------------------------------------- each part, at its edge
@pytest.mark.parametrize("make, hook", [("_sync_hook", False), ("_async_hook", True)])
def test_the_wire_hook_refuses_what_the_sdk_adds_at_send_time(make: str, hook: bool) -> None:
    # The backstop: a credential an SDK attaches during send (an auth flow),
    # after _prepare_request has already passed the request.
    check = getattr(seam, make)(KEY)
    forged = httpx.Request("POST", "https://api.anthropic.com/v1/messages",
                           headers={"x-api-key": KEY, "authorization": "Bearer from-an-auth-flow"})
    with pytest.raises(seam.AmbientCredentialRefused):
        asyncio.run(check(forged)) if hook else check(forged)
    unheld = httpx.Request("POST", "https://api.anthropic.com/v1/messages", headers={"x-api-key": KEY})
    with pytest.raises(seam.UnheldPaidRequest):
        asyncio.run(check(unheld)) if hook else check(unheld)


def test_one_guarded_class_per_client_class_and_key() -> None:
    import anthropic
    first, again = seam.async_client(key=KEY), seam.async_client(key=KEY)
    other = seam.async_client(key="sk-ant-another")
    assert type(first) is type(again) and type(first) is not type(other)
    assert type(seam.sync_client(key=KEY)) is type(seam.sync_client(key=KEY))
    assert type(first).__mro__[1] is anthropic.AsyncAnthropic


def test_a_copy_given_another_key_is_still_checked_against_the_bound_one() -> None:
    wire = Wire()
    swapped = async_on(wire).copy(api_key="sk-ant-swapped")
    with seam.held("x"), pytest.raises(seam.AmbientCredentialRefused, match="bound key"):
        asyncio.run(ask(swapped))
    assert wire.seen == []


def test_the_sdks_own_request_preparation_still_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    import anthropic
    prepared: List[str] = []

    async def async_prepare(self: Any, request: httpx.Request) -> None:
        prepared.append("async " + request.url.path)

    def sync_prepare(self: Any, request: httpx.Request) -> None:
        prepared.append("sync " + request.url.path)
    monkeypatch.setattr(anthropic.AsyncAnthropic, "_prepare_request", async_prepare)
    monkeypatch.setattr(anthropic.Anthropic, "_prepare_request", sync_prepare)
    with seam.held("x"):
        asyncio.run(ask(async_on(Wire())))
        ask(sync_on(Wire()))
    assert prepared == ["async /v1/messages", "sync /v1/messages"]


def test_through_aegis_the_callers_options_still_apply(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.core.ouroboros.aegis import client as aegis
    from backend.core.ouroboros.governance import aegis_provider_bridge as bridge
    from backend.core.ouroboros.governance import paid_lanes

    for env in ("JARVIS_CLAUDE_ENABLED", "JARVIS_PROVIDER_CLAUDE_DISABLED", paid_lanes.MASTER_ENV):
        monkeypatch.delenv(env, raising=False)
    monkeypatch.setattr(aegis, "is_enabled", lambda: True)
    monkeypatch.setenv(aegis.ENV_AEGIS_URL, "http://127.0.0.1:9")
    client = bridge.make_async_anthropic_client(timeout=7.0, max_retries=0)
    assert str(client.base_url).startswith("http://127.0.0.1:9") and client.timeout == 7.0
    assert client.api_key == bridge._AEGIS_PLACEHOLDER_ANTHROPIC_KEY and client.max_retries == 0

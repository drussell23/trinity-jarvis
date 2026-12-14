"""One GCP gate: nothing asks Cloud Run while the account refuses every call.

Live boot 2026-11-25 13:15: ``gcp_account_state`` said at 13:15:52 that billing
is disabled -- and at 13:16:01 the ML registry still probed Cloud Run's
contract (HTTP 503), and the Cloud ECAPA client (loaded twice, under two
module names) probed every endpoint twice. The kernel then reported
"falling back from sequential to sequential", with network advice.

Now ``gcp_account_state.refuses_endpoint`` is the one rule (a backend off this
host is GCP's to serve; loopback never is), asked by the registry's probe gate
and every Cloud Run entry, and by the client before any request. No network:
aiohttp's session refuses to be made.
"""
from __future__ import annotations

import ast
import asyncio
import importlib
import logging
import types
from pathlib import Path
from typing import Any, Dict

import pytest

from backend.core import gcp_account_state as gas

ROOT = Path(__file__).resolve().parents[2]
REMOTE = "https://jarvis-ml-888774109345.us-central1.run.app"


class Billing(Exception):
    def __str__(self):
        return "403: This API method requires billing to be enabled"


@pytest.fixture
def refused():
    gas.reset()
    assert gas.note(Billing(), source="a test") == gas.BILLING_DISABLED
    yield gas.BILLING_DISABLED
    gas.reset()


@pytest.fixture
def open_account():
    gas.reset()
    yield
    gas.reset()


@pytest.fixture
def no_network(monkeypatch):
    """Every attempt to open an HTTP session is RECORDED (the code under test
    catches what a refusal raises and fails "gracefully" -- a raise alone
    would not show that a request was attempted)."""
    import aiohttp
    attempts = []

    class Refused:
        def __init__(self, *a, **k):
            attempts.append(1)
            raise ConnectionError("a request was attempted while the account refuses every call")
    monkeypatch.setattr(aiohttp, "ClientSession", Refused)
    return attempts


# -- the rule ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("endpoint", ["http://localhost:8015", "http://127.0.0.1:8015/api/ml", "http://[::1]:8015",
                                      "http://127.5.0.1", "", None, "not a url"])
def test_this_host_is_never_the_accounts_to_refuse(refused, endpoint):
    assert gas.refuses_endpoint(endpoint) is None


@pytest.mark.parametrize("endpoint", [REMOTE, REMOTE + "/api/ml", "http://34.12.0.9:8010"])
def test_a_backend_off_this_host_is_refused_while_the_account_refuses(refused, endpoint):
    assert gas.refuses_endpoint(endpoint) == gas.BILLING_DISABLED


def test_an_open_account_refuses_nothing(open_account):
    assert gas.refuses_endpoint(REMOTE) is None


def test_the_remedy_is_the_one_said_when_it_was_first_seen():
    assert "billing is disabled" in gas.remedy(gas.BILLING_DISABLED)
    assert gas.remedy(None) is None and gas.remedy("something else") is None


def test_a_missing_cloud_sql_instance_does_not_refuse_cloud_run(open_account):
    class Missing(Exception):
        def __str__(self):
            return "404: The Cloud SQL instance does not exist"
    assert gas.note(Missing()) == gas.CLOUD_SQL_INSTANCE_MISSING
    assert gas.refuses_endpoint(REMOTE) is None                 # a service-level state, not the account


# -- the registry -----------------------------------------------------------------------------------------

@pytest.fixture
def registry(monkeypatch):
    """A registry routed to the cloud, the cloud verified a moment ago (so no
    inner check stands in for the gate under test), and another repo saying
    that endpoint is ready."""
    import time
    from backend.voice_unlock import ml_engine_registry as mer
    monkeypatch.setattr(mer.MLEngineRegistry, "_instance", None)
    made = mer.MLEngineRegistry()
    made._cloud_endpoint = REMOTE
    made._use_cloud = True
    made._cloud_verified, made._cloud_last_verified = True, time.time()
    made._routing_policy = next(p for p in mer.RoutingPolicy if p != mer.RoutingPolicy.LOCAL_ONLY)

    async def ready_elsewhere():
        return {"cloud_ecapa_ready": True, "cloud_endpoint": REMOTE, "source_repo": "jarvis-prime",
                "timestamp": time.time(), "cloud_contract_verified": True}
    monkeypatch.setattr(made, "_read_cross_repo_ecapa_state", ready_elsewhere)
    yield made
    mer.MLEngineRegistry._instance = None


def test_the_registry_never_probes_or_selects_a_refused_endpoint(refused, registry):
    assert registry._cloud_endpoint_probe_allowed(REMOTE) is False
    assert registry._cloud_endpoint_probe_allowed("http://127.0.0.1:8015") is True   # the local container


def test_an_open_account_leaves_the_probe_gate_as_it_was(open_account, registry):
    assert registry._cloud_endpoint_probe_allowed(REMOTE) is True
    registry._cloud_endpoint_degraded_until[REMOTE] = 10 ** 12
    assert registry._cloud_endpoint_probe_allowed(REMOTE) is False                   # its own rule still holds


def test_every_cloud_entry_of_the_registry_refuses_without_a_request(refused, registry, no_network):
    async def go() -> Dict[str, Any]:
        return {
            "contract": await registry._verify_cloud_endpoint_contract(force=True),
            "ready": await registry._verify_cloud_backend_ready(),
            "readiness": await registry._check_cloud_readiness(),
            "semantic": await registry._verify_semantic_readiness("cloud"),
            "fingerprint": await registry._fetch_cloud_parity_fingerprint(),
            "extract": await registry.extract_speaker_embedding_cloud(b"\x00" * 3200, _bypass_policy=True),
            "verify": await registry.verify_speaker_cloud(b"\x00" * 3200, "speaker_primary", _bypass_policy=True),
        }
    out = asyncio.run(go())
    assert out["contract"][0] is False and "refuses every call" in out["contract"][1]
    assert out["ready"][0] is False and "refuses every call" in out["ready"][1]
    assert out["readiness"] is False and out["semantic"] is False
    assert out["extract"] is None and out["verify"] is None
    fresh = type(out["fingerprint"])(backend="cloud")
    assert out["fingerprint"] == fresh                                   # nothing fetched
    assert no_network == []                                              # and nothing was attempted


def test_the_registry_schedules_no_cloud_prewarm_for_a_refused_endpoint(refused, registry, monkeypatch):
    monkeypatch.setenv("ECAPA_CLOUD_RUN_URL", REMOTE)
    for key in ("JARVIS_CLOUD_ML_ENDPOINT", "JARVIS_CLOUD_ECAPA_ENDPOINT", "JARVIS_ML_CLOUD_ENDPOINT"):
        monkeypatch.delenv(key, raising=False)
    registry._cloud_prewarm_started_at = None

    async def go():
        registry._schedule_cloud_prewarm()
        return registry._cloud_prewarm_started_at
    assert asyncio.run(go()) is None


def test_the_registry_says_why_in_the_accounts_words(refused):
    from backend.voice_unlock import ml_engine_registry as mer
    assert mer.gcp_refusal_for(REMOTE) == "the GCP account refuses every call: billing_disabled"
    assert mer.gcp_refusal_for("http://localhost:8015") is None


# -- the Cloud ECAPA client -------------------------------------------------------------------------------

@pytest.fixture
def client(monkeypatch):
    from backend.voice_unlock import cloud_ecapa_client as cec
    monkeypatch.setattr(cec.CloudECAPAClientConfig, "get_all_endpoints", classmethod(lambda cls: [REMOTE, REMOTE + "/api/ml"]))
    return cec, cec.CloudECAPAClient()


def test_the_client_is_one_module_under_both_names():
    a = importlib.import_module("backend.voice_unlock.cloud_ecapa_client")
    b = importlib.import_module("voice_unlock.cloud_ecapa_client")
    assert a is b


def test_a_refusing_account_is_said_once_and_no_endpoint_or_vm_is_asked(refused, client, monkeypatch, caplog):
    cec, made = client
    asked = []

    async def discover(**_k):
        asked.append("cloud run")
        return True

    async def spot():
        asked.append("spot vm")
        return None
    monkeypatch.setattr(made, "_discover_healthy_endpoint", discover)
    monkeypatch.setattr(cec, "get_spot_vm_backend", spot)
    monkeypatch.setattr(cec.CloudECAPAClientConfig, "SPOT_VM_ENABLED", True)

    async def go():
        with caplog.at_level(logging.INFO, logger=cec.logger.name):
            ok = await made.initialize()
        for task in (made._health_check_task, getattr(made, "_idle_check_task", None)):
            if task is not None:
                task.cancel()
        return ok
    asyncio.run(go())
    assert asked == []
    said = " ".join(r.getMessage() for r in caplog.records)
    assert "Checking Cloud Run endpoint availability" not in said and "Trying Spot VM backend" not in said
    assert "not asked -- the GCP account refuses every call (billing_disabled)" in said
    assert "normal during cold start" not in said


def test_an_open_account_still_checks_the_endpoints(open_account, client, monkeypatch):
    cec, made = client
    asked = []

    async def discover(**_k):
        asked.append("cloud run")
        return False
    monkeypatch.setattr(made, "_discover_healthy_endpoint", discover)
    monkeypatch.setattr(cec.CloudECAPAClientConfig, "SPOT_VM_ENABLED", False)

    async def go():
        await made.initialize()
        if made._health_check_task is not None:
            made._health_check_task.cancel()
    asyncio.run(go())
    assert asked == ["cloud run"]


def test_every_request_of_the_client_refuses_without_a_request(refused, client, no_network):
    cec, made = client
    made._initialized = True
    used = []

    class Session:
        """The client's own session: a request through it is recorded."""
        def get(self, *a, **k):
            used.append("get")
            raise ConnectionError("asked")

        def post(self, *a, **k):
            used.append("post")
            raise ConnectionError("asked")
    made._session = Session()

    async def go():
        return (await made._check_endpoint_health(REMOTE),
                await made._extract_from_endpoint(REMOTE, b"\x00" * 3200),
                await made.prewarm(REMOTE),
                await made.wait_for_ecapa_ready(REMOTE))
    health, extract, warm, ready = asyncio.run(go())
    assert used == [] and no_network == []
    assert health is False and extract is None
    assert warm["success"] is False and "billing_disabled" in warm["error"]
    assert ready["ready"] is False and "billing_disabled" in ready["error"]


def test_the_spot_vm_health_is_not_asked_while_the_account_refuses(refused, no_network):
    from backend.voice_unlock import cloud_ecapa_client as cec
    vm = cec.SpotVMBackend.__new__(cec.SpotVMBackend)
    vm._vm_endpoint = "http://34.12.0.9:8010"
    assert asyncio.run(vm._health_check()) is False and no_network == []


# -- the kernel's word on it ------------------------------------------------------------------------------

def _outcome_fn(refusal):
    tree = ast.parse((ROOT / "unified_supervisor.py").read_text())
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_gcp_unreachable_outcome")
    ns: Dict[str, Any] = {"Dict": Dict, "Any": Any, "_cloud_execution_refusal": lambda: refusal}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), "unified_supervisor.py", "exec"), ns)
    return ns["_gcp_unreachable_outcome"]


def test_a_fallback_to_the_mode_already_in_effect_is_no_fallback(refused):
    outcome = _outcome_fn("the GCP account refuses every call (billing_disabled)")("sequential", "sequential")
    assert outcome["changes"] is False
    assert outcome["why"] == "the GCP account refuses every call (billing_disabled)"
    assert outcome["advice"] == gas.remedy(gas.BILLING_DISABLED)        # the account's remedy, not network advice


def test_a_real_fallback_with_no_account_word_keeps_the_network_advice(open_account):
    outcome = _outcome_fn(None)("cloud_first", "local_optimized")
    assert outcome["changes"] is True and outcome["why"] == "no probe answered"
    assert outcome["advice"] == "Verify network, credentials, and GCP VM endpoint reachability"


def test_the_probe_degrades_only_when_the_mode_changes():
    source = (ROOT / "unified_supervisor.py").read_text()
    start = source.index("_outcome = _gcp_unreachable_outcome(_startup_mode_now, _fallback)")
    branch = source[start:source.index("except asyncio.TimeoutError:", start)]
    stay, change = branch.split("else:", 1)
    assert "_apply_mode_degradation" not in stay and "falling back from" not in stay
    assert "_apply_mode_degradation" in change and "falling back from" in change
    assert "Check GCP endpoint health and auth scope" not in source                       # the deferred one too
    assert source.count('suggestion="Verify network, credentials, and GCP VM endpoint reachability"') == 0


def test_an_open_account_still_asks_the_cloud(open_account, registry, no_network):
    """The gate refuses only what the account refuses: an open account's
    requests are made (here: attempted, and recorded)."""
    async def go():
        for ask in (lambda: registry._verify_cloud_endpoint_contract(force=True),
                    registry._fetch_cloud_parity_fingerprint,
                    lambda: registry._verify_semantic_readiness("cloud")):
            before = len(no_network)
            try:
                await ask()
            except ConnectionError:
                pass                                                     # the recorded request, refused by the test
            assert len(no_network) > before                              # each one asked
    asyncio.run(go())
    assert asyncio.run(registry._check_cloud_readiness()) is True       # verified a moment ago: ready
    assert asyncio.run(registry._verify_cloud_backend_ready())[0] is True  # another repo verified it


def test_an_open_account_still_asks_through_the_client(open_account, client, no_network):
    cec, made = client
    used = []

    class Session:
        def get(self, *a, **k):
            used.append("get")
            raise ConnectionError("asked")
    made._session = Session()
    asyncio.run(made._check_endpoint_health(REMOTE))
    vm = cec.SpotVMBackend.__new__(cec.SpotVMBackend)
    vm._vm_endpoint = "http://34.12.0.9:8010"
    asyncio.run(vm._health_check())
    assert used == ["get"] and no_network == [1]


def test_with_no_local_fallback_a_refusing_account_is_not_called_a_cold_start(refused, client, monkeypatch, caplog):
    cec, made = client
    monkeypatch.setattr(cec.CloudECAPAClientConfig, "SPOT_VM_ENABLED", False)
    monkeypatch.setattr(cec.CloudECAPAClientConfig, "RAM_THRESHOLD_LOCAL_GB", 10 ** 9)   # no local fallback either

    async def go():
        with caplog.at_level(logging.INFO, logger=cec.logger.name):
            await made.initialize()
        if made._health_check_task is not None:
            made._health_check_task.cancel()
    asyncio.run(go())
    assert "normal during cold start" not in " ".join(r.getMessage() for r in caplog.records)


def test_with_no_local_fallback_an_open_account_still_says_cold_start(open_account, client, monkeypatch, caplog):
    cec, made = client

    async def discover(**_k):
        return False
    monkeypatch.setattr(made, "_discover_healthy_endpoint", discover)
    monkeypatch.setattr(cec.CloudECAPAClientConfig, "SPOT_VM_ENABLED", False)
    monkeypatch.setattr(cec.CloudECAPAClientConfig, "RAM_THRESHOLD_LOCAL_GB", 10 ** 9)

    async def go():
        with caplog.at_level(logging.INFO, logger=cec.logger.name):
            await made.initialize()
        if made._health_check_task is not None:
            made._health_check_task.cancel()
    asyncio.run(go())
    assert "normal during cold start" in " ".join(r.getMessage() for r in caplog.records)


def test_the_probe_branch_stays_only_when_nothing_changes_and_advises_from_the_account():
    """The kernel branch, read as code: the no-change branch is guarded by
    ``not _outcome["changes"]`` and never degrades; both of its warnings
    take the outcome's own advice."""
    tree = ast.parse((ROOT / "unified_supervisor.py").read_text())
    guard = next(n for n in ast.walk(tree) if isinstance(n, ast.If)
                 and ast.unparse(n.test) == "not _outcome['changes']")
    stay, change = ast.unparse(ast.Module(body=guard.body, type_ignores=[])), \
        ast.unparse(ast.Module(body=guard.orelse, type_ignores=[]))
    assert "_apply_mode_degradation" not in stay and "_apply_mode_degradation" in change
    for branch in (guard.body, guard.orelse):
        warnings = [c for n in branch for c in ast.walk(n) if isinstance(c, ast.Call)
                    and getattr(c.func, "attr", None) == "add_warning"]
        assert warnings and all(ast.unparse(k.value) == "_outcome['advice']"
                                for c in warnings for k in c.keywords if k.arg == "suggestion")

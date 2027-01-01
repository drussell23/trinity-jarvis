"""The boot of 2026-11-14 23:30: GCP refused, and the kernel kept asking.

* The Cloud SQL proxy answered every connection with Google's "404: The Cloud
  SQL instance does not exist". That refusal is a state of
  ``gcp_account_state`` scoped to one service (a missing database never
  stops a VM). JARVIS no longer has a Cloud SQL client; the scoped state
  stays with the rest of the GCP account tooling.
* Billing was known disabled at 23:30:36, yet the CPU cloud shift probed
  Cloud Run -- three times, with TLS verification off -- and asked for a VM,
  whose refusal came back as "VM creation returned None".
* Model serving said "Claude-only mode" having built Claude from a key alone,
  past the paid-lanes authority; J-Prime's health loop warned every 10 s
  before anything had started it; the Discord gateway connected at WARNING.
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[2]
INSTANCE_404 = ('2026/11/14 23:32:04 [p:us-central1:jarvis-learning-db] failed to connect to instance: failed to '
                'get instance: refresh error: failed to get instance metadata (connection name = '
                '"p:us-central1:jarvis-learning-db"): googleapi: Error 404: The Cloud SQL instance does not exist., '
                'instanceDoesNotExist')
BILLING = "This API method requires billing to be enabled. Please enable billing on project #p"


@pytest.fixture
def account(monkeypatch):
    """The remembered account state, with GCP switched ON: what the account refuses is only asked
    while the one switch (cloud.gcp.enabled) lets anything ask at all."""
    from backend.core import cloud_switch
    from backend.core import gcp_account_state as state
    monkeypatch.setattr(cloud_switch, "gcp_enabled", lambda: True)
    state.reset()
    yield state
    state.reset()


# -- one record, scoped ------------------------------------------------------------------

def test_a_missing_instance_refuses_cloud_sql_and_nothing_else(account):
    assert account.note(INSTANCE_404, source="the Cloud SQL proxy") == account.CLOUD_SQL_INSTANCE_MISSING
    assert account.blocked(account.CLOUD_SQL) == account.CLOUD_SQL_INSTANCE_MISSING
    assert account.blocked() is None                      # the VM manager still asks
    assert account.status(account.CLOUD_SQL)["blocked"] and not account.status()["blocked"]


def test_billing_refuses_every_service(account):
    account.note(BILLING)
    assert account.blocked() == account.BILLING_DISABLED
    assert account.blocked(account.CLOUD_SQL) == account.BILLING_DISABLED


def test_clearing_a_service_leaves_the_accounts_state_and_the_reverse(account):
    account.note(INSTANCE_404)
    account.clear()                                       # a VM call answered
    assert account.blocked(account.CLOUD_SQL) == account.CLOUD_SQL_INSTANCE_MISSING
    account.note(BILLING)
    account.clear(account.CLOUD_SQL)                      # Cloud SQL answered: so did the project
    assert account.blocked(account.CLOUD_SQL) is None and account.blocked() is None


def test_each_state_is_said_once_with_its_service(account, caplog):
    with caplog.at_level(logging.WARNING, logger=account.logger.name):
        for _ in range(4):
            account.note(INSTANCE_404, source="the Cloud SQL proxy")
    said = [r.getMessage() for r in caplog.records if "does not exist" in r.getMessage()]
    assert len(said) == 1 and "Cloud SQL calls are skipped" in said[0] and "the Cloud SQL proxy" in said[0]


# -- the cloud shift, Cloud Run, the VM's reason ---------------------------------------------

def test_the_cloud_run_probe_verifies_tls_and_asks_once():
    src = (REPO / "backend/process_cleanup_manager.py").read_text()
    probe = src[src.index("    async def _check_cloud_run_available"):src.index("    async def _trigger_cloud_offload")]
    assert "ssl=False" not in probe and "verify=False" not in probe
    assert "import httpx" not in probe and "import requests" not in probe
    assert "gcp_account_state.blocked()" in probe


def test_a_refused_project_has_no_cloud_run_to_probe(account, monkeypatch):
    from backend.process_cleanup_manager import ProcessCleanupManager
    monkeypatch.setenv("JARVIS_CLOUD_ML_ENDPOINT", "https://ecapa.invalid")
    account.note(BILLING)
    manager = object.__new__(ProcessCleanupManager)
    assert asyncio.run(manager._check_cloud_run_available()) is False


def test_a_refused_project_has_no_cloud_to_shift_to(account, monkeypatch):
    from backend.process_cleanup_manager import ProcessCleanupManager
    import threading
    account.note(BILLING)
    manager = object.__new__(ProcessCleanupManager)
    started = []
    monkeypatch.setattr(threading.Thread, "start", lambda self: started.append(self.name))
    manager._schedule_cpu_cloud_shift(99.9, 90.0, True, True)
    assert started == []


def test_a_vm_not_created_says_why(account):
    from backend.core import supervisor_gcp_controller as sgc

    class Manager:
        stats = {"last_error": "not attempted: GCP refuses every call (billing_disabled)"}

        async def create_vm(self, **_):
            return None

    async def manager_safe():
        return Manager()

    controller = object.__new__(sgc.SupervisorAwareGCPController)
    controller._state_lock = asyncio.Lock()
    controller._active_vm = None
    controller.last_failure = None
    import backend.core.gcp_vm_manager as vm
    original = vm.get_gcp_vm_manager_safe
    vm.get_gcp_vm_manager_safe = manager_safe
    try:
        assert asyncio.run(controller.create_vm(None)) is None
    finally:
        vm.get_gcp_vm_manager_safe = original
    assert "billing_disabled" in controller.last_failure


def test_a_refused_account_is_not_reported_as_a_missing_firewall_rule(account, caplog):
    """2026-11-16, billing off: "Firewall rule not configured" (ERROR), "VM
    provisioning failed: FIREWALL_RULE_MISSING" (ERROR) and "GCP pre-warm
    failed" (WARNING) -- three wrong causes for the one already stated."""
    import types
    import backend.core.gcp_vm_manager as vm

    asked = []

    async def ensure_firewall_rule():
        asked.append("firewall")
        return False

    manager = object.__new__(vm.GCPVMManager)
    manager.config = types.SimpleNamespace(enabled=True, is_valid_for_vm_operations=lambda: (True, ""))
    manager._ensure_firewall_rule = ensure_firewall_rule
    account.note(BILLING)
    with caplog.at_level(logging.WARNING):
        caplog.clear()
        ok, why = asyncio.run(manager.start_spot_vm())
    assert not ok and why.startswith("GCP_ACCOUNT_REFUSES") and account.BILLING_DISABLED in why
    assert asked == [] and "FIREWALL" not in why                 # the rule was never the reason, nor asked about
    assert not [r for r in caplog.records if r.name == vm.logger.name]


def test_a_refused_account_starts_no_rescue_and_no_pre_warm(account, monkeypatch, caplog):
    from backend.supervisor import cross_repo_startup_orchestrator as orchestrator

    def no_manager(*_, **__):
        raise AssertionError("the VM manager was asked for with the account refusing every call")
    import backend.core.gcp_vm_manager as vm
    monkeypatch.setattr(vm, "get_gcp_vm_manager_safe", no_manager, raising=False)
    monkeypatch.setattr(orchestrator, "_active_rescue_gcp_ready", False, raising=False)
    account.note(BILLING)
    with caplog.at_level(logging.INFO):
        caplog.clear()
        assert asyncio.run(orchestrator.ensure_gcp_vm_ready_for_prime(timeout_seconds=1.0)) == (False, None)
        asyncio.run(orchestrator._background_gcp_prewarm_task(timeout=1.0))
    ours = [r for r in caplog.records if r.name == orchestrator.logger.name]
    assert ours and all(r.levelno == logging.INFO for r in ours)  # said why, quietly; nothing "failed"
    assert all(account.BILLING_DISABLED in r.getMessage() for r in ours)
    # ...and with the account answering, the question is asked of Google as before.
    account.reset()
    assert orchestrator._gcp_account_refusal() is None


# -- what is said ----------------------------------------------------------------------------

def test_claude_is_built_only_through_the_paid_lanes_authority():
    src = (REPO / "backend/intelligence/unified_model_serving.py").read_text()
    assert "CLAUDE_ENABLED and CLAUDE_API_KEY" not in src
    assert 'configured_verdict("claude")' in src
    assert "Claude-only mode" not in src


def test_j_prime_not_started_yet_is_said_once_not_every_probe(caplog):
    from backend.core import prime_client as pc

    client = object.__new__(pc.PrimeClient)
    client._status = pc.PrimeStatus.UNKNOWN
    client._config = SimpleNamespace(health_url="http://localhost:8000/health", health_check_timeout=0.1)
    client._last_health_check = 0.0

    async def refused():
        raise ConnectionRefusedError(61, "Connect call failed")

    client._get_session = refused
    with caplog.at_level(logging.DEBUG, logger=pc.logger.name):
        for _ in range(4):
            asyncio.run(client._check_health())
    mine = [r for r in caplog.records if r.name == pc.logger.name and "J-Prime" in r.getMessage()
            or "Health check failed" in r.getMessage()]
    assert [r.levelno for r in mine] == [logging.INFO, logging.DEBUG, logging.DEBUG, logging.DEBUG]
    client._status = pc.PrimeStatus.AVAILABLE
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=pc.logger.name):
        asyncio.run(client._check_health())
    assert any("stopped answering" in r.getMessage() for r in caplog.records)


def test_the_discord_gateway_connects_at_info_and_wants_no_voice():
    src = (REPO / "backend/core/ouroboros/governance/discord_gateway.py").read_text()
    assert 'logger.warning("[DiscordGateway] connected as' not in src
    assert 'logger.warning("[DiscordGateway] interactive control gateway connecting' not in src
    assert '"warn_nacl", "warn_dave"' in src


def test_cloud_runs_library_is_imported_only_when_preferred():
    src = (REPO / "unified_supervisor.py").read_text()
    build = src[src.index("        def _build_clients_sync() -> Tuple[Any, Any]:"):]
    build = build[:build.index("return compute_client, run_client")]
    assert build.index("from google.cloud import run_v2") > build.index("if self.prefer_cloud_run:")

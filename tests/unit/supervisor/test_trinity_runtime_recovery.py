from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest


def _make_integrator():
    import unified_supervisor as us

    config = SimpleNamespace(
        trinity_enabled=True,
        prime_repo_path=None,
        reactor_repo_path=None,
    )
    logger = MagicMock()
    logger.info = MagicMock()
    logger.warning = MagicMock()
    logger.debug = MagicMock()
    logger.error = MagicMock()
    logger.success = MagicMock()
    return us.TrinityIntegrator(config=config, logger=logger), us


def _make_component(us, state: str = "healthy"):
    return us.TrinityComponent(
        name="reactor-core",
        port=8090,
        health_url="http://localhost:8090/health",
        state=state,
    )


def test_refresh_restart_budget_resets_after_cooldown_elapsed():
    integrator, us = _make_integrator()
    component = _make_component(us, state="unhealthy")
    component.restart_count = 3
    component.last_restart_attempt = time.time() - 120.0
    integrator._restart_budget_cooldown_seconds = 30.0

    integrator._refresh_restart_budget(component)

    assert component.restart_count == 0
    assert component.last_restart_attempt == 0.0


def test_refresh_restart_budget_keeps_count_before_cooldown_elapsed():
    integrator, us = _make_integrator()
    component = _make_component(us, state="unhealthy")
    component.restart_count = 3
    component.last_restart_attempt = time.time() - 5.0
    integrator._restart_budget_cooldown_seconds = 30.0

    integrator._refresh_restart_budget(component)

    assert component.restart_count == 3


@pytest.mark.asyncio
async def test_restart_component_with_budget_blocks_when_exhausted():
    integrator, us = _make_integrator()
    component = _make_component(us, state="unhealthy")
    component.restart_count = 2
    component.last_restart_attempt = time.time()
    integrator._max_restarts = 2
    integrator._restart_budget_cooldown_seconds = 300.0
    integrator._start_component = AsyncMock(return_value=True)

    ok = await integrator._restart_component_with_budget(component, reason="test")

    assert ok is False
    integrator._start_component.assert_not_awaited()


@pytest.mark.asyncio
async def test_restart_component_with_budget_allows_retry_after_cooldown():
    integrator, us = _make_integrator()
    component = _make_component(us, state="unhealthy")
    component.restart_count = 2
    component.last_restart_attempt = time.time() - 360.0
    integrator._max_restarts = 2
    integrator._restart_budget_cooldown_seconds = 60.0
    integrator._start_component = AsyncMock(return_value=True)

    ok = await integrator._restart_component_with_budget(component, reason="test")

    assert ok is True
    assert component.restart_count == 1
    assert component.last_restart_attempt > 0
    integrator._start_component.assert_awaited_once()


@pytest.mark.asyncio
async def test_evaluate_runtime_health_marks_unhealthy_component_recovered():
    integrator, us = _make_integrator()
    component = _make_component(us, state="unhealthy")
    integrator._check_health = AsyncMock(return_value=True)

    await integrator._evaluate_component_runtime_health(component, grace_periods={})

    assert component.state == "healthy"


@pytest.mark.asyncio
async def test_evaluate_runtime_health_debounces_single_failures(monkeypatch):
    integrator, us = _make_integrator()
    component = _make_component(us, state="healthy")
    component.start_time = time.time() - 2000.0

    monkeypatch.setenv("TRINITY_RUNTIME_FAILURE_THRESHOLD", "2")
    integrator._check_health = AsyncMock(return_value=False)
    integrator._is_within_startup_grace_period = MagicMock(return_value=False)
    integrator._handle_unhealthy_component = AsyncMock()

    await integrator._evaluate_component_runtime_health(component, grace_periods={})
    assert component.health_failure_streak == 1
    integrator._handle_unhealthy_component.assert_not_awaited()

    await integrator._evaluate_component_runtime_health(component, grace_periods={})
    assert component.health_failure_streak == 2
    integrator._handle_unhealthy_component.assert_awaited_once()


@pytest.mark.asyncio
async def test_check_health_reactor_soft_fail_treated_operational(monkeypatch):
    integrator, us = _make_integrator()
    component = _make_component(us, state="healthy")

    result = SimpleNamespace(
        is_ready=False,
        state=us.ComponentReadinessState.LOADING,
        http_status=200,
        status_message="healthy",
        training_ready=False,
    )

    class _StubChecker:
        def __init__(self, logger=None):
            self.logger = logger

        async def check_readiness(self, health_url, component_name, timeout=5.0):
            return result

    monkeypatch.setattr(us, "SemanticReadinessChecker", _StubChecker)
    monkeypatch.setattr(us, "AIOHTTP_AVAILABLE", True)

    healthy = await integrator._check_health(component)
    assert healthy is True



# -- an adopted sibling is judged by the declaration that adopted it ----------
# Live evidence (supervisor-20261015-085516.log): the J-Prime Engine, idle and
# serving, was judged LOADING on every poll (its /health has no legacy
# "phase"), so the Mind was marked unhealthy every 325s and DISABLED at the
# fourth cycle -- and a disabled component was never observed again.

_ENGINE_HEALTH = {
    "service": "jarvis_prime", "component": "engine", "status": "healthy",
    "ready_for_inference": True, "model_loaded": True, "resident": [],
}


def _prime(us, state="healthy", sibling_key="jprime"):
    return us.TrinityComponent(
        name="jarvis-prime", port=8000,
        health_url="http://localhost:8000/health",
        state=state, sibling_key=sibling_key,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("sib_state,expected", [
    ("serving", True), ("lent", True), ("down", False),
])
async def test_check_health_adopted_sibling_uses_sibling_probe(monkeypatch, sib_state, expected):
    from backend.core.ouroboros.governance import trinity_siblings as ts
    integrator, us = _make_integrator()
    monkeypatch.setattr(ts, "sibling_runtime_state", lambda key: sib_state)

    class _Boom:
        def __init__(self, logger=None):
            raise AssertionError("semantic checker must not judge an adopted sibling")

    monkeypatch.setattr(us, "SemanticReadinessChecker", _Boom)
    assert await integrator._check_health(_prime(us)) is expected


def test_semantic_checker_engine_payload_without_phase_is_ready():
    _, us = _make_integrator()
    result = us.SemanticReadinessChecker()._analyze_response(
        dict(_ENGINE_HEALTH), 200, us.ComponentType.PRIME, "jarvis-prime",
    )
    assert result.is_ready is True


def test_semantic_checker_reported_loading_phase_still_not_ready():
    _, us = _make_integrator()
    payload = dict(_ENGINE_HEALTH, phase="loading_model")
    result = us.SemanticReadinessChecker()._analyze_response(
        payload, 200, us.ComponentType.PRIME, "jarvis-prime",
    )
    assert result.is_ready is False


def test_disabled_component_is_still_observed():
    integrator, us = _make_integrator()
    assert integrator._should_monitor_runtime_health(_prime(us, state="disabled")) is True


@pytest.mark.asyncio
async def test_disabled_component_recovers_and_resets_recovery_attempts():
    integrator, us = _make_integrator()
    component = _prime(us, state="disabled")
    integrator._check_health = AsyncMock(return_value=True)
    integrator._recovery_engine = MagicMock()

    await integrator._evaluate_component_runtime_health(component, grace_periods={})

    assert component.state == "healthy"
    integrator._recovery_engine.reset_attempts.assert_called_once_with("jarvis-prime")


@pytest.mark.asyncio
async def test_disabled_component_failing_probe_does_not_rerun_recovery():
    integrator, us = _make_integrator()
    component = _prime(us, state="disabled")
    component.start_time = time.time() - 2000.0
    integrator._check_health = AsyncMock(return_value=False)
    integrator._handle_unhealthy_component = AsyncMock()

    for _ in range(5):
        await integrator._evaluate_component_runtime_health(component, grace_periods={})

    assert component.state == "disabled"
    integrator._handle_unhealthy_component.assert_not_awaited()


# -- a sibling that runs and has served, but does not answer now, is waited for ----------------
# 2026-11-30 19:00-19:26: J-Prime (busy, swapping) missed its probe; each recovery
# cycle asked for a restart, the start refused it (it has served: never ended for
# being slow), and the kernel logged that refusal as an ERROR -- five times.

_RUNNING = "jprime start PID 4242 for http://127.0.0.1:8000 by PID 1 (nonce abcd1234) has served at " \
           "http://127.0.0.1:8000 but does not answer now"


def _said_warnings(integrator):
    return [str(c.args[0]) for c in integrator.logger.warning.call_args_list]


@pytest.mark.asyncio
async def test_an_unanswering_sibling_is_waited_for_without_recovery_or_restart(monkeypatch):
    from backend.core.ouroboros.governance import trinity_siblings as ts
    integrator, us = _make_integrator()
    asked = []
    monkeypatch.setattr(ts, "unanswering", lambda key: asked.append(key) or _RUNNING)
    component = _prime(us, state="healthy")
    integrator._recovery_engine = MagicMock()
    integrator._recovery_engine.handle_failure = AsyncMock()
    integrator._start_component = AsyncMock(return_value=False)

    for _ in range(3):
        await integrator._handle_unhealthy_component(component)

    assert component.state == "unanswering" and asked == ["jprime"] * 3
    integrator._recovery_engine.handle_failure.assert_not_awaited()
    integrator._start_component.assert_not_awaited()
    assert component.restart_count == 0
    said = _said_warnings(integrator)
    assert len(said) == 1 and "waited for, not restarted" in said[0] and _RUNNING in said[0]   # once per episode
    integrator.logger.error.assert_not_called()


@pytest.mark.asyncio
async def test_the_one_restart_authority_spends_nothing_on_an_unanswering_sibling(monkeypatch):
    from backend.core.ouroboros.governance import trinity_siblings as ts
    integrator, us = _make_integrator()
    monkeypatch.setattr(ts, "unanswering", lambda key: _RUNNING)
    component = _prime(us, state="unhealthy")
    integrator._start_component = AsyncMock(return_value=True)

    assert await integrator._restart_component_with_budget(component, reason="dms") is False
    integrator._start_component.assert_not_awaited()
    assert component.restart_count == 0 and component.state == "unanswering"


@pytest.mark.asyncio
@pytest.mark.parametrize("found", ["", RuntimeError("unreadable")])
async def test_a_sibling_not_shown_running_is_recovered_as_before(monkeypatch, found):
    from backend.core.ouroboros.governance import trinity_siblings as ts
    integrator, us = _make_integrator()

    def unanswering(key):
        if isinstance(found, Exception):
            raise found
        return found
    monkeypatch.setattr(ts, "unanswering", unanswering)
    monkeypatch.setattr(us, "ENTERPRISE_RECOVERY_AVAILABLE", False, raising=False)
    component = _prime(us, state="healthy")
    integrator._start_component = AsyncMock(return_value=True)

    await integrator._handle_unhealthy_component(component)

    integrator._start_component.assert_awaited_once()
    assert component.restart_count == 1 and component.state == "unhealthy"
    assert any("became unhealthy" in w for w in _said_warnings(integrator))


@pytest.mark.asyncio
async def test_a_component_with_no_sibling_never_asks_for_a_lease(monkeypatch):
    from backend.core.ouroboros.governance import trinity_siblings as ts
    integrator, us = _make_integrator()
    monkeypatch.setattr(ts, "unanswering", lambda key: pytest.fail("asked for a lease without a sibling"))
    component = _make_component(us, state="unhealthy")
    integrator._start_component = AsyncMock(return_value=True)
    assert await integrator._restart_component_with_budget(component, reason="t") is True


@pytest.mark.asyncio
async def test_an_unanswering_sibling_that_answers_again_is_healthy_and_its_attempts_reset():
    integrator, us = _make_integrator()
    component = _prime(us, state="unanswering")
    integrator._check_health = AsyncMock(return_value=True)
    integrator._recovery_engine = MagicMock()

    await integrator._evaluate_component_runtime_health(component, grace_periods={})

    assert component.state == "healthy"
    integrator._recovery_engine.reset_attempts.assert_called_once_with("jarvis-prime")
    assert any("recovered to healthy" in str(c.args[0]) for c in integrator.logger.info.call_args_list)


@pytest.mark.asyncio
async def test_check_health_takes_unanswering_as_not_answering_by_the_sibling_alone(monkeypatch):
    from backend.core.ouroboros.governance import trinity_siblings as ts
    integrator, us = _make_integrator()
    monkeypatch.setattr(ts, "sibling_runtime_state", lambda key: "unanswering")
    judged = []

    class _WouldPass:                      # a second contract that would call it ready: never asked
        def __init__(self, logger=None):
            judged.append(1)

        async def check_readiness(self, *_a, **_k):
            return SimpleNamespace(is_ready=True)

    monkeypatch.setattr(us, "SemanticReadinessChecker", _WouldPass)
    monkeypatch.setattr(us, "AIOHTTP_AVAILABLE", True)
    assert await integrator._check_health(_prime(us)) is False
    assert judged == []


@pytest.mark.asyncio
async def test_a_boot_that_finds_it_unanswering_holds_it_and_still_watches_it(monkeypatch):
    from backend.core.ouroboros.governance import trinity_siblings as ts
    integrator, us = _make_integrator()
    monkeypatch.delenv("JARVIS_EARLY_PRIME_PID", raising=False)
    monkeypatch.setattr(ts, "sibling_key_for", lambda name: "jprime")
    monkeypatch.setattr(ts, "ensure_sibling", lambda key, say: ts.SiblingStatus(
        "jprime", "J-Prime (Mind)", "http://127.0.0.1:8000", "unanswering", _RUNNING + "; not started again"))
    integrator._jprime = _prime(us, state="pending", sibling_key="")
    integrator._reactor = None
    integrator._start_health_monitor = AsyncMock()

    results = await integrator.start_components()

    assert results == {"jarvis-prime": False}
    component = integrator._jprime
    assert component.state == "unanswering" and component.sibling_key == "jprime"
    integrator.logger.error.assert_not_called()
    integrator._start_health_monitor.assert_awaited_once()                # the monitor sees it answer again
    found = integrator.get_status()["components"]["jarvis-prime"]
    assert found["state"] == "unanswering" and found["running"] is True and found["healthy"] is False

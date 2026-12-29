import asyncio
import logging
from types import SimpleNamespace

import pytest

import backend.intelligence.unified_model_serving as ums_mod
from backend.intelligence.unified_model_serving import (
    ModelProvider,
    PrimeLocalClient,
    UnifiedModelServing,
)


@pytest.mark.asyncio
async def test_unload_component_arms_recovery_and_opens_circuit():
    serving = UnifiedModelServing()
    serving._running = True

    local = PrimeLocalClient()
    local._model = object()
    local._loaded = True
    serving._clients[ModelProvider.PRIME_LOCAL] = local

    unloaded = await serving._unload_local_model(
        reason="component_unload",
        arm_recovery=True,
    )

    assert unloaded is True
    assert local._model is None
    assert local._loaded is False
    assert serving._memory_recovery_armed is True
    assert serving.get_local_circuit_state() == "open"


@pytest.mark.asyncio
async def test_memory_recovery_callback_resets_circuit_after_verified_reload(monkeypatch):
    serving = UnifiedModelServing()
    serving._running = True
    serving._memory_recovery_armed = True
    serving._last_local_unload_reason = "component_unload"
    monkeypatch.setenv("JARVIS_LOCAL_RECOVERY_COOLDOWN_SECONDS", "0")

    local = PrimeLocalClient()
    local._model = None
    local._loaded = False
    serving._clients[ModelProvider.PRIME_LOCAL] = local

    calls = {"load": 0, "smoke": 0, "reset": 0, "force": 0}

    async def _load_model(_model_name=None):
        calls["load"] += 1
        local._model = object()
        local._loaded = True
        return True

    async def _smoke_test(*_args, **_kwargs):
        calls["smoke"] += 1
        return True

    real_reset = serving.reset_local_circuit_breaker

    def _reset():
        calls["reset"] += 1
        return real_reset()

    real_force = serving.force_open_local_circuit_breaker

    def _force(*_args, **_kwargs):
        calls["force"] += 1
        return real_force(*_args, **_kwargs)

    monkeypatch.setattr(serving, "load_model", _load_model)
    monkeypatch.setattr(serving, "smoke_test_local_model", _smoke_test)
    monkeypatch.setattr(serving, "reset_local_circuit_breaker", _reset)
    monkeypatch.setattr(serving, "force_open_local_circuit_breaker", _force)

    await serving._handle_memory_recovery(
        SimpleNamespace(value="critical"),
        SimpleNamespace(value="optimal"),
    )

    assert calls["load"] == 1
    assert calls["smoke"] == 1
    assert calls["reset"] == 1
    assert calls["force"] >= 1
    assert serving._memory_recovery_armed is False
    assert serving._memory_recovery_last_success > 0
    handshake = serving.get_local_ready_handshake()
    assert handshake["ready"] is True
    assert handshake["verified"] is True
    assert handshake["circuit_state"] == "closed"


@pytest.mark.asyncio
async def test_memory_recovery_callback_fail_closed_when_smoke_fails(monkeypatch):
    serving = UnifiedModelServing()
    serving._running = True
    serving._memory_recovery_armed = True
    serving._last_local_unload_reason = "component_unload"
    monkeypatch.setenv("JARVIS_LOCAL_RECOVERY_COOLDOWN_SECONDS", "0")

    local = PrimeLocalClient()
    local._model = None
    local._loaded = False
    serving._clients[ModelProvider.PRIME_LOCAL] = local

    unload_calls = []

    async def _load_model(_model_name=None):
        return True

    async def _smoke_test(*_args, **_kwargs):
        return False

    async def _unload(*, reason="unspecified", arm_recovery=None):
        unload_calls.append((reason, arm_recovery))
        return True

    monkeypatch.setattr(serving, "load_model", _load_model)
    monkeypatch.setattr(serving, "smoke_test_local_model", _smoke_test)
    monkeypatch.setattr(serving, "_unload_local_model", _unload)
    monkeypatch.setattr(
        serving,
        "reset_local_circuit_breaker",
        lambda: pytest.fail("circuit reset must not run when smoke fails"),
    )

    await serving._handle_memory_recovery(
        SimpleNamespace(value="critical"),
        SimpleNamespace(value="optimal"),
    )

    assert unload_calls == [("recovery_smoke_failed", True)]
    assert serving._memory_recovery_armed is True


@pytest.mark.asyncio
async def test_recovery_singleflight_joins_concurrent_callers(monkeypatch):
    serving = UnifiedModelServing()
    serving._running = True
    serving._memory_recovery_armed = True
    monkeypatch.setenv("JARVIS_LOCAL_RECOVERY_COOLDOWN_SECONDS", "0")

    local = PrimeLocalClient()
    local._model = None
    local._loaded = False
    serving._clients[ModelProvider.PRIME_LOCAL] = local

    release_load = asyncio.Event()
    calls = {"load": 0, "smoke": 0}

    async def _load_model(_model_name=None):
        calls["load"] += 1
        await release_load.wait()
        local._model = object()
        local._loaded = True
        return True

    async def _smoke_test(*_args, **_kwargs):
        calls["smoke"] += 1
        return True

    monkeypatch.setattr(serving, "load_model", _load_model)
    monkeypatch.setattr(serving, "smoke_test_local_model", _smoke_test)

    t1 = asyncio.create_task(
        serving.recover_local_model_singleflight(
            trigger="test_singleflight_1",
            require_armed=False,
            respect_cooldown=False,
        )
    )
    await asyncio.sleep(0)
    t2 = asyncio.create_task(
        serving.recover_local_model_singleflight(
            trigger="test_singleflight_2",
            require_armed=False,
            respect_cooldown=False,
        )
    )
    await asyncio.sleep(0)
    release_load.set()

    r1 = await t1
    r2 = await t2

    assert calls["load"] == 1
    assert calls["smoke"] == 1
    assert r1["ok"] is True
    assert r2["ok"] is True
    assert r2["singleflight_joined"] is True


@pytest.mark.asyncio
async def test_recovery_emits_background_warmup_hooks(monkeypatch):
    serving = UnifiedModelServing()
    serving._running = True
    serving._memory_recovery_armed = True
    monkeypatch.setenv("JARVIS_LOCAL_RECOVERY_COOLDOWN_SECONDS", "0")

    local = PrimeLocalClient()
    local._model = None
    local._loaded = False
    serving._clients[ModelProvider.PRIME_LOCAL] = local

    async def _load_model(_model_name=None):
        local._model = object()
        local._loaded = True
        return True

    async def _smoke_test(*_args, **_kwargs):
        return True

    events = []

    async def _hook(event):
        events.append(event)

    serving.register_local_warmup_hook(_hook)
    monkeypatch.setattr(serving, "load_model", _load_model)
    monkeypatch.setattr(serving, "smoke_test_local_model", _smoke_test)

    result = await serving.recover_local_model_singleflight(
        trigger="test_hook",
        require_armed=False,
        respect_cooldown=False,
    )
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    phases = [evt.get("phase") for evt in events]
    assert result["ok"] is True
    assert "recovery_start" in phases
    assert "recovery_success" in phases


@pytest.mark.asyncio
async def test_thrash_emergency_requires_multiple_events_before_offload(monkeypatch):
    serving = UnifiedModelServing()
    local = PrimeLocalClient()
    serving._clients[ModelProvider.PRIME_LOCAL] = local

    reasons = []

    async def _trigger(*, reason: str):
        reasons.append(reason)

    monkeypatch.setattr(
        ums_mod,
        "THRASH_EMERGENCY_EVENTS_BEFORE_OFFLOAD",
        2,
    )
    monkeypatch.setattr(serving, "_trigger_gcp_offload_from_thrash", _trigger)

    await serving._handle_thrash_state_change("emergency")
    assert reasons == []
    await serving._handle_thrash_state_change("emergency")
    assert reasons == ["mmap_thrash_emergency"]


# -- a thrash offload: the policy's switch, the cooldown, then one idle router -------------------------

class _Router:
    """A GCP router that records what it was asked, and what the local client's flag was meanwhile."""

    def __init__(self, state, local=None, fails=None):
        self._vm_lifecycle_state, self.local, self.fails = state, local, fails
        self.asked, self.swapping = [], None

    def _transition_vm_lifecycle(self, state, why):
        self.asked.append((state, why))

    async def _trigger_vm_provisioning(self, *, reason):
        self.swapping = self.local._model_swapping if self.local else None
        if self.fails:
            raise self.fails
        self.asked.append(("provision", reason))


def _offloading(monkeypatch, router, *, now=5000.0, last=0.0, cooldown=180.0, policy=True):
    """A serving layer whose GCP is *policy*, whose router is *router*, at time *now*; and the fetch count."""
    import backend.core.gcp_hybrid_prime_router as router_mod
    from backend.core import cloud_switch
    fetched = []

    async def get_router():
        fetched.append(1)
        return router

    serving = UnifiedModelServing()
    serving._thrash_last_gcp_offload_at, serving._thrash_emergency_event_count = last, 2
    monkeypatch.setattr(cloud_switch, "gcp_enabled", lambda: policy)
    monkeypatch.setattr(ums_mod, "THRASH_GCP_OFFLOAD_COOLDOWN_SECONDS", cooldown)
    monkeypatch.setattr(ums_mod.time, "time", lambda: now)
    monkeypatch.setattr(router_mod, "get_gcp_hybrid_prime_router", get_router)
    return serving, fetched


@pytest.mark.asyncio
@pytest.mark.parametrize("now, last, cooldown, fetches", [
    (1050.0, 1000.0, 180.0, 0),        # 50 s after the last one: suppressed
    (1179.9, 1000.0, 180.0, 0),
    (1180.0, 1000.0, 180.0, 1),        # the cooldown is over at exactly its length
    (1050.0, 0.0, 180.0, 1),           # never offloaded before
    (1050.0, 1000.0, 0.0, 1),          # no cooldown asked for
    (1050.0, 1000.0, -5.0, 1),         # a negative one is none
    (100.0, 0.0, 180.0, 1),            # never offloaded, on a clock that has only just started
    (900.0, 1000.0, 0.0, 1),           # no cooldown, and a clock that went back
])
async def test_thrash_offload_respects_cooldown(now, last, cooldown, fetches, monkeypatch, caplog):
    serving, fetched = _offloading(monkeypatch, None, now=now, last=last, cooldown=cooldown)
    with caplog.at_level(logging.INFO):
        await serving._trigger_gcp_offload_from_thrash(reason="unit_test_thrash")
    assert len(fetched) == fetches
    said = [r.getMessage() for r in caplog.records if "suppressed by cooldown" in r.getMessage()]
    assert len(said) == 1 - fetches
    if now == 1050.0 and not fetches:
        assert said == ["[ThrashCascade] Offload suppressed by cooldown (reason=unit_test_thrash, remaining=130.0s)"]


@pytest.mark.asyncio
async def test_thrash_offload_with_no_gcp_in_the_policy_never_fetches_the_router(monkeypatch):
    serving, fetched = _offloading(monkeypatch, None, policy=False)
    await serving._trigger_gcp_offload_from_thrash(reason="unit_test_thrash")
    assert fetched == [] and serving._thrash_emergency_event_count == 2


@pytest.mark.asyncio
async def test_thrash_offload_moves_an_idle_router_to_provisioning_and_holds_the_swap_flag_meanwhile(monkeypatch):
    from backend.core.gcp_hybrid_prime_router import VMLifecycleState as State
    local = PrimeLocalClient()
    router = _Router(State.IDLE, local)
    serving, fetched = _offloading(monkeypatch, router, now=5000.0)
    serving._clients[ModelProvider.PRIME_LOCAL] = local
    await serving._trigger_gcp_offload_from_thrash(reason="why")
    assert router.asked == [(State.TRIGGERING, "why"), (State.PROVISIONING, "thrash_bypass"), ("provision", "why")]
    assert (serving._thrash_last_gcp_offload_at, serving._thrash_emergency_event_count) == (5000.0, 0)
    assert router.swapping is True and local._model_swapping is False       # held for the call, then given back


@pytest.mark.asyncio
async def test_thrash_offload_leaves_a_swap_flag_it_does_not_own(monkeypatch):
    from backend.core.gcp_hybrid_prime_router import VMLifecycleState as State
    local = PrimeLocalClient()
    local._model_swapping = True                                            # _downgrade_model_one_tier's
    serving, _ = _offloading(monkeypatch, _Router(State.IDLE, local))
    serving._clients[ModelProvider.PRIME_LOCAL] = local
    await serving._trigger_gcp_offload_from_thrash(reason="why")
    assert local._model_swapping is True


@pytest.mark.asyncio
async def test_thrash_offload_leaves_a_busy_router_alone_and_says_so(monkeypatch, caplog):
    from backend.core.gcp_hybrid_prime_router import VMLifecycleState as State
    router = _Router(State.PROVISIONING)
    serving, fetched = _offloading(monkeypatch, router)
    with caplog.at_level(logging.INFO):
        await serving._trigger_gcp_offload_from_thrash(reason="why")
    assert fetched == [1] and router.asked == []
    assert (serving._thrash_last_gcp_offload_at, serving._thrash_emergency_event_count) == (0.0, 2)
    assert "skip duplicate offload trigger (reason=why)" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("router", [None, SimpleNamespace(_vm_lifecycle_state="idle")])
async def test_thrash_offload_without_a_router_that_can_move_does_nothing(router, monkeypatch, caplog):
    serving, fetched = _offloading(monkeypatch, router)
    with caplog.at_level(logging.DEBUG):
        await serving._trigger_gcp_offload_from_thrash(reason="why")
    assert fetched == [1] and serving._thrash_emergency_event_count == 2
    assert "ThrashCascade" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("fails, level, said", [
    (RuntimeError("quota"), logging.ERROR, "[ThrashCascade] GCP offload trigger failed: quota"),
    (ImportError("gone"), logging.DEBUG, "[ThrashCascade] GCP router not available"),
])
async def test_thrash_offload_that_fails_gives_the_swap_flag_back_and_says_what_happened(
        fails, level, said, monkeypatch, caplog):
    from backend.core.gcp_hybrid_prime_router import VMLifecycleState as State
    local = PrimeLocalClient()
    router = _Router(State.IDLE, local, fails=fails)
    serving, _ = _offloading(monkeypatch, router)
    serving._clients[ModelProvider.PRIME_LOCAL] = local
    with caplog.at_level(logging.DEBUG):
        await serving._trigger_gcp_offload_from_thrash(reason="why")
    assert router.swapping is True and local._model_swapping is False
    assert [(r.levelno, r.getMessage()) for r in caplog.records if "ThrashCascade" in r.getMessage()] == [(level, said)]
    assert serving._thrash_emergency_event_count == 2                       # not counted as an offload

import asyncio
import logging
from pathlib import Path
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


# -- the thrash cascade: one downgrade, once, and nothing after it -------------------------------------

def _cascading(monkeypatch, *, rank=None, loads=True, unload_fails=None):
    """A serving layer whose local model sits at *rank* of a three-tier catalog; and what it was asked."""
    catalog = [{"name": name, "filename": name + ".gguf", "quality_rank": tier}
               for name, tier in (("big", 1), ("small-b", 3), ("mid", 2), ("small-a", 3))]
    monkeypatch.setattr(PrimeLocalClient, "QUANT_CATALOG", catalog)
    serving, local, asked = UnifiedModelServing(), PrimeLocalClient(), []
    local._current_model_entry = next((entry for entry in catalog if entry["quality_rank"] == rank), None)
    serving._clients[ModelProvider.PRIME_LOCAL] = local

    async def unload(*, reason, arm_recovery):
        asked.append(("unload", reason, arm_recovery, local._model_swapping))
        if unload_fails:
            raise unload_fails

    async def load(*, model_name):
        asked.append(("load", model_name, local._model_swapping))
        return loads

    monkeypatch.setattr(serving, "_unload_local_model", unload)
    monkeypatch.setattr(local, "load_model", load)
    return serving, local, asked


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["thrashing", "emergency"])
async def test_thrash_downgrades_one_tier_once_and_holds_the_swap_flag_meanwhile(state, monkeypatch, caplog):
    serving, local, asked = _cascading(monkeypatch, rank=1)
    with caplog.at_level(logging.WARNING):
        await serving._handle_thrash_state_change(state)
    assert asked == [("unload", "thrash_downgrade", False, True), ("load", "mid.gguf", True)]
    assert local._thrash_downgrade_attempted is True and local._model_swapping is False
    assert [r.getMessage() for r in caplog.records if "ThrashCascade" in r.getMessage()] == [
        "[ThrashCascade] Downgrading: big -> mid"]


@pytest.mark.asyncio
@pytest.mark.parametrize("first, again", [("thrashing", "thrashing"), ("thrashing", "emergency"),
                                          ("emergency", "thrashing"), ("emergency", "emergency")])
async def test_thrash_that_goes_on_after_the_downgrade_has_no_step_left_and_says_so(first, again, monkeypatch, caplog):
    serving, local, asked = _cascading(monkeypatch, rank=1)
    await serving._handle_thrash_state_change(first)
    del asked[:]
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        await serving._handle_thrash_state_change(again)
    assert asked == [] and local._thrash_downgrade_attempted is True
    assert [(r.levelno, r.getMessage()) for r in caplog.records if "ThrashCascade" in r.getMessage()] == [
        (logging.WARNING, f"[ThrashCascade] Still {again} after the downgrade: no step is left")]


@pytest.mark.asyncio
async def test_thrash_downgrades_again_only_after_memory_read_healthy(monkeypatch):
    serving, local, asked = _cascading(monkeypatch, rank=1)
    await serving._handle_thrash_state_change("thrashing")
    await serving._handle_thrash_state_change("healthy")
    assert local._thrash_downgrade_attempted is False and len(asked) == 2
    await serving._handle_thrash_state_change("thrashing")
    assert len(asked) == 4


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["recovering", "", "THRASHING"])
async def test_a_thrash_state_the_cascade_does_not_know_moves_nothing(state, monkeypatch):
    serving, local, asked = _cascading(monkeypatch, rank=1)
    await serving._handle_thrash_state_change(state)
    assert asked == [] and local._thrash_downgrade_attempted is False


@pytest.mark.asyncio
async def test_thrash_with_no_local_client_does_nothing(monkeypatch, caplog):
    serving, _, asked = _cascading(monkeypatch, rank=1)
    serving._clients[ModelProvider.PRIME_LOCAL] = object()
    with caplog.at_level(logging.DEBUG):
        for state in ("healthy", "thrashing", "emergency"):
            await serving._handle_thrash_state_change(state)
    assert asked == [] and "ThrashCascade" not in caplog.text


@pytest.mark.parametrize("rank, name", [(1, "mid"), (2, "small-b"), (3, None), (0, "big")])
def test_the_next_smaller_model_is_the_nearest_tier_below_and_the_first_listed_of_a_tie(rank, name, monkeypatch):
    serving, local, _ = _cascading(monkeypatch, rank=1)
    local._current_model_entry = {"quality_rank": rank}
    found = serving._next_smaller_model(local)
    assert (found and found["name"]) == name


def test_a_loaded_model_with_no_rank_counts_as_the_largest(monkeypatch):
    serving, local, _ = _cascading(monkeypatch, rank=1)
    local._current_model_entry = {"name": "unranked"}
    assert serving._next_smaller_model(local)["name"] == "big"


@pytest.mark.asyncio
@pytest.mark.parametrize("rank, level, said", [
    (None, logging.DEBUG, "[ThrashCascade] No model loaded yet — skipping downgrade"),
    (3, logging.WARNING, "[ThrashCascade] Already on smallest model — cannot downgrade further"),
])
async def test_a_downgrade_with_nowhere_to_go_touches_nothing_and_says_why(rank, level, said, monkeypatch, caplog):
    serving, local, asked = _cascading(monkeypatch, rank=rank)
    with caplog.at_level(logging.DEBUG):
        await serving._downgrade_model_one_tier()
    assert asked == [] and local._model_swapping is False
    assert [(r.levelno, r.getMessage()) for r in caplog.records if "ThrashCascade" in r.getMessage()] == [(level, said)]


@pytest.mark.asyncio
@pytest.mark.parametrize("client", [None, object()])
async def test_a_downgrade_with_no_local_client_says_so(client, monkeypatch, caplog):
    serving, _, asked = _cascading(monkeypatch, rank=1)
    serving._clients[ModelProvider.PRIME_LOCAL] = client
    with caplog.at_level(logging.WARNING):
        await serving._downgrade_model_one_tier()
    assert asked == [] and "[ThrashCascade] No PrimeLocalClient — cannot downgrade" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("loads, unload_fails, said, steps", [
    (False, None, "[ThrashCascade] Downgrade load failed", 2),
    (True, RuntimeError("busy"), "[ThrashCascade] Downgrade error: busy", 1),
])
async def test_a_downgrade_that_fails_gives_the_swap_flag_back_and_says_what_happened(
        loads, unload_fails, said, steps, monkeypatch, caplog):
    serving, local, asked = _cascading(monkeypatch, rank=2, loads=loads, unload_fails=unload_fails)
    with caplog.at_level(logging.ERROR):
        await serving._downgrade_model_one_tier()
    assert len(asked) == steps and local._model_swapping is False
    assert [(r.levelno, r.getMessage()) for r in caplog.records if "ThrashCascade" in r.getMessage()] == [
        (logging.ERROR, said)]


def test_the_cascade_has_no_cloud_step_left():
    source = Path(ums_mod.__file__).read_text(encoding="utf-8")
    for gone in ("gcp_hybrid_prime_router", "_trigger_gcp_offload_from_thrash", "THRASH_GCP_OFFLOAD",
                 "THRASH_EMERGENCY_EVENTS_BEFORE_OFFLOAD"):
        assert gone not in source

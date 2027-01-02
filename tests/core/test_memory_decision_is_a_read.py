"""Whether the speaker model may be loaded here is asked once, of the memory authority.

``ml_engine_registry`` judged memory in five places by numbers of its own (6 and
2 GB of available RAM, the quantizer's tier, its thrash state), and they
disagreed: in two boots (2026-12-31) the startup choice said "no startup backend,
memory critical" and the prewarm loaded the same model 7 to 10 seconds later.
Now every one asks ``MLConfig.room_here``, which asks ``may_load`` (K1).

Asking changes nothing: the question once forced a full ``gc.collect()`` on the
event loop (the first stall of three boots: 1.65 s, 3.31 s, 5.42 s).
"""
from __future__ import annotations

import ast
import asyncio
import gc
import inspect
from pathlib import Path

import pytest

from backend.core import load_costs, memory_budget_broker
from backend.voice_unlock import ml_engine_registry as mer
from backend.voice_unlock.ml_engine_registry import MLConfig

REPO = Path(__file__).resolve().parents[2]
SOURCE = (REPO / "backend/voice_unlock/ml_engine_registry.py").read_text(encoding="utf-8")
NO = (False, "518 MB (+25%) does not fit: memory pressure is critical")
YES = (True, "518 MB fits")


@pytest.fixture
def authority(monkeypatch):
    """The memory authority, answering what the test sets; ``asked`` holds each name asked for."""
    class Authority:
        answer, asked = YES, []

        async def may_load(self, name):
            self.asked.append(name)
            return self.answer
    it = Authority()
    it.asked = []
    monkeypatch.setattr(memory_budget_broker, "may_load", it.may_load)
    monkeypatch.setattr(MLConfig, "last_room", (False, "not asked yet"))
    return it


@pytest.fixture
def registry(monkeypatch):
    monkeypatch.setattr(mer.MLEngineRegistry, "_instance", None)     # this test's own, not left behind
    made = mer.MLEngineRegistry()
    made.later = []
    monkeypatch.setattr(made, "_schedule_deferred_ecapa_recovery", lambda *a, **k: made.later.append("later"))
    monkeypatch.setattr(made, "_apply_ecapa_backend_environment", lambda *a, **k: None)
    for name in ("JARVIS_DOCKER_ECAPA_ACTIVE", "JARVIS_ECAPA_BACKEND", "JARVIS_ECAPA_FORCE_BACKEND"):
        monkeypatch.delenv(name, raising=False)
    return made


def _loading(registry, monkeypatch, loaded=False):
    """The speaker engine, its loads counted instead of made."""
    did = []

    async def load(*a, **k):
        did.append("load")
        return True
    monkeypatch.setattr(registry._engines["ecapa_tdnn"], "load", load)
    monkeypatch.setattr(registry, "_local_ecapa_loaded", lambda: loaded)
    return did


# -- the question ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("answer", [YES, NO])
def test_the_answer_is_the_authoritys_for_what_the_speaker_model_costs(authority, answer):
    authority.answer = answer
    assert asyncio.run(MLConfig.room_here()) == answer
    assert authority.asked == [mer.SPEAKER_MODEL]


def test_the_policy_prices_the_speaker_model_and_does_not_guess():
    settings = load_costs.settings()
    assert settings.measured_mb[mer.SPEAKER_MODEL] > settings.unknown_cost_mb


def test_asking_collects_nothing(authority, monkeypatch):
    done = []
    monkeypatch.setattr(gc, "collect", lambda *a, **k: done.append("gc.collect") or 0)
    asyncio.run(MLConfig.room_here())
    assert done == [] and list(inspect.signature(MLConfig.room_here).parameters) == []


def test_a_status_says_the_last_answer_and_asks_nothing(authority, registry, monkeypatch):
    monkeypatch.setattr(mer, "_registry", None)
    assert mer.get_ml_routing_status()["memory"] == {"room_here": False, "reason": "not asked yet"}
    authority.answer = YES
    asyncio.run(MLConfig.room_here())
    monkeypatch.setattr(mer, "_registry", registry)
    assert mer.get_ml_routing_status()["memory"] == {"room_here": True, "reason": YES[1]}
    assert len(authority.asked) == 1


# -- the places that ask it --------------------------------------------------------------------------------

@pytest.mark.parametrize("answer, chosen", [(YES, "local"), (NO, None)])
def test_the_startup_choice_is_the_authoritys(authority, registry, monkeypatch, answer, chosen):
    async def none():
        return []
    monkeypatch.setattr(registry, "_discover_cloud_endpoint_candidates", none)
    authority.answer = answer
    result = asyncio.run(registry.determine_startup_backend(source="test"))
    assert result["selected_backend"] == chosen and answer[1] in result["decision_reason"]
    assert authority.asked == [mer.SPEAKER_MODEL]


@pytest.mark.parametrize("answer, loads, later", [(YES, ["load"], []), (NO, [], ["later"])])
def test_the_fallback_loads_only_where_there_is_room_and_else_tries_later(
        authority, registry, monkeypatch, answer, loads, later):
    did = _loading(registry, monkeypatch)
    authority.answer = answer
    assert asyncio.run(registry._fallback_to_local_ecapa("test")) is (answer is YES)
    assert did == loads and registry.later == later


def test_a_model_already_in_memory_is_not_asked_about(authority, registry, monkeypatch):
    did = _loading(registry, monkeypatch, loaded=True)
    authority.answer = NO
    assert asyncio.run(registry._fallback_to_local_ecapa("test")) is True
    assert did == ["load"] and authority.asked == [] and registry.later == []


def _recovering(registry, monkeypatch, loaded):
    """The recovery with no cloud, its fence and its checks answering; what it fell back to."""
    fell = []

    async def no_cloud(*a, **k):
        return False

    async def fell_back(reason):
        fell.append(reason)
        return False
    monkeypatch.setattr(registry, "_acquire_recovery_fence", lambda *a, **k: True)
    monkeypatch.setattr(registry, "_release_recovery_fence", lambda *a, **k: None)
    monkeypatch.setattr(registry, "_local_ecapa_loaded", lambda: loaded)
    monkeypatch.setattr(registry, "_fallback_to_cloud", no_cloud)
    monkeypatch.setattr(registry, "_fallback_to_local_ecapa", fell_back)
    return fell


@pytest.mark.parametrize("answer, loaded, falls, asks", [(YES, False, 1, 1), (NO, False, 0, 1), (NO, True, 1, 0)])
def test_the_recovery_falls_back_here_only_where_there_is_room(
        authority, registry, monkeypatch, answer, loaded, falls, asks):
    fell = _recovering(registry, monkeypatch, loaded)
    authority.answer = answer
    asyncio.run(registry._attempt_ecapa_recovery(source="test"))
    assert len(fell) == falls and len(authority.asked) == asks


@pytest.mark.parametrize("answer, prewarmed", [(YES, True), (NO, False)])
def test_a_refused_fallback_is_not_undone_by_a_full_prewarm(authority, registry, monkeypatch, answer, prewarmed):
    """Memory was short, the cloud did not answer, the fallback failed: the whole prewarm runs only if
    there is room by now."""
    did, answers = [], [NO, answer]

    async def may_load(name):
        return answers.pop(0)

    async def no(*a, **k):
        return False

    async def no_cloud(*a, **k):
        return False, "no cloud"

    async def prewarm(*a, **k):
        did.append("prewarm")
    monkeypatch.setattr(memory_budget_broker, "may_load", may_load)
    monkeypatch.setattr(MLConfig, "SKIP_PREWARM", False)
    monkeypatch.setattr(MLConfig, "hands_off_to_cloud", classmethod(lambda cls: True))
    monkeypatch.setattr(MLConfig, "cloud_refusal", classmethod(lambda cls: None))
    for name, to in (("_activate_cloud_routing", no), ("_verify_cloud_backend_ready", no_cloud),
                     ("_fallback_to_local_ecapa", no), ("_prewarm_parallel", prewarm), ("_prewarm_sequential", prewarm)):
        monkeypatch.setattr(registry, name, to)
    status = asyncio.run(registry.prewarm_all_blocking(startup_decision=None))
    assert bool(did) is prewarmed and answers == []
    assert prewarmed or (status.is_ready is False and registry.later == ["later"])


# -- and none of them judges again ------------------------------------------------------------------------

def test_the_registry_keeps_no_memory_numbers_of_its_own():
    names = {n.attr for n in ast.walk(ast.parse(SOURCE)) if isinstance(n, ast.Attribute)} | {
        n.id for n in ast.walk(ast.parse(SOURCE)) if isinstance(n, ast.Name)} | {
        a.name for n in ast.walk(ast.parse(SOURCE)) if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names}
    assert not names & {"virtual_memory", "MemoryTier", "RAM_THRESHOLD_LOCAL", "RAM_THRESHOLD_CLOUD",
                        "RAM_THRESHOLD_CRITICAL", "MEMORY_PRESSURE_THRESHOLD"}
    assert "JARVIS_RAM_THRESHOLD" not in SOURCE


@pytest.mark.parametrize("answer, tried", [(YES, ["registry"]), (NO, ["cloud", "registry"])])
def test_the_unlock_service_asks_the_same_question_and_tries_a_cloud_only_without_room(
        authority, monkeypatch, answer, tried):
    from backend.voice_unlock import intelligent_voice_unlock_service as unlock
    service, did = object.__new__(unlock.IntelligentVoiceUnlockService), []

    async def cloud():
        did.append("cloud")
        return False

    class Reached(BaseException):
        """Step 2 has begun: what follows is not this test's."""

    async def registry():
        did.append("registry")
        raise Reached
    service._try_cloud_ecapa = cloud
    monkeypatch.setattr(mer, "get_ml_registry", registry)
    authority.answer = answer
    method = next(m for m in vars(unlock.IntelligentVoiceUnlockService).values()
                  if inspect.iscoroutinefunction(m) and "MLConfig.room_here" in inspect.getsource(m))
    with pytest.raises(Reached):
        asyncio.run(method(service))
    assert did == tried and authority.asked == [mer.SPEAKER_MODEL]

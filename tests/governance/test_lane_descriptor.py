"""One description per lane; a lane that cannot be used is only a missing candidate."""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from backend.core import spend_estimate as se
from backend.core.ouroboros.governance import candidate_generator as cg
from backend.core.ouroboros.governance import claude_circuit_breaker as ccb
from backend.core.ouroboros.governance import lane_attempts, metered_claude, paid_lanes
from backend.core.ouroboros.governance import lane_descriptor as ld
from backend.core.ouroboros.governance import provider_availability as pa

CTX = SimpleNamespace(provider_route="immediate", task_complexity="trivial", op_id="op-1")
LANES = [("doubleword", "dw-model"), ("claude", "claude-model")]


class World:
    def __init__(self):
        self.usd = {"dw-model": 0.03, "claude-model": 0.02}       # Claude is the cheaper one here
        self.refused, self.rates, self.asked = {}, {}, []
        self.health = {"claude_available": True, "claude_reason": "closed", "dw_healthy": True, "dw_reason": "ok"}


@pytest.fixture
def world(monkeypatch):
    w = World()

    async def forecast(lane, model, **kw):
        w.asked.append((lane, model, kw["job"]))
        return None if w.usd.get(model) is None else SimpleNamespace(usd=w.usd[model])

    async def tries(models, _context):
        return [w.rates.get(m, 1.0) for m in models] if all(m in w.rates for m in models) else [1.0] * len(models)
    monkeypatch.setattr(se, "forecast", forecast)
    monkeypatch.setattr(lane_attempts, "expected_attempts", tries)
    monkeypatch.setattr(paid_lanes, "allowed_verdict",
                        lambda n: paid_lanes.LaneVerdict(n not in w.refused, w.refused.get(n, "on")))
    monkeypatch.setattr(pa, "collect_provider_availability", lambda **_: pa.ProviderAvailabilitySnapshot(**w.health))
    monkeypatch.setattr(metered_claude, "asked_by_a_person", lambda _ctx: True)
    ccb.reset_singleton_for_tests()
    yield w
    ccb.reset_singleton_for_tests()


def described():
    return asyncio.run(ld.describe(LANES, CTX, "the-job"))


def dw_first():
    gen = SimpleNamespace(_primary=SimpleNamespace(_model="dw-model"), _fallback=SimpleNamespace(_model="claude-model"))
    return asyncio.run(cg.CandidateGenerator._asked_goal_tries_primary_first(gen, CTX))


def test_a_descriptor_holds_what_each_source_says(world):
    world.rates = {"dw-model": 1.5, "claude-model": 1.0}
    dw, claude = described()
    assert (dw.name, dw.model, dw.why_not, dw.call_usd, dw.attempts) == ("doubleword", "dw-model", "", 0.03, 1.5)
    assert dw.usd_to_complete == pytest.approx(0.045) and claude.usd_to_complete == pytest.approx(0.02)
    assert dw.said() == "doubleword=$0.0300 x1.50"
    assert world.asked == [("doubleword", "dw-model", "the-job"), ("claude", "claude-model", "the-job")]


def test_the_cheaper_lane_goes_first_when_both_can_be_used(world):
    assert dw_first() is False
    world.usd["dw-model"] = 0.01
    assert dw_first() is True


def test_two_lanes_that_cost_the_same_keep_the_routes_own(world):
    world.usd["dw-model"] = 0.02
    assert ld.cheapest(described()).name == "claude" and dw_first() is False


def test_claude_switched_off_is_not_asked_first_nor_forecast(world):
    world.refused["claude"] = "JARVIS_CLAUDE_ENABLED=false"
    assert dw_first() is True
    assert [lane for lane, *_ in world.asked] == ["doubleword"]
    assert described()[1].said() == "claude=JARVIS_CLAUDE_ENABLED=false"


def test_a_refusal_without_words_still_refuses(world):
    world.refused["claude"] = ""
    assert described()[1].why_not == "refused"


def test_a_lane_that_is_down_is_not_a_candidate(world):
    world.health.update(claude_available=False, claude_reason="half_open_probing")
    assert dw_first() is True and described()[1].why_not == "down: half_open_probing"
    world.health.update(dw_healthy=False, dw_reason="transport_degraded")
    assert described()[0].why_not == "down: transport_degraded"
    assert ld.cheapest(described()) is None and dw_first() is False           # none: the route as it was


def test_doubleword_down_leaves_claude_even_when_dearer(world):
    world.usd["dw-model"] = 0.001
    world.health.update(dw_healthy=False)
    assert dw_first() is False


def test_an_unpriced_lane_is_not_a_candidate(world):
    world.usd["claude-model"] = None
    assert described()[1].why_not == "not priced" and described()[1].usd_to_complete == float("inf")
    assert dw_first() is True


def test_a_free_forecast_is_a_price(world):
    world.usd["dw-model"] = 0.0
    assert described()[0].why_not == "" and dw_first() is True


def test_a_lane_that_cannot_be_used_does_not_withhold_the_others_track_record(world):
    world.rates = {"dw-model": 2.0}                                            # Claude has none
    assert [d.attempts for d in described()] == [1.0, 1.0]
    world.refused["claude"] = "off"
    assert described()[0].attempts == 2.0 and described()[1].attempts == 1.0


def test_a_lane_nothing_reports_the_health_of_is_not_a_candidate(world):
    [lane] = asyncio.run(ld.describe([("jprime", "dw-model")], CTX, "j"))
    assert lane.why_not == "down: no health source"


def test_a_ranking_fault_keeps_the_route(world, monkeypatch):
    world.usd["dw-model"] = 0.001
    monkeypatch.setattr(pa, "collect_provider_availability", lambda **_: 1 / 0)
    assert dw_first() is False


# ------------------------------------------------------------ the breaker's way back
def test_the_breaker_asked_is_the_one_there_is_now(world, monkeypatch, tmp_path):
    monkeypatch.undo()                                                         # the real availability
    monkeypatch.setenv("JARVIS_DW_SURFACE_HEALTH_PATH", str(tmp_path / "none.json"))
    monkeypatch.setattr(pa, "_persisted_claude_economic_down", lambda *_a, **_k: False)
    monkeypatch.setattr(pa, "_paid_lane_switched_on", lambda _name: True)
    monkeypatch.setattr(pa, "get_claude_circuit_breaker", lambda: 1 / 0)       # held since an earlier import
    assert ld._down("claude") == "" and ld._down("doubleword") == ""
    tripped()
    assert ld._down("claude") == "down: breaker_open_transport"


def tripped():
    breaker = ccb.get_claude_circuit_breaker()
    for _ in range(breaker.snapshot()["failure_threshold"]):
        breaker.record_transport_exhaustion()
    assert breaker.state is ccb.CircuitState.OPEN
    return breaker


def test_an_open_breaker_is_down_only_until_its_window_has_passed(world, monkeypatch):
    world.health.update(claude_available=False, claude_reason="breaker_open_transport")
    breaker = tripped()
    assert dw_first() is True
    breaker._tripped_at_monotonic = 1000.0                                     # whole: (t + w) - t is exactly w
    at = 1000.0 + breaker.snapshot()["effective_recovery_window_s"]
    assert breaker.recovery_due(at - 0.01) is False and breaker.recovery_due(at) is True
    monkeypatch.setattr(ccb.time, "monotonic", lambda: at + 1)
    assert dw_first() is False                                                 # ranked again, so it can recover
    assert breaker.state is ccb.CircuitState.OPEN                              # reading took no probe slot


def test_recovery_is_due_only_from_an_open_breaker(world):
    breaker = ccb.get_claude_circuit_breaker()
    assert breaker.recovery_due(time.monotonic() + 1e9) is False
    tripped()
    assert breaker.recovery_due() is False
    breaker._state = ccb.CircuitState.HALF_OPEN
    assert breaker.recovery_due(time.monotonic() + 1e9) is False

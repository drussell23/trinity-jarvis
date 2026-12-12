"""The owner's work first (PR-F3; live session 2026-12-03, S2 + S4 + S5).

* S2: the operator's own goal was preempted "for the user" and restarted,
  twice, and its narration task died with an exception nobody retrieved.
* S4: with no local model the pool was locked to one lane, and the goal
  waited five minutes behind background work.
* S5: a dormant Sentinel still ran roadmap, backlog and advisory work.

Real pool, real ledger (a temp folder), the real Anthropic SDK over a mock
transport, the real intake router. Nothing reaches a provider; nothing is
played or spoken.
"""
from __future__ import annotations

import asyncio
import dataclasses
import gc
import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

httpx = pytest.importorskip("httpx")
pytest.importorskip("anthropic")

from backend.core import ov_work_state as ows  # noqa: E402
from backend.core import spend_pools  # noqa: E402
from backend.core.ouroboros.cli import ov as ov_cli  # noqa: E402
from backend.core.ouroboros.governance import burst_gate as bg  # noqa: E402
from backend.core.ouroboros.governance import governed_loop_service as gls_module  # noqa: E402
from backend.core.ouroboros.governance import live_preemption as lp  # noqa: E402
from backend.core.ouroboros.governance import metered_claude as mc  # noqa: E402
from backend.core.ouroboros.governance import owner_first as of  # noqa: E402
from backend.core.ouroboros.governance import preemption as pre  # noqa: E402
from backend.core.ouroboros.governance.aegis_provider_bridge import make_async_anthropic_client  # noqa: E402
from backend.core.ouroboros.governance.autonomy import engine_slots  # noqa: E402
from backend.core.ouroboros.governance.background_agent_pool import (  # noqa: E402
    BackgroundAgentPool, BackgroundOp, _run_with_priority,
)
from backend.core.ouroboros.governance.intake import IntakeRouterConfig, UnifiedIntakeRouter  # noqa: E402
from backend.core.ouroboros.governance.intake.intent_envelope import OPERATOR_ORIGIN_KEY, make_envelope  # noqa: E402
from backend.core.ouroboros.governance.op_context import OperationContext  # noqa: E402
from tests.governance.test_live_preemption import ask_claude, holds, ledger, live  # noqa: E402,F401

POLICY = {"max_autonomous": 3, "provider_concurrency": {"doubleword": 2, "claude": 2},
          "owner_express_slots": 1, "dormancy_hold": True, "held_max": 4}
#: Sources that are nobody's request (roadmap, backlog, an advisory, a sensor, the planner's discovery).
AUTONOMOUS = ("roadmap", "backlog", "security_advisory", "todo_scanner", "exploration", "intent_discovery")
OWNER = ("voice_human", "operator_chat", "cli_emergency", "human_override")


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for name in ov_cli._SENTINEL_FLAGS:
        monkeypatch.delenv(name, raising=False)
    of.reset_for_tests()
    pre.reset_preemptions()
    lp.reset_for_tests()
    yield
    of.reset_for_tests()
    pre.reset_preemptions()
    lp.reset_for_tests()


def ctx(source="backlog", op_id=None, evidence=None):
    made = OperationContext.create(target_files=("backend/core/app_hands.py",), description="add a docstring",
                                   signal_source=source)
    changes = {}
    if op_id:
        changes["op_id"] = op_id
    if evidence is not None:
        changes["intake_evidence_json"] = json.dumps(evidence)
    return dataclasses.replace(made, **changes) if changes else made


def envelope(source, description="tidy a module", evidence=None):
    target = "backend/" + "_".join(description.split()) + ".py"            # its own file: none queues behind another
    return make_envelope(source=source, description=description, target_files=(target,), repo="jarvis",
                         confidence=0.9, urgency="normal", evidence=dict(evidence or {"signature": description}),
                         requires_human_ack=False)


def dormant(monkeypatch):
    for name in ov_cli._SENTINEL_FLAGS:
        monkeypatch.setenv(name, "false")


def armed(monkeypatch):
    for name in ov_cli._SENTINEL_FLAGS:
        monkeypatch.setenv(name, "true")


async def until(check, tries=400):
    for _ in range(tries):
        if check():
            return True
        await asyncio.sleep(0.005)
    return False


def status_of_last(pool, op_id):
    """The status of the op's latest run (a yielded op is re-ingested as a new pool entry)."""
    found = [op.status for op in pool._ops.values() if op.context.op_id == op_id]
    return found[-1] if found else ""


def status_of(pool, op_id):
    return next((op.status for op in pool._ops.values() if op.context.op_id == op_id), "")


# ============================================================ who asked: ONE predicate
def test_the_policy_declares_the_scheduling_bounds():
    found = of.policy()
    assert found is not None and found["max_autonomous"] >= 1 and found["owner_express_slots"] >= 1
    assert found["dormancy_hold"] is True and found["held_max"] >= 1
    assert set(found["provider_concurrency"]) >= {"doubleword", "claude"}


@pytest.mark.parametrize("source", OWNER)
def test_what_a_person_speaks_through_is_the_owners(source):
    assert of.is_owner_direct(source) and of.ctx_is_owner_direct(ctx(source))


@pytest.mark.parametrize("source", AUTONOMOUS + ("", "unknown"))
def test_what_nobody_asked_for_is_not_the_owners(source):
    assert not of.is_owner_direct(source) and not of.ctx_is_owner_direct(SimpleNamespace(signal_source=source))


def test_a_goal_the_operator_sanctioned_is_the_owners_whatever_its_source():
    sanctioned = {OPERATOR_ORIGIN_KEY: True}
    assert of.is_owner_direct("roadmap", sanctioned) and not of.is_owner_direct("roadmap", {OPERATOR_ORIGIN_KEY: "yes"})
    assert of.ctx_is_owner_direct(ctx("roadmap", evidence=sanctioned))
    assert of.envelope_is_owner_direct(envelope("roadmap", evidence=sanctioned))
    assert not of.envelope_is_owner_direct(envelope("roadmap"))


def test_the_policys_word_and_the_human_sources_are_one_answer(monkeypatch):
    monkeypatch.setattr(spend_pools, "asked_by_a_person", lambda source: source == "trace_goal")
    assert of.is_owner_direct("trace_goal") and of.is_owner_direct("voice_human") and not of.is_owner_direct("backlog")
    assert mc.asked_by_a_person(ctx("trace_goal")) and mc.asked_by_a_person(ctx("roadmap", evidence={OPERATOR_ORIGIN_KEY: True}))
    assert bg.rank_of(SimpleNamespace(signal_source="trace_goal", signal_urgency="low"),
                      {"high_urgencies": frozenset()}) == bg.USER_GOAL
    assert bg.rank_of(SimpleNamespace(signal_source="backlog", signal_urgency="low"),
                      {"high_urgencies": frozenset()}) == bg.OTHER


def test_an_op_resumed_from_a_checkpoint_is_whose_it_first_was():
    resumed = envelope("roadmap", evidence={"trace_lineage": {"origin_source": "operator_chat"}})
    by_a_sensor = envelope("roadmap", evidence={"trace_lineage": {"origin_source": "backlog"}})
    assert of.envelope_is_owner_direct(resumed) and not of.envelope_is_owner_direct(by_a_sensor)


def test_a_predicate_that_cannot_read_the_policy_still_knows_the_human_sources(monkeypatch):
    def broken(_source):
        raise RuntimeError("no policy")
    monkeypatch.setattr(spend_pools, "asked_by_a_person", broken)
    assert of.is_owner_direct("operator_chat") and not of.is_owner_direct("backlog")


# ============================================================ S2: the shield
def test_a_shielded_op_is_never_marked_and_a_pending_mark_is_dropped():
    assert pre.request_preemption("mine") is True and pre.is_preemption_requested("mine")
    with pre.shielded("mine"):
        assert pre.is_shielded("mine") and not pre.is_preemption_requested("mine")     # the old mark went
        assert pre.request_preemption("mine") is False
        assert not pre.is_preemption_requested("mine")
        pre.check_preemption("mine")                                                # does not raise
        assert pre.request_preemption("another") is True                            # only its own id
    assert not pre.is_shielded("mine")
    assert not pre.is_preemption_requested("mine")                                  # nothing waits for its next run
    assert pre.request_preemption("mine") is True                                   # after the run: as ever
    with pytest.raises(pre.OperationPreemptedError):
        pre.check_preemption("mine")


def test_two_runs_of_one_op_are_shielded_until_the_last_ends():
    with pre.shielded("mine"):
        with pre.shielded("mine"):
            pass
        assert pre.is_shielded("mine") and pre.request_preemption("mine") is False
    assert not pre.is_shielded("mine")
    with pre.shielded(""):
        assert not pre.is_shielded("")


def test_a_shield_ends_when_its_run_fails():
    with pytest.raises(RuntimeError):
        with pre.shielded("mine"):
            raise RuntimeError("the run failed")
    assert not pre.is_shielded("mine") and pre.request_preemption("mine") is True


def test_a_call_in_flight_for_a_shielded_op_is_not_stopped():
    async def scenario():
        reached = asyncio.Event()

        async def call():
            with lp.inflight():
                reached.set()
                await asyncio.sleep(0.05)
                return "answered"
        with lp.bound("mine"):
            with pre.shielded("mine"):
                task = asyncio.ensure_future(call())
                await reached.wait()
                assert lp.in_flight("mine") == 1
                stopped = lp.preempt("mine")
                return stopped, await task
    assert asyncio.run(scenario()) == (0, "answered")


def test_an_unshielded_call_in_flight_is_still_stopped():
    async def scenario():
        reached = asyncio.Event()

        async def call():
            with lp.inflight() as entry:
                reached.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError as exc:
                    raise lp.yielded(entry, exc) or exc
        with lp.bound("engine"):
            task = asyncio.ensure_future(call())
            await reached.wait()
            stopped = lp.preempt("engine")
            with pytest.raises(pre.OperationPreemptedError):
                await task
            return stopped
    assert asyncio.run(scenario()) == 1


# ============================================================ S2: the run is the owner's from its first call
class Recording:
    """An orchestrator that says what each run saw."""

    def __init__(self):
        self.seen = []

    async def run(self, context):
        child = await asyncio.ensure_future(self._child())
        self.seen.append((context.op_id, mc.ledger_job(), pre.is_shielded(context.op_id), child))
        return context

    async def _child(self):
        return mc.ledger_job()


def test_the_owners_run_is_held_as_the_owners_and_shielded_and_the_next_run_is_not():
    async def scenario():
        orch = Recording()
        await _run_with_priority(orch, ctx("operator_chat", "mine"))
        await _run_with_priority(orch, ctx("backlog", "engine"))
        return orch.seen, mc.asked_var.get(), pre.is_shielded("mine")
    seen, left, still = asyncio.run(scenario())
    asked, engine = f"{mc.ASKED_PREFIX}:generation", f"{mc.JOB_PREFIX}:generation"
    assert seen == [("mine", asked, True, asked), ("engine", engine, False, engine)]
    assert left is False and still is False            # one worker runs many ops: nothing is left set


def test_a_sanctioned_goal_runs_as_the_owners_too():
    async def scenario():
        orch = Recording()
        await _run_with_priority(orch, ctx("roadmap", "sanctioned", {OPERATOR_ORIGIN_KEY: True}))
        return orch.seen
    assert asyncio.run(scenario()) == [("sanctioned", f"{mc.ASKED_PREFIX}:generation", True,
                                        f"{mc.ASKED_PREFIX}:generation")]


def test_a_failed_owner_run_leaves_no_shield_and_no_flag():
    class Failing:
        async def run(self, context):
            raise RuntimeError("generation failed")

    async def scenario():
        with pytest.raises(RuntimeError):
            await _run_with_priority(Failing(), ctx("operator_chat", "mine"))
        return mc.asked_var.get(), pre.is_shielded("mine")
    assert asyncio.run(scenario()) == (False, False)


class EarlyCall:
    """Runs an op the way the live one ran: a paid call BEFORE generation
    begins (its narration, its plan) -- nothing has said who asked yet."""

    def __init__(self, wire):
        self.runs, self.wire = [], wire

    async def run(self, context):
        self.runs.append(context.op_id)
        client = make_async_anthropic_client(api_key="test-key", max_retries=0, http_client=httpx.AsyncClient(
            transport=httpx.MockTransport(lambda request: self.wire.append(context.op_id) or httpx.Response(500))))
        try:
            await ask_claude(client)
        except pre.OperationPreemptedError:
            raise
        except Exception:  # noqa: BLE001 -- the mock provider answers 500: the call was SENT, which is the point
            pass
        return context


def test_the_owners_goal_is_not_preempted_for_the_user_it_is(ledger, live):  # noqa: F811
    """The live failure: while the user is being served, the operator's own
    goal made an early call as the engine's unattended work, was refused "for
    the user", and was re-ingested -- twice. It runs once, and its call is sent."""
    wire = []

    async def scenario():
        live.why = "hearing the user"
        orch = EarlyCall(wire)
        pool = BackgroundAgentPool(orchestrator=orch, pool_size=1, queue_size=16)
        await pool.start()
        try:
            await pool.submit(ctx("operator_chat", "mine"))
            assert await until(lambda: status_of(pool, "mine") == "completed")
            assert pool._preempt_for_live() == []
            return orch.runs, [op.status for op in pool._ops.values()]
        finally:
            await pool.stop()
    runs, statuses = asyncio.run(scenario())
    assert runs == ["mine"] and statuses == ["completed"]            # once: never "preempted", never re-ingested
    assert wire == ["mine"]                                           # the call went out as the user's own


def test_the_engines_own_early_call_still_yields_to_the_user(ledger, live):  # noqa: F811
    wire = []

    async def scenario():
        live.why = "hearing the user"
        with lp.bound("engine"):
            with mc.asked_scope(False):
                with pytest.raises(pre.OperationPreemptedError):
                    await EarlyCall(wire).run(ctx("backlog", "engine"))
    asyncio.run(scenario())
    assert wire == [] and holds(ledger) == []


def test_a_shielded_op_whose_call_is_held_back_fails_that_call_and_is_not_preempted(ledger, live):  # noqa: F811
    """Even a call that lost who asked (a task started outside the run) is
    never turned into a preemption of the owner's op."""
    from backend.core import voice_brain_lane as lane
    wire = []

    async def scenario():
        live.why = "hearing the user"
        client = make_async_anthropic_client(api_key="test-key", max_retries=0, http_client=httpx.AsyncClient(
            transport=httpx.MockTransport(lambda request: wire.append(request) or httpx.Response(500))))
        with lp.bound("mine"), pre.shielded("mine"), mc.asked_scope(False):
            with pytest.raises(lane.BrainFault) as fault:
                await ask_claude(client)
        return fault.value.kind
    assert asyncio.run(scenario()) == "yield_to_live" and wire == []


def test_the_pool_never_asks_the_owners_op_to_yield_for_a_voice_turn_or_another_op(ledger, live):  # noqa: F811
    pool = BackgroundAgentPool(orchestrator=SimpleNamespace(), pool_size=1, queue_size=16)
    pool._running = True
    mine, sanctioned, engine = ctx("operator_chat", "mine"), ctx("roadmap", "sanctioned", {OPERATOR_ORIGIN_KEY: True}), \
        ctx("backlog", "engine")
    for c in (mine, sanctioned, engine):
        pool._ops[c.op_id] = BackgroundOp(op_id=c.op_id, goal="g", context=c, status="running")
    live.why = "hearing the user"
    assert pool._preempt_for_live() == ["engine"]                    # a voice turn: only the engine's
    pre.reset_preemptions()
    assert pool._yield_lane_for("bgop-next") == "engine"             # another op's arrival: only the engine's
    pool._ops.pop("engine")
    assert pool._yield_lane_for("bgop-later") is None                # nothing left that may be asked
    assert not pre.is_preemption_requested("mine") and not pre.is_preemption_requested("sanctioned")


def test_a_yield_is_not_recorded_for_an_op_that_stands_shielded(ledger):  # noqa: F811
    pool = BackgroundAgentPool(orchestrator=SimpleNamespace(), pool_size=1, queue_size=16)
    pool._running = True
    for op_id in ("engine", "other"):
        c = ctx("backlog", op_id)
        pool._ops[op_id] = BackgroundOp(op_id=op_id, goal="g", context=c, status="running", started_at=1.0)
    with pre.shielded("engine"), pre.shielded("other"):
        assert pool._yield_lane_for("bgop-next") is None and pool._yield_for == {}


# ============================================================ S2: no task dies unretrieved
def narrate(monkeypatch, failure):
    """Run the transport's narration with a prompter that fails; returns what
    the loop's exception handler was told."""
    from backend.core.ouroboros.governance import claude_style_transport as transport
    from backend.core.ouroboros.governance import intent_prompter

    async def failing(req, **_kw):
        raise failure
    monkeypatch.setattr(intent_prompter, "request_intent_and_emit", failing)
    monkeypatch.setattr(intent_prompter, "is_master_flag_enabled", lambda: True)
    told = []

    async def scenario():
        asyncio.get_running_loop().set_exception_handler(lambda _loop, context: told.append(context))
        me = SimpleNamespace(_focus=SimpleNamespace(in_focus=lambda _op: True), _narration_tasks=set())
        state = SimpleNamespace(op_id="mine", goal="add a docstring", summary="", risk_tier="SAFE_AUTO",
                                target_files=[])
        transport.ClaudeStyleTransport._narrate_intent(me, state)
        started = len(me._narration_tasks)
        assert await until(lambda: not me._narration_tasks)
        del me
        for _ in range(3):
            gc.collect()
            await asyncio.sleep(0)
        return started
    started = asyncio.run(scenario())
    gc.collect()
    return started, told


@pytest.mark.parametrize("failure", [pre.OperationPreemptedError("mine"), RuntimeError("the provider failed")])
def test_a_narration_that_fails_never_leaks_an_unretrieved_exception(monkeypatch, failure):
    started, told = narrate(monkeypatch, failure)
    assert started == 1                                              # the narration was started
    assert told == []                                                # and its failure was retrieved


# ============================================================ S4: ONE lane count
def lanes_with(monkeypatch, *, allowed=("doubleword", "claude"), memory=None, policy=POLICY):
    from backend.core import paid_lanes
    monkeypatch.setattr(of, "policy", lambda: dict(policy) if policy is not None else None)
    monkeypatch.setattr(paid_lanes, "paid_lane_allowed", lambda name: name in allowed)
    monkeypatch.setattr(bg, "lane_capacity", lambda: memory)


def test_with_no_serving_mesh_the_lanes_are_the_least_of_policy_providers_and_memory(monkeypatch):
    lanes_with(monkeypatch)
    assert of.autonomous_lanes([], 9) == of.LanePlan(3, False, "the policy's ceiling")      # 3 < 2+2, memory silent
    lanes_with(monkeypatch, allowed=("claude",))
    assert of.autonomous_lanes([], 9) == of.LanePlan(2, False, "what the allowed providers take at once")
    lanes_with(monkeypatch, memory=1)
    assert of.autonomous_lanes([], 9) == of.LanePlan(1, False, "the memory granted")
    lanes_with(monkeypatch, memory=7)
    assert of.autonomous_lanes([], 9).lanes == 3                                          # memory allows more: policy holds
    lanes_with(monkeypatch, policy={**POLICY, "max_autonomous": 8})
    assert of.autonomous_lanes([], 9) == of.LanePlan(4, False, "what the allowed providers take at once")


def test_the_lanes_are_never_below_one(monkeypatch):
    lanes_with(monkeypatch, allowed=())
    assert of.autonomous_lanes([], 9).lanes == 1
    lanes_with(monkeypatch, memory=0)
    assert of.autonomous_lanes([], 0).lanes == 1


def test_the_configured_size_decides_nothing_while_the_policy_holds(monkeypatch):
    lanes_with(monkeypatch)
    assert of.autonomous_lanes([], 1).lanes == 3 and of.autonomous_lanes(["", "  "], 64).lanes == 3


def test_a_policy_that_does_not_hold_keeps_the_configured_size(monkeypatch):
    lanes_with(monkeypatch, policy=None)
    assert of.autonomous_lanes([], 5) == of.LanePlan(5, False, "the configured size")
    assert of.autonomous_lanes([], 0).lanes == 1 and of.express_slots() == 0


def test_a_serving_mesh_decides_by_its_own_slots_and_is_locked(monkeypatch):
    lanes_with(monkeypatch, memory=1)
    engine_slots.reset_for_tests()
    try:
        engine_slots.record("http://node-a:8000", 4)
        plan = of.autonomous_lanes(["http://node-a:8000", "http://node-b:8000"], 1)
        assert (plan.lanes, plan.locked) == (5, True)               # 4 reported + 1 unreported: not memory's 1
    finally:
        engine_slots.reset_for_tests()


def test_a_bound_that_cannot_be_asked_is_left_out(monkeypatch):
    from backend.core import paid_lanes

    def broken(_name):
        raise RuntimeError("no verdict")
    lanes_with(monkeypatch)
    monkeypatch.setattr(paid_lanes, "paid_lane_allowed", broken)
    assert of.autonomous_lanes([], 9) == of.LanePlan(3, False, "the policy's ceiling")


class Pool:
    def __init__(self):
        self.calls = []

    def set_target_pool_size(self, n, *, source, lock):
        self.calls.append((n, source, lock))
        return True


def test_a_local_lane_that_serves_no_model_is_not_a_node(monkeypatch):
    """The live lock: the local lane was switched on with every model removed,
    counted as one serving node, and locked the pool to a single lane."""
    endpoint = "http://127.0.0.1:11434"
    lanes_with(monkeypatch)
    engine_slots.reset_for_tests()
    monkeypatch.setattr(gls_module, "_local_primary_endpoint", lambda: endpoint)
    monkeypatch.delenv("JARVIS_LOCAL_MODEL_NAME", raising=False)
    from backend.core.ouroboros.governance import candidate_generator
    monkeypatch.setattr(candidate_generator, "active_model_tag", lambda: "")
    pool = Pool()
    try:
        assert gls_module._local_lane_serves(endpoint) is False
        gls_module._fleet_lane_sync(pool, 1, {})
        assert pool.calls[-1] == (3, "fleet_topology", False)       # the policy's lanes, unlocked: not one, locked
        monkeypatch.setenv("JARVIS_LOCAL_MODEL_NAME", "a-served-model")
        assert gls_module._local_lane_serves(endpoint) is True
        gls_module._fleet_lane_sync(pool, 1, {})
        assert pool.calls[-1] == (1, "fleet_topology", True)        # it serves: its slots decide, locked
        monkeypatch.delenv("JARVIS_LOCAL_MODEL_NAME")
        engine_slots.record(endpoint, 2)
        assert gls_module._local_lane_serves(endpoint) is True      # the engine's own report is evidence too
        gls_module._fleet_lane_sync(pool, 1, {})
        assert pool.calls[-1] == (2, "fleet_topology", True)
    finally:
        engine_slots.reset_for_tests()


def test_memorys_figure_is_the_burst_gates_own(monkeypatch, tmp_path):
    found = {"max_concurrent_heavy_ops": 2, "per_op_burst_mb": 400.0}
    monkeypatch.setattr(bg, "policy", lambda: dict(found))
    monkeypatch.setattr(ows, "state_path", lambda: tmp_path / "ov" / "work.json")
    monkeypatch.setattr(ows, "_INSTALLED", SimpleNamespace(request_epoch=5))
    bg.reset_for_tests()
    try:
        assert bg.lane_capacity() is None                           # no gate here: memory says nothing
        gate = bg.BurstGate(owner_pid=os.getpid())
        monkeypatch.setattr(bg, "_GATE", gate)
        assert bg.lane_capacity() is None                           # no grant standing
        ows.write_grant("granted", epoch=5, granted_mb=500.0)
        assert bg.lane_capacity() == 1 == gate._room(found).capacity    # 500 // 400
        ows.write_grant("granted", epoch=5, granted_mb=4000.0)
        assert bg.lane_capacity() == 2                              # held to max_concurrent_heavy_ops
        ows.write_grant("refused", epoch=5, reason="low headroom")
        assert bg.lane_capacity() is None
        monkeypatch.setattr(bg, "policy", lambda: None)
        assert bg.lane_capacity() is None
    finally:
        bg.reset_for_tests()


# ============================================================ S4: the Owner Express lane
class Gated:
    """Runs each op until its gate opens."""

    def __init__(self):
        self.started, self.gates = [], {}

    async def run(self, context):
        self.started.append(context.op_id)
        await self.gates.setdefault(context.op_id, asyncio.Event()).wait()
        return context

    def finish(self, op_id):
        self.gates.setdefault(op_id, asyncio.Event()).set()


def express(monkeypatch, slots):
    monkeypatch.setattr(of, "policy", lambda: {**POLICY, "owner_express_slots": slots})


def test_the_owners_goal_starts_at_once_while_the_only_lane_is_busy(ledger, monkeypatch):  # noqa: F811
    express(monkeypatch, 1)

    async def scenario():
        orch = Gated()
        pool = BackgroundAgentPool(orchestrator=orch, pool_size=1, queue_size=16)
        await pool.start()
        try:
            await pool.submit(ctx("backlog", "engine"))
            assert await until(lambda: orch.started == ["engine"])
            await pool.submit(ctx("backlog", "engine-2"))
            await pool.submit(ctx("operator_chat", "mine"))
            assert not pre.is_preemption_requested("engine")           # an express lane is free: nobody is asked
            assert await until(lambda: "mine" in orch.started, tries=60)   # at once: the engine's op still runs
            assert status_of(pool, "engine") == "running" and status_of(pool, "engine-2") == "queued"
            assert not pre.is_preemption_requested("engine")           # nobody had to make room
            health = pool.health()
            orch.finish("mine")
            assert await until(lambda: status_of(pool, "mine") == "completed")
            await asyncio.sleep(0.05)
            assert orch.started == ["engine", "mine"]                  # the express lane took nothing else
            return health
        finally:
            for op_id in ("engine", "engine-2"):
                orch.finish(op_id)
            await pool.stop()
    health = asyncio.run(scenario())
    assert health["owner_express_lanes"] == 1 and health["lanes"] == 1 and health["active_workers"] == 2


def test_an_express_lane_never_runs_work_nobody_asked_for(ledger, monkeypatch):  # noqa: F811
    express(monkeypatch, 1)

    async def scenario():
        orch = Gated()
        pool = BackgroundAgentPool(orchestrator=orch, pool_size=1, queue_size=16)
        await pool.start()
        try:
            await pool.submit(ctx("backlog", "engine"))
            await pool.submit(ctx("roadmap", "engine-2"))
            assert await until(lambda: orch.started == ["engine"])
            puts, real_put = [], pool._queue.put_nowait
            pool._queue.put_nowait = lambda item: (puts.append(item), real_put(item))[1]
            pool._owner_arrived.set()                                 # woken for nothing: it must take nothing
            await asyncio.sleep(0.05)
            assert puts == []                                         # nor take-and-return: the queue is not churned
            # The race: a lane took the owner's op an instant before the express
            # lane reached the queue, so what it finds there is somebody else's.
            real, pool._owner_waits = pool._owner_waits, lambda: True
            pool._owner_arrived.set()
            await asyncio.sleep(0.05)
            pool._owner_waits = real
            await asyncio.sleep(0.02)
            return list(orch.started), status_of(pool, "engine-2")
        finally:
            for op_id in ("engine", "engine-2"):
                orch.finish(op_id)
            await pool.stop()
    assert asyncio.run(scenario()) == (["engine"], "queued")


def test_with_no_express_lane_declared_the_goal_asks_for_a_lane_instead(ledger, monkeypatch):  # noqa: F811
    express(monkeypatch, 0)

    async def scenario():
        orch = Gated()
        pool = BackgroundAgentPool(orchestrator=orch, pool_size=1, queue_size=16)
        await pool.start()
        try:
            await pool.submit(ctx("backlog", "engine"))
            assert await until(lambda: orch.started == ["engine"])
            await pool.submit(ctx("operator_chat", "mine"))
            await asyncio.sleep(0.1)
            return list(orch.started), pre.is_preemption_requested("engine"), pool.health()["owner_express_lanes"]
        finally:
            for op_id in ("engine", "mine"):
                orch.finish(op_id)
            await pool.stop()
    assert asyncio.run(scenario()) == (["engine"], True, 0)          # the old way: it waits for a boundary


def test_two_goals_take_the_express_lane_in_turn(ledger, monkeypatch):  # noqa: F811
    express(monkeypatch, 1)

    async def scenario():
        orch = Gated()
        pool = BackgroundAgentPool(orchestrator=orch, pool_size=1, queue_size=16)
        await pool.start()
        try:
            await pool.submit(ctx("backlog", "engine"))
            assert await until(lambda: orch.started == ["engine"])
            await pool.submit(ctx("operator_chat", "mine-1"))
            await pool.submit(ctx("voice_human", "mine-2"))
            assert await until(lambda: "mine-1" in orch.started)
            await asyncio.sleep(0.05)
            first = list(orch.started)
            orch.finish("mine-1")
            assert await until(lambda: "mine-2" in orch.started)
            orch.finish("mine-2")
            assert await until(lambda: status_of(pool, "mine-2") == "completed")
            return first, status_of(pool, "engine")
        finally:
            orch.finish("engine")
            await pool.stop()
    assert asyncio.run(scenario()) == (["engine", "mine-1"], "running")


def test_an_express_lane_follows_the_policy_and_is_replaced_if_it_dies(ledger, monkeypatch):  # noqa: F811
    express(monkeypatch, 1)

    async def scenario():
        orch = Gated()
        pool = BackgroundAgentPool(orchestrator=orch, pool_size=1, queue_size=16)
        await pool.start()
        try:
            first = pool._express_workers[0]
            first.cancel()
            await asyncio.gather(first, return_exceptions=True)
            assert pool.health()["owner_express_lanes"] == 0
            pool._reconcile_workers()                                 # the pool's own repair: a live lane again
            replaced = pool.health()["owner_express_lanes"]
            express(monkeypatch, 0)                                   # the policy no longer declares it
            pool._owner_arrived.set()
            assert await until(lambda: pool.health()["owner_express_lanes"] == 0, tries=60)
            await pool.submit(ctx("backlog", "engine"))
            assert await until(lambda: orch.started == ["engine"])
            await pool.submit(ctx("operator_chat", "mine"))
            await asyncio.sleep(0.05)
            return replaced, list(orch.started), pre.is_preemption_requested("engine")
        finally:
            for op_id in ("engine", "mine"):
                orch.finish(op_id)
            await pool.stop()
    assert asyncio.run(scenario()) == (1, ["engine"], True)          # no lane kept: the goal asks for one


def test_the_express_lanes_end_with_the_pool(ledger, monkeypatch):  # noqa: F811
    express(monkeypatch, 2)

    async def scenario():
        pool = BackgroundAgentPool(orchestrator=Gated(), pool_size=1, queue_size=16)
        await pool.start()
        lanes = list(pool._express_workers)
        await asyncio.sleep(0.01)
        await pool.stop()
        return len(lanes), all(lane.done() for lane in lanes), pool._express_workers
    assert asyncio.run(scenario()) == (2, True, [])


# ============================================================ S4: memory that carries one at a time
class Calling:
    """Runs each op inside one paid call that waits until its gate opens --
    stopped the way the paid seam stops one (``live_preemption``)."""

    def __init__(self):
        self.started, self.gates = [], {}

    async def run(self, context):
        self.started.append(context.op_id)
        gate = self.gates.setdefault(context.op_id, asyncio.Event())
        with lp.inflight() as entry:
            try:
                await gate.wait()
            except asyncio.CancelledError as exc:
                raise lp.yielded(entry, exc) or exc
        return context

    def finish(self, op_id):
        self.gates.setdefault(op_id, asyncio.Event()).set()


@pytest.mark.parametrize("room, owners, squeezed", [(None, 1, False), (1, 1, True), (2, 1, False), (2, 2, True),
                                                    (1, 0, False), (1, 3, True)])
def test_memory_is_squeezed_when_it_carries_nothing_beside_the_owners_work(monkeypatch, room, owners, squeezed):
    monkeypatch.setattr(bg, "lane_capacity", lambda: room)
    assert of.memory_squeezed(owners) is squeezed


def test_when_memory_carries_one_the_background_op_makes_room_at_once_and_resumes_after(ledger, monkeypatch):  # noqa: F811
    """The express lane starts the goal; its heavy phases would still wait at
    the burst gate for the whole background operation. So that operation
    stops what it is spending on now, yields, and does not start again until
    the goal is done."""
    express(monkeypatch, 1)
    monkeypatch.setattr(bg, "lane_capacity", lambda: 1)

    async def scenario():
        orch = Calling()
        pool = BackgroundAgentPool(orchestrator=orch, pool_size=1, queue_size=16)
        await pool.start()
        try:
            await pool.submit(ctx("backlog", "engine"))
            assert await until(lambda: lp.in_flight("engine") == 1)
            await pool.submit(ctx("operator_chat", "mine"))
            assert await until(lambda: "mine" in orch.started, tries=60)
            assert await until(lambda: pool._live_yields.get("engine") == 1, tries=60)   # stopped mid-call, resumable
            await asyncio.sleep(0.1)
            while_mine = list(orch.started)                           # it waits while the goal runs
            orch.finish("mine")
            assert await until(lambda: orch.started.count("engine") == 2, tries=800)    # then resumes, same op
            orch.finish("engine")
            assert await until(lambda: status_of_last(pool, "engine") == "completed")
            return while_mine, status_of_last(pool, "mine")
        finally:
            for op_id in ("engine", "mine"):
                orch.finish(op_id)
            await pool.stop()
    assert asyncio.run(scenario()) == (["engine", "mine"], "completed")


@pytest.mark.parametrize("room", [None, 2])
def test_when_memory_carries_both_or_says_nothing_the_background_op_is_left_alone(ledger, monkeypatch, room):  # noqa: F811
    express(monkeypatch, 1)
    monkeypatch.setattr(bg, "lane_capacity", lambda: room)

    async def scenario():
        orch = Calling()
        pool = BackgroundAgentPool(orchestrator=orch, pool_size=1, queue_size=16)
        await pool.start()
        try:
            await pool.submit(ctx("backlog", "engine"))
            assert await until(lambda: lp.in_flight("engine") == 1)
            await pool.submit(ctx("operator_chat", "mine"))
            assert await until(lambda: "mine" in orch.started, tries=60)
            await asyncio.sleep(0.05)
            return (list(orch.started), lp.in_flight("engine"), pre.is_preemption_requested("engine"),
                    dict(pool._live_yields), pool._make_room_for_owner())
        finally:
            for op_id in ("engine", "mine"):
                orch.finish(op_id)
            await pool.stop()
    assert asyncio.run(scenario()) == (["engine", "mine"], 1, False, {}, [])


def test_an_op_that_has_yielded_its_share_is_let_finish_and_the_owners_own_is_never_asked(ledger, monkeypatch):  # noqa: F811
    monkeypatch.setattr(bg, "lane_capacity", lambda: 1)
    pool = BackgroundAgentPool(orchestrator=SimpleNamespace(), pool_size=1, queue_size=16)
    pool._running = True
    ceiling = spend_pools.pool_of(mc.JOB_PREFIX).live_preemptions_max
    assert ceiling > 0
    for op_id, source in (("engine", "backlog"), ("spent", "roadmap"), ("mine", "operator_chat")):
        c = ctx(source, op_id)
        pool._ops[op_id] = BackgroundOp(op_id=op_id, goal="g", context=c, status="running")
    pool._live_yields["spent"] = ceiling
    with pre.shielded("mine"):                                        # as the pool runs it
        assert pool._make_room_for_owner() == ["engine"]
        assert pool._make_room_for_owner() == []                      # asked already
    assert pre.is_preemption_requested("engine") and not pre.is_preemption_requested("spent")
    assert not pre.is_preemption_requested("mine")
    pool._ops.pop("mine")                                             # the goal is done: nobody is squeezed
    pool._live_asked.clear()
    pre.reset_preemptions()
    assert pool._make_room_for_owner() == [] and not pre.is_preemption_requested("engine")


# ============================================================ S5: declared dormant
def test_dormant_is_every_switch_refused_and_unset_declares_nothing(monkeypatch):
    assert not of.dormant()                                           # nobody set anything: a bare engine run
    dormant(monkeypatch)
    assert of.dormant() and not ov_cli.sentinel_is_armed()
    monkeypatch.delenv(ov_cli._SENTINEL_FLAGS[0])
    assert not of.dormant()                                           # one switch unset: not declared
    armed(monkeypatch)
    assert not of.dormant() and ov_cli.sentinel_is_armed()
    env = {}
    ov_cli.disarm_sentinel(env)
    assert of.dormant(env) and not of.dormant({})                     # what the kernel's posture writes


@pytest.mark.parametrize("source", AUTONOMOUS)
def test_while_dormant_work_nobody_asked_for_is_held(monkeypatch, source):
    dormant(monkeypatch)
    assert of.hold_if_dormant(source, {}, key=f"k-{source}", what="tidy a module") is True
    assert of.held() == {"held": 1, "not_kept": 0, "by_source": {source: 1}, "oldest_s": of.held()["oldest_s"]}


@pytest.mark.parametrize("source", OWNER)
def test_while_dormant_the_owners_work_goes_on(monkeypatch, source):
    dormant(monkeypatch)
    assert of.hold_if_dormant(source, {}, key="k") is False and of.held() == {}


def test_while_dormant_a_sanctioned_goal_goes_on(monkeypatch):
    dormant(monkeypatch)
    assert of.hold_if_dormant("roadmap", {OPERATOR_ORIGIN_KEY: True}, key="k") is False
    assert of.hold_if_dormant("roadmap", {}, key="k", owner=True) is False        # the caller's own reading
    assert of.hold_if_dormant("operator_chat", {}, key="k", owner=False) is True


@pytest.mark.parametrize("source", AUTONOMOUS + OWNER)
def test_nothing_is_held_when_not_dormant(monkeypatch, source):
    assert of.hold_if_dormant(source, {}, key="k") is False
    armed(monkeypatch)
    assert of.hold_if_dormant(source, {}, key="k") is False and of.held() == {}


def test_the_policy_can_let_dormant_work_run(monkeypatch):
    dormant(monkeypatch)
    monkeypatch.setattr(of, "policy", lambda: {**POLICY, "dormancy_hold": False})
    assert of.hold_if_dormant("backlog", {}, key="k") is False and of.held() == {}


def test_a_policy_that_does_not_hold_still_holds_dormant_work_counted_only(monkeypatch):
    dormant(monkeypatch)
    monkeypatch.setattr(of, "policy", lambda: None)
    assert of.hold_if_dormant("backlog", {}, key="k") is True
    assert of.held()["held"] == 1 and of.held()["not_kept"] == 1


def test_held_work_is_held_once_per_key_and_kept_to_the_policys_bound(monkeypatch, caplog):
    dormant(monkeypatch)
    monkeypatch.setattr(of, "policy", lambda: dict(POLICY))            # held_max: 4
    with caplog.at_level("INFO", logger="Ouroboros.OwnerFirst"):
        for n in range(6):
            assert of.hold_if_dormant("backlog", {}, key=f"k{n}")
        assert of.hold_if_dormant("roadmap", {}, key="k0")             # the same finding again
        assert of.hold_if_dormant("roadmap", {}, key="k0")
    said = [r.getMessage() for r in caplog.records if "held, not run" in r.getMessage()]
    assert len(said) == 6 and "source=backlog" in said[0]              # said when held, not at every repeat
    found = of.held()
    assert found["held"] == 6 and found["not_kept"] == 2 and found["by_source"] == {"backlog": 4}


def test_held_work_is_handed_back_oldest_first_when_the_dormancy_ends(monkeypatch):
    back = []

    def handing(name, fail=False):
        async def release():
            back.append(name)
            if fail:
                raise RuntimeError("could not be handed back")
        return release

    async def scenario():
        dormant(monkeypatch)
        of.hold_if_dormant("backlog", {}, key="a", release=handing("a"))
        of.hold_if_dormant("roadmap", {}, key="b", release=handing("b", fail=True))
        of.hold_if_dormant("security_advisory", {}, key="c", release=handing("c"))
        of.hold_if_dormant("todo_scanner", {}, key="d")               # nothing to hand back with
        still = await of.release_held()
        armed(monkeypatch)
        return still, list(back), await of.release_held(), list(back), await of.release_held()
    still, before, handed, after, again = asyncio.run(scenario())
    assert (still, before) == (0, [])                                 # while dormant: kept
    assert handed == 4 and after == ["a", "b", "c"]                   # one that fails does not strand the rest
    assert again == 0 and of.held() == {}


# ============================================================ S5: ONE seam, at the intake router
async def router_at(tmp_path, monkeypatch):
    # Intake's priority bias builds a semantic index from `git log` in a worker
    # thread: not this test's subject, and a child that outlives the test.
    monkeypatch.setenv("JARVIS_SEMANTIC_INFERENCE_ENABLED", "false")
    gls = MagicMock()
    gls.submit = AsyncMock()
    router = UnifiedIntakeRouter(gls=gls, config=IntakeRouterConfig(project_root=tmp_path))
    entered = []

    async def hook(env):
        entered.append(env.source)
    router._on_ingest_hook = hook
    return router, entered            # never started: nothing admitted here is dispatched or run


@pytest.mark.asyncio
async def test_a_dormant_router_holds_every_autonomous_source_and_admits_the_owner(tmp_path, monkeypatch):
    router, entered = await router_at(tmp_path, monkeypatch)
    try:
        dormant(monkeypatch)
        answers = {source: await router.ingest(envelope(source, f"work from {source}")) for source in AUTONOMOUS}
        assert set(answers.values()) == {of.HELD_STATUS}
        assert entered == [] and router.intake_queue_depth() == 0     # nothing queued, claimed or leased
        assert router._wal.pending_entries() == []
        assert await router.ingest(envelope("operator_chat", "add a docstring")) == "enqueued"
        assert await router.ingest(envelope("roadmap", "the goal I sanctioned",
                                            {OPERATOR_ORIGIN_KEY: True, "signature": "sanctioned"})) == "enqueued"
        assert entered == ["operator_chat", "roadmap"]
        found = of.held()
        assert found["held"] == len(AUTONOMOUS) and found["by_source"] == {source: 1 for source in AUTONOMOUS}
    finally:
        await router.stop()


@pytest.mark.asyncio
async def test_waking_hands_the_held_work_back_through_the_router(tmp_path, monkeypatch):
    router, entered = await router_at(tmp_path, monkeypatch)
    try:
        dormant(monkeypatch)
        for source in ("roadmap", "backlog", "security_advisory"):
            assert await router.ingest(envelope(source, f"work from {source}")) == of.HELD_STATUS
        assert await router.ingest(envelope("backlog", "work from backlog")) == of.HELD_STATUS   # the same, again
        assert of.held()["held"] == 3 and entered == []
        armed(monkeypatch)
        assert await router.ingest(envelope("todo_scanner", "a new finding")) == "enqueued"
        assert entered == ["roadmap", "backlog", "security_advisory", "todo_scanner"]     # held first, in order
        assert of.held() == {}
    finally:
        await router.stop()


@pytest.mark.asyncio
async def test_an_awake_router_holds_nothing(tmp_path, monkeypatch):
    router, entered = await router_at(tmp_path, monkeypatch)
    try:
        assert await router.ingest(envelope("backlog", "unset switches")) == "enqueued"
        armed(monkeypatch)
        assert await router.ingest(envelope("roadmap", "armed")) == "enqueued"
        assert entered == ["backlog", "roadmap"] and of.held() == {}
    finally:
        await router.stop()


@pytest.mark.asyncio
async def test_a_replayed_lease_held_while_dormant_stays_pending(tmp_path, monkeypatch):
    router, entered = await router_at(tmp_path, monkeypatch)
    try:
        marked = []
        monkeypatch.setattr(router._wal, "update_status", lambda lease, status: marked.append((lease, status)))
        dormant(monkeypatch)
        replayed = envelope("backlog", "from the last run")
        assert await router._readmit(replayed, "lease-1") == of.HELD_STATUS
        assert marked == [] and entered == []                         # not acked: it replays when armed
        armed(monkeypatch)
        assert await of.release_held() == 1
        assert entered == ["backlog"] and marked == []                # handed back with its lease, admitted
        assert router._wal.pending_entries() == []                    # under that lease: no second row written
    finally:
        await router.stop()


# ============================================================ S5: held work is shown
def test_the_cockpit_says_how_much_is_held(monkeypatch):
    from backend.core.ouroboros.battle_test import cockpit_truth
    from backend.core.ouroboros.ui import truth_header
    assert cockpit_truth._held_while_dormant() == {}
    assert truth_header._mode({"sentinel_armed": False}) == "sentinel dormant"
    dormant(monkeypatch)
    of.hold_if_dormant("backlog", {}, key="a")
    of.hold_if_dormant("roadmap", {}, key="b")
    found = cockpit_truth._held_while_dormant()
    assert found["held"] == 2 and found["by_source"] == {"backlog": 1, "roadmap": 1}
    assert truth_header._mode({"sentinel_armed": False, "held_while_dormant": found}) == "sentinel dormant (2 held)"
    assert truth_header._mode({"mode": "observe", "sentinel_armed": False, "held_while_dormant": found}) \
        == "OBSERVE / sentinel dormant (2 held)"
    assert truth_header._mode({"sentinel_armed": True, "held_while_dormant": found}) == "ARMED"

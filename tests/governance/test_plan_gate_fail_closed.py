"""Item 6e -- the plan gate fails closed.

Adversarial spine for ``governance/plan_gate.py`` and its seams: only a
person's approval reaches GENERATE; every other ending (rejection, expiry,
nobody attached, cancel, a fault, a status nobody anticipated) ends the
operation with its own reason. The wait is held for a person (no memory
kept), spends attended time, ends at once on /cancel, and leaves no plan
pending behind it on any path.
"""
from __future__ import annotations

import ast
import asyncio
import inspect
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from backend.core.ouroboros.governance import attention_ledger as al
from backend.core.ouroboros.governance import op_context
from backend.core.ouroboros.governance import plan_approval as pa
from backend.core.ouroboros.governance import plan_gate as pg
from backend.core.ouroboros.governance.plan_gate import Decision, Settings, Verdict


@pytest.fixture(autouse=True)
def a_person_lands_it(monkeypatch):
    """The plans here are of work that waits for a person (what lands by itself: test_boot_repair)."""
    monkeypatch.setattr(pg, "_lands_by_itself", lambda _ctx: False)

ROOT = Path(__file__).resolve().parents[2]
GOV = ROOT / "backend/core/ouroboros/governance"


def _settings(**kw: Any) -> Settings:
    base: Dict[str, Any] = dict(enabled=True, routes=frozenset({"complex"}),
                complexities=frozenset({"complex", "heavy_code", "architectural"}),
                decision_s=5.0, absent_s=5.0, max_wall_mult=4.0)
    base.update(kw)
    return Settings(**base)


@dataclass
class _Plan:
    skipped: bool = False
    complexity: str = "moderate"
    approach: str = "split the module"
    ordered_changes: list = field(default_factory=lambda: [{"file": "a.py"}])
    risk_factors: list = field(default_factory=list)
    test_strategy: str = "unit"
    explode: bool = False

    def to_prompt_section(self) -> str:
        if self.explode:
            raise RuntimeError("render broke")
        return "## Plan\n- split"


@dataclass
class _Ctx:
    op_id: str = "op-0000-test-gate"
    description: str = "refactor the gate"
    target_files: tuple = ("backend/x/a.py",)
    provider_route: str = "standard"
    task_complexity: str = "moderate"
    phase: Any = None
    terminal_reason_code: str = ""

    def advance(self, phase: Any, terminal_reason_code: str = "") -> "_Ctx":
        return _Ctx(self.op_id, self.description, self.target_files, self.provider_route,
                    self.task_complexity, phase, terminal_reason_code)


@pytest.fixture
def controller(monkeypatch):
    c = pa.PlanApprovalController(max_pending=4, default_timeout_s=60.0)
    monkeypatch.setattr(pa, "get_default_controller", lambda: c)
    return c


@pytest.fixture
def ledger(monkeypatch):
    al.reset_attention_ledger_for_tests()
    led = al.get_attention_ledger()
    yield led
    al.reset_attention_ledger_for_tests()


@pytest.fixture
def holds():
    seen: List[tuple] = []
    cb = lambda op_id, held: seen.append((op_id, held))  # noqa: E731
    op_context.register_hold_observer(cb)
    yield seen
    op_context.unregister_hold_observer(cb)


async def _soon(fn, delay: float = 0.05) -> None:
    await asyncio.sleep(delay)
    fn()


# -- the verdict is closed ------------------------------------------------------------------------------


def test_only_an_approval_proceeds():
    assert [v for v in Verdict if Decision(v).proceeds] == [Verdict.APPROVED]


@pytest.mark.parametrize("state,verdict", [
    (pa.STATE_APPROVED, Verdict.APPROVED), (pa.STATE_REJECTED, Verdict.REJECTED),
    (pa.STATE_EXPIRED, Verdict.DEFERRED), (pa.STATE_CANCELLED, Verdict.CANCELLED),
    (pa.STATE_PENDING, Verdict.UNAVAILABLE), ("approved ", Verdict.UNAVAILABLE),
    ("APPROVED", Verdict.UNAVAILABLE), ("", Verdict.UNAVAILABLE), (None, Verdict.UNAVAILABLE),
])
def test_an_outcome_maps_to_a_closed_verdict(state, verdict):
    out = pa.PlanApprovalOutcome(approved=True, state=state, reason="r", reviewer="me", elapsed_s=0)
    got = pg._of_outcome(out)
    assert got.verdict is verdict
    assert got.proceeds is (verdict is Verdict.APPROVED)       # approved=True alone never proceeds


@pytest.mark.parametrize("reason,provenance", [("too wide", "stated"), (pa.NO_REASON, "unstated"),
                                                ("", "unstated")])
def test_only_a_reason_a_person_gave_is_stated(reason, provenance):
    out = pa.PlanApprovalOutcome(approved=False, state=pa.STATE_REJECTED, reason=reason, reviewer="d", elapsed_s=0)
    assert pg._of_outcome(out).provenance == provenance


async def test_a_rejection_without_a_reason_is_never_kept_as_a_preference(controller, ledger, monkeypatch):
    from backend.core.ouroboros.governance import user_preference_memory as upm
    kept: List[dict] = []

    class _Store:
        def record_approval_rejection(self, **kw):
            kept.append(kw)
    monkeypatch.setattr(upm, "get_default_store", lambda *a, **k: _Store())
    ctx = _Ctx()
    asyncio.ensure_future(_soon(lambda: controller.reject(ctx.op_id, reviewer="d")))      # no reason given
    d = await pg.ask(ctx, _Plan(), _settings(), lambda: False)
    await pg.conclude(_Orch(), ctx, d, _Plan())
    assert d.verdict is Verdict.REJECTED and all(k["provenance"] != "stated" for k in kept)


def test_a_rejection_keeps_its_reason_and_nothing_else_does():
    rej = pa.PlanApprovalOutcome(approved=False, state=pa.STATE_REJECTED, reason="wrong", reviewer="d",
                                 elapsed_s=0)
    exp = pa.PlanApprovalOutcome(approved=False, state=pa.STATE_EXPIRED, reason="late", reviewer="d",
                                 elapsed_s=0)
    assert (pg._of_outcome(rej).reason, pg._of_outcome(rej).approver) == ("wrong", "d")
    assert pg._of_outcome(exp).reason == ""


@pytest.mark.parametrize("reason,verdict", [
    (al.CANCELLED, Verdict.CANCELLED), (al.ABSENT, Verdict.DEFERRED),
    (al.UNATTENDED_CEILING, Verdict.DEFERRED), (al.ATTENDED_BUDGET, Verdict.EXPIRED),
    (al.WALL_BUDGET, Verdict.EXPIRED), ("something new", Verdict.EXPIRED),
])
def test_a_wait_that_ended_undecided_never_proceeds(reason, verdict):
    assert pg._of_wait_end(reason) is verdict


# -- the policy ------------------------------------------------------------------------------------------

_GOOD = {"gate": {"enabled": True, "routes": ["Complex"], "complexities": ["heavy_code"]},
         "decision_s": 600, "absent_s": 300, "max_wall_mult": 4}


def test_the_policy_parses_and_names_are_normalised():
    s = pg.parse(_GOOD)
    assert s.routes == {"complex"} and s.complexities == {"heavy_code"}
    assert s.wall_ceiling_s == 2400.0


@pytest.mark.parametrize("mutate", [
    lambda d: d["gate"].update(enabled="yes"), lambda d: d["gate"].update(routes="complex"),
    lambda d: d["gate"].update(routes=["", "x"]), lambda d: d["gate"].update(complexities=[3]),
    lambda d: d.update(decision_s=0), lambda d: d.update(decision_s=-1),
    lambda d: d.update(decision_s=True), lambda d: d.update(absent_s="300"),
    lambda d: d.update(max_wall_mult=0.5), lambda d: d.pop("absent_s"),
    lambda d: d["gate"].pop("enabled"), lambda d: d.pop("gate"),
])
def test_a_policy_that_does_not_hold_is_refused(mutate):
    import copy
    d = copy.deepcopy(_GOOD)
    mutate(d)
    with pytest.raises((ValueError, KeyError, AttributeError, TypeError)):
        pg.parse(d)


def test_the_shipped_policy_holds():
    s = pg.settings()
    assert s is not None and s.enabled and s.max_wall_mult >= 1


def test_no_policy_means_none_said_once(monkeypatch, caplog):
    from backend.core import policy_file
    monkeypatch.setattr(policy_file, "section", lambda name: (_ for _ in ()).throw(KeyError(name)))
    monkeypatch.setattr(pg, "_said", set())
    with caplog.at_level(logging.WARNING, logger=pg.__name__):
        assert pg.settings() is None and pg.settings() is None
    assert sum("does not hold" in r.message for r in caplog.records) == 1


def test_retired_knobs_are_said_once_and_ignored(monkeypatch, caplog):
    monkeypatch.setattr(pg, "_said", set())
    monkeypatch.setenv("JARVIS_PLAN_APPROVAL_ENABLED", "false")
    monkeypatch.setenv("JARVIS_PLAN_APPROVAL_EXPIRE_GRACE", "true")
    with caplog.at_level(logging.WARNING, logger=pg.__name__):
        first, second = pg.settings(), pg.settings()
    assert first is not None and first.enabled and second == first
    said = [r.message for r in caplog.records if "no longer read" in r.message]
    assert len(said) == 1 and "EXPIRE_GRACE" in said[0] and "ENABLED" in said[0]


# -- which plans need a person ---------------------------------------------------------------------------


def test_needs_person_selection():
    s = _settings()
    assert not pg.needs_person(_Ctx(), None, True, s)
    assert not pg.needs_person(_Ctx(), _Plan(skipped=True), True, s)
    assert pg.needs_person(_Ctx(), _Plan(), True, None)                     # a posture needs no policy
    assert not pg.needs_person(_Ctx(), _Plan(), False, None)
    assert pg.needs_person(_Ctx(provider_route="COMPLEX"), _Plan(), False, s)
    assert pg.needs_person(_Ctx(task_complexity=" Heavy_Code "), _Plan(), False, s)
    assert pg.needs_person(_Ctx(), _Plan(complexity="architectural"), False, s)
    assert not pg.needs_person(_Ctx(), _Plan(), False, s)
    assert not pg.needs_person(_Ctx(provider_route="complex"), _Plan(), False, _settings(enabled=False))


def test_plan_mode_needs_a_person(monkeypatch):
    monkeypatch.setattr(pa, "should_force_plan_review", lambda ctx=None: True)
    assert pg.needs_person(_Ctx(), _Plan(), False, None)


def test_a_payload_survives_a_plan_that_cannot_render():
    p = pg.payload(_Ctx(), _Plan(explode=True))
    assert p["markdown"] == "(no plan)" and p["approach"] == "split the module"
    assert p["target_files"] == ["backend/x/a.py"]


# -- the wait ----------------------------------------------------------------------------------------------


async def test_approval_proceeds_and_the_op_is_held_while_it_waits(controller, ledger, holds):
    ctx = _Ctx()
    asyncio.ensure_future(_soon(lambda: controller.approve(ctx.op_id, reviewer="operator")))
    d = await pg.ask(ctx, _Plan(), _settings(), lambda: False)
    assert d.proceeds and d.approver == "operator"
    assert holds == [(ctx.op_id, True), (ctx.op_id, False)]


async def test_rejection_ends_it_with_the_persons_reason(controller, ledger, holds):
    ctx = _Ctx()
    asyncio.ensure_future(_soon(lambda: controller.reject(ctx.op_id, reason="too wide", reviewer="d")))
    d = await pg.ask(ctx, _Plan(), _settings(), lambda: False)
    assert (d.verdict, d.reason, d.approver) == (Verdict.REJECTED, "too wide", "d")
    assert holds[-1] == (ctx.op_id, False)


async def test_nobody_attached_defers_and_ends_the_pending_plan(controller, ledger, holds):
    ctx = _Ctx()
    d = await pg.ask(ctx, _Plan(), _settings(decision_s=30, absent_s=0.1), lambda: False)
    assert d.verdict is Verdict.DEFERRED and not d.proceeds
    snap = controller.snapshot(ctx.op_id)
    assert snap["state"] == pa.STATE_EXPIRED and snap["reason"].startswith("deferred_approval_channel")
    assert holds[-1] == (ctx.op_id, False)


async def test_attended_and_undecided_expires(controller, ledger):
    ctx = _Ctx()
    ledger.set_count(al.SOURCE_REPL, 1)
    d = await pg.ask(ctx, _Plan(), _settings(decision_s=0.1, absent_s=30), lambda: False)
    assert d.verdict is Verdict.EXPIRED
    assert controller.snapshot(ctx.op_id)["reason"].startswith("plan_approval_expired")


async def test_the_ceiling_defers_a_plan_nobody_is_attending(controller, ledger, monkeypatch):
    """Someone attached once and left: the attended window does not run, the
    absence bound is long, and the whole-wait ceiling ends it (DEFERRED)."""
    monkeypatch.setattr(al, "read_flap_grace_s", lambda: 0.0)
    ledger.set_count(al.SOURCE_REPL, 1)
    ledger.set_count(al.SOURCE_REPL, 0)
    ctx = _Ctx()
    d = await asyncio.wait_for(
        pg.ask(ctx, _Plan(), _settings(decision_s=0.2, absent_s=30, max_wall_mult=1.5), lambda: False), 5)
    assert d.verdict is Verdict.DEFERRED and "unattended_ceiling" in d.detail


async def test_a_surface_attaching_mid_wait_keeps_the_plan_open(controller, ledger):
    ctx = _Ctx()
    asyncio.ensure_future(_soon(lambda: ledger.set_count(al.SOURCE_COCKPIT, 1), 0.03))
    asyncio.ensure_future(_soon(lambda: controller.approve(ctx.op_id, reviewer="cockpit"), 0.3))
    d = await pg.ask(ctx, _Plan(), _settings(decision_s=30, absent_s=0.15), lambda: False)
    assert d.proceeds and d.approver == "cockpit"


async def test_cancel_mid_wait_ends_it_at_once_and_is_never_a_rejection(controller, ledger, holds):
    ctx = _Ctx()
    asyncio.ensure_future(_soon(lambda: pg.note_cancel_requested(ctx.op_id)))
    d = await asyncio.wait_for(pg.ask(ctx, _Plan(), _settings(decision_s=60, absent_s=60), lambda: False), 5)
    assert d.verdict is Verdict.CANCELLED and d.reason == ""
    assert controller.snapshot(ctx.op_id)["state"] == pa.STATE_CANCELLED
    assert holds[-1] == (ctx.op_id, False)


async def test_cancel_before_asking_asks_nothing(controller, ledger, holds):
    d = await pg.ask(_Ctx(), _Plan(), _settings(), lambda: True)
    assert d.verdict is Verdict.CANCELLED
    assert controller.snapshot_all() == [] and holds == []


async def test_no_policy_is_unreadable_policy_and_asks_nothing(controller, ledger):
    d = await pg.ask(_Ctx(), _Plan(), None, lambda: False)
    assert d.verdict is Verdict.UNREADABLE_POLICY and controller.snapshot_all() == []
    assert "does not hold" in d.detail and not d.proceeds


@pytest.mark.parametrize("fault", [RuntimeError("boom"), pa.PlanApprovalCapacityError("full")])
async def test_a_controller_fault_is_unavailable(controller, ledger, monkeypatch, fault):
    def broken(*a, **k):
        raise fault
    monkeypatch.setattr(controller, "request_approval", broken)
    d = await pg.ask(_Ctx(), _Plan(), _settings(), lambda: False)
    assert d.verdict is Verdict.UNAVAILABLE and type(fault).__name__ in d.detail


async def test_an_empty_op_id_is_unavailable(controller, ledger):
    d = await pg.ask(_Ctx(op_id=""), _Plan(), _settings(), lambda: False)
    assert d.verdict is Verdict.UNAVAILABLE


async def test_the_same_plan_already_pending_is_the_same_question(controller, ledger):
    ctx, plan = _Ctx(), _Plan()
    earlier = controller.request_approval(ctx.op_id, {"markdown": "earlier"}, plan_sha256=pg.plan_sha256(plan))
    asyncio.ensure_future(_soon(lambda: controller.approve(ctx.op_id, reviewer="d")))
    d = await pg.ask(ctx, plan, _settings(), lambda: False)
    assert d.proceeds and earlier.done() and earlier.result().approved      # one question, one answer


@pytest.mark.parametrize("earlier_digest", ["", "0" * 64])
async def test_another_plan_pending_for_the_op_is_withdrawn_and_this_one_asked(controller, ledger,
                                                                               earlier_digest):
    """An approval binds to the plan asked about: one pending about another
    plan (or about no digest) is withdrawn, never answered for this one."""
    ctx, plan = _Ctx(), _Plan()
    earlier = controller.request_approval(ctx.op_id, {"markdown": "earlier"}, plan_sha256=earlier_digest)
    asyncio.ensure_future(_soon(lambda: controller.approve(ctx.op_id, reviewer="d")))
    d = await pg.ask(ctx, plan, _settings(), lambda: False)
    assert earlier.result().state == pa.STATE_CANCELLED and earlier.result().reason == "superseded by a new plan"
    assert d.proceeds and controller.snapshot(ctx.op_id)["plan_sha256"] == pg.plan_sha256(plan)


async def test_the_operation_task_ending_ends_its_plan(controller, ledger, holds):
    ctx = _Ctx()
    task = asyncio.ensure_future(pg.ask(ctx, _Plan(), _settings(decision_s=60, absent_s=60), lambda: False))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    snap = controller.snapshot(ctx.op_id)
    assert snap["state"] == pa.STATE_CANCELLED and snap["reason"] == "operation_task_ended"
    assert holds[-1] == (ctx.op_id, False)


async def test_a_persons_decision_in_the_same_instant_stands(controller, ledger, monkeypatch):
    ctx = _Ctx()

    async def ends_absent(answer, bounds, *a, **k):
        controller.approve(ctx.op_id, reviewer="d")                 # lands as the wait gives up
        await asyncio.sleep(0)
        return al.Waited(al.ABSENT, 0.0)
    monkeypatch.setattr(al, "attended_wait", ends_absent)
    d = await pg.ask(ctx, _Plan(), _settings(), lambda: False)
    assert d.proceeds


async def test_the_controllers_own_clock_in_the_same_instant_never_outranks_the_wait(
        controller, ledger, monkeypatch):
    ctx = _Ctx()

    async def budget_spent(answer, bounds, *a, **k):
        controller._resolve(ctx.op_id, state=pa.STATE_EXPIRED, reviewer="auto-timeout", reason="late")
        await asyncio.sleep(0)
        return al.Waited(al.ATTENDED_BUDGET, 3.0)
    monkeypatch.setattr(al, "attended_wait", budget_spent)
    d = await pg.ask(ctx, _Plan(), _settings(), lambda: False)
    assert d.verdict is Verdict.EXPIRED                          # the wait's own ending, not the controller's


async def test_the_plan_is_registered_with_the_ceiling_as_its_backstop(controller, ledger):
    ctx = _Ctx()
    asyncio.ensure_future(_soon(lambda: controller.approve(ctx.op_id, reviewer="d")))
    await pg.ask(ctx, _Plan(), _settings(decision_s=5, max_wall_mult=3), lambda: False)
    assert controller.snapshot(ctx.op_id)["timeout_s"] == 15.0


async def test_attended_wait_never_cancels_a_future_it_was_given(ledger):
    fut = asyncio.get_running_loop().create_future()
    waited = await al.attended_wait(fut, al.WaitBounds(budget_s=0.05), ledger=ledger)
    assert not waited.decided and not fut.cancelled() and not fut.done()
    fut.set_result(1)


async def test_attended_wait_cancels_the_task_it_made(ledger):
    started = asyncio.Event()

    async def forever():
        started.set()
        await asyncio.sleep(3600)
    before = set(asyncio.all_tasks())
    await al.attended_wait(forever(), al.WaitBounds(budget_s=0.05), ledger=ledger)
    await asyncio.sleep(0)
    assert started.is_set()
    assert not [t for t in asyncio.all_tasks() - before if not t.done()]


# -- the PLAN phase's use -----------------------------------------------------------------------------


class _Orch:
    def __init__(self, cancel: bool = False) -> None:
        self.ledger: List[tuple] = []
        self.lessons: List[tuple] = []
        self.beats: List[dict] = []
        self.cancel = cancel
        orch = self

        class _Comm:
            async def emit_heartbeat(self, **kw):
                orch.beats.append(kw)

        class _Stack:
            comm = _Comm()
        self._stack = _Stack()

    async def _record_ledger(self, ctx, state, data):
        self.ledger.append((ctx, state, data))

    def _add_session_lesson(self, kind, text, op_id=None):
        self.lessons.append((kind, text, op_id))

    def _is_cancel_requested(self, op_id):
        return self.cancel


async def test_run_goes_on_when_no_person_is_needed(controller, ledger):
    orch = _Orch()
    assert await pg.run(orch, _Ctx(), _Plan(), False) is None
    assert orch.beats == [] and controller.snapshot_all() == []


@pytest.mark.parametrize("decision,phase", [
    (Decision(Verdict.REJECTED, reason="no", approver="d"), "CANCELLED"),
    (Decision(Verdict.EXPIRED, detail="attended_budget"), "EXPIRED"),
    (Decision(Verdict.DEFERRED, detail="absent"), "CANCELLED"),
    (Decision(Verdict.CANCELLED), "CANCELLED"),
    (Decision(Verdict.UNAVAILABLE, detail="boom"), "CANCELLED"),
    (Decision(Verdict.UNREADABLE_POLICY, detail="does not hold"), "CANCELLED"),
])
async def test_run_ends_the_op_for_every_ending_but_approval(controller, ledger, monkeypatch, decision, phase):
    from backend.core.ouroboros.governance.ledger import OperationState
    from backend.core.ouroboros.governance.op_context import OperationPhase

    async def fixed(*a, **k):
        return decision
    monkeypatch.setattr(pg, "ask", fixed)
    orch = _Orch()
    out = await pg.run(orch, _Ctx(provider_route="complex"), _Plan(), False)
    assert out.phase is OperationPhase[phase] and out.terminal_reason_code == decision.verdict.value
    (_, state, data), = orch.ledger
    assert state is OperationState.FAILED and data["reason"] == decision.verdict.value
    assert orch.beats and orch.beats[0]["plan_gate_engaged"] is True
    assert bool(orch.lessons) is (decision.verdict is Verdict.REJECTED)


async def test_run_proceeds_on_approval_only(controller, ledger, monkeypatch):
    async def ok(*a, **k):
        return Decision(Verdict.APPROVED, approver="d")
    monkeypatch.setattr(pg, "ask", ok)
    orch = _Orch()
    assert await pg.run(orch, _Ctx(provider_route="complex"), _Plan(), False) is None
    assert orch.ledger == []


async def test_a_rejection_is_kept_as_a_preference(controller, ledger, monkeypatch):
    from backend.core.ouroboros.governance import user_preference_memory as upm
    kept: List[dict] = []

    class _Store:
        def record_approval_rejection(self, **kw):
            kept.append(kw)
    monkeypatch.setattr(upm, "get_default_store", lambda *a, **k: _Store())
    await pg.conclude(_Orch(), _Ctx(), Decision(Verdict.REJECTED, reason="wrong", approver="d"), _Plan())
    assert kept and kept[0]["reason"] == "wrong" and kept[0]["description"].startswith("[PLAN]")


async def test_run_asks_cancel_of_the_orchestrator(controller, ledger):
    out = await pg.run(_Orch(cancel=True), _Ctx(provider_route="complex"), _Plan(), False)
    assert out.terminal_reason_code == Verdict.CANCELLED.value and controller.snapshot_all() == []


@pytest.mark.parametrize("owner,said", [(True, True), (False, False)])
def test_a_persons_deferred_goal_is_said(monkeypatch, owner, said):
    from backend.core.ouroboros.governance import burst_gate, owner_first
    lines: List[str] = []
    monkeypatch.setattr(owner_first, "ctx_is_owner_direct", lambda ctx: owner)
    monkeypatch.setattr(burst_gate, "notice", lambda text, who="": lines.append(text))
    pg.say_deferred(_Ctx(), Decision(Verdict.DEFERRED, detail="absent"))
    pg.say_deferred(_Ctx(), Decision(Verdict.EXPIRED))
    assert len(lines) == (1 if said else 0) and all("Nothing was changed" in x for x in lines)


# -- cancel fan-out ------------------------------------------------------------------------------------


def test_a_cancel_tells_every_wait_even_when_one_fails(monkeypatch):
    from backend.core.ouroboros.governance import burst_gate
    from backend.core.ouroboros.governance.governed_loop_service import GovernedLoopService
    told: List[tuple] = []

    def broken(op_id):
        told.append(("burst", op_id))
        raise RuntimeError("down")
    monkeypatch.setattr(burst_gate, "note_cancel_requested", broken)
    monkeypatch.setattr(pg, "note_cancel_requested", lambda op_id: told.append(("plan", op_id)))
    GovernedLoopService._tell_waits_of_cancel(["a", "b"])
    assert told == [("burst", "a"), ("burst", "b"), ("plan", "a"), ("plan", "b")]


def test_note_cancel_never_raises(monkeypatch):
    monkeypatch.setattr(pa, "get_default_controller", lambda: (_ for _ in ()).throw(RuntimeError()))
    pg.note_cancel_requested("op-x")


# -- no surface approves on its own -----------------------------------------------------------------------


def _src(rel: str) -> str:
    return (ROOT / rel).read_text()


def test_the_console_has_no_plan_prompt_of_its_own():
    from backend.core.ouroboros.battle_test import serpent_flow as sf
    assert not hasattr(sf.SerpentFlow, "request_plan_permission")
    assert not hasattr(sf.SerpentApprovalProvider, "request_plan")
    assert "plan_text" not in inspect.getsource(sf.SerpentApprovalProvider.await_decision)


@pytest.mark.parametrize("rel", ["backend/core/ouroboros/governance/phase_runners/plan_runner.py",
                                 "backend/core/ouroboros/governance/orchestrator.py"])
def test_both_plan_paths_call_the_one_gate(rel):
    text = _src(rel)
    assert text.count("plan_gate.run(") == 1
    for gone in ("without approval", "EXPIRE_GRACE", "request_plan", "_plan_decision"):
        assert gone not in text, gone


def test_plan_gate_module_reads_no_environment_bound():
    tree = ast.parse((GOV / "plan_gate.py").read_text())
    envs = [n for n in ast.walk(tree) if isinstance(n, ast.Attribute) and n.attr in ("environ", "getenv")]
    assert len(envs) == 1                                        # the retired-knob notice, and only it


# -- the console's view --------------------------------------------------------------------------------


async def test_the_console_shows_waiting_plans_and_how_they_end(controller, ledger):
    from backend.core.ouroboros.battle_test import plan_presenter as pp
    shown: List[str] = []
    controller.request_approval("op-early", {"approach": "x"})              # waiting before it attached
    seen_count: List[int] = []

    async def body():
        seen_count.append(ledger.snapshot().count)
        controller.request_approval("op-late", {"approach": "y"})
        controller.approve("op-late", reviewer="cockpit")
        await asyncio.sleep(0.01)
    await pp.attended(shown.append, body(), controller)
    joined = "\n".join(shown)
    assert "/plan approve op-early" in joined and "/plan reject op-late <why>" in joined
    assert "op-late: approved by cockpit" in joined
    assert seen_count == [1] and ledger.snapshot().count == 0
    controller.request_approval("op-after", {})
    await asyncio.sleep(0.01)
    assert "op-after" not in "\n".join(shown)                                # detached


async def test_the_console_detaches_when_it_fails(controller, ledger):
    from backend.core.ouroboros.battle_test import plan_presenter as pp

    async def body():
        raise RuntimeError("console died")
    with pytest.raises(RuntimeError):
        await pp.attended(lambda t: None, body(), controller)
    assert ledger.snapshot().count == 0 and controller._listeners == []


def test_a_plan_the_console_never_showed_is_not_reported():
    loop = asyncio.new_event_loop()
    try:
        from backend.core.ouroboros.battle_test.plan_presenter import PlanPresenter
        shown: List[str] = []
        p = PlanPresenter(shown.append, loop)
        p({"event_type": "plan_approved", "projection": {"op_id": "op-other"}})
        loop.run_until_complete(asyncio.sleep(0))
        assert shown == []
    finally:
        loop.close()


def test_plan_commands_accept_a_unique_fragment(controller):
    from backend.core.ouroboros.governance.plan_approval_repl import dispatch_plan_command
    loop = asyncio.new_event_loop()
    try:
        asyncio.set_event_loop(loop)
        controller.request_approval("op-019d-aaaa-jarvis", {})
        controller.request_approval("op-019d-bbbb-jarvis", {})
        assert not dispatch_plan_command("/plan approve 019d", controller).ok          # ambiguous
        assert dispatch_plan_command("/plan approve aaaa", controller).ok
        assert controller.snapshot("op-019d-aaaa-jarvis")["state"] == pa.STATE_APPROVED
        assert not dispatch_plan_command("/plan approve aaaa", controller).ok          # no longer waiting
    finally:
        loop.close()
        asyncio.set_event_loop(None)


# -- held for a person: no memory kept while waiting ---------------------------------------------------


def test_an_op_held_for_a_person_is_not_working_until_it_stops_waiting(tmp_path):
    from backend.core import ov_work_state as ows
    state = ows.WorkState(frozenset({"PLAN", "GENERATE"}), path=tmp_path / "work.json")
    state.observe("a", "PLAN")
    state.observe("b", "GENERATE")
    assert state.working() == 2
    state.hold("a", True)
    assert state.working() == 1                                  # waits for a person: not work
    state.hold("a", False)
    assert state.working() == 2
    state.hold("a", True)
    state.observe("a", "COMPLETE")                               # a hold ends with its phase
    state.observe("a", "GENERATE")
    assert state.working() == 2
    state.hold("ghost", False)                                    # releasing what was never held: harmless
    assert state.working() == 2


def test_held_for_person_tells_every_observer_both_edges_even_on_error(holds):
    with pytest.raises(RuntimeError):
        with op_context.held_for_person("op-h"):
            raise RuntimeError("the wait broke")
    assert holds == [("op-h", True), ("op-h", False)]


def _one_room_burst_gate(monkeypatch, tmp_path):
    """A burst gate in THIS process with a grant that has room for one op."""
    import os
    from types import SimpleNamespace
    from backend.core import ov_work_state as ows, spend_pools
    from backend.core.ouroboros.governance import burst_gate as bg
    gate_policy = {"max_concurrent_heavy_ops": 2, "per_op_burst_mb": 400.0, "wait_timeout_s": 30.0,
                   "user_goal_wait_timeout_s": 60.0, "max_wall_wait_s": 120.0, "aging_s": 600.0,
                   "high_urgencies": frozenset({"critical", "high"})}
    monkeypatch.setattr(bg, "policy", lambda: dict(gate_policy))
    monkeypatch.setattr(ows, "state_path", lambda: tmp_path / "ov" / "work.json")
    monkeypatch.setattr(ows, "working_phases", lambda: frozenset({"GENERATE"}))
    monkeypatch.setattr(ows, "_INSTALLED", SimpleNamespace(request_epoch=5))
    monkeypatch.setattr(spend_pools, "live_now", lambda: "")
    monkeypatch.setattr(spend_pools, "asked_by_a_person", lambda source: False)
    bg.reset_for_tests()
    ows.write_grant("granted", epoch=5, granted_mb=400.0)
    return bg.BurstGate(owner_pid=os.getpid())


def _bursting(op_id):
    from types import SimpleNamespace
    return SimpleNamespace(op_id=op_id, signal_source="test_failure", signal_urgency="normal")


def test_a_burst_admitted_op_gives_its_room_away_while_held(monkeypatch, tmp_path):
    from backend.core.ouroboros.governance import burst_gate as bg

    async def go():
        gate = _one_room_burst_gate(monkeypatch, tmp_path)
        await asyncio.wait_for(gate.checkpoint(_bursting("a")), 3)
        b = asyncio.ensure_future(gate.checkpoint(_bursting("b")))
        await asyncio.sleep(0.2)
        waited = not b.done()
        with op_context.held_for_person("a"):
            await asyncio.wait_for(b, 3)                                         # a's room went to b
            again = asyncio.ensure_future(gate.checkpoint(_bursting("a")))
            await asyncio.sleep(0.2)
            a_waits = not again.done()                                           # it asks again, and waits
        again.cancel()
        gate.close()
        return waited, a_waits
    try:
        assert asyncio.run(go()) == (True, True)
    finally:
        bg.reset_for_tests()


def test_a_cancel_from_the_loop_reaches_a_waiting_plan(monkeypatch):
    from backend.core.ouroboros.governance.governed_loop_service import GovernedLoopService
    told: List[str] = []
    monkeypatch.setattr(pg, "note_cancel_requested", told.append)
    gls = GovernedLoopService.__new__(GovernedLoopService)
    gls._active_ops = {"op-0001-abc": object()}
    gls._cancel_requested = set()
    assert gls.request_cancel("op-0001") is True
    assert told == ["op-0001-abc"]                                               # the full id, matched


async def test_the_repl_runs_its_loop_as_an_attended_console(monkeypatch, controller, ledger):
    """SerpentREPL.start schedules ``_attended_loop``, which runs ``_loop``
    inside ``plan_presenter.attended``: while the REPL runs, the console
    counts as a person and is shown every waiting plan."""
    from backend.core.ouroboros.battle_test import serpent_flow as sf
    seen: List[int] = []
    shown: List[str] = []

    async def fake_loop(self):
        seen.append(ledger.snapshot().count)
    monkeypatch.setattr(sf.SerpentREPL, "_loop", fake_loop)
    controller.request_approval("op-waiting", {})
    repl = sf.SerpentREPL.__new__(sf.SerpentREPL)
    repl._flow = type("F", (), {"console": type("C", (), {"print": lambda self, t, **k: shown.append(t)})()})()
    await repl._attended_loop()
    await asyncio.sleep(0.01)
    assert seen == [1] and ledger.snapshot().count == 0
    assert any("/plan approve op-waiting" in t for t in shown)
    assert "self._task = asyncio.ensure_future(self._attended_loop())" in inspect.getsource(sf.SerpentREPL.start)


# -- one plan, one digest (F3) ------------------------------------------------------------------------------

def test_a_plans_digest_is_what_it_says_and_nothing_about_how_it_was_made():
    from backend.core.ouroboros.governance.plan_generator import PlanResult
    changes = [{"file_path": "a.py", "change_type": "modify", "description": "x", "dependencies": [],
                "estimated_scope": "small"}]
    one = PlanResult(plan_json='{"schema_version":"plan.1","approach":"x"}', approach="split", complexity="complex",
                     ordered_changes=changes, risk_factors=["r"], test_strategy="unit", architectural_notes="n",
                     planning_duration_s=1.5)
    again = PlanResult(plan_json='{ "approach": "x",\n "schema_version": "plan.1" }', approach="split",
                       complexity="complex", ordered_changes=[dict(reversed(list(changes[0].items())))],
                       risk_factors=["r"], test_strategy="unit", architectural_notes="n", planning_duration_s=99.0,
                       ui_affected=True)
    digest = pg.plan_sha256(one)
    assert len(digest) == 64 and pg.plan_sha256(again) == digest       # key order, timing, rendering: same plan


@pytest.mark.parametrize("change", [
    {"approach": "split it"}, {"complexity": "moderate"}, {"risk_factors": ["r", "s"]},
    {"test_strategy": "e2e"}, {"architectural_notes": ""}, {"ordered_changes": []},
    {"plan_json": '{"schema_version":"plan.2"}'},
])
def test_any_change_to_what_a_plan_says_changes_its_digest(change):
    from backend.core.ouroboros.governance.plan_generator import PlanResult
    base = dict(plan_json='{"schema_version":"plan.1"}', approach="split", complexity="complex",
                ordered_changes=[{"file_path": "a.py"}], risk_factors=["r"], test_strategy="unit",
                architectural_notes="n")
    assert pg.plan_sha256(PlanResult(**dict(base, **change))) != pg.plan_sha256(PlanResult(**base))


def test_a_plan_with_no_declared_schema_is_the_planners_schema():
    from backend.core.ouroboros.governance.plan_generator import _PLAN_SCHEMA_VERSION, PlanResult
    for raw in ("", "not json", "[1]", '{"schema_version": 7}', '{"schema_version": ""}'):
        assert pg.semantic(PlanResult(plan_json=raw))["schema_version"] == _PLAN_SCHEMA_VERSION
    assert pg.semantic(PlanResult(plan_json='{"schema_version":"plan.9"}'))["schema_version"] == "plan.9"


def test_the_digest_is_the_shared_canonical_one_under_the_plan_domain():
    from backend.core.ouroboros.governance.observability import determinism_substrate as ds
    plan = _Plan()
    assert pg.PLAN_DOMAIN == "jarvis.plan.v1"
    assert pg.plan_sha256(plan) == ds.domain_hash("jarvis.plan.v1", pg.semantic(plan))
    assert pg.plan_sha256(plan) != ds.domain_hash("jarvis.other.v1", pg.semantic(plan))
    assert pg.plan_sha256(plan) != ds.canonical_hash(pg.semantic(plan))        # the tag is in the bytes
    import hashlib
    wanted = hashlib.sha256(ds.canonical_serialize(["jarvis.plan.v1", pg.semantic(plan)]).encode()).hexdigest()
    assert pg.plan_sha256(plan) == wanted


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -float("inf"), object()])
def test_a_plan_that_cannot_be_canonical_has_no_digest(bad):
    from backend.core.ouroboros.governance.observability import determinism_substrate as ds
    digest = pg.plan_sha256(_Plan(risk_factors=[bad]))
    assert digest.startswith("error:") and not ds.is_digest(digest)


class _Unreadable:
    skipped = False
    complexity = "moderate"

    @property
    def approach(self):                                     # a plan whose fields cannot be read
        raise RuntimeError("approach unreadable")


@pytest.mark.parametrize("plan", [_Plan(ordered_changes=5), _Unreadable()])
def test_a_plan_whose_fields_cannot_be_read_has_no_digest_and_never_raises(plan):
    from backend.core.ouroboros.governance.observability import determinism_substrate as ds
    digest = pg.plan_sha256(plan)
    assert digest.startswith("error:") and not ds.is_digest(digest)


@pytest.mark.parametrize("domain", ["", "   ", None, 3])
def test_a_domain_tag_is_a_non_empty_string(domain):
    from backend.core.ouroboros.governance.observability import determinism_substrate as ds
    assert ds.domain_hash(domain, {"a": 1}).startswith("error:ValueError")


@pytest.mark.parametrize("value,ok", [("a" * 64, True), ("A" * 64, False), ("a" * 63, False),
                                      ("g" * 64, False), ("error:x", False), (None, False)])
def test_is_digest(value, ok):
    from backend.core.ouroboros.governance.observability import determinism_substrate as ds
    assert ds.is_digest(value) is ok


async def test_an_undigestable_plan_is_unavailable_and_asks_nothing(controller, ledger, events):
    d = await pg.ask(_Ctx(), _Plan(risk_factors=[float("nan")]), _settings(), lambda: False)
    assert d.verdict is Verdict.UNAVAILABLE and "cannot be digested" in d.detail and d.plan_sha256 == ""
    assert controller.snapshot_all() == [] and [k for k, _ in events] == ["plan.resolved"]


async def test_the_digest_is_on_the_request_the_decision_the_ledger_and_the_spine(controller, ledger, events):
    ctx, plan = _Ctx(provider_route="complex"), _Plan()
    digest = pg.plan_sha256(plan)
    asyncio.ensure_future(_soon(lambda: controller.reject(ctx.op_id, reason="no", reviewer="d")))
    orch = _Orch()
    await pg.run(orch, ctx, plan, False)
    assert controller.snapshot(ctx.op_id)["plan_sha256"] == digest
    (_, _, record), = orch.ledger
    assert record["plan_sha256"] == digest
    assert [(k, d["plan_sha256"]) for k, d in events] == [("plan.waiting", digest), ("plan.resolved", digest)]
    assert events[1][1]["verdict"] == Verdict.REJECTED.value


# -- seen on the spine: every waiting has its resolved (F3) ----------------------------------------------

@pytest.fixture
def events(monkeypatch):
    """What the gate publishes, as (kind, data) -- through op_events' one seam."""
    from backend.core.ouroboros.governance import op_events
    seen: List[tuple] = []
    monkeypatch.setattr(op_events, "_publish", lambda kind, op_id, say, data: seen.append((kind, data)) or True)
    return seen


def _kinds(events) -> List[str]:
    return [k for k, _ in events]


@pytest.mark.parametrize("act,verdict", [
    (lambda c, op: c.approve(op, reviewer="d"), Verdict.APPROVED),
    (lambda c, op: c.reject(op, reason="no", reviewer="d"), Verdict.REJECTED),
    (lambda c, op: pg.note_cancel_requested(op), Verdict.CANCELLED),
])
async def test_a_decided_wait_is_waiting_then_resolved_once(controller, ledger, events, act, verdict):
    ctx = _Ctx()
    asyncio.ensure_future(_soon(lambda: act(controller, ctx.op_id)))
    d = await asyncio.wait_for(pg.ask(ctx, _Plan(), _settings(decision_s=60, absent_s=60), lambda: False), 5)
    assert d.verdict is verdict and _kinds(events) == ["plan.waiting", "plan.resolved"]
    assert events[1][1]["verdict"] == verdict.value and events[1][1]["detail"] == d.detail


@pytest.mark.parametrize("bounds,verdict", [(dict(decision_s=0.1, absent_s=30), Verdict.EXPIRED),
                                            (dict(decision_s=30, absent_s=0.1), Verdict.DEFERRED)])
async def test_a_wait_the_clock_ended_is_waiting_then_resolved_once(controller, ledger, events, bounds, verdict):
    if verdict is Verdict.EXPIRED:
        ledger.set_count(al.SOURCE_REPL, 1)
    d = await pg.ask(_Ctx(), _Plan(), _settings(**bounds), lambda: False)
    assert d.verdict is verdict and _kinds(events) == ["plan.waiting", "plan.resolved"]
    assert events[1][1]["verdict"] == verdict.value


async def test_a_wait_its_task_left_is_still_resolved(controller, ledger, events):
    ctx = _Ctx()
    task = asyncio.ensure_future(pg.ask(ctx, _Plan(), _settings(decision_s=60, absent_s=60), lambda: False))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert _kinds(events) == ["plan.waiting", "plan.resolved"]
    resolved = events[1][1]
    assert (resolved["verdict"], resolved["detail"]) == (Verdict.CANCELLED.value, pg.TASK_ENDED)
    assert resolved["plan_sha256"] == pg.plan_sha256(_Plan())


async def test_a_wait_that_faults_is_still_resolved(controller, ledger, events, monkeypatch):
    async def broken(*a, **k):
        raise RuntimeError("wait broke")
    monkeypatch.setattr(pg, "_wait", broken)
    d = await pg.ask(_Ctx(), _Plan(), _settings(), lambda: False)
    assert d.verdict is Verdict.UNAVAILABLE and _kinds(events) == ["plan.waiting", "plan.resolved"]
    assert "wait broke" in events[1][1]["detail"]


@pytest.mark.parametrize("found,cancel,verdict", [
    (None, False, Verdict.UNREADABLE_POLICY),            # nothing waited: the policy did not hold
    ("settings", True, Verdict.CANCELLED),                # nothing waited: cancelled first
])
async def test_nobody_asked_is_resolved_alone(controller, ledger, events, found, cancel, verdict):
    d = await pg.ask(_Ctx(), _Plan(), _settings() if found else None, lambda: cancel)
    assert d.verdict is verdict and _kinds(events) == ["plan.resolved"]
    assert events[0][1]["verdict"] == verdict.value and events[0][1]["plan_sha256"] == pg.plan_sha256(_Plan())


async def test_a_request_that_fails_is_resolved_alone(controller, ledger, events, monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("full")
    monkeypatch.setattr(controller, "request_approval", broken)
    d = await pg.ask(_Ctx(), _Plan(), _settings(), lambda: False)
    assert d.verdict is Verdict.UNAVAILABLE and _kinds(events) == ["plan.resolved"]


def test_an_unreadable_policy_and_a_controller_fault_are_told_apart():
    assert Verdict.UNREADABLE_POLICY.value == "plan_policy_unreadable"
    assert Verdict.UNAVAILABLE.value == "plan_review_unavailable"
    assert not Decision(Verdict.UNREADABLE_POLICY).proceeds


@pytest.mark.parametrize("verdict", [v for v in Verdict if v is not Verdict.APPROVED])
def test_both_reason_tables_name_every_ending_that_does_not_proceed(verdict):
    from backend.core.ouroboros.governance import execution_monitor_bridge as emb
    from backend.core.ouroboros.governance import orchestrator as orch
    assert emb._TERMINAL_REASON_TO_STATUS[verdict.value] == "FAILED"
    assert orch._is_nonretryable_terminal(verdict.value)


async def test_a_spine_that_breaks_never_touches_the_gate(controller, ledger, monkeypatch):
    """The real op_events with a spine whose every call raises: the gate's
    answer is the same, and nothing escapes."""
    from backend.core import event_spine

    class _Broken:
        def __getattr__(self, name):
            raise RuntimeError("spine broke")
    monkeypatch.setattr(event_spine, "spine", lambda: _Broken())
    ctx = _Ctx()
    asyncio.ensure_future(_soon(lambda: controller.approve(ctx.op_id, reviewer="d")))
    d = await pg.ask(ctx, _Plan(), _settings(), lambda: False)
    assert d.proceeds and d.plan_sha256 == pg.plan_sha256(_Plan())


async def test_no_spine_means_nothing_published_and_nothing_raised(controller, ledger, monkeypatch):
    from backend.core import event_spine
    from backend.core.ouroboros.governance import op_events
    monkeypatch.setattr(event_spine, "spine", lambda: None)
    assert op_events.plan_waiting(_Ctx(), "a" * 64) is False
    assert op_events.plan_resolved(_Ctx(), Decision(Verdict.APPROVED)) is False


def test_a_secret_in_what_a_person_said_never_reaches_the_plan_event(monkeypatch):
    import types

    from backend.core.ouroboros.governance import op_events, plan_gate
    sent = []
    monkeypatch.setattr(op_events, "_publish", lambda kind, op_id, say, data: sent.append((kind, data)) or True)
    secret = "AKIA" + "Q7" * 8                                # shaped like a key, never one
    said = plan_gate.Decision(plan_gate.Verdict.REJECTED, detail=f"wrong account, it used {secret}")
    assert op_events.plan_resolved(types.SimpleNamespace(op_id="op-1"), said) is True
    (kind, data), = sent
    assert kind == "plan.resolved" and secret not in str(data) and "wrong account" in data["detail"]


def test_a_plan_event_that_cannot_be_scrubbed_is_not_sent_and_nothing_is_raised(monkeypatch):
    import types

    from backend.core.ouroboros.governance import op_events, plan_gate
    from backend.core.redaction import egress_redactor

    def broken(_text):
        raise RuntimeError("no redactor")
    sent = []
    monkeypatch.setattr(egress_redactor, "redact_text", broken)
    monkeypatch.setattr(op_events, "_publish", lambda *a: sent.append(a) or True)
    said = plan_gate.Decision(plan_gate.Verdict.REJECTED, detail="no")
    assert op_events.plan_resolved(types.SimpleNamespace(op_id="op-1"), said) is False and sent == []

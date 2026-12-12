"""A plan's steps are ordered on the desktop by what they do to it, never by the planner's ``after``.

2026-11-25 plan, #4: an open and a look at the screen planned with no result
between them ran at once, and the look saw the screen as it was before the
open. Now every capability declares its desktop effect (``agent_bindings``),
the scheduler orders steps that touch the screen (``plan_barriers``) and a
step after a change waits for the window the change reported to settle
(``window_settle``). Waits stop on cancel (``adaptive_poll.until``,
``ghost_placement``).

No real app, window or capture stream is touched: agents, the settle and the
desktop watch are stood in for.
"""
from __future__ import annotations

import asyncio
import time
import types

import pytest

from backend.core import agent_bindings as ab
from backend.core import command_cancel as cc
from backend.core import plan_barriers as pb
from backend.core.dag_execution_engine import DAGExecutor, DAGPlanner, NodeState


def step(capability, *deps, goal=None):
    return {"goal": goal or capability, "capability": capability, "dependencies": [str(d) for d in deps]}


DESK = {"open": ab.DESKTOP_MUTATES, "move": ab.DESKTOP_MUTATES, "look": ab.DESKTOP_READS,
        "watch": ab.DESKTOP_READS, "search": ab.DESKTOP_PURE, "recall": ab.DESKTOP_PURE}


def edges(steps, desk=DESK):
    return [sorted(e) for e in pb.barriers(steps, pb.effects(steps, desktop_of=lambda c: desk.get(c, ab._known_desktop(""))))]


# ------------------------------------------------------------------ what each capability does to the desktop
@pytest.mark.parametrize("capability, effect", [
    ("open_for_user", ab.DESKTOP_MUTATES), ("look_at_screen", ab.DESKTOP_READS), ("operate_app", ab.DESKTOP_MUTATES),
    ("move_window", ab.DESKTOP_MUTATES), ("close_for_user", ab.DESKTOP_MUTATES), ("quit_for_user", ab.DESKTOP_MUTATES),
    ("web_research", ab.DESKTOP_PURE), ("remember_fact", ab.DESKTOP_PURE), ("run_command", ab.DESKTOP_PURE),
    ("get_active_app", ab.DESKTOP_READS), ("get_spatial_context", ab.DESKTOP_READS),
    ("switch_space", ab.DESKTOP_MUTATES), ("no_such_capability", ab.DESKTOP_MUTATES), ("", ab.DESKTOP_MUTATES)])
def test_every_capability_says_what_it_does_to_the_desktop_and_silence_is_a_change(capability, effect):
    assert ab.desktop_effect_of(capability) == effect


def test_the_desktop_axis_is_apart_from_the_consent_effect():
    assert ab.effect_of("look_at_screen") == ab.EFFECT_READS_PERSONAL      # unchanged: the voice gate reads this
    assert ab.effect_of("remember_fact") == ab.EFFECT_ACTS and ab.desktop_effect_of("remember_fact") == ab.DESKTOP_PURE


def test_a_binding_declares_its_desktop_per_capability_and_a_typo_is_a_change():
    binding = ab.AgentBinding(agent_id="probe", module="m", class_name="", agent_type="route",
                              capabilities={"peek", "poke", "typo"}, entry="do_it",
                              desktop="pure", desktops={"peek": "reads", "poke": "mutates", "typo": "redas"})
    assert binding.desktop_for("PEEK") == ab.DESKTOP_READS and binding.desktop_for("poke") == ab.DESKTOP_MUTATES
    assert binding.desktop_for("typo") == ab.DESKTOP_MUTATES and binding.desktop_for("other") == ab.DESKTOP_PURE
    assert binding.desktop_for("do_it") == ab.DESKTOP_MUTATES and binding.desktop_for("probe") == ab.DESKTOP_MUTATES
    quiet = ab.AgentBinding(agent_id="q", module="m", class_name="", agent_type="route", capabilities=set(),
                            desktop="pure", desktops={"peek": "reads"}, entry="go")
    assert quiet.desktop_for("go") == ab.DESKTOP_READS                     # the strongest it declares
    assert ab.AgentBinding(agent_id="u", module="m", class_name="", agent_type="route",
                           capabilities=set()).desktop_for("x") == ab.DESKTOP_MUTATES


def test_user_bindings_declare_the_desktop_too(monkeypatch, tmp_path):
    import json
    path = tmp_path / "bindings.json"
    path.write_text(json.dumps([{"agent_id": "my_agent", "module": "m", "capabilities": ["peek"],
                                 "desktop": "Reads", "desktops": {"poke": "pure"}}]))
    monkeypatch.setenv("JARVIS_AGENT_BINDINGS_PATH", str(path))
    loaded = ab.load_bindings()
    assert loaded["my_agent"].desktop == "reads" and loaded["my_agent"].desktops == {"poke": "pure"}


def test_the_step_takes_the_capability_it_resolved_to_before_the_one_planned():
    steps = [step("search"), step("search"), {"goal": "x"}]
    said = pb.effects(steps, ["open", "", ""], desktop_of=lambda c: DESK.get(c, ab.DESKTOP_MUTATES))
    assert said == [ab.DESKTOP_MUTATES, ab.DESKTOP_PURE, ab.DESKTOP_MUTATES]


# ------------------------------------------------------------------ the barriers
def test_a_look_planned_after_an_open_waits_for_it_with_no_after():
    assert edges([step("open"), step("look")]) == [[], [0]]


def test_looks_run_beside_each_other_and_pure_steps_beside_anything():
    assert edges([step("open"), step("look"), step("search"), step("watch"), step("recall")]) == [[], [0], [], [0], []]


def test_changes_run_one_at_a_time_and_a_change_waits_for_the_looks_before_it():
    assert edges([step("open"), step("look"), step("watch"), step("move"), step("look")]) == [[], [0], [0], [0, 1, 2],
                                                                                              [3]]


def test_a_look_before_any_change_waits_for_nothing_and_a_change_after_it_waits_for_it():
    assert edges([step("look"), step("open")]) == [[], [0]]


def test_the_order_is_the_dependencies_order_so_a_barrier_never_makes_a_cycle():
    steps = [step("look", 1), step("open")]                                   # the look needs the open's result
    assert pb.order(steps) == [1, 0]
    assert edges(steps) == [[], []]                                           # its dependency already orders it
    DAGPlanner.build(pb.with_barriers(steps, pb.effects(steps, desktop_of=DESK.get)), _noop)


def test_an_edge_the_dependencies_already_hold_is_not_repeated():
    assert edges([step("open"), step("look", 0)]) == [[], []]


def test_a_cycle_in_the_plan_leaves_the_rest_in_plan_order():
    assert pb.order([step("open", 1), step("look", 0), step("search")]) == [2, 0, 1]
    assert pb.order([]) == [] and pb.order([{"dependencies": ["x", 9, -1]}]) == [0]


def test_with_barriers_copies_the_steps_and_adds_only_the_ordering_key():
    steps = [step("open"), step("look")]
    out = pb.with_barriers(steps, pb.effects(steps, desktop_of=DESK.get))
    assert out[1]["waits_for"] == [0] and "waits_for" not in steps[1] and set(out[1]) - set(steps[1]) == {"waits_for"}
    from backend.core.action_contract import RESERVED
    assert "waits_for" in RESERVED                                            # never an action's argument


def test_a_short_effect_list_counts_the_rest_as_changes():
    assert [sorted(e) for e in pb.barriers([step("look"), step("look")], [ab.DESKTOP_READS])] == [[], [0]]
    assert [sorted(e) for e in pb.barriers([step("x"), step("look")], [])] == [[], [0]]


# ------------------------------------------------------------------ the DAG orders, it does not block
async def _noop(node, ctx):
    return {"ok": True}


def run_dag(steps, executor, before_run=None):
    plan = DAGPlanner.build(steps, executor)
    return asyncio.run(DAGExecutor(max_concurrency=8, before_run=before_run).execute(plan))


def test_an_ordering_edge_starts_the_step_after_the_other_ends_and_passes_no_result():
    seen = []

    async def ex(node, ctx):
        seen.append((node.node_id, "start", dict(ctx["parent_results"])))
        await asyncio.sleep(0.05 if node.node_id == "node-0" else 0)
        seen.append((node.node_id, "end"))
        return {"from": node.node_id}
    result = run_dag([{"goal": "open"}, {"goal": "look", "waits_for": [0]}], ex)
    assert [s[:2] for s in seen] == [("node-0", "start"), ("node-0", "end"), ("node-1", "start"), ("node-1", "end")]
    assert seen[2][2] == {} and result.success


def test_a_failed_change_still_lets_the_look_after_it_run():
    async def ex(node, ctx):
        if node.node_id == "node-0":
            raise RuntimeError("the open failed")
        return {"ok": True}
    result = run_dag([{"goal": "open"}, {"goal": "look", "waits_for": [0]}, {"goal": "use", "dependencies": [0]}], ex)
    assert result.nodes["node-1"].state is NodeState.COMPLETED
    assert result.nodes["node-2"].state is NodeState.BLOCKED                 # a dependency still blocks


def test_the_hook_is_asked_only_for_a_step_with_ordering_edges_with_the_steps_it_waited_for():
    asked = []

    async def before(node, waited):
        asked.append((node.node_id, [w.node_id for w in waited], [w.state for w in waited]))
    run_dag([{"goal": "a"}, {"goal": "b"}, {"goal": "c", "waits_for": [1, 0]}, {"goal": "d", "dependencies": [0]}],
            _noop, before)
    assert asked == [("node-2", ["node-0", "node-1"], [NodeState.COMPLETED, NodeState.COMPLETED])]


def test_a_hook_that_raises_fails_only_its_step_with_the_hooks_reason():
    ran = []

    async def ex(node, ctx):
        ran.append(node.node_id)
        return {}

    async def before(node, waited):
        raise cc.CommandInterrupted("not started: the user interrupted")
    result = run_dag([{"goal": "a"}, {"goal": "b", "waits_for": [0]}, {"goal": "c"}], ex, before)
    assert sorted(ran) == ["node-0", "node-2"] and result.nodes["node-1"].state is NodeState.FAILED
    assert result.nodes["node-1"].error == "not started: the user interrupted"

    async def bare(node, waited):
        raise RuntimeError()
    assert run_dag([{"goal": "a"}, {"goal": "b", "waits_for": [0]}], _noop, bare).nodes["node-1"].error == "RuntimeError"


def test_ordering_edges_count_for_cycles_and_depth_and_never_point_at_themselves():
    with pytest.raises(ValueError):
        DAGPlanner.build([{"goal": "a", "waits_for": [1]}, {"goal": "b", "dependencies": [0]}], _noop)
    plan = DAGPlanner.build([{"goal": "a"}, {"goal": "b", "waits_for": [0, 1, "a", "zzz"]}], _noop)
    assert plan.nodes[1].waits_for == frozenset({"node-0"}) and plan.parallelism_groups == (("node-0",), ("node-1",))
    plan = DAGPlanner.build([{"goal": "a"}, {"goal": "b", "dependencies": [0], "waits_for": [0]}], _noop)
    assert plan.nodes[1].waits_for == frozenset() and plan.nodes[1].precedes == frozenset({"node-0"})


# ------------------------------------------------------------------ settling after a change
class Arming:
    """window_settle.arming for a fake settle that records what it watched."""

    def __init__(self, outcome="settled", waited=0.2, hold=None):
        self.armed, self.outcome, self.waited, self.hold = [], outcome, waited, hold

    def __call__(self, source, target):
        arming = self

        class Ctx:
            async def __aenter__(self):
                arming.armed.append((source, target))
                return self

            async def __aexit__(self, *exc):
                return False

            async def settled(self, max_s):
                if arming.hold is not None:
                    await arming.hold.wait()
                return types.SimpleNamespace(outcome=arming.outcome, waited_s=arming.waited, max_s=max_s)
        return Ctx()


def node(i, result=None, goal="open notes"):
    return types.SimpleNamespace(node_id=f"node-{i}", result=result, goal=goal)


WINDOW = {"pid": 77, "window_id": 9, "frame": [0, 0, 800, 600]}


def test_each_change_is_settled_once_however_many_steps_wait_for_it():
    arming = Arming()
    settles = pb.Settles([ab.DESKTOP_MUTATES, ab.DESKTOP_READS, ab.DESKTOP_READS], source="ring", max_s=2.0,
                         arming=arming)
    change = node(0, {"success": True, **WINDOW})

    async def go():
        await asyncio.gather(settles.after(node(1), [change]), settles.after(node(2), [change]))
    asyncio.run(go())
    assert len(arming.armed) == 1 and arming.armed[0][1].pid == 77 and arming.armed[0][1].window_id == 9
    assert settles.waited == [pb.Waited("node-0", "settled", 0.2)]


def test_a_step_after_a_look_waits_for_no_settle():
    arming = Arming()
    settles = pb.Settles([ab.DESKTOP_READS, ab.DESKTOP_MUTATES], source="ring", max_s=2.0, arming=arming)
    asyncio.run(settles.after(node(1), [node(0, WINDOW)]))
    assert arming.armed == [] and settles.waited == []


@pytest.mark.parametrize("result, max_s, source, outcome", [
    ({"success": True}, 2.0, "ring", pb.NO_WINDOW), ("Opened Notes", 2.0, "ring", pb.NO_WINDOW),
    (WINDOW, None, "ring", pb.NO_BOUND), (WINDOW, 2.0, None, pb.NO_STREAM)])
def test_with_no_window_bound_or_stream_the_order_alone_holds_and_says_why(monkeypatch, result, max_s, source,
                                                                           outcome):
    from backend.vision import window_settle
    monkeypatch.setattr(window_settle, "main_display_source", lambda ensure=None: None)
    monkeypatch.setattr(pb, "settle_max_s", lambda: max_s)
    arming = Arming()
    settles = pb.Settles([ab.DESKTOP_MUTATES], source=source, arming=arming)
    asyncio.run(settles.after(node(1), [node(0, result)]))
    assert arming.armed == [] and settles.waited == [pb.Waited("node-0", outcome)]


def test_the_settle_is_bounded_by_the_policy_and_watched_from_the_main_display(monkeypatch):
    from backend.vision import window_settle
    made = []
    monkeypatch.setattr(window_settle, "main_display_source", lambda ensure=None: made.append(ensure) or "main")
    monkeypatch.setattr(pb, "settle_max_s", lambda: 1.5)
    seen = []

    class Rec(Arming):
        def __call__(self, source, target):
            ctx = super().__call__(source, target)
            real = ctx.settled

            async def settled(max_s):
                seen.append(max_s)
                return await real(max_s)
            ctx.settled = settled
            return ctx
    arming = Rec()
    asyncio.run(pb.Settles([ab.DESKTOP_MUTATES], arming=arming).after(node(1), [node(0, WINDOW)]))
    assert made == [None] and arming.armed[0][0] == "main" and seen == [1.5]   # never asked to start a stream


def test_the_real_arming_without_a_stream_is_unwatchable_not_a_wait(monkeypatch):
    from backend.vision import ring_commits, window_settle
    monkeypatch.setattr(ring_commits, "watch", lambda ring: None)
    source = window_settle.Source(ring=b"/nope", display_id=1, origin=(0.0, 0.0), size_points=lambda: (1.0, 1.0))
    settles = pb.Settles([ab.DESKTOP_MUTATES], source=source, max_s=5.0)
    began = time.monotonic()
    asyncio.run(settles.after(node(1), [node(0, WINDOW)]))
    assert settles.waited[0].outcome == window_settle.UNWATCHABLE and time.monotonic() - began < 1.0


def test_a_stop_while_a_step_waits_for_a_settle_cuts_the_wait_off():
    hold = asyncio.Event
    arming = Arming()

    async def go():
        arming.hold = hold()
        settles = pb.Settles([ab.DESKTOP_MUTATES], source="ring", max_s=60.0, arming=arming)
        with cc.cancel_scope("cmd-barrier") as token:
            waiting = asyncio.ensure_future(settles.after(node(1), [node(0, WINDOW)]))
            while not arming.armed:
                await asyncio.sleep(0.001)
            began = time.monotonic()
            token.cancel("stop")
            with pytest.raises(cc.CommandInterrupted):
                await waiting
            return time.monotonic() - began
    assert asyncio.run(go()) < 0.5


@pytest.mark.parametrize("result, found", [
    (WINDOW, (77, 9)), ({"window": {"window_id": 3, "frame": (1, 2, 3, 4)}, "pid": 5}, (5, 3)),
    ({"state": {"pid": 6, "window_id": 4, "frame": [1, 2, 3, 4]}}, (6, 4)),
    ({"pid": True, "window_id": 1, "frame": [1, 2, 3, 4]}, None), ({"pid": 1, "window_id": "9", "frame": [1, 2, 3, 4]}, None),
    ({"pid": 1, "window_id": 9, "frame": [1, 2, 3]}, None), ({"pid": 1, "window_id": 9, "frame": ["a", 2, 3, 4]}, None),
    ({"pid": 1, "window_id": 9}, None), (None, None), ([1, 2], None)])
def test_the_window_a_change_reports_is_read_from_its_result(result, found):
    target = pb.target_of(result)
    assert (None if target is None else (target.pid, target.window_id)) == found
    if target is not None:
        assert all(isinstance(v, float) for v in target.frame)


@pytest.mark.parametrize("section, expected", [({"barrier": {"settle_max_s": 2.5}}, 2.5), ({}, None),
                                               ({"barrier": {"settle_max_s": "x"}}, None),
                                               ({"barrier": {"settle_max_s": 0}}, None), ({"barrier": None}, None)])
def test_the_settle_bound_comes_from_the_policy_or_is_not_guessed(monkeypatch, section, expected):
    from backend.core import policy_file
    monkeypatch.setattr(policy_file, "section", lambda name: dict(section) if name == "desktop" else {})
    assert pb.settle_max_s() == expected


def test_the_shipped_policy_bounds_the_settle():
    assert pb.settle_max_s() == 3.0


# ------------------------------------------------------------------ the orchestrator schedules it
def _rto(monkeypatch, record, *, open_s=0.15, plan=None):
    from backend.core import runtime_task_orchestrator as rto_mod
    rto = rto_mod.RuntimeTaskOrchestrator()
    plan = plan or [{"goal": "open Notes", "capability": "open_for_user"},
                    {"goal": "what's on screen", "capability": "look_at_screen"},
                    {"goal": "look it up", "capability": "web_research"}]

    async def dispatch(agent, goal, step):
        record.append(("start", goal, time.monotonic()))
        if goal.startswith("open"):
            await asyncio.sleep(open_s)
        record.append(("end", goal, time.monotonic()))
        return {"success": True, "result": goal}
    monkeypatch.setattr(rto, "_dispatch_to_agent", dispatch)
    resolutions = [rto_mod.StepResolution(s["goal"], rto_mod.TaskResolution.EXISTING_AGENT, "agent", s["capability"],
                                          False) for s in plan]
    return rto, rto_mod, resolutions, plan


def test_a_look_after_an_open_runs_after_it_and_a_pure_step_beside_it(monkeypatch):
    record = []
    rto, _, resolutions, plan = _rto(monkeypatch, record)
    out = asyncio.run(rto._execute_steps(resolutions, plan, {}))
    when = {(kind, goal): t for kind, goal, t in record}
    assert when[("start", "what's on screen")] >= when[("end", "open Notes")]
    assert when[("start", "look it up")] < when[("end", "open Notes")]          # pure: never held back
    assert all(r.error is None for r in out)


def test_the_resolved_capability_decides_not_a_missing_planned_one(monkeypatch):
    record = []
    plan = [{"goal": "open Notes"}, {"goal": "what's on screen"}]
    rto, rto_mod, _, _ = _rto(monkeypatch, record, plan=[{"goal": "open Notes", "capability": "open_for_user"},
                                                         {"goal": "what's on screen", "capability": "look_at_screen"}])
    resolutions = [rto_mod.StepResolution("open Notes", rto_mod.TaskResolution.EXISTING_AGENT, "a", "open_for_user",
                                          False),
                   rto_mod.StepResolution("what's on screen", rto_mod.TaskResolution.EXISTING_AGENT, "a",
                                          "look_at_screen", False)]
    asyncio.run(rto._execute_steps(resolutions, plan, {}))
    when = {(kind, goal): t for kind, goal, t in record}
    assert when[("start", "what's on screen")] >= when[("end", "open Notes")]


def test_a_stop_while_a_step_waits_at_its_barrier_reports_it_not_started(monkeypatch):
    record = []
    rto, rto_mod, resolutions, plan = _rto(monkeypatch, record, open_s=0.0)
    gate = {}

    async def hold(self, change):
        gate["armed"] = True
        await asyncio.sleep(30)
    monkeypatch.setattr(pb.Settles, "_settle", hold)

    async def go():
        with cc.cancel_scope("cmd-rto-barrier") as token:
            running = asyncio.ensure_future(rto._execute_steps(resolutions, plan, {}))
            while not gate:
                await asyncio.sleep(0.001)
            began = time.monotonic()
            token.cancel("stop")
            out = await running
            return out, time.monotonic() - began
    out, took = asyncio.run(go())
    assert out[1].error == rto_mod._NOT_STARTED and took < 1.0
    assert ("start", "what's on screen") not in [(k, g) for k, g, _ in record]


# ------------------------------------------------------------------ waits stop on cancel
def test_an_adaptive_wait_stops_with_its_command_at_once():
    from backend.core.adaptive_poll import until
    asked = []

    async def probe():
        asked.append(time.monotonic())
        return None

    async def go():
        with cc.cancel_scope("cmd-until") as token:
            waiting = asyncio.ensure_future(until(probe, budget_s=30, first_pause_s=5))
            while not asked:
                await asyncio.sleep(0.001)
            began = time.monotonic()
            token.cancel("stop")
            with pytest.raises(cc.CommandInterrupted):
                await waiting
            return time.monotonic() - began
    assert asyncio.run(go()) < 0.5 and len(asked) == 1


def test_an_adaptive_wait_asks_nothing_once_its_command_was_stopped():
    from backend.core.adaptive_poll import until
    asked = []

    async def probe():
        asked.append(1)
        return "yes"

    async def go():
        with cc.cancel_scope("cmd-until-2") as token:
            token.cancel()
            with pytest.raises(cc.CommandInterrupted):
                await until(probe, budget_s=1, first_pause_s=0.01)
    asyncio.run(go())
    assert asked == []


def test_outside_a_command_an_adaptive_wait_is_unchanged():
    from backend.core.adaptive_poll import until
    answers = [None, None, "ready"]

    async def probe():
        return answers.pop(0)
    assert asyncio.run(until(probe, budget_s=2, first_pause_s=0.001)) == "ready"

    async def never():
        return None
    assert asyncio.run(until(never, budget_s=0.05, first_pause_s=0.01)) is None


@pytest.mark.parametrize("wait", ["launched", "first_window"])
def test_a_placement_wait_stops_with_its_command_and_keeps_the_watchs_future(wait):
    from backend.core import ghost_placement as gp

    async def go():
        follow = gp._Follow("Notes", None, None, lambda a, b: False)
        with cc.cancel_scope(f"cmd-{wait}") as token:
            waiting = asyncio.ensure_future(getattr(follow, wait)(30))
            await asyncio.sleep(0.01)
            began = time.monotonic()
            token.cancel("stop")
            with pytest.raises(cc.CommandInterrupted):
                await waiting
            took = time.monotonic() - began
        future = follow._launched if wait == "launched" else follow._window
        return took, future.cancelled()
    took, cancelled = asyncio.run(go())
    assert took < 0.5 and not cancelled


@pytest.mark.parametrize("wait, answer", [("launched", 4321), ("first_window", {"window_id": 1})])
def test_a_placement_wait_still_answers_and_times_out(wait, answer):
    from backend.core import ghost_placement as gp

    async def go():
        follow = gp._Follow("Notes", None, None, lambda a, b: False)
        future = follow._launched if wait == "launched" else follow._window
        asyncio.get_running_loop().call_later(0.01, future.set_result, answer)
        got = await getattr(follow, wait)(5)
        late = gp._Follow("Notes", None, None, lambda a, b: False)
        return got, await getattr(late, wait)(0.02)
    assert asyncio.run(go()) == (answer, None)


# ------------------------------------------------------------------ one settle source
def test_the_main_display_source_is_none_off_macos_and_keeps_its_starter(monkeypatch):
    import sys
    from backend.vision import window_settle
    monkeypatch.setattr(sys, "platform", "linux")
    assert window_settle.main_display_source() is None
    monkeypatch.setattr(sys, "platform", "darwin")
    quartz = types.ModuleType("Quartz")
    quartz.CGMainDisplayID = lambda: 42
    quartz.CGDisplayBounds = lambda d: types.SimpleNamespace(size=types.SimpleNamespace(width=1512, height=982))
    monkeypatch.setitem(sys.modules, "Quartz", quartz)

    async def start():
        return True
    source = window_settle.main_display_source(ensure=start)
    from backend.vision.shm_frame_reader import SHM_NAME
    assert source.ring == SHM_NAME and source.display_id == 42 and source.ensure is start
    assert source.size_points() == (1512.0, 982.0) and source.origin == (0.0, 0.0)
    quartz.CGMainDisplayID = lambda: (_ for _ in ()).throw(RuntimeError("no display"))
    assert window_settle.main_display_source().display_id == 0


# ------------------------------------------------------------------ edges (pinned by mutation testing)
SHIPPED = {
    "desktop_open": "mutates", "screen_question": "reads", "terminal_command": "pure", "app_hands": "mutates",
    "ghost_workspace": "mutates", "window_placement": "mutates", "voice_memory": "pure", "desktop_close": "mutates",
    "desktop_quit": "mutates", "voice_enrollment": "pure", "visual_browser_agent": "mutates",
    "web_search_agent": "pure", "native_app_control_agent": "mutates", "google_workspace_agent": "pure",
    "mail_calendar_agent": "mutates", "spatial_awareness_agent": "mutates", "predictive_planning_agent": "pure",
    "execution_tier_router": "pure", "coordinator_agent": "pure", "goal_inference_agent": "pure",
    "memory_agent": "pure", "context_tracker_agent": "pure", "health_monitor_agent": "pure",
    "error_analyzer_agent": "pure", "pattern_recognition_agent": "pure", "ghost_watch": "mutates",
    "app_inventory_service": "pure"}


def test_every_shipped_binding_declares_its_desktop_effect_explicitly(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_AGENT_BINDINGS_PATH", str(tmp_path / "none.json"))
    declared = {aid: b.desktop for aid, b in ab.load_bindings().items()}
    assert {aid: declared.get(aid) for aid in SHIPPED} == SHIPPED
    assert all(declared[aid] in (ab.DESKTOP_PURE, ab.DESKTOP_READS, ab.DESKTOP_MUTATES) for aid in declared)


def test_a_settle_bound_under_a_second_is_kept(monkeypatch):
    from backend.core import policy_file
    monkeypatch.setattr(policy_file, "section", lambda name: {"barrier": {"settle_max_s": 0.5}})
    assert pb.settle_max_s() == 0.5


def test_a_step_with_no_settle_says_it_waited_nothing(monkeypatch):
    settles = pb.Settles([ab.DESKTOP_MUTATES], source="ring", max_s=2.0, arming=Arming())
    asyncio.run(settles.after(node(1), [node(0, {"success": True})]))
    assert settles.waited[0].waited_s == 0.0


def test_an_ordering_edge_can_name_its_step_by_goal():
    plan = DAGPlanner.build([{"goal": "open"}, {"goal": "look", "waits_for": ["open"]}], _noop)
    assert plan.nodes[1].waits_for == frozenset({"node-0"})

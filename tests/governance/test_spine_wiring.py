"""What O+V and the kernel say on the event spine, and the one name an operation has.

Cockpit spec section 9 and lock L4 (2026-12-07). ``op_events`` gives an
operation its ``o-N`` from the spine's shared counter; the orchestrator, the
phase dispatcher and the backlog store publish what happens; the cockpit's
block buffer, the supervisor's log and ``/replay`` use the same name.
"""
from __future__ import annotations

import ast
import asyncio
import json
import types
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from backend.core import event_spine as es, policy_file
from backend.core.ouroboros.battle_test.op_block_buffer import OpBlockBuffer
from backend.core.ouroboros.governance import backlog_store, op_events, replay_repl, spine_replay
from backend.core.ouroboros.governance.op_context import OperationContext, OperationPhase as P
from backend.core.ouroboros.governance.orchestrator import GovernedOrchestrator
from backend.core.ouroboros.governance.phase_dispatcher import PhaseRunnerRegistry, dispatch_pipeline
from backend.core.ouroboros.governance.phase_runner import PhaseResult, PhaseRunner
from backend.core.ouroboros.governance.risk_engine import RiskTier

REPO = Path(__file__).resolve().parents[2]
# The policy's own section first, so a key the spine comes to require is present here too;
# only the sizes and timings these tests need are their own.
S = es.parse({
    **policy_file.section("event_spine"),
    "max_events": 500, "max_age_s": 3600, "segment_events": 100, "queue_max": 256, "batch_max": 32,
    "lock_timeout_s": 2, "say_max_chars": 60, "event_max_bytes": 2000, "id_block": 4,
    "poll_min_s": 0.01, "poll_max_s": 0.05, "read_max": 500, "op_refs_max": 3, "turn_refs_max": 4,
    "reserve": {"kernel": ["finding"], "ov": ["finding", "op"]},
})
assert S is not None


@pytest.fixture
def no_spine():
    es.reset_for_tests()
    op_events.reset_for_tests()
    yield
    es.reset_for_tests()
    op_events.reset_for_tests()


@pytest.fixture
def spine(no_spine, tmp_path, monkeypatch):
    monkeypatch.setattr(es, "settings", lambda: S)
    monkeypatch.setattr(es, "directory", lambda: tmp_path / "event_spine")
    return es.attach("ov")


def events(spine):
    assert spine.flush(5)
    return list(es.read().events)


def told(spine):
    return [(e["kind"], e.get("id"), e["say"]) for e in events(spine)]


def _ctx(description="fix the flaky login test"):
    return OperationContext.create(target_files=("a.py",), description=description)


# -- one name for an operation --------------------------------------------------------------------------

def test_an_op_gets_one_reference_however_often_it_is_asked(spine):
    assert op_events.known_ref("op-a") is None
    assert op_events.ref_for("op-a") == "o-1" == op_events.ref_for("op-a") == op_events.known_ref("op-a")
    assert op_events.ref_for("op-b") == "o-2" and op_events.known_ref("op-c") is None


@pytest.mark.parametrize("op_id", ["", None, 0])
def test_an_empty_op_id_has_no_reference(spine, op_id):
    assert op_events.ref_for(op_id) is None and spine.new_id("op") == "o-1"      # and none was spent on it


def test_without_a_spine_nothing_is_named_or_published(no_spine):
    ctx = _ctx()
    assert op_events.ref_for("op-a") is None
    assert (op_events.started(ctx), op_events.phase(ctx, P.PLAN), op_events.ended(ctx)) == (False, False, False)


def test_only_the_newest_operations_are_remembered(spine):
    refs = [op_events.ref_for(f"op-{n}") for n in range(4)]
    assert refs == ["o-1", "o-2", "o-3", "o-4"]
    assert op_events.known_ref("op-0") is None and op_events.known_ref("op-1") == "o-2"
    assert op_events.ref_for("op-0") == "o-5"                           # forgotten: a new number, never an old one


def test_an_identifier_that_cannot_be_had_names_nothing_and_raises_nothing(spine, monkeypatch):
    monkeypatch.setattr(es, "new_id", lambda family: None)
    assert op_events.ref_for("op-a") is None and op_events.known_ref("op-a") is None
    assert op_events.started(_ctx()) is False
    monkeypatch.setattr(es, "new_id", lambda family: (_ for _ in ()).throw(RuntimeError("boom")))
    assert op_events.ref_for("op-a") is None and op_events.phase(_ctx(), "PLAN") is False


def test_an_op_that_could_not_be_named_takes_no_place_among_the_remembered(spine, monkeypatch):
    assert op_events.ref_for("op-a") == "o-1"
    real = es.new_id
    monkeypatch.setattr(es, "new_id", lambda family: None)
    assert [op_events.ref_for(f"op-failed-{n}") for n in range(3)] == [None, None, None]
    monkeypatch.setattr(es, "new_id", real)
    assert op_events.known_ref("op-a") == "o-1" and op_events.ref_for("op-failed-0") == "o-2"


# -- what an operation says -------------------------------------------------------------------------------

def test_an_ops_life_is_said_under_its_reference(spine):
    ctx = _ctx()
    assert op_events.started(ctx) and op_events.phase(ctx, P.CONTEXT_EXPANSION) and op_events.phase(ctx, "PLAN")
    done = ctx.advance(P.ROUTE, risk_tier=RiskTier.SAFE_AUTO).advance(P.COMPLETE, terminal_reason_code="no_op")
    assert op_events.ended(done)
    assert told(spine) == [("op.started", "o-1", "fix the flaky login test"),
                           ("op.phase", "o-1", "context expansion"), ("op.phase", "o-1", "plan"),
                           ("op.completed", "o-1", "completed: no_op")]
    first, second, _third, last = events(spine)
    assert first["data"] == {"op_id": ctx.op_id} and second["data"] == {"op_id": ctx.op_id,
                                                                         "phase": "CONTEXT_EXPANSION"}
    assert last["data"] == {"op_id": ctx.op_id, "phase": "COMPLETE", "reason": "no_op"}
    assert all(e["who"] == "O+V" and e["role"] == "ov" for e in events(spine))


@pytest.mark.parametrize("phase,reason,kind,said", [
    (P.COMPLETE, "", "op.completed", "completed"),
    (P.CANCELLED, "operator", "op.cancelled", "cancelled: operator"),
    (P.POSTMORTEM, "unhandled_pipeline_exception", "op.failed", "failed: unhandled_pipeline_exception"),
    (P.EXPIRED, "", "op.failed", "failed"),
    (P.GENERATE, "", "op.failed", "failed"),            # left in a phase that is not an ending
])
def test_how_an_op_ended_is_what_its_terminal_context_says(spine, phase, reason, kind, said):
    ctx = types.SimpleNamespace(op_id="op-a", phase=phase, terminal_reason_code=reason)
    assert op_events.ended(ctx)
    assert told(spine) == [(kind, "o-1", said)]


@pytest.mark.parametrize("raised,kind,said", [
    (asyncio.CancelledError(), "op.cancelled", "cancelled: task_cancelled"),
    (RuntimeError("boom"), "op.failed", "failed"), (KeyboardInterrupt(), "op.failed", "failed"),
])
def test_an_op_left_mid_phase_ended_as_what_is_leaving_the_pipeline_says(spine, raised, kind, said):
    assert op_events.ended(types.SimpleNamespace(op_id="op-a", phase=P.GENERATE, terminal_reason_code=""), raised)
    assert told(spine) == [(kind, "o-1", said)]


def test_a_terminal_context_outranks_what_is_being_raised(spine):
    done = types.SimpleNamespace(op_id="op-a", phase=P.COMPLETE, terminal_reason_code="landed")
    assert op_events.ended(done, asyncio.CancelledError()) and told(spine) == [("op.completed", "o-1", "completed: landed")]
    late = types.SimpleNamespace(op_id="op-b", phase=P.POSTMORTEM, terminal_reason_code="verify_red")
    assert op_events.ended(late, asyncio.CancelledError())
    assert told(spine)[1] == ("op.failed", "o-2", "failed: verify_red")       # it had already ended
    expired = types.SimpleNamespace(op_id="op-c", phase=P.EXPIRED, terminal_reason_code="")
    assert op_events.ended(expired, asyncio.CancelledError()) and told(spine)[2] == ("op.failed", "o-3", "failed")


def test_an_op_with_no_description_still_says_it_started(spine):
    assert op_events.started(types.SimpleNamespace(op_id="op-a", description="  "))
    assert told(spine) == [("op.started", "o-1", "an operation with no description")]


def test_a_context_that_is_not_one_publishes_nothing_and_raises_nothing(spine):
    assert (op_events.started(None), op_events.phase(object(), None), op_events.ended(7)) == (False, False, False)
    assert events(spine) == []


# -- the engine's own seams ---------------------------------------------------------------------------------

CHAIN = (P.CLASSIFY, P.ROUTE, P.GENERATE)


def _runner(phase, nxt, fail=False):
    class _Step(PhaseRunner):
        async def run(self, ctx):
            if fail:
                raise RuntimeError("the runner broke")
            if nxt is None:
                return PhaseResult(next_ctx=ctx, next_phase=None, status="ok")
            kw = {"risk_tier": RiskTier.SAFE_AUTO} if nxt is P.ROUTE else {}
            return PhaseResult(next_ctx=ctx.advance(nxt, **kw), next_phase=nxt, status="ok")
    _Step.phase = phase
    return _Step


def _registry(fail_at=None):
    reg = PhaseRunnerRegistry()
    for i, phase in enumerate(CHAIN):
        nxt = CHAIN[i + 1] if i + 1 < len(CHAIN) else None
        reg.register(phase, lambda o, s, p, c, _cls=_runner(phase, nxt, phase is fail_at): _cls())
    return reg


def _fake():
    fake = types.SimpleNamespace(
        _stack=types.SimpleNamespace(comm=types.SimpleNamespace(emit_postmortem=AsyncMock())),
        _record_ledger=AsyncMock(), _maybe_complete_mode_veto=AsyncMock(return_value=None),
        _maybe_complete_cosmetic_candidate=AsyncMock(return_value=None),
        _prune_cosmetic_siblings=AsyncMock(side_effect=lambda ctx, gen: gen),
        _is_cancel_requested=lambda *a, **k: False)
    return fake


def test_the_dispatcher_says_each_phase_before_it_runs(spine):
    ctx = _ctx()
    asyncio.run(dispatch_pipeline(_fake(), None, ctx, registry=_registry()))
    assert told(spine) == [("op.phase", "o-1", "classify"), ("op.phase", "o-1", "route"),
                           ("op.phase", "o-1", "generate")]


def test_a_phase_that_raises_was_still_said(spine):
    with pytest.raises(RuntimeError, match="the runner broke"):
        asyncio.run(dispatch_pipeline(_fake(), None, _ctx(), registry=_registry(fail_at=P.ROUTE)))
    assert [said for _k, _i, said in told(spine)] == ["classify", "route"]


def test_a_dispatch_without_a_spine_runs_as_before(no_spine):
    done = asyncio.run(dispatch_pipeline(_fake(), None, _ctx(), registry=_registry()))
    assert done.phase is P.GENERATE


def _run(pipeline):
    fake = _fake()
    fake._run_pipeline = pipeline
    return asyncio.run(GovernedOrchestrator.run.__get__(fake)(_ctx()))


def test_run_says_the_start_and_the_end_of_an_op(spine):
    async def pipeline(ctx):
        return ctx.advance(P.ROUTE, risk_tier=RiskTier.SAFE_AUTO).advance(P.COMPLETE, terminal_reason_code="landed")
    _run(pipeline)
    assert told(spine) == [("op.started", "o-1", "fix the flaky login test"),
                           ("op.completed", "o-1", "completed: landed")]


def test_run_says_an_op_that_blew_up_failed(spine):
    async def pipeline(ctx):
        raise RuntimeError("boom")
    done = _run(pipeline)
    assert done.phase is P.POSTMORTEM
    assert told(spine) == [("op.started", "o-1", "fix the flaky login test"),
                           ("op.failed", "o-1", "failed: unhandled_pipeline_exception")]


def test_run_says_a_cancelled_op_ended_even_though_the_cancel_passes_through(spine):
    async def pipeline(ctx):
        raise asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        _run(pipeline)
    assert told(spine)[1:] == [("op.cancelled", "o-1", "cancelled: task_cancelled")]


def test_reporting_that_breaks_never_fails_the_op(spine, monkeypatch):
    monkeypatch.setattr(es, "publish", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("spine down")))

    async def pipeline(ctx):
        return ctx.advance(P.ROUTE, risk_tier=RiskTier.SAFE_AUTO).advance(P.COMPLETE)
    assert _run(pipeline).phase is P.COMPLETE
    assert asyncio.run(dispatch_pipeline(_fake(), None, _ctx(), registry=_registry())).phase is P.GENERATE


def _calls(path, function):
    tree = ast.parse((REPO / path).read_text())
    found = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == function]
    assert len(found) == 1, function
    return [ast.unparse(n.func) for n in ast.walk(found[0]) if isinstance(n, ast.Call)]


def test_both_processes_attach_at_boot_off_the_loop():
    kernel = _calls("unified_supervisor.py", "_attach_event_spine")
    assert "event_spine.attach" in kernel and "event_spine.follow_into_log" in kernel
    assert "asyncio.to_thread" in _calls("unified_supervisor.py", "_start_log_stream")
    assert "_start_log_stream" in _calls("unified_supervisor.py", "async_main")
    harness = "backend/core/ouroboros/battle_test/harness.py"
    assert "event_spine.attach" in _calls(harness, "_attach_event_spine")
    assert "event_spine.follow_into_log" not in _calls(harness, "_attach_event_spine")     # one log: the kernel's
    assert "asyncio.to_thread" in _calls(harness, "_boot_then_settle")
    source = (REPO / "unified_supervisor.py").read_text()
    assert source.index("configure_context_logging()\n        await asyncio.to_thread(_attach_event_spine)") > 0


def test_the_boot_seams_name_roles_the_policy_knows():
    shipped = es.parse(policy_file.section("event_spine"))
    for path in ("unified_supervisor.py", "backend/core/ouroboros/battle_test/harness.py"):
        tree = ast.parse((REPO / path).read_text())
        roles = [n.args[0].value for n in ast.walk(tree) if isinstance(n, ast.Call)
                 and ast.unparse(n.func) == "event_spine.attach"]
        assert len(roles) == 1 and roles[0] in shipped.who and roles[0] in shipped.reserve


# -- the cockpit's block has the same name ----------------------------------------------------------------------

def test_the_cockpits_block_takes_the_spines_reference(spine):
    assert op_events.ref_for("op-early") == "o-1"                       # the engine named one before the cockpit saw any
    buffer = OpBlockBuffer(capacity=10)
    assert buffer.start_op("op-a").ref == "o-2" == op_events.known_ref("op-a")
    assert buffer.start_op("op-early").ref == "o-1" and buffer.start_op("op-a").ref == "o-2"   # still buffering


def test_an_op_that_writes_again_after_its_block_closed_gets_another_shared_number(spine):
    buffer = OpBlockBuffer(capacity=10)
    assert buffer.start_op("op-a").ref == "o-1"
    buffer.commit("op-a", "done")
    again = buffer.start_op("op-a")
    assert again.ref == "o-2" and op_events.ref_for("op-b") == "o-3"     # from the same counter: never a clash
    assert buffer.start_op("op-b").ref == "o-3"


def test_without_a_spine_a_block_is_named_by_its_op_id_never_a_number_of_its_own(no_spine):
    buffer = OpBlockBuffer(capacity=10)
    assert [buffer.start_op(f"op-{n}").ref for n in range(3)] == ["op-0", "op-1", "op-2"]


def test_when_the_spine_stops_answering_no_o_number_is_invented(spine, monkeypatch):
    """The spine's counter is the only minter of o- numbers: one invented
    here would be the number the engine gives the next operation."""
    assert [op_events.ref_for(f"op-{n}") for n in range(3)] == ["o-1", "o-2", "o-3"]    # named before any block
    buffer = OpBlockBuffer(capacity=10)
    assert buffer.start_op("op-new").ref == "o-4"
    monkeypatch.setattr(op_events, "ref_for", lambda op_id: None)       # the spine stops answering
    assert buffer.start_op("op-later").ref == "op-later"
    assert op_events.known_ref("op-later") is None and es.new_id("op") == "o-5"    # o-5 still the engine's to give


def test_a_spine_that_stops_answering_never_shows_a_reference_twice(spine, monkeypatch):
    buffer = OpBlockBuffer(capacity=10)
    assert buffer.start_op("op-a").ref == "o-1" and buffer.start_op("op-b").ref == "o-2"
    monkeypatch.setattr(op_events, "ref_for", lambda op_id: None)
    assert buffer.start_op("op-c").ref == "op-c"
    monkeypatch.setattr(op_events, "ref_for", lambda op_id: "o-2")      # the spine, back, says a number now taken
    monkeypatch.setattr(es, "new_id", lambda family: "o-1")             # ... and then another taken one
    assert buffer.start_op("op-d").ref == "op-d"
    monkeypatch.setattr(op_events, "ref_for", lambda op_id: (_ for _ in ()).throw(RuntimeError("boom")))
    assert buffer.start_op("op-e").ref == "op-e"
    assert len({b.ref for b in buffer.list_recent()}) == len(buffer.list_recent()) == 5   # five blocks, five names


# -- the backlog --------------------------------------------------------------------------------------------------

def _entry(task_id, description="tidy the imports", **more):
    return {"task_id": task_id, "description": description, "source": "operator", "status": "pending", **more}


def test_filing_and_taking_a_goal_are_said_once_each(spine, tmp_path):
    path = tmp_path / "backlog.json"
    assert backlog_store.append(path, _entry("t1")) and backlog_store.append(path, _entry("t2", "fix the mic"))
    assert op_events.ref_for("op-9") == "o-1"
    assert backlog_store.mark_taken(path, "t1", op_id="op-9", verdict="enqueued")
    assert backlog_store.mark_taken(path, "t2", op_id="op-unknown", verdict="enqueued")
    assert backlog_store.mark_taken(path, "t1", op_id="op-9", verdict="enqueued")          # again: taken already
    got = events(spine)
    assert [(e["kind"], e["say"], e.get("refs")) for e in got] == [
        ("backlog.filed", "tidy the imports", None), ("backlog.filed", "fix the mic", None),
        ("backlog.taken", "tidy the imports", ["o-1"]), ("backlog.taken", "fix the mic", None)]
    assert got[0]["data"] == {"task_id": "t1", "source": "operator"}
    assert got[2]["data"] == {"task_id": "t1", "source": "operator", "op_id": "op-9"}
    assert "id" not in got[0]


def test_any_writer_through_update_is_announced(spine, tmp_path):
    path = tmp_path / "backlog.json"

    def file_two_and_take_one(entries):
        entries.extend([_entry("t1"), _entry("t2", status="in_progress", op_id="op-1"), "junk", {"no": "task id"}])
    assert backlog_store.update(path, file_two_and_take_one)[0]
    assert [(e["kind"], e["data"]["task_id"]) for e in events(spine)] == [
        ("backlog.filed", "t1"), ("backlog.filed", "t2"), ("backlog.taken", "t2")]


def test_a_write_that_changes_nothing_or_only_other_fields_says_nothing(spine, tmp_path):
    path = tmp_path / "backlog.json"
    backlog_store.append(path, _entry("t1"))
    backlog_store.update(path, lambda entries: None)
    backlog_store.update(path, lambda entries: entries[0].update(priority=3))
    backlog_store.update(path, lambda entries: entries.clear())
    assert [e["kind"] for e in events(spine)] == ["backlog.filed"]


def test_an_entry_with_no_description_is_said_by_its_task_id(spine, tmp_path):
    backlog_store.append(tmp_path / "backlog.json", {"task_id": "t7"})
    assert [(e["say"], e["data"]) for e in events(spine)] == [("t7", {"task_id": "t7", "source": ""})]


def test_the_backlog_is_written_whether_or_not_it_can_be_announced(spine, tmp_path, monkeypatch):
    monkeypatch.setattr(es, "publish", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("spine down")))
    path = tmp_path / "backlog.json"
    assert backlog_store.append(path, _entry("t1")) is True
    assert json.loads(path.read_text())[0]["task_id"] == "t1"


def test_a_change_that_could_not_be_written_is_not_announced(spine, tmp_path, monkeypatch):
    from backend.core.ouroboros.governance import durable_io
    monkeypatch.setattr(durable_io, "atomic_write_text", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    assert backlog_store.append(tmp_path / "backlog.json", _entry("t1")) is False
    assert events(spine) == []


def test_without_a_spine_the_backlog_works_as_before(no_spine, tmp_path):
    path = tmp_path / "backlog.json"
    assert backlog_store.append(path, _entry("t1")) and backlog_store.mark_taken(path, "t1", op_id="o", verdict="v")


def test_one_view_of_the_backlog_for_every_surface(tmp_path):
    path = tmp_path / "backlog.json"
    assert backlog_store.view(path) == {"pending": 0, "in_progress": 0, "waiting": []}
    path.write_text(json.dumps([_entry("t1"), _entry("t2", status="in_progress"), {"task_id": "t3"},
                                _entry("t4", status="done"), "junk", 5]))
    seen = backlog_store.view(path)
    assert seen["pending"] == 2 and seen["in_progress"] == 1
    assert [e["task_id"] for e in seen["waiting"]] == ["t1", "t3"]


@pytest.mark.parametrize("content", ["{half", '{"a": 1}', "", "null"])
def test_viewing_an_unreadable_backlog_reads_only(tmp_path, content):
    path = tmp_path / "backlog.json"
    path.write_text(content)
    assert backlog_store.view(path) == {"pending": 0, "in_progress": 0, "waiting": []}
    assert path.read_text() == content and sorted(p.name for p in tmp_path.iterdir()) == ["backlog.json"]


# -- /replay <id> ----------------------------------------------------------------------------------------------

def test_replay_of_an_identifier_tells_its_whole_story(spine):
    ctx = _ctx()
    op_events.started(ctx), op_events.phase(ctx, "PLAN")
    es.publish("finding.opened", "the login test went red", id=spine.new_id("finding"), who="tests", refs=["o-1"])
    op_events.started(_ctx("another op"))
    assert spine.flush(5)
    answer = replay_repl.dispatch_replay_command("/replay o-1")
    lines = answer.text.splitlines()
    assert answer.ok and answer.matched and lines[0] == "  o-1: 3 event(s)"
    assert [line.split("  ", 3)[-1] for line in lines[1:]] == [
        "O+V     o-1 fix the flaky login test", "O+V     o-1 plan", "tests   f-1 the login test went red · o-1"]
    assert all(line.split()[0].replace(":", "").isdigit() and len(line.split()[0]) == 8 for line in lines[1:])
    assert "another op" not in answer.text


def test_replay_of_something_never_kept_says_so(spine):
    answer = replay_repl.dispatch_replay_command("/replay i-40")
    assert answer.ok and "nothing is kept about it" in answer.text and "i-40" in answer.text


def test_replay_reads_only(spine, tmp_path):
    replay_repl.dispatch_replay_command("/replay o-1")
    assert events(spine) == [] and spine.new_id("op") == "o-1"


@pytest.mark.parametrize("line", ["/replay o-1 extra", "/replay O-1", "/replay o-0", "/replay t-4"])
def test_only_one_well_formed_identifier_is_a_spine_replay(spine, monkeypatch, line):
    asked = []
    monkeypatch.setattr(spine_replay, "answer", lambda ref: asked.append(ref) or (True, "the spine answered"))
    answer = replay_repl.dispatch_replay_command(line)
    assert answer.ok is False and asked == [] and "the spine answered" not in answer.text


def test_the_session_browser_still_answers(spine):
    assert replay_repl.dispatch_replay_command("/replay help").ok
    assert "/replay <id>" in replay_repl.dispatch_replay_command("/replay help").text
    assert replay_repl.dispatch_replay_command("/replay show").ok is False
    assert "argument required" in replay_repl.dispatch_replay_command("/replay show").text
    assert replay_repl.dispatch_replay_command("not a replay").matched is False


def test_a_ring_that_cannot_be_read_is_an_answer_not_a_crash(spine, monkeypatch):
    monkeypatch.setattr(es, "find", lambda ref: (_ for _ in ()).throw(OSError("disk")))
    answer = replay_repl.dispatch_replay_command("/replay o-1")
    assert answer.ok is False and "could not be read" in answer.text


def test_an_event_is_shown_at_its_own_local_time():
    import time as _time
    at = 1765130000.0
    shown = spine_replay.render("o-1", [{"at": at, "who": "O+V", "id": "o-1", "say": "plan"}]).splitlines()[1]
    assert shown == f"    {_time.strftime('%H:%M:%S', _time.localtime(at))}  O+V     o-1 plan"


def test_an_event_without_a_time_is_still_shown():
    assert spine_replay.render("o-1", [{"who": "O+V", "id": "o-1", "say": "plan"}]) == (
        "  o-1: 1 event(s)\n    --:--:--  O+V     o-1 plan")

"""What an operation did on the way, said on the event spine as the cockpit's fold reads it.

Cockpit spec sections 2.1, 4.1 and 9. ``op_events.tool`` / ``diff`` / ``undone``
and the outcome an ending carries are folded here beside the golden session's
own events (``tests/ui/golden/cockpit_session.jsonl``): the same op must come
out the same. Nothing here runs a process or leaves its temp folder.
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import types
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from backend.core import event_spine as es, policy_file
from backend.core.ouroboros.battle_test import undo_command
from backend.core.ouroboros.governance import op_events, proactive_mode, sense_provenance, sense_registry
from backend.core.ouroboros.governance import tool_executor as te
from backend.core.ouroboros.governance.change_engine import ChangeEngine, ChangeRequest
from backend.core.ouroboros.governance.ledger import OperationLedger
from backend.core.ouroboros.governance.op_context import OperationContext, OperationPhase as P
from backend.core.ouroboros.governance.orchestrator import GovernedOrchestrator
from backend.core.ouroboros.governance.risk_engine import ChangeType, OperationProfile, RiskTier
from backend.core.ouroboros.ui import cockpit_blocks
from backend.core.ouroboros.ui.cockpit_render import relative_paths
from backend.core.ouroboros.ui.cockpit_view_model import CockpitViewModel, fold

REPO = Path(__file__).resolve().parents[2]
GOLDEN = REPO / "tests" / "ui" / "golden" / "cockpit_session.jsonl"
ROOT, HOME = "/repo/jarvis", "/home/example"                  # the golden session's own
COMMIT = "1a2b3c4d5e6f70"                                     # ... and the commit its o-85 landed as
# The policy's own section, sentence and event sizes included (the golden sentences must fit as
# they do when shipped); only the ring's sizes and timings are these tests' own.
POLICY = {
    **policy_file.section("event_spine"),
    "max_events": 500, "max_age_s": 3600, "segment_events": 100, "queue_max": 256, "batch_max": 32,
    "lock_timeout_s": 2, "id_block": 4, "poll_min_s": 0.01, "poll_max_s": 0.05, "read_max": 500,
    "op_refs_max": 3, "turn_refs_max": 4, "reserve": {"kernel": ["finding"], "ov": ["finding", "op"]},
}
S = es.parse(POLICY)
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


def golden(ref):
    """The golden session's events about the op *ref*."""
    lines = GOLDEN.read_text(encoding="utf-8").splitlines()
    return [event for event in map(json.loads, filter(None, lines)) if event.get("id") == ref]


def view(batch, ref="o-1"):
    """The op *ref* as the cockpit folds *batch*."""
    return fold(CockpitViewModel(repo_root=ROOT, home=HOME), batch).op(ref)


def begun(op_id="op-a", **more):
    ctx = types.SimpleNamespace(op_id=op_id, description="drop the stale binary warning", **more)
    assert op_events.started(ctx)
    return ctx


def done(op_id="op-a", phase=P.COMPLETE, reason="", **more):
    return types.SimpleNamespace(op_id=op_id, phase=phase, terminal_reason_code=reason, **more)


# -- a tool call --------------------------------------------------------------------------------------------

def test_a_tool_call_folds_to_the_golden_sessions_own(spine):
    begun("op-0082")
    assert op_events.tool("op-0082", "read_file", "/repo/jarvis/backend/core/redaction.py", duration_s=0.1,
                          out_lines=312, exit_code=0, ref="t-41")
    assert op_events.tool("op-0082", "bash", "python -m pytest tests/core/test_redaction.py -q", duration_s=7.9,
                          out_lines=40, exit_code=1, ref="t-42")
    mine, theirs = view(events(spine)), view(golden("o-82"), "o-82")
    assert mine.tools == theirs.tools and mine.tool_count == theirs.tool_count == 2


def test_the_tool_loop_says_what_a_call_was_aimed_at_and_never_what_it_wrote_or_read(spine):
    begun()
    call = te.ToolCall(name="write_file", arguments={"content": "BODY = 'of the file'\n", "path": "backend/x.py"})
    te._say_tool_call("op-a", call, te.ToolResult(tool_call=call, output="line one\nline two\n"), 1_500_000_000)
    said = events(spine)[-1]
    assert (said["kind"], said["id"], said["say"]) == ("op.tool", "o-1", "Write(backend/x.py)")
    assert said["data"] == {"op_id": "op-a", "tool": "write_file", "out_lines": 2, "duration_s": 1.5}
    assert "BODY" not in json.dumps(said) and "line one" not in json.dumps(said)


@pytest.mark.parametrize("name,arguments,said", [
    ("run_tests", {"paths": ["tests/a.py", "tests/b.py"]}, "Test(tests/a.py tests/b.py)"),
    ("mcp_slack_post_message", {"text": "hello"}, "McpSlackPostMessage()"),       # no manifest: its name alone
    ("code_explore", {"snippet": "print(open('x.py').read())"}, "CodeExplore()"),  # ... and no descriptor
    ("edit_file", {"new_text": "x = 1"}, "Update(file)"),                         # its path was not given
])
def test_a_call_is_worded_by_the_cockpits_own_descriptor_of_the_tool(spine, name, arguments, said):
    begun()
    call = te.ToolCall(name=name, arguments=arguments)
    te._say_tool_call("op-a", call, te.ToolResult(tool_call=call, output=""), 0)
    assert events(spine)[-1]["say"] == said and events(spine)[-1]["data"]["out_lines"] == 0


def test_a_secret_in_a_command_is_scrubbed_and_a_long_command_is_cut(spine):
    begun()
    key = "sk-ant-" + "a1B2c3D4" * 4
    assert op_events.tool("op-a", "bash", f"curl -H 'x-api-key: {key}' https://example.invalid" + " --verbose" * 4000)
    said = events(spine)[-1]
    assert key not in json.dumps(said) and "a1B2c3D4" not in said["say"] and said["say"].startswith("Bash(curl")
    assert len(said["say"]) <= S.say_max_chars and "data_left_out" not in said


def test_a_tool_loop_busier_than_the_queue_loses_events_that_are_counted(no_spine, tmp_path, monkeypatch):
    held = es.Spine("ov", es.parse({**POLICY, "queue_max": 3}), tmp_path / "event_spine")   # no writer yet
    monkeypatch.setattr(es, "_spine", held)
    begun()
    assert [op_events.tool("op-a", "bash", f"echo {n}") for n in range(5)] == [True, True, False, False, False]
    assert (held.stats()["pending"], held.stats()["dropped"]) == (3, 3)


# -- a written change -------------------------------------------------------------------------------------

def test_a_written_change_folds_to_the_golden_sessions_own_with_its_path_made_relative(spine):
    begun("op-0085")
    path = "backend/core/ouroboros/battle_test/daemon_provenance.py"
    assert op_events.diff("op-0085", path, 1, 1, ref="d-7")
    (mine,), (theirs,) = view(events(spine)).diffs, view(golden("o-85"), "o-85").diffs
    assert mine == dataclasses.replace(theirs, say=relative_paths(theirs.say, ROOT, HOME))
    assert mine.say == cockpit_blocks.diff_summary(path, 1, 1)


def _engine(tmp_path):
    return ChangeEngine(project_root=tmp_path, ledger=OperationLedger(storage_dir=tmp_path / "ledger"))


def _request(target, content, op_id):
    profile = OperationProfile(files_affected=[target], change_type=ChangeType.MODIFY, blast_radius=1,
                               crosses_repo_boundary=False, touches_security_surface=False,
                               touches_supervisor=False, test_scope_confidence=1.0)
    return ChangeRequest(goal="say the change", target_file=target, proposed_content=content, profile=profile,
                         op_id=op_id)


def test_the_change_engine_says_a_change_it_wrote_as_counts_and_a_path_under_its_root(spine, tmp_path):
    begun()
    (tmp_path / "src").mkdir()
    target = tmp_path / "src" / "app.py"
    target.write_text("x = 0\n", encoding="utf-8")
    assert asyncio.run(_engine(tmp_path).execute(_request(target, "x = 1\ny = 2\n", "op-a"))).success
    (said,) = [event for event in events(spine) if event["kind"] == "op.diff"]
    assert set(said["data"]) == {"op_id", "path", "added", "removed"} and said["data"]["path"] == "src/app.py"
    assert said["data"]["removed"] == 1 and said["data"]["added"] >= 2 and "y = 2" not in json.dumps(said)


def test_the_lines_are_counted_as_a_unified_diff_marks_them(spine, tmp_path):
    begun()
    engine = types.SimpleNamespace(_effective_write_root=lambda root: tmp_path)
    ChangeEngine._count_and_say(engine, None, "op-a", tmp_path / "pkg" / "m.py", "a\nb\nc\n", "a\nB\nc\nd\n")
    said = events(spine)[-1]
    assert said["data"] == {"op_id": "op-a", "path": "pkg/m.py", "added": 2, "removed": 1}
    assert said["say"] == "Updated pkg/m.py with 2 additions and 1 removal"


def test_a_file_of_a_multi_file_change_is_said_for_its_operation_and_a_stranger_is_not_counted(spine, tmp_path):
    begun()
    counted = []
    engine = types.SimpleNamespace(_count_and_say=lambda *given: counted.append(given[1]))

    async def write(op_id):
        ChangeEngine._say_written(engine, types.SimpleNamespace(write_root=None), op_id, tmp_path / "m.py", "", "x\n")
    asyncio.run(write("op-a::01"))                  # returns once the worker thread is done
    asyncio.run(write("op-stranger::00"))
    assert counted == ["op-a"]


# -- how it ended -----------------------------------------------------------------------------------------

def _ended_as(op):
    return (op.state, op.reason, op.outcome, op.commit, op.tokens_in, op.tokens_out)


def test_a_landing_folds_to_the_golden_sessions_own_but_for_the_hold_nothing_knows_yet(spine):
    begun("op-0085")
    op_events.landed("op-0085", COMMIT)
    tokens = types.SimpleNamespace(total_input_tokens=12100, total_output_tokens=3400)
    assert op_events.ended(done("op-0085", generation=tokens))
    mine, theirs = view(events(spine)), view(golden("o-85"), "o-85")
    assert _ended_as(mine) == _ended_as(theirs) == ("completed", "", "landed", COMMIT, 12100, 3400)
    assert theirs.held_for_restart and not mine.held_for_restart
    assert cockpit_blocks.outcome_text(mine) == "landed 1a2b3c4d5e"


def test_a_veto_is_said_with_its_rung(spine):
    begun()
    op_events.vetoed("op-a", "observe")
    assert op_events.ended(done(reason="no_op_mode_veto"))
    assert events(spine)[-1]["data"] == {"op_id": "op-a", "phase": "COMPLETE", "reason": "no_op_mode_veto",
                                         "outcome": "vetoed", "rung": "observe"}
    assert cockpit_blocks.outcome_text(view(events(spine))) == "not allowed in observe"


def test_an_op_that_landed_and_then_failed_ended_as_a_failure(spine):
    begun()
    op_events.landed("op-a", COMMIT)
    assert op_events.ended(done(phase=P.POSTMORTEM, reason="verify_red"))
    assert events(spine)[-1]["data"] == {"op_id": "op-a", "phase": "POSTMORTEM", "reason": "verify_red"}


@pytest.mark.parametrize("commit", ["", "   ", None])
@pytest.mark.parametrize("generation", [None, types.SimpleNamespace(total_input_tokens=0, total_output_tokens=0),
                                        types.SimpleNamespace(total_input_tokens="12", total_output_tokens=True)])
def test_what_nobody_knew_is_not_said(spine, commit, generation):
    begun()
    op_events.landed("op-a", commit)
    assert op_events.ended(done(generation=generation))
    assert events(spine)[-1]["data"] == {"op_id": "op-a", "phase": "COMPLETE", "reason": ""}


@pytest.mark.parametrize("promo,said", [
    (None, {"outcome": "landed", "commit": COMMIT}),
    (types.SimpleNamespace(attempted=True, promoted=True, shas=("feedfacecafe0123",)),
     {"outcome": "landed", "commit": COMMIT}),
    (types.SimpleNamespace(attempted=True, promoted=False, shas=()), {}),       # refused: nothing landed
])
def test_the_orchestrator_notes_a_durable_landing_for_the_ops_ending(spine, promo, said):
    comm = types.SimpleNamespace(emit_decision=AsyncMock(), emit_postmortem=AsyncMock())
    fake = types.SimpleNamespace(_stack=types.SimpleNamespace(comm=comm),
                                 _terminal_durability=GovernedOrchestrator._terminal_durability)
    asyncio.run(GovernedOrchestrator._announce_verified_outcome(fake, begun(), COMMIT, promo))
    assert op_events.ended(done())
    assert events(spine)[-1]["data"] == {"op_id": "op-a", "phase": "COMPLETE", "reason": "", **said}


def test_the_orchestrator_notes_the_rung_that_refused_an_op(spine, monkeypatch):
    refused = proactive_mode.MutationVerdict(False, "observe", "the dial is at observe")
    monkeypatch.setattr(proactive_mode, "phase_permitted", lambda phase: refused)
    ctx = OperationContext.create(target_files=("a.py",), description="fix it").advance(
        P.ROUTE, risk_tier=RiskTier.SAFE_AUTO)
    assert op_events.started(ctx)
    fake = types.SimpleNamespace(_record_mode_veto=AsyncMock())
    ended = asyncio.run(GovernedOrchestrator._maybe_complete_mode_veto(fake, ctx, "GENERATE"))
    assert op_events.ended(ended)
    assert events(spine)[-1]["data"] == {"op_id": ctx.op_id, "phase": "COMPLETE", "reason": "no_op_mode_veto",
                                         "outcome": "vetoed", "rung": "observe"}


# -- a landing taken back ---------------------------------------------------------------------------------

def test_an_undo_folds_to_the_golden_sessions_own(spine):
    begun("op-0085")
    op_events.landed("op-0085", COMMIT)
    assert op_events.ended(done("op-0085"))
    why = "Hands' click success fell from 98% to 91%"
    assert op_events.undone(COMMIT + "0" * 26, f"  {why}\n")                      # the commit's whole name
    last = events(spine)[-1]
    assert (last["kind"], last["id"], last["say"], last["data"]) == ("op.undone", "o-1", why,
                                                                      {"op_id": "op-0085", "reason": why})
    mine, theirs = view(events(spine)), view(golden("o-85"), "o-85")
    assert mine.undone_why == theirs.undone_why == why and mine.outcome == theirs.outcome == "landed"


def test_a_landing_is_known_by_the_name_it_was_promoted_under(spine):
    begun()
    op_events.landed("op-a", COMMIT, ("feedfacecafe0123",))
    assert op_events.undone("feedfacecafe0123", "taken back") and events(spine)[-1]["id"] == "o-1"


@pytest.mark.parametrize("commit,why", [("feedfacecafe0123", "why"), ("1a2b", "why"), ("", "why"), (None, "why"),
                                        (COMMIT, "  ")])
def test_a_commit_no_operation_here_landed_or_an_undo_with_no_reason_says_nothing(spine, commit, why):
    begun()
    op_events.landed("op-a", COMMIT)
    assert op_events.undone(commit, why) is False
    assert [event["kind"] for event in events(spine)] == ["op.started"]


def _plan(*shas):
    targets = tuple(undo_command.UndoTarget(sha=sha, short_sha=sha[:10], subject="a landing", is_ov=True)
                    for sha in shas)
    return undo_command.UndoPlan(mode="revert", requested_n=len(shas), targets=targets)


def test_an_undo_says_each_landing_it_took_back_only_once_it_has(spine):
    begun()
    op_events.landed("op-a", COMMIT)
    plan = _plan(COMMIT + "0" * 26, "feedfacecafe0123" + "0" * 24)
    undo_command._say_undone(plan, undo_command.UndoResult(executed=False, mode="revert", error="git refused"))
    assert [event["kind"] for event in events(spine)] == ["op.started"]
    undo_command._say_undone(plan, undo_command.UndoResult(executed=True, mode="revert", n_reverted=2))
    assert [(e["kind"], e["id"], e["say"]) for e in events(spine)][1:] == [
        ("op.undone", "o-1", "taken back by the operator (/undo 2)")]


# -- who an op is said by ---------------------------------------------------------------------------------

def test_an_op_a_sense_proposed_is_said_under_that_senses_name(spine):
    carried = json.dumps({sense_provenance.EVIDENCE_KEY: {"sense_id": " Body "}})
    ctx = OperationContext.create(target_files=("a.py",), description="fix it", intake_evidence_json=carried)
    assert op_events.started(ctx) and op_events.phase(ctx, P.PLAN)
    first, second = events(spine)
    (theirs,) = [event for event in golden("o-85") if event["kind"] == "op.started"]
    assert first["who"] == "body" == sense_registry.canonical(theirs["who"], sense_registry.declared_ids())
    assert second["who"] == "O+V"


@pytest.mark.parametrize("evidence", [None, {}, "body", {"sense_provenance": "body"}, {"sense_provenance": {}},
                                      {"sense_provenance": {"sense_id": "smell"}}])
def test_an_op_no_declared_sense_proposed_is_said_as_o_and_vs_own(spine, evidence):
    begun(intake_evidence=evidence)
    assert events(spine)[0]["who"] == "O+V"


# -- only for an op that began here, and never raised --------------------------------------------------------

def test_an_op_that_never_began_here_says_nothing_of_what_it_did(spine):
    assert op_events.ref_for("op-named") == "o-1"                       # named (a block buffer asks), never begun
    op_events.landed("op-named", COMMIT)
    assert (op_events.tool("op-named", "bash", "ls"), op_events.diff("op-named", "a.py", 1, 0),
            op_events.undone(COMMIT, "why")) == (False, False, False)
    assert events(spine) == []


def test_only_the_remembered_operations_are_kept(spine):
    for n in range(5):
        begun(f"op-{n}")
        op_events.landed(f"op-{n}", f"{n}a2b3c4d5e6f70")
    assert len(op_events._begun) == S.op_refs_max == 3
    assert op_events.undone("0a2b3c4d5e6f70", "why") is False and op_events.undone("4a2b3c4d5e6f70", "why")


def test_without_a_spine_nothing_is_said_and_nothing_raises(no_spine):
    op_events.started(types.SimpleNamespace(op_id="op-a", description="fix it"))
    op_events.landed("op-a", COMMIT)
    op_events.vetoed("op-a", "observe")
    assert (op_events.tool("op-a", "bash", "ls"), op_events.diff("op-a", "a.py", 1, 0),
            op_events.undone(COMMIT, "why")) == (False, False, False)
    call = te.ToolCall(name="bash", arguments={"command": "ls"})
    assert te._say_tool_call("op-a", call, te.ToolResult(tool_call=call, output="a\n"), 5) is None
    assert undo_command._say_undone(_plan(COMMIT), undo_command.UndoResult(executed=True)) is None
    assert op_events._begun == {}


def test_reporting_that_breaks_is_never_raised_into_the_work(spine, monkeypatch):
    begun()
    op_events.landed("op-a", COMMIT, object())
    assert (op_events.tool("op-a", object(), object(), duration_s="?"), op_events.diff("op-a", "a.py", "many", None),
            op_events.diff("op-a", None, 1, 1)) == (False, False, False)
    assert te._say_tool_call("op-a", None, None, 0) is None and op_events.vetoed(object(), object()) is None
    assert undo_command._say_undone(None, types.SimpleNamespace(executed=True)) is None
    monkeypatch.setattr(es, "publish", lambda *given, **named: (_ for _ in ()).throw(RuntimeError("spine down")))
    assert (op_events.tool("op-a", "bash", "ls"), op_events.diff("op-a", "a.py", 1, 0),
            op_events.undone(COMMIT, "why")) == (False, False, False)


def test_each_hot_path_says_it_with_one_call():
    governance = REPO / "backend" / "core" / "ouroboros" / "governance"
    loop = (governance / "tool_executor.py").read_text(encoding="utf-8")
    engine = (governance / "change_engine.py").read_text(encoding="utf-8")
    written = "    await self._announce_written(request, op_id, target, rollback.original_content, signed_content)\n"
    assert loop.count("    _say_tool_call(op_id, tc, tool_result, ended_ns - started_ns)\n") == 1
    assert engine.count(written) == 1 and engine.count("    self._say_written(request, op_id, target, before, after)\n") == 1


def test_an_operations_name_outlives_the_run_that_gave_it(spine, monkeypatch):
    ctx = types.SimpleNamespace(op_id="op-long-ago", description="a change")
    assert op_events.started(ctx)
    ref = op_events.known_ref("op-long-ago")
    monkeypatch.setattr(es, "find", lambda _ref: pytest.fail("read the journal for a name it knew"))
    assert op_events.op_id_of(ref) == "op-long-ago"


def test_after_a_restart_the_journal_still_says_which_operation(spine, monkeypatch):
    assert op_events.started(types.SimpleNamespace(op_id="op-long-ago", description="a change"))
    ref = op_events.known_ref("op-long-ago")
    assert es.publish("op.phase", "another", id="o-900", refs=[ref], data={"op_id": "op-other"})
    events(spine)
    op_events.reset_for_tests()                                       # what this process remembered is gone
    assert op_events.known_ref("op-long-ago") is None and op_events.op_id_of(ref) == "op-long-ago"
    from backend.core.ouroboros.governance import why_engine
    assert why_engine.op_of(ref) == "op-long-ago"
    assert why_engine._resolve_ref(ref)[2] is False
    monkeypatch.setattr(why_engine, "_live_ops", lambda: {"op-long-ago": {}})
    assert why_engine._resolve_ref(ref)[2] is True
    assert op_events.op_id_of("o-901") == op_events.op_id_of("") == op_events.op_id_of(None) == ""


def test_a_journal_that_cannot_be_read_names_nothing(no_spine, monkeypatch):
    monkeypatch.setattr(es, "find", lambda _ref: 1 / 0)
    assert op_events.op_id_of("o-1") == ""


# -- who an operation asks, and why it got no answer -------------------------------------------------------------

class _Op:
    """An operation that began here."""

    def __init__(self, op_id="op-1", phase=P.CANCELLED, reason="generation_failed"):
        self.op_id, self.description, self.phase, self.terminal_reason_code = op_id, "fix it", phase, reason


def test_a_call_and_its_answer_reach_the_cockpit(spine):
    op = _Op()
    op_events.started(op)
    assert op_events.called("op-1", "doubleword", "Qwen/Q")
    assert op_events.answered("op-1", "doubleword", "Qwen/Q", ok=True, tokens_out=12, usd=0.0123456789)
    batch = events(spine)
    assert [(e["kind"], e["say"]) for e in batch[1:]] == [("op.call", "asking doubleword Qwen/Q"),
                                                          ("op.answer", "doubleword answered")]
    assert batch[-1]["data"]["usd"] == 0.012346
    mine = view(batch)
    assert (mine.provider, mine.model, mine.tokens_out, mine.asking_since) == ("doubleword", "Qwen/Q", 12, None)


@pytest.mark.parametrize("ok,said", [(False, "claude did not answer"), (None, "claude was stopped")])
def test_a_call_that_was_not_answered_says_how(spine, ok, said):
    op_events.started(_Op())
    op_events.answered("op-1", "claude", "m", ok=ok)
    assert (events(spine)[-1]["say"], events(spine)[-1]["data"]["ok"]) == (said, ok)


def test_calls_of_work_that_is_no_operation_say_nothing(spine):
    assert op_events.called("", "claude", "m") is False and op_events.called("nobody", "claude", "m") is False
    assert op_events.answered("nobody", "claude", "m", ok=True) is False
    op_events.because("nobody", "x")
    assert events(spine) == []


def test_figures_that_are_not_numbers_are_dropped_not_raised(spine):
    op_events.started(_Op())
    assert op_events.answered("op-1", "claude", "m", ok=True, tokens_out="many") is False
    assert op_events.answered("op-1", "claude", "m", ok=True, tokens_out=-3, usd=-1)
    assert (events(spine)[-1]["data"]["tokens_out"], events(spine)[-1]["data"]["usd"]) == (0, 0.0)
    for figures in ({}, {"tokens_out": None, "usd": None}):
        assert op_events.answered("op-1", "claude", None, ok=True, **figures)
        said = events(spine)[-1]["data"]
        assert (said["tokens_out"], said["usd"], said["model"]) == (0, 0.0, "")


def test_a_call_that_cannot_be_told_is_no_error(spine, monkeypatch):
    op_events.started(_Op())
    monkeypatch.setattr(op_events, "_publish", lambda *a, **k: 1 / 0)
    assert op_events.called("op-1", "claude", "m") is False and op_events.answered("op-1", "claude", "m", ok=True) is False


@pytest.mark.parametrize("phase,noted", [(P.CANCELLED, "first"), (P.COMPLETE, None)])
def test_a_failure_says_its_cause_and_a_success_does_not(spine, phase, noted):
    op = _Op(phase=phase)
    op_events.started(op)
    op_events.because("op-1", "first")
    op_events.because("op-1", "later", unless_known=True)
    op_events.because("op-1", "")
    op_events.ended(op)
    assert events(spine)[-1]["data"].get("cause") == noted


def test_the_latest_cause_wins_and_an_answer_clears_it(spine):
    op = _Op()
    op_events.started(op)
    op_events.because("op-1", "old")
    op_events.because("op-1", "x" * 5000)
    op_events.answered("op-1", "claude", "m", ok=False)
    op_events.ended(op)
    assert set(events(spine)[-1]["data"]["cause"]) == {"x"} and len(events(spine)[-1]["data"]["cause"]) == op_events._CAUSE_MAX
    op_events.answered("op-1", "claude", "m", ok=True)
    op_events.ended(op)
    assert "cause" not in events(spine)[-1]["data"]


def test_a_job_claude_may_not_take_says_that(spine, monkeypatch):
    from datetime import datetime, timezone
    from unittest.mock import MagicMock
    from backend.core.ouroboros.governance import cost_contract_assertion as cca
    from backend.core.ouroboros.governance.providers import ClaudeProvider
    op = _Op()
    op.provider_route, op.is_read_only = "background", False
    op_events.started(op)
    with pytest.raises(cca.CostContractViolation):
        asyncio.run(ClaudeProvider.generate(MagicMock(), op, datetime.now(timezone.utc)))
    op_events.ended(op)
    assert cockpit_blocks.reason_text(view(events(spine))) == (
        "no DoubleWord model took it, and Claude isn't allowed for this kind of job")


@pytest.mark.parametrize("known,want", [("", "queue_only_plan"), ("cost_contract_violation", "cost_contract_violation")])
def test_an_exhausted_job_says_its_cause_unless_a_closer_one_is_known(spine, known, want):
    from backend.core.ouroboros.governance.candidate_generator import CandidateGenerator
    from unittest.mock import MagicMock
    op = _Op()
    op_events.started(op)
    op_events.because("op-1", known)
    generator = CandidateGenerator(primary=MagicMock(provider_name="p"), fallback=MagicMock(provider_name="f"))
    with pytest.raises(RuntimeError, match="all_providers_exhausted:queue_only_plan"):
        generator._raise_exhausted("queue_only_plan", context=op)
    op_events.ended(op)
    assert events(spine)[-1]["data"]["cause"] == want


def test_every_cause_of_exhaustion_is_said_in_plain_words():
    """Read off the code that raises them, so a new one needs its words."""
    import re
    from pathlib import Path
    from backend.core.ouroboros.governance import candidate_generator
    from backend.core.ouroboros.ui import op_voice
    source = Path(candidate_generator.__file__).read_text(encoding="utf-8")
    causes = re.findall(r'_raise_exhausted\(\s*f?"([a-z_:0-9]+)', source)
    assert len(causes) >= 10
    assert [c for c in causes if op_voice._by_segment("reasons", c) is None] == []


@pytest.mark.parametrize("source,told", [("test_failure", {"source": "test_failure"}), ("  ", {}), (None, {})])
def test_an_operation_says_what_kind_of_signal_started_it(spine, source, told):
    op = _Op()
    op.signal_source = source
    op_events.started(op)
    assert events(spine)[0]["data"] == {"op_id": "op-1", **told}

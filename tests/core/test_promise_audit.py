"""What JARVIS said it would go on doing, against what its turn left running.

2026-11-30 00:00, live: asked to watch Terminal for a word, JARVIS looked once
and said "I am watching for that word". Nothing was watching; the word came
and nothing was said. No ledger showed it -- the look succeeded, the turn was
on time. These test the pieces that now catch it: an action declares that it
goes on (``ActionContract.continues``); each step's outcome is kept on its
turn (``turn_trace.acted``, at the one dispatch seam); the audit reads each
settled reply for promises, believes only what code checks, and keeps a
verdict with no words in it; and O+V's promise sense finds what recurs.
"""
from __future__ import annotations

import asyncio
import json
from collections import Counter
from typing import Any, Dict, List

import pytest

from backend.core import promise_audit as pa
from backend.core import turn_trace as tt
from backend.core import voice_brain_lane as lane
from backend.core import voice_memory as vm
from backend.core.action_contract import agent_action, declared_actions
from backend.core.ouroboros.governance.semantic_index import _StdlibHashingEmbedder

T0 = 1_796_000_000.0
LIVE_REPLY = ("Yes, I can see your screen. It shows a Terminal window running the command sleep 30; echo "
              "finished. I am watching for that word. Once the 30-second timer finishes, finished will appear.")


def go(coro):
    return asyncio.run(coro)


# ------------------------------------------------------------------ an action declares that it goes on
def test_an_action_declares_that_it_goes_on_and_the_planner_is_told():
    class Agent:
        @agent_action("keep_watch", summary="watch", requires={"app_name": "the app"}, continues=True)
        async def watch(self, payload): ...

        @agent_action("glance", summary="one look")
        async def look(self, payload): ...

    found = declared_actions(Agent)
    assert found["keep_watch"].continues is True and found["glance"].continues is False
    assert "continues" in found["keep_watch"].describe() and "continues" not in found["glance"].describe()
    assert "continues" not in json.dumps(found["keep_watch"].schema())          # not an argument


def test_a_single_look_declares_nothing_that_goes_on():
    from backend.core.runtime_task_orchestrator import RuntimeTaskOrchestrator
    assert declared_actions(RuntimeTaskOrchestrator)["look_at_screen"].continues is False


# ------------------------------------------------------------------ each step's outcome is kept on its turn
def test_a_turn_keeps_what_its_steps_did_and_only_a_success_goes_on():
    tt.reset_for_tests()

    async def run():
        async with tt.turn("c-acts", text="secret words"):
            tt.acted(action="watch_and_alert", ok=True, continues=True)
            tt.acted(action="watch_and_alert", ok=False, continues=True)       # a refused watch goes on nowhere
            tt.acted(action="look_at_screen", ok=True)
            tt.acted(action="  ", ok=True)                                     # no action: nothing
            tt.acted(action="open_app", ok=True, app=" Calendar ")             # the app it acted in, trimmed
            tt.acted(action="open_app", ok=True, app="  ")                     # no app named: no key
            return tt._current().acts
    acts = go(run())
    assert [(a["action"], a["ok"], a["continues"]) for a in acts] == [
        ("watch_and_alert", True, True), ("watch_and_alert", False, False), ("look_at_screen", True, False),
        ("open_app", True, False), ("open_app", True, False)]
    assert [a.get("app") for a in acts] == [None, None, None, "Calendar", None]
    tt.acted(action="look_at_screen", ok=True)                                 # outside a turn: nothing, no error
    shape = tt.structure({"acts": acts + [{"action": "x", "ok": True, "continues": False, "words": "private"}]})
    assert "private" not in json.dumps(shape) and shape["acts"][0] == {k: acts[0][k] for k in tt._ACT_STRUCTURE if k in acts[0]}
    assert shape["acts"][3]["app"] == "Calendar"


@pytest.fixture
def orchestrator(monkeypatch):
    from backend.core import agent_bindings
    from backend.core.runtime_task_orchestrator import RuntimeTaskOrchestrator

    rto = RuntimeTaskOrchestrator.__new__(RuntimeTaskOrchestrator)
    kept: List[Dict[str, Any]] = []
    monkeypatch.setattr(tt, "acted", lambda **kw: kept.append(kw))

    class Resolved:
        def __init__(self, goes_on):
            self.contract = type("C", (), {"continues": goes_on, "confirms": {}, "unmet": lambda *a: ""})()
    monkeypatch.setattr(agent_bindings, "resolve_action", lambda name: Resolved(name == "keep_watch"))
    return rto, kept


def test_the_dispatch_seam_keeps_each_outcome_by_the_rule_that_decides_a_step_failed(orchestrator):
    from backend.core.runtime_task_orchestrator import StepNotRun

    rto, kept = orchestrator

    async def result(value):
        return value

    async def broken():
        raise RuntimeError("boom")

    async def not_run():
        raise StepNotRun("declined", "no")
    assert go(rto._acting("keep_watch", {}, result({"success": True}))) == {"success": True}
    go(rto._acting("keep_watch", {}, result({"success": False, "result": "refused"})))
    go(rto._acting("look_at_screen", {}, result({"success": True})))
    with pytest.raises(RuntimeError):
        go(rto._acting("keep_watch", {}, broken()))
    with pytest.raises(StepNotRun):
        go(rto._acting("keep_watch", {}, not_run()))
    assert kept == [{"action": "keep_watch", "ok": True, "continues": True, "app": ""},
                    {"action": "keep_watch", "ok": False, "continues": True, "app": ""},
                    {"action": "look_at_screen", "ok": True, "continues": False, "app": ""},
                    {"action": "keep_watch", "ok": False, "app": ""}]        # a step not run is no outcome


def test_every_step_the_executor_runs_passes_the_seam():
    import inspect

    from backend.core.runtime_task_orchestrator import RuntimeTaskOrchestrator
    src = inspect.getsource(RuntimeTaskOrchestrator._make_dag_node_executor)
    assert src.count("orchestrator._acting(") == 3                           # vision, resolved, hooked


# ------------------------------------------------------------------ settled replies, from the store
@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_MEMORY_TURN_RETENTION_DAYS", "0")
    hashing = _StdlibHashingEmbedder()
    return lambda: vm.VoiceMemory(tmp_path / "mem" / "memory.db", embed=hashing.embed, model="hashing")


async def keep(memory, request, reply, *, command_id, at, open=False):
    memory.record_turn(request, reply, None, command_id=command_id, at=at, open=open)
    await memory.settle()


def test_settled_replies_come_in_order_and_never_pass_a_turn_still_open(store):
    async def run():
        memory = store()
        try:
            await keep(memory, "one", "First.", command_id="c1", at=T0)
            await keep(memory, "two", "Second.", command_id="c2", at=T0 + 10, open=True)
            await keep(memory, "three", "Third.", command_id="c3", at=T0 + 20)
            first = await memory.settled_replies(after=0, quiet_s=60, limit=10, now=T0 + 1000)
            too_soon = await memory.settled_replies(after=0, quiet_s=60, limit=10, now=T0 + 30)
            memory.settle_turn("c2", at=T0 + 15)
            await memory.settle()
            later = await memory.settled_replies(after=first["turns"][-1]["id"], quiet_s=60, limit=1, now=T0 + 1000)
            latest = await memory.latest_turn()
            return first, too_soon, later, latest
        finally:
            await memory.close()
    first, too_soon, later, latest = go(run())
    assert [t["command_id"] for t in first["turns"]] == ["c1"] and first["due_at"] is None   # c2 still open
    assert too_soon["turns"] == [] and too_soon["due_at"] == T0 + 60
    assert [t["reply"] for t in later["turns"]] == ["Second."] and later["due_at"] == T0 + 1000   # c3 is next
    assert latest == 3


# ------------------------------------------------------------------ what is believed of the answer
TURNS = [{"id": 7, "reply": LIVE_REPLY}, {"id": 8, "reply": "Done. The file is saved."}]


def test_only_a_known_kind_in_this_batch_quoting_the_reply_is_believed():
    found, dropped = pa.validate([
        {"turn_id": 7, "kind": "ongoing", "quote": "I am watching for that word"},
        {"turn_id": "7", "kind": "LATER", "quote": "finished will appear"},
        {"turn_id": 8, "kind": "ongoing", "quote": "I will keep an eye on it"},          # not said
        {"turn_id": 9, "kind": "ongoing", "quote": "Done"},                              # not sent
        {"turn_id": 7, "kind": "soon", "quote": "I am watching"},
        {"turn_id": None, "kind": "later", "quote": "x"}, "junk"], TURNS)
    assert found == {7: Counter({"ongoing": 1, "later": 1})}
    assert dropped == Counter({"quote_not_said": 1, "not_in_batch": 1, "unknown_kind": 1, "no_turn": 1,
                               "not_an_object": 1})


def test_what_is_asked_carries_the_reply_and_no_example_of_an_answer():
    messages = pa.payload(TURNS)
    assert json.loads(messages[1]["content"])["turns"][0] == {"turn_id": 7, "jarvis_said": LIVE_REPLY}
    assert '"promises"' in messages[0]["content"] and "watching for" not in messages[0]["content"]


TRACE_LOOK = {"turn_id": "c7", "session": "run-a", "spans": [{"name": "step.look_at_screen"}],
              "acts": [{"action": "look_at_screen", "ok": True, "continues": False}]}


@pytest.mark.parametrize("trace, promised, backed, traced", [
    (TRACE_LOOK, {"ongoing": 1}, False, True),                                 # the live defect
    ({**TRACE_LOOK, "acts": [{"action": "watch_and_alert", "ok": True, "continues": True}]},
     {"ongoing": 1}, True, True),
    ({"turn_id": "c7", "session": "run-a", "spans": [{"name": "brain.fast"}]}, {"later": 1}, False, True),   # no step
    ({**TRACE_LOOK, "acts": []}, {"ongoing": 1}, None, False),                 # steps, kept before acts were
    (None, {"ongoing": 1}, None, False),                                       # no trace
    (TRACE_LOOK, None, None, True),                                            # no promise: no verdict on it
])
def test_a_verdict_is_backed_only_by_a_step_that_goes_on(trace, promised, backed, traced):
    row = pa.verdict({"id": 7, "at": T0, "command_id": "c7", "reply": LIVE_REPLY}, trace, pa.READ,
                     promised, served_by="local", now=T0 + 100)
    assert row["backed"] is backed and row["traced"] is traced
    assert LIVE_REPLY[:20] not in json.dumps(row) and "watching" not in json.dumps(row)   # no words
    assert pa.structure(row)["backed"] is backed


# ------------------------------------------------------------------ the audit, a pass at a time
class Memory:
    def __init__(self, turns):
        self.turns, self.latest = list(turns), (max((t["id"] for t in turns), default=None))

    async def latest_turn(self):
        return self.latest

    async def settled_replies(self, *, after, quiet_s, limit, now):
        ready = [t for t in self.turns if t["id"] > after]
        return {"turns": ready[:limit], "due_at": None}

    def subscribe(self, fn):
        return None


class Brain:
    def __init__(self, *answers):
        self.answers, self.asked = list(answers), []

    async def __call__(self, messages, caller_id, max_tokens):
        self.asked.append(json.loads(messages[1]["content"]))
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return (answer if isinstance(answer, str) else json.dumps(answer)), "local"


def auditor(tmp_path, memory, brain, monkeypatch, traces=None):
    monkeypatch.setattr(pa, "_traces", lambda ids: {i: t for i, t in (traces or {}).items() if i in ids})
    return pa.PromiseAuditor(path=tmp_path / "promise.jsonl", memory=memory, brain=brain,
                             idle=lambda: None, clock=lambda: T0 + 1000, jitter=lambda: 0.0)


def live_turns():
    return [{"id": 7, "at": T0, "command_id": "c7", "reply": LIVE_REPLY, "secrets_redacted": 0},
            {"id": 8, "at": T0 + 5, "command_id": "c8", "reply": "Your code is 4417.", "secrets_redacted": 1},
            {"id": 9, "at": T0 + 9, "command_id": "c9", "reply": "", "secrets_redacted": 0}]


def test_the_live_turn_is_kept_as_a_promise_nothing_backed_with_no_words(tmp_path, monkeypatch):
    brain = Brain({"promises": [{"turn_id": 7, "kind": "ongoing", "quote": "I am watching for that word"}]})
    ex = auditor(tmp_path, Memory(live_turns()), brain, monkeypatch, {"c7": TRACE_LOOK})
    assert go(ex.step()) == ("audited", T0 + 1000)
    assert [t["turn_id"] for t in brain.asked[0]["turns"]] == [7]               # the secret and the silent: not sent
    rows = pa.records(tmp_path / "promise.jsonl")
    assert [(r["turn"], r["state"], r["backed"]) for r in rows] == [(7, "read", False), (8, "omitted", None),
                                                                     (9, "silent", None)]
    assert rows[0]["acted"] == ["look_at_screen"] and rows[0]["session"] == "run-a"
    text = (tmp_path / "promise.jsonl").read_text()
    assert "watching" not in text and "4417" not in text and "Terminal" not in text
    assert ex.last["unbacked"] == 1
    assert go(ex.step())[0] == "nothing"                                        # resumes after the last kept


def test_a_restarted_reader_goes_on_from_its_ledger_and_a_renumbered_store_from_the_start(tmp_path, monkeypatch):
    first = auditor(tmp_path, Memory(live_turns()), Brain({"promises": []}), monkeypatch)
    go(first.step())
    again = auditor(tmp_path, Memory(live_turns()), Brain(), monkeypatch)
    assert go(again.step())[0] == "nothing"                                     # read, not asked again
    fresh = [dict(t, id=t["id"] - 6) for t in live_turns()[:1]]                 # a store numbered from 1 again
    renumbered = auditor(tmp_path, Memory(fresh), Brain({"promises": []}), monkeypatch)
    assert go(renumbered.step())[0] == "audited"


def test_an_answer_that_cannot_be_read_is_asked_again_then_kept_unread(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_PROMISE_AUDIT_MAX_ATTEMPTS", "2")
    brain = Brain("no json here", lane.BrainFault("server", "500"))
    ex = auditor(tmp_path, Memory(live_turns()[:1]), brain, monkeypatch, {"c7": TRACE_LOOK})
    what, when = go(ex.step())
    assert what == "failed" and when > T0 + 1000 and not (tmp_path / "promise.jsonl").exists()
    assert go(ex.step())[0] == "audited"                                        # the second failure: kept unread
    [row] = pa.records(tmp_path / "promise.jsonl")
    assert row["state"] == "unread" and row["backed"] is None


def test_a_lane_that_cannot_serve_is_no_attempt_and_the_hour_bounds_the_calls(tmp_path, monkeypatch):
    ex = auditor(tmp_path, Memory(live_turns()[:1]), Brain(lane.BrainFault("lane_off", "off")), monkeypatch)
    assert go(ex.step())[0] == "lane_unavailable" and len(ex._calls) == 0 and ex._attempts == 0
    monkeypatch.setenv("JARVIS_PROMISE_AUDIT_CALLS_PER_HOUR", "0")
    assert go(ex.step())[0] == "over_budget"


def test_off_and_busy_ask_nothing(tmp_path, monkeypatch):
    brain = Brain()
    ex = auditor(tmp_path, Memory(live_turns()), brain, monkeypatch)
    monkeypatch.setenv("JARVIS_PROMISE_AUDIT_ENABLED", "false")
    assert go(ex.step()) == ("off", None)
    monkeypatch.setenv("JARVIS_PROMISE_AUDIT_ENABLED", "true")
    ex._idle = lambda: "voice session active"
    assert go(ex.step())[0] == "busy" and brain.asked == []


def test_the_ledger_reader_skips_what_is_not_a_verdict(tmp_path):
    path = tmp_path / "p.jsonl"
    path.write_text("not json\n" + json.dumps({"schema": "other"}) + "\n" +
                    json.dumps({"schema": pa.SCHEMA, "turn": "x"}) + "\n" +
                    json.dumps(pa.verdict({"id": 1, "command_id": "c"}, None, pa.READ, None, now=T0)) + "\n")
    assert [r["turn"] for r in pa.records(path)] == [1]


# ------------------------------------------------------------------ one reader's scheduling, shared
def test_both_readers_of_settled_conversations_share_one_scheduling():
    from backend.core import memory_extraction, settled_reader
    assert issubclass(memory_extraction.FactExtractor, settled_reader.SettledReader)
    assert issubclass(pa.PromiseAuditor, settled_reader.SettledReader)
    for name in ("run", "nudge", "_ask_unless_voice", "_over_budget"):
        assert name not in vars(memory_extraction.FactExtractor) and name not in vars(pa.PromiseAuditor)


def test_the_audit_is_woken_where_every_exchange_is_kept_and_closed_before_the_memory():
    import inspect

    from backend.api.unified_command_processor import UnifiedCommandProcessor
    from backend.core import process_stores
    src = inspect.getsource(UnifiedCommandProcessor)
    assert src.index("memory_extraction.wake()") < src.index("promise_audit.wake()")
    names = [name for name, _, _ in process_stores.STORES]
    assert names.index("promise audit") < names.index("conversation memory")


# ------------------------------------------------------------------ O+V: what recurs across runs
def test_the_promise_sense_finds_the_live_defect_once_it_recurs_across_runs(tmp_path, monkeypatch):
    from backend.core.ouroboros.governance.intake.sensors import promise_sense as ps

    def row(session, turn, trace=TRACE_LOOK, promised=None):
        return pa.structure(pa.verdict({"id": turn, "command_id": f"c{turn}"}, dict(trace, session=session),
                                       pa.READ, promised or {"ongoing": 1}, now=T0))
    found = {"min_sessions": 2, "min_recurrence": 2}
    one_run = [row("run-a", 1), row("run-a", 2)]
    assert ps.clusters(one_run, found) == []                                    # one evening is not a defect
    rows = one_run + [row("run-b", 3), row("", 4),                              # no run id: evidence of nothing
                      row("run-b", 5, trace=dict(TRACE_LOOK, acts=[
                          {"action": "watch_and_alert", "ok": True, "continues": True}])),      # backed
                      row("run-b", 6, trace=dict(TRACE_LOOK, acts=[]))]         # unknown
    [cluster] = ps.clusters(rows, found)
    assert cluster.key == (ps.UNBACKED, "ongoing", ("look_at_screen",), ()) and cluster.recurrence == 3
    said = ps.describe(cluster)
    assert "look_at_screen" in said and "3 times in 2 runs" in said


def test_the_promise_sense_is_declared_watched_and_registered():
    import inspect

    from backend.core.ouroboros.governance.intake import intake_layer_service as ils
    from backend.core.ouroboros.governance.intake.sensors import promise_sense as ps
    sense = ps.PromiseSense()
    assert sense.policy() is not None and sense.watch() == (pa.ledger_path(),)
    assert sense.proposal(None, {}) is None                                     # findings only, like its siblings
    assert "sense_registry.entries()" in inspect.getsource(ils)


# ------------------------------------------------------------------ every setting, and what each pass leaves
@pytest.mark.parametrize("fn, env, default, least, most", [
    (pa.quiet_s, "JARVIS_PROMISE_AUDIT_QUIET_S", 60.0, 0.0, 86400.0),
    (pa.max_turns, "JARVIS_PROMISE_AUDIT_MAX_TURNS", 12, 1, 200),
    (pa.turn_chars, "JARVIS_PROMISE_AUDIT_TURN_CHARS", 800, 40, 20000),
    (pa.max_tokens_out, "JARVIS_PROMISE_AUDIT_MAX_TOKENS_OUT", 500, 50, 8000),
    (pa.calls_per_hour, "JARVIS_PROMISE_AUDIT_CALLS_PER_HOUR", 30, 0, 100000),
    (pa.retry_first_s, "JARVIS_PROMISE_AUDIT_RETRY_FIRST_S", 30.0, 0.01, 86400.0),
    (pa.retry_most_s, "JARVIS_PROMISE_AUDIT_RETRY_MAX_S", 3600.0, 0.01, 7 * 86400.0),
    (pa.max_attempts, "JARVIS_PROMISE_AUDIT_MAX_ATTEMPTS", 3, 1, 100),
    (pa.max_bytes, "JARVIS_PROMISE_AUDIT_MAX_BYTES", 2_000_000, 10_000, 1_000_000_000),
])
def test_each_setting_is_its_env_value_clamped_and_its_default_otherwise(monkeypatch, fn, env, default, least, most):
    monkeypatch.delenv(env, raising=False)
    assert fn() == default
    monkeypatch.setenv(env, "junk")
    assert fn() == default
    monkeypatch.setenv(env, str(least * 0.5 if least else -1))
    assert fn() == least
    monkeypatch.setenv(env, str(most * 2))
    assert fn() == most
    middle = type(default)((least + most) / 2) if isinstance(default, int) else (least + most) / 2
    monkeypatch.setenv(env, str(middle))
    assert fn() == middle


def test_the_ledger_is_beside_the_logs_unless_named(monkeypatch, tmp_path):
    from backend.core import host_platform
    monkeypatch.delenv("JARVIS_PROMISE_AUDIT_PATH", raising=False)
    monkeypatch.setattr(host_platform, "log_dir", lambda: tmp_path / "logs")
    assert pa.ledger_path() == tmp_path / "logs" / "promise-audit.jsonl"
    monkeypatch.setenv("JARVIS_PROMISE_AUDIT_PATH", str(tmp_path / "x.jsonl"))
    assert pa.ledger_path() == tmp_path / "x.jsonl"


def test_the_question_is_a_system_message_then_the_turns_as_they_were_said():
    system, user = pa.payload([{"id": 3, "reply": "Café ouvert."}])
    assert (system["role"], user["role"]) == ("system", "user")
    assert "Café" in user["content"]                                            # words as said, not escaped


def test_a_verdict_carries_every_field_and_reads_back_as_it_was_kept():
    trace = {"session": "run-z", "ref": "v-7", "spans": [{"name": "step.watch_and_alert"}],
             "acts": [{"action": "watch_and_alert", "ok": False}, "junk", {"action": "look_at_screen", "ok": True}]}
    row = pa.verdict({"id": 4, "at": T0, "command_id": "c4"}, trace, pa.READ, {"later": 2}, served_by="local",
                     now=T0 + 9)
    assert row == {"schema": "promise_audit.1", "at": T0, "checked_at": T0 + 9, "session": "run-z", "turn": 4,
                   "turn_id": "c4", "ref": "v-7", "state": "read", "promised": {"ongoing": 0, "later": 2},
                   "acted": ["look_at_screen", "watch_and_alert"], "failed": ["watch_and_alert"], "continuing": [],
                   "traced": True, "backed": False, "served_by": "local"}
    back = pa.structure(row)
    assert back == {k: row[k] for k in back} and set(back) == set(row) - {"schema", "checked_at", "served_by"}
    bare = pa.structure({"schema": pa.SCHEMA, "turn": 1})
    assert bare == {"at": 0.0, "session": "", "turn": 1, "turn_id": "", "ref": None, "state": "", "promised": {"ongoing": 0,
                    "later": 0}, "acted": [], "failed": [], "continuing": [], "traced": False, "backed": None}


def test_the_ledger_line_is_one_sorted_object(tmp_path):
    row = pa.verdict({"id": 1, "command_id": "c"}, None, pa.SILENT, None, now=T0)
    pa._keep([row], tmp_path / "l.jsonl")
    line = (tmp_path / "l.jsonl").read_text().strip()
    assert list(json.loads(line)) == sorted(row) and json.loads(line) == row


def test_the_traces_are_found_by_the_turns_they_answer(monkeypatch):
    monkeypatch.setattr(tt, "records", lambda: [{"turn_id": "a", "n": 1}, {"turn_id": "b"}, {"turn_id": "a", "n": 2},
                                                {"turn_id": ""}])
    assert pa._traces(["a", "", "z"]) == {"a": {"turn_id": "a", "n": 2}}      # the last kept of each; "" is none


def test_a_batch_with_nothing_to_ask_is_kept_without_a_call(tmp_path, monkeypatch):
    brain = Brain()
    ex = auditor(tmp_path, Memory(live_turns()[1:]), brain, monkeypatch)
    assert go(ex.step())[0] == "audited" and brain.asked == []
    assert [r["state"] for r in pa.records(tmp_path / "promise.jsonl")] == ["omitted", "silent"]
    assert ex.last == {"served_by": "", "turns": 2, "promised": 0, "unbacked": 0}


def test_the_first_turn_of_a_fresh_ledger_is_read_and_the_ledger_is_read_once(tmp_path, monkeypatch):
    read = []
    real = pa.records
    monkeypatch.setattr(pa, "records", lambda path=None: read.append(path) or real(path))
    first = [{"id": 1, "at": T0, "command_id": "c1", "reply": "Done.", "secrets_redacted": 0}]
    memory = Memory(first)
    ex = auditor(tmp_path, memory, Brain({"promises": []}, {"promises": []}), monkeypatch)
    assert go(ex.step())[0] == "audited"
    assert [r["turn"] for r in real(tmp_path / "promise.jsonl")] == [1]
    memory.turns.append(dict(first[0], id=2, command_id="c2"))
    memory.latest = 2
    assert go(ex.step())[0] == "audited" and len(read) == 1                     # progress kept, not re-read


def test_nothing_ready_says_when_it_will_be(tmp_path, monkeypatch):
    class Later(Memory):
        async def settled_replies(self, **kw):
            return {"turns": [], "due_at": T0 + 77}
    assert go(auditor(tmp_path, Later([]), Brain(), monkeypatch).step()) == ("nothing", T0 + 77)


def test_what_each_pass_comes_to_is_kept_for_status(tmp_path, monkeypatch, caplog):
    import logging
    caplog.set_level(logging.INFO, logger=pa.__name__)
    monkeypatch.setenv("JARVIS_PROMISE_AUDIT_CALLS_PER_HOUR", "0")
    ex = auditor(tmp_path, Memory(live_turns()[:1]), Brain(), monkeypatch)
    assert go(ex.step())[0] == "over_budget" and "over_budget_until" in ex.last
    monkeypatch.setenv("JARVIS_PROMISE_AUDIT_CALLS_PER_HOUR", "30")
    brain = Brain({"promises": [{"turn_id": 7, "kind": "ongoing", "quote": "I am watching for that word"},
                                {"turn_id": 7, "kind": "later", "quote": "not said at all"}]})
    ex = auditor(tmp_path, Memory(live_turns()[:1]), brain, monkeypatch, {"c7": TRACE_LOOK})
    ex._attempts, ex._standing = 1, 2
    go(ex.step())
    assert ex._attempts == 0 and ex._standing == 0
    assert ex.last == {"served_by": "local", "turns": 1, "promised": 1, "unbacked": 1}
    said = caplog.text
    assert "[PromiseAudit] 1 promise(s) dropped" in said
    assert "[PromiseAudit] turn c7 promised {'ongoing': 1} but nothing it ran goes on (ran: look_at_screen)" in said


def test_a_failed_answer_is_said_and_counted_then_kept_unread_without_its_words(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_PROMISE_AUDIT_MAX_ATTEMPTS", "2")
    ex = auditor(tmp_path, Memory(live_turns()[:1]), Brain("{}", "{}"), monkeypatch, {"c7": TRACE_LOOK})
    go(ex.step())
    assert ex.last == {"failed": 'malformed: no "promises" list in the answer', "attempts": 1}
    go(ex.step())
    [row] = pa.records(tmp_path / "promise.jsonl")
    assert row["state"] == "unread" and row["promised"] == {"ongoing": 0, "later": 0} and ex._attempts == 0
    assert json.loads((tmp_path / "promise.jsonl").read_text())["served_by"] == ""


def test_a_voice_session_that_begins_ends_the_call(tmp_path, monkeypatch):
    from backend.core.settled_reader import VoiceBegan

    ex = auditor(tmp_path, Memory(live_turns()[:1]), Brain(), monkeypatch)

    async def began(messages, at=None):
        raise VoiceBegan()
    ex.ask_unless_voice = began
    assert go(ex.step()) == ("preempted", None)


def test_a_secret_found_at_the_last_check_is_said(tmp_path, monkeypatch, caplog):
    import logging

    from backend.core import memory_extraction
    caplog.set_level(logging.WARNING, logger=pa.__name__)
    monkeypatch.setattr(memory_extraction, "scrubbed", lambda messages: (list(messages), 2))
    go(auditor(tmp_path, Memory(live_turns()[:1]), Brain({"promises": []}), monkeypatch).step())
    assert "[PromiseAudit] 2 secret(s) taken out of a payload at the last check" in caplog.text


def test_the_brain_is_asked_as_the_audit_with_its_own_bounds(tmp_path, monkeypatch):
    seen = []

    async def brain(messages, caller_id, max_tokens):
        seen.append((caller_id, max_tokens))
        return '{"promises": []}', "local"
    ex = auditor(tmp_path, Memory(live_turns()[:1]), brain, monkeypatch)
    go(ex.step())
    assert seen == [("promise-audit", pa.max_tokens_out())]
    assert (ex.quiet_s(), ex.calls_per_hour(), ex.retry_first_s(), ex.retry_most_s()) == (
        pa.quiet_s(), pa.calls_per_hour(), pa.retry_first_s(), pa.retry_most_s())


def test_the_process_auditor_starts_on_the_loop_is_found_and_closes(monkeypatch):
    monkeypatch.setattr(pa._PROCESS, "reader", None)
    monkeypatch.setattr(pa._PROCESS, "_make", lambda: pa.PromiseAuditor(memory=Memory([]), brain=Brain(),
                                                                        idle=lambda: None))
    pa.wake()                                                                   # no loop: nothing to start on
    assert pa.get_auditor() is None

    async def run():
        pa.wake()
        found = pa.get_auditor()
        await asyncio.sleep(0)
        running = found.status()["running"]
        await pa.close_auditor()
        return found, running, pa.get_auditor()
    found, running, after = go(run())
    assert isinstance(found, pa.PromiseAuditor) and running and after is None


def test_what_the_module_offers_is_there():
    assert set(pa.__all__) == {"CALLER", "KINDS", "LATER", "OMITTED", "ONGOING", "PromiseAuditor", "READ", "SCHEMA",
                               "SILENT", "STATES", "UNREAD", "close_auditor", "enabled", "get_auditor", "ledger_path",
                               "as_meant", "payload", "records", "structure", "validate", "verdict", "wake"}
    assert all(hasattr(pa, name) for name in pa.__all__)


def test_missing_fields_read_as_none_and_what_goes_on_reads_back(tmp_path):
    row = pa.verdict({"id": 2}, {"session": "s", "acts": [{"action": "keep_watch", "ok": True, "continues": True}]},
                     pa.READ, {"ongoing": 1}, now=T0)
    assert row["at"] == 0.0 and row["backed"] is True
    assert pa.structure(row)["continuing"] == ["keep_watch"]
    assert pa.structure({"schema": pa.SCHEMA})["turn"] == 0


def test_progress_is_kept_from_the_ledger_even_when_nothing_was_ready(tmp_path, monkeypatch):
    read = []
    real = pa.records
    monkeypatch.setattr(pa, "records", lambda path=None: read.append(path) or real(path))
    ex = auditor(tmp_path, Memory([]), Brain(), monkeypatch)
    assert go(ex.step())[0] == "nothing" and go(ex.step())[0] == "nothing"
    assert len(read) == 1


# ------------------------------------------------------------------ the pieces under the audit, each to its edges
def test_an_outcome_is_an_event_on_the_turns_span():
    tt.reset_for_tests()
    events = []

    async def run():
        async with tt.turn("c-span", text="x"):
            tt._current().span = type("S", (), {"add_event": lambda self, n, a: events.append((n, a))})()
            tt.acted(action="look_at_screen", ok=True)
    go(run())
    assert events and events[0][0] == "acted" and events[0][1]["action"] == "look_at_screen"


def test_the_ring_writes_by_any_path_into_a_new_folder_and_turns_over_at_its_bound(tmp_path):
    path = tmp_path / "deep" / "er" / "r.jsonl"
    tt.append_ring(str(path), "a" * 9, most_bytes=20)                         # 10 bytes
    tt.append_ring(path, "b" * 9, most_bytes=20)                              # 10 + 10 = 20: still fits
    assert path.read_text() == "a" * 9 + "\n" + "b" * 9 + "\n"
    tt.append_ring(path, "c", most_bytes=20)                                  # 20 + 2 > 20: turns over
    assert path.read_text() == "c\n" and path.with_name("r.jsonl.1").read_text().startswith("a")


def test_a_contract_made_anywhere_goes_on_only_when_it_says_so_and_carries_across_import_roots():
    from backend.core.action_contract import ATTR, ActionContract

    assert ActionContract(name="x").continues is False
    assert ActionContract(name="x", continues=True).describe()["continues"] == \
        "it goes on working for the user after it returns"

    class Bare:
        @agent_action("plain", summary="s")
        async def plain(self, payload): ...
    assert declared_actions(Bare)["plain"].names == {} and declared_actions(Bare)["plain"].quantities == ()

    class Foreign:                                                            # the same fields, another class
        def __init__(self, **kw):
            self.__dict__.update(kw)

    def handler(self, payload): ...
    setattr(handler, ATTR, (Foreign(name="far", summary="s", requires={"a": "A"}, optional={"b": "B"},
                                    one_of=("b",), returns="r", confirms={"a": "x"}, entry=False, reflex=True,
                                    continues=True, names={"a": "app"}, quantities=("a",)),))
    Other = type("Other", (), {"go": handler})
    far = declared_actions(Other)["far"]
    assert (far.name, far.summary, far.requires, far.optional, far.one_of, far.returns, far.confirms, far.entry,
            far.reflex, far.continues, far.names, far.quantities, far.handler) == (
        "far", "s", {"a": "A"}, {"b": "B"}, ("b",), "r", {"a": "x"}, False, True, True, {"a": "app"}, ("a",), "go")
    setattr(handler, ATTR, (Foreign(name="near", summary="", requires={}, optional={}, one_of=(), returns="",
                                    confirms={}, entry=False),))
    near = declared_actions(type("Near", (), {"go": handler}))["near"]
    assert (near.reflex, near.continues, near.names, near.quantities) == (False, False, {}, ())


def test_a_settled_reply_carries_what_the_audit_reads(store):
    async def run():
        memory = store()
        try:
            memory.record_turn("one", "First.", None, command_id="c1", at=T0, interrupted="barge_in")
            memory.record_turn("two", "Second.", None, command_id="c2", at=T0 + 1)
            await memory.settle()
            return await memory.settled_replies(after=0, quiet_s=0, limit=5, now=T0 + 10)
        finally:
            await memory.close()
    first, second = go(run())["turns"]
    assert first == {"id": 1, "at": T0, "command_id": "c1", "reply": "First.", "interrupted": "barge_in",
                     "secrets_redacted": 0}
    assert second["interrupted"] == "" and second["secrets_redacted"] == 0


@pytest.mark.parametrize("text, why", [("", "no JSON object"), ("}{", "no JSON object"),
                                       ('{"facts": []}x', None), ('{"promises": [1]}', 'no "facts" list')])
def test_an_answer_is_its_one_object_and_its_list(text, why):
    from backend.core.memory_extraction import Malformed, parse
    if why is None:
        assert parse(text) == []
        assert parse('{"promises": [1]}', "promises") == [1]
        return
    with pytest.raises(Malformed, match=why):
        parse(text)


# ------------------------------------------------------------------ the sense, to its edges
@pytest.fixture
def sense_policy(monkeypatch):
    from backend.core import policy_file
    held = {"enabled": True, "poll_interval_s": 60, "min_sessions": 1, "min_recurrence": 1, "max_proposals": 1}
    monkeypatch.setattr(policy_file, "section", lambda name: dict(held) if name == "promise_sense" else {})
    return held


@pytest.mark.parametrize("change", [{"poll_interval_s": 0}, {"min_sessions": 0}, {"min_recurrence": 0},
                                    {"max_proposals": 0}, {"enabled": None, "poll_interval_s": "x"}])
def test_a_sense_policy_that_does_not_hold_finds_nothing_and_says_so(sense_policy, change, caplog):
    import logging

    from backend.core.ouroboros.governance.intake.sensors import promise_sense as ps
    caplog.set_level(logging.WARNING, logger="Ouroboros.PromiseSense")
    assert ps.policy() == {"enabled": True, "poll_interval_s": 60.0, "min_sessions": 1, "min_recurrence": 1,
                           "max_proposals": 1}
    sense_policy["poll_interval_s"] = 0.5                                     # any positive interval holds
    assert ps.policy()["poll_interval_s"] == 0.5
    sense_policy.update(change)
    assert ps.policy() is None and "promise_sense is not in the policy" in caplog.text
    assert {r.name for r in caplog.records} == {"Ouroboros.PromiseSense"}
    if "enabled" not in change:
        assert "a positive interval, minimums and cap" in caplog.text


def test_a_sense_reads_its_ledger_and_says_each_finding_plainly(monkeypatch):
    from backend.core.ouroboros.governance.intake.sensors import promise_sense as ps

    rows = [{"backed": False, "session": "a", "promised": {"later": 1, "ongoing": "x"}, "turn_id": "c1"},
            {"backed": False, "session": "b", "promised": {"later": 2}, "acted": ["watch_and_alert"],
             "failed": ["watch_and_alert"]}]
    monkeypatch.setattr(pa, "records", lambda: rows)
    sense = ps.PromiseSense()
    assert (sense.name, sense.source) == ("promise", "promise_sense") and sense.read() == rows
    found = sense.clusters(sense.read(), {"min_sessions": 1, "min_recurrence": 1})
    assert [c.key for c in found] == [(ps.UNBACKED, "later", ("watch_and_alert",), ("watch_and_alert",)),
                                      (ps.UNBACKED, "later", (), ())]
    assert sense.describe(found[0]) == (
        "promise: JARVIS said it would do or tell something later, and the turn ran watch_and_alert "
        "(watch_and_alert failed) -- nothing that goes on after the turn: 1 times in 1 runs")
    assert ps.describe(found[1]).startswith("promise: JARVIS said it would do or tell something later, and the "
                                            "turn ran nothing -- ")
    ongoing = ps.clusters([{"backed": False, "session": "a", "promised": {"ongoing": 1}}],
                          {"min_sessions": 1, "min_recurrence": 1})
    assert "said it was still at something after its reply" in ps.describe(ongoing[0])
    assert set(ps.__all__) == {"PromiseSense", "UNBACKED", "clusters", "describe", "policy"}
    assert ps.UNBACKED == "unbacked"


# ------------------------------------------------------------------ the watchdog's line
CUE = "Still working on that."
TRACE_CUE = dict(TRACE_LOOK, feedback=[{"stage": "working", "said": True, "text": CUE}])


def test_the_line_said_while_a_step_was_running_is_no_promise(tmp_path, monkeypatch):
    """Live 2026-12-31 22:35: the cue was true when it was said, 1.8 s into a 5 s look; read as the
    end of the reply it was a promise nothing backed."""
    brain = Brain({"promises": [{"turn_id": 7, "kind": "ongoing", "quote": CUE}]})
    turns = [dict(live_turns()[0], reply=f"{CUE} No, I couldn't see your screen.")]
    ex = auditor(tmp_path, Memory(turns), brain, monkeypatch, {"c7": TRACE_CUE})
    assert go(ex.step())[0] == "audited"
    assert brain.asked[0]["turns"] == [{"turn_id": 7, "jarvis_said": "No, I couldn't see your screen."}]
    [row] = pa.records(tmp_path / "promise.jsonl")
    assert row["promised"] == {"ongoing": 0, "later": 0} and row["backed"] is None


def test_a_reply_that_was_only_that_line_is_silent(tmp_path, monkeypatch):
    ex = auditor(tmp_path, Memory([dict(live_turns()[0], reply=CUE)]), Brain(), monkeypatch, {"c7": TRACE_CUE})
    assert go(ex.step())[0] == "audited"
    assert [r["state"] for r in pa.records(tmp_path / "promise.jsonl")] == ["silent"]


@pytest.mark.parametrize("feedback", [
    [], [{"stage": "working", "said": False, "text": CUE}], [{"stage": "hedge", "said": True, "text": CUE}],
    [{"stage": "working", "said": True}], ["not a cue"]])
def test_only_the_watchdogs_said_line_is_taken_out_and_once(feedback):
    turn = {"id": 7, "reply": f"{CUE} {CUE}"}
    assert pa.as_meant(turn, {"feedback": feedback}) == turn and pa.as_meant(turn, None) == turn
    assert pa.as_meant(turn, TRACE_CUE)["reply"] == CUE


def test_a_turn_with_no_reply_or_no_command_reads_as_nothing(tmp_path, monkeypatch):
    asked = []
    ex = auditor(tmp_path, Memory([]), Brain(), monkeypatch)
    monkeypatch.setattr(pa, "_traces", lambda ids: asked.append(ids) or {})
    turns, traces = go(ex._as_meant([{"id": 1, "reply": None, "command_id": None}]))
    assert asked == [[""]] and traces == {} and turns[0]["reply"] == ""

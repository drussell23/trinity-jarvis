"""The fast brain's decision call asked of two models on recorded turns
(``backend.core.brain_benchmark``). No test here reaches a provider: what a
model "answers" is a stand-in's stream, and a run's spend is what the
stand-in says it cost."""
from __future__ import annotations

import asyncio
import json
import sys
import types
from pathlib import Path
from typing import Any, Dict, List

import pytest

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from backend.core import brain_benchmark as bb  # noqa: E402
from backend.core import direct_dispatch as dd  # noqa: E402
from backend.core.ouroboros.governance.reasoning_stream import StreamedToolCall  # noqa: E402

NS = types.SimpleNamespace


def called(name, **args):
    return StreamedToolCall(index=0, call_id="c", name=name, arguments=json.dumps(args))


def answer(*calls):
    return NS(tool_calls=tuple(calls))


# ================================================================== what an answer decides
def test_an_answer_in_words_a_reflex_a_delegation_and_several_calls_are_told_apart():
    assert bb.decision_of(answer(), "Four.") == (bb.CONVERSATION, "", None)
    assert bb.decision_of(answer(called("open_for_user", target_app="Notes")), "") == ("open_for_user", "", None)
    assert bb.decision_of(answer(called("delegate", say="On it.", task="x")), "") == ("delegate", "", None)
    assert bb.decision_of(answer(called("a"), called("b")), "") == (bb.SEVERAL, "", None)


def test_an_app_task_is_read_with_the_effect_it_claimed_and_whether_the_code_would_let_it_run():
    local = called(dd.TOOL, say="Typing.", app_name="TextEdit", goal="type hello", effect="changes_local",
                   data_impact="none")
    assert bb.decision_of(answer(local), "", "type hello in text edit") == (dd.TOOL, "changes_local", True)
    assert bb.decision_of(answer(local), "", "type hello in text edit and send it") == (dd.TOOL, "changes_local", False)
    sends = called(dd.TOOL, say="Sending.", app_name="Messages", goal="write thanks", effect="communicates")
    assert bb.decision_of(answer(sends), "", "write thanks") == (dd.TOOL, "communicates", False)


def test_arguments_that_cannot_be_read_are_named_as_that_not_counted_as_a_decision():
    broken = StreamedToolCall(index=0, call_id="c", name="open_for_user", arguments='{"target_app": "No')
    assert bb.decision_of(answer(broken), "") == ("open_for_user:unreadable", "", None)
    shapeless = called(dd.TOOL, app_name=7)
    assert bb.decision_of(answer(shapeless), "") == (f"{dd.TOOL}:unreadable", "", False)


# ================================================================== the report
def sample(model, case, decision, *, first=0.5, total=1.0, usd=0.001, prompt=1000, cached=0, fault="", effect="",
           admitted=None, provider="p"):
    return bb.Sample(provider, model, case, 0, decision, effect, admitted, None if fault else first,
                     None if fault else total, prompt, cached, 20, usd, fault)


def test_each_model_is_summed_up_by_its_own_calls():
    asked = [bb.Case("what time is it"), bb.Case("open notes", ("open_for_user",)), bb.Case("type hello", ("operate_app",))]
    samples = [
        sample("a", 0, bb.CONVERSATION, first=0.2, total=0.4, cached=900),
        sample("a", 1, "open_for_user", first=0.6, total=0.7),
        sample("a", 2, dd.TOOL, first=1.0, total=1.6, effect="changes_local", admitted=True),
        sample("b", 0, "delegate", first=2.0, total=2.5),                    # acted where the turn only talked
        sample("b", 1, "delegate", first=3.0, total=3.5),
        sample("b", 2, "", fault="stall", usd=0.0),
    ]
    report = bb.summary(samples, asked, ["open_for_user"])
    a, b = report["p:a"], report["p:b"]
    assert a["calls"] == 3 and a["faults"] == {} and a["first_s"] == {"median": 0.6, "p90": 1.0}
    assert a["total_s"]["median"] == 0.7
    assert a["acted_as_the_recorded_turn_did"] == {"of": 3, "yes": 3}
    assert a["answered_on_a_lane_with_no_planner"] == 2                       # the reflex, and the admitted app_task
    assert a["decisions"] == {bb.CONVERSATION: 1, "open_for_user": 1, f"{dd.TOOL}(changes_local)": 1}
    assert a["prompt_tokens"] == 3000 and a["cache_read_ratio"] == 0.3 and a["usd"] == 0.003 and a["usd_per_call"] == 0.001
    assert b["calls"] == 3 and b["faults"] == {"stall": 1}
    assert b["acted_as_the_recorded_turn_did"] == {"of": 2, "yes": 1}
    assert b["answered_on_a_lane_with_no_planner"] == 0 and b["first_s"]["median"] == 2.5
    assert b["usd"] == 0.002 and b["usd_per_call"] == 0.001                    # a fault costs what it cost, and is not averaged in


def test_an_app_task_the_code_would_not_admit_is_not_counted_as_a_direct_lane():
    asked = [bb.Case("send it", ("operate_app",))]
    report = bb.summary([sample("a", 0, dd.TOOL, effect="communicates", admitted=False)], asked, [])
    assert report["p:a"]["answered_on_a_lane_with_no_planner"] == 0


def test_a_model_with_nothing_but_faults_has_no_numbers_made_up_for_it():
    report = bb.summary([sample("a", 0, "", fault="auth", usd=0.0)], [bb.Case("x")], [])
    only = report["p:a"]
    assert only["first_s"] == {"median": None, "p90": None} and only["usd_per_call"] is None
    assert only["cache_read_ratio"] == 0.0 and only["acted_as_the_recorded_turn_did"] == {"of": 0, "yes": 0}


# ================================================================== a run
def _stub_asks(monkeypatch, cost=0.01):
    order: List[Any] = []

    async def ask(provider, model, case, index, round_no, **_kw):
        order.append((round_no, index, model))
        return bb.Sample(provider, model, index, round_no, bb.CONVERSATION, first_s=0.1, total_s=0.2, usd=cost)
    monkeypatch.setattr(bb, "ask", ask)
    from backend.core import voice_two_brain as tb

    async def reflexes():
        return {}
    monkeypatch.setattr(tb, "reflexes", reflexes)
    return order


MODELS = [("doubleword", "fast"), ("claude", "other")]
THREE = [bb.Case("one"), bb.Case("two", ("open_for_user",)), bb.Case("three")]


def test_nothing_is_spent_without_a_budget(monkeypatch):
    order = _stub_asks(monkeypatch)
    with pytest.raises(ValueError):
        asyncio.run(bb.run(MODELS, limit=3, rounds=1, budget_usd=0.0, chosen=THREE))
    assert order == []


def test_every_case_is_asked_of_every_model_each_round_and_the_models_take_turns_to_go_first(monkeypatch):
    order = _stub_asks(monkeypatch)
    report = asyncio.run(bb.run(MODELS, limit=3, rounds=2, budget_usd=5.0, chosen=THREE))
    assert len(order) == 12 and report["spent_usd"] == 0.12 and report["stopped"] == ""
    assert order[:4] == [(0, 0, "fast"), (0, 0, "other"), (0, 1, "other"), (0, 1, "fast")]
    assert order[6:8] == [(1, 0, "other"), (1, 0, "fast")]                    # the second round starts the other way
    assert report["cases"] == 3 and report["rounds"] == 2 and len(report["samples"]) == 12


def test_a_run_stops_before_the_call_that_would_follow_its_budget(monkeypatch):
    order = _stub_asks(monkeypatch, cost=0.01)
    report = asyncio.run(bb.run(MODELS, limit=3, rounds=2, budget_usd=0.03, chosen=THREE))
    assert len(order) == 3 and report["spent_usd"] == 0.03
    assert report["stopped"] == "the budget of $0.03 was reached" and len(report["samples"]) == 3


def test_the_report_keeps_what_each_turn_ran_and_never_its_words(monkeypatch):
    _stub_asks(monkeypatch)
    secretish = [bb.Case("my made-up phrase nobody else says", ("open_for_user",), "turn-1")]
    report = asyncio.run(bb.run(MODELS, limit=1, rounds=1, budget_usd=1.0, chosen=secretish))
    assert report["asked"] == [{"ran": ["open_for_user"], "ref": "turn-1"}]
    assert "made-up phrase" not in json.dumps(report)


def test_every_model_asked_is_held_as_the_benchmarks_job_not_as_a_live_turn(monkeypatch):
    """The lane makes a call's job from its caller's name; the benchmark's
    is the benchmark pool's (``spend_pools``) for the lane's own model too,
    so a run never spends from, or looks like, the user's own turns."""
    from backend.core import spend_pools, voice_brain_lane as lane

    callers = []

    async def request(words):
        return [{"role": "user", "content": words}], []

    async def events(provider, model, messages, tools, caller, max_tokens):
        callers.append(caller)
        yield NS(content="Four.", final=False)
        yield NS(content="", final=True, tool_calls=(), usage={"prompt_tokens": 10, "completion_tokens": 2})
    monkeypatch.setattr(bb, "_request", request)
    monkeypatch.setattr(bb, "_events", events)
    sample = asyncio.run(bb.ask("doubleword", "fast", bb.Case("what is two plus two"), 3, 0))
    assert sample.decision == bb.CONVERSATION and callers == ["benchmark-3"]
    job = f"{lane.FAST}:{callers[0].rstrip('0123456789-')}"            # as voice_brain_lane.stream names it
    assert job == bb.JOB and spend_pools.pool_of(job).name == "benchmark"


# ================================================================== the cases
def test_the_cases_are_recorded_turns_with_a_known_outcome_that_memory_vouches_for(monkeypatch):
    from backend.core import turn_kind, voice_memory

    def trace(turn_id, *, outcome="answered", steps=(), interrupted=False, failed=False):
        spans = [{"name": f"step.{name}", "status": "ok", "ms": 900.0} for name in steps]
        spans.append({"name": "brain.fast", "status": "failed" if failed else "ok", "ms": 300.0})
        return {"turn_id": turn_id, "outcome": outcome, "interruption": "barge-in" if interrupted else "",
                "spans": spans, "milestones": {"fast_first_token": 200}}
    records = [trace("t1"), trace("t2", steps=("open_for_user",)), trace("t3", outcome="failed"),
               trace("t4", interrupted=True), trace("t5", failed=True), trace("t6"), trace("t7"),
               trace("t8", steps=("operate_app",)), trace("t9")]
    monkeypatch.setattr(turn_kind, "_read_traces", lambda: records)
    rows = {"t1": {"settled": True, "clean": True, "request": "Jarvis, what time is it"},
            "t2": {"settled": True, "clean": True, "request": "Open Notes"},        # said again later, written another way
            # Not vouched for, and not settled: never asked again, whatever words the row carries.
            "t6": {"settled": True, "clean": False, "why": "a secret was taken out", "request": "my code is here"},
            "t7": {"settled": False, "clean": True, "request": "still being written"},
            "t8": {"settled": True, "clean": True, "request": "open notes"},
            "t9": {"settled": True, "clean": True, "request": "type hello in text edit"}}
    seen: List[List[str]] = []

    class Memory:
        async def turn_hygiene(self, ids):
            seen.append(list(ids))
            return {i: rows[i] for i in ids if i in rows}
    monkeypatch.setattr(voice_memory, "get_voice_memory", lambda: Memory())
    monkeypatch.setattr(turn_kind, "without_address", lambda text: text.replace("Jarvis, ", ""))
    found = asyncio.run(bb.cases(10))
    assert seen == [["t1", "t2", "t6", "t7", "t8", "t9"]]                     # only turns whose outcome is known are asked about
    assert [(c.words, c.ran, c.ref) for c in found] == [
        ("type hello in text edit", (), "t9"), ("open notes", ("operate_app",), "t8"), ("what time is it", (), "t1")]
    assert [c.ref for c in asyncio.run(bb.cases(2))] == ["t9", "t8"]          # the newest, up to the limit


def test_no_sentence_and_no_model_is_written_into_the_benchmark():
    source = (REPO / "backend/core/brain_benchmark.py").read_text(encoding="utf-8")
    assert "claude-" not in source and "deepseek" not in source.lower()
    assert source.count("Case(") <= 2                                         # the class and the one place a recorded turn becomes one


def test_the_declared_settings_are_read_and_an_unread_policy_declares_no_budget(monkeypatch):
    from backend.core import policy_file
    monkeypatch.setattr(policy_file, "section", lambda name: {"budget_usd": "0.25", "cases": 20, "rounds": 2})
    assert bb.settings() == {"budget_usd": 0.25, "cases": 20, "rounds": 2}

    def unread(name):
        raise OSError("no file")
    monkeypatch.setattr(policy_file, "section", unread)
    assert bb.settings() == {"budget_usd": 0.0, "cases": 0, "rounds": 1}

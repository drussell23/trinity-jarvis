"""The cockpit says what O+V is doing: who it asks and which model, what it
waits for, when nothing moves, why a job failed, and the one line under the
prompt (operator, 2026-12-31). On models folded from the events the daemon
publishes, with the policy file's own limits, names and hint order."""
from __future__ import annotations

import dataclasses
import types

import pytest

from backend.core import policy_file
from backend.core.ouroboros.governance import _governance_state
from backend.core.ouroboros.ui import cockpit_blocks as b, cockpit_sources as cs
from backend.core.ouroboros.ui.cockpit_hints import hint_state, tab_title, troubled
from backend.core.ouroboros.ui.cockpit_render import hint_line, plain, render, scope_line
from backend.core.ouroboros.ui.cockpit_view_model import (
    LISTENING_QUIET, MIC_OFF, STREAM_UNAVAILABLE, AudioScopeView, CockpitViewModel, HintFacts, Limits, Money, OpView,
    Spend, fold, from_wire, to_wire, with_status,
)
from backend.core.ouroboros.ui.text_bounds import trim_model_id

QWEN, SONNET = "Qwen/Qwen3.5-35B-A3B-FP8", "claude-sonnet-5-6"
FACTS = cs.call_facts()
QUIET, LOST = FACTS["limits"].quiet_s, FACTS["limits"].failed_calls


class Story:
    """Events in order, as the spine hands them over."""

    def __init__(self):
        self.events = []

    def say(self, kind, at, ref="o-1", say="", **data):
        self.events.append({"seq": len(self.events) + 1, "kind": kind, "id": ref, "at": float(at), "who": "O+V",
                            "say": say, "data": data})
        return self

    def begun(self, at=100, ref="o-1", say="Fix the crash in compat.py", phase="generate"):
        return self.say("op.started", at, ref, say, op_id=f"id-{ref}").say("op.phase", at, ref, phase)

    def asks(self, at, ref="o-1", provider="doubleword", model=QWEN):
        return self.say("op.call", at, ref, provider=provider, model=model)

    def told(self, at, ref="o-1", provider="doubleword", ok=True, **data):
        return self.say("op.answer", at, ref, provider=provider, ok=ok, **data)

    def vm(self, **facts):
        return with_status(fold(CockpitViewModel(), self.events), hint_priority=cs.hint_priority(), **{**FACTS, **facts})


def texts(lines):
    return [plain(line) for line in lines]


def live(story, now, width=100, **facts):
    vm = story.vm(**facts)
    return texts(b.live_task(vm.live_ops[0], vm, width, now=now))


def ended(story, width=100, **facts):
    vm = story.vm(**facts)
    return b.finished_task(vm.ops[0], vm, width)


# -- who it asks -------------------------------------------------------------------------

@pytest.mark.parametrize("raw,want", [
    (QWEN, "Qwen3.5-35B-A3B"), ("Qwen/Qwen3.5-397B-A17B-FP8-dottxt", "Qwen3.5-397B-A17B"),
    ("nvidia/NVIDIA-Nemotron-3-Ultra-550B-A55B-NVFP4", "NVIDIA-Nemotron-3-Ultra-550B-A55B"),
    ("google/gemma-4-31B-it", "gemma-4-31B-it"), (SONNET, SONNET), ("x-Instruct", "x"), ("fp8", "fp8"), (None, ""), ("", "")])
def test_a_model_id_is_trimmed_of_its_packing_alone(raw, want):
    assert trim_model_id(raw) == want


@pytest.mark.parametrize("provider,model,want", [
    ("doubleword", QWEN, "DoubleWord · Qwen3.5-35B-A3B"), ("claude", SONNET, "Claude · sonnet-5-6"),
    ("prime", "m", "prime · m"), ("claude", "", "Claude"), ("", "", "")])
def test_a_job_names_its_provider_and_model(provider, model, want):
    assert b.model_label(OpView(ref="o-1", provider=provider, model=model), Story().vm()) == want


def test_a_working_job_shows_its_model_time_tokens_and_cost():
    story = Story().begun().asks(110).told(120, tokens_out=8200, usd=0.01).say("op.phase", 121, say="validate")
    assert live(story, 148) == ["⏺ Fix the crash in compat.py", "  ⎿  Testing…",
                                "  DoubleWord · Qwen3.5-35B-A3B · 48s · 8.2k tokens · $0.010"]


def test_it_shows_each_change_of_model():
    story = Story().begun().asks(110).told(111, ok=False).asks(112, provider="claude", model=SONNET)
    assert live(story, 113)[-1].startswith("  Claude · sonnet-5-6")


def test_a_live_title_keeps_its_own_full_stop():
    assert live(Story().begun(say="Fix the crash."), 101)[0] == "⏺ Fix the crash."


def test_before_it_asks_anyone_there_is_no_line_of_figures():
    assert live(Story().begun(), 101) == ["⏺ Fix the crash in compat.py", "  ⎿  Writing the change…"]


def test_tokens_and_cost_add_up_over_a_jobs_calls():
    story = Story().begun().asks(1).told(2, tokens_out=100, usd=0.02).asks(3).told(4, tokens_out=50, usd=0.01)
    op = story.vm().ops[0]
    assert (op.tokens_out, round(op.usd, 6), op.asking_since) == (150, 0.03, None)
    assert b.cost_of(op, story.vm(spend=Spend(9.0, {"id-o-1": 9.0}))) == pytest.approx(0.03)   # the calls' own reports
    assert b.cost_of(OpView(ref="o-1", op_id="x"), story.vm(spend=Spend(0.5, {"x": 0.5}))) == 0.5
    assert story.say("op.completed", 9).vm().ops[0].tokens_out == 150          # an ending with no count keeps it
    assert story.say("op.completed", 9, tokens_out=7).vm().ops[0].tokens_out == 7


def test_a_bad_figure_in_an_answer_counts_nothing():
    op = Story().begun().told(2, tokens_out="many", usd=-4).told(3, usd="x").vm().ops[0]
    assert (op.tokens_out, op.usd) == (0, 0.0)


# -- waiting, and no progress ---------------------------------------------------------------

def test_a_job_that_waits_for_a_model_says_which():
    story = Story().begun().asks(110)
    assert live(story, 110 + QUIET - 1)[1] == "  ⎿  Waiting for DoubleWord to answer…"
    assert live(story, 110 + QUIET)[1] == "  ⎿  Waiting for DoubleWord to answer (1m 0s)"


def test_a_job_in_which_nothing_happens_says_so():
    story = Story().begun(100)
    assert live(story, 100 + QUIET - 1)[1] == "  ⎿  Writing the change…"
    assert live(story, 100 + QUIET)[1] == "  ⎿  Writing the change: no progress for 1m 0s"
    assert live(story.say("op.tool", 150, say="Read(a.py)"), 100 + QUIET)[-1] == "  ⎿  Writing the change…"   # a step is progress


@pytest.mark.parametrize("op,limits,now", [(dict(last_at=1.0), Limits(), 999.0), (dict(), Limits(1.0), 999.0),
                                           (dict(last_at=1.0), Limits(1.0), None)])
def test_what_cannot_be_told_is_not_called_quiet(op, limits, now):
    assert b.quiet_for(OpView(ref="o-1", **op), CockpitViewModel(limits=limits), now) is None


def test_the_moving_line_says_no_progress_only_when_no_job_moves():
    story = Story().begun(100).begun(100, "o-2")
    line = lambda now: plain(b.spinner_line(story.vm(), 100, now=now))
    assert line(100 + QUIET) == "✻ Writing the change… no progress for 1m 0s (1m 0s · esc to steer)"
    story.say("op.phase", 130, "o-2", "generate")
    assert line(100 + QUIET) == "✻ Writing the change… (1m 0s · esc to steer)"


def test_a_narrow_moving_line_drops_the_tokens_then_the_time():
    vm = Story().begun(100).asks(101).told(102, tokens_out=8400).vm()
    full = "✻ Writing the change… (10s · ↓ 8.4k tokens · esc to steer)"
    line = lambda width: plain(b.spinner_line(vm, width, now=110))
    assert line(100) == full
    assert line(len(full) - 1) == "✻ Writing the change… (10s · esc to steer)"
    assert line(40) == "✻ Writing the change… (esc to steer)"


# -- how a job ended ------------------------------------------------------------------------

def test_a_failure_says_why_in_plain_words():
    story = Story().begun(say="Python 3.11.10 EOL in 9 months.").say(
        "op.cancelled", 133, reason="generation_failed", cause="cost_contract_violation")
    lines = ended(story)
    assert lines[0][0] == ("glyph.failed", "✗ ")
    assert texts(lines) == ["✗ Python 3.11.10 EOL in 9 months: failed, no code written",
                            "  ⎿  no DoubleWord model took it, and Claude isn't allowed for this kind of job",
                            "  ⎿  /why o-1", "  33s · $0.00"]


@pytest.mark.parametrize("data,want", [
    (dict(reason="generation_failed"), "no model gave me an answer I could use"),
    (dict(reason="generation_failed", cause="spend_cap"), "the budget is used up for now"),
    (dict(reason="some_new_code"), "some new code"), (dict(), "no reason was recorded")])
def test_the_reason_is_the_cause_when_one_is_known(data, want):
    assert b.reason_text(Story().begun().say("op.failed", 2, **data).vm().ops[0]) == want


@pytest.mark.parametrize("kind,data,failed,said", [
    ("op.failed", {}, True, "failed, no code written"),
    ("op.cancelled", dict(reason="generation_failed"), True, "failed, no code written"),
    ("op.cancelled", dict(reason="user_cancelled"), False, "stopped"),
    ("op.cancelled", dict(reason="task_cancelled"), False, "stopped"),
    ("op.completed", dict(outcome="landed", commit="abc"), False, "landed abc"),
    ("op.completed", dict(outcome="vetoed", rung="observe"), False, "not allowed in observe"),
    ("op.completed", dict(outcome="vetoed"), False, "not allowed"),
    ("op.completed", {}, False, "completed")])
def test_an_ending_is_a_failure_only_when_the_job_was_not_done(kind, data, failed, said):
    op = Story().begun().say(kind, 2, **data).vm().ops[0]
    assert (b.gave_up(op), b.outcome_text(op)) == (failed, said)


def test_a_failure_after_a_change_does_not_say_no_code_was_written():
    story = Story().begun().say("op.diff", 2, say="Updated a.py", path="a.py").say("op.failed", 3, reason="verify_regression")
    assert b.outcome_text(story.vm().ops[0]) == "failed"


def test_a_long_goal_is_one_line_until_expanded():
    story = Story().begun(say="word " * 60).say("op.failed", 2)
    first = texts(ended(story, 80))[0]
    assert len(first) <= 80 and first.endswith(": failed, no code written")
    assert len(ended(story, 80, expanded=True)) > len(ended(story, 80))


def test_a_jobs_start_is_not_a_second_block():
    screen = "\n".join(texts(render(Story().begun().vm(), 100, now=101)))
    assert screen.count("Fix the crash in compat.py") == 1


# -- the line under the prompt -------------------------------------------------------------------

TODAY = HintFacts(today=Money(0.34, 3.0))


def line(story, **facts):
    vm = story.vm(**{"hints": TODAY, **facts})
    left_name, left, _, right = hint_state(vm)
    return left_name, " · ".join(left), " · ".join(right)


def test_working():
    story = Story().begun().asks(2)
    assert line(story) == ("working", "esc to steer · ctrl+o for details",
                           "DoubleWord · Qwen3.5-35B-A3B · 1 job · $0.34 of $3.00")
    assert line(story, waiting=2)[2].endswith("1 job · 2 in line · $0.34 of $3.00")


def test_several_models_are_counted_and_one_is_named():
    story = Story().begun().asks(2).begun(3, "o-2").asks(4, "o-2")
    assert line(story, agent_tree_min_ops=2)[2] == "DoubleWord · Qwen3.5-35B-A3B · 2 agents · $0.34 of $3.00"
    story.asks(5, "o-2", "claude", SONNET)
    assert line(story, agent_tree_min_ops=2)[2] == "2 models · 2 agents · $0.34 of $3.00"
    assert line(story)[2] == "2 models · 2 jobs · $0.34 of $3.00"


def test_waiting():
    assert line(Story(), waiting=3) == ("waiting", "3 jobs in line", "$0.34 of $3.00 today")
    assert line(Story(), waiting=1, paused=True)[1] == "paused · 1 job in line"
    tight = dataclasses.replace(TODAY, memory_shed=1)
    assert line(Story(), waiting=3, paused=True, hints=tight)[1] == "waiting for memory · 3 jobs in line"
    assert line(Story().begun(), waiting=3)[0] == "working"


def test_nothing_to_do():
    assert line(Story()) == ("idle", "watching for work · ? for help", "$0.34 of $3.00 today")
    assert line(Story(), hints=HintFacts())[2] == ""                                  # no figure is made up
    more = dataclasses.replace(TODAY, senses_watched=5)
    assert line(Story(), hints=more, backlog=4)[2] == "$0.34 of $3.00 today"
    assert line(Story(), hints=more, backlog=4, expanded=True)[2] == "$0.34 of $3.00 today · watching 5 senses · 4 in backlog"


def test_needs_you():
    vm = Story().vm(hints=HintFacts(needs_you=1))
    assert hint_state(vm)[1] == ("1 thing needs you", "tab to see it")
    assert ("hint.alert", "1 thing needs you · tab to see it") in hint_line(vm, 80)
    assert hint_state(Story().vm(hints=HintFacts(needs_you=2)))[1][0] == "2 things need you"


def failing(times, provider="doubleword", story=None):
    story = story or Story().begun()
    for n in range(times):
        story.asks(10 + n, provider=provider).told(10 + n, provider=provider, ok=False)
    return story


def test_a_provider_that_stops_answering_is_said_in_amber():
    assert line(failing(LOST - 1))[0] == "working"
    story = failing(LOST, story=Story().begun().begun(3, "o-2").say("op.completed", 4, "o-2")).say("op.failed", 90)
    assert line(story) == ("trouble", "DoubleWord isn't answering · retrying", "1 failed")
    assert hint_line(story.vm(), 80)[1][0] == "hint.alert"
    assert line(failing(LOST, "claude", failing(LOST)))[1].startswith("DoubleWord and Claude aren't answering")


def test_one_answer_clears_it_and_a_stopped_call_says_nothing():
    assert troubled(failing(LOST).told(99).vm()) == ()
    assert troubled(failing(LOST - 1).told(99, ok=None).vm()) == ()
    assert troubled(failing(LOST).told(99, ok=None).vm()) == ("DoubleWord",)
    assert troubled(failing(LOST).vm(limits=Limits(QUIET, None))) == ()
    assert dict(Story().begun().say("op.answer", 2, ok=False).vm().failing) == {}
    assert dict(failing(1).vm().failing) == {"doubleword": 1} and dict(failing(2).told(99).vm().failing) == {"doubleword": 0}


def test_failed_jobs_are_counted_only_beside_the_trouble():
    assert "failed" not in line(Story().begun().say("op.failed", 2))[2]


def test_the_tab_counts_jobs():
    assert tab_title(Story().begun().vm()) == "O+V · 1 job"


@pytest.mark.parametrize("state,shown", [(MIC_OFF, False), (LISTENING_QUIET, True), (STREAM_UNAVAILABLE, True)])
def test_the_microphone_shows_only_while_it_has_something_to_say(state, shown):
    assert (scope_line(Story().vm(audio_scope=AudioScopeView(state=state)), 80) is not None) is shown


# -- where the facts come from ----------------------------------------------------------------------

def test_everything_survives_the_wire():
    vm = failing(2).asks(50).vm(waiting=3, paused=True, hints=TODAY)
    assert from_wire(to_wire(vm)) == vm


def test_the_queue_is_the_pools(monkeypatch):
    pool = types.SimpleNamespace(queue_depth=lambda: 3, is_paused=True)
    monkeypatch.setattr(_governance_state, "get_bound_bg_pool", lambda: pool)
    assert cs.queue_facts() == {"waiting": 3, "paused": True}
    pool.queue_depth = lambda: 0
    assert cs.queue_facts()["waiting"] == 0
    monkeypatch.setattr(_governance_state, "get_bound_bg_pool", lambda: None)
    assert cs.queue_facts() == {}
    monkeypatch.setattr(_governance_state, "get_bound_bg_pool", lambda: object())
    assert cs.queue_facts() == {}


@pytest.mark.parametrize("section", [
    {}, {"trouble": {"quiet_s": 0, "failed_calls": 3}, "provider_names": {}},
    {"trouble": {"quiet_s": True, "failed_calls": 3}, "provider_names": {}},
    {"trouble": {"quiet_s": 5, "failed_calls": True}, "provider_names": {}},
    {"trouble": {"quiet_s": 5, "failed_calls": 0}, "provider_names": {}},
    {"trouble": {"quiet_s": 5, "failed_calls": 1.5}, "provider_names": {}},
    {"trouble": {"quiet_s": 5, "failed_calls": 1}, "provider_names": 7}])
def test_limits_that_do_not_hold_are_not_used(monkeypatch, section):
    said = []
    monkeypatch.setattr(cs, "_say_once", said.append)
    monkeypatch.setattr(policy_file, "section", lambda name: section)
    assert cs.call_facts() == {} and len(said) == 1 and "no stall is said" in said[0]


def test_one_failed_call_may_be_the_limit(monkeypatch):
    monkeypatch.setattr(policy_file, "section", lambda name: {"trouble": {"quiet_s": 0.5, "failed_calls": 1}, "provider_names": {"a": "A"}})
    assert cs.call_facts() == {"limits": Limits(0.5, 1), "provider_names": {"a": "A"}}


def test_the_whole_spend_is_the_sessions_book_not_the_jobs_sum():
    governor = types.SimpleNamespace(spend_by_op=lambda: {"a": 0.1})
    assert cs.SpendTally(governor, lambda: 0.33).spend() == Spend(0.33, {"a": 0.1})
    assert cs.SpendTally(governor, lambda: 0.12345678).spend().total_usd == 0.123457
    assert cs.SpendTally(governor, lambda: 0.0).spend().total_usd == 0.0
    assert cs.SpendTally(governor, lambda: None).spend().total_usd == 0.1


def test_the_sessions_book_is_the_harnesss(monkeypatch):
    from backend.core.ouroboros.battle_test import harness
    monkeypatch.setattr(harness, "get_active_cost_tracker", lambda: types.SimpleNamespace(total_spent=0.25))
    assert cs.session_spent() == 0.25
    monkeypatch.setattr(harness, "get_active_cost_tracker", lambda: None)
    assert cs.session_spent() is None
    monkeypatch.setattr(harness, "get_active_cost_tracker", lambda: object())
    assert cs.session_spent() is None


# -- why a job was started -----------------------------------------------------------------------------

@pytest.mark.parametrize("source,want", [("test_failure", ["  ⎿  Why: a test is failing"]),
                                         ("new_kind", ["  ⎿  Why: new kind"]), ("", [])])
def test_a_job_says_why_it_was_started(source, want):
    story = Story().say("op.started", 1, say="Fix it", source=source).say("op.phase", 1, say="generate")
    assert live(story, 2) == ["⏺ Fix it", *want, "  ⎿  Writing the change…"]
    vm = story.vm()
    assert texts(b.live_task(vm.live_ops[0], vm, 100, compact=True)) == ["⏺ Fix it", "  ⎿  Writing the change…"]
    story.say("op.failed", 3)
    assert [t for t in texts(ended(story)) if "Why:" in t] == []
    assert [t for t in texts(ended(story, expanded=True)) if "Why:" in t] == want


def test_a_second_start_that_names_no_source_keeps_the_first():
    story = Story().say("op.started", 1, source="roadmap", op_id="id-1").say("op.started", 2)
    assert (story.vm().ops[0].source, story.vm().ops[0].op_id) == ("roadmap", "id-1")

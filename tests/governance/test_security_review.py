"""The security review of what the engine wrote (``governance.security_reviewer``), through the real GATE."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from backend.core import policy_file
from backend.core.ouroboros.governance import protected_zones, rt_gate, security_reviewer as sr, self_landing
from backend.core.ouroboros.governance.op_context import OperationPhase
from backend.core.ouroboros.governance.orchestrator import GovernedOrchestrator
from backend.core.ouroboros.governance.phase_runners.gate_runner import GATERunner
from backend.core.ouroboros.governance.risk_engine import RiskTier
from tests.governance.phase_runner.test_gate_runner_parity import _clean_env, _gate_ctx, _orch  # noqa: F401
from tests.support import fake_credentials as fake
from tests.support.security_review import answers

OLD, NEW = "a = 1\nb = 2\n", "a = 1\nb = 3\n"
WROTE = [("backend/core/clock.py", OLD, NEW)]


@pytest.fixture(autouse=True)
def easy_floor(monkeypatch):
    """No resting floor: what is seen here is the review's own say."""
    monkeypatch.setenv("JARVIS_MIN_RISK_TIER", "safe_auto")


# -- what is reviewed ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("paths, demands, expected", [
    (["backend/core/clock.py"], (), True), (["tests/core/test_clock.py"], (), True), (["docs/a.md"], (), False),
    (["docs/a.md", "backend/core/clock.py"], (), True), (["backend/core/clock.py"], ("large",), False), ([], (), False),
    (["docs\\a.md"], (), False), (["package.json"], (), True)])
def test_all_but_documents_and_what_a_person_sees_anyway(paths, demands, expected):
    assert sr.wanted(paths, demands) is expected


def test_without_the_rule_a_document_is_reviewed_too(monkeypatch):
    monkeypatch.setattr(self_landing, "rule", lambda: None)
    assert sr.wanted(["docs/a.md"])


# -- what is asked ---------------------------------------------------------------------------------------------

async def test_the_change_and_the_instructions_are_in_the_question(monkeypatch):
    asked = answers(monkeypatch)
    secret = f'KEY = "{fake.ANTHROPIC_KEY}"\n'
    assert (await sr.review([*WROTE, ("backend/core/new.py", "", secret)], "a better clock")).verdict is sr.Verdict.PASS
    prompt, how = asked[0]
    for part in ("-b = 2", "+b = 3", "b/backend/core/clock.py", "b/backend/core/new.py", "a better clock", '"verdict"'):
        assert part in prompt
    assert fake.ANTHROPIC_KEY not in prompt
    assert how == {"caller_id": "security_review", "max_tokens": 8000, "timeout_s": 180.0}
    await sr.review(WROTE, "a better clock")
    mark = [line for line in prompt.splitlines() if line.startswith("=== ")]
    assert len(set(mark)) == 1 and len(mark) == 2 and mark[0] not in asked[1][0]              # it cannot be known beforehand


async def test_the_router_hands_the_whole_question_to_claude_as_the_review_job(monkeypatch):
    from backend.core.claude_lane_transport import how_asked
    from backend.core.ouroboros import claude_fallback
    seen = []

    async def claude_inference(prompt, caller_id="", **more):
        seen.append((prompt, caller_id))
        return '{"verdict": "warn", "summary": "look", "findings": ["a:1 x"]}'
    monkeypatch.setattr(claude_fallback, "claude_inference", claude_inference)
    monkeypatch.setattr(rt_gate, "local_tier_enabled", lambda: False)
    monkeypatch.setattr(rt_gate, "admitted_cloud_tiers", lambda names: ("claude",))
    assert await sr.review(WROTE, "x") == sr.Review(sr.Verdict.WARN, "look")
    assert "+b = 3" in seen[0][0] and "Answer with one JSON object" in seen[0][0]
    assert how_asked(f"ouroboros:{seen[0][1]}") == how_asked("ouroboros:review") != how_asked("ouroboros:unknown")


async def test_a_model_that_gives_no_clear_answer_leaves_it_to_the_next(monkeypatch):
    async def local(*a, **k):
        return "Looks safe."

    async def claude(*a, **k):
        return '{"verdict": "block", "summary": "a hole", "findings": ["a:1 x"]}'
    monkeypatch.setattr(rt_gate, "local_tier_enabled", lambda: True)
    monkeypatch.setattr(rt_gate, "admitted_cloud_tiers", lambda names: ("claude",))
    monkeypatch.setattr(rt_gate, "_try_local", local)
    monkeypatch.setattr(rt_gate, "_try_claude", claude)
    assert (await sr.review(WROTE, "x")).verdict is sr.Verdict.BLOCK


# -- what an answer means --------------------------------------------------------------------------------------

@pytest.mark.parametrize("raw, verdict", [
    ('{"verdict": "pass", "summary": "fine", "findings": []}', sr.Verdict.PASS),
    ('```json\n{"verdict": "block", "summary": "x", "findings": ["a"]}\n```', sr.Verdict.BLOCK),
    ('{"verdict": "warn", "findings": ["a:1 b"]}', sr.Verdict.WARN)])
def test_a_clear_answer_is_taken(raw, verdict):
    assert sr.understood(raw).verdict is verdict


@pytest.mark.parametrize("raw", [
    None, "", "This looks safe to me.", '{"verdict": "pass", "summary": "fine", "findings": [', '{"verdict": "pass"}',
    '{"verdict": "safe", "findings": []}', '{"verdict": "not_done", "findings": []}', '{"verdict": "pass", "findings": ["a hole"]}',
    '{"verdict": "pass", "findings": "none"}', '{"verdict": "pass", "findings": ""}', '{"verdict": "warn", "findings": "x"}', '[1]', '{"verdict": ["pass"], "findings": []}'])
def test_anything_else_is_not_a_pass(raw):
    assert sr.understood(raw) is None


def test_a_summary_is_one_short_line_and_falls_back_to_the_findings():
    said = sr.understood(json.dumps({"verdict": "warn", "summary": "a\n\nb" * 200, "findings": []})).summary
    assert len(said) == 200 and "\n" not in said
    assert sr.understood('{"verdict": "warn", "findings": ["x:1 y", "z"]}').summary == "x:1 y z"


# -- what did not happen is not a pass -------------------------------------------------------------------------

@pytest.mark.parametrize("raw", ["looks fine", '{"verdict": "pass"}'])
async def test_no_clear_answer_is_not_done(monkeypatch, raw):
    answers(monkeypatch, raw=raw)
    assert (await sr.review(WROTE, "x")).verdict is sr.Verdict.NOT_DONE


@pytest.mark.parametrize("written, why", [
    ([], "not known"), ([("a.py", "", "x" * 70000)], "too long"), ([("a.py", OLD, " \n")], "failed")])
async def test_what_cannot_be_read_whole_is_not_asked_about(monkeypatch, written, why):
    asked = answers(monkeypatch)
    done = await sr.review(written, "x")
    assert done.verdict is sr.Verdict.NOT_DONE and why in done.summary and not asked


@pytest.mark.parametrize("section", [None, {}, {"max_chars": 10, "answer_tokens": 10}, *(
    {"max_chars": 60000, "answer_tokens": 8000, "timeout_s": bad} for bad in (0, -1, True, "180", float("inf"), float("nan")))])
async def test_a_policy_that_does_not_hold_reviews_nothing(monkeypatch, section):
    asked, real = answers(monkeypatch), policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda name: section if name == "security_review" else real(name))
    assert (await sr.review(WROTE, "x")).verdict is sr.Verdict.NOT_DONE and not asked


async def test_a_cancellation_passes_through(monkeypatch):
    async def gate_completion(*a, **k):
        raise asyncio.CancelledError
    monkeypatch.setattr(rt_gate, "gate_completion", gate_completion)
    with pytest.raises(asyncio.CancelledError):
        await sr.review(WROTE, "x")


# -- GATE ------------------------------------------------------------------------------------------------------

def gate(tmp_path, name="a.py", tier=RiskTier.SAFE_AUTO, demands=(), new="x = 1\n", history=()):
    import dataclasses
    ctx = dataclasses.replace(_gate_ctx(tmp_path), review_demands=tuple(demands), target_files=(name,),
                              generation=SimpleNamespace(venom_edit_history=history))
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("pass\n")
    candidate = {"candidate_id": "c", "file_path": name, "full_content": new}
    orch = _orch(tmp_path)
    return orch, asyncio.run(GATERunner(orch, None, candidate, tier).run(ctx))


def test_a_pass_changes_nothing(monkeypatch, tmp_path):
    asked = answers(monkeypatch)
    _, result = gate(tmp_path)
    assert result.artifacts["risk_tier"] is RiskTier.SAFE_AUTO and result.next_ctx.review_demands == ()
    assert len(asked) == 1 and "+x = 1" in asked[0][0]


@pytest.mark.parametrize("how, why", [({"verdict": "warn", "summary": "odd"}, "security_review: odd"),
                                      ({"raw": "no idea"}, "security_review: not done, ")])
@pytest.mark.parametrize("tier", [RiskTier.SAFE_AUTO, RiskTier.APPROVAL_REQUIRED])
def test_a_warning_or_no_review_asks_for_a_person(monkeypatch, tmp_path, how, why, tier):
    answers(monkeypatch, **how)
    _, result = gate(tmp_path, tier=tier)
    assert result.artifacts["risk_tier"] is RiskTier.APPROVAL_REQUIRED
    assert [d for d in result.next_ctx.review_demands if d.startswith(why)]                   # the Sentinel may not answer


def test_a_block_ends_the_operation(monkeypatch, tmp_path):
    answers(monkeypatch, verdict="block", summary="runs what it is sent")
    orch, result = gate(tmp_path)
    assert result.next_phase is None and result.next_ctx.phase is OperationPhase.CANCELLED
    assert "security_review_blocked: runs what it is sent" in result.next_ctx.terminal_reason_code
    assert orch.ledger_records


@pytest.mark.parametrize("case", [{"name": "docs/a.md", "new": "hello\n"}, {"demands": ("delete_operation",)},
                                  {"tier": RiskTier.BLOCKED}])
def test_what_needs_no_review_is_not_paid_for(monkeypatch, tmp_path, case):
    asked = answers(monkeypatch)
    gate(tmp_path, **case)
    assert not asked


def test_what_another_check_of_gate_put_to_a_person_is_not_paid_for(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_MIN_RISK_TIER", "approval_required")
    asked = answers(monkeypatch)
    _, result = gate(tmp_path)
    assert result.artifacts["risk_tier"] is RiskTier.APPROVAL_REQUIRED and not asked


def test_a_file_the_tool_loop_wrote_is_reviewed_too(monkeypatch, tmp_path):
    asked = answers(monkeypatch)
    (tmp_path / "helper.py").write_text("h = 7\n")
    gate(tmp_path, history=({"path": "helper.py"},))
    assert "+h = 7" in "".join(prompt for prompt, _ in asked)


def test_what_was_written_and_never_read_is_not_reviewed_but_asked_about(monkeypatch, tmp_path):
    from backend.core.ouroboros.governance import semantic_guardian
    monkeypatch.setattr(semantic_guardian.SemanticGuardian, "inspect_batch", lambda self, pairs: 1 / 0)
    asked = answers(monkeypatch)
    _, result = gate(tmp_path)
    assert result.artifacts["risk_tier"] is RiskTier.APPROVAL_REQUIRED and not asked


def test_a_candidate_whose_files_gate_cannot_see_asks_for_a_person(monkeypatch, tmp_path):
    asked = answers(monkeypatch)
    result = asyncio.run(GATERunner(_orch(tmp_path), None, {"candidate_id": "c", "patches": {}}, RiskTier.SAFE_AUTO).run(
        _gate_ctx(tmp_path)))
    assert result.artifacts["risk_tier"] is RiskTier.APPROVAL_REQUIRED and not asked
    assert any("what was written is not known" in demand for demand in result.next_ctx.review_demands)


# -- the inline GATE ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("verdict, tier, expected", [
    ("pass", RiskTier.NOTIFY_APPLY, RiskTier.NOTIFY_APPLY), ("warn", RiskTier.SAFE_AUTO, RiskTier.APPROVAL_REQUIRED),
    ("block", RiskTier.APPROVAL_REQUIRED, RiskTier.BLOCKED), ("warn", RiskTier.ORDER_2_GOVERNANCE, RiskTier.ORDER_2_GOVERNANCE)])
async def test_the_inline_gate_says_the_same(monkeypatch, tmp_path, verdict, tier, expected):
    asked = answers(monkeypatch, verdict=verdict)
    after, why = await GovernedOrchestrator._security_review(_gate_ctx(tmp_path), tier, {"x": 1}, WROTE)
    assert after is expected and why.startswith(sr.BLOCKED) is (verdict == "block")
    assert bool(asked) is (tier.value < RiskTier.BLOCKED.value)


async def test_the_inline_gate_reviews_no_document_and_nothing_without_a_candidate(monkeypatch, tmp_path):
    asked = answers(monkeypatch)
    for candidate, wrote in ((None, WROTE), ({"x": 1}, [("docs/a.md", "", "x")])):
        assert await GovernedOrchestrator._security_review(_gate_ctx(tmp_path), RiskTier.SAFE_AUTO, candidate, wrote) == (
            RiskTier.SAFE_AUTO, "")
    assert not asked


def test_the_engine_may_not_change_its_own_review():
    for name in ("backend/core/ouroboros/governance/security_reviewer.py", "tests/governance/test_security_review.py"):
        assert protected_zones.zone_of(name, ".").zone == "verification_integrity"

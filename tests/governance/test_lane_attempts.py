"""A lane's expected attempts come from its own judged attempts, and rank lanes only when both have a record."""
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from backend.core import policy_file
from backend.core.ouroboros.governance import candidate_generator as cg
from backend.core.ouroboros.governance import lane_attempts as la
from backend.core.ouroboros.governance import lane_descriptor
from backend.core.ouroboros.governance import metered_claude, paid_lanes
from backend.core import spend_estimate as se
from backend.core.ouroboros.governance.phase_runners import validate_runner as VR

CTX = SimpleNamespace(provider_route="immediate", task_complexity="trivial", op_id="op-1")
CLASS = "immediate:trivial"


class Pool:
    """A generation result, as far as an attempt is known by it."""

    def __init__(self, model="m"):
        self.model_id, self.provider_name = model, "doubleword"


def verdict(passed, why=None):
    return SimpleNamespace(passed=passed, failure_class=why)


@pytest.fixture(autouse=True)
def ledger(tmp_path, monkeypatch):
    path = tmp_path / "attempts.json"
    monkeypatch.setattr(la, "ledger_path", lambda: path)
    monkeypatch.delenv("JARVIS_MAX_VALIDATE_RETRIES", raising=False)
    la.reset_for_tests()
    yield path
    la.reset_for_tests()


def declare(monkeypatch, attempts):
    real = policy_file.section
    section = {k: v for k, v in real(la.SECTION).items() if k != la.KEY}
    if attempts is not None:
        section[la.KEY] = attempts
    monkeypatch.setattr(policy_file, "section", lambda name: section if name == la.SECTION else real(name))


def fill(model, passed, failed, wanted=CLASS):
    for ok in [True] * passed + [False] * failed:
        assert la._LEDGER.keep({"at": time.time(), "model": model, "class": wanted, "passed": ok})


def keep(*attempts):
    async def go():
        for pool, verdicts in attempts:
            la.keep_soon(CTX, pool, verdicts)
        await la.settled()
    asyncio.run(go())
    return la._LEDGER.records()


@pytest.mark.parametrize("verdicts, said", [
    ([verdict(True)], True),
    ([verdict(False, "test"), verdict(True)], True),
    ([verdict(False, "infra"), verdict(True)], True),
    ([verdict(False, "test"), verdict(False, "build")], False),
    ([verdict(False, "infra")], None),
    ([verdict(False, "budget")], None),
    ([verdict(False, "no_covering_test")], None),
    ([verdict(False, "test"), verdict(False, "infra")], None),
    ([verdict(False, "test"), None], None),
    ([verdict(False)], None),
    ([], None),
])
def test_only_a_candidates_own_failure_counts_against_its_lane(verdicts, said):
    assert la.verdict_of(verdicts) is said


def test_a_record_is_structure_only(ledger):
    [record] = keep((Pool("glm"), [verdict(False, "test")]))
    assert {k: v for k, v in record.items() if k != "at"} == {"model": "glm", "class": CLASS, "passed": False}
    assert json.loads(ledger.read_text())["schema"] == la.SCHEMA


def test_one_pool_judged_again_is_one_attempt_and_another_pool_is_another():
    first, second = Pool(), Pool()
    failed = [verdict(False, "test")]
    assert len(keep((first, failed), (first, failed), (second, failed))) == 2


def test_an_unnamed_model_and_an_unjudged_attempt_are_not_kept():
    assert keep((Pool(""), [verdict(True)]), (Pool(), [verdict(False, "infra")])) == []


@pytest.mark.parametrize("rate, most, calls", [(1.0, 3, 1.0), (0.0, 3, 3.0), (0.5, 3, 1.75), (0.5, 1, 1.0), (0.5, 0, 1.0)])
def test_the_expected_calls_are_the_sum_of_each_attempts_chance_of_being_needed(rate, most, calls):
    assert la.calls_expected(rate, most) == pytest.approx(calls)


def rec(model, wanted, passed):
    return {"model": model, "class": wanted, "passed": passed}


def test_the_class_is_read_first_then_the_model_then_nothing():
    rows = [rec("m", CLASS, True)] * 2 + [rec("m", "standard:complex", False)] * 2 + [rec("other", CLASS, False)] * 9
    assert la.pass_rate("m", CLASS, rows, 2) == 1.0
    assert la.pass_rate("m", CLASS, rows, 3) == 0.5
    assert la.pass_rate("m", CLASS, rows, 5) is None


def test_every_model_needs_a_track_record_or_each_is_one_call(monkeypatch):
    fill("bad", 0, 5)
    assert asyncio.run(la.expected_attempts(["bad", "new"], CTX)) == [1.0, 1.0]
    fill("new", 5, 0)
    assert asyncio.run(la.expected_attempts(["bad", "new"], CTX)) == [3.0, 1.0]
    monkeypatch.setenv("JARVIS_MAX_VALIDATE_RETRIES", "0")
    assert asyncio.run(la.expected_attempts(["bad", "new"], CTX)) == [1.0, 1.0]


@pytest.mark.parametrize("attempts", [
    None, {"max_records": 9, "max_age_s": 9}, {"max_records": 9, "max_age_s": 9, "min_samples": 0},
    {"max_records": 9, "max_age_s": 9, "min_samples": 10}, {"max_records": 9, "max_age_s": 9, "min_samples": True},
    {"max_records": 0, "max_age_s": 9, "min_samples": 1},
])
def test_without_sound_bounds_nothing_is_kept_or_predicted_and_that_is_said_once(monkeypatch, ledger, caplog, attempts):
    fill("a", 0, 5)
    la._LEDGER.reset()
    declare(monkeypatch, attempts)
    before = ledger.read_text()
    assert asyncio.run(la.expected_attempts(["a", "a"], CTX)) == [1.0, 1.0]
    keep((Pool(), [verdict(True)]))
    assert ledger.read_text() == before
    assert len([r for r in caplog.records if "allocator.attempts" in r.getMessage()]) == 1


def test_the_policys_own_block_is_sound():
    assert la._policy() == {"max_records": 600, "max_age_s": 1209600.0, "min_samples": 5}


# ---------------------------------------------------------------- the ladder's seam
def judged(results, best=None, pending=None, pool=None):
    async def go():
        found = VR._judged(CTX, pool or Pool(), results, best, pending)
        await la.settled()
        return found
    return asyncio.run(go())


def test_the_ladder_keeps_a_pass_and_a_failure_and_an_attempt_with_a_terminal():
    held = object()
    assert judged([({}, verdict(True), 0.1)], best={}) is None
    assert judged([({}, verdict(False, "build"), 0.1)], pending=held) is held
    assert judged([({}, verdict(False, "test"), 0.1), RuntimeError("boom")]) is None
    assert [r["passed"] for r in la._LEDGER.records()] == [True, False]


def test_the_identical_failure_rule_is_asked_only_when_nothing_passed_and_nothing_is_held(monkeypatch):
    asked = []
    monkeypatch.setattr(VR, "_identical_failure_terminal", lambda *a: asked.append(a) or "refused")
    failed = [({}, verdict(False, "test"), 0.1)]
    assert judged(failed, best={}) is None and judged(failed, pending="held") == "held" and asked == []
    assert judged(failed) == "refused" and len(asked) == 1


def test_a_record_that_cannot_be_kept_never_stops_the_ladder(monkeypatch):
    monkeypatch.setattr(la, "keep_soon", lambda *a: 1 / 0)
    monkeypatch.setattr(VR, "_identical_failure_terminal", lambda *a: "refused")
    assert judged([({}, verdict(False, "test"), 0.1)]) == "refused"


# ---------------------------------------------------------------- the ranking
@pytest.fixture
def ranked(monkeypatch):
    """The generator's ranking with DoubleWord at 1 cent a call and Claude at 2."""
    price = {"cheap": 0.01, "dear": 0.02}

    async def forecast(_lane, model, **_kw):
        return SimpleNamespace(usd=price[model])
    monkeypatch.setattr(se, "forecast", forecast)
    monkeypatch.setattr(metered_claude, "asked_by_a_person", lambda _ctx: True)
    monkeypatch.setattr(paid_lanes, "allowed_verdict", lambda _lane: SimpleNamespace(allowed=True))
    monkeypatch.setattr(lane_descriptor, "_down", lambda _lane: "")
    gen = SimpleNamespace(_primary=SimpleNamespace(_model="cheap"), _fallback=SimpleNamespace(_model="dear"))
    return lambda: asyncio.run(cg.CandidateGenerator._asked_goal_tries_primary_first(gen, CTX))


def test_the_cheaper_call_goes_first_until_its_retries_cost_more(ranked):
    assert ranked() is True                              # no track record: one call each
    fill("cheap", 0, 5)
    assert ranked() is True                              # only one lane has a record
    fill("dear", 5, 0)
    assert ranked() is False                             # 3 x $0.01 against 1 x $0.02


def test_a_cheap_lane_that_mostly_passes_still_goes_first(ranked):
    fill("cheap", 4, 1)
    fill("dear", 5, 0)
    assert ranked() is True                              # 1.24 x $0.01 against $0.02

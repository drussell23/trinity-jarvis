"""A lane that fails one operation the same way again gets no further attempt.

North Star design 2.5: a failed attempt is known by its failure signature (error
class, failing test, validator verdict), and "when the same signature recurs twice
on one task, no further attempt on that lane is admitted". These are the rule's
parts on their own -- the signature, the count per operation and lane, the bound
from the policy, the refusal and what it says. The ladder that asks is in
``phase_runner/test_identical_failure_ends_the_ladder.py``.

Nothing here reaches a model, a subprocess or the network: every verdict is built
by hand, and every count lives in a tracker the test made.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.core import policy_file
from backend.core.ouroboros.governance import identical_failure as idf
from backend.core.ouroboros.governance.op_context import ValidationResult

X, Y = "tests/test_widget.py::test_x", "tests/test_widget.py::test_y"
_GOVERNANCE = Path(__file__).resolve().parents[2] / "backend" / "core" / "ouroboros" / "governance"
_POLICY_SECTION = policy_file.section


def failed(*tests, error="AssertionError", verdict="test"):
    """A failed candidate's verdict, as VALIDATE records it."""
    return ValidationResult(
        passed=False, best_candidate=None, validation_duration_s=0.01, error=f"validation failed: {verdict}",
        failure_class=verdict, failed_node_ids=tuple(tests), error_class=error,
    )


def passed():
    return ValidationResult(passed=True, best_candidate={"candidate_id": "c0"}, validation_duration_s=0.01, error=None)


class Pool:
    """One pool of candidates a lane generated."""

    def __init__(self, provider="doubleword", model="model-a"):
        self.provider_name, self.model_id = provider, model


def rule(monkeypatch, block):
    """The policy's allocator section holding *block* as its bound (None: no bound)."""
    real = _POLICY_SECTION
    section = dict(real(idf.SECTION))
    section.pop(idf.KEY, None)
    if block is not None:
        section[idf.KEY] = block
    monkeypatch.setattr(policy_file, "section", lambda name: section if name == idf.SECTION else real(name))
    monkeypatch.setattr(idf, "_SAID", set())


def attempts(book, verdicts, op="op-1", pool=Pool):
    """Each list of sibling verdicts as one more failed attempt -- a fresh pool -- on *op*."""
    return [idf.after_failed_attempt(op_id=op, generation=pool(), validations=v, tracker=book) for v in verdicts]


# ---------------------------------------------------------------------------
# The signature
# ---------------------------------------------------------------------------

def test_the_same_failure_has_the_same_signature():
    assert idf.signature(failed(X, Y)) == idf.signature(failed(Y, X, X)) == ("test", "AssertionError", (X, Y))


def test_a_different_failing_test_is_a_different_signature():
    assert idf.signature(failed(X)) != idf.signature(failed(Y))
    assert idf.signature(failed(X)) != idf.signature(failed(X, Y))


def test_a_different_error_class_is_a_different_signature():
    assert idf.signature(failed(X, error="TypeError")) != idf.signature(failed(X, error="AssertionError"))


def test_a_different_validator_verdict_is_a_different_signature():
    assert idf.signature(failed(X, verdict="build")) != idf.signature(failed(X, verdict="test"))


def test_reading_a_signature_changes_nothing():
    verdict = failed(X)
    before = repr(verdict)
    assert idf.signature(verdict) == idf.signature(verdict)
    assert repr(verdict) == before


@pytest.mark.parametrize("verdict", [None, passed(), failed(error=""), object()])
def test_a_verdict_without_a_cause_has_no_signature(verdict):
    assert idf.signature(verdict) is None


def test_an_error_class_alone_or_a_failing_test_alone_is_a_signature():
    assert idf.signature(failed(error="ImportError", verdict="build")) == ("build", "ImportError", ())
    assert idf.signature(failed(X, error="")) == ("test", "", (X,))


def test_the_failing_tests_fall_back_to_the_digests_list():
    verdict = ValidationResult(passed=False, best_candidate=None, validation_duration_s=0.01, error="failed",
                               failure_class="test", failed_tests=(X,))
    assert idf.signature(verdict) == ("test", "", (X,))


def test_a_verdict_that_cannot_be_read_has_no_signature():
    class Unreadable:
        passed = False

        @property
        def failed_node_ids(self):
            raise RuntimeError("unreadable")

    assert idf.signature(Unreadable()) is None


def test_an_attempt_is_its_failed_siblings_in_any_order():
    one, other = failed(X), failed(Y, error="TypeError")
    assert idf.attempt_signature([one, other, one]) == idf.attempt_signature([other, one])
    assert idf.attempt_signature([one]) != idf.attempt_signature([one, other])


@pytest.mark.parametrize("siblings", [
    [], [None], [failed(X), None], [failed(X), passed()], [failed(X), failed(error="")],
])
def test_an_attempt_that_is_only_partly_known_has_no_signature(siblings):
    assert idf.attempt_signature(siblings) is None


def test_the_fingerprint_names_one_signature():
    one, other = idf.attempt_signature([failed(X)]), idf.attempt_signature([failed(Y)])
    assert idf.fingerprint(one) == idf.fingerprint(idf.attempt_signature([failed(X)]))
    assert idf.fingerprint(one) != idf.fingerprint(other)
    assert len(idf.fingerprint(one)) == 64


def test_the_lane_is_the_attempts_provider_and_model():
    assert idf.lane_of(Pool("doubleword", "model-a")) == "doubleword/model-a"
    assert idf.lane_of(Pool("claude", "")) == "claude"
    assert idf.lane_of(Pool("", "model-a")) == "" and idf.lane_of(object()) == ""


# ---------------------------------------------------------------------------
# What VALIDATE records for it
# ---------------------------------------------------------------------------

def test_a_verdict_holds_the_error_class_and_each_failing_test_once():
    results = [SimpleNamespace(test_result=SimpleNamespace(failed_tests=(X, Y))), SimpleNamespace(test_result=None),
               SimpleNamespace(test_result=SimpleNamespace(failed_tests=(Y, "", X)))]
    assert ValidationResult.reported_failures(results) == (X, Y)
    assert ValidationResult.reported_failures(()) == ()
    assert failed(X).error_class == "AssertionError" and passed().error_class == ""


def test_validate_stamps_both_on_its_verdict():
    source = (_GOVERNANCE / "orchestrator.py").read_text(encoding="utf-8")
    assert 'error_class=str(getattr(_digest, "error_class", "") or "")' in source
    assert "failed_node_ids=ValidationResult.reported_failures(multi.adapter_results)" in source


# ---------------------------------------------------------------------------
# The bound
# ---------------------------------------------------------------------------

def test_the_policy_holds_the_designs_number():
    """Design 2.5: "recurs twice"."""
    found = idf.policy()
    assert found is not None and found.recurrences == 2 and found.ttl_s > 0


@pytest.mark.parametrize("block", [
    None, {}, "twice", {"recurrences": 2}, {"ttl_s": 3600}, {"recurrences": 0, "ttl_s": 3600},
    {"recurrences": True, "ttl_s": 3600}, {"recurrences": 2.5, "ttl_s": 3600}, {"recurrences": "2", "ttl_s": 3600},
    {"recurrences": 2, "ttl_s": 0}, {"recurrences": 2, "ttl_s": True}, {"recurrences": 2, "ttl_s": float("inf")},
    {"recurrences": 2, "ttl_s": float("nan")},
])
def test_an_absent_or_unsound_bound_turns_the_rule_off(monkeypatch, block):
    rule(monkeypatch, block)
    assert idf.policy() is None
    assert attempts(idf.IdenticalFailureTracker(), [[failed(X)]] * 4) == [None] * 4


def test_a_missing_bound_is_said_once(monkeypatch):
    said = []
    rule(monkeypatch, None)
    monkeypatch.setattr(idf.logger, "warning", lambda msg, *args: said.append(msg % args))
    assert idf.policy() is None and idf.policy() is None
    assert len(said) == 1 and "allocator.identical_failure" in said[0] and "no attempt is refused" in said[0]


def test_an_unreadable_policy_turns_the_rule_off(monkeypatch):
    def unreadable(name):
        raise OSError("the policy file cannot be read")

    monkeypatch.setattr(policy_file, "section", unreadable)
    monkeypatch.setattr(idf, "_SAID", set())
    assert idf.policy() is None


def test_the_policys_bound_is_the_one_applied(monkeypatch):
    rule(monkeypatch, {"recurrences": 1, "ttl_s": 60})
    first, second = attempts(idf.IdenticalFailureTracker(), [[failed(X)]] * 2)
    assert first is None and second is not None and second.recurrences == 1


# ---------------------------------------------------------------------------
# The count, per operation and lane
# ---------------------------------------------------------------------------

def test_the_count_is_per_operation_and_lane():
    book, sig = idf.IdenticalFailureTracker(), idf.attempt_signature([failed(X)])
    assert [book.failed("op-1", "dw/a", sig, ttl_s=60) for _ in range(2)] == [1, 2]
    assert book.failed("op-2", "dw/a", sig, ttl_s=60) == 1, "another operation starts its own count"
    assert book.failed("op-1", "claude/b", sig, ttl_s=60) == 1, "another lane starts its own count"
    assert book.failed("op-1", "dw/a", idf.attempt_signature([failed(Y)]), ttl_s=60) == 1, "so does another failure"
    assert book.failed("op-1", "dw/a", sig, ttl_s=60) == 3


def test_a_pool_judged_again_is_counted_once():
    book, sig, pool = idf.IdenticalFailureTracker(), idf.attempt_signature([failed(X)]), Pool()
    assert book.failed("op-1", "dw/a", sig, ttl_s=60, attempt=pool) == 1
    assert book.failed("op-1", "dw/a", sig, ttl_s=60, attempt=pool) == 1
    assert book.failed("op-1", "dw/a", sig, ttl_s=60, attempt=Pool()) == 2


def test_a_pool_that_cannot_be_held_weakly_is_counted_each_time():
    class Slotted:
        __slots__ = ("provider_name", "model_id")

    book, sig, pool = idf.IdenticalFailureTracker(), idf.attempt_signature([failed(X)]), Slotted()
    assert [book.failed("op-1", "dw/a", sig, ttl_s=60, attempt=pool) for _ in range(2)] == [1, 2]


def test_counts_lapse_after_the_policys_ttl():
    now = [0.0]
    book, sig = idf.IdenticalFailureTracker(clock=lambda: now[0]), idf.attempt_signature([failed(X)])
    assert book.failed("op-1", "dw/a", sig, ttl_s=60) == 1
    now[0] = 59.0
    assert book.failed("op-1", "dw/a", sig, ttl_s=60) == 2
    now[0] = 59.0 + 61.0
    assert book.failed("op-1", "dw/a", sig, ttl_s=60) == 1


def test_the_default_tracker_is_one_per_process(monkeypatch):
    monkeypatch.setattr(idf, "_default", None)
    assert idf.default_tracker() is idf.default_tracker()


# ---------------------------------------------------------------------------
# The refusal
# ---------------------------------------------------------------------------

def test_the_third_identical_failure_is_refused_and_not_the_first_two():
    first, second, third = attempts(idf.IdenticalFailureTracker(), [[failed(X)]] * 3)
    assert first is None and second is None
    assert third is not None and third.failures == 3 and third.recurrences == 2
    assert third.lane == "doubleword/model-a" and third.op_id == "op-1"


def test_a_different_third_failure_is_not_refused():
    book = idf.IdenticalFailureTracker()
    assert attempts(book, [[failed(X)], [failed(X)], [failed(Y)]]) == [None, None, None]
    assert attempts(book, [[failed(X, error="TypeError")]]) == [None], "another error class is another failure"
    assert attempts(book, [[failed(X)]])[0] is not None, "the first failure, seen a third time"


def test_another_lane_or_operation_is_not_refused():
    book = idf.IdenticalFailureTracker()
    assert attempts(book, [[failed(X)]] * 2) == [None, None]
    assert attempts(book, [[failed(X)]], pool=lambda: Pool("claude", "model-b")) == [None]
    assert attempts(book, [[failed(X)]], op="op-2") == [None]
    assert attempts(book, [[failed(X)]])[0] is not None


def test_a_pool_judged_again_is_not_a_new_attempt():
    book, pool = idf.IdenticalFailureTracker(), Pool()
    again = [idf.after_failed_attempt(op_id="op-1", generation=pool, validations=[failed(X)], tracker=book)
             for _ in range(4)]
    assert again == [None] * 4


def test_an_attempt_without_a_lane_or_a_signature_is_never_counted():
    book = idf.IdenticalFailureTracker()
    for _ in range(4):
        assert attempts(book, [[failed(X)]], pool=lambda: Pool("", "")) == [None]
        assert attempts(book, [[failed(error="")]]) == [None]
        assert attempts(book, [[failed(X)]], op="") == [None]
    assert attempts(book, [[failed(X)]] * 2) == [None, None]


def test_the_refusal_says_why(monkeypatch):
    said = []
    monkeypatch.setattr(idf.logger, "warning", lambda msg, *args: said.append(msg % args))
    refusal = attempts(idf.IdenticalFailureTracker(), [[failed(X, Y, error="TypeError")]] * 3)[-1]
    assert idf.REASON == "identical_failure"
    assert refusal.ledger() == {
        "reason": "identical_failure", "lane": "doubleword/model-a", "failures": 3, "recurrences": 2,
        "signature": idf.fingerprint(refusal.signature),
        "failed_as": [{"validator_verdict": "test", "error_class": "TypeError", "failing_tests": 2}],
        "escalation": "not_built",
    }
    assert X not in str(refusal.ledger()), "the row counts the failing tests; the verdict names them"
    assert len(said) == 1 and "op=op-1" in said[0] and "lane=doubleword/model-a" in said[0]
    assert "the same way 3 times" in said[0] and "is not built" in said[0]


def test_a_rule_that_cannot_be_asked_refuses_nothing():
    class Broken:
        def failed(self, *args, **kwargs):
            raise RuntimeError("no count")

    assert idf.after_failed_attempt(op_id="op-1", generation=Pool(), validations=[failed(X)], tracker=Broken()) is None

"""identical_failure -- a lane that fails one operation the same way again gets no further attempt.

North Star design, section 2.5 (reports/2026-12-03-north-star-autonomy-and-cockpit-design.md):
a failed attempt is known by its failure signature -- the validator's verdict, the
error class and the failing tests -- and "when the same signature recurs twice on one
task, no further attempt on that lane is admitted: the allocator escalates (section
2.3) or asks".

What already stopped a repeat, and what each one looks at:

* ``forward_progress`` and ``productivity_detector`` (the GENERATE retry loop): the
  same candidate TEXT again, by content hash.
* ``repair_engine`` (L2): its own iterations, by ``failure_signature_hash`` (failing
  tests and class) -- a no-progress streak and an oscillation check; and
  ``validate_runner.is_sticky_soft_stop``, an L2 re-dispatch that stops for the same
  reason.
* ``micro_fix_governor``: the same repaired text again, per file.
* the orchestrator's fail-fast breaker: every provider exhausted, attempt after attempt.

None of them looks at what the VALIDATE ladder's own attempts died of. A lane that was
asked three times, and three times failed the same tests with the same error, was
then handed to L2 to be asked again. This is that one rule, asked at the ladder's one
seam (``validate_runner._identical_failure_terminal``), before anything more is spent
on the lane: the micro-fix, the VALIDATE_RETRY regeneration and L2 are all attempts on
it.

An ATTEMPT is one pool of candidates a lane generated, judged. A pool judged again
without being regenerated is the same attempt, and counts once. Its signature is its
failed siblings' together, and exists only when each of them recorded a failing test
or an error class: a verdict alone ("build", "test") says what kind of failure it
was and not which, so an attempt that records no more is never counted.

Matching is exact. The design names ``adaptive_exemplars.AdaptiveExemplarIndex`` for
it. That index answers one question about a person's WORDS by embedding likeness, at
a margin it earns on labelled turns, and abstains until it has them; a signature is
three recorded fields, and no labelled pairs of "the same failure" exist for it to
calibrate on. Equality is what can be said today.

The bound is the policy's (``allocator.identical_failure`` in
``brain_selection_policy.yaml``). Without it the rule is off, and that is said once.

What follows a refusal is NOT built: section 2.3's escalation to the next lane by
expected value, and the question to the owner, need the full allocator. The operation
ends, and its terminal reason (:data:`REASON`) and ledger row say why.
"""
from __future__ import annotations

import hashlib
import logging
import math
import time
import weakref
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

logger = logging.getLogger("Ouroboros.IdenticalFailure")

SECTION = "allocator"
KEY = "identical_failure"
#: The terminal reason of an operation whose lane is refused a further attempt.
REASON = "identical_failure"
#: What the ledger row says of section 2.3's escalation, until it exists.
ESCALATION_NOT_BUILT = "not_built"

#: One failed candidate: (validator verdict, error class, failing tests, sorted).
Signature = Tuple[str, str, Tuple[str, ...]]
#: One attempt: its failed siblings' signatures, each once, sorted.
AttemptSignature = Tuple[Signature, ...]

_SAID: Set[str] = set()


# ---------------------------------------------------------------------------
# The signature: what a failed attempt records, and nothing else
# ---------------------------------------------------------------------------

def signature(validation: Any) -> Optional[Signature]:
    """What one failed candidate died of, from what its verdict records
    (``op_context.ValidationResult``): the validator's verdict (``failure_class``),
    the error class, and every failing test, in no order. None for a pass, and for
    a failure that records neither a failing test nor an error class: nothing tells
    it from another failure of its kind. NEVER raises."""
    try:
        if validation is None or getattr(validation, "passed", False):
            return None
        reported = getattr(validation, "failed_node_ids", ()) or getattr(validation, "failed_tests", ()) or ()
        failing = tuple(sorted({str(t) for t in reported if str(t)}))
        error = str(getattr(validation, "error_class", "") or "")
        if not failing and not error:
            return None
        return (str(getattr(validation, "failure_class", "") or ""), error, failing)
    except Exception:  # noqa: BLE001 -- a verdict that cannot be read is not counted
        return None


def attempt_signature(validations: Sequence[Any]) -> Optional[AttemptSignature]:
    """One attempt's signature: its siblings' (:func:`signature`), each once. None
    when the attempt judged nothing, or any sibling has no signature of its own (it
    passed, its judging raised -- given here as None -- or it recorded no cause):
    an attempt that is only partly known is not called the same as another."""
    found = [signature(v) for v in validations]
    if not found or any(s is None for s in found):
        return None
    return tuple(sorted(set(found)))  # type: ignore[arg-type]


def fingerprint(attempt: AttemptSignature) -> str:
    """A stable name for *attempt*, for a ledger row and a log line."""
    return hashlib.sha256(repr(attempt).encode("utf-8")).hexdigest()


def lane_of(generation: Any) -> str:
    """The lane that made an attempt, as the attempt records it: its provider and
    model. "" when no provider is recorded (nothing is then counted)."""
    provider = str(getattr(generation, "provider_name", "") or "")
    model = str(getattr(generation, "model_id", "") or "")
    return f"{provider}/{model}" if provider and model else provider


# ---------------------------------------------------------------------------
# The policy
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Policy:
    """``allocator.identical_failure``, read."""

    #: How often one signature may recur on one operation and lane, after the first
    #: time, before no further attempt on that lane is admitted.
    recurrences: int
    #: Seconds an operation's counts are kept after its last failed attempt.
    ttl_s: float


def policy() -> Optional[Policy]:
    """``allocator.identical_failure``, validated; None when the policy does not
    hold it or holds an unsound value (no attempt is refused, and that is said
    once). NEVER raises."""
    try:
        from backend.core import policy_file

        found = (policy_file.section(SECTION) or {})[KEY]
        recurrences, ttl_s = found["recurrences"], found["ttl_s"]
        if isinstance(recurrences, bool) or not isinstance(recurrences, int) or recurrences < 1:
            raise ValueError("recurrences is a whole number, 1 or more")
        if isinstance(ttl_s, bool) or not isinstance(ttl_s, (int, float)) or not 0 < ttl_s < math.inf:
            raise ValueError("ttl_s is a positive number of seconds")
        return Policy(recurrences, float(ttl_s))
    except Exception as exc:  # noqa: BLE001 -- no bound: nothing is refused
        if KEY not in _SAID:
            _SAID.add(KEY)
            logger.warning("[IdenticalFailure] %s.%s is absent or unsound in the policy (%r): "
                           "no attempt is refused", SECTION, KEY, exc)
        return None


# ---------------------------------------------------------------------------
# The count, per operation and lane
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Refusal:
    """Why a lane gets no further attempt on an operation."""

    op_id: str
    lane: str
    signature: AttemptSignature
    #: Attempts of this lane on this operation that failed with this signature.
    failures: int
    #: The policy's bound the recurrences reached.
    recurrences: int

    def render(self) -> str:
        return (f"lane={self.lane} failed this operation the same way {self.failures} times "
                f"(signature {fingerprint(self.signature)[:12]} recurred {self.failures - 1} times, "
                f"the policy's bound is {self.recurrences}): no further attempt on this lane. "
                "Lane escalation (North Star 2.3) is not built: the operation ends")

    def ledger(self) -> Dict[str, Any]:
        """The operation's ledger row. Structure only: the failing tests are
        counted here, and named on the verdict the terminal carries."""
        return {"reason": REASON, "lane": self.lane, "failures": self.failures,
                "recurrences": self.recurrences, "signature": fingerprint(self.signature),
                "failed_as": [{"validator_verdict": verdict, "error_class": error, "failing_tests": len(tests)}
                              for verdict, error, tests in self.signature],
                "escalation": ESCALATION_NOT_BUILT}


@dataclass
class _Entry:
    counts: Dict[AttemptSignature, int] = field(default_factory=dict)
    #: The attempt counted last, held weakly: judged again, it is not counted again.
    last: Optional[Callable[[], Any]] = None
    touched: float = 0.0


def _weak(attempt: Any) -> Optional[Callable[[], Any]]:
    try:
        return None if attempt is None else weakref.ref(attempt)
    except TypeError:                                   # cannot be held weakly: every judging counts
        return None


class IdenticalFailureTracker:
    """How often each failure signature occurred, per operation and lane.

    In memory only: a count that outlived the process would refuse an attempt
    nobody saw fail. Asked on the event loop; nothing here awaits or blocks, so
    a count is read and written in one step. The orchestrator has no owner to
    thread one from (``micro_fix_governor`` has the same shape): production asks
    :func:`default_tracker`, a test builds its own.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._entries: Dict[Tuple[str, str], _Entry] = {}

    def failed(self, op_id: str, lane: str, attempt_sig: AttemptSignature, *, ttl_s: float,
               attempt: Any = None) -> int:
        """Count one failed attempt of *lane* on *op_id*, and say how often its
        signature has now occurred there. *attempt* is the pool that was judged:
        the one counted last, judged again, is not counted twice."""
        now = self._clock()
        self._prune(now, ttl_s)
        entry = self._entries.setdefault((op_id, lane), _Entry())
        entry.touched = now
        if attempt is not None and entry.last is not None and entry.last() is attempt:
            return entry.counts.get(attempt_sig, 0)
        entry.last = _weak(attempt)
        entry.counts[attempt_sig] = entry.counts.get(attempt_sig, 0) + 1
        return entry.counts[attempt_sig]

    def _prune(self, now: float, ttl_s: float) -> None:
        """Entries not touched for *ttl_s* go: a long-lived process keeps no
        operation's counts forever."""
        stale: List[Tuple[str, str]] = [k for k, e in self._entries.items() if now - e.touched > ttl_s]
        for key in stale:
            self._entries.pop(key, None)


_default: Optional[IdenticalFailureTracker] = None


def default_tracker() -> IdenticalFailureTracker:
    """The process-wide tracker, built on first use."""
    global _default  # noqa: PLW0603
    if _default is None:
        _default = IdenticalFailureTracker()
    return _default


# ---------------------------------------------------------------------------
# The question the ladder asks
# ---------------------------------------------------------------------------

def after_failed_attempt(*, op_id: str, generation: Any, validations: Sequence[Any],
                         tracker: Optional[IdenticalFailureTracker] = None) -> Optional[Refusal]:
    """Count the failed attempt *generation* (its siblings' *validations*) and say
    whether its lane may try *op_id* again: a :class:`Refusal` once the attempt's
    signature has recurred the policy's ``recurrences`` times on this operation
    and lane, else None. None too -- nothing is counted, the attempt is admitted --
    with the rule off, a lane that is not recorded, or an attempt without a
    signature. NEVER raises: a rule that cannot be asked refuses nothing."""
    try:
        found = policy()
        lane, attempt_sig = lane_of(generation), attempt_signature(validations)
        if found is None or not op_id or not lane or attempt_sig is None:
            return None
        book = tracker if tracker is not None else default_tracker()
        failures = book.failed(op_id, lane, attempt_sig, ttl_s=found.ttl_s, attempt=generation)
        if failures - 1 < found.recurrences:
            return None
        refusal = Refusal(op_id, lane, attempt_sig, failures, found.recurrences)
        logger.warning("[IdenticalFailure] op=%s %s", op_id, refusal.render())
        return refusal
    except Exception:  # noqa: BLE001
        logger.debug("[IdenticalFailure] not judged", exc_info=True)
        return None


__all__ = ["AttemptSignature", "ESCALATION_NOT_BUILT", "IdenticalFailureTracker", "Policy", "REASON", "Refusal",
           "Signature", "after_failed_attempt", "attempt_signature", "default_tracker", "fingerprint", "lane_of",
           "policy", "signature"]

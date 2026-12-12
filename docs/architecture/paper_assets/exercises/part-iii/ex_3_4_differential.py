"""Exercise 3.4 — the differential VALIDATE verdict (§13.5).

VALIDATE runs the candidate's existing target tests BEFORE writing the candidate, remembers
which test ids were already red (the baseline), and after the candidate run excludes failures
that were entirely ambient (``differential_validation.py``). The rules are in
``apply_differential`` (differential_validation.py:217-250), ``baseline_failed_tests`` (:103),
``baseline_budget_s`` (:66), ``acceptance_names`` (:164) and ``_test_name`` (:158).

Left out: running pytest, the environment knobs (the fraction and floor are parameters here),
and the nested ``AdapterResult.test_result`` shape (results here are flat).

Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-iii -k ex_3_4
Use only the standard library.
"""
# No ``from __future__ import annotations``: the exercise loader does not register the module in
# sys.modules, which dataclasses needs to resolve string annotations.
from dataclasses import dataclass
from typing import Iterable, Optional, Tuple

DEFAULT_FRACTION = 0.3   # JARVIS_DIFFERENTIAL_VALIDATE_BUDGET_FRACTION
DEFAULT_MIN_S = 5.0      # JARVIS_DIFFERENTIAL_VALIDATE_MIN_S


@dataclass(frozen=True)
class AdapterResult:
    """One adapter's run (flat). ``failed_tests`` are pytest node ids."""
    adapter: str
    passed: bool
    failure_class: str = "none"
    failed: int = 0
    failed_tests: Tuple[str, ...] = ()
    timed_out: bool = False


@dataclass(frozen=True)
class MultiResult:
    """The whole run: passed iff every adapter passed; ``dominant_failure`` is the first failing adapter."""
    passed: bool
    adapter_results: Tuple[AdapterResult, ...]
    dominant_failure: Optional[AdapterResult] = None


def baseline_budget_s(remaining_s: float, fraction: float = DEFAULT_FRACTION, min_s: float = DEFAULT_MIN_S) -> float:
    """Seconds for the baseline run: ``fraction * remaining`` floored at ``min_s``, never more than
    ``remaining`` and never negative. ``fraction`` is first clamped into [0.05, 0.9]; a negative
    ``remaining_s`` counts as 0."""
    raise NotImplementedError


def test_name(node_id: str) -> str:
    """The bare test name of a node id: ``tests/t.py::Cls::test_x[p-1]`` -> ``test_x``. Take the part
    after the last ``::``, cut at the first ``[``, strip spaces."""
    raise NotImplementedError


def acceptance_names(description: str, target_symbols: Iterable[str] = ()) -> frozenset:
    """The op's protected names: the stripped non-empty target symbols, plus every match of the
    regular expression ``\\btest_[A-Za-z0-9_]+`` in the description."""
    raise NotImplementedError


def baseline_from(multi: MultiResult) -> frozenset:
    """The red ids of a BASELINE run: empty if ``multi.passed``; otherwise the union of the non-empty
    ``failed_tests`` of every adapter that neither passed nor timed out (a cut-off run proves nothing)."""
    raise NotImplementedError


def apply_differential(multi: MultiResult, baseline: frozenset,
                       protected: Iterable[str] = ()) -> Tuple[MultiResult, Tuple[str, ...]]:
    """Exclude entirely-ambient failures. Returns ``(result, ignored_ids)``.

    If the baseline is empty or ``multi.passed``, return ``(multi, ())`` (the same object). Otherwise
    look at each adapter in order. Keep it unchanged if it passed, timed out, or has no failed ids.
    Otherwise its residual is every failed id that is not in the baseline OR whose ``test_name`` is
    protected. A non-empty residual keeps the adapter unchanged (all or nothing). An empty residual
    replaces it with a copy having ``passed=True, failure_class="none", failed=0, failed_tests=()``
    (``timed_out`` untouched) and adds its failed ids, in order, to ``ignored``.

    If nothing was ignored, return ``(multi, ())``. Otherwise return a copy of ``multi`` with the new
    adapter tuple, ``passed`` = every new adapter passed, ``dominant_failure`` = the first new adapter
    that did not pass (or None), and ``tuple(ignored)``. O(total failed ids) with a hash-set baseline.
    """
    raise NotImplementedError

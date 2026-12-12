"""Reference solution for Exercise 3.4."""
# No ``from __future__ import annotations``: see the starter.
import dataclasses
import re
from dataclasses import dataclass
from typing import Iterable, List, Optional, Tuple

DEFAULT_FRACTION = 0.3
DEFAULT_MIN_S = 5.0


@dataclass(frozen=True)
class AdapterResult:
    adapter: str
    passed: bool
    failure_class: str = "none"
    failed: int = 0
    failed_tests: Tuple[str, ...] = ()
    timed_out: bool = False


@dataclass(frozen=True)
class MultiResult:
    passed: bool
    adapter_results: Tuple[AdapterResult, ...]
    dominant_failure: Optional[AdapterResult] = None


def baseline_budget_s(remaining_s: float, fraction: float = DEFAULT_FRACTION, min_s: float = DEFAULT_MIN_S) -> float:
    frac = min(0.9, max(0.05, fraction))
    rem = max(0.0, float(remaining_s))
    return max(0.0, min(rem, max(min_s, frac * rem)))    # floor first, then the ceiling `rem`


def test_name(node_id: str) -> str:
    tail = str(node_id).rsplit("::", 1)[-1]
    return tail.split("[", 1)[0].strip()


_TEST_TOKEN = re.compile(r"\btest_[A-Za-z0-9_]+")


def acceptance_names(description: str, target_symbols: Iterable[str] = ()) -> frozenset:
    names = {str(s).strip() for s in (target_symbols or ()) if str(s).strip()}
    names.update(_TEST_TOKEN.findall(description or ""))
    return frozenset(names)


def baseline_from(multi: MultiResult) -> frozenset:
    if multi.passed:
        return frozenset()
    red = set()
    for r in multi.adapter_results:
        if r.passed or r.timed_out:
            continue
        red.update(t for t in r.failed_tests if t)
    return frozenset(red)


def apply_differential(multi: MultiResult, baseline: frozenset,
                       protected: Iterable[str] = ()) -> Tuple[MultiResult, Tuple[str, ...]]:
    if not baseline or multi.passed:
        return multi, ()
    protected_names = {str(p) for p in protected}
    new_results: List[AdapterResult] = []
    ignored: List[str] = []
    for r in multi.adapter_results:
        if r.passed or r.timed_out or not r.failed_tests:
            new_results.append(r)
            continue
        # F - B, plus anything the op exists to fix: one survivor keeps the whole adapter red.
        residual = [t for t in r.failed_tests if t not in baseline or test_name(t) in protected_names]
        if residual:
            new_results.append(r)
            continue
        ignored.extend(r.failed_tests)
        new_results.append(dataclasses.replace(r, passed=True, failure_class="none", failed=0, failed_tests=()))
    if not ignored:
        return multi, ()
    passed = all(r.passed for r in new_results)
    dominant = next((r for r in new_results if not r.passed), None)
    return dataclasses.replace(multi, passed=passed, adapter_results=tuple(new_results),
                               dominant_failure=dominant), tuple(ignored)

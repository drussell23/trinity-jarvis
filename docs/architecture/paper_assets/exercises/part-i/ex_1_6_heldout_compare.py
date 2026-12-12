"""Exercise 1.6 — the activation gate's held-out comparison: a paired exact sign test (§4.1).

§4.1, Key code 3-4: a trained adapter is activated only if ``heldout_benchmark.compare`` says
``"better"`` against the incumbent on human-made tasks it never trained on
(``observability/training_handoff.py:1415-1420``). Rebuild the scoring and the comparison
(``observability/heldout_benchmark.py:247-254``, ``:650-714``).

Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-i -k ex_1_6
Use only the standard library.

A run is ``{"fingerprint": str, "results": [{"task_id": str, "gain": float, "reward": float | None,
...}, ...]}``. Left out: the bootstrap interval, the accepted / output-cut counts and the arm and
adapter labels the real result also carries.
"""
from __future__ import annotations

from typing import Any, Dict, Optional, Sequence

DEFAULT_ALPHA = 0.05   # JARVIS_BENCHMARK_ALPHA default


def gain(with_candidate: float, before: float) -> float:
    """Share of the gap to full marks the change closed: ``(with - before) / (1 - before)``,
    clipped to [0, 1]; 0.0 when ``before >= 1`` (no room). Pure, O(1)."""
    raise NotImplementedError


def sign_test_p(wins: int, losses: int) -> Optional[float]:
    """One-sided exact sign test: P(X >= wins) for X ~ Binomial(wins + losses, 1/2), capped at 1.0.
    ``None`` when ``wins + losses == 0``. Compute it as the real code does,
    ``sum(comb(n, k) for k in range(wins, n + 1)) / 2**n``, so the floats agree exactly. O(n)."""
    raise NotImplementedError


def min_differing_tasks(alpha: float = DEFAULT_ALPHA) -> int:
    """The smallest n >= 1 such that a clean sweep, ``sign_test_p(n, 0)``, is below ``alpha``
    (for 0 < alpha < 1). Below this n every comparison is ``undecidable``. O(log(1/alpha))."""
    raise NotImplementedError


def compare(new: Dict[str, Any], old: Dict[str, Any], *, alpha: float = DEFAULT_ALPHA,
            exclude: Sequence[str] = ()) -> Dict[str, Any]:
    """``new`` (the trial) against ``old`` (the incumbent), task by task.

    * Different ``fingerprint`` values -> return exactly ``{"verdict": "incomparable"}``.
    * Pairs: each task of ``new["results"]`` (in that order) whose id is in ``old`` and not in
      ``exclude``. ``d = new gain - old gain`` per pair; win if d > 0, loss if d < 0, tie otherwise.
    * ``p_better = sign_test_p(wins, losses)``, ``p_worse = sign_test_p(losses, wins)``.
    * verdict: ``"undecidable"`` if ``sign_test_p(wins + losses, 0)`` is None or >= alpha; else
      ``"better"`` if p_better < alpha; else ``"worse"`` if p_worse < alpha; else
      ``"no_detectable_difference"``.
    * ``mean_gain_delta``: mean of the d's rounded to 4 places (None if no pairs);
      ``mean_reward_delta``: mean of (new reward - old reward) over pairs where both rewards are not
      None, rounded to 4 places (None if there are none);
      ``reward_without_capability``: mean_reward_delta is not None and > 0 and verdict != "better".
    * ``excluded``: how many ids of ``exclude`` are task ids of ``old``.

    Return keys: verdict, tasks (number of pairs), excluded, wins, losses, ties, p_better, p_worse,
    alpha, mean_gain_delta, mean_reward_delta, reward_without_capability. O(T) for T tasks.
    """
    raise NotImplementedError

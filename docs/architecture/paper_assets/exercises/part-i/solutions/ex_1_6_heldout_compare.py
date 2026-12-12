"""Reference solution for Exercise 1.6."""
from __future__ import annotations

import math
from typing import Any, Dict, Optional, Sequence

DEFAULT_ALPHA = 0.05


def gain(with_candidate: float, before: float) -> float:
    room = 1.0 - before
    if room <= 0:
        return 0.0
    return min(1.0, max(0.0, (with_candidate - before) / room))


def sign_test_p(wins: int, losses: int) -> Optional[float]:
    n = wins + losses
    if n == 0:
        return None
    return min(1.0, sum(math.comb(n, k) for k in range(wins, n + 1)) / 2 ** n)


def min_differing_tasks(alpha: float = DEFAULT_ALPHA) -> int:
    # A clean sweep of n has p = 2**-n, so the answer is the least n with 2**-n < alpha.
    n = 1
    while sign_test_p(n, 0) >= alpha:
        n += 1
    return n


def _mean4(xs):
    return round(sum(xs) / len(xs), 4) if xs else None


def compare(new: Dict[str, Any], old: Dict[str, Any], *, alpha: float = DEFAULT_ALPHA,
            exclude: Sequence[str] = ()) -> Dict[str, Any]:
    if new.get("fingerprint") != old.get("fingerprint"):
        return {"verdict": "incomparable"}
    by_id = {r["task_id"]: r for r in old["results"]}
    skip = set(exclude)
    # Paired: each task is its own control, so per-task difficulty cancels out of d.
    pairs = [(r, by_id[r["task_id"]]) for r in new["results"]
             if r["task_id"] in by_id and r["task_id"] not in skip]
    diffs = [n["gain"] - o["gain"] for n, o in pairs]
    wins = sum(1 for d in diffs if d > 0)
    losses = sum(1 for d in diffs if d < 0)
    p_better, p_worse = sign_test_p(wins, losses), sign_test_p(losses, wins)
    # Ties carry no evidence; with too few non-ties even a sweep cannot reach alpha.
    sweep = sign_test_p(wins + losses, 0)
    if sweep is None or sweep >= alpha:
        verdict = "undecidable"
    elif p_better is not None and p_better < alpha:
        verdict = "better"
    elif p_worse is not None and p_worse < alpha:
        verdict = "worse"
    else:
        verdict = "no_detectable_difference"
    rew = [(n.get("reward"), o.get("reward")) for n, o in pairs]
    reward_delta = _mean4([x - y for x, y in rew if x is not None and y is not None])
    return {"verdict": verdict, "tasks": len(pairs), "excluded": len(skip & set(by_id)),
            "wins": wins, "losses": losses, "ties": len(pairs) - wins - losses,
            "p_better": p_better, "p_worse": p_worse, "alpha": alpha,
            "mean_gain_delta": _mean4(diffs), "mean_reward_delta": reward_delta,
            "reward_without_capability": bool(reward_delta is not None and reward_delta > 0
                                              and verdict != "better")}

"""What a paid call is held at before it leaves: a prediction, not the worst case.

One answer, asked from three places that used to disagree (the engine's
session-budget preflight held every call at a flat per-operation cap, the
ledger at the model's whole output cap):

* :func:`estimate` -- the call is built: its own prompt tokens, plus the
  output its task class usually writes (a policy quantile of what calls of
  that class really reported), at the model's price in ``paid_model_prices``.
  What ``voice_brain_lane.paid_call`` reserves, and what the engine's
  session-budget preflight admits it by.
* :func:`forecast` -- before the prompt exists: the class's usual prompt and
  output, to rank lanes by what they would cost.
* :func:`least_usd` -- the least a call can cost, for the gate that runs
  before a prompt is built: an empty allowance is refused at once.

The history is the spend ledger's own: every settled hold keeps the usage
its provider reported (``spend_ledger.settled_usage``). There is no second
store. A class with too little history is held at the policy's prior,
widened (``allocator.cold_start``). Every bound is in the ``allocator``
section of ``brain_selection_policy.yaml``; with the section absent,
unreadable or switched off a call is held at its ceiling, as before.

A prediction can be low: the ledger settles to what the provider reports,
above the hold when it must (a report is what was billed), and each settled
hold keeps what it was predicted at beside what it used, so the next
prediction of that class has it.
"""
from __future__ import annotations

import contextlib
import logging
import math
import threading
import time
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

logger = logging.getLogger("JARVIS.SpendEstimate")

SECTION = "allocator"
CEILING = "ceiling"
PRIOR = "prior"
CALIBRATED = "calibrated"


@dataclass(frozen=True)
class Policy:
    """The ``allocator`` section, read. ``enabled`` False: every call is held at its ceiling."""

    enabled: bool = False
    reserve_quantile: float = 1.0
    min_samples: int = 0
    history: int = 0
    history_max_age_s: float = 0.0
    calibration_ttl_s: float = 0.0
    cold_output_tokens: int = 0
    cold_prompt_tokens: int = 0
    cold_widen: float = 1.0
    immediate_asked_lanes: str = ""
    #: A call is held at its predicted cost times this, never above its ceiling; it settles at what it cost.
    reserve_safety_factor: float = 1.0
    #: Jobs (a name, or its prefix before a colon) always held at their ceiling: speculative or
    #: preemptible calls whose cancelled leg must never be held below what it can cost.
    hold_at_ceiling: Tuple[str, ...] = ()

    def at_ceiling(self, job: str) -> bool:
        return any(job == name or job.startswith(name + ":") for name in self.hold_at_ceiling)


@dataclass(frozen=True)
class Estimate:
    """What one call is expected to cost. ``usd`` is what is held for it;
    ``ceiling_usd`` the most it can cost (its whole output cap)."""

    provider: str
    model: str
    task_class: str
    usd: float
    ceiling_usd: float
    prompt_tokens: int
    output_tokens: int
    max_output_tokens: int
    basis: str
    samples: int = 0

    def kept(self) -> Dict[str, Any]:
        """What a settled hold keeps of its prediction (structure only)."""
        return {"usd": round(self.usd, 6), "output": self.output_tokens, "basis": self.basis,
                "samples": self.samples}


def policy() -> Policy:
    """The ``allocator`` section. NEVER raises: unreadable is switched off (ceilings)."""
    try:
        from backend.core import policy_file

        raw = policy_file.section(SECTION) or {}
        cold = raw.get("cold_start") or {}
        read = Policy(
            enabled=bool(raw.get("enabled")),
            reserve_quantile=float(raw["reserve_quantile"]),
            min_samples=int(raw["min_samples"]),
            history=int(raw["history"]),
            history_max_age_s=float(raw["history_max_age_days"]) * 86400.0,
            calibration_ttl_s=float(raw.get("calibration_ttl_s") or 0.0),
            cold_output_tokens=int(cold["output_tokens"]),
            cold_prompt_tokens=int(cold["prompt_tokens"]),
            cold_widen=float(cold["widen"]),
            reserve_safety_factor=float(raw["reserve_safety_factor"]),
            immediate_asked_lanes=str(raw.get("immediate_asked_lanes") or ""),
            hold_at_ceiling=tuple(str(j) for j in (raw.get("hold_at_ceiling") or ()) if str(j)),
        )
        sound = (0.0 < read.reserve_quantile <= 1.0 and read.min_samples >= 1 and read.history >= read.min_samples
                 and read.cold_output_tokens > 0 and read.cold_prompt_tokens >= 0 and read.cold_widen >= 1.0
                 and 1.0 <= read.reserve_safety_factor < math.inf)
        return read if sound else Policy()
    except Exception:  # noqa: BLE001 -- no policy: nothing is predicted
        return Policy()


# ---------------------------------------------------------------------------
# The task class: the job a call is held under, narrowed by what the caller knows
# ---------------------------------------------------------------------------

_scope: ContextVar[str] = ContextVar("spend_estimate_scope", default="")


@contextlib.contextmanager
def class_scope(name: str) -> Iterator[None]:
    """Calls made in this block belong to the narrower class *name* of their
    job (the engine: an operation's route and complexity)."""
    token = _scope.set(str(name or ""))
    try:
        yield
    finally:
        try:
            _scope.reset(token)
        except ValueError:                       # ended in another task's context
            _scope.set("")


def task_class(job: str) -> str:
    scope = _scope.get()
    return f"{job}|{scope}" if scope else str(job or "")


# ---------------------------------------------------------------------------
# History (the ledger's settled holds), read once per class per TTL
# ---------------------------------------------------------------------------

_lock = threading.Lock()
_recent: Dict[str, Tuple[float, List[Tuple[str, str, int, int]]]] = {}


def reset() -> None:
    """Forget what was read (tests; a ledger that moved)."""
    with _lock:
        _recent.clear()


async def _history(job: str, pol: Policy) -> List[Tuple[str, str, int, int]]:
    """``(model, class, prompt_tokens, output_tokens)`` of *job*'s recent
    settled calls, newest first. NEVER raises: unreadable is no history."""
    now = time.monotonic()
    with _lock:
        kept = _recent.get(job)
        if kept is not None and now < kept[0]:
            return kept[1]
    try:
        from backend.core import spend_ledger

        rows = await spend_ledger.settled_usage(job, limit=pol.history, max_age_s=pol.history_max_age_s)
    except Exception:  # noqa: BLE001
        logger.debug("[SpendEstimate] no history for %s", job, exc_info=True)
        rows = []
    with _lock:
        _recent[job] = (now + pol.calibration_ttl_s, rows)       # a TTL of 0 serves no later call
    return rows


def quantile(values: Sequence[int], q: float) -> int:
    """The nearest-rank *q* quantile of *values* (not empty)."""
    ordered = sorted(values)
    return ordered[max(0, min(len(ordered), math.ceil(q * len(ordered))) - 1)]


async def _predicted(model: str, job: str, pol: Policy) -> Tuple[int, int, str, int]:
    """``(prompt_tokens, output_tokens, basis, samples)`` for a call of
    *job*'s class on *model*: from the narrowest slice of history that has
    enough calls, else the policy's prior, widened."""
    wanted = task_class(job)
    rows = await _history(job, pol)
    slices = (
        (f"{CALIBRATED}:class", [r for r in rows if r[1] == wanted and r[0] == model]),
        (f"{CALIBRATED}:job", [r for r in rows if r[0] == model]),
        (f"{CALIBRATED}:job_any_model", rows),
    )
    for basis, found in slices:
        if len(found) >= pol.min_samples:
            return (quantile([r[2] for r in found], pol.reserve_quantile),
                    quantile([r[3] for r in found], pol.reserve_quantile), basis, len(found))
    return (math.ceil(pol.cold_prompt_tokens * pol.cold_widen), math.ceil(pol.cold_output_tokens * pol.cold_widen),
            PRIOR, len(rows))


async def estimate(price: Any, *, job: str, prompt_tokens: int, max_output_tokens: int, mode: str = "realtime",
                   cache_write_ttl: Optional[str] = None) -> Optional[Estimate]:
    """What the call is held at: its own *prompt_tokens* and its class's
    predicted output (never above *max_output_tokens*), at *price*. None when
    *price* has no rate for *mode* or the cache write. NEVER raises."""
    ceiling = price.upper_bound(prompt_tokens, max_output_tokens, mode, cache_write_ttl)
    if ceiling is None:
        return None
    wanted = task_class(job)
    whole = Estimate(price.provider, price.model, wanted, ceiling, ceiling, prompt_tokens, max_output_tokens,
                     max_output_tokens, CEILING)
    pol = policy()
    if not pol.enabled or pol.at_ceiling(str(job or "")):
        return whole
    try:
        _prompt, output, basis, samples = await _predicted(price.model, job, pol)
    except Exception:  # noqa: BLE001 -- no prediction: the ceiling
        logger.debug("[SpendEstimate] no prediction for %s", wanted, exc_info=True)
        return whole
    output = max(0, min(int(output), int(max_output_tokens)))
    usd = price.upper_bound(prompt_tokens, output, mode, cache_write_ttl)
    if usd is None:
        return whole
    return Estimate(price.provider, price.model, wanted, min(ceiling, usd * pol.reserve_safety_factor), ceiling, prompt_tokens, output, max_output_tokens,
                    basis, samples)


async def forecast(provider: str, model: str, *, job: str, mode: str = "realtime") -> Optional[Estimate]:
    """What a call of *job*'s class on *model* is expected to cost before
    its prompt exists (its class's usual prompt and output): what lanes are
    ranked by. None when the model is not priced or nothing is predicted (the
    policy is off: only a built call has a ceiling). NEVER raises."""
    try:
        from backend.core import paid_prices

        price = paid_prices.price_of(provider, model)
        pol = policy()
        if price is None or not pol.enabled:
            return None
        prompt, output, basis, samples = await _predicted(price.model, job, pol)
        usd = price.upper_bound(prompt, output, mode)
        if usd is None:
            return None
        return Estimate(price.provider, price.model, task_class(job), usd, usd, prompt, output, output, basis,
                        samples)
    except Exception:  # noqa: BLE001
        logger.debug("[SpendEstimate] no forecast for %s/%s", provider, model, exc_info=True)
        return None


def least_usd(provider: str, model: str, flat_cap_usd: float, mode: str = "realtime") -> float:
    """The least a call on *model* can cost (one output token at its price):
    what a gate asks for before the prompt is built, so an empty allowance is
    refused at once and nothing that could fit is refused early -- the built
    call is admitted at its own prediction (:func:`estimate`). With the policy
    off, or for a model the table does not price (it cannot be called: the
    paid seam refuses it), *flat_cap_usd*, as before. NEVER raises."""
    flat = float(flat_cap_usd or 0.0)
    try:
        if not policy().enabled:
            return flat
        from backend.core import paid_prices

        price = paid_prices.price_of(provider, model)
        least = price.upper_bound(0, 1, mode) if price is not None else None
        return flat if least is None else float(least)
    except Exception:  # noqa: BLE001
        return flat


__all__ = ["CALIBRATED", "CEILING", "Estimate", "PRIOR", "Policy", "class_scope", "estimate", "forecast",
           "least_usd", "policy", "quantile", "reset", "task_class"]

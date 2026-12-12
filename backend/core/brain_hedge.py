"""
brain_hedge - a second request when the first is slow to START answering.

WHY
---
2026-11-23 12:30, live: the fast brain's first call of "open TextEdit and
type live test one" took 10.4 s to send its first token. Every other call
that session began in 0.4 to 2.1 s. Nothing was wrong with the request; one
answer was slow to start, and the user waited for it.

A model call is PURE: it returns words and, at most, the names of tools --
which this process runs afterwards, once. So the same request can be asked
twice with no effect on the world, and the first answer to begin is taken.

WHAT
----
:func:`window` says whether a call may be hedged at all, and after how long:

* only a ROLE the policy lists (``hedging.roles`` in
  ``brain_selection_policy.yaml``), realtime, and a caller that has not
  forbidden it -- a call whose request itself changes anything is never one
  of these, and the default for a role not listed is no;
* when: the model's own rolling time-to-first-token (the TTFT observer the
  lane already feeds), at the policy's quantile -- mean + z sigma, 0.90 by
  default -- never sooner than ``min_delay_s`` nor later than
  ``max_delay_s``. Before there is evidence (``min_samples``): the latest.
  No number here is a timeout of its own;
* to whom: the same provider and model, unless ``hedging.secondary`` names
  another model, or another provider the lane can stream from.

:func:`affordable` is asked only when that time has passed in silence, at
the moment the second request would be made: not while money is tight --
the provider's day is past ``hedging.max_budget_fraction`` of its cap
(amber), or the task is conserving. A hedge is a second price paid for
speed; a call that starts in time never reads the ledger for it.

:func:`race` runs it: the first leg starts at once; if it has sent nothing
by the delay, the second starts; the first leg to send ANYTHING is the
answer and the other is cancelled at that instant (``on_lose`` -- the caller
settles it as a request that left: its prompt, and what it had written,
through the lane's cut-short settlement). Only the winner's events are ever
passed on, so nothing is said or decided twice. A leg that fails while the
other still runs is waited past; when both fail, the first leg's fault is
the call's.

NEVER raises on its own account: a policy that cannot be read hedges nothing.
"""
from __future__ import annotations

import asyncio
import logging
import os
import statistics
from dataclasses import dataclass
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, FrozenSet, Optional, Tuple

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Policy:
    enabled: bool = False
    roles: FrozenSet[str] = frozenset()
    quantile: float = 0.90
    min_delay_s: float = 0.6
    max_delay_s: float = 3.0
    min_samples: int = 5
    #: Past this share of the provider's daily cap (spent + held), no hedge.
    max_budget_fraction: float = 0.70
    #: Whom the SECOND request is made to ("": the same provider, the same
    #: model). Another model of the same provider, or another provider
    #: altogether, once the lane has a streaming transport for it.
    secondary_provider: str = ""
    secondary_model: str = ""


@dataclass(frozen=True)
class Plan:
    """Hedge after *delay_s* with nothing substantive sent. *basis*: where
    the delay came from. *provider*/*model*: whom the second request is made to."""

    delay_s: float
    basis: str
    provider: str = ""
    model: str = ""


def policy() -> Policy:
    """``hedging`` from the policy file (``policy_file``: read again when it
    changes); ``JARVIS_BRAIN_HEDGING_ENABLED`` overrides its switch.
    Unreadable: off."""
    try:
        from backend.core import policy_file
        raw = policy_file.section("hedging")
        return Policy(
            enabled=policy_file.switch(os.environ.get("JARVIS_BRAIN_HEDGING_ENABLED"), raw.get("enabled", False)),
            roles=frozenset(str(r) for r in raw.get("roles") or ()),
            quantile=min(max(float(raw.get("quantile", 0.90)), 0.5), 0.999),
            min_delay_s=max(float(raw.get("min_delay_s", 0.6)), 0.0),
            max_delay_s=max(float(raw.get("max_delay_s", 3.0)), 0.0),
            min_samples=max(int(raw.get("min_samples", 5)), 2),
            max_budget_fraction=min(max(float(raw.get("max_budget_fraction", 0.70)), 0.0), 1.0),
            secondary_provider=str((raw.get("secondary") or {}).get("provider") or "").strip(),
            secondary_model=str((raw.get("secondary") or {}).get("model") or "").strip())
    except Exception:  # noqa: BLE001 -- unread: nothing is hedged
        logger.debug("[BrainHedge] policy not read: no hedging", exc_info=True)
        return Policy()


def delay_s(model: str, pol: Optional[Policy] = None) -> Tuple[float, str]:
    """``(seconds, basis)``: how long *model*'s first leg may send nothing
    before a second is asked -- its rolling TTFT at the policy's quantile,
    within the policy's bounds; the latest bound before there is evidence."""
    pol = pol or policy()
    low, high = pol.min_delay_s, max(pol.min_delay_s, pol.max_delay_s)
    try:
        from backend.core.ouroboros.governance.dw_discovery_runner import get_ttft_observer
        observer = get_ttft_observer()
        stats = observer.stats(model) if observer is not None else None
    except Exception:  # noqa: BLE001 -- no evidence
        stats = None
    if stats is None or stats.n < pol.min_samples:
        return high, "no evidence yet"
    z = statistics.NormalDist().inv_cdf(pol.quantile)
    learned = (stats.mean_ms + z * stats.stddev_ms) / 1000.0
    return min(max(learned, low), high), f"p{round(pol.quantile * 100)} of {stats.n} first tokens"


def window(role: str, model: str, *, provider: str = "", mode: str = "realtime",
           allowed: Optional[bool] = None) -> Optional[Plan]:
    """How long one call of *role* on *model* may send nothing before a
    second request is considered -- or None: this call is never hedged (and
    why, in the debug log). *allowed*: the caller's own word -- False forbids
    it. Reads nothing but the policy and the model's own timings: it costs a
    call that starts in time nothing."""
    pol = policy()
    why = ("switched off" if not pol.enabled else
           "forbidden by its caller" if allowed is False else
           f"a {mode} call" if mode != "realtime" else
           f"{role} is not a hedged role" if role not in pol.roles else "")
    if why:
        logger.debug("[BrainHedge] %s on %s is not hedged: %s", role, model, why)
        return None
    seconds, basis = delay_s(model, pol)
    return Plan(seconds, basis, pol.secondary_provider or provider, pol.secondary_model or model)


async def affordable(provider: str) -> Tuple[bool, str]:
    """May a second request be paid for NOW? Asked at the moment one would
    be made, never before: not while the task is conserving its budget, nor
    once *provider*'s day (spent and held) has reached the policy's share of
    its cap. What cannot be checked is not doubled. NEVER raises."""
    pol = policy()
    try:
        from backend.core import task_budget
        task = task_budget.current()
        if task is not None and task.conserving:
            return False, "the task is conserving its budget"
    except Exception:  # noqa: BLE001 -- not told: treated as tight
        return False, "the task's budget could not be read"
    try:
        from backend.core import spend_ledger
        standing = await spend_ledger.standing(provider)
        if standing.fraction >= pol.max_budget_fraction:
            return False, (f"{provider} is at {standing.fraction:.0%} of today's cap "
                           f"(no hedging from {pol.max_budget_fraction:.0%})")
    except Exception as exc:  # noqa: BLE001 -- unchecked spend is not doubled
        return False, f"today's spend could not be checked ({type(exc).__name__})"
    return True, ""


async def _pump(queue: "asyncio.Queue[Tuple[int, str, Any]]", index: int, stream: AsyncIterator[Any]) -> None:
    """Every event of one leg onto *queue*, then its end or its fault."""
    try:
        async for event in stream:
            queue.put_nowait((index, "event", event))
        queue.put_nowait((index, "end", None))
    except asyncio.CancelledError:
        raise
    except BaseException as exc:  # noqa: BLE001 -- handed to the race, which decides whose fault counts
        queue.put_nowait((index, "error", exc))


async def _relay_sent(queue: "asyncio.Queue[Tuple[int, str, Any]]", sent: asyncio.Event) -> None:
    """The first request is in its provider's hands: the window opens."""
    await sent.wait()
    queue.put_nowait((0, "sent", None))


async def _following(queue: "asyncio.Queue[Tuple[int, str, Any]]", timeout: Optional[float]) -> Tuple[int, str, Any]:
    if not queue.empty():
        return queue.get_nowait()
    return await asyncio.wait_for(queue.get(), timeout=timeout)


async def _unwind(tasks: Dict[int, "asyncio.Future[None]"], cancelled: set,
                  relay: Optional["asyncio.Future[None]"]) -> None:
    """Once each: a leg cancelled a second time could be stopped in the middle
    of settling its own spend. Each leg ends its own spending hold as it
    unwinds: waited for here, so the call never returns with a hold still open."""
    for i, task in tasks.items():
        if i not in cancelled and not task.done():
            task.cancel()
    if relay is not None:
        relay.cancel()
    await asyncio.gather(*tasks.values(), *([relay] if relay is not None else []), return_exceptions=True)


async def race(first: AsyncIterator[Any], second: Callable[[], AsyncIterator[Any]], delay: float, *,
               may_hedge: Optional[Callable[[], Awaitable[bool]]] = None,
               substantive: Optional[Callable[[Any], bool]] = None,
               on_hedge: Optional[Callable[[], None]] = None,
               on_decided: Optional[Callable[[int, Optional[int]], None]] = None,
               sent: Optional[asyncio.Event] = None) -> AsyncIterator[Any]:
    """The events of whichever leg ANSWERS first (see the module
    docstring). *second* is called -- the second request made -- only if
    *first* has not answered after *delay* seconds, and then only if
    ``may_hedge()`` says so (asked at that moment; no: the first request is
    simply waited for). ``on_hedge()`` when the second is asked;
    ``on_decided(winner, loser)`` at the instant a leg wins (*loser* None
    when no second leg was running), before the loser is cancelled.

    *sent*: set when the first request is in its provider's hands. The delay
    is a time to first token, which is measured from there; this process's
    own work before it (taking the spending hold) is not the model being
    slow, and never makes a second request. None: the delay counts at once.

    *substantive*: which events are an answer beginning (content, a tool
    call). A frame that is not -- a stream's opening header, a keep-alive, a
    model still thinking -- neither wins the race nor stops the clock: it is
    kept, and passed on ahead of the leg's first substantive event if that
    leg wins. None: any event."""
    queue: "asyncio.Queue[Tuple[int, str, Any]]" = asyncio.Queue()
    loop = asyncio.get_running_loop()
    tasks: Dict[int, "asyncio.Future[None]"] = {0: asyncio.ensure_future(_pump(queue, 0, first))}
    relay = asyncio.ensure_future(_relay_sent(queue, sent)) if sent is not None else None
    failed: Dict[int, BaseException] = {}
    cancelled: set = set()
    early: Dict[int, list] = {}
    winner: Optional[int] = None
    declined = False
    hedge_at = loop.time() + max(float(delay), 0.0) if sent is None else None
    try:
        while True:
            waiting_to_hedge = winner is None and 1 not in tasks and 0 not in failed and not declined
            try:
                index, kind, value = await _following(queue, max(hedge_at - loop.time(), 0.0)
                                                      if waiting_to_hedge and hedge_at is not None else None)
            except asyncio.TimeoutError:
                if may_hedge is not None and not await may_hedge():
                    declined = True                             # the first request is waited for, alone
                elif queue.empty():                             # (it may have begun while that was asked)
                    tasks[1] = asyncio.ensure_future(_pump(queue, 1, second()))
                    if on_hedge is not None:
                        on_hedge()
                continue
            if kind == "sent":
                hedge_at = loop.time() + max(float(delay), 0.0)
                continue
            if winner is None:
                if kind == "error":
                    failed[index] = value
                    if len(failed) == len(tasks):
                        raise failed.get(0, value)             # nothing else is running: the first leg's fault
                    continue                                    # the other leg may still answer
                if kind == "event" and substantive is not None and not substantive(value):
                    early.setdefault(index, []).append(value)   # not an answer yet: kept, decides nothing
                    continue
                winner = index
                loser = next((i for i in tasks if i != index and i not in failed), None)
                if on_decided is not None:
                    on_decided(index, loser)
                for i, task in tasks.items():
                    if i != index:
                        cancelled.add(i)
                        task.cancel()
                for kept in early.pop(index, ()):
                    yield kept
                if kind == "end":
                    return
                yield value
                continue
            if index != winner:
                continue                                        # what the loser sent before its cancel landed
            if kind == "event":
                yield value
            elif kind == "error":
                raise value
            else:
                return
    finally:
        await _unwind(tasks, cancelled, relay)


__all__ = ["Plan", "Policy", "affordable", "delay_s", "policy", "race", "window"]

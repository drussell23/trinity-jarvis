"""
JARVIS Neural Mesh — StepPlanCache
===================================
The ways of doing a task that WORKED, kept so the same request is done the
same way again -- also after a restart -- without asking a model.

Two kinds of way, each in its own namespace (neither ever reads the other's):

* ``SIGHT_STEPS`` -- text steps ("Click search bar", ...), replayed whole
  (nothing writes them since work by sight plans one look at a time,
  ``core.look_and_act``; ways kept before then are still readable);
* ``AX_REPLAY``  -- the hands' Accessibility replays (``backend.core.app_hands``):
  each operation's control DESCRIBED (kind, label, container), never a
  reading's ids, so ``bind_replay`` finds it again in the window as it is now.

ONLY THE SAME REQUEST
---------------------
A plan is a list of ACTIONS: replayed for another request, it does the other
request. 2026-11-14 07:43, "play the second video": the cache answered with
the plan of an earlier, different request ("open a new tab, go to YouTube,
type Stevie, play the FIRST result") -- similar enough in wording (cosine
>= 0.85) to count as the same -- and JARVIS opened a new tab and replayed it.
So a hit is the request's own key (its words as a person reads them, and the
app -- :func:`plan_key`), never a similarity search.

WHERE THEY LIVE
---------------
In JARVIS's one local memory (``backend.core.voice_memory``: its ``plans``
table, one SQLite file on this Mac, written on its one worker thread).
2026-11-15: this cache was an in-memory ChromaDB collection since it was
written (``EphemeralClient``, 2026-03-18) -- every way JARVIS learned was
gone at the next restart -- and it ran a second embedder (MiniLM) whose
vectors no lookup used once hits became exact. Memory switched off
(``JARVIS_MEMORY_ENABLED=false``) keeps nothing here either.

WHAT IS KEPT, AND FOR HOW LONG
------------------------------
One decision for every caller (:meth:`StepPlanCache.record_outcome`):

* a way that worked and was not replayed whole (new, or partly chosen afresh
  because the window changed) is kept -- replacing the old one in one
  statement, its count started again;
* a replay that worked again counts (``verified_runs``, ``verified_at``);
* a replay that failed, or could not be used, forgets the way: the next run
  plans live, and the way that then works is kept.

A new way is published as ``plan.cached`` on the Trinity event bus
(best-effort), so Reactor can learn across sessions.
"""

from __future__ import annotations

import logging
import time
from typing import Any, List, Optional, Sequence

logger = logging.getLogger(__name__)

#: The namespaces: the sight agent's text steps and the hands' replays.
SIGHT_STEPS = "sight_steps"
AX_REPLAY = "ax_replay"

#: What :meth:`StepPlanCache.record_outcome` did.
KEPT, CONFIRMED, FORGOTTEN, UNCHANGED = "kept", "confirmed", "forgotten", ""


def plan_key(app_name: str, goal: str) -> str:
    """The request's identity: the app and the goal as a person reads them
    (case, punctuation and spacing do not make another request)."""
    from backend.core.outbound_message import plain

    return f"{plain(app_name)}: {plain(goal)}"


class StepPlanCache:
    """The kept ways, over JARVIS's local memory. Every method is async (the
    memory's worker thread does the I/O) and NEVER raises: the cache is an
    optimisation, never a reason for a task to fail."""

    def __init__(self, memory: Any = None) -> None:
        #: None: the process's memory, resolved at each call (its path is read then).
        self._memory = memory

    def _store(self) -> Any:
        if self._memory is not None:
            return self._memory
        from backend.core.voice_memory import get_voice_memory
        return get_voice_memory()

    # -- reading -----------------------------------------------------------------------
    async def get_cached_plan(
        self, goal: str, app_name: str, *, keyspace: str = SIGHT_STEPS
    ) -> Optional[List[str]]:
        """The kept way of THIS request (its words, for this app), or None."""
        try:
            kept = await self._store().plan(keyspace, plan_key(app_name, goal))
        except Exception as exc:  # noqa: BLE001 -- unreadable: no replay, the run plans live
            logger.warning("[StepPlanCache] lookup failed: %r", exc)
            return None
        if kept is None:
            logger.debug("[StepPlanCache] MISS  %s  goal=%r", keyspace, goal[:60])
            return None
        logger.debug("[StepPlanCache] HIT   %s  goal=%r  steps=%d  worked %d time(s)",
                     keyspace, goal[:60], len(kept.steps), kept.verified_runs)
        return list(kept.steps)

    async def plan_count(self, keyspace: Optional[str] = None) -> int:
        """How many ways are kept (in *keyspace*, or in all). 0 on any error."""
        try:
            return int(await self._store().plan_count(keyspace))
        except Exception:  # noqa: BLE001
            return 0

    # -- the one decision after a run --------------------------------------------------
    async def record_outcome(
        self,
        goal: str,
        app_name: str,
        steps: Sequence[str],
        *,
        keyspace: str = SIGHT_STEPS,
        replayed: bool,
        replayed_whole: bool,
        worked: bool,
    ) -> str:
        """After a run of *goal* in *app_name*: keep the way that worked,
        count a replay that worked again, forget a replay that failed. Returns
        what was done (:data:`KEPT`, :data:`CONFIRMED`, :data:`FORGOTTEN`, or
        :data:`UNCHANGED`).

        *replayed*: a kept way was offered to this run; *replayed_whole*: the
        run did ALL of it from the kept way (nothing chosen afresh); *steps*:
        the way the run actually took."""
        if worked and replayed and replayed_whole:
            return CONFIRMED if await self.confirm(goal, app_name, keyspace=keyspace) else UNCHANGED
        if worked:
            return KEPT if steps and await self.store_plan(goal, app_name, list(steps), keyspace=keyspace) \
                else UNCHANGED
        if replayed:
            return FORGOTTEN if await self.invalidate(goal, app_name, keyspace=keyspace) else UNCHANGED
        return UNCHANGED

    # -- the primitives ----------------------------------------------------------------
    async def store_plan(
        self, goal: str, app_name: str, steps: List[str], *, keyspace: str = SIGHT_STEPS
    ) -> bool:
        """Keep a way that has just worked (replacing an earlier one). True when kept."""
        if not steps:
            return False
        try:
            kept = await self._store().keep_plan(keyspace, plan_key(app_name, goal),
                                                 app=app_name, goal=goal, steps=steps)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[StepPlanCache] the way was not kept: %r", exc)
            return False
        if kept:
            logger.debug("[StepPlanCache] kept  %s  goal=%r  steps=%d", keyspace, goal[:60], len(steps))
            await self._emit_plan_cached_event(goal, app_name, steps, keyspace)
        return bool(kept)

    async def confirm(self, goal: str, app_name: str, *, keyspace: str = SIGHT_STEPS) -> bool:
        """A replay of the kept way worked again. True when one was kept."""
        try:
            return bool(await self._store().confirm_plan(keyspace, plan_key(app_name, goal)))
        except Exception as exc:  # noqa: BLE001
            logger.debug("[StepPlanCache] confirm failed: %r", exc)
            return False

    async def invalidate(self, goal: str, app_name: str, *, keyspace: str = SIGHT_STEPS) -> bool:
        """Forget the kept way. True when one was kept (and is now gone)."""
        try:
            gone = bool(await self._store().forget_plan(keyspace, plan_key(app_name, goal)))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[StepPlanCache] the way could not be forgotten: %r", exc)
            return False
        if gone:
            logger.debug("[StepPlanCache] forgotten  %s  goal=%r", keyspace, goal[:60])
        return gone

    async def _emit_plan_cached_event(self, goal: str, app_name: str, steps: List[str], keyspace: str) -> None:
        """Publish a plan.cached event to the Trinity bus (best-effort, never raises)."""
        try:
            from backend.core.trinity_event_bus import get_event_bus_if_exists  # noqa: PLC0415

            bus = get_event_bus_if_exists()
            if bus is None:
                return
            await bus.publish_raw(
                topic="plan.cached",
                data={
                    "goal": goal,
                    "app_name": app_name,
                    "keyspace": keyspace,
                    "steps": steps,
                    "steps_count": len(steps),
                    "timestamp": time.time(),
                },
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("[StepPlanCache] Trinity event publish failed: %s", exc)


_cache_instance: Optional[StepPlanCache] = None


def get_step_plan_cache() -> StepPlanCache:
    """Return (creating if needed) the process-wide StepPlanCache singleton."""
    global _cache_instance
    if _cache_instance is None:
        _cache_instance = StepPlanCache()
    return _cache_instance


__all__ = ["AX_REPLAY", "CONFIRMED", "FORGOTTEN", "KEPT", "SIGHT_STEPS", "StepPlanCache", "UNCHANGED",
           "get_step_plan_cache", "plan_key"]

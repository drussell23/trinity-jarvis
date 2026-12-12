"""plan_barriers - a plan's read-after-write barriers, from what each step does to the desktop.

A plan's ``after`` says which results a step NEEDS (the planner's field, the
model's job). It never said that a look at the screen must wait for the open
planned just before it: two steps with no result between them ran at once,
and the look saw the screen as it was before the open (2026-11-25 plan, #4).
Ordering on the desktop is structural, so it is the scheduler's job:

* every capability declares what it does to the desktop
  (``agent_bindings.desktop_effect_of``: DESKTOP_PURE / DESKTOP_READS /
  DESKTOP_MUTATES; undeclared counts as mutating);
* :func:`barriers` derives ordering edges (``DAGNode.waits_for``) in the
  plan's own order: a step that changes the screen waits for the change
  before it and every read since; a step that reads it waits for the change
  before it. Reads run beside each other; pure steps run beside anything;
* between a change and what follows it, :class:`Settles` waits for the
  window the change reported (pid, window id, frame) to settle on the
  capture stream's own changes (``window_settle``) -- once per change, for
  every step after it -- bounded by ``desktop.barrier.settle_max_s``. It
  never starts the stream (a barrier is not a reason to capture the screen):
  with no stream, or no window reported, the order alone holds, and the log
  says why there was no settle.

An ordering edge only orders: a change that failed still ends before the
read runs, and the read reports what the screen shows. A wait is never an
effect, so it stops with the command (``command_cancel``).
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Mapping, Optional, Sequence

from backend.core.agent_bindings import DESKTOP_MUTATES, DESKTOP_PURE, DESKTOP_READS, desktop_effect_of

logger = logging.getLogger(__name__)


def _indices(raw: Any, size: int) -> List[int]:
    found = []
    for dep in raw or []:
        try:
            j = int(dep)
        except (TypeError, ValueError):
            continue
        if 0 <= j < size:
            found.append(j)
    return found


def order(steps: Sequence[Mapping[str, Any]]) -> List[int]:
    """The plan's steps in the order they may start: by their dependencies,
    ties in the order they were planned. A cycle (refused later by the DAG
    planner) leaves the rest in plan order, so the barriers never add one."""
    size = len(steps)
    needs = [set(_indices(step.get("dependencies"), size)) - {i} for i, step in enumerate(steps)]
    done: List[int] = []
    left = list(range(size))
    while left:
        ready = next((i for i in left if needs[i] <= set(done)), None)
        if ready is None:
            return done + left
        done.append(ready)
        left.remove(ready)
    return done


def effects(steps: Sequence[Mapping[str, Any]], capabilities: Optional[Sequence[str]] = None,
            desktop_of: Callable[[str], str] = desktop_effect_of) -> List[str]:
    """What each step does to the desktop: *desktop_of* the capability it
    resolved to (*capabilities*, by index), else the one it was planned for."""
    said = list(capabilities or [])
    return [desktop_of(str((said[i] if i < len(said) else "") or step.get("capability") or ""))
            for i, step in enumerate(steps)]


def barriers(steps: Sequence[Mapping[str, Any]], desktop: Sequence[str]) -> List[FrozenSet[int]]:
    """For each step, the steps it must start after (ordering only), from
    what each does to the desktop (*desktop*, by index: :func:`effects`)."""
    edges: List[FrozenSet[int]] = [frozenset() for _ in steps]
    last_change: Optional[int] = None
    reads_since: List[int] = []
    for i in order(steps):
        effect = desktop[i] if i < len(desktop) else DESKTOP_MUTATES
        if effect == DESKTOP_PURE:
            continue
        after = {last_change} if last_change is not None else set()
        if effect == DESKTOP_READS:
            reads_since.append(i)
        else:  # DESKTOP_MUTATES, or anything undeclared
            after.update(reads_since)
            last_change, reads_since = i, []
        edges[i] = frozenset(after - set(_indices(steps[i].get("dependencies"), len(steps))) - {i})
    return edges


def with_barriers(steps: List[Dict[str, Any]], desktop: Sequence[str]) -> List[Dict[str, Any]]:
    """Copies of *steps*, each with its ``waits_for`` (step indices, as the
    DAG planner reads them; a key the dispatcher owns,
    ``action_contract.RESERVED``)."""
    edges = barriers(steps, desktop)
    return [{**step, "waits_for": sorted(edges[i])} for i, step in enumerate(steps)]


def settle_max_s() -> Optional[float]:
    """``desktop.barrier.settle_max_s`` from the policy, or None when it is
    missing or malformed: the order then holds without a settle -- never a
    wait on a guessed bound."""
    from backend.core import policy_file

    try:
        value = float(dict(policy_file.section("desktop").get("barrier") or {})["settle_max_s"])
    except (KeyError, TypeError, ValueError):
        return None
    return value if value > 0 else None


def target_of(result: Any) -> Any:
    """The window a step's result says it changed (``window_settle.Target``):
    a pid, a window id and a frame, at the top of the result or under its
    ``window`` / ``state``; None when it names no such window."""
    from backend.vision.window_settle import Target

    if not isinstance(result, Mapping):
        return None
    for place in (result, result.get("window"), result.get("state")):
        if not isinstance(place, Mapping):
            continue
        pid, window_id, frame = place.get("pid", result.get("pid")), place.get("window_id"), place.get("frame")
        if isinstance(pid, int) and not isinstance(pid, bool) and isinstance(window_id, int) \
                and isinstance(frame, (list, tuple)) and len(frame) == 4:
            try:
                box = tuple(float(v) for v in frame)
            except (TypeError, ValueError):
                continue
            return Target(pid=pid, window_id=window_id, frame=box)  # type: ignore[arg-type]
    return None


@dataclass(frozen=True)
class Waited:
    """How the step after a change waited for it: ``outcome`` is the
    window's settle (``window_settle``) or why there was none."""

    step: str
    outcome: str
    waited_s: float = 0.0


NO_WINDOW = "no_window_reported"
NO_BOUND = "no_settle_bound"
NO_STREAM = "no_stream"


class Settles:
    """One plan's settles: each change is settled ONCE, however many steps
    wait for it (the first to ask starts it, the rest await the same)."""

    def __init__(self, desktop: Sequence[str], *, source: Any = None, max_s: Optional[float] = None,
                 arming: Any = None) -> None:
        """*desktop*: what each step does to the desktop, by index
        (:func:`effects`); only a change is settled."""
        self._desktop = {f"node-{i}": effect for i, effect in enumerate(desktop)}
        self._source, self._max_s, self._arming = source, max_s, arming
        self._tasks: Dict[str, "asyncio.Future[Waited]"] = {}
        self.waited: List[Waited] = []

    async def after(self, node: Any, waited_for: Iterable[Any]) -> None:
        """The DAG executor's ``before_run``: every change the step *node*
        waits for, settled (a step after a read waits for nothing more)."""
        from backend.core import command_cancel

        changes = [w for w in waited_for if self._desktop.get(w.node_id, DESKTOP_MUTATES) == DESKTOP_MUTATES]
        for change in changes:
            task = self._tasks.get(change.node_id)
            if task is None:
                task = asyncio.ensure_future(self._settle(change))
                self._tasks[change.node_id] = task
            await command_cancel.race(asyncio.shield(task))

    async def _settle(self, change: Any) -> Waited:
        from backend.vision import window_settle

        target = target_of(change.result)
        max_s = self._max_s if self._max_s is not None else settle_max_s()
        source = self._source if self._source is not None else (
            window_settle.main_display_source() if target is not None else None)
        if target is None:
            done = Waited(change.node_id, NO_WINDOW)
        elif max_s is None:
            done = Waited(change.node_id, NO_BOUND)
        elif source is None:
            done = Waited(change.node_id, NO_STREAM)
        else:
            async with (self._arming or window_settle.arming)(source, target) as settler:
                settled = await settler.settled(max_s)
            done = Waited(change.node_id, settled.outcome, settled.waited_s)
        logger.info("[PlanBarrier] after %s (%s): %s%s", change.node_id, (change.goal or "")[:60], done.outcome,
                    f" in {done.waited_s:.2f}s" if done.waited_s else "")
        self.waited.append(done)
        return done


__all__ = ["DESKTOP_MUTATES", "DESKTOP_PURE", "DESKTOP_READS", "NO_BOUND", "NO_STREAM", "NO_WINDOW", "Settles",
           "Waited", "barriers", "effects", "order", "settle_max_s", "target_of", "with_barriers"]

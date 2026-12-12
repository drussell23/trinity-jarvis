"""owned_work -- what a service started, it stops, and it waits until it has stopped.

WHY
---
``IntakeLayerService.stop()`` returned with fifteen of its tasks still
running. One sensor's ``stop()`` only cleared a flag its loop reads after a
sleep of hours; fifteen cancelled a task and returned without awaiting it; a
task the event channel started and a background index build had no stop at
all. A test that booted the service left them to the next test, and a
shutdown left them to the interpreter's teardown.

WHAT
----
* :func:`tasks_held_by` -- the tasks a set of owners hold: every
  ``asyncio.Task`` one of their attributes references, directly or inside a
  list, tuple, set or dict. A background task is held by what started it
  (the contract ``tests/governance/intake/test_owned_work.py`` pins over the
  sensor sources), so this is the whole of what they must stop.
* :func:`settle` -- cancel what still runs (once: a task its owner already
  cancelled is in its cleanup, and is not interrupted) and wait for it, for at most the
  policy's ``intake.stop_timeout_s``. A task that outlives the wait is said
  through ``recurring_failure`` (kernel audit K6) and named in the result:
  never silently left, never waited for without a bound.

The bound lives in ``brain_selection_policy.yaml`` (``intake``). When the
policy does not give one the tasks are still cancelled, and the wait is one
turn of the loop: a missing setting never turns a stop into a hang.
"""
from __future__ import annotations

import asyncio
import logging
import threading
from dataclasses import dataclass
from typing import Any, Dict, Iterable, Optional, Set, Tuple

logger = logging.getLogger(__name__)

SECTION = "intake"

_said: Set[str] = set()
_said_lock = threading.Lock()


@dataclass(frozen=True)
class Bounds:
    """The policy's bounds (``intake``), validated."""
    stop_timeout_s: float


def _seconds(value: Any, least: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or value < least:
        raise ValueError(f"{value!r} is not a number of seconds >= {least}")
    return float(value)


def parse(section: Dict[str, Any]) -> Bounds:
    """*section* as bounds. Raises ``ValueError`` naming what does not hold."""
    if not isinstance(section, dict):
        raise ValueError("the section is not a mapping")
    return Bounds(_seconds(section.get("stop_timeout_s"), 0.0))


def _say_once(key: str, message: str, *args: Any) -> None:
    with _said_lock:
        if key in _said:
            return
        _said.add(key)
    logger.warning(message, *args)


def bounds() -> Optional[Bounds]:
    """The policy's bounds; None (said once) when the policy does not give them."""
    try:
        from backend.core import policy_file
        return parse(policy_file.section(SECTION))
    except Exception as exc:  # noqa: BLE001 -- an unreadable policy never turns a stop into a failure
        _say_once("bounds", "[OwnedWork] policy section %r does not hold (%s): a stop cancels its tasks "
                  "and does not wait for them", SECTION, exc)
        return None


def _tasks_in(value: Any) -> Iterable["asyncio.Task[Any]"]:
    if isinstance(value, asyncio.Task):
        yield value
    elif isinstance(value, dict):
        yield from (item for item in list(value.values()) if isinstance(item, asyncio.Task))
    elif isinstance(value, (list, tuple, set, frozenset)):
        yield from (item for item in list(value) if isinstance(item, asyncio.Task))


def tasks_held_by(*owners: Any) -> Set["asyncio.Task[Any]"]:
    """Every task an attribute of one of *owners* references (module docstring)."""
    held: Set["asyncio.Task[Any]"] = set()
    for owner in owners:
        for value in list(getattr(owner, "__dict__", {}).values()):
            held.update(_tasks_in(value))
    return held


def _mine(tasks: Iterable["asyncio.Task[Any]"]) -> Set["asyncio.Task[Any]"]:
    """The tasks of *tasks* this loop can wait for: its own, unfinished, and not the caller."""
    loop, me = asyncio.get_running_loop(), asyncio.current_task()
    return {task for task in tasks if task is not me and not task.done() and task.get_loop() is loop}


def _asked_to_end(task: "asyncio.Task[Any]") -> bool:
    """Whether *task* was already cancelled (its owner's stop did it). A
    second cancel would land inside the cleanup the first one started and
    cut it short; where the interpreter cannot say, it is cancelled again."""
    cancelling = getattr(task, "cancelling", None)
    return bool(cancelling()) if callable(cancelling) else False


def _name(task: "asyncio.Task[Any]") -> str:
    coro = task.get_coro()
    return f"{task.get_name()} ({getattr(coro, '__qualname__', type(coro).__name__)})"


def _report(stubborn: Iterable["asyncio.Task[Any]"], timeout_s: float, site: str) -> Tuple[str, ...]:
    from backend.core import recurring_failure
    names = tuple(sorted(_name(task) for task in stubborn))
    for name in names:
        recurring_failure.note(asyncio.TimeoutError(f"{name} still runs {timeout_s:g}s after it was cancelled"),
                               site=f"{site}: {name}")
    return names


async def settle(tasks: Iterable["asyncio.Task[Any]"], *, site: str) -> Tuple[str, ...]:
    """Cancel each of *tasks* that still runs and wait until they have all
    ended, for at most the policy's bound. The names of those that had not:
    each already said through ``recurring_failure`` under *site*."""
    pending = _mine(tasks)
    for task in pending:
        if not _asked_to_end(task):
            task.cancel()
    if not pending:
        return ()
    b = bounds()
    if b is None:
        await asyncio.sleep(0)
        return ()
    _, stubborn = await asyncio.wait(pending, timeout=b.stop_timeout_s)
    return _report(stubborn, b.stop_timeout_s, site) if stubborn else ()


def reset_for_tests() -> None:
    with _said_lock:
        _said.clear()


__all__ = ["Bounds", "bounds", "parse", "reset_for_tests", "settle", "tasks_held_by"]

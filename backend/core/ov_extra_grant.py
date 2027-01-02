"""
ov_extra_grant - O+V asks the kernel for more memory than it was granted (step 7 of the memory plan, kernel side).

The kernel starts O+V under a grant and adds a burst while it works (``core.ov_sibling``). Inside O+V one
door shares that out; when a request does not fit, the door asks here. The memory authority decides: there is
no second judge. Two private files beside ``core.ov_work_state``'s, each replaced whole and written by one side:

* ``extra_ask.json``, O+V's: ``wanted_mb`` is ALL it wants beyond its start grant and burst, now -- a state,
  not an order, so a lost or repeated word does no harm, and 0 gives everything back. ``taken`` says its own
  use already includes what it was given before this ask. ``ask_epoch`` grows with each ask; ``at`` is when.
* ``extra_grant.json``, the kernel's: ``state`` is ``granted`` | ``refused`` | ``none`` for the ask named by
  ``for_ask_epoch``; ``extra_mb`` is what is granted beyond start and burst NOW (a refusal takes nothing
  back); ``total_mb`` is everything granted now, rewritten whenever that changes, with or without an ask;
  ``reason``, ``kernel_pid`` and ``emitted_at`` as in the burst's answer.

WHY ``taken``. The authority keeps memory aside only for a grant still PENDING; of a committed one it holds
that its pages are in use and already missing from what is free. An extra grant committed when given would be
promised again to the next who asks. So it stays pending until O+V says the memory is taken -- or until
``ov_sibling.grant_ttl_s`` has passed: a pending grant also holds one of the few loads the authority allows at
once, and one never confirmed would keep the kernel's own models from loading.

A refused ask stands: it is asked again at the authority's next word, until O+V asks for something else.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Set, Tuple

from backend.core import ov_work_state as ows

logger = logging.getLogger(__name__)

COMPONENT = "ov_sibling:extra"
_MB = 1024 * 1024


def ask_path() -> Path:
    return ows.state_path().parent / "extra_ask.json"


def grant_path() -> Path:
    return ows.state_path().parent / "extra_grant.json"


def _whole(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _amount(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0


_ASK = {"ask_epoch": _whole, "wanted_mb": _amount, "taken": lambda v: isinstance(v, bool), "at": _amount}
_GRANT = {"for_ask_epoch": _whole, "state": lambda v: v in ows.GRANT_STATES,
          "extra_mb": _amount, "total_mb": _amount, "reason": lambda v: isinstance(v, str),
          "kernel_pid": lambda v: _whole(v) and v > 0, "emitted_at": _amount}


def _read(path: Path, shape: Mapping[str, Callable[[Any], bool]]) -> Optional[Dict[str, Any]]:
    """The record at *path*, or None: none, unreadable, or not of *shape* (never half read). Blocking."""
    try:
        found = json.loads(path.read_text())
        return {key: found[key] for key in shape} if all(holds(found[key]) for key, holds in shape.items()) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _write(path: Path, record: Dict[str, Any]) -> bool:
    """Blocking. True when written. NEVER raises."""
    try:
        from backend.core.kernel_runtime_identity import write_private_json
        write_private_json(path, record)
        return True
    except Exception:  # noqa: BLE001
        logger.debug("[OvExtraGrant] %s not written", path.name, exc_info=True)
        return False


def write_ask(wanted_mb: float, *, epoch: int, taken: bool = False) -> bool:
    """O+V asks (module docstring). Blocking. True when written. NEVER raises."""
    record = {"ask_epoch": epoch, "wanted_mb": wanted_mb, "taken": taken, "at": time.time()}
    return all(holds(record[key]) for key, holds in _ASK.items()) and _write(ask_path(), record)


def read_ask() -> Optional[Dict[str, Any]]:
    return _read(ask_path(), _ASK)


def read_grant() -> Optional[Dict[str, Any]]:
    """The kernel's last word; whose it is (``kernel_pid``) is the reader's to check."""
    return _read(grant_path(), _GRANT)


def limits() -> Tuple[float, float]:
    """(the most O+V may hold beyond start and burst, in MB; how long a grant may stay pending, in seconds).
    RAISES ValueError when the policy does not hold."""
    from backend.core import policy_file
    found = policy_file.section("ov_sibling")
    extra = found.get("extra")
    most = extra.get("max_mb") if isinstance(extra, Mapping) else None
    if not _amount(most) or not most:
        raise ValueError("ov_sibling.extra.max_mb is not a number above 0")
    return float(most), float(found["grant_ttl_s"])


async def give_back(grant: Any, why: str) -> None:
    """Return *grant* to the authority: released when committed, else rolled back. NEVER raises."""
    try:
        if getattr(grant, "_committed", False):
            await grant.release()
        else:
            await grant.rollback(why)
    except Exception:  # noqa: BLE001
        logger.debug("[OvExtraGrant] a grant was not returned (%s)", why, exc_info=True)


class ExtraGrant:
    """What the kernel holds for its O+V beyond the start grant and the burst.

    *others* says what those two hold, in bytes; *changed* is called when what this holds may have changed."""

    def __init__(self, others: Callable[[], int], changed: Callable[[], None]) -> None:
        self._others, self._changed = others, changed
        self._leases: List[Any] = []                       # oldest first
        self._ask: Optional[Dict[str, Any]] = None
        self._state, self._reason = ows.NONE, ""
        self._lock, self._said = asyncio.Lock(), asyncio.Lock()
        self._tasks: Set[Any] = set()                      # held until done: the loop keeps only weak references

    @property
    def held(self) -> int:
        """Bytes granted beyond the start grant and the burst."""
        return sum(int(lease.granted_bytes) for lease in self._leases)

    async def to(self, ask: Optional[Dict[str, Any]]) -> None:
        """Make what is held what *ask* wants (None: nothing was asked), and answer it. NEVER raises."""
        async with self._lock:
            self._ask = ask
            await self._decide()
        await self.say()

    async def again(self) -> None:
        """The authority's word changed: an ask it refused is asked again. NEVER raises."""
        async with self._lock:
            if self._state != ows.REFUSED:                 # looked at under the lock: O+V may have just stopped
                return
            await self._decide()
        await self.say()

    async def _decide(self) -> None:
        try:
            self._state, self._reason = await self._meet(self._ask) if self._ask else (ows.NONE, "nothing was asked")
        except Exception as exc:  # noqa: BLE001 -- O+V is told, never left waiting
            logger.debug("[OvExtraGrant] an ask was not handled", exc_info=True)
            self._state, self._reason = ows.NONE, f"the kernel could not handle it ({exc})"
        self._changed()

    async def drop(self, why: str) -> None:
        """O+V ended: everything goes back, and its ask is forgotten. NEVER raises."""
        async with self._lock:
            self._ask, self._state, self._reason = None, ows.NONE, why
            await self._shrink_to(0, why)
            self._changed()
        await self.say()

    def _start(self, work: Any) -> None:
        task = asyncio.ensure_future(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def tell(self) -> None:
        """:meth:`say`, without waiting for it."""
        self._start(self.say())

    async def _taken_by(self, lease: Any, ttl_s: float) -> None:
        """*lease* has been pending long enough (module docstring). A lease given back since is left alone."""
        await asyncio.sleep(ttl_s)
        async with self._lock:
            if lease in self._leases:
                logger.info("[OvExtraGrant] %.0f MB was never said to be taken: counted as in use",
                            lease.granted_bytes / _MB)
                await lease.commit(lease.granted_bytes)

    async def say(self) -> None:
        """Write what is granted now for O+V to read. Read under the lock that writes it: the last word is true."""
        async with self._said:
            extra, total = self.held, self.held + self._others()
            await asyncio.to_thread(_write, grant_path(), {
                "for_ask_epoch": self._ask["ask_epoch"] if self._ask else 0, "state": self._state,
                "extra_mb": round(extra / _MB, 1), "total_mb": round(total / _MB, 1), "reason": self._reason,
                "kernel_pid": os.getpid(), "emitted_at": time.time()})

    async def _meet(self, ask: Dict[str, Any]) -> Tuple[str, str]:
        wanted = int(ask["wanted_mb"] * _MB)
        await self._shrink_to(wanted, "O+V needs less")
        if ask["taken"]:
            for lease in self._leases:
                await lease.commit(lease.granted_bytes)
        more = wanted - self.held
        if more <= 0:
            return (ows.GRANTED, "") if wanted else (ows.NONE, "nothing more is wanted")
        most, ttl_s = limits()
        if wanted > most * _MB:
            return ows.REFUSED, f"{ask['wanted_mb']:.0f} MB is more than the {most:.0f} MB O+V may ask for"
        return await self._grow_by(more, ttl_s)

    async def _grow_by(self, more: int, ttl_s: float) -> Tuple[str, str]:
        from backend.core.memory_budget_broker import BudgetDeniedError, get_memory_budget_broker
        from backend.core.memory_types import BudgetPriority, StartupPhase
        broker = get_memory_budget_broker()
        if broker is None:
            return ows.NONE, "no memory authority runs here"
        try:
            lease = await broker.request(COMPONENT, more, BudgetPriority.BACKGROUND, StartupPhase.BACKGROUND,
                                         ttl_seconds=ttl_s)
        except BudgetDeniedError as refused:
            logger.info("[OvExtraGrant] %.0f MB more was refused: %s", more / _MB, refused)
            return ows.REFUSED, str(refused)
        self._leases.append(lease)
        self._start(self._taken_by(lease, ttl_s))
        logger.info("[OvExtraGrant] %.0f MB more granted, %.0f MB extra in all", more / _MB, self.held / _MB)
        return ows.GRANTED, ""

    async def _shrink_to(self, wanted: int, why: str) -> None:
        """Give back what is held above *wanted*, the newest first."""
        while self.held > wanted:
            lease, above = self._leases[-1], self.held - wanted
            if above < lease.granted_bytes:
                from backend.core.memory_budget_broker import get_memory_budget_broker
                broker = get_memory_budget_broker()
                if broker is not None:
                    await broker.amend_lease_bytes(lease.lease_id, lease.granted_bytes - above)
                return
            self._leases.pop()
            await give_back(lease, why)


__all__ = ["COMPONENT", "ExtraGrant", "ask_path", "give_back", "grant_path", "limits", "read_ask", "read_grant",
           "write_ask"]

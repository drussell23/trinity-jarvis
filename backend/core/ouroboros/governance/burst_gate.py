"""burst_gate - an operation waits for its memory before its heavy work.

O+V asks the kernel for a work burst when an operation starts working
(``core.ov_work_state``), and the kernel asks the memory authority
(``core.ov_sibling``). Nothing waited for the answer (audit 2026-12-02): an
operation went straight into context expansion, generation and the test run
on whatever memory there was -- on a 16 GB Mac, into swap -- whether the
burst had been granted, refused, or not yet answered.

Now the kernel answers every request (``ov_work_state.write_grant``: granted,
refused with the authority's reason, or none), and an operation of the O+V
JARVIS owns waits at :func:`checkpoint` before each heavy phase until:

* the grant names ITS request (``for_request_epoch`` -- an answer to an
  earlier request is not this one's) and its own kernel (``kernel_pid``);
* there is room: at most ``min(max_concurrent_heavy_ops, granted_mb //
  per_op_burst_mb)`` operations work at once, and the next to go is the one
  ranked first -- a person's goal (``spend_pools.asked_by_a_person``), then
  a sense finding of high urgency (``high_urgencies``), then everything
  else -- with ageing (``aging_s``) so nothing waits forever behind newer
  work of a higher rank.

While this machine swaps heavily (``sovereign_state.held_work``; operator,
2027-01-01) no NEW operation starts, whatever was granted: one that already
began goes on, and an applied change is verified. The wait is the one below.

Woken, never polled: by the grant file changing (``file_watch.follow``), the
hold on new work beginning or ending (``sovereign_state.watch``), a cancel request (:func:`note_cancel_requested`), the voice turning
(``voice_activity.on_change``), an operation leaving its heavy phases, and
the owning kernel ending (``process_exit``) -- then O+V stands alone and
nothing is held back.

While the user is being served (``spend_pools.live_now``, which follows the
kernel's voice surface), the wait is PAUSED and its clock is frozen: a long
conversation is not headroom that never came. The wait ends:

* before anything is applied (an ``ADMIT`` checkpoint): ``/cancel`` ends the
  operation (``cancelled``); past ``wait_timeout_s`` of headroom-waiting it is
  deferred (``deferred_headroom``) -- the sense that found it finds it again;
  a person's goal gets ``user_goal_wait_timeout_s`` and an explicit notice,
  so it never silently disappears. ``max_wall_wait_s`` bounds the whole wait.
* after the change is applied (a ``CONTINUE`` checkpoint, before VERIFY): it
  never ends the operation -- an applied change is verified. ``/cancel``
  returns to the pipeline's own handling; past the timeouts it goes on
  without the burst, said.

The O+V that runs on its own (no kernel owns it) never waits. Every bound is
the policy's (``ov_sibling.burst.gate``). Python 3.9+, ``from __future__
import annotations``.
"""
from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Set

from backend.core.async_offload import set_within

logger = logging.getLogger(__name__)

ADMIT, CONTINUE = "admit", "continue"
#: Ranks, first served first.
USER_GOAL, HIGH_URGENCY, OTHER = 0, 1, 2
RANK_NAMES = {USER_GOAL: "a person's goal", HIGH_URGENCY: "an urgent finding", OTHER: "background work"}
CANCELLED_REASON, DEFERRED_REASON = "user_cancelled", "deferred_headroom"


class BurstWaitEnded(Exception):
    """An ADMIT checkpoint's wait ended the operation: *reason* is
    ``user_cancelled`` or ``deferred_headroom``; *said* is why, in words."""

    def __init__(self, reason: str, said: str) -> None:
        super().__init__(f"{reason}: {said}")
        self.reason, self.said = reason, said


def policy() -> Optional[Dict[str, Any]]:
    """``ov_sibling.burst.gate``. None when it does not hold -- then no
    operation waits (as before), said once."""
    try:
        from backend.core import policy_file
        found = policy_file.section("ov_sibling")["burst"]["gate"]
        out: Dict[str, Any] = {}
        for key, kind, low in (("max_concurrent_heavy_ops", int, 1), ("per_op_burst_mb", float, None),
                               ("wait_timeout_s", float, None), ("user_goal_wait_timeout_s", float, None),
                               ("max_wall_wait_s", float, None), ("aging_s", float, None)):
            value = found[key]
            if isinstance(value, bool) or not isinstance(value, (int, float)) or (kind is int and not isinstance(value, int)):
                raise ValueError(f"burst.gate.{key} is a number")
            if (low is not None and value < low) or (low is None and value <= 0):
                raise ValueError(f"burst.gate.{key} is above 0")
            out[key] = kind(value)
        if out["max_wall_wait_s"] < max(out["wait_timeout_s"], out["user_goal_wait_timeout_s"]):
            raise ValueError("burst.gate.max_wall_wait_s bounds the other waits: it is not below them")
        urgencies = found["high_urgencies"]
        if not isinstance(urgencies, list) or not all(isinstance(u, str) and u.strip() for u in urgencies):
            raise ValueError("burst.gate.high_urgencies is a list of urgency names")
        out["high_urgencies"] = frozenset(u.strip().lower() for u in urgencies)
        return out
    except Exception as exc:  # noqa: BLE001
        _say_once("policy", "[BurstGate] ov_sibling.burst.gate does not hold (%s): no operation waits for its "
                            "burst", exc)
        return None


_said: Set[str] = set()


def _say_once(key: str, message: str, *args: Any) -> None:
    if key not in _said:
        _said.add(key)
        logger.warning(message, *args)


def _fits(found: Dict[str, Any], granted_mb: float) -> int:
    """How many operations a grant of *granted_mb* lets work at once."""
    return min(found["max_concurrent_heavy_ops"], max(1, int(granted_mb // found["per_op_burst_mb"])))


def rank_of(ctx: Any, found: Dict[str, Any]) -> int:
    """Who the operation is for: a person's goal, an urgent finding, or other."""
    try:
        from backend.core.ouroboros.governance.owner_first import ctx_is_owner_direct
        if ctx_is_owner_direct(ctx):
            return USER_GOAL
    except Exception:  # noqa: BLE001
        pass
    if str(getattr(ctx, "signal_urgency", "") or "").strip().lower() in found["high_urgencies"]:
        return HIGH_URGENCY
    return OTHER


@dataclass
class _Waiter:
    op_id: str
    rank: int
    mode: str
    since: float
    #: Seconds waited for headroom alone (frozen while the user is served).
    headroom_s: float = 0.0
    counted_at: float = 0.0
    why: str = "waiting for the kernel's answer"
    paused: bool = False


@dataclass
class _Room:
    granted: bool
    capacity: int
    why: str


class BurstGate:
    """This O+V's gate (module docstring). One per process: :func:`get`."""

    def __init__(self, *, owner_pid: int, clock: Callable[[], float] = time.monotonic) -> None:
        self.owner_pid = int(owner_pid)
        self._clock = clock
        self._lock = threading.Lock()
        self._admitted: Dict[str, int] = {}
        self._waiters: Dict[str, _Waiter] = {}
        self._cancelled: Set[str] = set()
        self._begun: Set[str] = set()                     # let in once and not ended: never new work again
        self._changed: Optional[asyncio.Event] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._tasks: List["asyncio.Task[Any]"] = []
        self._unhooks: List[Callable[[], Any]] = []
        self.kernel_gone = False

    # -- what wakes a waiter ------------------------------------------------------------------------------

    def _told(self) -> None:
        """Who works or waits changed: tell those who show it (``on_change``)."""
        for listener in list(_LISTENERS):
            try:
                listener()
            except Exception:  # noqa: BLE001
                logger.debug("[BurstGate] a listener failed", exc_info=True)

    def wake(self) -> None:
        """Something a waiter waits on may have changed. From any thread."""
        loop, changed = self._loop, self._changed
        if loop is None or changed is None:
            return
        try:
            loop.call_soon_threadsafe(changed.set)
        except RuntimeError:                              # its loop has closed
            pass

    def _ensure_hooks(self) -> None:
        """Once, on the loop the operations run on: follow the grant file and
        the owning kernel, listen to the voice and to phase changes."""
        if self._changed is not None:
            return
        self._loop = asyncio.get_running_loop()
        self._changed = asyncio.Event()
        self._tasks.append(asyncio.ensure_future(self._follow_grant()))
        self._tasks.append(asyncio.ensure_future(self._follow_kernel()))
        self._tasks.append(asyncio.ensure_future(self._follow_hold()))
        try:
            from backend.core import voice_activity
            self._unhooks.append(voice_activity.on_change(lambda _state: self.wake()))
        except Exception:  # noqa: BLE001
            logger.debug("[BurstGate] the voice is not followed", exc_info=True)
        try:
            from backend.core.ouroboros.governance.op_context import (
                register_phase_transition_observer, unregister_phase_transition_observer)
            register_phase_transition_observer(self._phase_changed)
            self._unhooks.append(lambda: unregister_phase_transition_observer(self._phase_changed))
            from backend.core.ouroboros.governance.op_context import (
                register_hold_observer, unregister_hold_observer)
            register_hold_observer(self._held)
            self._unhooks.append(lambda: unregister_hold_observer(self._held))
        except Exception:  # noqa: BLE001
            logger.debug("[BurstGate] phases are not followed", exc_info=True)

    async def _follow_grant(self) -> None:
        from backend.core import file_watch, ov_work_state
        try:
            async for _ in file_watch.follow([ov_work_state.grant_path()]):
                self.wake()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.debug("[BurstGate] the grant is no longer followed", exc_info=True)

    async def _follow_hold(self) -> None:
        """Wake the waiters when the memory verdict begins or ends its hold on new work (or runs out)."""
        from backend.core import sovereign_state
        try:
            s, held = sovereign_state.settings(), ""
            boot = await asyncio.to_thread(sovereign_state.boot_session)
            async for reading in sovereign_state.watch(sovereign_state.path(s), boot=boot, s=s):
                before, held = held, sovereign_state.held(reading.state)
                if held != before:
                    logger.info("[BurstGate] %s", f"no new work starts: {held}" if held else "new work may start again")
                    self.wake()
        except Exception:  # noqa: BLE001
            logger.debug("[BurstGate] the memory verdict is not followed", exc_info=True)

    async def _follow_kernel(self) -> None:
        """When the kernel that owns this O+V ends, nothing is held back."""
        from backend.core import process_exit
        try:
            await process_exit.exited(self.owner_pid)
            self.kernel_gone = True
            logger.info("[BurstGate] the kernel that owned this O+V (PID %s) ended: no operation waits",
                        self.owner_pid)
            self.wake()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.debug("[BurstGate] the kernel is not followed", exc_info=True)

    def _phase_changed(self, op_id: str, phase: str) -> None:
        """An operation that leaves its heavy phases (finishes, fails, waits
        in a phase of waiting) makes room."""
        from backend.core import ov_work_state
        heavy = ov_work_state.working_phases() or frozenset()
        if str(phase).upper() not in heavy:
            self._make_room(op_id)
        if str(phase).upper() in _ended_phases():
            with self._lock:
                self._begun.discard(op_id)

    def _held(self, op_id: str, held: bool) -> None:
        """An operation held for a person (``op_context.held_for_person``)
        makes room while it waits; it asks again at its next heavy phase
        (the orchestrator's checkpoint before GENERATE)."""
        if held:
            self._make_room(op_id)

    def _make_room(self, op_id: str) -> None:
        with self._lock:
            gone = self._admitted.pop(op_id, None) is not None
        if gone:
            self.wake()
            self._told()

    def note_cancel_requested(self, op_id: str) -> None:
        with self._lock:
            self._cancelled.add(op_id)
        self.wake()

    # -- deciding --------------------------------------------------------------------------------------

    def _room(self, found: Dict[str, Any]) -> _Room:
        """Is this O+V's request granted, and for how many operations at once?"""
        from backend.core import ov_work_state
        state = ov_work_state.installed()
        grant = ov_work_state.read_grant()
        if state is None or grant is None:
            return _Room(False, 0, "waiting for the kernel's answer")
        if grant["kernel_pid"] != self.owner_pid:
            return _Room(False, 0, "the answer is not from this O+V's kernel")
        if grant["for_request_epoch"] != state.request_epoch:
            return _Room(False, 0, "waiting for the kernel's answer to this request")
        if grant["state"] != ov_work_state.GRANTED:
            said = grant["reason"] or grant["state"]
            return _Room(False, 0, f"burst {grant['state']}: {said}")
        return _Room(True, _fits(found, grant["granted_mb"]), "granted")

    def _room_for(self, waiter: _Waiter, found: Dict[str, Any]) -> _Room:
        """:meth:`_room`, and none for new work while the memory verdict holds it. Blocking."""
        with self._lock:
            new = waiter.mode == ADMIT and waiter.op_id not in self._begun
        why = _held_work() if new else ""
        return _Room(False, 0, f"no new work starts: {why}") if why else self._room(found)

    def _first(self, found: Dict[str, Any], now: float) -> Optional[str]:
        """The waiter to go next: the lowest rank after ageing, then the longest waiting."""
        def key(w: _Waiter):
            aged = w.rank - int((now - w.since) // found["aging_s"])
            return (aged, w.since)
        with self._lock:
            ready = [w for w in self._waiters.values() if not w.paused]
        return min(ready, key=key).op_id if ready else None

    def snapshot(self) -> Dict[str, Any]:
        """What the cockpit is told (``cockpit_truth``): who works, who waits and why."""
        with self._lock:
            waiting = [{"op_id": w.op_id, "rank": RANK_NAMES[w.rank], "why": w.why, "paused": w.paused,
                        "waited_s": round(self._clock() - w.since, 1)}
                       for w in sorted(self._waiters.values(), key=lambda w: w.since)]
            return {"working": len(self._admitted), "waiting": waiting}

    # -- the checkpoint ------------------------------------------------------------------------------------

    async def checkpoint(self, ctx: Any, mode: str = ADMIT) -> None:
        """Wait here until this operation may do its heavy work (module
        docstring). Returns to go on; raises :class:`BurstWaitEnded` when an
        ADMIT wait ends the operation."""
        found = policy()
        if found is None or self.kernel_gone:
            return
        from backend.core import ov_work_state
        if ov_work_state.installed() is None:
            # O+V says nothing of its work here, so the kernel is never asked:
            # waiting would only wait for the timeout.
            _say_once("unrequested", "[BurstGate] this O+V does not say when it works (ov_sibling.burst.phases): "
                                     "no operation waits for a burst it cannot ask for")
            return
        self._ensure_hooks()
        changed = self._changed
        assert changed is not None
        op_id = str(getattr(ctx, "op_id", "") or "")
        with self._lock:
            held = op_id in self._admitted
        if held and (await asyncio.to_thread(self._room, found)).granted:
            return                                            # still granted: the next heavy phase goes on
        now = self._clock()
        waiter = _Waiter(op_id, rank_of(ctx, found), mode, since=now, counted_at=now)
        with self._lock:
            self._admitted.pop(op_id, None)
            self._waiters[op_id] = waiter
        self._told()
        try:
            while True:
                outcome = await self._decide(waiter, found)
                if outcome is not None:
                    return outcome
                changed.clear()
                await set_within(changed, self._next_bound(waiter, found))    # a bound came: decided again
        finally:
            with self._lock:
                self._waiters.pop(op_id, None)
            self.wake()                                       # the next waiter may go
            self._told()

    def _limit(self, waiter: _Waiter, found: Dict[str, Any]) -> float:
        return found["user_goal_wait_timeout_s"] if waiter.rank == USER_GOAL else found["wait_timeout_s"]

    def _next_bound(self, waiter: _Waiter, found: Dict[str, Any]) -> Optional[float]:
        """Seconds until a timeout could come -- the wait's own deadline, not a poll."""
        if waiter.paused:
            return max(0.0, found["max_wall_wait_s"] - (self._clock() - waiter.since))
        left_headroom = self._limit(waiter, found) - waiter.headroom_s
        left_wall = found["max_wall_wait_s"] - (self._clock() - waiter.since)
        return max(0.0, min(left_headroom, left_wall))

    async def _decide(self, waiter: _Waiter, found: Dict[str, Any]) -> Optional[Any]:
        """``None`` to keep waiting; else the wait is over (returns or raises)."""
        now = self._clock()
        if not waiter.paused:
            waiter.headroom_s += now - waiter.counted_at
        waiter.counted_at = now
        with self._lock:
            cancelled = waiter.op_id in self._cancelled
            self._cancelled.discard(waiter.op_id)
        if cancelled or _token_cancelled():
            if waiter.mode == CONTINUE:
                return True                                   # the pipeline's own cancel handling decides
            raise BurstWaitEnded(CANCELLED_REASON, "cancelled while it waited for its memory")
        if self.kernel_gone:
            return self._admit(waiter)
        from backend.core.spend_pools import live_now
        live = live_now()
        waiter.paused = bool(live)
        if live:
            waiter.why = f"paused: the user is being served ({live})"
            if now - waiter.since >= found["max_wall_wait_s"]:      # the whole wait is bounded, paused or not
                return self._out_of_time(waiter)
            return None
        room = await asyncio.to_thread(self._room_for, waiter, found)
        waiter.why = room.why
        with self._lock:
            working = len(self._admitted)
        if room.granted and working < room.capacity and self._first(found, now) == waiter.op_id:
            return self._admit(waiter)
        if room.granted and working >= room.capacity:
            waiter.why = f"granted, and {working} operation(s) already work (room for {room.capacity})"
        elif room.granted:
            waiter.why = "granted; another operation goes first"
        if waiter.headroom_s >= self._limit(waiter, found) or now - waiter.since >= found["max_wall_wait_s"]:
            return self._out_of_time(waiter)
        return None

    def _admit(self, waiter: _Waiter) -> bool:
        with self._lock:
            self._admitted[waiter.op_id] = waiter.rank
            self._begun.add(waiter.op_id)
        return True

    def _out_of_time(self, waiter: _Waiter) -> Any:
        said = (f"waited {waiter.headroom_s:.0f} s for memory ({waiter.why})")
        if waiter.mode == CONTINUE:
            logger.warning("[BurstGate] %s: %s -- verifying without the burst (an applied change is verified)",
                           waiter.op_id, said)
            return self._admit(waiter)
        if waiter.rank == USER_GOAL:
            notice(f"⚠ your goal ({waiter.op_id[:16]}) was put off: it {said}. Ask again when memory "
                    f"allows -- nothing was changed.")
        raise BurstWaitEnded(DEFERRED_REASON, said)

    def close(self) -> None:
        for task in self._tasks:
            task.cancel()
        for unhook in self._unhooks:
            try:
                unhook()
            except Exception:  # noqa: BLE001
                pass
        self._tasks, self._unhooks = [], []


def _ended_phases() -> FrozenSet[str]:
    from backend.core.ouroboros.governance.op_context import TERMINAL_PHASES
    return frozenset(phase.name for phase in TERMINAL_PHASES)


def _held_work() -> str:
    """Why the memory verdict lets no new work start; "" when it does, or cannot be read."""
    try:
        from backend.core import sovereign_state
        return sovereign_state.held_work()
    except Exception:  # noqa: BLE001
        logger.debug("[BurstGate] the memory verdict was not read", exc_info=True)
        return ""


def _token_cancelled() -> bool:
    try:
        from backend.core.ouroboros.governance.cancel_token import current_cancel_token
        token = current_cancel_token()
        return bool(token is not None and token.is_cancelled)
    except Exception:  # noqa: BLE001
        return False


def notice(text: str, *, who: str = "BurstGate") -> None:
    """Said to every cockpit, and kept for one that is away (``cockpit_attach``'s
    ring): what a gate did to a person's work that they must not miss."""
    logger.warning("[%s] %s", who, text)
    try:
        from rich.markup import escape
        from backend.core.ouroboros.battle_test.cockpit_attach import publish_markup_global
        publish_markup_global(f"[yellow]{escape(text)}[/yellow]")
    except Exception:  # noqa: BLE001
        logger.debug("[BurstGate] the notice was not published", exc_info=True)


# -- this process's gate ------------------------------------------------------------------------------------

#: Called (no arguments, from any thread) when who works or waits changes.
_LISTENERS: List[Callable[[], None]] = []


def on_change(listener: Callable[[], None]) -> Callable[[], None]:
    """Be told when who works or waits changes; returns how to stop."""
    _LISTENERS.append(listener)

    def stop() -> None:
        try:
            _LISTENERS.remove(listener)
        except ValueError:
            pass
    return stop


def lane_capacity() -> Optional[int]:
    """How many operations the memory GRANTED lets work at once -- the gate's
    own figure, for whoever sizes the lanes (``owner_first.autonomous_lanes``).
    None when memory says nothing: no gate here, or no grant standing (an
    operation then waits at its own checkpoint, as ever). NEVER raises."""
    try:
        gate, found = _GATE, policy()
        if gate is None or found is None:
            return None
        room = gate._room(found)
        return room.capacity if room.granted else None
    except Exception:  # noqa: BLE001
        return None


def snapshot() -> Dict[str, Any]:
    """This O+V's gate as the cockpit shows it; empty when it has none."""
    gate = _GATE
    return gate.snapshot() if gate is not None else {}

_GATE: Optional[BurstGate] = None
_GATE_LOCK = threading.Lock()


def owner_pid(env: Optional[Any] = None) -> Optional[int]:
    """The kernel that owns this O+V, when JARVIS owns it (the reading its
    truth header gives: ``cockpit_truth._owner``); None when it stands alone."""
    try:
        from backend.core.ouroboros.battle_test.cockpit_truth import _owner
        from backend.core.ouroboros.ui.truth_header import JARVIS
        found = _owner(os.environ if env is None else env)
        return int(found["owner_pid"]) if found.get("managed_by") == JARVIS else None
    except Exception:  # noqa: BLE001
        return None


def get() -> Optional[BurstGate]:
    """This O+V's gate; None when no kernel owns it (it never waits)."""
    global _GATE
    with _GATE_LOCK:
        if _GATE is None:
            pid = owner_pid()
            if pid is None:
                return None
            _GATE = BurstGate(owner_pid=pid)
        return _GATE


async def checkpoint(ctx: Any, mode: str = ADMIT) -> None:
    """:meth:`BurstGate.checkpoint` for this process's gate; nothing when no kernel owns it."""
    gate = get()
    if gate is not None:
        await gate.checkpoint(ctx, mode)


def note_cancel_requested(op_id: str) -> None:
    """``/cancel`` asked for *op_id*: a wait for it ends now (from any thread)."""
    gate = _GATE
    if gate is not None:
        gate.note_cancel_requested(op_id)


def reset_for_tests() -> None:
    global _GATE
    with _GATE_LOCK:
        if _GATE is not None:
            _GATE.close()
        _GATE = None
    _said.clear()


__all__ = ["ADMIT", "BurstGate", "BurstWaitEnded", "CANCELLED_REASON", "CONTINUE", "DEFERRED_REASON",
           "HIGH_URGENCY", "OTHER", "RANK_NAMES", "USER_GOAL", "checkpoint", "get", "lane_capacity", "note_cancel_requested",
           "on_change", "owner_pid", "policy", "rank_of", "reset_for_tests", "snapshot"]

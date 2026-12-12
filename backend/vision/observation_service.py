"""
observation_service - the kernel observing JARVIS's own display while it streams, each window gated on its own.

Ferrari PR2-5b (the Senses -> O+V design of 2026-11-28, section 4 "Sight",
safeguard 1). ``ghost_observation.Observer`` is the gated reader; this is
what drives it, in the kernel -- the one process where the streams of
JARVIS's display run (``ghost_sight``). Its observations go to the
structure-only ledger (``observation_ledger``) and the observer's private
retention folder, which O+V's vision sensor reads from its own process.

Nothing is polled and nothing is started:

* It sleeps on the streams of JARVIS's display starting and stopping
  (``ghost_sight.streams_changed``). With no stream, it costs nothing and
  never makes one: it reads only while JARVIS already looks.
* For each running stream it sleeps on the stream's own commits
  (``ring_commits.watch``): a commit is a changed picture (the stream writes
  only changed frames). Commits that come while it works are one wake.
* At each wake it asks the window server which windows are on that display
  (``desktop_truth.bounded_truth``, the same truth everything else reads)
  and observes each standing window once per frame (the observer settles
  the frame, gates the window, cuts out its part and reads it). A window
  another window overlaps is refused (``window_covered``): its part of the
  frame would show pixels its own gate never saw.
* It is background work: each wake asks the memory authority first
  (``memory_budget_broker.strained`` at ``BACKGROUND``). Strained, or no
  authority running, nothing is read; it wakes again at the next commit or
  the authority's next word on pressure (its pressure observers), whichever
  is first -- a frame left still while memory was short is read once memory
  is fit, not only when the picture next changes.

Configuration: ``vision_egress.observation.service`` in the policy
(``enabled``, ``truth_timeout_s``), read at every wake -- switched off, the
followers end at their next wake. Not declared or malformed: nothing is
observed, said once.

Every failure of one observation is counted and said at debug, never ending
the service; a cancellation (the kernel stopping) ends it, and every follower.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ServiceSettings:
    enabled: bool
    truth_timeout_s: float


class _Said:
    """What has been said once (and what may be said again once it stopped
    being true): a condition is logged when it starts, not on every wake."""

    def __init__(self) -> None:
        self._now: Set[str] = set()

    def start(self, key: str, message: str, *args: Any) -> None:
        if key not in self._now:
            self._now.add(key)
            logger.info(message, *args)

    def stop(self, key: str, message: str = "", *args: Any) -> None:
        if key in self._now:
            self._now.discard(key)
            if message:
                logger.info(message, *args)


_POLICY_SAID = _Said()


def service_settings() -> Optional[ServiceSettings]:
    """``vision_egress.observation.service``, validated; None when it does
    not hold (nothing is observed, said once)."""
    try:
        from backend.core import policy_file
        declared = ((policy_file.section("vision_egress") or {}).get("observation") or {}).get("service")
        if not isinstance(declared, Mapping):
            raise ValueError("vision_egress.observation.service is not in the policy")
        enabled, timeout = declared.get("enabled"), declared.get("truth_timeout_s")
        if not isinstance(enabled, bool):
            raise ValueError("enabled is not yes or no")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
            raise ValueError("truth_timeout_s is not a positive number")
        _POLICY_SAID.stop("policy")
        return ServiceSettings(enabled, float(timeout))
    except Exception as exc:  # noqa: BLE001
        _POLICY_SAID.start("policy", "[ObservationService] %s: nothing is observed", exc)
        return None


def _overlap(a: Sequence[float], b: Sequence[float]) -> bool:
    ax, ay, aw, ah = (float(v) for v in a)
    bx, by, bw, bh = (float(v) for v in b)
    return min(ax + aw, bx + bw) > max(ax, bx) and min(ay + ah, by + bh) > max(ay, by)


def windows_on(truth: Any, display_id: int) -> List[Any]:
    """The standing windows on *display_id* that can be observed: on that
    display, shown (reachable, not minimised), with a process and a place --
    each told whether another window there overlaps it. A child window (a
    sheet) is its parent's, read with it."""
    if truth is None:
        return []
    on = [w for w in getattr(truth, "windows", ()) or ()
          if w.display_id == display_id and w.reachable and not w.minimized and w.root
          and w.pid and w.frame]
    return [(w, any(o is not w and _overlap(w.frame, o.frame) for o in on)) for w in on]


async def _strained() -> str:
    """Why background work must not run now ("" when it may): the memory
    authority's own answer; with no authority running, it does not."""
    from backend.core.memory_budget_broker import get_memory_budget_broker
    from backend.core.memory_types import BudgetPriority

    broker = get_memory_budget_broker()
    if broker is None:
        return "no memory authority is running"
    return await broker.strained(BudgetPriority.BACKGROUND)


def _bundle_of(pid: int) -> str:
    from backend.ghost_hands.running_apps import bundle_of
    try:
        return bundle_of(int(pid))
    except Exception:  # noqa: BLE001 -- unknown: the gate refuses an unknown app as its policy says
        return ""


async def _truth(timeout_s: float) -> Any:
    from backend.core.desktop_truth import bounded_truth
    return await bounded_truth(timeout_s)


class ObservationService:
    """The kernel's observation of JARVIS's display. The readers it depends
    on are parameters (tests stand them in); by default they are the real
    ones."""

    def __init__(self, *, observer: Any = None,
                 keep: Optional[Callable[[Any], Awaitable[bool]]] = None,
                 truth: Callable[[float], Awaitable[Any]] = _truth,
                 strained: Callable[[], Awaitable[str]] = _strained,
                 bundle_of: Callable[[int], str] = _bundle_of) -> None:
        if observer is None:
            from backend.vision.ghost_observation import Observer
            observer = Observer()
        if keep is None:
            from backend.vision.observation_ledger import keep as keep_observation
            keep = keep_observation
        self._observer, self._keep, self._truth = observer, keep, truth
        self._strained, self._bundle_of = strained, bundle_of
        self._followers: Dict[int, "asyncio.Task[None]"] = {}
        self._said = _Said()
        from backend.vision.ring_commits import Signal
        #: One step each time the memory authority says pressure changed.
        self._pressure = Signal()
        #: What it did: observations made, kept, refused by closed reason,
        #: wakes skipped for memory, unwritten records, failed reads.
        self.counts: Dict[str, int] = {}

    def _count(self, what: str) -> None:
        self.counts[what] = self.counts.get(what, 0) + 1

    def snapshot(self) -> Dict[str, Any]:
        """What it is doing: the displays followed and its counts."""
        return {"following": sorted(self._followers), "counts": dict(self.counts)}

    async def run(self) -> None:
        """Follow the streams of JARVIS's display until cancelled."""
        from backend.core import ghost_sight

        streams = ghost_sight.streams_changed()
        broker = self._broker()
        if broker is not None:
            broker.register_pressure_observer(self._pressure_told)
        try:
            while True:
                seen = streams.generation
                self._reconcile(ghost_sight.running())
                await streams.waiter(seen)
        finally:
            if broker is not None:
                broker.unregister_pressure_observer(self._pressure_told)
            self._pressure.close()
            followers = list(self._followers.values())
            self._followers.clear()
            for task in followers:
                task.cancel()
            if followers:
                await asyncio.gather(*followers, return_exceptions=True)

    @staticmethod
    def _broker() -> Any:
        try:
            from backend.core.memory_budget_broker import get_memory_budget_broker
            return get_memory_budget_broker()
        except Exception:  # noqa: BLE001 -- no authority: background work does not run (see _strained)
            return None

    async def _pressure_told(self, tier: Any, snapshot: Any) -> None:
        """The memory authority's pressure observer: a held follower asks again."""
        self._pressure.tell()

    def _reconcile(self, running: Sequence[int]) -> None:
        settings = service_settings()
        wanted = set(running) if settings is not None and settings.enabled else set()
        for display_id, task in list(self._followers.items()):
            if task.done():
                del self._followers[display_id]
                if not task.cancelled() and task.exception() is not None:
                    logger.warning("[ObservationService] following display %s ended: %r", display_id,
                                   task.exception())
        for display_id in set(self._followers) - wanted:
            self._followers.pop(display_id).cancel()
        for display_id in wanted - set(self._followers):
            self._followers[display_id] = asyncio.ensure_future(self._follow(display_id))

    async def _follow(self, display_id: int) -> None:
        """Observe *display_id*'s frames, one wake per commit (or burst of
        commits), until its stream ends or the service is switched off."""
        from backend.core import ghost_sight
        from backend.vision import ring_commits
        from backend.vision.shm_frame_reader import ring_name

        commits = ring_commits.watch(ring_name(display_id))
        if commits is None:
            self._said.start(f"untold:{display_id}", "[ObservationService] display %s's stream does not tell its "
                             "commits in this process: it is not observed", display_id)
            return
        seen: Optional[int] = None                       # the frame on the display now is read at once
        held: Optional[int] = None                       # the pressure step a held follower waits past
        pressure = self._pressure.watch()
        last: Dict[Any, Tuple[int, int]] = {}
        while True:
            if seen is not None:
                waits = [commits.waiter(seen)] + ([pressure.waiter(held)] if held is not None else [])
                try:
                    await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for waiter in waits:
                        if not waiter.done():
                            waiter.cancel()
            seen = commits.generation
            settings = service_settings()
            if commits.ended or settings is None or not settings.enabled or display_id not in ghost_sight.running():
                return
            told = pressure.generation                   # before asking: a word said meanwhile is not lost
            why = await self._strained()
            if why:
                held = told
                self._count("strained")
                self._said.start("strained", "[ObservationService] not observing: %s", why)
                continue
            held = None
            self._said.stop("strained", "[ObservationService] observing again")
            await self._observe_windows(display_id, settings, last)

    async def _observe_windows(self, display_id: int, settings: ServiceSettings,
                               last: Dict[Any, Tuple[int, int]]) -> None:
        from backend.core.async_offload import call_off_loop
        from backend.vision.ghost_observation import Window

        found = windows_on(await self._truth(settings.truth_timeout_s), display_id)
        for gone in set(last) - {w.id for w, _ in found}:
            del last[gone]                               # a window gone: what was seen of it is forgotten
        for window, covered in found:
            try:
                bundle = await call_off_loop(self._bundle_of, int(window.pid))
                observed = await self._observer.observe(
                    display_id, Window(pid=int(window.pid), window_id=int(window.id), bundle_id=bundle or None,
                                       frame=tuple(window.frame), covered=covered),
                    after=last.get(window.id))
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 -- one window's read failed: counted, the others go on
                self._count("failed")
                logger.debug("[ObservationService] window %s was not observed", window.id, exc_info=True)
                continue
            if observed is None:
                continue
            last[window.id] = tuple(observed.settled_signature)
            self._count("observed")
            if not observed.verdict.allowed:
                self._count(f"refused:{observed.verdict.reason.value}")
            self._count("kept" if await self._keep(observed) else "unwritten")


_SERVICE: Optional[ObservationService] = None


def get_service() -> ObservationService:
    """The process's service (made on first use)."""
    global _SERVICE
    if _SERVICE is None:
        _SERVICE = ObservationService()
    return _SERVICE


async def run() -> None:
    """The kernel's entry point: the process's service, until cancelled."""
    await get_service().run()


def reset_for_tests() -> None:
    global _SERVICE, _POLICY_SAID
    _SERVICE = None
    _POLICY_SAID = _Said()


__all__ = ["ObservationService", "ServiceSettings", "get_service", "reset_for_tests", "run", "service_settings",
           "windows_on"]

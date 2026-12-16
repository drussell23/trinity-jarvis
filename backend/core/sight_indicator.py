"""sight_indicator - one state for "JARVIS is watching" and "pictures are leaving", for every face.

WHY
---
Gap G7 of the live-sight design note: nothing in the HUD or the O+V cockpit
showed the operator that JARVIS was looking at the screen, or that pictures
were leaving the Mac. Two faces that each worked it out for themselves could
also disagree.

WHAT
----
One state per process (:class:`SightIndicatorState`), told to every face from
here and nowhere else:

* **watching** -- a sight registry holds a capture stream and sight is not
  stopped (``leases.watching``). The registries and the "stop looking" latch
  say when it may have changed, so it clears the moment the operator stops sight.
* **sending** -- a picture send is under way at an exit
  (``image_egress.sending``). Sends are counted by (caller, destination,
  provenance), so two overlapping sends never clear the badge early, and the
  badge says WHO is sending. A send stays visible at least the policy's
  ``min_sending_visible_ms``, so a 100 ms upload is still seen.
* **state_seq** -- rises with every change said, so a face never goes back to
  an older state that arrives late.
* **expires_at** -- each state stands for the policy's ``lease_ttl_ms`` and
  is renewed while watching or sending. A face shows a state past it as
  stale, and the record of a process that died is not read at all. Idle
  sends nothing more.
* **degraded** -- ``hud_unreachable`` while watching with no HUD connected
  (said once in the log); ``policy_unreadable`` when ``sight_indicator`` in
  the policy cannot be read (no dwell, no expiry then).

The faces:

* the kernel's HUD, as ``event:sight`` frames (``SightEvent`` in
  JARVISKit), replayed to a HUD that connects (:func:`cold_frames`);
* the O+V cockpit, from each live process's own state file
  (``runtime/sight/<pid>.json``, 0600, written whole), read by
  :func:`live_states`.

NEVER raises into a send or a lease.
"""
from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import logging
import os
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

logger = logging.getLogger(__name__)

EVENT = "sight"
Key = Tuple[str, str, str]                 # (caller, destination, provenance)


@dataclass(frozen=True)
class Settings:
    min_visible_ns: int
    lease_ttl_ns: int


def settings() -> Settings:
    """The policy's ``sight_indicator``; raises ``ValueError`` when it cannot be read."""
    from backend.core import policy_file

    raw = policy_file.section("sight_indicator")
    if not isinstance(raw, dict):
        raise ValueError("sight_indicator is not in the policy")
    found = {}
    for key in ("min_sending_visible_ms", "lease_ttl_ms"):
        value = raw.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
            raise ValueError(f"sight_indicator.{key} is not a number of milliseconds")
        found[key] = int(value * 1_000_000)
    if found["lease_ttl_ms"] <= 0:
        raise ValueError("sight_indicator.lease_ttl_ms must be positive")
    return Settings(found["min_sending_visible_ms"], found["lease_ttl_ms"])


@dataclass(frozen=True)
class SightIndicatorState:
    state_seq: int
    watching: bool
    sending: bool
    #: (caller, destination, provenance, sends under way): a send kept visible past its end counts 0.
    active_sends: Tuple[Tuple[str, str, str, int], ...]
    hud_connected: Optional[bool]          # None: this process serves no HUD
    degraded: str
    pid: int
    expires_at: Optional[float]            # wall time; None: no expiry could be read

    def said(self) -> Tuple[Any, ...]:
        """What a face shows: everything but its number and its expiry."""
        return self.watching, self.sending, self.active_sends, self.hud_connected, self.degraded

    def record(self) -> Dict[str, Any]:
        found = dataclasses.asdict(self)
        found["active_sends"] = [{"caller": c, "destination": d, "provenance": p, "count": n}
                                 for c, d, p, n in self.active_sends]
        return found


def _watching() -> bool:
    try:
        from backend.core import leases
        return leases.watching()
    except Exception:  # noqa: BLE001 -- cannot be told: shown as watching (the safe side)
        return True


def _hud_connected() -> Optional[bool]:
    try:
        from backend.core.event_stream import get_event_stream_if_initialized
        stream = get_event_stream_if_initialized()
        return None if stream is None else stream.sse_consumers > 0
    except Exception:  # noqa: BLE001
        return None


class Indicator:
    """This process's state (module docstring). *clock* and *wall* are for tests."""

    def __init__(self, clock: Callable[[], int] = time.monotonic_ns, wall: Callable[[], float] = time.time) -> None:
        self._clock, self._wall = clock, wall
        self._lock = threading.Lock()
        self._counts: "Counter[Key]" = Counter()
        self._since: Dict[Key, int] = {}
        self._dwell: Dict[Key, int] = {}
        self._seq = 0
        self._last: Optional[Tuple[Any, ...]] = None
        self._sinks: List[Callable[[SightIndicatorState], None]] = []
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._timer: Optional[asyncio.TimerHandle] = None
        self._warned = False

    def watch(self, sink: Callable[[SightIndicatorState], None]) -> Callable[[], None]:
        """Tell *sink* every state said from now on; returns its removal."""
        self._sinks.append(sink)
        return lambda: self._sinks.remove(sink) if sink in self._sinks else None

    @contextlib.contextmanager
    def sending(self, caller: str, destination: str, provenance: str) -> Iterator[None]:
        """Counted as sending for the duration of the ``with``, released whatever ends it."""
        key = (caller, destination, provenance)
        self._acquire(key)
        try:
            yield
        finally:
            self._release(key)

    def _acquire(self, key: Key) -> None:
        with self._lock:
            if self._counts[key] == 0:
                self._since[key] = self._clock()
            self._counts[key] += 1
        self.changed()

    def _release(self, key: Key) -> None:
        rules = self._settings()
        visible_ns = rules.min_visible_ns if rules is not None else 0
        with self._lock:
            self._counts[key] -= 1
            if self._counts[key] <= 0:
                del self._counts[key]
                until = self._since.pop(key, 0) + visible_ns
                if until > self._clock():
                    self._dwell[key] = until
        self.changed()

    @staticmethod
    def _settings() -> Optional[Settings]:
        try:
            return settings()
        except Exception:  # noqa: BLE001 -- said as degraded
            return None

    def _active(self, now_ns: int) -> Tuple[Tuple[str, str, str, int], ...]:
        """Sends under way and sends kept visible a while longer; the lock held."""
        for key in [k for k, until in self._dwell.items() if until <= now_ns or self._counts.get(k)]:
            del self._dwell[key]
        keys = set(self._counts) | set(self._dwell)
        return tuple(sorted((*key, self._counts.get(key, 0)) for key in keys))

    def _state(self, rules: Optional[Settings]) -> SightIndicatorState:
        with self._lock:
            active = self._active(self._clock())
        watching, hud = _watching(), _hud_connected()
        degraded = "policy_unreadable" if rules is None else (
            "hud_unreachable" if watching and hud is False else "")
        expires = self._wall() + rules.lease_ttl_ns / 1e9 if rules is not None else None
        return SightIndicatorState(0, watching, bool(active), active, hud, degraded, os.getpid(), expires)

    def snapshot(self) -> SightIndicatorState:
        """The state now, numbered as the last one said."""
        return dataclasses.replace(self._state(self._settings()), state_seq=self._seq)

    def changed(self) -> None:
        """Something the state is made of may have changed: from any thread. NEVER raises."""
        loop = self._loop
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is not None and loop is None:
            self._loop = loop = running
        if loop is not None and running is not loop and not loop.is_closed():
            loop.call_soon_threadsafe(self._publish, False)
        else:
            self._publish(False)

    def _publish(self, renew: bool) -> None:
        """Say the state when it differs from the last said (or, *renew*, to renew it)."""
        rules = self._settings()
        state = self._state(rules)
        with self._lock:
            if state.said() == self._last and not renew:
                return
            self._seq += 1
            self._last = state.said()
            state = dataclasses.replace(state, state_seq=self._seq)
        self._tell(state)
        self._schedule(state, rules)

    def _tell(self, state: SightIndicatorState) -> None:
        if state.degraded == "hud_unreachable" and not self._warned:
            logger.warning("[SightIndicator] JARVIS is watching the screen and no HUD is connected to show it")
        self._warned = state.degraded == "hud_unreachable"
        for sink in list(self._sinks):
            try:
                sink(state)
            except Exception:  # noqa: BLE001 -- one face failing never keeps the state from the others
                logger.debug("[SightIndicator] a face was not told", exc_info=True)

    def _next_ns(self, state: SightIndicatorState, rules: Optional[Settings]) -> Optional[int]:
        """When to say the state again: a dwell ending, or the renewal while not idle."""
        waits = []
        with self._lock:
            now = self._clock()
            waits.extend(until - now for until in self._dwell.values())
        if rules is not None and (state.watching or state.sending):
            waits.append(rules.lease_ttl_ns // 2)
        return max(0, min(waits)) if waits else None

    def _schedule(self, state: SightIndicatorState, rules: Optional[Settings]) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        wait = self._next_ns(state, rules)
        loop = self._loop
        if wait is not None and loop is not None and not loop.is_closed():
            try:
                self._timer = loop.call_later(wait / 1e9, self._publish, True)
            except RuntimeError:                     # called off the loop's thread
                loop.call_soon_threadsafe(self._schedule, state, rules)


# -- the faces ----------------------------------------------------------------------------------------------

def states_dir() -> Optional[Path]:
    """Where each process's state is kept (``runtime/sight``), or None."""
    with contextlib.suppress(Exception):
        from backend.core import state_dirs
        return state_dirs.get().runtime_dir / "sight"
    return None


_writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sight-indicator")


def _write(record: Dict[str, Any]) -> None:
    """This process's state file, whole and private (in order: one writer). NEVER raises."""
    where = states_dir()
    if where is None:
        return
    try:
        from backend.core import state_dirs
        from backend.core.kernel_runtime_identity import write_private_json
        state_dirs.private_dir(where)
        write_private_json(where / f"{record['pid']}.json", record)
    except Exception:  # noqa: BLE001
        logger.debug("[SightIndicator] the state file was not written", exc_info=True)


def _to_file(state: SightIndicatorState) -> None:
    _writer.submit(_write, state.record())


def live_states(where: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Every live process's state (a dead process's file is not one). NEVER raises."""
    from backend.core.power_leases import live_states as live
    return live(where if where is not None else states_dir())


def stale(record: Dict[str, Any], now: Optional[float] = None) -> bool:
    """Whether *record* outlived its expiry: its process stopped renewing it."""
    expires = record.get("expires_at")
    return isinstance(expires, (int, float)) and (time.time() if now is None else now) > expires


def payload(state: SightIndicatorState) -> Dict[str, Any]:
    """The HUD's ``event:sight`` payload (``SightEvent`` in JARVISKit)."""
    return {"type": EVENT, "command_id": EVENT, **state.record()}


def _to_hud(state: SightIndicatorState) -> None:
    loop = _INDICATOR._loop
    if loop is not None and not loop.is_closed():
        loop.call_soon_threadsafe(lambda: loop.create_task(_broadcast(state)))


async def _broadcast(state: SightIndicatorState) -> None:
    try:
        from backend.api.governance_sse_bridge import _SSE_CHANNEL
        from backend.core.event_stream import get_event_stream_if_initialized
        stream = get_event_stream_if_initialized()
        if stream is not None:
            await stream.broadcast_event(_SSE_CHANNEL, payload(state))
    except Exception:  # noqa: BLE001
        logger.debug("[SightIndicator] the HUD was not told", exc_info=True)


def cold_frames() -> List[str]:
    """The current state for a HUD that has just connected. NEVER raises."""
    try:
        from backend.api.sse_contract import render_jarviskit_frame
        return [render_jarviskit_frame(None, EVENT, payload(_INDICATOR.snapshot()))]
    except Exception:  # noqa: BLE001
        logger.debug("[SightIndicator] cold frame unavailable", exc_info=True)
        return []


_INDICATOR = Indicator()
_INDICATOR.watch(_to_file)
_listening = threading.Event()
_serving_hud = threading.Event()


def _listen() -> None:
    """Hear the sight registries and the "stop looking" latch (once)."""
    if _listening.is_set():
        return
    _listening.set()
    try:
        from backend.core import leases
        leases.on_sight_change(_INDICATOR.changed)
    except Exception:  # noqa: BLE001
        logger.debug("[SightIndicator] the sight registries cannot be heard", exc_info=True)


def start(*, hud: bool) -> None:
    """Begin telling the faces, on a running loop (the kernel with *hud*). Idempotent."""
    _listen()
    if hud and not _serving_hud.is_set():
        _serving_hud.set()
        _INDICATOR.watch(_to_hud)
    _INDICATOR.changed()


def sending(caller: str, destination: str, provenance: str) -> "contextlib.AbstractContextManager[None]":
    """This process's indicator counts a send for the ``with`` (``image_egress``)."""
    _listen()
    return _INDICATOR.sending(caller, destination, provenance)


def get() -> Indicator:
    return _INDICATOR


__all__ = ["EVENT", "Indicator", "Settings", "SightIndicatorState", "cold_frames", "get", "live_states", "payload",
           "sending", "settings", "stale", "start", "states_dir"]

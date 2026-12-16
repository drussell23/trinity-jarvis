"""power_leases - the one place that decides whether JARVIS keeps the Mac awake.

Nothing else in JARVIS asks macOS to stay awake. Whoever needs it -- the
microphone listening, a reply under way, an enrollment, a task on the
screen, an O+V operation -- takes a LEASE here, and this registry holds or
lets go of macOS's own power assertions from all the leases together and
the power the Mac runs on (:mod:`backend.core.power_source`).

What decides (``power_management`` in the policy file, :func:`decide`):

* **Mains power:** an IDLE lease (the microphone listening) keeps the
  *system* from idle sleep while JARVIS runs -- until nothing has been done
  for ``on_ac.max_idle_awake_s``. The display still dims and sleeps.
* **Battery:** an idle lease counts for nothing. Only TASK leases count:
  each lives at most its holder's ``ttl_s`` (a hung task's lease expires,
  and that is reported as a BodySense finding), and is let go the moment
  the task ends.
* **Safety:** at or below ``on_battery.min_battery_pct`` on battery, with
  Low Power Mode on, or at a thermal state in ``thermal.yield_at_states``,
  no lease counts: the Mac sleeps as macOS decides, and background work is
  told to yield.
* **The display** is kept awake only for a lease that asks for it, from a
  holder the policy allows, for at most ``leases.max_display_lease_ttl_s``.

The assertion is ``PreventUserIdleSystemSleep``: it never stops a sleep the
user asks for, and never a closed lid. It belongs to this process: when
JARVIS exits or dies, macOS drops it.

What is told:

* Each change (held, let go, yielded, a lease expired) is a line in a
  private ledger (0600, StateDirs data) and goes to every watcher (the HUD,
  the terminal, the O+V cockpit), as a :class:`PowerState`.
* Spoken only on an exception (policy ``speech``): unplugged while a task
  holds a lease, or a safety yield -- each at most once per
  ``speech.transition_cooldown_s``.
* A lease taken during a voice turn is a stage of that turn
  (``power_lease.<holder>`` in :mod:`backend.core.turn_trace`): one that
  expires ends in a timeout, which BodySense reports as a failed stage.
  A lease taken outside a turn has no turn to be a stage of; its expiry is
  a WARNING and a ledger line.
* Each process with a registry (the kernel, O+V) keeps its current state in
  a private file (``runtime/power/<role>.json``), so the O+V cockpit can
  show it and each process's answer counts the others: an assertion keeps
  the whole Mac awake, whichever process holds it.
* :meth:`Registry.answer` is the factual answer to "are you keeping my Mac
  awake?", from the live state.

Async: everything runs on the event loop that called :meth:`Registry.start`,
except the system calls, which run off it. NEVER raises out of a lease.
"""
from __future__ import annotations

try:
    from backend.core import state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs  # type: ignore[no-redef]

import asyncio
import contextlib
import itertools
import json
import logging
import os
import sys
import time
import weakref
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Dict, List, Optional, Tuple

from backend.core import power_source as ps

logger = logging.getLogger(__name__)

IDLE, TASK = "idle", "task"
SYSTEM_ASSERTION = "PreventUserIdleSystemSleep"
DISPLAY_ASSERTION = "PreventUserIdleDisplaySleep"
_NAME = "JARVIS"


# -- the policy ------------------------------------------------------------------------------------------------------

class PolicyError(ValueError):
    pass


def _num(found: Dict[str, Any], key: str, *, low: float = 0.0) -> float:
    value = found[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < low:
        raise PolicyError(f"{key} must be a number >= {low}, not {value!r}")
    return float(value)


def _flag(found: Dict[str, Any], key: str) -> bool:
    value = found[key]
    if not isinstance(value, bool):
        raise PolicyError(f"{key} must be true or false, not {value!r}")
    return value


def checked(raw: Any) -> Dict[str, Any]:
    """``power_management`` checked whole, or :class:`PolicyError` naming what does not hold."""
    try:
        ac, bat, th, ls, sp = (raw[k] for k in ("on_ac", "on_battery", "thermal", "leases", "speech"))
        holders = {}
        for name, spec in dict(ls["holders"]).items():
            kind = spec.get("kind")
            if kind not in (IDLE, TASK):
                raise PolicyError(f"holder {name}: kind is idle or task, not {kind!r}")
            holders[str(name)] = {
                "kind": kind,
                "ttl_s": _num(spec, "ttl_s", low=0.01) if kind == TASK else None,
                "display": bool(spec.get("display", False)),
                "said": str(spec.get("said") or name),
            }
        states = list(th["yield_at_states"])
        unknown = [s for s in states if s not in ps.THERMAL_STATES]
        if unknown:
            raise PolicyError(f"thermal.yield_at_states: {unknown} are not thermal states {ps.THERMAL_STATES}")
        return {
            "enabled": _flag(raw, "enabled"),
            "on_ac": {"idle_system_awake": _flag(ac, "idle_system_awake"),
                      "idle_display_awake": _flag(ac, "idle_display_awake"),
                      "max_idle_awake_s": _num(ac, "max_idle_awake_s", low=0.01)},
            "on_battery": {"idle_system_awake": _flag(bat, "idle_system_awake"),
                           "allow_active_task_leases": _flag(bat, "allow_active_task_leases"),
                           "min_battery_pct": _num(bat, "min_battery_pct"),
                           "yield_on_low_power_mode": _flag(bat, "yield_on_low_power_mode")},
            "thermal": {"yield_at_states": tuple(states)},
            "leases": {"default_task_ttl_s": _num(ls, "default_task_ttl_s", low=0.01),
                       "max_display_lease_ttl_s": _num(ls, "max_display_lease_ttl_s", low=0.01),
                       "holders": holders},
            "speech": {"speak_on_unplug_with_active_task": _flag(sp, "speak_on_unplug_with_active_task"),
                       "speak_on_safety_yield": _flag(sp, "speak_on_safety_yield"),
                       "transition_cooldown_s": _num(sp, "transition_cooldown_s")},
            "ledger_max_bytes": int(_num(raw["ledger"], "max_bytes", low=1024.0)),
            "stop_wait_s": _num(raw["native"], "stop_wait_s", low=0.1),
        }
    except PolicyError:
        raise
    except (KeyError, TypeError, AttributeError, ValueError) as exc:
        raise PolicyError(f"{type(exc).__name__}: {exc}") from None


def policy() -> Optional[Dict[str, Any]]:
    """``power_management`` from the policy file, checked; None (said) when
    it is absent or does not hold -- and then JARVIS keeps nothing awake."""
    try:
        from backend.core import policy_file
        return checked(policy_file.section("power_management"))
    except Exception as exc:  # noqa: BLE001
        logger.warning("[PowerLeases] power_management in the policy does not hold (%s): "
                       "JARVIS keeps nothing awake", exc)
        return None


# -- leases and the decision -------------------------------------------------------------------------------------------

_IDS = itertools.count(1)


@dataclass
class Lease:
    holder: str
    scope: str
    kind: str
    said: str
    display: bool
    ttl_s: Optional[float]
    started: float
    expires: Optional[float]
    id: int = field(default_factory=lambda: next(_IDS))
    ended: str = ""                                  # "" while held; released | expired | stopped
    stage: Any = field(default=None, repr=False, compare=False)   # its turn-trace stage, when taken in a turn

    def describe(self) -> str:
        return self.said + (f" ({self.scope})" if self.scope else "")


@dataclass(frozen=True)
class Decision:
    system: bool
    display: bool
    why: str                                         # what keeps it awake, or why nothing does
    yielded: str                                     # "" or the safety reason
    holders: Tuple[str, ...]                         # leases that count, described
    spared: str = ""                                 # the kind of that reason (SPARE_KINDS), or ""


#: Why the Mac must be spared, as a kind a policy can answer for (``ov_sibling.power``).
HOT, LOW_POWER_MODE, LOW_BATTERY = "hot", "low_power_mode", "low_battery"
SPARE_KINDS = (HOT, LOW_POWER_MODE, LOW_BATTERY)


def constraint(found: Dict[str, Any], reading: ps.PowerReading) -> Tuple[str, str]:
    """``(kind, reason)`` the Mac must be spared for now (:data:`SPARE_KINDS`),
    the most pressing first; ``("", "")`` when nothing spares it."""
    if reading.thermal in found["thermal"]["yield_at_states"]:
        return HOT, f"the Mac is running hot (thermal state {reading.thermal})"
    bat = found["on_battery"]
    if bat["yield_on_low_power_mode"] and reading.low_power_mode:
        return LOW_POWER_MODE, "Low Power Mode is on"
    if (reading.source in (ps.BATTERY, ps.UPS) and reading.battery_pct is not None
            and reading.battery_pct <= bat["min_battery_pct"]):
        return LOW_BATTERY, f"the battery is at {reading.battery_pct}%"
    return "", ""


def safety(found: Dict[str, Any], reading: ps.PowerReading) -> str:
    """The reason no lease may count now, or ""."""
    return constraint(found, reading)[1]


def _on_mains(reading: ps.PowerReading) -> bool:
    return reading.source == ps.AC


def decide(found: Dict[str, Any], reading: ps.PowerReading, leases: List[Lease], *, now: float,
           idle_until: float) -> Decision:
    """What the leases and the power ask of macOS now (module docstring). Pure."""
    spared, yielded = constraint(found, reading)
    mains = _on_mains(reading)
    counted: List[Lease] = []
    for lease in leases:
        if yielded or lease.ended or (lease.expires is not None and lease.expires <= now):
            continue
        if lease.kind == IDLE:
            allowed = found["on_ac"]["idle_system_awake"] if mains else found["on_battery"]["idle_system_awake"]
            if allowed and now < idle_until:
                counted.append(lease)
        elif mains or found["on_battery"]["allow_active_task_leases"]:
            counted.append(lease)
    display = any(l.display for l in counted) or (
        mains and found["on_ac"]["idle_display_awake"] and any(l.kind == IDLE for l in counted))
    holders = tuple(l.describe() for l in counted)
    if counted:
        why = " and ".join(dict.fromkeys(holders))
    elif yielded:
        why = f"{yielded}, so the Mac sleeps as macOS decides"
    elif leases and any(l.kind == IDLE and not l.ended for l in leases) and mains and now >= idle_until:
        why = "nothing has been asked of JARVIS for a while, so the Mac may sleep when idle"
    elif not mains and leases:
        why = "on battery the Mac may sleep when idle; only a task in progress keeps it awake"
    else:
        why = "nothing needs the Mac awake"
    return Decision(bool(counted), display, why, yielded, holders, spared)


# -- macOS's assertions --------------------------------------------------------------------------------------------------

def under_tests(env: Optional[Dict[str, str]] = None) -> bool:
    """Is this a test run or CI? Then no real assertion is ever made."""
    found = os.environ if env is None else env
    return bool(found.get("PYTEST_CURRENT_TEST") or str(found.get("CI", "")).strip().lower() in ("1", "true", "yes"))


class Assertions:
    """macOS's idle-sleep assertions, made and dropped. Blocking: the
    registry calls :meth:`apply` off its loop. With *real* False nothing is
    asked of macOS and what would have been is recorded (``asked``)."""

    def __init__(self, *, real: bool) -> None:
        self.real = bool(real) and sys.platform == "darwin"
        self._ids: Dict[str, Tuple[int, str]] = {}
        self.asked: List[Tuple[str, bool, str]] = []

    def held(self) -> Dict[str, str]:
        return {kind: held[1] for kind, held in self._ids.items()}

    def apply(self, kind: str, on: bool, details: str) -> str:
        """Hold the *kind* assertion with *details* (a new one first, then the
        old one dropped: never a gap), or drop it. "" or what failed."""
        current = self._ids.get(kind)
        if on and current is not None and current[1] == details:
            return ""
        if not on and current is None:
            return ""
        self.asked.append((kind, on, details))
        failed = ""
        if on:
            made, failed = self._create(kind, details)
            if made is None:
                return failed
            self._ids[kind] = (made, details)
        else:
            self._ids.pop(kind, None)
        if current is not None:
            failed = self._release(current[0]) or failed
        return failed

    def release_all(self) -> str:
        failed = ""
        for kind in list(self._ids):
            failed = self.apply(kind, False, "") or failed
        return failed

    def _create(self, kind: str, details: str) -> Tuple[Optional[int], str]:
        if not self.real:
            return next(_IDS), ""
        import ctypes
        libs = ps._libs()
        if libs is None:
            return None, "IOKit is unavailable"
        made = ctypes.c_uint32(0)
        refs = [ps.cf_string(text) for text in (kind, _NAME, details)]
        try:
            code = libs[0].IOPMAssertionCreateWithDescription(refs[0], refs[1], refs[2], None, None, 0.0, None,
                                                              ctypes.byref(made))
        finally:
            for ref in refs:
                ps.cf_release(ref)
        return (made.value, "") if code == 0 else (None, f"IOPMAssertionCreateWithDescription returned {code:#x}")

    def _release(self, made: int) -> str:
        if not self.real:
            return ""
        libs = ps._libs()
        code = libs[0].IOPMAssertionRelease(made) if libs is not None else -1
        return "" if code == 0 else f"IOPMAssertionRelease returned {code}"


# -- what is told ----------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class PowerState:
    """What the HUD, the terminal and the cockpit show, and what is answered."""

    enabled: bool
    reading: ps.PowerReading
    system_awake: bool
    display_awake: bool
    why: str
    yielded: str
    holders: Tuple[str, ...]
    since_wall: float                    # when it last changed (time.time())
    failed: str = ""                     # what macOS refused, if anything
    spared: str = ""                     # the kind of ``yielded`` (SPARE_KINDS), or ""

    def badge(self) -> str:
        """One short line: "AC · Awake (the microphone is listening)"."""
        source = {ps.AC: "AC", ps.BATTERY: "Battery", ps.UPS: "UPS"}.get(self.reading.source, "Power ?")
        if self.reading.battery_pct is not None and self.reading.source != ps.AC:
            source += f" {self.reading.battery_pct}%"
        if not self.enabled:
            return f"{source} · keeping awake is off"
        if self.yielded:
            return f"{source} · Yielded: {self.yielded}"
        if self.system_awake:
            return f"{source} · Awake ({self.holders[0] if len(self.holders) == 1 else f'{len(self.holders)} tasks'})"
        return f"{source} · Sleep allowed"

    def record(self) -> Dict[str, Any]:
        return {"enabled": self.enabled, "source": self.reading.source, "battery_pct": self.reading.battery_pct,
                "charging": self.reading.charging, "low_power_mode": self.reading.low_power_mode,
                "thermal": self.reading.thermal, "system_awake": self.system_awake,
                "display_awake": self.display_awake, "why": self.why, "yielded": self.yielded,
                "holders": list(self.holders), "since": self.since_wall, "failed": self.failed,
                "badge": self.badge()}


def ledger_path() -> Path:
    return state_dirs.get().data_dir / "power" / "awake_ledger.jsonl"


def append_ledger(path: Path, entry: Dict[str, Any], *, max_bytes: int) -> None:
    """One line, private (0600 in a 0700 folder); past *max_bytes* the older
    half is dropped, atomically. Blocking: called off the loop. NEVER raises."""
    try:
        state_dirs.private_dir(path.parent)
        state_dirs.private_file(path)
        with open(path, "a", encoding="utf-8") as out:
            out.write(json.dumps(entry, sort_keys=True) + "\n")
        if path.stat().st_size > max_bytes:
            lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
            kept = lines[len(lines) // 2:]
            spare = path.with_name(path.name + ".tmp")
            fd = os.open(str(spare), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                out.writelines(kept)
            os.replace(spare, path)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[PowerLeases] the ledger could not be written (%s: %s)", type(exc).__name__, exc)


# -- the registry ----------------------------------------------------------------------------------------------------------

Say = Callable[[str], Any]


class Registry:
    """See the module docstring. One per process (:func:`get`)."""

    def __init__(self, *, policy_reader: Callable[[], Optional[Dict[str, Any]]] = policy,
                 assertions: Optional[Assertions] = None,
                 read_power: Callable[[], ps.PowerReading] = ps.read_native,
                 events: Optional[Callable[..., Any]] = None,
                 clock: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time,
                 ledger: Optional[Path] = None, say: Optional[Say] = None, trace: Any = None,
                 role: str = "kernel", states: Optional[Path] = None) -> None:
        self._policy_reader = policy_reader
        self._policy: Optional[Dict[str, Any]] = None
        self.assertions = assertions if assertions is not None else Assertions(real=not under_tests())
        self._read_power = read_power
        self._events_factory = events if events is not None else ps.Events
        self._events: Any = None
        self._clock, self._wall = clock, wall
        self._ledger = ledger
        self._say = say
        self._trace = trace
        self.role = str(role)
        self._states = states
        self._leases: Dict[int, Lease] = {}
        self._on_release: List[Callable[[Lease], Any]] = []
        self._reading = ps.PowerReading()
        self._last_activity = clock()
        self._applied: Tuple[bool, bool, str] = (False, False, "")
        self._state: Optional[PowerState] = None
        self._watchers: List[Callable[[PowerState], Any]] = []
        self._spoken: Dict[str, float] = {}
        # The loop this registry runs on, held weakly and read only through
        # _live_loop(): a loop that closed (or was collected) without stop()
        # unbinds the registry instead of having work scheduled onto it.
        self._loop_ref: Optional["weakref.ReferenceType[asyncio.AbstractEventLoop]"] = None
        self._lock: Optional[asyncio.Lock] = None
        self._timer: Optional[asyncio.TimerHandle] = None
        self._pending: Optional[asyncio.Task] = None
        self._started = False

    # -- life ------------------------------------------------------------------------------------------------

    async def start(self) -> PowerState:
        """Read the policy and the power, begin listening for changes, and
        decide once. Idempotent; after the loop it ran on closed without
        stop(), it starts afresh on this one."""
        if self._live_loop() is None and self._events is not None:
            await asyncio.to_thread(self._events.stop)          # the dead binding's listener
            self._events = None
        if not self._started:
            self._loop_ref = weakref.ref(asyncio.get_running_loop())
            self._lock = asyncio.Lock()
            self._policy = self._policy_reader()
            self._reading = await asyncio.to_thread(self._read_power)
            self._started = True
            if self._policy is not None and self._policy["enabled"]:
                self._events = self._events_factory(self._from_thread, read=self._read_power,
                                                    stop_wait_s=self._policy["stop_wait_s"])
                started = await asyncio.to_thread(self._events.start)
                if not started:
                    logger.warning("[PowerLeases] power changes are not seen as they happen: "
                                   "each lease reads the power when it is taken")
        return await self.reconcile("start")

    async def stop(self) -> None:
        """Let go of everything macOS was asked for, and stop listening. A
        stopped registry is an unstarted one: it forgets the loop it ran on,
        so a lease taken afterwards (on another loop, or after that loop has
        closed) is harmless instead of scheduling onto a dead loop."""
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        for lease in self._leases.values():
            lease.ended = lease.ended or "stopped"
        self._leases.clear()
        if self._events is not None:
            await asyncio.to_thread(self._events.stop)
            self._events = None
        failed = await asyncio.to_thread(self.assertions.release_all)
        self._applied = (False, False, "")
        if failed:
            logger.warning("[PowerLeases] letting go at stop: %s", failed)
        self._unbind()

    def _live_loop(self) -> Optional[asyncio.AbstractEventLoop]:
        """The loop this registry runs on while it is open. One that closed or
        was collected without :meth:`stop` unbinds the registry (unstarted, no
        lock, timer or pending task of that loop), so nothing is ever
        scheduled onto a dead loop and the next start() binds afresh."""
        loop = self._loop_ref() if self._loop_ref is not None else None
        if loop is not None and not loop.is_closed():
            return loop
        if self._loop_ref is not None:
            self._unbind()
        return None

    def _unbind(self) -> None:
        self._loop_ref, self._lock, self._timer, self._pending = None, None, None, None
        self._started = False

    @property
    def started(self) -> bool:
        return self._started and self._live_loop() is not None

    def speak_with(self, say: Optional[Say]) -> None:
        """What speaks this registry's exceptions (the kernel's one speech function)."""
        self._say = say

    def watch(self, callback: Callable[[PowerState], Any]) -> None:
        """*callback* gets every :class:`PowerState` change (and the current one now, when there is one)."""
        self._watchers.append(callback)
        if self._state is not None:
            self._tell_one(callback, self._state)

    def unwatch(self, callback: Callable[[PowerState], Any]) -> None:
        """*callback* is told nothing more (one not watching: nothing happens)."""
        if callback in self._watchers:
            self._watchers.remove(callback)

    # -- leases --------------------------------------------------------------------------------------------

    def acquire(self, holder: str, scope: str = "", *, ttl_s: Optional[float] = None,
                display: bool = False) -> Lease:
        """A lease for *holder* (named in ``leases.holders``; another name is a
        task with ``default_task_ttl_s``). A task's life is the shorter of
        *ttl_s* and its holder's; a display lease is refused unless the holder
        may have one, and lives at most ``max_display_lease_ttl_s``."""
        found = self._policy or {"leases": {"holders": {}, "default_task_ttl_s": 1.0, "max_display_lease_ttl_s": 1.0}}
        spec = found["leases"]["holders"].get(holder)
        if spec is None:
            logger.info("[PowerLeases] %s is not a holder in the policy: a task lease of %.0f s",
                        holder, found["leases"]["default_task_ttl_s"])
            spec = {"kind": TASK, "ttl_s": found["leases"]["default_task_ttl_s"], "display": False, "said": holder}
        now = self._clock()
        life = spec["ttl_s"]
        if ttl_s is not None and life is not None:
            life = min(float(ttl_s), life)
        wants_display = bool(display) and spec["display"]
        if display and not spec["display"]:
            logger.warning("[PowerLeases] %s may not keep the display awake (leases.holders.%s.display)",
                           holder, holder)
        if wants_display:
            cap = found["leases"]["max_display_lease_ttl_s"]
            life = min(life, cap) if life is not None else cap
        lease = Lease(holder=holder, scope=str(scope or ""), kind=spec["kind"], said=spec["said"],
                      display=wants_display, ttl_s=life, started=now,
                      expires=None if life is None else now + life)
        lease.stage = self._stage_start(lease)
        self._leases[lease.id] = lease
        self._last_activity = now
        self._soon("acquired " + lease.describe())
        return lease

    def renew(self, lease: Lease) -> bool:
        """A task still running: its life starts again (never past its TTL from now)."""
        if lease.ended or lease.id not in self._leases:
            return False
        now = self._clock()
        if lease.ttl_s is not None:
            lease.expires = now + lease.ttl_s
        self._last_activity = now
        self._soon("renewed " + lease.describe())
        return True

    def release(self, lease: Lease) -> None:
        if lease.ended or self._leases.pop(lease.id, None) is None:
            return
        lease.ended = "released"
        self._stage_finish(lease, None)
        self._last_activity = self._clock()
        self._soon("released " + lease.describe())
        self._tell_released(lease)

    def on_release(self, callback: Callable[[Lease], Any]) -> None:
        """*callback(lease)* each time a lease is released by its holder (not
        when one expires): the work it covered has just ended."""
        self._on_release.append(callback)

    def _tell_released(self, lease: Lease) -> None:
        for callback in tuple(self._on_release):
            try:
                callback(lease)
            except Exception as exc:  # noqa: BLE001 -- a listener never breaks a release
                logger.debug("[PowerLeases] a release listener failed: %r", exc)

    def task_held(self) -> bool:
        """Whether a task lease is held now (a reply, the hands, an O+V operation)."""
        return any(lease.kind == TASK and not lease.ended for lease in tuple(self._leases.values()))

    def touch(self) -> None:
        """Something was done with JARVIS: the idle window on mains starts again."""
        self._last_activity = self._clock()
        self._soon("activity")

    @contextlib.asynccontextmanager
    async def hold(self, holder: str, scope: str = "", *, ttl_s: Optional[float] = None,
                   display: bool = False) -> AsyncIterator[Lease]:
        """``async with registry.hold("ghost_hands", "send the email"):`` -- the
        Mac is kept awake (as policy allows) before the body runs, and let go
        the moment it ends, however it ends."""
        lease = self.acquire(holder, scope, ttl_s=ttl_s, display=display)
        try:
            with contextlib.suppress(Exception):
                await self.settled()
            yield lease
        finally:
            self.release(lease)

    async def settled(self) -> Optional[PowerState]:
        """After everything asked so far has reached macOS."""
        pending = self._pending
        if pending is not None:
            await asyncio.shield(pending)
        return self._state

    # -- deciding ------------------------------------------------------------------------------------------

    def _soon(self, cause: str) -> None:
        loop = self._live_loop()
        if loop is None:
            return
        self._pending = loop.create_task(self.reconcile(cause), name="power-leases-reconcile")

    def _from_thread(self, reading: ps.PowerReading) -> None:
        loop = self._loop_ref() if self._loop_ref is not None else None    # another thread: read only
        if loop is not None and not loop.is_closed():
            with contextlib.suppress(RuntimeError):                       # it closed just now
                loop.call_soon_threadsafe(self._on_reading, reading)

    def _on_reading(self, reading: ps.PowerReading) -> None:
        before, self._reading = self._reading, reading
        if before.source == ps.AC and reading.source in (ps.BATTERY, ps.UPS) and self._policy is not None:
            tasks = [l for l in self._leases.values() if l.kind == TASK and not l.ended]
            if tasks and self._policy["speech"]["speak_on_unplug_with_active_task"]:
                self._speak("unplugged", "On battery now; I'll let the Mac sleep once this finishes.")
        self._soon(f"power: {reading.said()}")

    def _idle_until(self) -> float:
        found = self._policy
        return self._last_activity + (found["on_ac"]["max_idle_awake_s"] if found else 0.0)

    async def reconcile(self, cause: str) -> PowerState:
        """Decide, hold or let go, and tell -- one at a time."""
        assert self._lock is not None, "start() first"
        async with self._lock:
            now = self._clock()
            self._expire(now)
            found = self._policy
            if found is None or not found["enabled"]:
                decision = Decision(False, False, "keeping the Mac awake is switched off", "", ())
            else:
                decision = decide(found, self._reading, list(self._leases.values()), now=now,
                                  idle_until=self._idle_until())
            details = f"JARVIS: {decision.why}"
            wanted = (decision.system, decision.display, details if decision.system else "")
            failed = ""
            if wanted != self._applied:
                failed = await asyncio.to_thread(self._apply, decision, details)
                held = self.assertions.held()                # what macOS holds, not what was asked:
                self._applied = (SYSTEM_ASSERTION in held,   # a refusal is asked again at the next change
                                 DISPLAY_ASSERTION in held, held.get(SYSTEM_ASSERTION, ""))
            before = self._state
            state = PowerState(enabled=bool(found and found["enabled"]), reading=self._reading,
                               system_awake=decision.system, display_awake=decision.display, why=decision.why,
                               yielded=decision.yielded, holders=decision.holders,
                               since_wall=self._wall() if before is None or self._changed(before, decision)
                               else before.since_wall, failed=failed, spared=decision.spared)
            self._state = state
            if before is None or self._changed(before, decision) or failed or before.reading.key() != state.reading.key():
                entry = self._tell(state, cause, before)
                if entry is not None:                        # written in order, one change at a time
                    await asyncio.to_thread(self._record, entry, state)
            self._arm(now)
            return state

    @staticmethod
    def _changed(before: PowerState, decision: Decision) -> bool:
        return (before.system_awake, before.display_awake, before.yielded, before.holders) != (
            decision.system, decision.display, decision.yielded, decision.holders)

    def _apply(self, decision: Decision, details: str) -> str:
        failed = self.assertions.apply(SYSTEM_ASSERTION, decision.system, details)
        failed = self.assertions.apply(DISPLAY_ASSERTION, decision.display, details) or failed
        if failed:
            logger.warning("[PowerLeases] macOS refused: %s", failed)
        return failed

    def _expire(self, now: float) -> None:
        for lease in [l for l in self._leases.values() if l.expires is not None and l.expires <= now]:
            self._leases.pop(lease.id, None)
            lease.ended = "expired"
            held = now - lease.started
            logger.warning("[PowerLeases] the lease for %s expired after %.0f s without being let go: "
                           "it no longer keeps the Mac awake", lease.describe(), held)
            self._stage_finish(lease, TimeoutError(f"{lease.holder} held the Mac awake {held:.0f} s, "
                                                   f"its TTL is {lease.ttl_s:.0f} s"))

    def _arm(self, now: float) -> None:
        """One timer, at the next moment something lapses by itself (a task's
        TTL, the idle window on mains). Nothing is polled."""
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        moments = [l.expires for l in self._leases.values() if l.expires is not None]
        if any(l.kind == IDLE for l in self._leases.values()) and self._idle_until() > now:
            moments.append(self._idle_until())
        loop = self._live_loop()
        if moments and loop is not None:
            self._timer = loop.call_later(max(0.0, min(moments) - now), self._soon, "a lease lapsed")

    # -- telling ------------------------------------------------------------------------------------------

    def _tell(self, state: PowerState, cause: str,
              before: Optional[PowerState]) -> Optional[Tuple[Path, Dict[str, Any], int]]:
        """Say the change to the log, the watchers and (an exception only) aloud;
        the ledger line to write, or None."""
        logger.info("[PowerLeases] %s (%s)", state.badge(), cause)
        found = self._policy
        line = None
        if found is not None:
            path = self._ledger
            if path is None:
                with contextlib.suppress(Exception):
                    path = ledger_path()
            if path is not None:
                line = (path, {"at": self._wall(), "cause": cause, **state.record()}, found["ledger_max_bytes"])
            if state.yielded and (before is None or not before.yielded or before.yielded != state.yielded):
                if found["speech"]["speak_on_safety_yield"] and (before is not None and before.system_awake):
                    self._speak("yield", f"{state.yielded[0].upper()}{state.yielded[1:]}, "
                                         "so I've stopped keeping the Mac awake.")
        for callback in list(self._watchers):
            self._tell_one(callback, state)
        return line

    def _tell_one(self, callback: Callable[[PowerState], Any], state: PowerState) -> None:
        try:
            out = callback(state)
            loop = self._live_loop()
            if asyncio.iscoroutine(out):
                if loop is not None:
                    loop.create_task(out)
                else:
                    out.close()                                       # never awaited: no warning, no leak
        except Exception:  # noqa: BLE001
            logger.debug("[PowerLeases] a watcher failed", exc_info=True)

    def _speak(self, kind: str, text: str) -> None:
        found = self._policy
        if self._say is None or found is None:
            return
        now = self._clock()
        last = self._spoken.get(kind)
        if last is not None and now - last < found["speech"]["transition_cooldown_s"]:
            return
        self._spoken[kind] = now
        try:
            out = self._say(text)
            loop = self._live_loop()
            if asyncio.iscoroutine(out):
                if loop is not None:
                    loop.create_task(out)
                else:
                    out.close()                                       # never awaited: no warning, no leak
        except Exception:  # noqa: BLE001
            logger.debug("[PowerLeases] could not say it", exc_info=True)

    def states_dir(self) -> Optional[Path]:
        return self._states if self._states is not None else states_dir()

    def _record(self, entry: Tuple[Path, Dict[str, Any], int], state: PowerState) -> None:
        """The ledger line and this process's current-state file. Blocking."""
        append_ledger(entry[0], entry[1], max_bytes=entry[2])
        where = self.states_dir()
        if where is None:
            return
        try:
            from backend.core.kernel_runtime_identity import write_private_json
            state_dirs.private_dir(where)
            write_private_json(where / f"{self.role}.json", {"role": self.role, "pid": os.getpid(), **state.record()})
        except Exception as exc:  # noqa: BLE001
            logger.warning("[PowerLeases] the state file could not be written (%s: %s)", type(exc).__name__, exc)

    def others(self) -> List[Dict[str, Any]]:
        """The current state of every OTHER live process with a registry."""
        return [r for r in live_states(self.states_dir()) if r.get("role") != self.role and r.get("pid") != os.getpid()]

    def _tracer(self) -> Any:
        if self._trace is None:
            from backend.core import turn_trace
            self._trace = turn_trace
        return self._trace

    def _stage_start(self, lease: Lease) -> Any:
        """The lease as a stage of the current voice turn (None outside one)."""
        try:
            return self._tracer().start(f"power_lease.{lease.holder}", scope=lease.scope or None,
                                        ttl_s=lease.ttl_s)
        except Exception:  # noqa: BLE001
            return None

    def _stage_finish(self, lease: Lease, error: Optional[BaseException]) -> None:
        stage, lease.stage = lease.stage, None
        if stage is None:
            return
        try:
            self._tracer().finish(stage, error)
        except Exception:  # noqa: BLE001
            logger.debug("[PowerLeases] the stage was not finished", exc_info=True)

    # -- asking -----------------------------------------------------------------------------------------------

    def state(self) -> Optional[PowerState]:
        return self._state

    def answer(self) -> str:
        """The factual answer to "are you keeping my Mac awake?", from the live
        state of this process and every other one with a registry."""
        mine = self._own_answer()
        awake = [o for o in self.others() if o.get("system_awake")]
        if not awake:
            return mine
        because = " and ".join(h for o in awake for h in (o.get("holders") or [o.get("why") or o.get("role")]))
        if mine.startswith("Yes"):
            return f"{mine} {because[0].upper()}{because[1:]} as well."
        return (f"Yes: not for me, but {because}, and that keeps the Mac from sleeping while idle. "
                f"For my part: {mine}")

    def _own_answer(self) -> str:
        state = self._state
        if state is None:
            return "No. JARVIS's power control has not started, so I'm not keeping the Mac awake."
        when = time.strftime("%H:%M", time.localtime(state.since_wall))
        power = state.reading.said()
        if not state.enabled:
            return f"No. Keeping the Mac awake is switched off in my policy. The Mac is {power}."
        if state.yielded:
            return f"No. {state.yielded[0].upper()}{state.yielded[1:]}, so I stopped keeping the Mac awake at {when}."
        if state.system_awake:
            display = ("the display is kept on too, for a task on the screen" if state.display_awake
                       else "the display can still sleep")
            return (f"Yes, since {when}: the Mac is {power}, and I'm keeping it from sleeping while idle because "
                    f"{' and '.join(state.holders)}; {display}. Closing the lid or choosing Sleep still sleeps it.")
        return f"No. The Mac is {power}, and {state.why}."


def states_dir() -> Optional[Path]:
    """Where each process's current state is kept (``runtime/power``), or None."""
    with contextlib.suppress(Exception):
        return state_dirs.get().runtime_dir / "power"
    return None


def live_states(where: Optional[Path] = None) -> List[Dict[str, Any]]:
    """The current state of every LIVE process with a registry, by role --
    for whoever shows it from another process (the O+V cockpit). A file
    whose process is gone, or that cannot be read, is not one. NEVER raises."""
    where = where if where is not None else states_dir()
    found: List[Dict[str, Any]] = []
    try:
        paths = sorted(where.glob("*.json")) if where is not None and where.is_dir() else []
    except OSError:
        return found
    for path in paths:
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            pid = int(record.get("pid") or 0)
            if pid <= 0:
                continue
            os.kill(pid, 0)
        except PermissionError:
            continue                                         # a process that is not ours
        except (OSError, ValueError, TypeError, AttributeError):
            continue                                         # gone, or unreadable
        found.append(record)
    return found


_REGISTRY: List[Registry] = []


def get(*, role: str = "kernel") -> Registry:
    """The process's registry (made on first use, with *role* naming its state
    file; :meth:`Registry.start` begins it)."""
    if not _REGISTRY:
        _REGISTRY.append(Registry(role=role))
    return _REGISTRY[0]


def reset_for_tests() -> None:
    _REGISTRY.clear()


__all__ = ["Assertions", "DISPLAY_ASSERTION", "Decision", "IDLE", "Lease", "PolicyError", "PowerState", "Registry",
           "SYSTEM_ASSERTION", "TASK", "append_ledger", "checked", "decide", "get", "ledger_path", "policy",
           "live_states", "reset_for_tests", "safety", "states_dir", "under_tests"]

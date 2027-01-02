"""
ov_sibling - O+V brought up beside a running JARVIS, and made to yield to it (Senses -> O+V, step 5).

O+V is what improves JARVIS from what JARVIS lives through; until now it ran
only when the operator started ``ov`` by hand, so a live session had no O+V
to read its senses. The kernel brings it up as a third sibling -- but O+V is
not an HTTP server probed at a port (``trinity_siblings``): it already has
its own way to be started and found, and that is reused, not rebuilt
(``ouroboros.cli.thin_client``: the zero-trust socket probe, the single-
flight lock, the derived session cost ceiling, the daemon's own argv).

WHAT THE KERNEL ADDS
--------------------
* **Adoption.** An O+V that is already live or booting (the operator's own
  ``ov`` cockpit, a launchd agent) is adopted: nothing is started, and it is
  never signalled -- it is not the kernel's.
* **Admission.** One the kernel starts is admitted by THE memory authority
  (``memory_budget_broker``, background priority): no authority, or a refused
  grant, and it is not started (said). It is asked again when the authority
  reports pressure easing -- its own signal, never a timer.
* **Ownership.** Started through the spawn seam as the kernel's own and
  tethered (``tethered_run``): it ends when the kernel ends, is reaped at the
  kernel's exit and swept at the next boot if the kernel died first.
* **Yielding.** When the authority reports pressure at or past the policy's
  ``yield_at`` tier, the O+V the kernel started is stopped (its process
  tree, gracefully) and its grant released, so the conversation never pays
  for it; it comes back when pressure is below ``resume_below``. (Inside
  itself O+V already narrows its own fan-out under pressure,
  ``MemoryPressureGate``, and its model lanes are preempted by a live turn.)
* **Landings held.** The kernel's O+V runs with promotion to local ``main``
  OFF: the kernel runs from that checkout, and a landing there would change
  the code of a running kernel. Verified work stays on its accumulation
  branch until the held-landings step applies it at a restart.

* **Its posture is the policy's** (``ov_sibling.autonomy``), never the
  kernel's ambient environment: whether it finds and applies its own work,
  whether it stops when idle, where its code graph lives and when it is
  loaded, whether leftovers are quarantined. Each is its own key, resolved
  and set by the one function every posture goes through
  (``core.autonomy_posture``: the soak profile is a preset of the same
  keys, and is explicitly NOT what the sibling runs -- it takes the keys it
  needs, not the bundle). Before this, it inherited whatever the kernel's
  shell happened to hold: nothing, so it sat dormant.
* **It does not yo-yo.** A stop for pressure eases the pressure, which would
  bring it straight back, which raises the pressure again. So after a yield
  it stays down for a cooldown (``ov_sibling.resume``) that grows with each
  yield inside ``calm_after_s`` and is forgotten after a calm stretch; when
  the cooldown ends it comes back only if the authority's last word is
  still below ``resume_below``.
* **Its footprint is measured, not assumed.** What it holds is its whole
  process tree (the daemon, its code graph, its test runs): measured when
  the authority speaks and when it starts serving, told to the authority
  when it outgrows its grant (``amend_lease_bytes``), and its peak is kept
  (``StateDirs``) so the next start asks for what it really takes
  (``ov_sibling.footprint.headroom`` above the last run's peak) and
  ``memory_mb`` is only the estimate for a first run.

There is no channel from the kernel to O+V: it reads the senses' ledgers.
The kernel imports only the thin client, which is import-isolated by its
own test spine (standard library and the IPC client; no governance module).

Python 3.9+, ``from __future__ import annotations``. Nothing here raises
into the boot (a cancellation is a ``BaseException``: no handler here holds
it), and the boot never waits for O+V to be ready.
"""
from __future__ import annotations

try:
    from backend.core import state_dirs as _sd
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs as _sd  # type: ignore[no-redef]

import asyncio
import json
import logging
import os
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set

from backend.core.ov_extra_grant import ExtraGrant, give_back

logger = logging.getLogger("JARVIS.OvSibling")

ADOPTED, STARTING, NOT_STARTED, YIELDED = "adopted", "starting", "not_started", "yielded"
#: The memory authority refused it: it waits for the authority's word that admission changed.
DEFERRED = "deferred"
#: How it may run while the Mac must be spared (``ov_sibling.power``): fully, sensing only
#: (the Sentinel dormant: it runs what a person files and finds no work of its own), or not at all.
FULL, OBSERVE, STOP = "full", "observe", "stop"
POWER_MODES = (FULL, OBSERVE, STOP)

#: O+V's own switch for fast-forwarding local ``main`` (``main_promoter``).
PROMOTION_ENV = "JARVIS_ACCUMULATION_PROMOTION_ENABLED"
#: What the organism is told of its owner (``battle_test.cockpit_truth.OWNER_ENV``
#: reads it; named here too because this module must not import the engine).
OWNER_ENV, OWNER = "JARVIS_OV_OWNER", "jarvis"

_MB = 1024 * 1024


def restart_request_path() -> Path:
    """Where ``ov restart`` asks the kernel that owns O+V to restart it
    (:func:`request_restart`): the kernel's own O+V is restarted by the
    kernel, never killed from outside and replaced by one that outlives it."""
    return _sd.get().data_dir / "ov_sibling" / "restart.json"


def request_restart(*, path: Optional[Path] = None) -> bool:
    """Ask the kernel that owns O+V to restart it (a private record of when).
    Blocking. True when asked. NEVER raises."""
    try:
        from backend.core.kernel_runtime_identity import write_private_json
        write_private_json(path if path is not None else restart_request_path(), {"at": time.time()})
        return True
    except Exception:  # noqa: BLE001
        logger.debug("[OvSibling] restart not requested", exc_info=True)
        return False


def requested_at(path: Optional[Path] = None) -> float:
    """When a restart was last requested, or 0.0 (never; unreadable). Blocking."""
    try:
        at = json.loads(Path(path if path is not None else restart_request_path()).read_text()).get("at")
        return float(at) if isinstance(at, (int, float)) and not isinstance(at, bool) else 0.0
    except Exception:  # noqa: BLE001
        return 0.0


def footprint_path() -> Path:
    return _sd.get().data_dir / "ov_sibling" / "footprint.json"


def tree_rss(pid: int) -> Optional[int]:
    """Resident bytes of *pid* and everything it started (its whole tree),
    or None when the root is gone or cannot be read. Blocking. NEVER raises."""
    try:
        import psutil
        root = psutil.Process(int(pid))
        total = root.memory_info().rss
        for child in root.children(recursive=True):
            try:
                total += child.memory_info().rss
            except Exception:  # noqa: BLE001 -- a child that ended between the listing and the reading
                continue
        return int(total)
    except Exception:  # noqa: BLE001
        return None


def _size(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _footprint(path: Optional[Any] = None) -> Dict[str, Any]:
    try:
        found = json.loads(Path(path if path is not None else footprint_path()).read_text())
        return found if isinstance(found, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def last_peak(path: Optional[Any] = None) -> Optional[int]:
    """The most a run has held, or None (never run, unreadable, not a size). Blocking."""
    peak = _footprint(path).get("peak_bytes")
    return peak if _size(peak) else None


#: Where measurements are kept, by what O+V was doing when it was measured (``core.ov_work_state``).
_IDLE_KEY, _WORKING_KEY = "samples", "working_samples"


def samples(path: Optional[Any] = None, *, working: bool = False) -> List[int]:
    """What its whole tree was measured to hold -- while idle, or while an
    operation worked -- oldest first (sizes only). Blocking."""
    found = _footprint(path).get(_WORKING_KEY if working else _IDLE_KEY)
    return [v for v in found if _size(v)] if isinstance(found, list) else []


def _quantile(values: List[int], q: float) -> int:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, int(round(q * (len(ordered) - 1)))))]


def wanted_bytes(found: Dict[str, Any], measured: List[int], peak: Optional[int]) -> "tuple":
    """``(bytes, basis)`` to ask the authority for: the policy's quantile of
    what it was measured to hold (``footprint.quantile``) times
    ``footprint.headroom``; with no measurement yet, a recorded peak times
    the headroom; with neither, the policy's first-run estimate
    (``memory_mb``)."""
    if measured:
        return (int(_quantile(measured, found["quantile"]) * found["headroom"]),
                f"the {found['quantile']:.0%} of {len(measured)} measurement(s) with headroom")
    if peak:
        return int(peak * found["headroom"]), "its last run's peak with headroom"
    return int(found["memory_mb"] * _MB), "the policy's first-run estimate"


def burst_bytes(found: Dict[str, Any], working: List[int], granted: int) -> "tuple":
    """``(bytes, basis)`` of the work burst: what an operation was measured
    to take (``footprint.quantile`` of the working measurements, with
    ``footprint.headroom``) beyond the *granted* start grant; with no working
    measurement yet, the policy's ``burst.seed_mb``."""
    if working:
        return (max(0, int(_quantile(working, found["quantile"]) * found["headroom"]) - int(granted)),
                f"the {found['quantile']:.0%} of {len(working)} working measurement(s) beyond the start grant")
    return int(found["burst_seed_mb"] * _MB), "the policy's first-run estimate of a burst"


def keep_peak(peak: int, path: Optional[Any] = None, *, sample: Optional[int] = None, keep: int = 0,
              working: bool = False) -> None:
    """Record this run's peak and, with *sample* and *keep* > 0, one more
    measurement -- idle, or taken while an operation *working* -- among the
    last *keep* of its kind (private, replaced atomically). Blocking. NEVER raises."""
    try:
        target = Path(path if path is not None else footprint_path())
        target.parent.mkdir(parents=True, exist_ok=True)
        top = int(peak)
        idle, busy = samples(target), samples(target, working=True)
        if keep > 0 and _size(sample):
            if working:
                busy = (busy + [int(sample)])[-keep:]
            else:
                idle = (idle + [int(sample)])[-keep:]
        handle, temporary = tempfile.mkstemp(dir=str(target.parent), prefix=target.name + ".")
        try:
            with os.fdopen(handle, "w") as out:
                json.dump({"peak_bytes": top, _IDLE_KEY: idle, _WORKING_KEY: busy, "at": time.time()}, out)
            os.chmod(temporary, 0o600)
            os.replace(temporary, target)
        except BaseException:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise
    except Exception:  # noqa: BLE001
        logger.debug("[OvSibling] footprint not kept", exc_info=True)


_WRITER: Optional[Any] = None
_WRITER_LOCK = threading.Lock()


def _lifecycle_writer() -> Any:
    """One thread that writes the lifecycle record, in the order statuses are
    set (a later status can never be overwritten by an earlier one)."""
    global _WRITER
    with _WRITER_LOCK:
        if _WRITER is None:
            from concurrent.futures import ThreadPoolExecutor
            _WRITER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ov-lifecycle")
        return _WRITER


@dataclass(frozen=True)
class Status:
    state: str            # adopted | starting | not_started | yielded
    detail: str = ""
    #: The O+V this process started (and owns stopping), else None.
    pid: Optional[int] = None


def _seconds(found: Dict[str, Any], key: str, named: str) -> float:
    """``found[key]`` as a number of seconds that is not negative (RAISES otherwise, naming it)."""
    value = found[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise ValueError(f"{named} is a number of seconds, not negative")
    return float(value)


def _stop_waits(standby: Dict[str, Any]) -> Dict[str, float]:
    """``ov_sibling.standby``: how long a stop waits (RAISES when it does not hold)."""
    out = {key: _seconds(standby, key, f"standby.{key}") for key in ("teardown_fallback_s", "ipc_slack_s")}
    if min(out.values()) <= 0:
        raise ValueError("standby.teardown_fallback_s and standby.ipc_slack_s are positive")
    return out


def policy() -> Optional[Dict[str, Any]]:
    """``ov_sibling``, validated; None when it does not hold (O+V is not started, said)."""
    try:
        from backend.core import policy_file
        from backend.core.memory_types import PressureTier
        found = policy_file.section("ov_sibling")
        out = {"start": bool(found["start"]), "memory_mb": float(found["memory_mb"]),
               "grant_ttl_s": float(found["grant_ttl_s"]), **_stop_waits(found["standby"]),
               "yield_at": PressureTier[str(found["yield_at"]).strip().upper()],
               "resume_below": PressureTier[str(found["resume_below"]).strip().upper()]}
        if out["memory_mb"] <= 0 or out["grant_ttl_s"] <= 0:
            raise ValueError("memory_mb and grant_ttl_s are positive")
        if out["resume_below"] > out["yield_at"]:
            raise ValueError("resume_below is not above yield_at")
        from backend.core import autonomy_posture
        out["autonomy"] = autonomy_posture.resolve(found["autonomy"])
        if autonomy_posture.SENTINEL not in out["autonomy"]:
            raise ValueError("autonomy.sentinel is declared (true or false): it is never inherited")
        resume = {key: float(found["resume"][key]) for key in ("cooldown_s", "backoff", "max_cooldown_s",
                                                                 "calm_after_s")}
        if resume["cooldown_s"] < 0 or resume["backoff"] < 1 or resume["max_cooldown_s"] < resume["cooldown_s"] \
                or resume["calm_after_s"] <= 0:
            raise ValueError("resume: cooldown_s >= 0, backoff >= 1, max_cooldown_s >= cooldown_s, calm_after_s > 0")
        out["resume"] = resume
        out["headroom"] = float(found["footprint"]["headroom"])
        if out["headroom"] < 1:
            raise ValueError("footprint.headroom is at least 1")
        out["quantile"] = float(found["footprint"]["quantile"])
        out["samples"] = found["footprint"]["samples"]
        if not 0 < out["quantile"] <= 1 or isinstance(out["samples"], bool) or not isinstance(out["samples"], int) \
                or out["samples"] < 1:
            raise ValueError("footprint: 0 < quantile <= 1, samples a whole number >= 1")
        retry = {key: float(found["retry"][key]) for key in ("first_s", "backoff", "max_s")}
        if retry["first_s"] < 0 or retry["backoff"] < 1 or retry["max_s"] < retry["first_s"]:
            raise ValueError("retry: first_s >= 0, backoff >= 1, max_s >= first_s")
        out["retry"] = retry
        from backend.core.power_leases import SPARE_KINDS
        power = {kind: str(found["power"][kind]).strip().lower() for kind in SPARE_KINDS}
        if any(mode not in POWER_MODES for mode in power.values()):
            raise ValueError(f"power: each of {SPARE_KINDS} is one of {POWER_MODES}")
        out["power"] = power
        out["power_change_debounce_s"] = _seconds(found, "power_change_debounce_s", "power_change_debounce_s")
        burst = found["burst"]
        if not isinstance(burst["phases"], list) or not burst["phases"]:
            raise ValueError("burst.phases is a list of phase names")
        out["burst_seed_mb"] = float(burst["seed_mb"])
        if out["burst_seed_mb"] < 0:
            raise ValueError("burst.seed_mb is not negative")
        out["burst_release_after_s"] = _seconds(burst, "release_after_s", "burst.release_after_s")
        return out
    except Exception as exc:  # noqa: BLE001
        logger.warning("[OvSibling] ov_sibling is not in the policy (%s): O+V is not started", exc)
        return None


class OvSibling:
    """The O+V beside this kernel: brought up once, yielded and resumed on the memory authority's word."""

    _tethered: bool
    _left: Dict[int, float]
    _leftover: Any
    _acting: Set[Any]
    _exit_watch: Any
    _restart_watch: Any
    history: List[Status]
    _marked: Dict[str, int]

    def __init__(self, *, spawner: Optional[Callable[..., Any]] = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._spawner = spawner
        self._clock = clock
        #: When it was stopped for pressure (the cooldown's memory).
        self._yields: List[float] = []
        #: The authority's last word, and the task that waits out a cooldown.
        self._last_tier: Any = None
        self._spared = ""                                    # why the Mac must be spared now (core.power_leases), or ""
        self._spared_kind = ""                               # its kind (power_leases.SPARE_KINDS), or ""
        #: Refusals by the memory authority since it last started, and when the last was.
        self._refusals, self._refused_at = 0, 0.0
        self._retry: Any = None                              # the task that asks again after a refusal
        #: The work burst (``core.ov_work_state``): whether O+V says it works, the grant held
        #: for it, the task that follows what O+V says, and when the O+V it is about started.
        self._working = False
        self._burst: Any = None
        self._follower: Any = None
        self._started_wall = 0.0
        self._burst_lock = asyncio.Lock()
        #: The request O+V last made (``ov_work_state.request_epoch``): every answer
        #: names it. And the timer that returns the burst once the work has been
        #: quiet ``burst.release_after_s`` (granted at once, returned unhurried).
        self._epoch = 0
        self._release: Any = None
        #: The task that waits out a cooldown; the one that waits for a power change to have held
        #: (``power_change_debounce_s``); and why nothing starts O+V any more (the kernel is
        #: shutting down), "" while it may be started: never cleared.
        self._resume, self._settle, self._closed = None, None, ""
        #: The most its tree has held this run.
        self._peak = 0
        #: The posture its last start was given (what the policy declared, as ``ov``'s arming left it).
        self._posture: Dict[str, Any] = {}
        self._lock = asyncio.Lock()
        self._proc: Any = None
        self._cockpit: Any = None                            # the task that shows its window
        self._grant: Any = None
        self._observed = False
        #: The tasks told when an O+V ends (core.process_exit) and when a
        #: restart is asked for; and when the O+V it owns started.
        self._exit_watch, self._restart_watch = None, None
        self._started_at = 0.0
        #: Whether what was started is the tether around O+V (``tethered_run``) or O+V itself; what of
        #: the last one would not end (pid -> start time) and the task that returns its grant when it has.
        #: And the words of the memory authority still being acted on (:meth:`on_pressure`).
        self._tethered, self._left, self._leftover, self._acting = False, {}, None, set()
        #: What it holds beyond its start grant and the burst, when O+V asks (``core.ov_extra_grant``).
        self._extra = ExtraGrant(self._held_bytes, self._mark_total)
        self.status = Status(NOT_STARTED, "not asked yet")
        self.history, self._marked = [], {}                  # _marked: what the memory recording was last told
        #: The last lifecycle record handed to the writer (a Future), or None.
        self.said: Optional[Any] = None

    # -- what is already there -----------------------------------------------------------------------

    @staticmethod
    def _socket() -> Path:
        from backend.core.ouroboros.battle_test.cockpit_attach import attach_socket_path
        return attach_socket_path()                          # absolute: the checkout's own

    async def _already_there(self) -> str:
        """Why nothing need be started ("" when nothing is there)."""
        from backend.core.ouroboros.cli import thin_client
        state = await thin_client.probe_socket(self._socket(), deep=True)
        if state == "live":
            return "an O+V is already live"
        holder = await asyncio.to_thread(thin_client._live_incumbent)
        if holder is not None:
            return f"an O+V is already booting (PID {holder})"
        return ""

    # -- starting --------------------------------------------------------------------------------------

    @staticmethod
    def postured(env: Dict[str, str], autonomy: Dict[str, Any]) -> Dict[str, Any]:
        """Set on *env* the posture the policy declares -- every declared
        key, whatever *env* held (``autonomy_posture.impose``). The soak
        preset is switched off outright: the sibling runs its own keys, and
        the preset's ceiling and graph topology must never reach it. Returns
        the posture as it now stands."""
        from backend.core import autonomy_posture
        from backend.core.ouroboros.cli import ov as ov_cli
        env[PROMOTION_ENV] = "false"                         # landings are held (module docstring)
        env[OWNER_ENV] = OWNER
        ov_cli.disarm_production_soak(env)
        return autonomy_posture.impose(autonomy, env)

    def _spawn(self, autonomy: Dict[str, Any]) -> Any:
        """Start the daemon as the kernel's own, tethered, promotion off, in
        the policy's posture. Blocking."""
        from backend.core import owned_process, spawn_seam, tethered_run
        from backend.core.ouroboros.cli import thin_client

        def tethered(argv: Any, **kw: Any) -> Any:
            env = dict(kw.pop("env", None) or os.environ)
            self._posture = self.postured(env, autonomy)
            with spawn_seam.owned("ov sibling"):
                return spawn_seam.spawn(tethered_run.command([str(a) for a in argv]),
                                        env=owned_process.bound_to(env), **kw)
        self._tethered = self._spawner is None
        if self._tethered:
            return thin_client.spawn_daemon(spawner=tethered)

        def given(argv: Any, **kw: Any) -> Any:
            env = dict(kw.pop("env", None) or os.environ)
            self._posture = self.postured(env, autonomy)
            return self._spawner(argv, env=env, **kw)        # type: ignore[misc]
        return thin_client.spawn_daemon(spawner=given)

    def power_mode(self, found: Dict[str, Any]) -> str:
        """How it may run now (:data:`POWER_MODES`): ``full`` unless the Mac
        must be spared, then what ``ov_sibling.power`` says for that kind; a
        reason of no known kind spares it fully (``stop``)."""
        if not self._spared:
            return FULL
        return found["power"].get(self._spared_kind, STOP)

    async def _set(self, state: str, detail: str, pid: Optional[int] = None) -> Status:
        self.status = Status(state, detail, pid)
        self.history.append(self.status)
        logger.info("[OvSibling] %s: %s", state, detail)
        # Said where a cockpit can read it (ov_work_state.kernel_lifecycle):
        # a kernel that means to run O+V, deferred or not, is waited for --
        # a cockpit used to find no O+V answering and start a second one
        # outside the memory authority (live session 2026-12-02). Written by
        # one writer thread, in the order said, and never awaited here: a
        # status is set and returned without yielding to anything else.
        try:
            from backend.core import ov_work_state
            self.said = _lifecycle_writer().submit(ov_work_state.write_lifecycle, state, detail, pid=pid)
        except Exception:  # noqa: BLE001 -- a status is never lost to its record
            logger.debug("[OvSibling] lifecycle not said", exc_info=True)
        return self.status

    async def bring_up(self) -> Status:
        """Adopt a running O+V, or start one when the policy says so and the
        memory authority admits it. Returns at once (never waits for O+V to
        be ready). NEVER raises."""
        async with self._lock:
            try:
                return await self._bring_up()
            except Exception as exc:  # noqa: BLE001 -- O+V is optional to a turn; the boot goes on
                await self._drop_grant("bring-up failed")
                return await self._set(NOT_STARTED, f"bring-up failed: {type(exc).__name__}: {exc}")

    def close(self, why: str) -> None:
        """The kernel is shutting down (*why*): from now on nothing starts
        O+V -- not a start under way, not the power or memory authority's
        next word, not a cooldown or a debounce that ends later. Not async
        and never undone: said the moment the shutdown begins, from wherever
        that is. NEVER raises."""
        self._closed = self._closed or str(why or "shutdown")
        for waiting in (self._resume, self._retry, self._settle):
            if waiting is not None and not waiting.done():
                waiting.cancel()

    def closed(self) -> str:
        """Why nothing starts O+V any more, or "": this sibling was closed,
        every sibling was (:func:`refuse_starts`), or the process's own
        shutdown token is set (``app_lifecycle``)."""
        if self._closed or _CLOSED.get("why"):
            return self._closed or _CLOSED["why"]
        try:
            from backend.core.app_lifecycle import LIFECYCLE
            return (LIFECYCLE.reason or "shutdown") if LIFECYCLE.shutdown_requested else ""
        except Exception:  # noqa: BLE001 -- no token to ask: the kernel's own word still holds
            return ""

    async def _refused(self) -> Optional[Status]:
        """The status of a start the shutdown vetoes (its grant returned), else None."""
        why = self.closed()
        if not why:
            return None
        await self._drop_grant("the kernel is shutting down")
        return await self._set(NOT_STARTED, f"not started: the kernel is shutting down ({why})")

    async def _bring_up(self) -> Status:
        found = policy()
        if found is None:
            return await self._set(NOT_STARTED, "ov_sibling is not in the policy")
        if not found["start"]:
            return await self._set(NOT_STARTED, "switched off (ov_sibling.start)")
        refused = await self._refused()
        if refused is not None:
            return refused
        if self._running():
            return self.status
        await self._ended_on_its_own()
        there = await self._already_there()
        if there:
            self._watch_adopted()
            return await self._set(ADOPTED, there)
        mode = self.power_mode(found)
        if mode == STOP:
            return await self._set(NOT_STARTED, f"not while the Mac must be spared ({self._spared}); "
                                                "started when that ends")
        return await self._admit_and_start(found, mode)

    async def _admit_and_start(self, found: Dict[str, Any], mode: str) -> Status:
        """Ask the memory authority, then start it -- unless the shutdown began meanwhile."""
        from backend.core.memory_budget_broker import BudgetDeniedError, get_memory_budget_broker
        from backend.core.memory_types import BudgetPriority, StartupPhase
        broker = get_memory_budget_broker()
        if broker is None:
            return await self._set(NOT_STARTED, "no memory authority is running: nothing admits it")
        self._observe(broker)
        measured, peak = await asyncio.to_thread(lambda: (samples(), last_peak()))
        wanted, basis = wanted_bytes(found, measured, peak)
        try:
            grant = await broker.request("ov_sibling", wanted, BudgetPriority.BACKGROUND, StartupPhase.BACKGROUND,
                                         ttl_seconds=found["grant_ttl_s"])
        except BudgetDeniedError as refused:
            self._refusals, self._refused_at = self._refusals + 1, self._clock()
            return await self._set(DEFERRED, f"the memory authority refused {wanted / _MB:.0f} MB ({basis}): "
                                             f"{refused}; asked again when it says admission changed")
        self._grant, self._refusals = grant, 0
        return await self._refused() or await self._start(found, mode, wanted, basis)

    async def _start(self, found: Dict[str, Any], mode: str, wanted: int, basis: str) -> Status:
        self._posture = {}
        autonomy = dict(found["autonomy"])
        if mode == OBSERVE:
            from backend.core import autonomy_posture
            autonomy[autonomy_posture.SENTINEL] = False      # sensing only while the Mac is spared
        proc = await asyncio.to_thread(self._spawn, autonomy)
        if proc is None:
            await self._drop_grant("ignition failed")
            return await self._set(NOT_STARTED, "ignition failed (see the O+V daemon log)")
        self._proc, self._peak = proc, 0
        if self.closed():                                    # the shutdown began while it was being spawned
            await self._stop(found)
            return await self._refused() or self.status
        await self._grant.commit(wanted)
        self._mark_held()
        self._follow(proc)
        armed = "sentinel armed" if self._posture.get("sentinel") else (
            f"sentinel dormant while the Mac is spared ({self._spared})" if mode == OBSERVE else "sentinel dormant")
        return await self._set(STARTING, f"started PID {proc.pid}, {armed}, landings held, "
                                         f"{wanted / _MB:.0f} MB granted ({basis})", proc.pid)

    def _follow(self, proc: Any) -> None:
        """The tasks that are one O+V's: its window, its work, its exit, and restart requests."""
        self._started_wall, self._working = time.time(), False
        self._cockpit = asyncio.ensure_future(self._show_cockpit(proc))
        self._follower = asyncio.ensure_future(self._follow_work(proc))
        self._started_at = time.time()
        self._exit_watch = asyncio.ensure_future(self._on_exit_of(proc))
        if self._restart_watch is None or self._restart_watch.done():
            self._restart_watch = asyncio.ensure_future(self._follow_restart_requests())

    async def measure(self) -> Optional[int]:
        """Measure what its whole tree holds now. A new peak is kept, and
        when it is more than the grant the authority is told (the lease is
        amended to it). None when it is not running. NEVER raises."""
        proc = self._proc
        if proc is None or not self._running():
            return None
        try:
            held = await asyncio.to_thread(tree_rss, proc.pid)
            if held is None:
                return None
            if held > self._peak:
                self._peak = held
            found = policy()
            await asyncio.to_thread(lambda: keep_peak(self._peak, sample=held, working=self._working,
                                                      keep=found["samples"] if found else 0))
            await self._tell_authority(held)
            return held
        except Exception:  # noqa: BLE001
            logger.debug("[OvSibling] footprint not measured", exc_info=True)
            return None

    async def _tell_authority(self, held: int) -> None:
        """Amend the start grant when O+V holds more than it was given: to
        what it holds beyond the burst and the extra, each counted on its own lease
        (2026-12-31: 4,315 MB held was 5,105 MB on the books)."""
        grant, burst = self._grant, int(getattr(self._burst, "granted_bytes", 0)) + self._extra.held
        own = held - burst
        before = int(getattr(grant, "granted_bytes", own))           # no grant: nothing to amend
        from backend.core.memory_budget_broker import get_memory_budget_broker
        broker = get_memory_budget_broker()
        if own <= before or broker is None:
            return
        await broker.amend_lease_bytes(grant.lease_id, own)
        self._mark_held()
        logger.info("[OvSibling] it holds %.0f MB, more than the %.0f MB granted: the authority is told",
                    held / _MB, (before + burst) / _MB)

    async def _burst_done(self) -> None:
        """The work ended: the burst goes back, and what of it O+V still
        holds is the start grant's from here."""
        await self._drop_burst("the work ended")
        proc = self._proc
        try:
            held = await asyncio.to_thread(tree_rss, proc.pid) if proc is not None else None
            if held:
                await self._tell_authority(held)
        except Exception:  # noqa: BLE001
            logger.debug("[OvSibling] what it holds after its work was not told", exc_info=True)

    # -- the work burst ---------------------------------------------------------------------------------

    async def _follow_work(self, proc: Any) -> None:
        """Follow what the O+V this kernel started (*proc*) says of its work
        (``core.ov_work_state``) and asks for beyond it (``core.ov_extra_grant``):
        read it, hold or return the grants, wait for a file to change -- never a timer. A record written before this
        O+V started is about another run and is not believed.

        A wake is a prompt to look, never news: the kernel's own answer is
        written beside the work state and wakes this too. Only a record that
        differs from the last one handled is acted on -- answering every wake
        answered its own answer, hundreds of times a second while O+V worked.

        Ends with *proc* (one that came after it has its own follower), or
        when the file cannot be watched (said once)."""
        from backend.core import file_watch, ov_extra_grant, ov_work_state
        handled: Optional[Dict[str, Any]] = None                 # nothing said: where a new O+V starts
        asked: Optional[Dict[str, Any]] = None
        try:
            async for _ in file_watch.follow([ov_work_state.state_path(), ov_extra_grant.ask_path()]):
                if self._proc is not proc or not self._running():
                    return
                said, ask = await asyncio.to_thread(lambda: (ov_work_state.read(), ov_extra_grant.read_ask()))
                if ask != asked:
                    asked = ask
                    await self._extra.to(ask if ask and ask["at"] >= self._started_wall else None)
                if said == handled:
                    continue
                handled = said
                current = bool(said and said["at"] >= self._started_wall)
                await self.burst_to(bool(current and said["working"]),
                                    epoch=said["request_epoch"] if current else None)
            # The follower ends only where nothing can be watched (after its first look).
            if self._running():
                logger.info("[OvSibling] its work state cannot be watched here: no work burst is held")
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.debug("[OvSibling] the work state is no longer followed", exc_info=True)

    async def burst_to(self, working: bool, *, epoch: Optional[int] = None) -> None:
        """Hold the work burst while O+V works and return it once the work has
        been quiet ``burst.release_after_s`` (a next operation a moment later
        finds it still held: no flapping). Every change is ANSWERED to O+V
        (``ov_work_state.write_grant``) for the request it names (*epoch*):
        granted, refused with the authority's reason, or none. A refused burst
        is asked again at the authority's next word (:meth:`on_admission`).
        NEVER raises."""
        async with self._burst_lock:
            try:
                if epoch is not None:
                    self._epoch = int(epoch)
                self._works(bool(working))
                found = policy()
                if not self._working:
                    after_s = found["burst_release_after_s"] if found else 0.0
                    if after_s > 0:
                        self._release_later(after_s)
                    else:
                        await self._burst_done()
                    return
                self._cancel_release()
                if self._burst is not None:
                    await self._answer("granted", self._held_mb(), "")   # still held: this request too
                    return
                if not self._running():
                    await self._answer("none", 0.0, "the kernel is not running this O+V")
                    return
                if found is None:
                    await self._answer("none", 0.0, "ov_sibling is not in the policy")
                    return
                from backend.core.memory_budget_broker import BudgetDeniedError, get_memory_budget_broker
                from backend.core.memory_types import BudgetPriority, StartupPhase
                broker = get_memory_budget_broker()
                if broker is None:
                    await self._answer("none", 0.0, "no memory authority runs here")
                    return
                measured = await asyncio.to_thread(samples, working=True)
                granted = int(getattr(self._grant, "granted_bytes", 0) or 0)
                wanted, basis = burst_bytes(found, measured, granted)
                if wanted <= 0:
                    # The start grant already holds what work was measured to
                    # take: granted, by what is held -- not left unanswered.
                    await self._answer("granted", self._held_mb(), "")
                    return
                try:
                    burst = await broker.request("ov_sibling:burst", wanted, BudgetPriority.BACKGROUND,
                                                 StartupPhase.BACKGROUND, ttl_seconds=found["grant_ttl_s"])
                except BudgetDeniedError as refused:
                    logger.info("[OvSibling] the work burst of %.0f MB was refused (%s): %s; asked again when "
                                "the authority says admission changed", wanted / _MB, basis, refused)
                    await self._answer("refused", 0.0, str(refused))
                    return
                await burst.commit(wanted)
                self._mark_held(burst)
                logger.info("[OvSibling] work burst: %.0f MB granted (%s)", wanted / _MB, basis)
                await self._answer("granted", self._held_mb(), "")
            except Exception as exc:  # noqa: BLE001
                logger.debug("[OvSibling] work burst not handled", exc_info=True)
                try:                                              # O+V is told, never left waiting
                    await self._answer("none", 0.0, f"the kernel could not handle the burst ({exc})")
                except Exception:  # noqa: BLE001
                    pass

    def _held_bytes(self) -> int:
        """What O+V holds while it works: its start grant and the burst."""
        return sum(int(getattr(g, "granted_bytes", 0) or 0) for g in (self._grant, self._burst))

    def _held_mb(self) -> float:
        return self._held_bytes() / _MB

    def _mark_total(self) -> None:
        """Say in the memory recording all that is granted now."""
        self._mark("granted", (self._held_bytes() + self._extra.held) / _MB)

    def _mark(self, kind: str, value: Any) -> None:
        """Say *kind* in the memory recording when it changed (``core.ov_standby``)."""
        if self._marked.get(kind) != int(value):
            from backend.core import ov_standby
            self._marked[kind] = int(value)
            ov_standby.mark(kind, value)

    def _mark_held(self, burst: Any = None) -> None:
        """What is granted changed; with *burst*, it is the one now held."""
        self._burst = burst if burst is not None else self._burst
        self._mark_total()
        self._extra.tell()                                   # O+V's door shares out the total

    def _works(self, working: bool) -> None:
        self._working = working
        self._mark("working", working)

    async def _answer(self, state: str, granted_mb: float, reason: str) -> None:
        """Tell O+V what became of its request (``ov_work_state.write_grant``), off the loop."""
        from backend.core import ov_work_state
        await asyncio.to_thread(ov_work_state.write_grant, state, epoch=self._epoch, granted_mb=granted_mb,
                                reason=reason)

    def _release_later(self, after_s: float) -> None:
        """Return the burst once the work has been quiet *after_s* -- unless it
        starts again first (:meth:`_cancel_release`)."""
        self._cancel_release()
        if self._burst is None:
            return
        loop = asyncio.get_running_loop()
        self._release = loop.call_later(max(0.0, after_s), lambda: asyncio.ensure_future(self._release_now()))

    def _cancel_release(self) -> None:
        if self._release is not None:
            self._release.cancel()
            self._release = None

    async def _release_now(self) -> None:
        async with self._burst_lock:
            self._release = None
            if not self._working:
                await self._burst_done()

    async def _drop_burst(self, why: str) -> None:
        self._cancel_release()
        burst, self._burst = self._burst, None
        if burst is None:
            return
        self._mark_held()
        try:
            await self._answer("none", 0.0, why)
        except Exception:  # noqa: BLE001
            logger.debug("[OvSibling] the burst's end was not said", exc_info=True)
        await give_back(burst, why)
        logger.info("[OvSibling] work burst returned: %s", why)

    async def _show_cockpit(self, proc: Any) -> None:
        """Once the O+V this kernel started is SERVING, open the window the
        operator watches it in (``core.ov_cockpit``: only when one is due).
        Said once either way; a window is never a reason to fail."""
        try:
            from backend.core import ov_cockpit
            from backend.core.ouroboros.cli import thin_client
            found = ov_cockpit.policy()
            if found is None:
                return
            if not await thin_client.await_socket(self._socket(), child_poll=proc.poll):
                logger.info("[OvSibling] cockpit: no window, the O+V did not come to serve")
                return
            await self.measure()                             # serving: its first real footprint
            count = await ov_cockpit.attached(self._socket(), timeout_s=found["open_timeout_s"])
            outcome = await ov_cockpit.open_cockpit(adopted=False, attached=count)
            (logger.info if outcome.opened or not outcome.terminal else logger.warning)(
                "[OvSibling] cockpit: %s", outcome.why)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.debug("[OvSibling] cockpit not shown", exc_info=True)

    async def _ended_on_its_own(self) -> None:
        """An O+V this kernel started that is no longer running: forgotten,
        its grant returned (memory it no longer holds is not kept from others)."""
        if self._proc is None or self._running():
            return
        self._proc = None
        self._working = False
        await self._end_what_followed()
        await self._extra.drop("ended on its own")
        await self._drop_burst("ended on its own")
        await self._drop_grant("ended on its own")
        await self._set(NOT_STARTED, "the O+V this kernel started ended on its own")

    def _running(self) -> bool:
        proc = self._proc
        try:
            return proc is not None and proc.poll() is None
        except Exception:  # noqa: BLE001
            return False

    # -- yielding ----------------------------------------------------------------------------------------

    def _observe(self, broker: Any) -> None:
        if not self._observed:
            broker.register_pressure_observer(self.on_pressure)
            broker.register_admission_observer(self.on_admission)
            self._observed = True

    def retry_wait(self, found: Dict[str, Any]) -> float:
        """Seconds still to wait after the last refusal before asking again:
        ``retry.first_s``, multiplied by ``retry.backoff`` for each refusal
        in a row, capped at ``retry.max_s`` (an authority that keeps saying no
        is not asked at every word it says)."""
        retry = found["retry"]
        if self._refusals <= 0:
            return 0.0
        spacing = min(retry["max_s"], retry["first_s"] * retry["backoff"] ** (self._refusals - 1))
        return max(0.0, self._refused_at + spacing - self._clock())

    async def on_admission(self, why: str) -> None:
        """The memory authority says what it admits by changed (*why*): a
        refused O+V asks again -- after the refusal's backoff, once. NEVER raises."""
        try:
            if self._working and self._burst is None and self._running():
                await self.burst_to(True)                    # a refused burst is asked again on this word
            if self._running():
                await self._extra.again()
            found = policy()
            if (found is None or not found["start"] or self.status.state != DEFERRED
                    or self.power_mode(found) == STOP):
                return
            if self._retry is not None and not self._retry.done():
                return
            wait = self.retry_wait(found)
            logger.info("[OvSibling] the memory authority changed (%s): asking again in %.0f s", why, wait)

            async def later() -> None:
                try:
                    if wait > 0:
                        await asyncio.sleep(wait)        # the policy's backoff after a refusal
                    if self.status.state == DEFERRED:
                        await self.bring_up()
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001
                    logger.debug("[OvSibling] asking again failed", exc_info=True)
            self._retry = asyncio.ensure_future(later())
        except Exception:  # noqa: BLE001
            logger.debug("[OvSibling] admission handling failed", exc_info=True)

    async def on_pressure(self, tier: Any, snapshot: Any = None) -> None:
        """The memory authority's word: stop the O+V this kernel started at
        the policy's ``yield_at``; bring it back below ``resume_below``.

        The authority gives an observer about two seconds and then cancels
        it. Acting on its word takes longer (O+V saves its place first), and
        a stop cancelled half way kept its grant for good and left the status
        at "starting", which nothing brings back. So the work is this
        sibling's own task: the authority may stop waiting for it. NEVER raises."""
        acting = asyncio.ensure_future(self._act_on_pressure(tier))
        self._acting.add(acting)
        acting.add_done_callback(self._acting.discard)
        await asyncio.shield(acting)

    async def _act_on_pressure(self, tier: Any) -> None:
        """:meth:`on_pressure`, to its end. NEVER raises."""
        try:
            self._last_tier = tier
            found = policy()
            if found is None:
                return
            if tier >= found["yield_at"]:
                await self._yield_to(tier, found)
                if self._last_tier < found["resume_below"]:  # it eased while O+V was ending: nobody says so again
                    await self._come_back(found)
            elif tier < found["resume_below"] and self.status.state in (YIELDED, NOT_STARTED, DEFERRED) \
                    and found["start"]:
                await self._come_back(found)
            else:
                await self.measure()                         # the authority spoke: say what it holds
        except Exception:  # noqa: BLE001
            logger.debug("[OvSibling] pressure handling failed", exc_info=True)

    async def _yield_to(self, tier: Any, found: Dict[str, Any]) -> None:
        """Stop the O+V this kernel started, for memory."""
        async with self._lock:
            await self._ended_on_its_own()
            if not self._running():
                return
            await self.measure()                             # what it held when it had to go
            await self._stop(found)
            self._yields.append(self._clock())
            wait = self._cooldown_left(found)
            await self._set(YIELDED, f"memory pressure {getattr(tier, 'name', tier)}: stopped, back "
                                     f"when it eases and not before {wait:.0f} s{self._said_left()}")

    async def on_power(self, spared: str, kind: str = "") -> None:
        """The power authority's word (``core.power_leases``): while the Mac
        must be spared (*spared* says why; *kind* is which:
        ``power_leases.SPARE_KINDS``) it runs as ``ov_sibling.power`` says for
        that kind -- ``stop``: the O+V this kernel started is stopped, exactly
        as under memory pressure; ``observe``: it runs sensing only (the
        Sentinel dormant), restarted so if it was running armed; ``full``: as
        ever. When that ends ("") it comes back by the same path (an observing
        one is restarted armed) -- if memory allows it then.

        A stop is made at once. Anything else -- a restart in another
        posture, a return -- waits until the word has held
        ``power_change_debounce_s``: a charger going in and out (Low Power
        Mode follows it) used to stop and start a 2-3 GB process each time
        (three times in four minutes, 2026-12-27). NEVER raises."""
        try:
            before = (self._spared, self._spared_kind)
            self._spared, self._spared_kind = str(spared or ""), str(kind or "")   # a kind counts only while spared
            found = policy()
            if found is None or before == (self._spared, self._spared_kind):
                return
            self._cancel_settle()
            wait = found["power_change_debounce_s"]
            if self.power_mode(found) == STOP or wait <= 0:
                await self._apply_power(found)
            elif not self.closed():
                self._settle = asyncio.ensure_future(self._apply_power_after(wait))
        except Exception:  # noqa: BLE001
            logger.debug("[OvSibling] power handling failed", exc_info=True)

    def _cancel_settle(self) -> None:
        waiting, self._settle = self._settle, None
        if waiting is not None and not waiting.done() and waiting is not asyncio.current_task():
            waiting.cancel()

    async def _apply_power_after(self, wait: float) -> None:
        """The power's word has held *wait* seconds (a newer word cancels
        this): act on what it says now, by the policy as it is now."""
        try:
            await asyncio.sleep(wait)
            found = policy()
            if found is not None and not self.closed():
                await self._apply_power(found)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.debug("[OvSibling] power handling failed", exc_info=True)

    async def _apply_power(self, found: Dict[str, Any]) -> None:
        """Make O+V run as the power's present word and the policy say."""
        mode = self.power_mode(found)
        from backend.core import autonomy_posture
        armed = bool(self._posture.get(autonomy_posture.SENTINEL))
        want_armed = mode == FULL and bool(found["autonomy"].get(autonomy_posture.SENTINEL))
        if mode != STOP and self._running() and armed != want_armed:
            async with self._lock:                       # the posture is set at start: started again
                await self.measure()
                await self._stop(found)
                await self._set(NOT_STARTED, f"restarted for the power ({self._spared or 'no longer spared'})")
            await self.bring_up()
        elif mode == STOP:
            await self._stop_for_power(found)
        elif self._last_tier is None or self._last_tier < found["resume_below"]:
            await self._come_back(found)

    async def _stop_for_power(self, found: Dict[str, Any]) -> None:
        async with self._lock:
            await self._ended_on_its_own()
            if self._running():
                await self.measure()
                await self._stop(found)
                self._yields.append(self._clock())
                await self._set(YIELDED, f"the Mac must be spared ({self._spared}): stopped, back when "
                                         f"that ends{self._said_left()}")

    async def _come_back(self, found: Dict[str, Any]) -> None:
        """Memory and power both allow it: back now, or when the cooldown ends."""
        if self.power_mode(found) == STOP or self.status.state not in (YIELDED, NOT_STARTED, DEFERRED) \
                or not found["start"]:
            return
        wait = self._cooldown_left(found)
        if wait > 0:
            self._resume_after(wait)
        else:
            await self.bring_up()

    def _cooldown_left(self, found: Dict[str, Any]) -> float:
        """Seconds it must still stay down after its last yield: the base
        cooldown, multiplied for each earlier yield inside ``calm_after_s``,
        capped. No yield in that stretch: none."""
        resume, now = found["resume"], self._clock()
        self._yields = [at for at in self._yields if now - at <= resume["calm_after_s"]]
        if not self._yields:
            return 0.0
        cooldown = min(resume["max_cooldown_s"], resume["cooldown_s"] * resume["backoff"] ** (len(self._yields) - 1))
        return max(0.0, self._yields[-1] + cooldown - now)

    def _resume_after(self, wait: float) -> None:
        """Come back when the cooldown ends -- if the authority's last word
        is still below ``resume_below`` then. One wait at a time."""
        if self._resume is not None and not self._resume.done():
            return

        async def later() -> None:
            try:
                await asyncio.sleep(wait)                    # the policy's cooldown, not a guess at readiness
                found = policy()
                if (found is not None and found["start"] and self.power_mode(found) != STOP
                        and (self._last_tier is None or self._last_tier < found["resume_below"])
                        and self.status.state in (YIELDED, NOT_STARTED, DEFERRED) and self._cooldown_left(found) <= 0):
                    await self.bring_up()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.debug("[OvSibling] resume after cooldown failed", exc_info=True)
        logger.info("[OvSibling] pressure eased; back in %.0f s (cooldown after a yield)", wait)
        self._resume = asyncio.ensure_future(later())

    # -- an O+V that ends ---------------------------------------------------------------------------------

    async def _on_exit_of(self, proc: Any) -> None:
        """The O+V this kernel started ended (``core.process_exit``: the
        system says so; nothing polls). One this kernel stopped is no news.
        Otherwise its grants are returned at once, and it comes back as a
        yield does -- after the cooldown, which grows when it keeps ending
        (``ov_sibling.resume``) -- by the bring-up, which adopts an organism
        already serving rather than starting a second. NEVER raises."""
        try:
            from backend.core import process_exit
            await process_exit.exited(proc.pid)
            if self._proc is not proc:
                return
            async with self._lock:
                if self._proc is not proc:                   # handled by whoever held the lock: one ending, once
                    return
                code = proc.poll()
                await self._ended_on_its_own()
                self._yields.append(self._clock())
            logger.info("[OvSibling] the O+V it started ended (exit %s): its grants returned", code)
            await self._come_back_when_allowed()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.debug("[OvSibling] an ending was not handled", exc_info=True)

    def _watch_adopted(self) -> None:
        """Follow the O+V it adopted: when it ends, this kernel starts its own
        (it would otherwise have none until it restarted). NEVER raises."""
        async def follow() -> None:
            try:
                from backend.core import process_exit
                from backend.core.ouroboros.cli import thin_client
                pid = await asyncio.to_thread(thin_client._live_incumbent)
                if pid is None:
                    return
                await process_exit.exited(pid)
                if self.status.state != ADOPTED:
                    return
                await self._set(NOT_STARTED, f"the O+V it adopted (PID {pid}) ended: it starts its own")
                await self._come_back_when_allowed()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.debug("[OvSibling] the adopted O+V is not followed", exc_info=True)
        if self._exit_watch is None or self._exit_watch.done():
            self._exit_watch = asyncio.ensure_future(follow())

    async def _come_back_when_allowed(self) -> None:
        """Back now, or when the cooldown ends -- only if memory and power allow it."""
        found = policy()
        if found is None:
            return
        if self._last_tier is None or self._last_tier < found["resume_below"]:
            await self._come_back(found)

    async def _follow_restart_requests(self) -> None:
        """``ov restart`` asks (:func:`request_restart`); the O+V this kernel
        owns is stopped and brought up again by this kernel -- in its own
        posture, tethered, admitted -- never replaced from outside. Woken by
        the request's file changing; a request older than the O+V it would
        restart is about another. NEVER raises."""
        from backend.core import file_watch
        try:
            async for _ in file_watch.follow([restart_request_path()]):
                at = await asyncio.to_thread(requested_at)
                if at <= self._started_at or not self._running():
                    continue
                found = policy()
                async with self._lock:
                    await self.measure()
                    await self._stop(found)
                    await self._set(NOT_STARTED, "restarted at ov restart's request")
                await self.bring_up()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.debug("[OvSibling] restart requests are no longer followed", exc_info=True)

    async def _stop(self, found: Optional[Dict[str, Any]]) -> None:
        """Ask O+V to end, wait as long as it needs, and return its grant
        once nothing of it is left (``core.ov_stop``). What would not end is
        named in :attr:`_left`, and what it holds stays granted."""
        watch, self._exit_watch = self._exit_watch, None
        if watch is not None and not watch.done():
            watch.cancel()                                   # stopped here: its ending is no news
        proc, self._proc, self._left = self._proc, None, {}
        await self._end_what_followed()
        self._works(False)
        await self._extra.drop("stopped")
        await self._drop_burst("stopped")
        if proc is not None:
            from backend.core import ov_stop
            self._left = await ov_stop.stop(proc, found, started_wall=self._started_wall, tethered=self._tethered)
        if self._left:
            await self._keep_grant_for(self._left)
        else:
            await self._drop_grant("stopped")

    async def _keep_grant_for(self, left: Dict[int, float]) -> None:
        """Something of O+V would not end (*left*): the authority keeps
        counting what it holds, and gets it back when it has ended."""
        grant, self._grant = self._grant, None
        named = ", ".join(str(pid) for pid in sorted(left))
        logger.warning("[OvSibling] still running after O+V was stopped: PID %s", named)
        if grant is None:
            return
        try:
            from backend.core.memory_budget_broker import get_memory_budget_broker
            sizes = await asyncio.gather(*(asyncio.to_thread(tree_rss, pid) for pid in left))
            held, broker = sum(size or 0 for size in sizes), get_memory_budget_broker()
            if broker is not None and 0 < held < int(grant.granted_bytes):
                await broker.amend_lease_bytes(grant.lease_id, held)
        except Exception:  # noqa: BLE001 -- the whole grant stays counted: never less than what is held
            logger.debug("[OvSibling] the grant was not reduced", exc_info=True)

        async def when_gone() -> None:
            from backend.core import process_exit
            await asyncio.gather(*(process_exit.exited(pid) for pid in left))
            await grant.release()
        self._leftover = asyncio.ensure_future(when_gone())

    def _said_left(self) -> str:
        """What a status adds when something of O+V outlived its stop."""
        return f"; still running: PID {', '.join(str(p) for p in sorted(self._left))}" if self._left else ""

    async def _end_what_followed(self) -> None:
        """The window task and the work follower are one O+V's: asked to end
        and waited for, so neither outlives it. One left behind went on to
        follow the next O+V this kernel started, beside that one's own."""
        mine = [task for task in (self._cockpit, self._follower) if task is not None and not task.done()]
        self._cockpit = self._follower = None
        for task in mine:
            task.cancel()
        await asyncio.gather(*mine, return_exceptions=True)

    async def _drop_grant(self, why: str) -> None:
        grant, self._grant = self._grant, None
        if grant is None:
            return
        self._mark_held()
        await give_back(grant, why)

    async def stop(self) -> Status:
        """End the O+V this kernel started (never an adopted one), for good:
        nothing starts it again in this process (:meth:`close`). NEVER raises."""
        self.close("stopped")                                # before the lock: a start waiting for it sees this
        async with self._lock:
            try:
                found = policy()
                # The exit watch too: an adopted O+V that ends after the kernel stopped is no news.
                for waiting in (self._resume, self._retry, self._settle, self._restart_watch, self._exit_watch):
                    if waiting is not None and not waiting.done():
                        waiting.cancel()
                self._resume = self._retry = self._settle = self._restart_watch = self._exit_watch = None
                if self._running():
                    await self.measure()
                    await self._stop(found)
                    return await self._set(NOT_STARTED, "stopped with the kernel")
                await self._ended_on_its_own()
            except Exception:  # noqa: BLE001
                logger.debug("[OvSibling] stop failed", exc_info=True)
            return self.status


_SIBLING: Optional[OvSibling] = None
_GUARD = threading.Lock()
#: ``{"why": ...}`` once the kernel said it is shutting down: every sibling, one made later too, is closed.
_CLOSED: Dict[str, str] = {}


def refuse_starts(why: str) -> None:
    """The kernel's shutdown has begun (*why*): no O+V is started in this
    process from now on (:meth:`OvSibling.close`). Callable from any thread,
    with or without a loop; the first reason is kept. NEVER raises."""
    with _GUARD:
        _CLOSED.setdefault("why", str(why or "shutdown"))
        sibling = _SIBLING
    if sibling is not None:
        sibling.close(_CLOSED["why"])


def get() -> OvSibling:
    """This kernel's O+V sibling."""
    global _SIBLING
    with _GUARD:
        if _SIBLING is None:
            _SIBLING = OvSibling()
        return _SIBLING


def reset_for_tests() -> None:
    global _SIBLING
    with _GUARD:
        _SIBLING = None
        _CLOSED.clear()


__all__ = ["ADOPTED", "DEFERRED", "FULL", "NOT_STARTED", "OBSERVE", "OvSibling", "POWER_MODES", "PROMOTION_ENV",
           "STARTING", "STOP", "Status", "YIELDED", "burst_bytes", "footprint_path", "get", "keep_peak", "last_peak",
           "policy", "refuse_starts", "request_restart", "requested_at", "reset_for_tests", "restart_request_path", "samples",
           "tree_rss", "wanted_bytes"]

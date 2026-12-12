"""
spawn_seam - the one place a child process is created.

The kernel creates children from hundreds of places: 530
``asyncio.create_subprocess_*`` call sites in 186 files, third-party code
(Playwright's driver), and :mod:`backend.core.bounded_subprocess`. Each was a
fork of a multi-gigabyte process, and the asyncio ones forked ON THE LOOP
THREAD: ``create_subprocess_exec`` awaits the child's output, but builds the
child with ``subprocess.Popen`` inside the loop's own
``_make_subprocess_transport``. 2026-11-25 22:20:45: Playwright's driver,
started at boot, held the loop 1.17 s (a 1.48 s stall) forking the kernel
while 70-85% of it was compressed or swapped. Fixing callers one by one left
529 of them -- and code JARVIS does not own can never be on a list.

So the seam is the LOOP. The kernel's event loop (:class:`KernelEventLoop`,
installed by :func:`install` through the event-loop policy, so every loop the
process creates is one) overrides ``_make_subprocess_transport``: the child is
created by :func:`spawn` on a worker thread, then ADOPTED by CPython's own
``_UnixSubprocessTransport`` (pipes, child watcher and tasks stay on the loop
thread, unchanged). Synchronous callers (``bounded_subprocess.run_bounded``)
call :func:`spawn` directly. Every child, whoever asked for it, is created,
measured and recorded in one place.

WHICH SPAWNER
-------------
How the child is made is a :class:`Spawner`, chosen by the policy file
(``spawn.prefer``) among those registered (:func:`register_spawner`): today
``thread`` (``Popen`` on the worker). Whether that frees the loop depends on a
fact only the live kernel can show -- does CPython's fork path hold the GIL
while a heavily swapped process is forked? -- so every spawn MEASURES it:
the spawn's own time, the thread it ran on, how long the loop took to answer
a probe posted just before and just after the fork (a held GIL shows as a
late answer), resident memory, and what would keep a pure ``os.posix_spawn``
from making the same child (:func:`posix_spawn_blockers`: ``cwd``,
``preexec_fn``, ``pass_fds``, ...). A spawn that kept the loop waiting past
the loop sentinel's own stall threshold is a WARNING; the rest are DEBUG. One
live session then says whether ``thread`` still stalls and whether another
spawner (native ``posix_spawn`` with ``POSIX_SPAWN_CLOEXEC_DEFAULT`` and
``addchdir_np``, or a zygote) is needed -- registered here without the seam
changing.

Note on a pure-Python ``os.posix_spawn``: CPython opens its own descriptors
non-inheritable (PEP 446), but native frameworks in this process (CoreAudio,
ScreenCaptureKit, SQLite) may not; only ``POSIX_SPAWN_CLOEXEC_DEFAULT``
guarantees a child inherits nothing but its three standard streams. So
``close_fds`` is a blocker for the pure-Python spawn, not something to wave
away.

Every child is recorded in the children's ledger
(``owned_process.ChildLedger``). One started as the kernel's own
(:func:`owned`) is reaped when the kernel exits, and swept at the next boot
if the kernel died first; any other is recorded and reported, never
signalled -- some children are detached by design.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import importlib
import logging
import os
import shlex
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterator, Mapping, Optional, Protocol, Set, Tuple

from backend.core import owned_process

# What a spawn touches is loaded with the seam, never on the first spawn: an
# import run on the spawning thread holds the GIL while it executes, and the
# loop waits on it (measured: ~0.3 s of first-use imports, 0.75 s of loop gap).
try:
    import psutil as _psutil
except ImportError:  # pragma: no cover -- psutil is a dependency of the kernel
    _psutil = None
try:
    from backend.hud import loop_sentinel as _loop_sentinel
except Exception:  # noqa: BLE001 -- no sentinel: a spawn is still told, never judged a stall
    _loop_sentinel = None
try:
    from backend.core import stall_ledger as _stall_ledger
except Exception:  # noqa: BLE001 -- no ledger: a spawn that stalls is still said, not kept
    _stall_ledger = None

#: The code that asked for the child, captured where the caller is on the
#: stack (the loop thread, for an asyncio caller: the worker that makes the
#: child has no caller on its stack). Carried to the worker by the context.
_CALLED_FROM: "contextvars.ContextVar[Optional[str]]" = contextvars.ContextVar("spawn_called_from", default=None)

logger = logging.getLogger("JARVIS.SpawnSeam")

#: The spawner used when the policy names none, or one that is not registered.
THREAD = "thread"

#: What a pure-Python ``os.posix_spawn`` cannot do, by Popen keyword. A
#: keyword absent or at its Popen default is no blocker.
_BLOCKING_KEYWORDS: Dict[str, Callable[[Any], bool]] = {
    "cwd": lambda v: v is not None,
    "preexec_fn": lambda v: v is not None,
    "pass_fds": lambda v: bool(v),
    "close_fds": lambda v: v is not False,          # Popen's default is True
    "umask": lambda v: v is not None and v != -1,
    "user": lambda v: v is not None,
    "group": lambda v: v is not None,
    "extra_groups": lambda v: v is not None,
    "startupinfo": lambda v: v is not None,
}


def posix_spawn_blockers(kwargs: Mapping[str, Any]) -> Tuple[str, ...]:
    """Why a pure-Python ``os.posix_spawn`` could not make the child these
    Popen keywords describe ("" none). ``close_fds`` counts unless it was
    explicitly False: only the native ``POSIX_SPAWN_CLOEXEC_DEFAULT`` closes
    descriptors that native code opened inheritable (module docstring)."""
    reasons = []
    for key, blocks in _BLOCKING_KEYWORDS.items():
        if key == "close_fds":
            if blocks(kwargs.get(key, True)):
                reasons.append(key)
            continue
        if key in kwargs and blocks(kwargs[key]):
            reasons.append(key)
    return tuple(reasons)


class Spawner(Protocol):
    """How a child is made. ``spawn`` runs on a worker thread and returns a
    ``subprocess.Popen`` that has not been waited on or polled: the loop's
    child watcher owns its exit. A spawner that cannot make every child also
    has ``blockers(kwargs, *, stdin, stdout, stderr) -> tuple``: why it cannot
    make this one (the seam makes it with ``thread`` and records why)."""

    name: str

    def spawn(self, args: Any, *, shell: bool, stdin: Any, stdout: Any, stderr: Any, bufsize: int,
              kwargs: Mapping[str, Any]) -> "subprocess.Popen[bytes]": ...


class ThreadSpawner:
    """``subprocess.Popen`` on the calling (worker) thread, with exactly the
    caller's arguments (the loop pins bytes, as CPython's transport does)."""

    name = THREAD

    def spawn(self, args: Any, *, shell: bool, stdin: Any, stdout: Any, stderr: Any, bufsize: int,
              kwargs: Mapping[str, Any]) -> "subprocess.Popen[Any]":
        return subprocess.Popen(args, shell=shell, stdin=stdin, stdout=stdout, stderr=stderr,
                                bufsize=bufsize, **dict(kwargs))


_SPAWNERS: Dict[str, Spawner] = {THREAD: ThreadSpawner()}


def _native() -> Dict[str, Spawner]:
    """The OS's own ``posix_spawn`` (``core.native_spawn``), where this host
    has it: registered with the seam, chosen only by the policy."""
    try:
        from backend.core import native_spawn
        made = native_spawn.spawner()
    except Exception:  # noqa: BLE001 -- the seam still has ``thread``
        return {}
    return {made.name: made} if made is not None else {}


_SPAWNERS.update(_native())
_SPAWNERS_LOCK = threading.Lock()
#: Policy problems already said (one warning per distinct problem).
_SAID: set = set()


def register_spawner(spawner: Spawner) -> None:
    """Make *spawner* choosable by name in the policy (``spawn.prefer``)."""
    with _SPAWNERS_LOCK:
        _SPAWNERS[spawner.name] = spawner


def _say_once(problem: str) -> None:
    if problem not in _SAID:
        _SAID.add(problem)
        logger.warning("[SpawnSeam] %s", problem)


@dataclass(frozen=True)
class SpawnPolicy:
    """``spawn`` in the policy file, read once per change of the file."""

    prefer: str = THREAD
    #: Sweep a dead kernel's owned children at boot (``owned_process``).
    sweep_at_boot: bool = True


def policy() -> SpawnPolicy:
    """The policy's ``spawn`` section. Unreadable, missing or invalid: the
    ``thread`` spawner and the sweep on (said once). NEVER raises."""
    try:
        from backend.core import policy_file

        raw = policy_file.section("spawn") or {}
    except Exception as exc:  # noqa: BLE001
        _say_once(f"the policy file's spawn section could not be read ({type(exc).__name__}): "
                  f"spawning with {THREAD!r}, sweeping at boot")
        return SpawnPolicy()
    prefer = str(raw.get("prefer") or THREAD).strip().lower()
    with _SPAWNERS_LOCK:
        known = prefer in _SPAWNERS
    if not known:
        _say_once(f"spawn.prefer is {prefer!r}, which is not a registered spawner "
                  f"({', '.join(sorted(_SPAWNERS))}): spawning with {THREAD!r}")
        prefer = THREAD
    sweep = raw.get("sweep_at_boot", True)
    if not isinstance(sweep, bool):
        _say_once(f"spawn.sweep_at_boot is {sweep!r}, not true or false: sweeping at boot")
        sweep = True
    return SpawnPolicy(prefer=prefer, sweep_at_boot=sweep)


def _spawner() -> Spawner:
    name = policy().prefer
    with _SPAWNERS_LOCK:
        return _SPAWNERS.get(name) or _SPAWNERS[THREAD]


def stall_bound_s() -> float:
    """How long a spawn may keep the loop waiting before it is a stall: the
    loop sentinel's own stall threshold -- the one number that already says
    what a stall is. Raises when there is no sentinel to ask."""
    if _loop_sentinel is None:
        raise RuntimeError("no loop sentinel")
    return float(_loop_sentinel.stall_threshold_s())


@dataclass
class SpawnRecord:
    """What one spawn measured (the module docstring's telemetry)."""

    spawner: str
    program: str
    thread: str
    on_loop_thread: bool
    wall_ms: float = 0.0
    #: How late the loop answered a probe posted just before / just after the
    #: fork (None: no loop was there to ask -- a synchronous caller's spawn).
    loop_answer_ms: Optional[float] = None
    rss_mb: Optional[float] = None
    pid: Optional[int] = None
    posix_spawn_blockers: Tuple[str, ...] = ()
    #: The policy's spawner, when it could not make this child (and why):
    #: ``thread`` made it instead.
    preferred: str = ""
    preferred_could_not: Tuple[str, ...] = ()
    owned: bool = False
    purpose: str = ""
    error: str = ""
    #: The code that asked for the child (``path in function``), or "".
    called_from: str = ""

    def stalled(self, bound_s: float) -> bool:
        waited = self.loop_answer_ms if self.loop_answer_ms is not None else (
            self.wall_ms if self.on_loop_thread else 0.0)
        return waited / 1000.0 > bound_s

    def _fell_back(self) -> str:
        if not self.preferred:
            return ""
        return f" preferred={self.preferred} (could not: {', '.join(self.preferred_could_not)})"

    def describe(self) -> str:
        loop = "-" if self.loop_answer_ms is None else f"{self.loop_answer_ms:.1f}"
        return (f"spawner={self.spawner} program={self.program} pid={self.pid or '-'} thread={self.thread}"
                f"{' (THE LOOP THREAD)' if self.on_loop_thread else ''} spawn_ms={self.wall_ms:.1f} "
                f"loop_answer_ms={loop} rss_mb={'-' if self.rss_mb is None else f'{self.rss_mb:.0f}'} "
                f"posix_spawn_blockers={','.join(self.posix_spawn_blockers) or 'none'} "
                f"owned={self.owned} purpose={self.purpose or '-'} from={self.called_from or '-'}"
                f"{self._fell_back()}"
                f"{' error=' + self.error if self.error else ''}")


def _program(args: Any, shell: bool) -> str:
    if isinstance(args, (str, bytes)):
        text = args.decode(errors="replace") if isinstance(args, bytes) else args
        return ("sh -c " if shell else "") + os.path.basename(text.split()[0] if text.split() else text)
    try:
        first = list(args)[0]
    except (TypeError, IndexError):
        return "?"
    first = first.decode(errors="replace") if isinstance(first, bytes) else str(first)
    return os.path.basename(first)


def _rss_mb() -> Optional[float]:
    if _psutil is None:
        return None
    try:
        return _psutil.Process().memory_info().rss / (1024 * 1024)
    except Exception:  # noqa: BLE001 -- telemetry never fails a spawn
        return None


class _LoopProbe:
    """How late the loop answers: a callback posted from the spawning thread
    is run by the loop; the delay between posting and running is the time
    the loop could not run anything. When the last answer is in, *settled*
    runs (on the loop thread) -- the spawner never waits for it. NEVER
    raises."""

    def __init__(self, loop: Optional[asyncio.AbstractEventLoop]) -> None:
        self._loop = loop
        self._lock = threading.Lock()
        self._worst: Optional[float] = None
        self._pending = 0
        self._sealed = False
        self._settled: Optional[Callable[[], None]] = None

    def post(self) -> None:
        if self._loop is None or self._loop.is_closed():
            return
        posted = time.perf_counter()

        def answered() -> None:
            with self._lock:
                late = (time.perf_counter() - posted) * 1000.0
                self._worst = late if self._worst is None else max(self._worst, late)
                self._pending -= 1
                run = self._settled if (self._sealed and self._pending == 0) else None
                if run is not None:
                    self._settled = None
            if run is not None:
                run()
        with self._lock:
            self._pending += 1
        try:
            self._loop.call_soon_threadsafe(answered)
        except RuntimeError:                       # the loop closed meanwhile: no answer will come
            with self._lock:
                self._pending -= 1

    def seal(self, settled: Callable[[], None]) -> None:
        """No more probes: run *settled* once every posted probe is answered
        -- now, when none is outstanding (no loop, or all answered)."""
        with self._lock:
            self._sealed = True
            if self._pending:
                self._settled = settled
                return
        settled()

    def worst_ms(self) -> Optional[float]:
        with self._lock:
            return self._worst


#: Set by :func:`owned`: children started in this context are the kernel's
#: own (reaped at its exit, swept after its death); the value says why.
_OWNED: "contextvars.ContextVar[Optional[str]]" = contextvars.ContextVar("jarvis_spawn_owned", default=None)


@contextlib.contextmanager
def owned(purpose: str) -> Iterator[None]:
    """Children started in this block are the kernel's own: they end when it
    ends (reaped at its exit; swept at the next boot if it died first).
    Anything else started through the seam is recorded and reported, never
    signalled -- a child may be detached by design (a watchdog's sentinel, a
    training hand-off), and only its starter knows."""
    token = _OWNED.set(purpose or "owned")
    try:
        yield
    finally:
        _OWNED.reset(token)


# ---------------------------------------------------------------------------
# Policy refusals: a child that must not be made now is refused here, once
# ---------------------------------------------------------------------------
#: A hook answers, for the argv about to be started, why it must not be (a
#: refusal) or None. It runs on every spawn, so it is in memory only: no disk,
#: no network, no process. A hook that raises refuses nothing (said once).
PolicyHook = Callable[[Tuple[str, ...]], Optional[str]]


class SpawnRefusedByPolicyError(PermissionError):
    """The child was not created: a policy hook refused it (an ``OSError``,
    as a program that cannot be run is to its callers)."""

    def __init__(self, program: str, hook: str, reason: str) -> None:
        super().__init__(f"{program}: refused by {hook}: {reason}")
        self.program, self.hook, self.reason = program, hook, reason


_HOOKS: Dict[str, PolicyHook] = {}
_HOOKS_LOCK = threading.Lock()
_hooks_loaded = False
_refusals_said: Set[Tuple[str, str]] = set()


def register_policy_hook(name: str, hook: PolicyHook) -> None:
    """Consult *hook* before every child is created (replacing one of that name)."""
    with _HOOKS_LOCK:
        _HOOKS[name] = hook


def unregister_policy_hook(name: str) -> None:
    with _HOOKS_LOCK:
        _HOOKS.pop(name, None)


def _load_policy_hooks() -> None:
    """Once per process: the hooks the policy names (``spawn.policy_hooks``,
    ``module:attribute``). One that cannot be loaded is said once and skipped."""
    global _hooks_loaded
    with _HOOKS_LOCK:
        if _hooks_loaded:
            return
        _hooks_loaded = True
    try:
        from backend.core import policy_file
        named = (policy_file.section("spawn") or {}).get("policy_hooks") or []
    except Exception as exc:  # noqa: BLE001
        _say_once(f"spawn.policy_hooks could not be read ({type(exc).__name__}): no child is refused by policy")
        return
    for spec in named if isinstance(named, list) else []:
        try:
            module, _, attr = str(spec).partition(":")
            loaded = importlib.import_module(module)
            prime = getattr(loaded, "prime", None)
            if callable(prime):
                prime()                               # its reads happen now, not in a spawn
            register_policy_hook(str(spec), getattr(loaded, attr))
        except Exception as exc:  # noqa: BLE001
            _say_once(f"spawn policy hook {spec!r} not loaded ({type(exc).__name__}: {exc})")


def _argv(args: Any, shell: bool) -> Optional[Tuple[str, ...]]:
    try:
        if isinstance(args, (str, bytes, os.PathLike)):
            text = os.fsdecode(args)
            return tuple(shlex.split(text)) if shell else (text,)
        return tuple(os.fsdecode(a) for a in args)
    except (TypeError, ValueError):
        return None                                   # not an argv a hook can read: not refused


def policy_refusal(args: Any, shell: bool = False) -> Optional[Tuple[str, str]]:
    """``(hook, reason)`` when a hook refuses this child; None to make it.
    In memory; NEVER raises."""
    _load_policy_hooks()
    with _HOOKS_LOCK:
        hooks = list(_HOOKS.items())
    argv = _argv(args, shell) if hooks else None
    if not argv:
        return None
    for name, hook in hooks:
        try:
            reason = hook(argv)
        except Exception as exc:  # noqa: BLE001 -- a broken hook never stops a spawn
            _say_once(f"spawn policy hook {name!r} failed ({type(exc).__name__}: {exc}): it refuses nothing")
            continue
        if reason:
            return name, str(reason)
    return None


def _refuse_if_policy_says(args: Any, shell: bool) -> None:
    """Raise :class:`SpawnRefusedByPolicyError` when a policy hook refuses this child."""
    refused = policy_refusal(args, shell)
    if refused is not None:
        raise _refuse(args, shell, *refused)


def _refuse(args: Any, shell: bool, hook: str, reason: str) -> SpawnRefusedByPolicyError:
    program, caller = _program(args, shell), _CALLED_FROM.get() or _caller()
    key = (hook, caller)
    with _HOOKS_LOCK:
        first = key not in _refusals_said
        _refusals_said.add(key)
    logger.log(logging.WARNING if first else logging.DEBUG,
               "[SpawnSeam] %s not started (%s): %s", program, caller, reason)
    return SpawnRefusedByPolicyError(program, hook, reason)


def spawn(args: Any, *, shell: bool = False, stdin: Any = None, stdout: Any = None, stderr: Any = None,
          bufsize: int = -1, loop: Optional[asyncio.AbstractEventLoop] = None,
          on_done: Optional[Callable[[SpawnRecord], None]] = None,
          **kwargs: Any) -> "subprocess.Popen[bytes]":
    """Create the child: by the policy's spawner, measured, recorded in the
    owned-children ledger, and told (DEBUG; WARNING past the stall bound).
    *loop*: the loop whose responsiveness to measure (the caller's, when it
    awaits this from a worker thread). Raises what the spawner raises (the
    child was not created; :class:`SpawnRefusedByPolicyError` when a policy
    hook refused it). Never waits on or polls the child."""
    _refuse_if_policy_says(args, shell)
    spawner, could_not, preferred = _spawner_for(kwargs, stdin=stdin, stdout=stdout, stderr=stderr)
    on_loop = _on_loop_thread()
    owned_by = _OWNED.get()
    rec = SpawnRecord(spawner=spawner.name, program=_program(args, shell),
                      thread=threading.current_thread().name, on_loop_thread=on_loop,
                      posix_spawn_blockers=posix_spawn_blockers(kwargs), preferred=preferred,
                      preferred_could_not=could_not, owned=owned_by is not None, purpose=owned_by or "",
                      called_from=_CALLED_FROM.get() or _caller())
    probe = _LoopProbe(loop)
    probe.post()
    t0 = time.perf_counter()
    try:
        proc = spawner.spawn(args, shell=shell, stdin=stdin, stdout=stdout, stderr=stderr, bufsize=bufsize,
                             kwargs=kwargs)
    except BaseException as exc:
        rec.wall_ms = (time.perf_counter() - t0) * 1000.0
        rec.error = f"{type(exc).__name__}: {exc}"
        _told(rec, probe, on_done)
        raise
    rec.wall_ms = (time.perf_counter() - t0) * 1000.0
    probe.post()
    rec.pid = proc.pid
    rec.rss_mb = _rss_mb()
    owned_process.child_ledger().record(proc.pid, owned=rec.owned, purpose=rec.purpose or rec.program)
    _told(rec, probe, on_done)
    return proc


def _spawner_for(kwargs: Mapping[str, Any], *, stdin: Any, stdout: Any,
                 stderr: Any) -> Tuple[Spawner, Tuple[str, ...], str]:
    """(the spawner that makes this child, why the preferred one could not, its name or "")."""
    spawner = _spawner()
    could_not = _could_not(spawner, kwargs, stdin=stdin, stdout=stdout, stderr=stderr)
    if not could_not:
        return spawner, could_not, ""
    with _SPAWNERS_LOCK:
        return _SPAWNERS[THREAD], could_not, spawner.name


def _could_not(spawner: Spawner, kwargs: Mapping[str, Any], *, stdin: Any, stdout: Any,
               stderr: Any) -> Tuple[str, ...]:
    """Why *spawner* cannot make this child ("" none; a spawner without
    ``blockers`` makes every child). A blockers check that fails is a reason
    too -- the child is still made, by ``thread``. NEVER raises."""
    check = getattr(spawner, "blockers", None)
    if check is None:
        return ()
    try:
        return tuple(check(kwargs, stdin=stdin, stdout=stdout, stderr=stderr))
    except Exception as exc:  # noqa: BLE001
        return (f"blockers_failed:{type(exc).__name__}",)


def _caller() -> str:
    """The code that asked :func:`spawn` for a child, from a synchronous
    caller's stack (``stall_ledger.called_from``), or "". NEVER raises."""
    try:
        return (_stall_ledger.called_from() if _stall_ledger is not None else None) or ""
    except Exception:  # noqa: BLE001
        return ""


def _keep(rec: SpawnRecord) -> None:
    """A spawn that kept the loop waiting past the stall bound, kept for the
    body's sense (``core.stall_ledger``, cause ``spawn``): how long the loop
    waited, the program's file name, the code that asked. Off the loop.
    NEVER raises."""
    try:
        if _stall_ledger is not None:
            waited = rec.loop_answer_ms if rec.loop_answer_ms is not None else rec.wall_ms
            _stall_ledger.keep_off_loop(lag_s=waited / 1000.0, stalled_in=rec.called_from or None,
                                        cause=_stall_ledger.SPAWN, program=rec.program)
    except Exception:  # noqa: BLE001
        logger.debug("[SpawnSeam] a spawn that stalled was not kept", exc_info=True)


def _host_waking() -> Any:
    try:
        from backend.core import host_power
        return host_power.waking()
    except Exception:  # noqa: BLE001 -- unknown: said as a stall, as before
        return None


def _told(rec: SpawnRecord, probe: _LoopProbe, on_done: Optional[Callable[[SpawnRecord], None]]) -> None:
    """Say the record once the loop has answered its probes (on the loop
    thread, when it does; at once when there was no loop to ask). The
    spawning thread never waits for the loop."""
    def finish() -> None:
        rec.loop_answer_ms = probe.worst_ms()
        try:
            bound = stall_bound_s()
        except Exception:  # noqa: BLE001
            bound = None
        wake = _host_waking() if bound is not None and rec.stalled(bound) else None
        if wake is not None:
            # The loop was slow to answer because the machine was waking
            # from sleep (core.host_power), not because of this spawn.
            logger.info("[SpawnSeam] the loop was slow to answer a spawn while the Mac was waking (%s): %s",
                        wake.said(), rec.describe())
        elif bound is not None and rec.stalled(bound):
            logger.warning("[SpawnSeam] a spawn kept the loop waiting past the stall bound (%.0f ms): %s",
                           bound * 1000.0, rec.describe())
            _keep(rec)
        else:
            logger.debug("[SpawnSeam] %s", rec.describe())
        if on_done is not None:
            try:
                on_done(rec)
            except Exception:  # noqa: BLE001
                logger.debug("[SpawnSeam] spawn observer failed", exc_info=True)
    probe.seal(finish)


def _on_loop_thread() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


# ---------------------------------------------------------------------------
# The loop: every asyncio child, whoever asks, through spawn() off the loop.
# ---------------------------------------------------------------------------

if sys.platform != "win32":
    from asyncio import unix_events as _unix_events

    class _AdoptedTransport(_unix_events._UnixSubprocessTransport):  # type: ignore[name-defined,misc]
        """CPython's own Unix subprocess transport, given a child that was
        already created (off the loop) instead of creating it in ``_start``.
        Everything else -- pipes, exit, signals -- is CPython's."""

        def __init__(self, *args: Any, adopted: "subprocess.Popen[bytes]", **kwargs: Any) -> None:
            self._adopted = adopted
            super().__init__(*args, **kwargs)

        def _start(self, args: Any, shell: Any, stdin: Any, stdout: Any, stderr: Any, bufsize: Any,
                   **kwargs: Any) -> None:
            self._proc = self._adopted

    class KernelEventLoop(_unix_events._UnixSelectorEventLoop):  # type: ignore[name-defined,misc]
        """The kernel's event loop: a child is never created on its thread."""

        async def _make_subprocess_transport(self, protocol: Any, args: Any, shell: Any, stdin: Any, stdout: Any,
                                             stderr: Any, bufsize: Any, extra: Any = None,
                                             **kwargs: Any) -> Any:
            with asyncio.get_child_watcher() as watcher:
                if not watcher.is_active():
                    raise RuntimeError("asyncio.get_child_watcher() is not activated, "
                                       "subprocess support is not installed.")
                waiter = self.create_future()
                # Who asked, while they are still on this (the loop's) stack.
                asked = _CALLED_FROM.set(_caller() or None)
                try:
                    proc = await self._spawn_off_loop(args, shell, stdin, stdout, stderr, bufsize, kwargs)
                finally:
                    _CALLED_FROM.reset(asked)
                transp = _AdoptedTransport(self, protocol, args, shell, stdin, stdout, stderr, bufsize,
                                           waiter=waiter, extra=extra, adopted=proc, **kwargs)
                watcher.add_child_handler(transp.get_pid(), self._child_watcher_callback, transp)
                try:
                    await waiter
                except (SystemExit, KeyboardInterrupt):
                    raise
                except BaseException:
                    transp.close()
                    await transp._wait()
                    raise
            return transp

        async def _spawn_off_loop(self, args: Any, shell: Any, stdin: Any, stdout: Any, stderr: Any,
                                  bufsize: Any, kwargs: Dict[str, Any]) -> "subprocess.Popen[bytes]":
            """The child, created by :func:`spawn` on a worker thread. A caller
            cancelled while the child is being made does not orphan it: the
            spawn is let finish, and the child it made is ended and reaped
            (off the loop) before the cancellation goes on."""
            ctx = contextvars.copy_context()
            making = self.run_in_executor(None, lambda: ctx.run(
                spawn, args, shell=shell, stdin=stdin, stdout=stdout, stderr=stderr, bufsize=bufsize,
                loop=self, universal_newlines=False, **kwargs))
            try:
                return await asyncio.shield(making)
            except asyncio.CancelledError:
                try:
                    proc = await making
                except BaseException:  # noqa: BLE001 -- nothing was made: nothing to end
                    raise asyncio.CancelledError() from None
                await self.run_in_executor(None, _end_unadopted, proc)
                raise

    def _end_unadopted(proc: "subprocess.Popen[bytes]") -> None:
        """A child nobody will adopt: killed and reaped (no zombie), its
        pipes closed. NEVER raises."""
        try:
            proc.kill()
        except Exception:  # noqa: BLE001 -- already gone
            pass
        try:
            proc.wait()
        except Exception:  # noqa: BLE001
            pass
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            try:
                if stream is not None:
                    stream.close()
            except Exception:  # noqa: BLE001
                pass

    class KernelLoopPolicy(asyncio.DefaultEventLoopPolicy):  # type: ignore[misc,valid-type]
        """Every event loop the process creates is a :class:`KernelEventLoop`."""

        _loop_factory = KernelEventLoop


def install() -> bool:
    """Make every event loop this process creates from now on the kernel's
    (:class:`KernelEventLoop`). Call before the first loop exists. False
    where the seam does not apply (Windows). Idempotent. NEVER raises.
    The policy's refusal hooks are loaded here, on every OS (synchronous
    spawns use them too), so no spawn reads them."""
    _load_policy_hooks()
    if sys.platform == "win32":
        return False
    try:
        if isinstance(asyncio.get_event_loop_policy(), KernelLoopPolicy):
            return True
        asyncio.set_event_loop_policy(KernelLoopPolicy())
        logger.info("[SpawnSeam] installed: every child is created off the loop (spawner %r)", policy().prefer)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("[SpawnSeam] not installed (%s): children are created as before", exc)
        return False


__all__ = ["KernelEventLoop", "KernelLoopPolicy", "PolicyHook", "SpawnPolicy", "SpawnRecord",
           "SpawnRefusedByPolicyError", "Spawner", "THREAD", "ThreadSpawner", "install", "owned", "policy",
           "policy_refusal", "posix_spawn_blockers", "register_policy_hook", "register_spawner", "spawn",
           "stall_bound_s", "unregister_policy_hook"]

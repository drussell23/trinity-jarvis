"""An external binary may cost us time. It may never cost us a thread.

THE BLIND SPOT OFFLOADING CREATED
---------------------------------
Moving `osascript` and `screencapture` off the event loop fixed the stalls and
opened a worse failure mode: the blocking call now happens on a POOL worker.
The loop keeps breathing, so nothing looks wrong — while a wedged binary holds
a worker forever. Repeat it on a cadence and the pool bleeds out silently.
That is strictly worse than the stall it replaced, because a stall is visible
and a leaked worker is not.

WHY `subprocess.run(timeout=...)` IS NOT ENOUGH
-----------------------------------------------
It kills the direct CHILD and then calls `communicate()` again to reap it.
Two things defeat that here:

* The child spawns grandchildren. `_get_cursor_position` runs an `osascript`
  whose script does `do shell script "python3 -c ..."`. SIGKILL to the
  osascript leaves the python interpreter alive, holding the inherited pipe
  open — so the post-kill `communicate()` blocks on a pipe that never closes,
  and the worker is captured anyway.
* On macOS a binary blocked in the kernel on a TCC (screen-recording /
  automation) consent prompt is not reliably reaped by a plain kill: the
  prompt belongs to the window server, not to us.

So the child is started in its OWN process group (`start_new_session=True`)
and the whole GROUP is signalled — TERM first, then KILL — and the reap
itself is bounded. If even that does not return, the pipes are abandoned
rather than waited on: losing a file descriptor is survivable, losing the
worker permanently is not.

THE CIRCUIT BREAKER
-------------------
A binary that hangs once will hang again — a revoked TCC permission does not
heal because we retried. After `JARVIS_SUBPROC_BREAKER_TRIPS` consecutive
timeouts for one command, that command is refused outright for
`JARVIS_SUBPROC_BREAKER_COOLDOWN_S`, returning None immediately without
touching a worker at all. A single success closes the breaker.

Keyed on the BINARY, not on the full argv: `screencapture` hanging on a
consent prompt hangs for every temp path, so keying on the path would open a
fresh breaker per call and never trip. See :func:`_key` for why it is not
keyed on a guessed sub-verb either — a flag and a sub-verb are not
distinguishable by shape, and the first attempt's own test proved it.

Python 3.9+, ``from __future__ import annotations``.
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
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Sequence, Tuple

# The one spawn seam: imported with this module, so no spawn pays for its
# imports on the spawning thread (core.spawn_seam).
from backend.core import spawn_seam

logger = logging.getLogger("Jarvis.BoundedSubprocess")

BOUNDED_SUBPROCESS_SCHEMA_VERSION: str = "bounded_subprocess.1"

__all__ = [
    "BOUNDED_SUBPROCESS_SCHEMA_VERSION",
    "reap_process_group",
    "breaker_ledger_path",
    "breaker_open",
    "breaker_state",
    "open_breakers_on_disk",
    "reset_for_tests",
    "run_bounded",
    "run_bounded_async",
    "run_resending",
]


def _num(name: str, default: float, lo: float, hi: float) -> float:
    try:
        return min(hi, max(lo, float((os.environ.get(name) or "").strip()
                                     or default)))
    except Exception:  # noqa: BLE001
        return default


def _breaker_trips() -> int:
    """Consecutive timeouts before a command is refused."""
    return int(_num("JARVIS_SUBPROC_BREAKER_TRIPS", 3, 1, 100))


def _breaker_cooldown_s() -> float:
    """How long a tripped command stays refused. Default 5 minutes."""
    return _num("JARVIS_SUBPROC_BREAKER_COOLDOWN_S", 300.0, 1.0, 86400.0)


def _reap_grace_s() -> float:
    """Time between TERM and KILL for the process group."""
    return _num("JARVIS_SUBPROC_REAP_GRACE_S", 0.5, 0.05, 10.0)


def _reap_budget_s() -> float:
    """Total time spent reaping before the pipes are abandoned.

    Bounded because the reap is the last thing standing between a wedged
    binary and a captured worker; an unbounded wait here would recreate the
    exact leak this module exists to prevent.
    """
    return _num("JARVIS_SUBPROC_REAP_BUDGET_S", 2.0, 0.1, 30.0)


# ---------------------------------------------------------------------------
# Breaker state — keyed by command, not by argv
# ---------------------------------------------------------------------------

_lock = threading.Lock()
_fails: Dict[str, int] = {}
_opened_at: Dict[str, float] = {}


def _key(cmd: Sequence[str]) -> str:
    """The BINARY, and nothing else.

    Never the full argv: a hang caused by a consent prompt reproduces for
    every temp path, so keying on the path would open a fresh breaker per
    call and never trip.

    And never a guessed sub-verb either. A first attempt keyed
    `binary + argv[1]` when argv[1] looked short and flag-like, to keep
    `yabai -m` distinct from `yabai --start-service`. Its own test found the
    flaw immediately: that rule reads `screencapture -x -t png <path>` as
    `screencapture -x`, because a FLAG and a SUB-VERB are not distinguishable
    by shape. Generic argv parsing is not knowable here, so the rule that
    remains is the one that is always true — this binary hangs.

    The granularity that was lost costs nothing for probes. A RECOVERY path
    routed through here needs its own key, or a tripped probe breaker would
    refuse the command that would fix the condition -- so ``run_bounded``
    takes an explicit ``key`` from callers that know their command's grammar
    and role (the Ghost Display manager keys BetterDisplay reads and actions
    apart).
    """
    try:
        parts = [str(c) for c in cmd if str(c)]
        return os.path.basename(parts[0]) if parts else "?"
    except Exception:  # noqa: BLE001
        return "?"



# ---------------------------------------------------------------------------
# Durable export — the breaker must be visible from ANOTHER process
# ---------------------------------------------------------------------------
#
# A tripped breaker that only exists in the daemon's memory is invisible to
# `trinity status`, which runs in its own CLI process. A revoked macOS
# Screen-Recording permission would then present as "everything fine, the
# screenshots merely stopped" — the silent failure this whole arc exists to
# end. So a trip is written where any process can read it, and cleared the
# moment the command succeeds again.


def breaker_ledger_path() -> Path:
    """Where open breakers are recorded. ``JARVIS_SUBPROC_BREAKER_LEDGER``,
    else the runtime folder: a trip is runtime state (monotonic times, which
    mean nothing after a reboot) shared by every process of this user."""
    raw = (os.environ.get("JARVIS_SUBPROC_BREAKER_LEDGER") or "").strip()
    if raw:
        return Path(raw)
    return _sd.get().runtime_dir / "subprocess_breakers.json"


def _write_ledger() -> None:
    """Persist the open set. NEVER raises — telemetry may not break a probe."""
    try:
        path = breaker_ledger_path()
        with _lock:
            payload = {
                "schema_version": BOUNDED_SUBPROCESS_SCHEMA_VERSION,
                "open": {k: {"opened_at_monotonic": v,
                             "consecutive_failures": _fails.get(k, 0)}
                         for k, v in _opened_at.items()},
                "updated_at": time.time(),
                "pid": os.getpid(),
                "cooldown_s": _breaker_cooldown_s(),
            }
        if not payload["open"]:
            # An empty ledger is REMOVED rather than written empty: a stale
            # file full of `{}` and an actually-healthy system should not be
            # distinguishable only by reading a timestamp.
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(payload, indent=2, sort_keys=True),
                       encoding="utf-8")
        os.replace(tmp, path)
    except Exception:  # noqa: BLE001
        logger.debug("[BoundedSubprocess] ledger write skipped", exc_info=True)


def open_breakers_on_disk(path: Optional[Path] = None) -> Tuple[str, ...]:
    """Commands currently refused, as recorded by ANY process. NEVER raises.

    Read by `trinity status` so a tripped breaker in the daemon shows up on
    the operator's screen instead of only in that daemon's memory. A ledger
    older than the cooldown is ignored: the breaker would have re-probed by
    now, and reporting a stale trip is its own kind of lie.
    """
    try:
        p = path or breaker_ledger_path()
        raw = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return ()
        age = time.time() - float(raw.get("updated_at") or 0)
        if age > float(raw.get("cooldown_s") or _breaker_cooldown_s()) * 2:
            return ()
        return tuple(sorted(raw.get("open") or ()))
    except Exception:  # noqa: BLE001 — absent / malformed == nothing open
        return ()



_hydrated = False


def _hydrate_from_ledger() -> None:
    """Adopt trips recorded by a PREVIOUS process, once. NEVER raises.

    Found by testing recovery rather than by reading code: a success in a
    fresh process could not clear an on-disk trip, because `_record_success`
    only rewrote the ledger when the key was open in THIS process's memory —
    and a new process has none.

    Hydrating fixes both directions, and the second is the more valuable: a
    daemon that restarts while a binary is still wedged should honour the
    cooldown it already earned instead of spending a worker rediscovering
    it. The staleness rule in `open_breakers_on_disk` still applies, so an
    ancient ledger is ignored rather than inherited.
    """
    global _hydrated  # noqa: PLW0603
    if _hydrated:
        return
    _hydrated = True
    try:
        for key in open_breakers_on_disk():
            with _lock:
                _opened_at.setdefault(key, time.monotonic())
                _fails.setdefault(key, _breaker_trips())
    except Exception:  # noqa: BLE001
        pass


def breaker_open(cmd: Sequence[str], *, key: Optional[str] = None) -> bool:
    """Is this command (or the breaker *key* it runs under) currently
    refused? NEVER raises."""
    try:
        _hydrate_from_ledger()
        key = key or _key(cmd)
        with _lock:
            opened = _opened_at.get(key)
            if opened is None:
                return False
            # Cooldown elapsed -> allow a probe through, but do NOT clear the
            # state here. This function is a QUESTION, and it used to answer
            # by mutating: it popped `_opened_at`, so the success that
            # followed found nothing open and never cleared the on-disk
            # ledger — the breaker recovered in memory and stayed tripped on
            # the operator's screen forever. Only an OUTCOME
            # (`_record_success` / `_record_timeout`) changes state now.
            return (time.monotonic() - opened) < _breaker_cooldown_s()
    except Exception:  # noqa: BLE001
        return False


def breaker_state() -> Dict[str, Any]:
    """Bounded projection for operator surfaces. NEVER raises."""
    with _lock:
        return {
            "schema_version": BOUNDED_SUBPROCESS_SCHEMA_VERSION,
            "consecutive_failures": dict(_fails),
            "open": sorted(_opened_at),
            "trips_to_open": _breaker_trips(),
            "cooldown_s": _breaker_cooldown_s(),
        }


def reset_for_tests() -> None:
    global _hydrated  # noqa: PLW0603
    _hydrated = True                 # tests own their state; never adopt disk
    with _lock:
        _fails.clear()
        _opened_at.clear()


def _record_success(key: str) -> None:
    _hydrate_from_ledger()
    reopened = False
    with _lock:
        _fails.pop(key, None)
        reopened = _opened_at.pop(key, None) is not None
    if reopened:
        _write_ledger()


def _record_timeout(key: str) -> None:
    newly_open = False
    with _lock:
        _fails[key] = _fails.get(key, 0) + 1
        if _fails[key] >= _breaker_trips() and key not in _opened_at:
            _opened_at[key] = time.monotonic()
            newly_open = True
            failures = _fails[key]
    if newly_open:
        logger.warning(
            "[BoundedSubprocess] breaker OPEN for %r after %d consecutive "
            "timeouts — refusing it for %.0fs rather than spending another "
            "worker on it", key, failures, _breaker_cooldown_s())
        # Written OUTSIDE the lock: the ledger touches the filesystem, and a
        # disk hiccup must not hold the lock every probe contends for.
        _write_ledger()


# ---------------------------------------------------------------------------
# The call
# ---------------------------------------------------------------------------


def _reap(proc: "subprocess.Popen") -> None:
    """Kill the process GROUP and stop waiting on it. NEVER raises.

    The group, not the process: a child that spawned grandchildren leaves
    them holding the inherited pipe, and the post-kill wait then blocks on a
    pipe that never closes — capturing the very worker the kill was meant to
    free.
    """
    try:
        pgid = os.getpgid(proc.pid)
    except Exception:  # noqa: BLE001 — already gone
        pgid = None
    try:
        if pgid is not None and pgid == os.getpgid(0):
            # The child shares OUR group (it was not started in a session of
            # its own): killing the group would kill this process. Only the
            # child is signalled.
            pgid = None
    except Exception:  # noqa: BLE001
        pgid = None

    for sig in (signal.SIGTERM, signal.SIGKILL):
        if proc.poll() is not None:
            return
        try:
            if pgid is not None:
                os.killpg(pgid, sig)
            else:
                proc.send_signal(sig)
        except (ProcessLookupError, PermissionError, OSError):
            pass
        deadline = time.monotonic() + (
            _reap_grace_s() if sig == signal.SIGTERM else _reap_budget_s())
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                return
            time.sleep(0.02)

    # Still not dead. Abandon the pipes rather than block here forever: a
    # leaked file descriptor is survivable, a permanently captured worker is
    # not.
    for stream in (proc.stdout, proc.stderr, proc.stdin):
        try:
            if stream is not None:
                stream.close()
        except Exception:  # noqa: BLE001
            pass
    logger.warning("[BoundedSubprocess] pid %s survived TERM+KILL — pipes "
                   "abandoned to release the worker", proc.pid)


def run_bounded(cmd: Sequence[str], *, timeout: float,
                text: bool = False, key: Optional[str] = None,
                breaker: bool = True,
                on_start: Optional[Callable[["subprocess.Popen"], Any]] = None,
                ) -> Optional[subprocess.CompletedProcess]:
    """Run *cmd* with a hard ceiling. NEVER raises, NEVER holds a worker.

    Returns the CompletedProcess, or None when the command timed out, could
    not start, or is currently refused by the breaker. None means "no
    answer" — every caller here already treats an unanswered probe as
    unknown, which is the honest reading and keeps a wedged binary from
    being mistaken for a negative result.

    *key* names the breaker the call runs under, when the binary alone is
    the wrong granularity (see :func:`_key`): the caller knows its command's
    grammar and its role -- a PROBE that may be refused after repeated hangs
    versus a RECOVERY action that must keep its own breaker, so a run of
    hung probes never refuses the command that would fix the condition.

    *breaker* False runs the command outside any breaker -- neither refused
    nor counted: for an action a PERSON asked for (open this app), which is
    owed a real attempt each time it is asked, however the last one went.

    *on_start* is handed the child the moment it exists (on this thread), for
    a caller that may have to end it early -- a line of speech the user
    interrupts: it ends it with :func:`reap_process_group`, and the bound
    here still holds whatever it does. A hook that raises is ignored.
    """
    key = key or _key(cmd)
    if breaker and breaker_open(cmd, key=key):
        logger.debug("[BoundedSubprocess] %r refused (breaker open)", key)
        return None

    proc = None
    try:
        # Through the one spawn seam (core.spawn_seam): measured, and recorded
        # as the kernel's OWN child -- ended with it, or swept at the next
        # boot if the kernel died first (2026-11-25: a ``say`` started at the
        # 10:52 boot outlived its kernel by 12 hours).
        with spawn_seam.owned(f"bounded {key}"):
            proc = spawn_seam.spawn(
                list(cmd),
                # Nothing here feeds a child input: it never holds the kernel's
                # terminal, and a read of stdin ends at once instead of waiting.
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=text,
                # Its OWN process group, so the whole tree can be signalled.
                start_new_session=True,
            )
        if on_start is not None:
            try:
                on_start(proc)
            except Exception:  # noqa: BLE001 -- the caller's hook never unbounds the child
                logger.debug("[BoundedSubprocess] %r on_start hook failed", key, exc_info=True)
        out, err = proc.communicate(timeout=timeout)
        if breaker:
            _record_success(key)
        return subprocess.CompletedProcess(list(cmd), proc.returncode, out, err)
    except subprocess.TimeoutExpired:
        # Outside the breaker the caller EXPECTS some calls to go unanswered
        # (a readiness probe while an app starts): said, not warned.
        (logger.warning if breaker else logger.info)(
            "[BoundedSubprocess] %r exceeded %.2fs — reaping its process group", key, timeout)
        if proc is not None:
            _reap(proc)
        if breaker:
            _record_timeout(key)
        return None
    except (FileNotFoundError, PermissionError, OSError) as exc:
        # A missing binary is a deterministic answer, not a hang: it must not
        # count toward the breaker, or an uninstalled tool would look like a
        # wedged one.
        logger.debug("[BoundedSubprocess] %r unavailable: %s", key, exc)
        if proc is not None:
            _reap(proc)
        return None
    except Exception as exc:  # noqa: BLE001
        logger.debug("[BoundedSubprocess] %r failed: %s", key, exc,
                     exc_info=True)
        if proc is not None:
            _reap(proc)
        return None


def run_resending(cmd: Sequence[str], *, budget_s: float, first_attempt_s: Optional[float],
                  key: Optional[str] = None, text: bool = False,
                  ) -> Tuple[Optional[subprocess.CompletedProcess], Optional[float]]:
    """:func:`run_bounded`, for a command that may be repeated over a channel
    that LOSES requests: sent again each time its answer is overdue, inside
    *budget_s* (``last_act.attempts``: *first_attempt_s* -- the caller's
    measured retransmission timeout -- doubled per send). Returns the answer
    and how long the send that gave it took (None, None: no send answered,
    or the breaker refuses the command). NEVER raises.

    The breaker hears the CALL, not each send: a send that went unanswered
    for its measured time is a lost request, and a lost request answered on
    the next send is a channel working; only a call no send answered inside
    its whole budget is the hang the breaker counts. Only for a command whose
    repetition changes nothing (reading a state, setting one) -- never one
    that makes something each time it runs."""
    try:
        from backend.core.last_act import attempts
    except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
        from core.last_act import attempts  # type: ignore[no-redef]
    key = key or _key(cmd)
    if breaker_open(cmd, key=key):
        logger.debug("[BoundedSubprocess] %r refused (breaker open)", key)
        return None, None
    for sent, bound in enumerate(attempts(first_attempt_s, budget_s)):
        if sent:
            logger.info("[BoundedSubprocess] %r gave no answer: sent again, given %.2fs", key, bound)
        began = time.monotonic()
        done = run_bounded(cmd, timeout=bound, text=text, key=key, breaker=False)
        took = time.monotonic() - began
        if done is not None:
            _record_success(key)
            return done, took
        if took < bound:
            # Ended without an answer before its time was up: the command
            # could not run (a missing binary), which is an answer of its own,
            # not a lost request -- neither sent again nor counted.
            return None, None
    logger.warning("[BoundedSubprocess] %r gave no answer to any send within %.2fs", key, budget_s)
    _record_timeout(key)
    return None, None


def reap_process_group(proc: "subprocess.Popen") -> None:
    """Kill *proc*'s process group -- TERM, then KILL after
    ``JARVIS_SUBPROC_REAP_GRACE_S`` -- bounded by ``JARVIS_SUBPROC_REAP_BUDGET_S``.
    For a caller that runs its own process (it streams the output) and must
    end it the same way this module ends its own. Blocking: call it from a
    worker thread. NEVER raises."""
    _reap(proc)


async def run_bounded_async(cmd: Sequence[str], *, timeout: float,
                            text: bool = False, key: Optional[str] = None,
                            breaker: bool = True,
                            on_start: Optional[Callable[["subprocess.Popen"], Any]] = None,
                            ) -> Optional[subprocess.CompletedProcess]:
    """:func:`run_bounded`, for the event loop: the process is SPAWNED on a
    worker thread, not only waited for there. Same contract -- NEVER raises;
    None means "no answer".

    WHY "ASYNC" SUBPROCESS IS NOT ENOUGH
    ------------------------------------
    ``asyncio.create_subprocess_exec`` awaits the child's *output*, but it
    creates the child with ``subprocess.Popen`` on the loop thread, and Popen
    does not return until the forked child has reached ``exec`` (it reads the
    error pipe: subprocess.py ``_execute_child``). Forking this kernel -- over
    1 GB resident, hundreds of descriptors to close in the child -- takes
    0.5-1.0 s. Measured 2026-11-10 (~/Library/Logs/JARVIS/loop-stalls.log):
    24 of 30 stall dumps were the loop inside ``_execute_child`` or the
    ``subprocess.run`` of a monitor poll, on a cadence, for as long as the
    kernel ran. The call being ``async def`` bought nothing.

    So a process is never spawned from the loop thread. A caller that awaits
    this is cancelled like any other await; the worker finishes inside
    *timeout* (the group is reaped), so a cancelled poll costs a bounded
    thread, never a leaked one.
    """
    return await asyncio.to_thread(run_bounded, list(cmd), timeout=timeout, text=text, key=key,
                                   breaker=breaker, on_start=on_start)

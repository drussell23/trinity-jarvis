"""Catch the event loop being blocked, while it is still blocked.

WHY THIS EXISTS
---------------
`LoopSentinel` reports the stalls perfectly — 6.71s, 8.05s, 7.66s during a
single boot on 2026-08-05, availability 41-65%. What it cannot report is WHO,
and for a structural reason rather than an oversight: it is a task ON the loop
it measures. While the loop is dead it is not running, so by the time it wakes
to record the lag, whatever held the loop has already let go. It is the
victim, and the victim never sees the culprit.

Every attempt to name that culprit from inside the loop has the same flaw, and
one of them cost most of a day: `loop_sink.sink_async` measures wall-clock and
was read as blocking time, which pointed an investigation at
`posture_observer` — a subsystem that was already off-loop and entirely
innocent.

So this samples from a THREAD. When the heartbeat the sentinel publishes goes
stale, the loop is wedged AT THIS INSTANT, and the stacks are dumped while it
is still wedged. That is the difference between "something blocked the loop
for eight seconds" and "here is the function that did it".

The separation is the same one that makes the parent watch work, and the same
one the battle harness's wall-clock watchdog is forbidden from breaking: an
observer that shares a resource with the thing it observes is not an observer.
This thread reads one float and calls `faulthandler`; it takes no lock the
loop can hold, allocates nothing the loop can starve, and asks the application
for nothing.

WHY faulthandler AND NOT traceback
------------------------------------
`faulthandler.dump_traceback` writes from C, walking interpreter state without
executing Python and without taking the logging lock. A thread blocked inside
a C call — a lock acquire, a `read()`, a futex wait — runs no bytecode, so
anything Python-level is deferred until it moves, which is exactly never in
the case being investigated. Reused from `oob_diagnostics.dump_all_threads`
rather than reimplemented; that module already solved this for the `/` freeze.

NO TIMED DUMP: THE WITNESS HOLDS THE INTERPRETER LOCK, OR IT DOES NOT LOOK
--------------------------------------------------------------------------
This sampler is a PYTHON thread, so a stall caused by another thread holding
the interpreter lock inside native code holds the sampler too: it dumps when
the lock is released, and may show the aftermath. From 2026-11-16 the loop
therefore also set a deadline with ``faulthandler.dump_traceback_later`` -- a
C thread that needs no interpreter lock and writes every stack the moment the
loop misses its tick.

That C thread reads every other thread's frames WITHOUT the lock while they
run, and CPython gives no bound on it: it can spin for ever on a frame that
changed under it. And both ``dump_traceback_later`` and
``cancel_dump_traceback_later`` WAIT for that thread to finish while HOLDING
the interpreter lock (CPython 3.11 ``cancel_dump_traceback_later``:
``PyThread_acquire_lock(thread.running, 1)``, no ``Py_BEGIN_ALLOW_THREADS``).
So one spinning dump plus one re-arm stops every Python thread in the
process, whichever thread makes the call:

* 2026-11-23 06:58 -- the loop re-armed and waited: JARVIS hung mid-boot.
* 2026-11-23 09:57 -- the calls had been moved to a thread of their own
  ("the loop is unaffected"). That thread waited with the lock held, the
  loop waited for the lock, and JARVIS answered nothing for sixteen minutes
  at 100% CPU, in the middle of a spoken command. ``sample`` of the process:
  every thread in ``take_gil``; one in ``cancel_dump_traceback_later``; the
  faulthandler thread in ``dump_traceback``.

There is no safe way to ask CPython whether its dump has finished, so there
is no safe moment to call it again. The timed dump is gone. Every dump this
module takes is ``faulthandler.dump_traceback`` called from Python, WITH the
interpreter lock: no frame changes under it, and it cannot spin. What it
cannot name -- a thread holding the lock inside native code, for less time
than the stall lasts -- needs a witness OUTSIDE the process (``sample``-style
native stacks), never one inside it. ``tests/hud/test_stall_deadline.py``
keeps ``dump_traceback_later`` out of everything the kernel runs.

BOUNDED, BECAUSE A DIAGNOSTIC MUST NOT BECOME THE INCIDENT
------------------------------------------------------------
Boot produces many stalls in a short window. Dumping every one would write
megabytes and add its own I/O to a machine already under memory pressure. So:
a minimum gap between dumps, a hard cap per process, and each dump is one
write. When the cap is reached it says so once and stops — silence would look
like health.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger("jarvis.stallsampler")

STALL_SAMPLER_SCHEMA_VERSION: str = "stall_sampler.v1"

#: Master switch. Default TRUE — it costs one float read per interval while
#: the loop is healthy, and the thing it catches is otherwise uncatchable.
ENV_DUMP_PATH = "JARVIS_STALL_DUMP_PATH"
ENV_ENABLED: str = "JARVIS_STALL_SAMPLER_ENABLED"

#: How stale the heartbeat must be before the loop counts as wedged NOW.
#: Deliberately larger than the sentinel's own stall threshold: this is for
#: the pathological windows worth a stack dump, not every scheduling hiccup.
ENV_TRIGGER_S: str = "JARVIS_STALL_SAMPLER_TRIGGER_S"

#: Minimum gap between dumps, so one long stall yields one dump.
ENV_MIN_GAP_S: str = "JARVIS_STALL_SAMPLER_MIN_GAP_S"

#: Hard cap per process.
ENV_MAX_DUMPS: str = "JARVIS_STALL_SAMPLER_MAX_DUMPS"


def _enabled() -> bool:
    return (os.environ.get(ENV_ENABLED, "true") or "").strip().lower() not in (
        "0", "false", "no", "off")


def _f(name: str, default: float, minimum: float) -> float:
    """Read a knob, clamped. NEVER raises.

    Clamped rather than rejected: a typo in a diagnostic's timing must not be
    able to turn it into a spin loop on a machine that is already struggling.
    """
    try:
        raw = (os.environ.get(name, "") or "").strip()
        return max(minimum, float(raw)) if raw else default
    except Exception:  # noqa: BLE001
        return default


def trigger_s() -> float:
    """How stale the heartbeat must be before a dump is worth taking.

    Was 2.0s. Lowered because a STATIC definition of "pathological" goes
    blind as the system improves, and this one did: it was calibrated when
    the worst stall was 32.31s, and by the time the worst was 1.44s it could
    no longer fire at all. Five rounds of fixes had made the instrument that
    found them incapable of finding the next one -- the ratchet only ever
    tightens against the tool.

    1.0s is still 4x the sentinel's own stall threshold, so this stays what
    the comment above promises: the pathological windows, not every
    scheduling hiccup. The cost of being wrong is bounded elsewhere and
    cheaply -- `min_gap_s` (10s) and `max_dumps` (8 per process) cap the
    total spend at eight stack dumps no matter how often the loop hitches.

    Setting this to 0.60 is what unmasked the 0.63s stall whose innermost
    frame was `importlib._bootstrap_external._write_atomic`: a .pyc being
    written on the event loop while a FastAPI health request waited on a
    first-time import of `coding_council.orchestrator`.

    The default is no longer a number: it is the staleness at which the
    sentinel itself will report a stall (its probe interval plus its stall
    threshold). A fixed 1.0s went blind exactly as forecast above -- by
    2026-10-14 every boot stall was 0.25-0.38s, each a WARNING, none with a
    stack. A stall worth a warning is worth a stack; the gap and the cap
    still bound the spend. ``JARVIS_STALL_SAMPLER_TRIGGER_S`` overrides.
    """
    try:
        from backend.hud import loop_sentinel as ls
        derived = ls.probe_interval_s() + ls.stall_threshold_s()
    except Exception:  # noqa: BLE001 -- no sentinel: the historical default
        derived = 1.0
    return _f(ENV_TRIGGER_S, derived, 0.25)


def min_gap_s() -> float:
    return _f(ENV_MIN_GAP_S, 10.0, 1.0)


def max_dumps() -> int:
    return int(_f(ENV_MAX_DUMPS, 8.0, 1.0))


def dump_window_s() -> Optional[float]:
    """The stretch of time ``max_dumps`` is a budget FOR
    (``startup.stall_dump_window_s``). None: the policy does not say, and the
    budget is for the whole process, as it was.

    2026-11-30: the budget was eight dumps per PROCESS. A boot spends all
    eight in its first ninety seconds (08:26:43 to 08:27:48), so every stall
    of the session that followed -- 94 of them, the 1.82 s one at 09:08:49
    that cut JARVIS off mid-sentence among them -- had no stack at all. The
    witness went blind exactly when it was needed. With a window, the budget
    comes back: a long session always has evidence for what stalls it now."""
    return _startup_policy("stall_dump_window_s")


_policy_warned: Dict[str, bool] = {}


def _startup_policy(key: str) -> Optional[float]:
    """``startup.<key>`` from the policy file (a positive number), or None --
    said once -- when it cannot be read. NEVER raises: a witness never dies of
    its configuration."""
    try:
        from backend.core import policy_file
        value = policy_file.section("startup").get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            return float(value)
    except Exception:  # noqa: BLE001
        pass
    if not _policy_warned.get(key):
        _policy_warned[key] = True
        logger.warning("[StallSampler] startup.%s is not in the policy (a positive number)", key)
    return None


def severe_stall_s() -> Optional[float]:
    """A stall at least this long is captured as soon as it is seen, whatever
    the gap since the last capture (``startup.severe_stall_s``). None: no
    such bypass (the policy is unreadable; the gap alone applies).

    2026-11-25 10:52: dump 1 was taken at 10:52:01 for a 0.62s stall, and the
    10s gap that followed skipped the 5.85s freeze at 10:52:04-10 whole --
    the one stall of that boot with no stack."""
    return _startup_policy("severe_stall_s")


def escalation() -> Optional[tuple]:
    """``(multiple, floor_s)``: a stall at least ``floor_s`` long AND at least
    ``multiple`` times the worst stall already captured in the budget window
    is captured even when the budget is spent (``startup.stall_escalation_multiple``
    / ``startup.stall_escalation_floor_s``). None: no escalation (the policy
    does not say; the budget alone applies).

    2026-12-02: the budget (8 in 900 s) was spent by 19:04:30 on stalls of
    0.5-2.4 s, and the 12.16 s freeze at 19:08:17 -- the worst of the session
    -- had no stack. Escalating by a MULTIPLE keeps the bound: each capture
    past the budget must be that much worse than every one before it, so
    there can only be a logarithmic number of them."""
    multiple = _startup_policy("stall_escalation_multiple")
    floor = _startup_policy("stall_escalation_floor_s")
    if multiple is None or floor is None or multiple <= 1.0:
        return None
    return multiple, floor


# -- who holds what -----------------------------------------------------------------------------

_HOLDERS: Dict[str, Callable[[], str]] = {}


def register_holder(name: str, describe: Callable[[], str]) -> None:
    """Report *describe()* -- who holds a lock every waiter queues on (the
    speech gate) -- in every stall dump and await chain."""
    _HOLDERS[str(name)] = describe


def holders_report() -> List[str]:
    """``name: description`` for every registered holder. NEVER raises."""
    out: List[str] = []
    for name, describe in list(_HOLDERS.items()):
        try:
            out.append(f"{name}: {describe()}")
        except Exception as exc:  # noqa: BLE001
            out.append(f"{name}: unreadable ({exc!r})")
    return out


# -- where a task is waiting --------------------------------------------------------------------

def await_chain(task: Any, *, depth: int = 128) -> List[str]:
    """The frames *task* is suspended in, outermost first: its coroutine,
    then each coroutine it awaits (``cr_await`` / ``gi_yieldfrom`` /
    ``ag_await``), then what the innermost waits on. A wait that is not a
    coroutine (a future, a lock's waiter) ends the chain, named by its type.
    NEVER raises."""
    lines: List[str] = []
    try:
        current: Any = task.get_coro() if hasattr(task, "get_coro") else task
        seen = set()
        while current is not None and len(lines) < depth and id(current) not in seen:
            seen.add(id(current))
            if hasattr(current, "get_coro") and hasattr(current, "get_stack"):
                current = current.get_coro()
                continue
            frame = (getattr(current, "cr_frame", None) or getattr(current, "gi_frame", None)
                     or getattr(current, "ag_frame", None))
            if frame is not None:
                code = frame.f_code
                lines.append(f'  File "{code.co_filename}", line {frame.f_lineno}, in {code.co_name}')
            following = None
            for attr in ("cr_await", "gi_yieldfrom", "ag_await"):
                following = getattr(current, attr, None)
                if following is not None:
                    break
            if following is None:
                if frame is None:
                    lines.append(f"  waiting on {type(current).__name__}")
                break
            current = following
    except Exception as exc:  # noqa: BLE001
        lines.append(f"  (chain unreadable: {exc!r})")
    return lines


def dump_await_chain(task: Any, why: str) -> Optional[str]:
    """Write where *task* is waiting -- its await chain -- to the stall log,
    with every registered holder and the innermost frame of the other pending
    tasks (at most ``startup.forensic_tasks_max``): on Python 3.11 a
    ``wait_for`` runs its coroutine as a task of its own, so the frame that
    really waits is one of those. Called ON the loop, at a startup timeout
    (``ProgressController``). The path written, or None. NEVER raises.

    2026-11-25 10:57:33: the phase-hold hard cap fired after 300s and named a
    phase and a stage, never the await the boot was stuck on -- a stall dump
    shows a loop that is blocked, and this loop was not blocked: the boot was
    waiting, and nothing recorded on what."""
    try:
        import asyncio

        lines = [f"\n===== AWAIT CHAIN — {why} — {_now_iso()} ====="]
        lines += [f"held: {line}" for line in holders_report()]
        name = task.get_name() if hasattr(task, "get_name") else repr(task)
        lines.append(f"task {name!r} (the one given up):")
        lines += await_chain(task) or ["  (no frames)"]
        cap = _startup_policy("forensic_tasks_max")
        try:
            others = [t for t in asyncio.all_tasks() if t is not task and not t.done()]
        except RuntimeError:
            others = []
        if others:
            shown = others[: int(cap)] if cap is not None else others
            lines.append(f"other pending tasks ({len(others)}; innermost frame of {len(shown)}):")
            for other in shown:
                chain = await_chain(other)
                lines.append(f"  task {other.get_name()!r}: {(chain[-1].strip() if chain else '(no frames)')}")
        text = "\n".join(lines) + "\n"
        path = _dump_path()
        if path is None:
            logger.error("%s", text)
            return None
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as out:
            out.write(text)
        innermost = next((line.strip() for line in reversed(lines) if line.startswith("  File ")), "")
        logger.error("[StallSampler] await chain of %r (%s) -> %s%s", name, why, path,
                     f"; innermost: {innermost}" if innermost else "")
        return str(path)
    except Exception:  # noqa: BLE001 -- forensics never become the incident
        logger.debug("[StallSampler] await chain not written", exc_info=True)
        return None



def _now_iso() -> str:
    """Timestamp for a dump header. NEVER raises."""
    try:
        from datetime import datetime
        return datetime.now().isoformat(timespec="seconds")
    except Exception:  # noqa: BLE001
        return "unknown-time"


def _dump_path():
    """Where stall stacks are written so they outlive the process.

    Env-overridable; defaults alongside the other JARVIS logs so an operator
    looking for "what was the loop stuck on" finds it where the boot log lives.
    Returns None if a path cannot be resolved, and the caller falls back to
    stderr rather than losing the dump.
    """
    try:
        from pathlib import Path as _Path
        raw = (os.environ.get(ENV_DUMP_PATH, "") or "").strip()
        if raw:
            return _Path(raw).expanduser()
        from backend.core.host_platform import log_dir
        return log_dir() / "loop-stalls.log"
    except Exception:  # noqa: BLE001
        return None


def _arm_collection_timing() -> None:
    """Time the collector in every process that watches its loop, so a dump
    can say whether a collection is what holds it (``core.gc_timing``)."""
    try:
        from backend.core import gc_timing
        gc_timing.install()
    except Exception:  # noqa: BLE001 -- a witness never dies of a fault
        logger.debug("[StallSampler] collection timing unavailable", exc_info=True)


class StallSampler:
    """Dumps every thread's stack while the loop is unresponsive. NEVER raises.

    The kernel's is built with no arguments: it watches the loop sentinel's
    tick and writes to ``loop-stalls.log``. Another process with a loop of
    its own (O+V: ``governance/stall_attribution.all_thread_sampler``) gives
    its own tick, loop thread and file, and gets the same budget, the same
    escalation and the same dump -- one witness, not a second written beside it.

    *heartbeat*: the loop's last tick (``time.monotonic()``; 0.0: not ticking
    yet). *loop_thread*: the loop's thread ident, or None. *dump_path*: the
    file the stacks go to, or None (stderr). *keep_in_ledger*: whether a
    stall is also kept for the kernel's body sense (``core.stall_ledger``),
    which is the kernel's own record and no other process's."""

    def __init__(self, *, heartbeat: Optional[Callable[[], float]] = None,
                 loop_thread: Optional[Callable[[], Optional[int]]] = None,
                 dump_path: Optional[Callable[[], Any]] = None,
                 keep_in_ledger: bool = True, thread_name: str = "loop-stall-sampler") -> None:
        self._beat_source = heartbeat
        self._loop_thread_source = loop_thread
        self._dump_path_source = dump_path if dump_path is not None else _dump_path
        self._keep_in_ledger = keep_in_ledger
        self._thread_name = thread_name
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._dumps = 0
        #: When each dump inside the current budget window was taken.
        self._dumped_at: List[float] = []
        #: How long the loop had been wedged at each of those dumps.
        self._lag_at: Dict[float, float] = {}
        #: What the next capture is, said in its log line and its header.
        self._label_next = ""
        self._last_dump = 0.0
        #: The heartbeat of the stall last captured: a stall is the time from
        #: one tick of the loop to the next, so the same value is the same
        #: stall -- captured once, never again however long it lasts.
        self._last_dumped_beat = 0.0
        self._capped_announced = False
        #: The last tick before the stall that is on now (0.0: none), and whether the machine was waking then.
        self._stalled_at, self._waking_then = 0.0, False

    # -- lifecycle -------------------------------------------------------

    def start(self) -> bool:
        """Arm the sampler on a daemon thread. Idempotent. NEVER raises."""
        try:
            if not _enabled():
                logger.info("[StallSampler] disabled by %s", ENV_ENABLED)
                return False
            if self._thread is not None and self._thread.is_alive():
                return True
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._run, name=self._thread_name, daemon=True)
            self._thread.start()
            _arm_collection_timing()
            logger.info(
                "[StallSampler] armed — a loop wedged for more than %.1fs will "
                "have its stacks captured WHILE wedged (max %d dumps, %.0fs "
                "apart). The sentinel says a stall happened; this says what "
                "was running.",
                trigger_s(), max_dumps(), min_gap_s())
            return True
        except Exception:  # noqa: BLE001
            logger.debug("[StallSampler] start degraded", exc_info=True)
            return False

    def stop(self) -> None:
        self._stop.set()

    # -- the watch -------------------------------------------------------

    def _heartbeat(self) -> float:
        """The sentinel's last tick, or 0.0 if it is not running.

        Read without a lock on purpose. A float read is atomic under CPython,
        and taking a lock the loop might hold would let this thread block on
        exactly the condition it exists to observe.
        """
        if self._beat_source is not None:
            try:
                return float(self._beat_source())
            except Exception:  # noqa: BLE001
                return 0.0
        try:
            from backend.hud import loop_sentinel as ls
            s = ls._SENTINEL
            return float(getattr(s, "_last_tick", 0.0)) if s is not None else 0.0
        except Exception:  # noqa: BLE001
            return 0.0

    def _run(self) -> None:
        # Sample considerably faster than the trigger so a stall is caught
        # near its beginning rather than near its end — a dump taken as the
        # loop recovers shows the recovery, not the cause.
        while not self._stop.is_set():
            interval = max(0.1, trigger_s() / 4.0)
            if self._stop.wait(interval):
                return
            try:
                beat = self._heartbeat()
                if beat <= 0.0:
                    continue          # sentinel not started; nothing to judge
                stale_for = self._follow_stall(beat, time.monotonic())
                if stale_for < trigger_s():
                    continue
                now = time.monotonic()
                if not self._due(beat, stale_for, now):
                    continue
                if self._host_is_waking():
                    continue          # the machine is waking from sleep: not this loop's stall
                spent = self._spent(now)
                escalated = spent >= max_dumps() and self._escalates(stale_for)
                if spent >= max_dumps() and not escalated:
                    if not self._capped_announced:
                        self._capped_announced = True
                        window = dump_window_s()
                        logger.warning(
                            "[StallSampler] dump cap (%d%s) reached — further "
                            "stalls will NOT be captured%s. Raise %s if the "
                            "culprit has not shown up yet.",
                            max_dumps(), "" if window is None else f" in {window:.0f} s",
                            "" if window is None else " until the oldest leaves that window",
                            ENV_MAX_DUMPS)
                    continue
                if not escalated:
                    self._capped_announced = False
                self._last_dump = now
                self._last_dumped_beat = beat
                self._dumps += 1
                self._dumped_at.append(now)
                self._lag_at[now] = stale_for
                self._label_next = self._label(spent, escalated)
                self._capture(stale_for)
            except Exception:  # noqa: BLE001 — a witness never dies of a fault
                logger.debug("[StallSampler] sample degraded", exc_info=True)

    def _follow_stall(self, beat: float, now: float) -> float:
        """How long ago the loop last ticked. A stall's length is written down
        once the loop ticks again (``core.stall_lengths``), whatever the dump
        budget says; one the machine's waking from sleep explains is not the
        loop's."""
        if self._stalled_at and beat != self._stalled_at:
            lasted, self._stalled_at = beat - self._stalled_at, 0.0
            if not (self._waking_then or self._host_is_waking()):
                from backend.core import stall_lengths
                stall_lengths.keep(lasted)
        if not self._stalled_at and now - beat >= trigger_s():
            self._stalled_at, self._waking_then = beat, self._host_is_waking()
        return now - beat

    def _spent(self, now: float) -> int:
        """How much of the budget is spent: the dumps of this process, or --
        when the policy gives the budget a window -- only those inside it."""
        window = dump_window_s()
        if window is None:
            return self._dumps
        self._dumped_at = [at for at in self._dumped_at if now - at < window]
        self._lag_at = {at: lag for at, lag in self._lag_at.items() if at in self._dumped_at}
        return len(self._dumped_at)

    def _escalates(self, stale_for: float) -> bool:
        """Is this stall, with the budget spent, bad enough to be captured
        anyway (:func:`escalation`)? The worst kept is from the current window
        (all of the process when the budget has none)."""
        rule = escalation()
        if rule is None:
            return False
        multiple, floor = rule
        worst = max((self._lag_at.get(at, 0.0) for at in self._dumped_at), default=0.0)
        return stale_for >= max(floor, multiple * worst)

    def _label(self, spent: int, escalated: bool) -> str:
        """What this dump is, in words that never claim more than the budget:
        its place in the budget, or that it is an escalation past it."""
        window = dump_window_s()
        span = "" if window is None else f" in {window:.0f} s"
        if escalated:
            return (f"past the cap of {max_dumps()}{span}, the worst stall yet: "
                    f"capture {self._dumps} of this run")
        return f"{spent + 1}/{max_dumps()}{span}"

    @staticmethod
    def _host_is_waking() -> bool:
        try:
            from backend.core import host_power
            return host_power.waking() is not None
        except Exception:  # noqa: BLE001 -- unknown: captured, as before
            return False

    def _due(self, beat: float, stale_for: float, now: float) -> bool:
        """Is this stall (the loop's last tick *beat*, wedged *stale_for*) to
        be captured now? Never twice: the same tick is the same stall. A new
        stall soon after the last capture waits out the gap -- unless it is
        severe (``severe_stall_s``), which is captured as soon as it is seen."""
        if beat == self._last_dumped_beat:
            return False
        if now - self._last_dump >= min_gap_s():
            return True
        severe = severe_stall_s()
        return severe is not None and stale_for >= severe

    def _loop_thread(self) -> Optional[int]:
        """The watched loop's thread (as the sentinel published it, for the
        kernel's), or None."""
        if self._loop_thread_source is not None:
            try:
                return self._loop_thread_source()
            except Exception:  # noqa: BLE001
                return None
        try:
            from backend.hud import loop_sentinel as ls
            s = ls._SENTINEL
            return getattr(s, "_loop_thread", None) if s is not None else None
        except Exception:  # noqa: BLE001
            return None

    def _keep_stall(self, stale_for: float) -> None:
        """This stall, where the loop thread is now and how long it has been
        gone, in the stall ledger. On this thread (the write blocks it, never
        the loop). NEVER raises."""
        if not self._keep_in_ledger:
            return
        try:
            from backend.core import stall_ledger
            stall_ledger.keep_now(lag_s=stale_for, stalled_in=stall_ledger.loop_place(self._loop_thread()))
        except Exception:  # noqa: BLE001 -- a witness never dies of a fault
            logger.debug("[StallSampler] stall not kept for the body's sense", exc_info=True)

    def _capture(self, stale_for: float) -> None:
        """One dump, through the module that already does this correctly:
        ``faulthandler.dump_traceback`` called from this thread, which holds
        the interpreter lock while it writes (module docstring)."""
        # WHERE, first: the loop thread's frame NOW, before the dump below
        # takes its time and the loop maybe lets go. Kept for the body's sense
        # (core.stall_ledger: structure only), which no person has to read.
        self._keep_stall(stale_for)
        label = self._label_next or self._label(max(0, len(self._dumped_at) - 1), False)
        logger.warning(
            "[StallSampler] LOOP WEDGED for %.2fs RIGHT NOW — capturing "
            "stacks (dump %s). The frames below are what the loop is "
            "stuck on, not what it ran afterwards.",
            stale_for, label)
        # WRITE THE FRAMES WHERE THEY CAN BE READ AFTERWARDS.
        #
        # `dump_all_threads()` defaults to sys.stderr, and the brainstem console
        # filters the backend's output to a whitelist of prefixes. A raw
        # faulthandler traceback matches none of them, so the stacks this
        # sampler exists to capture have been discarded at the console for every
        # run — the message "the frames below are what the loop is stuck on"
        # was followed by nothing the operator could see.
        #
        # That is why loop starvation is the one defect still open after the
        # rest of this chain was fixed: the instrument built to name the starver
        # was writing to a stream nobody reads. Same lesson as BootLogFile on
        # the Swift side, and as the four other observability findings in this
        # arc — a measurement that cannot be recovered is not a measurement.
        #
        # The dump goes to a file that outlives the process, and the warning
        # above names it. The terminal gets the frames only when no file could
        # be written: hundreds of lines of idle worker stacks scrolled through
        # the operator's console at every stall (2026-10-14, at a Ctrl+C), and
        # a copy that is already on disk is not something they could lose.
        dump_target = None
        try:
            path = self._dump_path_source()
            if path is not None:
                path.parent.mkdir(parents=True, exist_ok=True)
                dump_target = path.open("a", encoding="utf-8")
                dump_target.write(
                    f"\n===== STALL DUMP {label} — "
                    f"loop wedged {stale_for:.2f}s — "
                    f"{_now_iso()} =====\n"
                )
                for held in holders_report():
                    dump_target.write(f"held: {held}\n")
                loop_thread = self._loop_thread()
                if loop_thread is not None:
                    # As faulthandler names a thread below: which of them is the loop's.
                    dump_target.write(f"loop thread: Thread 0x{loop_thread:016x}\n")
                dump_target.flush()
                logger.warning("[StallSampler] frames -> %s", path)
        except Exception:  # noqa: BLE001 — a witness never dies of a fault
            dump_target = None

        try:
            from backend.core.ouroboros.battle_test.oob_diagnostics import (
                dump_all_threads,
            )
            # The file is the record; stderr only when there is no file.
            if dump_target is not None and dump_all_threads(file=dump_target):
                return
            if dump_all_threads():
                return
        except Exception:  # noqa: BLE001
            logger.debug("[StallSampler] oob dump unavailable", exc_info=True)
        finally:
            if dump_target is not None:
                try:
                    dump_target.flush()
                    dump_target.close()
                except Exception:  # noqa: BLE001
                    pass

        # Fallback: faulthandler direct -- called from Python, so with the
        # interpreter lock held; it names a thread blocked inside a C call that
        # released the lock, which runs no bytecode of its own to answer with.
        try:
            import faulthandler
            faulthandler.dump_traceback(all_threads=True)
        except Exception:  # noqa: BLE001
            pass

    def stats(self) -> dict:
        return {
            "schema_version": STALL_SAMPLER_SCHEMA_VERSION,
            "enabled": _enabled(),
            "running": bool(self._thread and self._thread.is_alive()),
            "dumps": self._dumps,
            "max_dumps": max_dumps(),
            "trigger_s": trigger_s(),
        }


_SAMPLER: Optional[StallSampler] = None


def get_stall_sampler() -> StallSampler:
    """Process-wide sampler. NEVER raises."""
    global _SAMPLER
    if _SAMPLER is None:
        _SAMPLER = StallSampler()
    return _SAMPLER


def reset_stall_sampler() -> None:
    """Testing seam."""
    global _SAMPLER
    if _SAMPLER is not None:
        _SAMPLER.stop()
    _SAMPLER = None

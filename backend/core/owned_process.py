"""
owned_process - what every native process the supervisor owns has in common.

The kernel starts processes that are not Python and must not outlive it: the
Mac audio daemon (``backend/audio/mac_audio_daemon``) and the HUD, JARVIS's
face (``backend/ui/hud_face``). Each decides for itself WHETHER it runs and
what "up" means; the rest is one discipline, kept here so the second owner
does not grow a second copy of it:

* the operator's word is a three-valued mode (:func:`mode_from_env`:
  ``off | on | auto``; a value that is none of them is ``off``, logged -- a
  typo must not start a process);
* a decision is a fact with its reason (:class:`Decision`), said once;
* a process that keeps dying is restarted with jittered exponential backoff
  and stopped by a crash-loop breaker (:class:`RestartGovernor`);
* stopping is asked for, then signalled, then forced (:func:`stop_process`),
  each step waiting on the evidence -- the process's exit -- and never a
  fixed sleep (``core.adaptive_poll``);
* a child that must not outlive whoever started it is told who that is
  (:func:`bound_to`, ``JARVIS_PARENT_PID``) and watches for itself: a parent
  that is SIGKILLed, or that ends with ``os._exit`` (pytest-timeout), runs no
  teardown, so only the child can notice;
* a child that does something when it is told to stop cannot be told before
  it can hear: a signal sent while it is still starting ends it with the
  default action, unheard. It says when it is armed, on a pipe it was handed
  (:func:`readiness_pipe`, :func:`announced`), and its owner waits for that
  word before it counts on the child or signals it;
* a process whose product is being rebuilt runs the build that is there
  meanwhile, and moves onto the new one once it has landed
  (:class:`BackgroundBuild`): the compiler never stands between the user and
  the voice or the face.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

try:
    from backend.core import state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs  # type: ignore[no-redef]

import asyncio
import contextlib
import json
import logging
import os
import random
import signal
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

from backend.core import adaptive_poll

# Loaded with the module, never on a spawn's first use (core.spawn_seam).
try:
    import psutil as _psutil
except ImportError:  # pragma: no cover -- psutil is a dependency of the kernel
    _psutil = None
try:
    import fcntl as _fcntl
except ImportError:  # pragma: no cover -- Windows: no flock; the seam does not apply there
    _fcntl = None

logger = logging.getLogger("JARVIS.OwnedProcess")

#: The declared-parent convention (brainstem/parent_watch.py, jarvis-audiod's
#: Lifecycle.swift): a child that finds it watches that process and leaves
#: when it exits. Undeclared, the watch is inert -- a child run by hand in a
#: terminal is never killed by its shell.
PARENT_ENV = "JARVIS_PARENT_PID"


def bound_to(env: Optional[Mapping[str, str]] = None, *, parent: Optional[int] = None) -> Dict[str, str]:
    """A copy of *env* (default: this process's environment) that declares
    *parent* (default: this process) as the child's parent."""
    out = dict(os.environ if env is None else env)
    out[PARENT_ENV] = str(os.getpid() if parent is None else int(parent))
    return out


MODE_OFF = "off"
MODE_ON = "on"
MODE_AUTO = "auto"
_MODE_WORDS = {MODE_OFF: ("off", "0", "false", "no"), MODE_ON: ("on", "1", "true", "yes"), MODE_AUTO: ("auto",)}

#: The first pause while waiting for a process to exit; the pauses double from
#: here up to a tenth of the grace period (``adaptive_poll.until``).
_EXIT_FIRST_PAUSE_S = 0.01


def float_env(name: str, default: float, minimum: float = 0.0, *, log: Optional[logging.Logger] = None) -> float:
    """``$name`` as a float no less than *minimum*; *default* when unset or
    not a number (the latter logged)."""
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        return max(minimum, float(raw))
    except ValueError:
        (log or logger).warning("invalid %s=%r; using %s", name, raw, default)
        return default


def mode_from_env(name: str, *, log: Optional[logging.Logger] = None) -> str:
    """``$name``: off | on | auto. Unset: auto -- run wherever what the process
    needs is in evidence. A value that is none of them: off, logged."""
    raw = (os.environ.get(name) or "").strip().lower()
    if not raw:
        return MODE_AUTO
    for mode, words in _MODE_WORDS.items():
        if raw in words:
            return mode
    (log or logger).warning("invalid %s=%r; treating as off", name, raw)
    return MODE_OFF


@dataclass
class Decision:
    run: bool
    reason: str
    role: str = ""


@dataclass
class RestartGovernor:
    """When a process that is down may be started again.

    *base_s*, *cap_s*, *limit* and *window_s* are callables, read when asked:
    the settings they stand for may change while the supervisor runs."""
    base_s: Callable[[], float]
    cap_s: Callable[[], float]
    limit: Callable[[], int]
    window_s: Callable[[], float]
    clock: Callable[[], float] = time.monotonic
    starts: List[float] = field(default_factory=list)
    attempt: int = 0

    def crash_looping(self) -> str:
        """Why it may NOT be started again ('' when it may): too many starts
        inside the window."""
        now = self.clock()
        self.starts[:] = [t for t in self.starts if now - t < self.window_s()]
        if len(self.starts) >= self.limit():
            return f"crash loop: {len(self.starts)} restarts in {self.window_s():.0f}s"
        return ""

    def delay_s(self, *, first: bool) -> float:
        """How long to wait before this start: nothing for the first one,
        then a jittered pause that doubles up to the cap."""
        if first and not self.starts:
            return 0.0
        self.attempt += 1
        cap = min(self.cap_s(), self.base_s() * (2 ** (self.attempt - 1)))
        return random.uniform(cap / 2, cap)

    def started(self) -> None:
        self.starts.append(self.clock())

    def came_up(self) -> None:
        self.attempt = 0


def exit_code(proc: Any) -> Optional[int]:
    """*proc*'s exit code, None while it runs (or when there is none)."""
    if proc is None:
        return None
    try:
        return proc.poll()
    except Exception:  # noqa: BLE001
        return None


async def exited(proc: Any, grace_s: float) -> bool:
    """Did *proc* exit within *grace_s*? Waited on its exit (the evidence),
    never a fixed sleep."""
    async def gone() -> bool:
        return exit_code(proc) is not None
    return bool(await adaptive_poll.until(gone, budget_s=grace_s, first_pause_s=_EXIT_FIRST_PAUSE_S))


#: What a child writes on its readiness pipe once it is armed.
READY_WORD = b"ready\n"


def readiness_pipe() -> "tuple[int, int]":
    """``(read, write)``: the child is handed *write* (``pass_fds``) and
    writes :data:`READY_WORD` on it once it is armed; the owner closes its
    copy of *write* after the spawn and awaits :func:`announced` on *read*.
    Neither end is inherited by any other child (``os.pipe``)."""
    return os.pipe()


async def announced(fd: int, budget_s: float) -> bool:
    """Did the child say it is armed on *fd* within *budget_s*? Waited on the
    pipe itself -- its word, or the end of file a child that died (or never
    armed) leaves -- never a fixed sleep. *fd* is closed either way: asked
    once. NEVER raises."""
    loop = asyncio.get_running_loop()
    said: "asyncio.Future[bool]" = loop.create_future()

    def readable() -> None:
        try:
            data = os.read(fd, len(READY_WORD))
        except BlockingIOError:
            return
        except OSError:
            data = b""
        if not said.done():
            said.set_result(data == READY_WORD)      # b"": the child is gone without a word

    watching = False
    try:
        os.set_blocking(fd, False)
        loop.add_reader(fd, readable)
        watching = True
        return bool(await asyncio.wait_for(said, timeout=max(0.0, float(budget_s))))
    except asyncio.TimeoutError:
        return False
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 -- a loop with no readers, a descriptor already closed
        logger.debug("[OwnedProcess] readiness not read", exc_info=True)
        return False
    finally:
        if watching:
            try:
                loop.remove_reader(fd)
            except Exception:  # noqa: BLE001
                pass
        try:
            os.close(fd)
        except OSError:
            pass


async def stop_process(proc: Any, *, grace_s: float, asked: bool = False) -> Optional[int]:
    """Stop a process this supervisor spawned; its exit code (None if it
    could not be stopped). *asked*: it was already asked to leave over its own
    channel, so it gets the grace period before any signal. Then SIGTERM, and
    SIGKILL after another grace period. NEVER raises."""
    if proc is None or exit_code(proc) is not None:
        return exit_code(proc)
    if asked and await exited(proc, grace_s):
        return exit_code(proc)
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            proc.send_signal(sig)
        except Exception:  # noqa: BLE001 -- gone between the check and the signal
            break
        if await exited(proc, grace_s):
            break
    return exit_code(proc)


class BackgroundBuild:
    """A process's product made current off its supervisor's path.

    2026-11-18 11:16: the first boot after JARVISKit/Package.swift changed
    rebuilt the audio daemon (background priority, two jobs, a release
    optimisation of minutes) and queued the HUD behind it for the machine's
    one compiler -- and neither the voice nor the face was started until its
    rebuild finished, though a runnable build of each was on disk. The rule
    both supervisors stated ("the boot never waits on the compiler; a product
    built from older sources still runs") held for the boot and not for the
    processes the user sees and hears.

    So the build is begun at once and awaited only when there is nothing
    runnable to start meanwhile (:meth:`wait`, the first build of a fresh
    clone); and once it has finished, a product newer than the one running is
    the supervisor's cue to move onto it (:meth:`landed_since`) -- never while
    it is still being built, when a product may be half written. *build* is
    the supervisor's own make-current step (``native_build.ensure``, with its
    reporting); *stamp* answers when the product on disk was built. NEVER
    raises."""

    def __init__(self, build: Callable[[], Any], stamp: Callable[[], Optional[float]]) -> None:
        self._build = build
        self._stamp = stamp
        self._task: "Optional[asyncio.Future[Any]]" = None

    def begin(self) -> None:
        """Start the build check (once)."""
        if self._task is None:
            self._task = asyncio.ensure_future(self._build())

    @property
    def finished(self) -> bool:
        return self._task is not None and self._task.done()

    async def wait(self) -> None:
        """Until the build has finished (begun if it was not). Its failure is
        its owner's to report; cancellation passes through."""
        self.begin()
        try:
            await asyncio.shield(self._task)
        except asyncio.CancelledError:
            if self._task is not None and self._task.cancelled():
                return                          # the build was cancelled, not this wait
            raise
        except Exception as exc:  # noqa: BLE001 -- reported by the build itself
            logger.debug("[OwnedProcess] build ended in %r", exc)

    def stamp(self) -> Optional[float]:
        try:
            return self._stamp()
        except Exception:  # noqa: BLE001 -- unreadable: nothing newer is known
            return None

    def landed_since(self, running: Optional[float]) -> bool:
        """The build has finished and left a product newer than *running*
        (the build time of the product the process was started from)."""
        if not self.finished or running is None:
            return False
        now = self.stamp()
        return now is not None and now > running

    def cancel(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()


__all__ = ["BackgroundBuild", "Decision", "MODE_AUTO", "MODE_OFF", "MODE_ON", "READY_WORD", "RestartGovernor",
           "announced", "exit_code", "exited", "float_env", "mode_from_env", "readiness_pipe", "stop_process"]


# ---------------------------------------------------------------------------
# The children's ledger: every child made through the spawn seam
# (``core.spawn_seam``), so that an owned one is ended with its owner -- even
# when the owner itself died (2026-11-25: a ``say`` started at the 10:52
# boot outlived its kernel by 12 hours, holding CoreAudio).
# ---------------------------------------------------------------------------

#: The ledger's file under the runtime folder (StateDirs), 0600.
LEDGER_PARTS = ("children", "ledger.json")
LEDGER_SCHEMA = "children_ledger.1"


@dataclass(frozen=True)
class ChildRecord:
    """Who a child is, precisely enough that a pid reused by another
    program is never mistaken for it."""

    pid: int
    pgid: int
    started: float                 # the child's own start time (psutil create_time: microseconds on macOS)
    exe: str
    boot: float                    # the machine's boot time when it was recorded
    supervisor_pid: int
    supervisor_started: float
    owned: bool
    purpose: str = ""

    def as_dict(self) -> Dict[str, Any]:
        return dict(self.__dict__)

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> Optional["ChildRecord"]:
        try:
            return cls(pid=int(raw["pid"]), pgid=int(raw["pgid"]), started=float(raw["started"]),
                       exe=str(raw.get("exe") or ""), boot=float(raw["boot"]),
                       supervisor_pid=int(raw["supervisor_pid"]),
                       supervisor_started=float(raw["supervisor_started"]), owned=bool(raw.get("owned")),
                       purpose=str(raw.get("purpose") or ""))
        except (KeyError, TypeError, ValueError):
            return None


def start_resolution_s() -> float:
    """How finely this platform reports a process's start time: Linux counts
    clock ticks (``SC_CLK_TCK``); macOS reports microseconds."""
    if sys.platform.startswith("linux"):
        try:
            return 1.0 / float(os.sysconf("SC_CLK_TCK"))
        except (ValueError, OSError, AttributeError):
            return 0.01
    return 1e-6


def _identity(pid: int) -> Optional[Tuple[float, str]]:
    """``(start time, executable)`` of the live process *pid*, or None
    (gone, a zombie, or not ours to read)."""
    if _psutil is None:
        return None
    try:
        p = _psutil.Process(pid)
        if p.status() == _psutil.STATUS_ZOMBIE:
            return None
        try:
            exe = p.exe()
        except (_psutil.AccessDenied, _psutil.ZombieProcess, OSError):
            exe = ""
        return float(p.create_time()), exe
    except Exception:  # noqa: BLE001 -- gone, or not readable: not identified
        return None


def _boot_time() -> float:
    if _psutil is None:
        raise RuntimeError("psutil is not available")
    return float(_psutil.boot_time())


def _same(started_a: float, started_b: float) -> bool:
    return abs(started_a - started_b) <= start_resolution_s()


def _is_record(rec: ChildRecord) -> bool:
    """Is the live *rec.pid* the very process recorded (same start time and
    executable)?"""
    now = _identity(rec.pid)
    return now is not None and _same(now[0], rec.started) and (not rec.exe or not now[1] or now[1] == rec.exe)


@dataclass
class SweepReport:
    """What a reap or a boot sweep did."""

    reaped: List[str] = field(default_factory=list)
    reported: List[str] = field(default_factory=list)
    skipped: List[str] = field(default_factory=list)
    dropped: int = 0

    def said(self) -> str:
        parts = []
        if self.reaped:
            parts.append(f"ended {len(self.reaped)}: {', '.join(self.reaped)}")
        if self.reported:
            parts.append(f"left running (not owned, so not signalled) {len(self.reported)}: "
                         f"{', '.join(self.reported)}")
        if self.skipped:
            parts.append(f"skipped {len(self.skipped)}: {', '.join(self.skipped)}")
        if self.dropped:
            parts.append(f"forgot {self.dropped} gone or from before this boot")
        return "; ".join(parts) or "nothing to do"


class ChildLedger:
    """The children's ledger (module section above). Thread-safe; every
    write is an atomic replace of a 0600 file. Written from the spawning
    (worker) thread -- never from the event loop -- and read at exit and at
    boot. NEVER raises from :meth:`record`."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._me: Optional[Tuple[int, float]] = None

    def path(self) -> Path:
        if self._path is None:
            self._path = state_dirs.get().ensure("runtime", *LEDGER_PARTS[:-1]) / LEDGER_PARTS[-1]
        return self._path

    @contextlib.contextmanager
    def _held(self) -> Iterator[None]:
        """The ledger to itself -- across threads (a lock) and across the
        processes that write it (an ``flock`` on a sibling lock file)."""
        if _fcntl is None:
            raise RuntimeError("no flock on this platform")
        fcntl = _fcntl
        with self._lock:
            lock_path = self.path().with_name(self.path().name + ".lock")
            fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                finally:
                    os.close(fd)

    def _myself(self) -> Tuple[int, float]:
        if self._me is None or self._me[0] != os.getpid():
            ident = _identity(os.getpid())
            self._me = (os.getpid(), ident[0] if ident else 0.0)
        return self._me

    def _load(self) -> List[ChildRecord]:
        try:
            raw = json.loads(self.path().read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, ValueError) as exc:
            logger.warning("[ChildLedger] %s unreadable (%s): starting it afresh", self._path, exc)
            return []
        if not isinstance(raw, dict) or raw.get("schema") != LEDGER_SCHEMA:
            return []
        return [r for r in (ChildRecord.from_dict(x) for x in raw.get("children") or ()) if r is not None]

    def _save(self, records: Sequence[ChildRecord]) -> None:
        path = self.path()
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        body = json.dumps({"schema": LEDGER_SCHEMA, "children": [r.as_dict() for r in records]})
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(body)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def record(self, pid: int, *, owned: bool, purpose: str = "") -> Optional[ChildRecord]:
        """Write down the child *pid* just made (and forget the recorded
        children that are gone). None when it could not be identified -- it
        had already exited: there is nothing left to end. NEVER raises."""
        try:
            ident = _identity(pid)
            if ident is None:
                return None
            try:
                pgid = os.getpgid(pid)
            except OSError:
                return None
            me_pid, me_started = self._myself()
            rec = ChildRecord(pid=pid, pgid=pgid, started=ident[0], exe=ident[1], boot=_boot_time(),
                              supervisor_pid=me_pid, supervisor_started=me_started, owned=owned,
                              purpose=purpose)
            with self._held():
                kept = [r for r in self._load() if r.pid != pid and _is_record(r)]
                self._save(kept + [rec])
            return rec
        except Exception as exc:  # noqa: BLE001 -- a ledger fault never fails a spawn
            logger.warning("[ChildLedger] child %s not recorded: %s", pid, exc)
            return None

    # -- ending them -------------------------------------------------------

    def reap_mine(self) -> SweepReport:
        """At this supervisor's exit: end its OWNED children still running
        (verified one by one), and forget them. NEVER raises."""
        report = SweepReport()
        try:
            me_pid, me_started = self._myself()
            with self._held():
                records = self._load()
                rest = []
                for rec in records:
                    if rec.supervisor_pid != me_pid or not _same(rec.supervisor_started, me_started):
                        rest.append(rec)
                        continue
                    if rec.owned:
                        self._end(rec, report)
                    else:
                        if _is_record(rec):
                            report.reported.append(self._label(rec))
                self._save([r for r in rest if _is_record(r) or self._group_alive(r)])
        except Exception as exc:  # noqa: BLE001
            logger.warning("[ChildLedger] children not reaped at exit: %s", exc)
        if report.reaped or report.reported:
            logger.info("[ChildLedger] at exit: %s", report.said())
        return report

    def sweep(self) -> SweepReport:
        """At boot: end the OWNED children a dead supervisor left behind.
        From before a reboot: forgotten, never signalled. Of a supervisor still
        running (same start time): left to it. Not owned: said, never
        signalled. NEVER raises."""
        report = SweepReport()
        try:
            boot = _boot_time()
            with self._held():
                records = self._load()
                keep: List[ChildRecord] = []
                for rec in records:
                    if round(rec.boot, 6) != round(boot, 6):
                        report.dropped += 1                       # the Mac restarted since: nothing of it is left
                        continue
                    owner = _identity(rec.supervisor_pid)
                    if owner is not None and _same(owner[0], rec.supervisor_started):
                        report.skipped.append(f"{self._label(rec)} (its supervisor {rec.supervisor_pid} still runs)")
                        keep.append(rec)
                        continue
                    if not rec.owned:
                        if _is_record(rec):
                            report.reported.append(self._label(rec))
                        else:
                            report.dropped += 1
                        continue
                    if not self._end(rec, report):
                        report.dropped += 1
                self._save(keep)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[ChildLedger] boot sweep failed: %s", exc)
        if report.reaped or report.reported or report.skipped:
            logger.warning("[ChildLedger] boot sweep: %s", report.said())
        return report

    def free_ports(self, ports: Sequence[int]) -> SweepReport:
        """Free *ports* of what a dead JARVIS left listening on them: a holder
        this ledger proves is an OWNED child (or in the group one led) of a
        supervisor that is gone is ended, as :meth:`sweep` would end it. Every
        other holder -- this process's own, a running supervisor's child, a
        child not owned, anything the ledger does not know -- is named
        (port, process, age, whether its parent is gone) and never signalled.
        NEVER raises."""
        report = SweepReport()
        try:
            holders = listeners(ports)
            if not holders:
                return report
            me_pid, me_started = self._myself()
            try:
                my_group = os.getpgrp()
            except OSError:
                my_group = -1
            boot = _boot_time()
            with self._held():
                records = [r for r in self._load() if round(r.boot, 6) == round(boot, 6)]
                for holder in holders:
                    if holder.pid == me_pid or holder.pgid == my_group:
                        report.skipped.append(f"{holder.said()} (this process's own)")
                        continue
                    rec = self._record_for(holder, records)
                    if rec is None:
                        report.reported.append(f"{holder.said()} (not a child JARVIS recorded)")
                        continue
                    owner = _identity(rec.supervisor_pid)
                    if owner is not None and _same(owner[0], rec.supervisor_started):
                        report.skipped.append(f"{holder.said()} (its supervisor {rec.supervisor_pid} still runs)")
                    elif not rec.owned:
                        report.reported.append(f"{holder.said()} (recorded, not owned)")
                    elif not self._end(rec, report):
                        report.reported.append(f"{holder.said()} (recorded, but could not be verified)")
                self._save([r for r in self._load() if _is_record(r) or self._group_alive(r)])
        except Exception as exc:  # noqa: BLE001
            logger.warning("[ChildLedger] ports not freed: %s", exc)
        if report.reaped or report.reported:
            logger.warning("[ChildLedger] ports %s: %s", ",".join(str(p) for p in ports), report.said())
        return report

    def _record_for(self, holder: PortHolder, records: Sequence[ChildRecord]) -> Optional[ChildRecord]:
        """The record *holder* is (the very process), or is a member of the
        group of (a descendant still in the group a recorded child led)."""
        for rec in records:
            if rec.pid == holder.pid and _is_record(rec):
                return rec
        for rec in records:
            if (rec.pgid == rec.pid == holder.pgid and self._signallable_group(rec.pgid)
                    and holder.started + start_resolution_s() >= rec.started):
                return rec
        return None

    @staticmethod
    def _label(rec: ChildRecord) -> str:
        return f"{os.path.basename(rec.exe) or '?'}[{rec.pid}]" + (f" ({rec.purpose})" if rec.purpose else "")

    @staticmethod
    def _signallable_group(pgid: int) -> bool:
        """A group it is safe to signal: not init's, not the session's
        first, never this process's own."""
        try:
            mine = os.getpgrp()
        except OSError:
            return False
        return pgid > 1 and pgid != mine

    def _group_alive(self, rec: ChildRecord) -> bool:
        return rec.pgid == rec.pid and bool(self._members(rec))

    def _members(self, rec: ChildRecord) -> List[int]:
        """Live processes in the group *rec* led, started no earlier than it
        (its descendants -- a group id cannot be reused while a member
        lives). Never this process. Only asked once the leader itself is
        verified, or verified gone (:meth:`_end`)."""
        if rec.pgid != rec.pid or not self._signallable_group(rec.pgid):
            return []
        found: List[int] = []
        if _psutil is None:
            return found
        try:
            for p in _psutil.process_iter(["pid", "create_time"]):
                pid = p.info["pid"]
                if pid == os.getpid():
                    continue
                try:
                    if os.getpgid(pid) != rec.pgid:
                        continue
                except OSError:
                    continue
                started = p.info.get("create_time")
                if started is not None and float(started) + start_resolution_s() >= rec.started:
                    found.append(pid)
        except Exception:  # noqa: BLE001
            logger.debug("[ChildLedger] group members not listed", exc_info=True)
        return found

    def _end(self, rec: ChildRecord, report: SweepReport) -> bool:
        """End what is verifiably left of *rec*: the child itself when it is
        still the very process recorded (its whole group, when it led one that
        is safe to signal), else the members still in the group it led.
        True when there was something to end."""
        leader = _is_record(rec)
        if not leader and _identity(rec.pid) is not None:
            # Something ELSE runs under the recorded pid: the pid was reused,
            # so the group it led is gone too (a group id is never handed out
            # while a member of it lives) -- and the group id that pid leads
            # now is someone else's. Nothing here is ours to signal.
            return False
        if leader:
            group = rec.pgid == rec.pid and self._signallable_group(rec.pgid)
            targets = [rec.pid] if not group else ([rec.pid] + [m for m in self._members(rec) if m != rec.pid])
            ended = _terminate(targets, group=rec.pgid if group else None)
        else:
            targets = self._members(rec)
            if not targets:
                return False
            ended = _terminate(targets, group=None)
        report.reaped.append(self._label(rec) + ("" if ended else " (would not end)")
                             + ("" if leader else " (its group, after it)"))
        return True


@dataclass(frozen=True)
class PortHolder:
    """A process of this user listening on a port asked about."""

    port: int
    pid: int
    pgid: int
    name: str
    started: float
    ppid: int
    cmdline: str

    def said(self) -> str:
        age = max(time.time() - self.started, 0.0)
        aged = f"{age / 3600:.1f} h" if age >= 3600 else f"{age / 60:.0f} min" if age >= 60 else f"{age:.0f} s"
        parent = "orphaned (its parent is gone)" if self.ppid == 1 else f"parent {self.ppid}"
        return f":{self.port} {self.name}[{self.pid}], {aged} old, {parent}: {self.cmdline[:160]}"


def listeners(ports: Sequence[int]) -> List[PortHolder]:
    """Who listens on *ports*: each holder ``process_identity.listener_pids``
    finds (the one answer, with or without privilege -- the machine-wide
    table needs root on macOS, why the old port cleanup was switched off),
    named by port, start time, parent and command line. A process that
    cannot be read is not named (and could not be ended anyway). Blocking;
    NEVER raises."""
    from backend.core.process_identity import listener_pids, listens_on

    wanted = sorted({int(p) for p in ports if p})
    found: List[PortHolder] = []
    if _psutil is None or not wanted:
        return found
    for pid in sorted(listener_pids(wanted)):
        try:
            proc = _psutil.Process(pid)
            with proc.oneshot():
                name, started, ppid, cmdline = proc.name(), proc.create_time(), proc.ppid(), " ".join(proc.cmdline())
            pgid = os.getpgid(pid)
        except Exception:  # noqa: BLE001 -- gone, or not ours to read
            continue
        for port in wanted:
            if listens_on(pid, [port]):
                found.append(PortHolder(port=port, pid=pid, pgid=pgid, name=str(name or "?"),
                                        started=float(started or 0.0), ppid=int(ppid or 0), cmdline=cmdline))
    return sorted(found, key=lambda h: (h.port, h.pid))


def _terminate(pids: Sequence[int], *, group: Optional[int]) -> bool:
    """TERM, then KILL after the reap grace -- the group *group* when given,
    else each pid -- waiting on each process's exit, bounded
    (``bounded_subprocess``'s reap grace and budget). True when all ended."""
    from backend.core.bounded_subprocess import _reap_budget_s, _reap_grace_s  # it imports the seam: not at the top

    def gone() -> bool:
        return all(_identity(pid) is None for pid in pids)

    for sig, budget in ((signal.SIGTERM, _reap_grace_s()), (signal.SIGKILL, _reap_budget_s())):
        try:
            if group is not None:
                os.killpg(group, sig)
            else:
                for pid in pids:
                    try:
                        os.kill(pid, sig)
                    except ProcessLookupError:
                        pass
        except (ProcessLookupError, PermissionError, OSError):
            pass
        if adaptive_poll.until_sync(gone, budget_s=budget, first_pause_s=_EXIT_FIRST_PAUSE_S):
            return True
    return gone()


_LEDGER: Optional[ChildLedger] = None
_LEDGER_LOCK = threading.Lock()


def child_ledger() -> ChildLedger:
    """The process's children's ledger."""
    global _LEDGER
    with _LEDGER_LOCK:
        if _LEDGER is None:
            _LEDGER = ChildLedger()
        return _LEDGER


def reset_child_ledger(ledger: Optional[ChildLedger] = None) -> None:
    """Testing seam."""
    global _LEDGER
    with _LEDGER_LOCK:
        _LEDGER = ledger

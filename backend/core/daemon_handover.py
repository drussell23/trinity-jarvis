"""
daemon_handover - a launch never attaches to a kernel running older code.

A plain ``unified_supervisor.py`` start that finds a live daemon becomes a
streaming client of it (supervisor_ipc). That is right while the daemon runs
the code in this checkout, and wrong once the checkout has moved on: after a
merge, an edit or a pull, the launch silently attached to the kernel started
before it, and the operator watched the old code believing it was the new.

So before attaching, the launch asks the daemon what it is running:

* the daemon reports its CODE IDENTITY in the supervisor socket's status
  response -- the checkout it runs from, when its process started, and the
  repo-local source files it has loaded (``code_identity``);
* a daemon from before this protocol answers status with its pid only; its
  sources are then the checkout's tracked Python files, the files such a
  daemon can have loaded;
* a source modified after the daemon started (or gone) means the daemon runs
  code this checkout no longer has. A module first imported after its file
  changed is counted too: the check errs toward the current code, never
  toward attaching to code that may be stale.

A stale daemon is HANDED OVER rather than attached to (policy
``JARVIS_STALE_DAEMON_POLICY``: ``replace``, the default, or ``attach``): it
is asked to shut down through the kernel's own command socket, its shutdown
is streamed to the terminal so the wait is visible, and the launch waits for
its process to exit. ``--restart`` and the memory guard use the same
handover (``hand_over``), a state machine judged by what the kernel REPORTS
and what the OS says of its process -- never by whether it is still logging:

* ASK      -- ``shutdown`` on the command socket (the stream as fallback);
* ACCEPT   -- its ``status`` must report ``shutting_down`` (or its command
  socket close after answering, which only cleanup does) within
  ``JARVIS_DAEMON_HANDOVER_ACCEPT_S``;
* DRAIN    -- then it has the shutdown budget it reports itself
  (``shutdown_budget_s``) to exit;
* TERMINATE -- a kernel that refuses either step has its process tree
  terminated, and force-killed after ``JARVIS_DAEMON_HANDOVER_KILL_GRACE_S``.

The old wait ended only on log SILENCE. A kernel that acknowledged the
shutdown and kept emitting its 5 s display heartbeat held the memory guard
in that wait for 6 min 44 s -- the guard stopped sampling memory for all of
it (2026-10-19 09:25:58).

A restart is FOLLOWED, not lost. ``--restart`` runs its kernel detached, so
for a while no kernel may be answering: the old one shutting down, the new
one still booting. The launcher writes a RESTART RECORD (the detached
runner's pid + start time, its session log) beside the kernel lock, and the
runner clears it once its kernel holds that lock. While a record's runner is
alive (``pending_restart``) a successor kernel is coming: a viewer whose
kernel went away waits for it and attaches again instead of dropping to the
prompt, and a plain launch follows the restart instead of handing the old
kernel over a second time or booting a competing kernel (2026-10-16 00:18:
three launches in 36 s, one boot thrown away, a viewer dropped mid-handover).
"""
from __future__ import annotations

try:
    from backend.core.state_dirs import get as _state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core.state_dirs import get as _state_dirs  # type: ignore[no-redef]
import asyncio
import contextlib
import json
import logging
import os
import shlex
import shutil
import socket
import subprocess
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[2]

# The kernel's own lock and command socket (unified_supervisor: LOCKS_DIR /
# "kernel.lock", KERNEL_SOCKET_PATH), for readers outside the kernel -- the
# launcher's handover and the out-of-process memory guard.
KERNEL_LOCKS_DIR = _state_dirs().locks_dir
KERNEL_LOCK_PATH = KERNEL_LOCKS_DIR / "kernel.lock"
KERNEL_SOCKET_PATH = KERNEL_LOCKS_DIR / "kernel.sock"
RESTART_RECORD_PATH = KERNEL_LOCKS_DIR / "restart.json"


def kernel_holder(lock_path: Path = KERNEL_LOCK_PATH) -> Optional[int]:
    """PID of the kernel holding *lock_path*, or None when no live kernel
    does -- a recycled PID is not a kernel (process_identity.lock_holder_alive)."""
    from backend.core.process_identity import lock_holder_alive
    try:
        record = json.loads(lock_path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict) or not lock_holder_alive(record):
        return None
    try:
        return int(record["pid"])
    except (KeyError, TypeError, ValueError):
        return None


# -- a restart in progress -----------------------------------------------------
def record_restart(runner_pid: int, log: Optional[str] = None,
                   path: Path = RESTART_RECORD_PATH) -> None:
    """Declare that the detached runner *runner_pid* is restarting the kernel."""
    from backend.core.ouroboros.governance.durable_io import atomic_write_text
    from backend.core.process_identity import process_started_at
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps({
        "pid": int(runner_pid),
        "started_at": process_started_at(runner_pid),
        "log": log,
        "issued_at": time.time(),
    }))


def pending_restart(path: Path = RESTART_RECORD_PATH) -> Optional[dict]:
    """The restart record while its runner is alive and has not yet seen its
    kernel take the lock; None otherwise (no record, or a dead runner's)."""
    from backend.core.process_identity import lock_holder_alive
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) and lock_holder_alive(record) else None


def clear_restart(runner_pid: int, path: Path = RESTART_RECORD_PATH) -> None:
    """Withdraw *runner_pid*'s record -- never a later restart's."""
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        if int(record.get("pid")) == int(runner_pid):
            path.unlink()
    except (OSError, ValueError, TypeError, AttributeError):
        pass


def settle_restart(child, poll_s: Optional[float] = None,
                   path: Path = RESTART_RECORD_PATH) -> None:
    """Runner side: wait until the kernel *child* (a Popen) holds the kernel
    lock -- or exits -- then withdraw this runner's record. BLOCKS.

    Called as the child starts, while the kernel being replaced (if any) still
    holds the lock: the restarted kernel is the next holder that is not that
    one. Judged from the lock record alone -- the runner runs on the system
    interpreter, which may have no psutil to walk the process tree with."""
    poll = poll_s if poll_s is not None else settle_poll_s()
    replaced = kernel_holder()
    try:
        while child.poll() is None:
            holder = kernel_holder()
            if holder is not None and holder != replaced:
                return
            time.sleep(poll)
    finally:
        clear_restart(os.getpid(), path)


def daemon_live(stream_sock: Path) -> bool:
    """Does a daemon answer on *stream_sock*? (Unlike try_bind_sync, never
    removes the socket file: a booting kernel may be about to serve it.)"""
    from backend.core.portable_ipc import connect_unix_sync
    if not stream_sock.exists():
        return False
    try:
        connect_unix_sync(str(stream_sock), timeout=_query_timeout_s()).close()
        return True
    except (OSError, ValueError):
        return False


def successor_expected() -> bool:
    """Is a kernel coming that is not answering yet? A restart in progress,
    or a live kernel lock holder whose stream is not up (early boot, or one
    finishing its shutdown during a handover)."""
    return pending_restart() is not None or kernel_holder() is not None


async def await_daemon(stream_sock: Path, say: Callable[[str], None] = print) -> bool:
    """Wait for a daemon to answer on *stream_sock* while one is expected.
    True when one answers; False when none is coming any more."""
    poll = settle_poll_s()
    announced = False
    while True:
        if await asyncio.to_thread(daemon_live, stream_sock):
            return True
        if not await asyncio.to_thread(successor_expected):
            return False
        if not announced:
            record = pending_restart() or {}
            log = record.get("log")
            say("[JARVIS] Waiting for the restarted kernel" + (f" (log: {log})" if log else "") + "...")
            announced = True
        await asyncio.sleep(poll)


def settle_poll_s() -> float:
    return max(0.05, _env_float("JARVIS_RESTART_SETTLE_POLL_S", 0.5))


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


def stale_policy() -> str:
    policy = os.environ.get("JARVIS_STALE_DAEMON_POLICY", "").strip().lower()
    return policy if policy in ("replace", "attach") else "replace"


def accept_s() -> float:
    """How long a kernel asked to shut down has to SAY it is shutting down."""
    return max(1.0, _env_float("JARVIS_DAEMON_HANDOVER_ACCEPT_S", 30.0))


def kill_grace_s() -> float:
    """Between terminating a process tree and force-killing what survives."""
    return max(0.5, _env_float("JARVIS_DAEMON_HANDOVER_KILL_GRACE_S", 10.0))


def shutdown_budget_s() -> float:
    """The most a kernel's own shutdown may take: the bound its entry point
    puts on its last-resort emergency shutdown (``JARVIS_FINALLY_SHUTDOWN_TIMEOUT``).
    The kernel reports it in ``status`` so a handover waits by the kernel's
    budget, not by the environment of whoever asks."""
    return max(5.0, _env_float("JARVIS_FINALLY_SHUTDOWN_TIMEOUT", 120.0))


def _query_timeout_s() -> float:
    return max(0.5, _env_float("JARVIS_DAEMON_QUERY_TIMEOUT_S", 5.0))


def _process_started_at(pid: int) -> Optional[float]:
    from backend.core.process_identity import process_started_at
    return process_started_at(pid)


# The checkout as this module was imported -- the spelling the kernel's
# imports use, before any link in it is resolved (REPO_ROOT is resolved).
_IMPORTED_ROOT = Path(os.path.abspath(__file__)).parents[2]
_resolved_roots: dict = {}


def _prefix(path: str) -> str:
    return os.path.normcase(os.path.normpath(path)).rstrip("\\/") + os.sep


def _root_aliases(root: Path) -> List[tuple]:
    """``(prefix, root-relative part)`` for every spelling under which a
    module of *root* can be loaded: the root as given, as resolved (once per
    root), as this module was imported, and each ``sys.path`` entry beneath
    one of those (``<root>/backend``, which the venv relaunch adds).
    Normalised for comparison (``normcase``); string work only -- resolving
    each ``sys.path`` entry per call cost seconds in a busy kernel."""
    import sys
    resolved = _resolved_roots.get(str(root))
    if resolved is None:
        try:
            resolved = _resolved_roots[str(root)] = str(root.resolve())
        except OSError:
            resolved = str(root)
    spellings = {_prefix(str(root)), _prefix(resolved)}
    if _prefix(str(REPO_ROOT)) in spellings:
        spellings.add(_prefix(str(_IMPORTED_ROOT)))
    aliases = {spelling: "" for spelling in spellings}
    for entry in sys.path:
        if not entry:
            continue
        key = _prefix(os.path.abspath(entry) if not os.path.isabs(entry) else entry)
        for spelling in spellings:
            if key.startswith(spelling) and key != spelling:
                aliases[key] = key[len(spelling):].replace(os.sep, "/")
                break
    return sorted(aliases.items(), key=lambda kv: len(kv[0]), reverse=True)


# -- the daemon side ------------------------------------------------------------
def loaded_sources(root: Path = REPO_ROOT) -> List[str]:
    """Repo-relative paths of the Python sources this process has loaded.

    Classified by STRING against the root's spellings (``_root_aliases``,
    which resolves a few dozen paths once), never by resolving each module's
    file. Resolving thousands of module paths in a kernel with ~80 busy
    threads cost one GIL hand-back per filesystem call: the status reply
    took 26 s, the launcher gave up on it, and a --restart skipped the
    graceful handover it depends on (2026-10-16 01:22)."""
    import sys
    aliases = _root_aliases(root)
    seen = set()
    for module in list(sys.modules.values()):
        path = getattr(module, "__file__", None)
        if not (path and path.endswith(".py")):
            continue
        # A module's __file__ is absolute; normpath is string work. (abspath
        # asks the OS -- GetFullPathNameW on Windows -- which is one GIL
        # hand-back per module again.)
        absolute = os.path.normpath(path if os.path.isabs(path) else os.path.abspath(path))
        key = os.path.normcase(absolute)
        for prefix, sub in aliases:
            if key.startswith(prefix):
                seen.add(sub + absolute[len(prefix):].replace(os.sep, "/"))
                break
    return sorted(seen)


def code_identity(root: Path = REPO_ROOT) -> dict:
    """What this process runs: answered in the supervisor status response --
    its sources AND the configuration it applied (``config``: a changed
    ``.env`` is as stale as a changed module)."""
    from backend.core.env_bootstrap import loaded_config_files
    return {
        "root": str(root),
        "pid": os.getpid(),
        "started_at": _process_started_at(os.getpid()),
        "sources": loaded_sources(root),
        "config": loaded_config_files(),
    }


# -- the launcher side ----------------------------------------------------------
def _is_test_file(rel: str) -> bool:
    name = Path(rel).name
    return name.startswith("test_") or name.endswith("_test.py") or name == "conftest.py"


def _never_imported_dir(name: str) -> bool:
    """Directories that are never import roots for the kernel: hidden ones
    (.git, .github, .venv ...), bytecode caches and npm trees."""
    return name.startswith(".") or name in ("__pycache__", "node_modules")


def _git_sources(root: Path) -> Optional[List[str]]:
    """Tracked .py files, or None when git cannot answer (not on PATH -- the
    usual case in a plain Windows PowerShell -- or not a checkout)."""
    git = shutil.which("git")
    if not git:
        return None
    try:
        out = subprocess.run(
            [git, "ls-files", "-z", "--", "*.py"], cwd=str(root),
            capture_output=True, timeout=_query_timeout_s() * 4,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("[Handover] git ls-files failed: %s", exc)
        return None
    if out.returncode != 0:
        return None
    return [n for n in out.stdout.decode("utf-8", "replace").split("\0") if n]


def _walked_sources(root: Path) -> List[str]:
    """Every .py file in the checkout, without git, never entering a
    directory the kernel cannot import from (nor a virtualenv, marked by
    its pyvenv.cfg)."""
    found = []
    for here, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs
                   if not _never_imported_dir(d)
                   and not os.path.exists(os.path.join(here, d, "pyvenv.cfg"))]
        rel_here = Path(here).relative_to(root)
        found.extend((rel_here / f).as_posix() for f in files if f.endswith(".py"))
    return found


def _tracked_sources(root: Path) -> List[str]:
    """Sources a daemon without a code identity can have loaded: the
    checkout's .py files (git's list when git can answer, else the tree
    itself) that are not pytest's -- a kernel never imports its test suite."""
    names = _git_sources(root)
    if names is None:
        names = _walked_sources(root)
    return [n for n in names
            if not _is_test_file(n)
            and not any(_never_imported_dir(part) for part in Path(n).parts[:-1])]


def _query(sock_path: Path, request: dict, answer_type: Optional[str] = None) -> Optional[dict]:
    """One request over a path-addressed socket; the first matching reply.

    The supervisor stream interleaves log events with replies, so a reply is
    recognised by ``answer_type``; the kernel command socket answers once.

    How long to wait is the daemon's to show, not a fixed guess: a peer that
    keeps talking is alive and may be busy (a booting kernel answered status
    in 14.7 s; the old fixed 5 s made the launch attach to a stale kernel,
    2026-10-15). The wait ends when the peer has been SILENT for
    ``JARVIS_DAEMON_QUERY_TIMEOUT_S``, or has talked without answering for
    the handover's accept window (``JARVIS_DAEMON_HANDOVER_ACCEPT_S``).
    """
    from backend.core.portable_ipc import connect_unix_sync
    quiet_limit = _query_timeout_s()
    started = time.monotonic()
    budget = max(quiet_limit, accept_s())
    try:
        sock = connect_unix_sync(str(sock_path), timeout=quiet_limit)
    except (OSError, ValueError):
        return None
    try:
        sock.sendall((json.dumps(request) + "\n").encode())
        buf = b""
        last_heard = time.monotonic()
        while True:
            now = time.monotonic()
            quiet_left = quiet_limit - (now - last_heard)
            budget_left = budget - (now - started)
            if quiet_left <= 0 or budget_left <= 0:
                return None
            sock.settimeout(max(0.05, min(quiet_left, budget_left)))
            try:
                chunk = sock.recv(65536)
            except socket.timeout:
                continue  # the loop re-checks both limits
            if not chunk:
                return None
            last_heard = time.monotonic()
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                try:
                    reply = json.loads(line)
                except ValueError:
                    continue
                if answer_type is None or reply.get("type") == answer_type:
                    return reply
    except OSError:
        return None
    finally:
        sock.close()
    return None


def _send(sock_path: Path, request: dict) -> bool:
    """Fire one request that expects no reply."""
    from backend.core.portable_ipc import connect_unix_sync
    try:
        sock = connect_unix_sync(str(sock_path), timeout=_query_timeout_s())
    except (OSError, ValueError):
        return False
    try:
        sock.sendall((json.dumps(request) + "\n").encode())
        return True
    except OSError:
        return False
    finally:
        sock.close()


@dataclass
class Staleness:
    pid: int
    started_at: float
    changed: List[str] = field(default_factory=list)
    other_root: Optional[str] = None
    what: str = "kernel"
    #: Configuration files it applied that changed (or went) since it started.
    config: List[str] = field(default_factory=list)

    def describe(self, shown: int = 3) -> str:
        when = time.strftime("%H:%M:%S", time.localtime(self.started_at))
        if self.other_root:
            return f"the running {self.what} (PID {self.pid}, started {when}) runs from {self.other_root}"
        said = []
        if self.changed:
            names = ", ".join(self.changed[:shown])
            more = f" and {len(self.changed) - shown} more" if len(self.changed) > shown else ""
            said.append(f"{len(self.changed)} changed source file(s): {names}{more}")
        if self.config:
            said.append(f"changed settings ({', '.join(self.config)})")
        return f"the running {self.what} (PID {self.pid}, started {when}) predates " + " and ".join(said)


def judge_staleness(pid: int, code: dict, root: Path, *, expected_root: Optional[Path] = None,
                    what: str = "kernel") -> Optional[Staleness]:
    """Is process *pid* running code the checkout *root* no longer has?

    *code* is the process's own code identity (``code_identity``: started_at,
    root, sources), possibly empty for a process from before the protocol;
    its sources are then *root*'s tracked files. None when it runs this
    checkout's code -- or cannot say when it started (then adopting it is
    the only safe answer). With *expected_root*, a process running from
    another checkout is stale too.
    """
    started = code.get("started_at") or _process_started_at(pid)
    if not started:
        return None
    if expected_root is not None and code.get("root")             and Path(code["root"]).resolve() != expected_root.resolve():
        return Staleness(pid, started, other_root=code["root"], what=what)
    sources = code.get("sources") or _tracked_sources(root)
    changed = []
    for rel in sources:
        try:
            if (root / rel).stat().st_mtime > started:
                changed.append(rel)
        except OSError:
            changed.append(rel)          # gone from the checkout
    changed.sort(key=lambda rel: _mtime(root / rel), reverse=True)
    # The configuration it applied, judged the same way: a value changed in
    # its .env after it started is a setting it does not run with.
    config = []
    for named in _config_files(code, root):
        try:
            if named.stat().st_mtime > started:
                config.append(_shown(named, root))
        except OSError:
            config.append(_shown(named, root))   # gone: it runs with settings no file holds
    return Staleness(pid, started, changed, what=what, config=config) if changed or config else None


def _config_files(code: dict, root: Path) -> List[Path]:
    """The configuration files a process reported it applied (``code["config"]``:
    absolute, or relative to its checkout)."""
    files = []
    for raw in code.get("config") or ():
        if isinstance(raw, str) and raw.strip():
            path = Path(raw)
            files.append(path if path.is_absolute() else root / path)
    return files


def _shown(path: Path, root: Path) -> str:
    """*path* as the operator reads it: relative to the checkout when inside it."""
    try:
        return str(path.resolve().relative_to(root.resolve()))
    except (ValueError, OSError):
        return str(path)


def daemon_status(stream_sock: Path) -> Optional[dict]:
    """The live daemon's status response (pid, and its code identity when it
    is new enough to report one), or None when nothing answers."""
    return _query(stream_sock, {"cmd": "status"}, answer_type="status_response")


@dataclass
class DaemonVerdict:
    """What a launch found running: the kernel, when it started, how many of
    its sources were compared with this checkout, and whether any is newer
    (``stale``). ``started_at`` None: it could not say, so whether it runs
    this checkout's code is unknown -- never reported as current."""

    pid: int
    started_at: Optional[float]
    sources_checked: int
    stale: Optional[Staleness]

    def describe(self) -> str:
        """One line for the operator: stale, current, or unknown -- and how to restart."""
        if self.stale is not None:
            return self.stale.describe()
        if self.started_at is None:
            return (f"the running kernel (PID {self.pid}) cannot say when it started, so whether it runs "
                    f"this checkout's code is unknown -- `{restart_command()}` loads it for certain")
        when = time.strftime("%H:%M:%S", time.localtime(self.started_at))
        return (f"the running kernel (PID {self.pid}, started {when}) runs this checkout's code "
                f"({self.sources_checked} source files checked) -- `{restart_command()}` restarts it")


def restart_command(root: Path = REPO_ROOT) -> str:
    """What the operator types to restart the kernel from where they are."""
    script = root / "unified_supervisor.py"
    try:
        shown = os.path.relpath(script)
        shown = shown if not shown.startswith("..") else str(script)
    except ValueError:
        shown = str(script)
    return f"python3 {shlex.quote(shown)} --restart"


def assess_running_daemon(stream_sock: Path, root: Path = REPO_ROOT) -> Optional[DaemonVerdict]:
    """What the live daemon runs compared with this checkout, or None when no
    daemon answered with its pid."""
    status = daemon_status(stream_sock)
    if not status or not status.get("pid"):
        return None
    pid, code = int(status["pid"]), status.get("code") or {}
    stale = judge_staleness(pid, code, root, expected_root=root)
    started = code.get("started_at") or _process_started_at(pid)
    checked = len(code.get("sources") or ()) if code.get("sources") else (len(_tracked_sources(root)) if started else 0)
    return DaemonVerdict(pid, float(started) if started else None, checked, stale)


def running_daemon_staleness(stream_sock: Path, root: Path = REPO_ROOT) -> Optional[Staleness]:
    """Staleness of the live daemon, or None when it runs this checkout's code
    (or cannot say who it is -- then attaching is the only safe answer)."""
    verdict = assess_running_daemon(stream_sock, root)
    return verdict.stale if verdict is not None else None


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return float("inf")


# -- the handover ---------------------------------------------------------------
# States a kernel's ``status`` reports once it has begun to stop
# (unified_supervisor.KernelState): from here on it is draining, not refusing.
STOPPING_STATES = frozenset({"shutting_down", "stopped", "failed"})


class HandoverStage(str, Enum):
    ASK = "ask"
    ACCEPT = "accept"
    DRAIN = "drain"
    TERMINATE = "terminate"
    GONE = "gone"


@dataclass
class KernelReading:
    """One look at the kernel being handed over: the OS's view of its process
    and, when its command socket answered, its own view of itself."""
    alive: bool
    answered: bool = False
    state: Optional[str] = None
    budget_s: Optional[float] = None

    @property
    def stopping(self) -> bool:
        return self.state in STOPPING_STATES


def _process_watch(pid: int) -> Callable[[], bool]:
    """Is *pid* still the process it was when the handover began? Judged by
    PID AND start time (a recycled PID is not the kernel), with no psutil
    required -- the launcher runs on an interpreter that may not have it."""
    from backend.core.process_identity import is_same_process, pid_alive
    started_at = _process_started_at(pid)

    def alive() -> bool:
        same = is_same_process(pid, started_at)
        return pid_alive(pid) if same is None else same

    return alive


def _read_kernel(kernel_sock: Path, alive: Callable[[], bool]) -> KernelReading:
    """BLOCKING: the process check, then -- while it lives -- its status."""
    if not alive():
        return KernelReading(alive=False)
    reply = _query(kernel_sock, {"command": "status"})
    result = (reply or {}).get("result") if (reply or {}).get("success") else None
    if not isinstance(result, dict):
        return KernelReading(alive=alive())
    shutdown = result.get("shutdown") if isinstance(result.get("shutdown"), dict) else {}
    budget = shutdown.get("budget_s")
    return KernelReading(
        alive=alive(), answered=True, state=result.get("state"),
        budget_s=float(budget) if isinstance(budget, (int, float)) and budget > 0 else None,
    )


async def hand_over(
    pid: int,
    kernel_sock: Path,
    stream_sock: Path,
    say: Callable[[str], None] = print,
    ceiling_s: Optional[float] = None,
    show: bool = True,
) -> bool:
    """Shut the daemon ``pid`` down and wait until it is gone. True when it is.

    ASK -> ACCEPT -> DRAIN -> TERMINATE (module doc). Every stage has a
    deadline, so the whole handover is bounded by ``accept_s()`` + the
    kernel's shutdown budget + ``kill_grace_s()`` however long the kernel
    keeps talking. *ceiling_s*, for a caller that is itself bounded (the
    startup-lock takeover), caps the total and escalates early. *show*
    streams the kernel's shutdown to this terminal while it lasts (display
    only: nothing here is decided by what the stream says or when it stops).
    """
    from backend.core.process_identity import kill_process_tree
    from backend.core.supervisor_ipc import SupervisorIPC

    alive = _process_watch(pid)
    if not alive():
        return True                 # nothing to hand over: never ask a PID that left
    started = time.monotonic()
    poll = settle_poll_s()

    def until(stage_s: float) -> float:
        end = time.monotonic() + stage_s
        return end if ceiling_s is None else min(end, started + ceiling_s)

    def took() -> str:
        return f"{time.monotonic() - started:.1f}s"

    relay: Optional[asyncio.Task] = None
    if show:
        relay = asyncio.ensure_future(SupervisorIPC().relay(stop_when=lambda: not alive()))
    stage = HandoverStage.ASK
    try:
        # ASK -- the reply is bounded by _query's own accept-window budget.
        asked = await asyncio.to_thread(_query, kernel_sock, {"command": "shutdown"})
        acknowledged = bool((asked or {}).get("success"))
        if not acknowledged:
            # The command socket is not up yet (early boot) or refused: the
            # supervisor stream carries a shutdown request of its own.
            await asyncio.to_thread(_send, stream_sock, {"cmd": "shutdown"})
            say("[JARVIS] Kernel command socket did not acknowledge; asked over the stream.")

        # ACCEPT -- the kernel must report that it is stopping. A command
        # socket that answered and then went away is the same report: only
        # the kernel's cleanup closes it.
        stage = HandoverStage.ACCEPT
        deadline = until(accept_s())
        answered_before = acknowledged
        budget: Optional[float] = None
        while True:
            reading = await asyncio.to_thread(_read_kernel, kernel_sock, alive)
            if not reading.alive:
                stage = HandoverStage.GONE
                break
            budget = reading.budget_s or budget
            if reading.stopping or (answered_before and not reading.answered):
                say(f"[JARVIS] Kernel PID {pid} is shutting down ({took()}).")
                stage = HandoverStage.DRAIN
                break
            answered_before = answered_before or reading.answered
            if time.monotonic() >= deadline:
                say(f"[JARVIS] Kernel PID {pid} acknowledged nothing for {accept_s():.0f}s "
                    f"(state: {reading.state or 'no answer'}) - terminating its process tree.")
                stage = HandoverStage.TERMINATE
                break
            await asyncio.sleep(poll)

        # DRAIN -- by the budget the kernel itself reported.
        if stage is HandoverStage.DRAIN:
            budget = budget or shutdown_budget_s()
            deadline = until(budget)
            while alive() and time.monotonic() < deadline:
                await asyncio.sleep(poll)
            if alive():
                say(f"[JARVIS] Kernel PID {pid} was still shutting down after its "
                    f"{budget:.0f}s budget ({took()}) - terminating its process tree.")
                stage = HandoverStage.TERMINATE
            else:
                stage = HandoverStage.GONE

        # TERMINATE -- terminate the tree, force-kill what outlives the grace.
        if stage is HandoverStage.TERMINATE and alive():
            await asyncio.to_thread(kill_process_tree, pid, kill_grace_s())
        gone = not alive()
        if not gone:
            say(f"[JARVIS] Kernel PID {pid} survived termination ({took()}).")
        return gone
    finally:
        if relay is not None and not relay.done():
            relay.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await relay


# ---------------------------------------------------------------------------
# The terminal that ran --restart owns the kernel it started (S4, 2026-11-27)
# ---------------------------------------------------------------------------
# The restart runner ran in its own session and ignored every signal, and the
# terminal only watched: Ctrl+C detached, closing the terminal did nothing, so
# the kernel could only be stopped with --shutdown. Now the runner forwards
# what it is sent to the kernel, the kernel ends when its runner is gone, and
# the viewer that ran --restart asks the runner to stop it. A viewer that only
# attached still just detaches.

#: The runner a viewer owns, as ``<pid>:<start time>`` (set by --restart for its viewer).
OWNED_RUNNER_ENV = "JARVIS_OWNED_RESTART_RUNNER"
#: Set by the runner for the kernel it starts (``brainstem.parent_watch``'s variable).
PARENT_ENV = "JARVIS_PARENT_PID"
#: The parent watch's grace (``brainstem.parent_watch``): how long graceful shutdown gets.
PARENT_GRACE_ENV = "JARVIS_PARENT_WATCH_GRACE_S"


def runner_identity(pid: int) -> Optional[str]:
    """``<pid>:<start time>`` of the live process *pid*, or None."""
    started = _process_started_at(pid)
    return None if started is None else f"{int(pid)}:{started!r}"


def runner_bound(env: Dict[str, str], runner_pid: int) -> Dict[str, str]:
    """*env* for the kernel the runner *runner_pid* starts: the kernel watches
    the runner (``brainstem.parent_watch``), with the kernel's own shutdown
    budget, and what it must end, as its grace -- never a shorter one, which
    would leave its children behind."""
    out = dict(env)
    out[PARENT_ENV] = str(int(runner_pid))
    out.setdefault(PARENT_GRACE_ENV, str(shutdown_budget_s() + kill_grace_s()))
    return out


def watch_runner() -> Optional[object]:
    """In a kernel started by the restart runner: end when the runner is gone
    (SIGTERM, the kernel's own graceful shutdown; a hard exit only after the
    grace). The variable is then removed, so no child of the kernel takes the
    runner for its own parent. The watch, or None. NEVER raises."""
    if not os.environ.get(PARENT_ENV, "").strip():
        return None
    try:
        from brainstem.parent_watch import install
        return install()
    except Exception as exc:  # noqa: BLE001 -- the kernel still runs; --shutdown still stops it
        logger.warning("[DaemonHandover] the restart runner is not watched: %s", exc)
        return None
    finally:
        os.environ.pop(PARENT_ENV, None)


def owned_runner() -> Optional[int]:
    """The restart runner this viewer owns (``OWNED_RUNNER_ENV``) while it is
    still that very process (pid and start time), else None."""
    raw = os.environ.get(OWNED_RUNNER_ENV, "").strip()
    pid_text, _, started_text = raw.partition(":")
    try:
        pid, started = int(pid_text), float(started_text)
    except ValueError:
        return None
    from backend.core.process_identity import is_same_process
    return pid if is_same_process(pid, started) else None


def ask_owned_kernel_to_stop(sig: int) -> Optional[int]:
    """Send *sig* to the restart runner this viewer owns (it forwards it to the
    kernel). The runner's pid, or None when there is none -- this viewer only
    attached, or the runner is gone. NEVER raises."""
    pid = owned_runner()
    if pid is None:
        return None
    try:
        os.kill(pid, sig)
        return pid
    except OSError:
        return None


__all__ = [
    "HandoverStage", "KERNEL_LOCK_PATH", "KERNEL_SOCKET_PATH", "KernelReading", "REPO_ROOT",
    "RESTART_RECORD_PATH", "STOPPING_STATES", "Staleness", "accept_s", "kill_grace_s",
    "shutdown_budget_s", "OWNED_RUNNER_ENV", "ask_owned_kernel_to_stop", "owned_runner", "runner_bound",
    "runner_identity", "watch_runner",
    "await_daemon", "clear_restart", "code_identity", "daemon_live", "pending_restart",
    "record_restart", "settle_poll_s", "settle_restart", "successor_expected",
    "daemon_status", "hand_over", "judge_staleness", "kernel_holder",
    "loaded_sources", "running_daemon_staleness", "stale_policy",
]

"""Process-session ownership — a spawned tool's descendants die with it.

## What this exists for

On 2026-09-20 a Sentinel soak asked the model to test a 43-line launcher
script. Importing it started a JARVIS backend on port 8010 and then ran
``tail -f``. ``pytest-timeout`` hard-exited pytest at the per-test cap — and
the server and the ``tail`` lived on, re-parented to init. Thirty-five minutes
later the host carried one rogue backend server and fifteen orphaned tails,
two or three more per retry.

Every spawn site had a partial idea of cleanup, and the partial ideas shared a
blind spot:

  * ``test_subprocess_helper`` isolates a session and ``killpg``s it — on
    timeout, cancellation and drain failure. Not when pytest exits BY ITSELF,
    which is exactly what a ``pytest-timeout`` kill looks like from outside.
  * ``BackgroundMonitor`` (the streaming path production actually uses) never
    isolated a session at all, and only ever signalled the leader.
  * ``TestRunner``'s legacy path: same.

The rule that was missing is about OWNERSHIP, not about timeouts: **whoever
creates a session reaps it when the run ends, however the run ended.** A
leader that exited cleanly can still have left a group behind.

## Why a reap is not just ``os.killpg``

Once the leader is gone and its group is EMPTY, the kernel may recycle that
pid — and ``killpg`` on a recycled id signals a stranger's process group. So
the group is enumerated first (``/proc``, matching BOTH process-group and
session id against the leader's pid — the pair ``start_new_session`` creates),
and a signal is sent only when survivors are actually present. A group that
still has members cannot have its id recycled, so a non-empty enumeration is
also the proof that the signal is aimed at the right group.

Where ``/proc`` is unavailable the enumeration is unknowable, and the reap
falls back to signalling only while the leader is still alive — the one case
in which the id is certainly still ours.

A descendant that calls ``setsid`` itself leaves the session and is beyond
this primitive; containing that takes a cgroup, not a signal. NEVER raises.
"""

from __future__ import annotations

try:
    from backend.core.state_dirs import get as _state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core.state_dirs import get as _state_dirs  # type: ignore[no-redef]
import asyncio
import logging
import os
import shutil
import signal
import stat
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Sequence, Set, Tuple

logger = logging.getLogger(__name__)

_PROC = Path("/proc")


def _stat_ids(pid_dir: Path) -> Optional[Tuple[int, int, str]]:
    """``(pgrp, session, state)`` from ``/proc/<pid>/stat``, or ``None``.

    The command name (field 2) is parenthesised and may itself contain spaces
    and parentheses, so fields are counted from the LAST ``)``.
    """
    try:
        raw = (pid_dir / "stat").read_text(errors="replace")
        tail = raw[raw.rindex(")") + 2:].split()
        # after the name: state ppid pgrp session ...
        return int(tail[2]), int(tail[3]), tail[0]
    except (OSError, ValueError, IndexError):
        return None


def session_survivors(leader_pid: int) -> Optional[Tuple[int, ...]]:
    """Live members of the session *leader_pid* created, excluding the leader.

    ``None`` means "cannot tell" (no ``/proc``) — distinct from ``()``, which
    is a positive statement that nobody is left. Zombies are not survivors:
    they hold no resources and are not ours to reap.
    """
    try:
        if leader_pid <= 1 or not _PROC.is_dir():
            return None
        found = []
        for entry in _PROC.iterdir():
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            if pid == leader_pid:
                continue
            ids = _stat_ids(entry)
            if ids is None:
                continue
            pgrp, session, state = ids
            if pgrp == leader_pid and session == leader_pid and state != "Z":
                found.append(pid)
        return tuple(sorted(found))
    except OSError:
        return None


def _leader_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def reap_session(leader_pid: int, *, owner: str = "") -> Tuple[int, ...]:
    """SIGKILL whatever is left of the session *leader_pid* leads.

    Call it when a run ENDS — every ending, not only the unhappy ones. Returns
    the survivors that were present (``()`` when the group was already empty),
    so a caller can report a leak instead of silently absorbing it.
    """
    try:
        pid = int(leader_pid)
        if pid <= 1:
            return ()
        try:
            if pid == os.getpgrp():
                # Not a session we created: the child shares OUR group, and
                # signalling it would be suicide.
                return ()
        except OSError:
            return ()

        survivors = session_survivors(pid)
        if survivors is None:
            # Cannot enumerate. The id is provably ours only while the leader
            # still holds it.
            if not _leader_alive(pid):
                return ()
            survivors = ()
        elif not survivors and not _leader_alive(pid):
            return ()  # empty group: nothing to do, and the id may be recycled

        try:
            os.killpg(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        if survivors:
            logger.warning(
                "[ProcessSession] %s left %d descendant(s) behind (pids=%s) — "
                "reaped. A tool that outlives its run is a leak, whatever its "
                "exit code said.",
                owner or "run", len(survivors), list(survivors)[:12],
            )
        return survivors
    except Exception:  # noqa: BLE001 — cleanup must never fail the run it follows
        logger.debug("[ProcessSession] reap degraded", exc_info=True)
        return ()


def dump_stacks(leader_pid: int) -> bool:
    """Ask a run we are about to kill where it is stuck. NEVER raises.

    ``SIGABRT`` to the leader: pytest enables ``faulthandler`` at configure
    time, so the process writes every thread's stack to its (captured) stderr
    and then dies. That is the only stack a hang killed at the WALL cap can
    leave -- per-test ``pytest-timeout`` never arms during collection, and
    ``reap_session``'s SIGKILL prints nothing. A process without faulthandler
    simply dies, which is what the caller was about to do anyway.

    Sent only while the leader provably holds the id (alive, not our own
    group) -- the same guard ``reap_session`` uses. Returns whether it was sent.
    """
    try:
        pid = int(leader_pid)
        if pid <= 1 or pid == os.getpgrp() or not _leader_alive(pid):
            return False
        # A contained run's leader is the namespace wrapper, which has no
        # faulthandler and whose death takes the payload with it unprinted.
        os.kill(_payload_pid(pid), signal.SIGABRT)
        return True
    except Exception:  # noqa: BLE001
        return False


# ---------------------------------------------------------------------------
# Live sessions — so pressure can end them, and the ending is not misread
# ---------------------------------------------------------------------------

_live_lock = threading.Lock()
_live: Dict[int, str] = {}
_shed: Set[int] = set()


def register_session(leader_pid: int, owner: str = "") -> None:
    """Note a session this process created, for as long as it runs."""
    try:
        with _live_lock:
            _live[int(leader_pid)] = str(owner or "")
    except Exception:  # noqa: BLE001
        pass


def unregister_session(leader_pid: int) -> None:
    try:
        with _live_lock:
            _live.pop(int(leader_pid), None)
    except Exception:  # noqa: BLE001
        pass


def shed_live_sessions(reason: str = "") -> Tuple[int, ...]:
    """End every live session NOW and remember that WE ended it.

    The remembering is the point. A run that dies under ``SIGKILL`` leaves no
    report and an exit code of -9, which downstream reads as an ordinary test
    failure: the model is told its code was wrong and the lesson is recorded.
    ``was_shed`` lets the runner file it where it belongs — infrastructure.
    """
    with _live_lock:
        victims = dict(_live)
    ended = []
    for pid, owner in victims.items():
        with _live_lock:
            _shed.add(pid)
        try:
            os.killpg(pid, signal.SIGKILL)
            ended.append(pid)
        except (ProcessLookupError, PermissionError):
            pass
        except Exception:  # noqa: BLE001
            logger.debug("[ProcessSession] shed degraded pid=%s", pid, exc_info=True)
    if ended:
        logger.warning(
            "[ProcessSession] SHED %d live session(s) (%s): %s",
            len(ended), reason or "memory pressure", ended[:12],
        )
    return tuple(ended)


def was_shed(leader_pid: int) -> bool:
    """Whether *leader_pid* was ended by :func:`shed_live_sessions`. Consumes
    the mark — it is asked once, by whoever is classifying that run."""
    try:
        with _live_lock:
            if int(leader_pid) in _shed:
                _shed.discard(int(leader_pid))
                return True
    except Exception:  # noqa: BLE001
        pass
    return False


# ---------------------------------------------------------------------------
# Session memory budgets — a test that boots the application dies alone
# ---------------------------------------------------------------------------
#
# bt-2026-09-21-225249: the daemon's tree sat at 2.8 GB for 35 minutes, then
# three candidate tests of `jarvis_reload_manager.py` — a module whose job is
# to launch JARVIS — each started a REAL backend inside its sandbox, and 45 s
# later the tree was at 36.9 GB. The daemon's own watchdog caps the WHOLE tree
# and did the only thing it can: stop the daemon. Gracefully, before the host
# felt it — but the soak was over, on the strength of one bad test.
#
# The unit that should die is the SESSION. Each pytest run already owns one
# (start_new_session=True), so its members are enumerable and its memory is
# a sum over them. The budget is not a number written here: it is the daemon
# cap the harness already derives, shared out across the sessions alive at
# that moment. One session gets the whole headroom; three share it. A session
# that exceeds its share is ended and the fact is remembered, so TestRunner
# files the run as what it was — the candidate's failure, with the reason in
# its output — rather than as a timeout nobody can learn from.

_ENV_BUDGET_FLOOR_MB = "JARVIS_SESSION_BUDGET_FLOOR_MB"
_ENV_BUDGET_POLL_FLOOR_S = "JARVIS_SESSION_BUDGET_POLL_FLOOR_S"

_budget_lock = threading.Lock()
_tree_cap_mb: float = 0.0
_tree_poll_base_s: float = 0.0
_over_budget: Dict[int, Tuple[float, float]] = {}
_budget_thread: Optional[threading.Thread] = None
_budget_stop = threading.Event()


def _env_float(name: str, default: float, minimum: float) -> float:
    try:
        value = float(os.environ.get(name, "") or default)
        return value if value >= minimum else default
    except (TypeError, ValueError):
        return default


def _rss_kb(pid: int) -> int:
    try:
        for line in (Path("/proc") / str(pid) / "status").read_text(errors="replace").splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return 0


def _tree_and_sessions_rss_kb(leaders: Sequence[int]) -> Tuple[int, Dict[int, int]]:
    """One /proc walk: total RSS of this process's tree, and per-session RSS.
    'Tree' here is every process whose session id belongs to one of ours or
    to this process itself — the same population the daemon cap measures."""
    mine = os.getsid(0)
    wanted = {int(pid): 0 for pid in leaders}
    total = 0
    try:
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            ids = _stat_ids(entry)
            if ids is None:
                continue
            _pgrp, session, state = ids
            if state == "Z":
                continue
            if session in wanted:
                rss = _rss_kb(pid)
                wanted[session] += rss
                total += rss
            elif session == mine:
                total += _rss_kb(pid)
    except OSError:
        pass
    return total, wanted


def session_budget_mb(tree_rss_mb: float, live_sessions: int) -> float:
    """What ONE session may use right now: the headroom under the daemon
    cap, shared equally among the sessions alive. Adaptive by construction —
    it moves with the daemon's own footprint and with concurrency. A floor
    (env) keeps a crowded moment from starving every session to nothing."""
    with _budget_lock:
        cap = _tree_cap_mb
    if cap <= 0:
        return float("inf")
    headroom = max(0.0, cap - tree_rss_mb)
    share = headroom / max(1, int(live_sessions))
    return max(share, _env_float(_ENV_BUDGET_FLOOR_MB, 512.0, 1.0))


def _budget_tick() -> None:
    with _live_lock:
        leaders = list(_live)
    if not leaders:
        return
    total_kb, per_session = _tree_and_sessions_rss_kb(leaders)
    sessions_kb = sum(per_session.values())
    # Headroom is judged against the tree WITHOUT the sessions, so a session's
    # own growth does not shrink the budget it is measured against.
    base_mb = (total_kb - sessions_kb) / 1024.0
    budget = session_budget_mb(base_mb, len(leaders))
    for leader, kb in per_session.items():
        used = kb / 1024.0
        if used <= budget:
            continue
        with _live_lock:
            owner = _live.get(leader, "")
            _shed.discard(leader)  # this is NOT a pressure shed
        with _budget_lock:
            _over_budget[leader] = (used, budget)
        logger.warning(
            "[ProcessSession] session %s (%s) used %.0f MB against a %.0f MB "
            "budget (daemon cap %.0f MB, %d live session(s)) — ended. The "
            "candidate under test spawned more than its share of the machine.",
            leader, owner or "?", used, budget, _tree_cap_mb, len(leaders),
        )
        reap_session(leader, owner=owner or "session-budget")


def _budget_interval_s(tree_rss_mb: float) -> float:
    """Poll faster as the tree approaches the cap. The daemon watchdog's own
    15 s interval slept through a 34 GB jump; the floor is seconds."""
    with _budget_lock:
        cap, base = _tree_cap_mb, _tree_poll_base_s
    floor = _env_float(_ENV_BUDGET_POLL_FLOOR_S, 1.0, 0.1)
    if cap <= 0 or base <= floor:
        return max(floor, base)
    headroom = max(0.0, min(1.0, (cap - tree_rss_mb) / cap))
    return floor + (base - floor) * headroom


def _budget_loop() -> None:
    while not _budget_stop.is_set():
        try:
            _budget_tick()
            with _live_lock:
                leaders = list(_live)
            total_kb, _ = _tree_and_sessions_rss_kb(leaders) if leaders else (0, {})
            wait = _budget_interval_s(total_kb / 1024.0)
        except Exception:  # noqa: BLE001 — a gauge never dies
            logger.debug("[ProcessSession] budget tick degraded", exc_info=True)
            wait = 5.0
        _budget_stop.wait(wait)


def configure_tree_budget(cap_mb: float, poll_base_s: float) -> bool:
    """Arm session budgets against the daemon's tree cap. Called by whoever
    arms the daemon watchdog, with the SAME cap, so there is one number.
    Idempotent. ``cap_mb <= 0`` disarms."""
    global _budget_thread, _tree_cap_mb, _tree_poll_base_s
    with _budget_lock:
        _tree_cap_mb = float(cap_mb or 0.0)
        _tree_poll_base_s = float(poll_base_s or 0.0)
        armed = _tree_cap_mb > 0
    if not armed or not Path("/proc").is_dir():
        return False
    if _budget_thread is None or not _budget_thread.is_alive():
        _budget_stop.clear()
        _budget_thread = threading.Thread(
            target=_budget_loop, name="session-budget", daemon=True,
        )
        _budget_thread.start()
    logger.warning(
        "[ProcessSession] session memory budgets ARMED — each test session may "
        "use its share of the %.0f MB headroom; one that exceeds it is ended alone",
        _tree_cap_mb,
    )
    return True


def over_budget(leader_pid: int) -> Optional[Tuple[float, float]]:
    """``(used_mb, budget_mb)`` if *leader_pid* was ended for exceeding its
    budget, else ``None``. Consumes the mark."""
    with _budget_lock:
        return _over_budget.pop(int(leader_pid), None)


def reset_budget_for_tests() -> None:
    global _budget_thread
    _budget_stop.set()
    with _budget_lock:
        _over_budget.clear()
    _budget_thread = None


async def leader_exited(proc: "asyncio.subprocess.Process") -> None:
    """Return when *proc* — the LEADER — has exited. Not when its pipes close.

    ``await proc.wait()`` looks like this and is not. In CPython 3.11 asyncio
    wakes ``wait()`` callers from ``_call_connection_lost``, which runs only
    once EVERY pipe is disconnected — and a pipe is disconnected only when
    every holder of its write end is gone. A descendant that inherited stdout
    therefore blocks ``wait()`` on a leader that died long ago (measured:
    ``returncode == 0`` already visible on the transport, ``wait()`` pending
    six seconds later, and indefinitely). The thing a caller needs in order to
    clean up the descendants is thus withheld BY the descendants.

    A pidfd is the kernel's own statement of the fact: it becomes readable the
    instant the process exits, whatever else is still open. Event-driven via
    ``loop.add_reader`` — no polling. Where pidfds are unavailable (non-Linux,
    kernel < 5.3) this degrades to ``proc.wait()``, i.e. prior behaviour.
    NEVER raises.
    """
    try:
        if proc.returncode is not None:
            return
        opener = getattr(os, "pidfd_open", None)
        if opener is None:
            await proc.wait()
            return
        try:
            fd = opener(proc.pid)
        except ProcessLookupError:
            return  # already exited and reaped
        except OSError:
            await proc.wait()
            return
        loop = asyncio.get_running_loop()
        gone: "asyncio.Future[None]" = loop.create_future()

        def _on_exit() -> None:
            if not gone.done():
                gone.set_result(None)

        try:
            loop.add_reader(fd, _on_exit)
            try:
                await gone
            finally:
                loop.remove_reader(fd)
        finally:
            os.close(fd)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001
        logger.debug("[ProcessSession] leader-exit wait degraded", exc_info=True)


# ---------------------------------------------------------------------------
# Containment — candidate code cannot see, or signal, the daemon that runs it
# ---------------------------------------------------------------------------
#
# bt-2026-09-22-201845 was killed by its own candidate. The model wrote a test
# for ``backend/apply_performance_fixes.py``, which runs ``pkill -f jarvis`` --
# and every process on the host whose command line contains that word,
# including the daemon at ``/home/jarvis_svc/jarvis/...``, received SIGTERM in
# the second VALIDATE started. A session contains signals the run sends to
# ITSELF; it does nothing about signals the run sends to everyone else it can
# see, and a candidate runs as the daemon's own user.
#
# The candidate is therefore started in its own PID namespace: it sees only its
# own processes, so a pattern kill finds nothing of ours, and a pid it guesses
# names nothing outside. As a side effect the namespace closes the one gap the
# session docstring above concedes -- a descendant that calls ``setsid`` leaves
# the session, but it cannot leave the namespace, and the kernel kills every
# member when the namespace's init dies.
#
# The first process of a PID namespace is its init, and init is exempt from
# every signal it has no handler for -- measured: a group SIGTERM hung on a
# payload running as init, and a payload's own SIGKILL at itself was a no-op.
# So the payload never runs as init: a POSIX-sh init starts it as pid 2,
# forwards the terminating signals to it, and exits with its status (128+N for
# a signal death, the shell convention -- every seam here passes on rc == 0
# and classifies the rest from output and timeouts, never from the sign).
#
# Unprivileged: a user namespace maps the daemon's own uid/gid, so no root and
# no setuid helper. Where the kernel refuses (no user namespaces, a
# restrictive LSM, not Linux), the probe says so ONCE, loudly, and candidates
# run uncontained -- unless JARVIS_CANDIDATE_ISOLATION_REQUIRED is set, in
# which case the spawn is refused (PermissionError: every seam already treats
# a spawn it may not make as an infra failure, never as a verdict on the code).
#
# ## What else the namespace takes away (report item #2)
#
# Signals were the first thing a candidate turned on its host. They are not
# the only thing: run as the daemon's user, candidate code could also read
# every credential the daemon holds, reach the network, and write the ledgers
# the organism later reads as proof of what happened. The same spawn now
# takes all four away -- each one a PROPERTY the probe proves on this host,
# not a flag it trusts:
#
#   * ``pid``          -- the private PID namespace above;
#   * ``network``      -- a private network namespace: loopback only, so a
#                         test's own local server works and nothing beyond it
#                         (internet, LAN, J-Prime, Reactor) is reachable;
#   * ``evidence``     -- the organism's state roots (:func:`evidence_roots`)
#                         are mounted read-only, so a candidate cannot forge,
#                         truncate or delete what the organism later trusts;
#   * ``resources``    -- the run lives in its own kernel-enforced cgroup
#                         (:func:`_resource_prefix`): memory and swap capped at
#                         the grant the execution lock computes for this host,
#                         a task ceiling, and a CPU share below the daemon's,
#                         so no command can OOM the host or starve it;
#   * ``credentials``  -- credential stores (:func:`credential_paths`) and
#                         dotenv files are masked, and the environment is
#                         stripped of secrets (:func:`candidate_env`), so the
#                         run never holds a key -- not even one it could print
#                         into output a hosted model later reads.
#
# The layout is two user namespaces. The outer one maps the daemon's user to
# root, which is what may raise loopback and mount; the inner one maps it back,
# so the payload runs as the daemon's own uid with no capability at all and no
# way to undo a mount (a mount made in the outer namespace is locked against
# the inner one). Measured on util-linux 2.37 and 2.39.
#
# A host that can give the PID namespace but not the rest degrades to it,
# says what is missing, and -- when containment is required -- refuses.
# Containment is required when the operator says so, and by default whenever
# the organism may approve its own work (Sentinel mode): an unattended loop
# must never run code it cannot contain.

_ISOLATION_MARKER = "ov-candidate-init"

PID, NETWORK, EVIDENCE, CREDENTIALS = "pid", "network", "evidence", "credentials"
RESOURCES = "resources"
SEALED = frozenset({PID, NETWORK, EVIDENCE, CREDENTIALS, RESOURCES})

# pid 1 of the namespace. ``$@`` is the payload argv. ABRT is forwarded too:
# ``dump_stacks`` targets the payload directly, but a signal to the init must
# never become the payload's silent death. POSIX sh points a background job's
# stdin at /dev/null, and dash still does so for ``0<&0`` (measured) -- so
# stdin is handed over through a spare descriptor, closed in the payload.
_INIT_SCRIPT = (
    'exec 3<&0; "$@" <&3 3<&- & c=$!; exec 3<&-; '
    'for s in TERM INT HUP QUIT ABRT USR1 USR2; do '
    'trap "kill -$s $c 2>/dev/null" $s; done; '
    'while :; do wait $c; r=$?; kill -0 $c 2>/dev/null || exit $r; done'
)

# Raises loopback in the new network namespace: SIOCSIFFLAGS with IFF_UP |
# IFF_RUNNING, the kernel ABI ``ip link set lo up`` itself uses -- through the
# interpreter already running, so the host needs no iproute2.
_LOOPBACK_UP = (
    "import fcntl,socket,struct;"
    "fcntl.ioctl(socket.socket(),0x8914,struct.pack('16sH',b'lo',0x1|0x40))"
)

# Runs as root of the OUTER user namespace, in the new mount and network
# namespaces. ``$1..$4`` are the interpreter, ``unshare``, uid and gid; then
# the mount plan, one ``kind:path`` per argument, up to ``--``; then the init
# and the payload. Order matters: read-only roots, then the working directory
# made writable again if it lies inside one (an execution clone under a state
# root must stay writable to its own tests), then any root inside the working
# directory re-sealed, then the masks -- last, so no later bind uncovers one.
# Then the working directory is entered AGAIN: a process's cwd stays on the
# mount it started on, and a path relative to it never crosses a mount made
# since -- without the ``cd``, ``open(".jarvis/x", "w")`` from inside a sealed
# clone wrote straight through the seal (measured). A re-bind copies the
# read-only flag of the mount it comes from (util-linux 2.39+), so the reopen
# remounts it writable explicitly. Any failure exits 125 with a diagnostic: a
# sealed run that cannot be sealed does not run.
_SEAL_SCRIPT = r'''
py=$1 un=$2 u=$3 g=$4; shift 4
die() { echo "ov-candidate-seal: $*" >&2; exit 125; }
# The physical path, resolved HERE, in the sealed namespace, immediately
# before the mount that uses it: a symlink planted since the plan was made
# is followed to what it names now, and the candidate does not exist yet.
rp() { realpath -e -- "$1" 2>/dev/null || readlink -f -- "$1" 2>/dev/null || printf '%s' "$1"; }
"$py" -I -S -c "$OV_LOOPBACK_UP" || die "loopback"
NL='
'
here=$(pwd -P) || die "cwd"
ro= guard= mask= dotenv=$here
while [ $# -gt 0 ] && [ "$1" != -- ]; do
  case $1 in
    ro:*) ro="$ro$NL$(rp "${1#ro:}")" ;;
    guard:*) guard="$guard$NL$(rp "${1#guard:}")" ;;
    mask:*) mask="$mask$NL${1#mask:}" ;;
    dotenv:*) dotenv="$dotenv$NL$(rp "${1#dotenv:}")" ;;
    *) die "plan entry $1" ;;
  esac
  shift
done
[ "$1" = -- ] || die "no payload"; shift
seal() { mount --bind "$1" "$1" && mount -o remount,bind,ro "$1" || die "seal $1"; }
cover() {
  t=$(rp "$1")
  if [ -d "$t" ]; then mount -t tmpfs -o ro,mode=0 ov-mask "$t" || die "mask $t"
  else mount --bind /dev/null "$t" || die "mask $t"; fi
}
IFS=$NL
for r in $guard $ro; do seal "$r"; done
# The run's own tree is the one writable place under a sealed root: reopened
# when it lies inside a guarded tree (or IS one -- a run from the repository
# root), or strictly inside an evidence root (an execution clone under a
# state root). Then every root inside it is sealed again.
reopen=
for r in $guard; do case "$here/" in "$r"/*) reopen=1 ;; esac; done
for r in $ro; do case "$here/" in "$r"/?*) reopen=1 ;; esac; done
if [ -n "$reopen" ]; then
  mount --bind "$here" "$here" && mount -o remount,bind,rw "$here" || die "reopen $here"
  for i in $guard $ro; do case "$i/" in "$here"/?*) seal "$i" ;; esac; done
fi
for m in $mask; do cover "$m"; done
for d in $dotenv; do
  for f in "$d"/.env "$d"/.env.*; do
    if [ -L "$f" ] || [ -f "$f" ]; then [ -e "$f" ] && cover "$f"; fi
  done
done
unset IFS OV_LOOPBACK_UP
cd "$here" || die "re-enter $here"
exec "$un" --user --map-user="$u" --map-group="$g" -- "$@"
'''

# Credential stores by the convention of the tools that keep them, relative to
# the home directory. Operators add more with JARVIS_CANDIDATE_MASK_PATHS.
_CREDENTIAL_STORES = (
    ".ssh", ".gnupg", ".aws", ".azure", ".kube", ".config/gcloud",
    ".docker/config.json", ".config/gh/hosts.yml", ".git-credentials",
    ".netrc", ".pypirc", ".npmrc", ".cache/huggingface/token",
    ".huggingface/token",
    # macOS's own: the user's keychains (passwords, keys, certificates).
    "Library/Keychains",
)
#: A dotenv file: what its directory's process reads its secrets from.
_DOTENV_NAMES = (".env",)
_DOTENV_PREFIXES = (".env.",)
# Daemon sockets that grant host control to whoever can connect.
_HOST_SOCKETS = ("/var/run/docker.sock", "/run/docker.sock")


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw not in ("0", "false", "no", "off")


def isolation_enabled() -> bool:
    """``JARVIS_CANDIDATE_ISOLATION_ENABLED`` (default true)."""
    return _env_bool("JARVIS_CANDIDATE_ISOLATION_ENABLED", True)


def isolation_required() -> bool:
    """Refuse to run a candidate without every :data:`SEALED` property.

    ``JARVIS_CANDIDATE_ISOLATION_REQUIRED`` decides when set. Unset, it follows
    Sentinel mode: an organism that approves its own work must not run code it
    cannot contain, while an attended session on a host without namespaces (a
    Mac) still runs, loudly. A Sentinel switch that cannot be read counts as
    on."""
    raw = os.environ.get("JARVIS_CANDIDATE_ISOLATION_REQUIRED", "").strip()
    if raw:
        return _env_bool("JARVIS_CANDIDATE_ISOLATION_REQUIRED", False)
    try:
        from backend.core.ouroboros.governance.autonomy.sentinel import (  # noqa: PLC0415
            sentinel_enabled,
        )
        return bool(sentinel_enabled())
    except Exception:  # noqa: BLE001 -- fail closed
        return True


class IsolationUnavailable(PermissionError):
    """Containment was required and this host cannot provide it."""


@dataclass(frozen=True)
class IsolationProbe:
    available: bool
    reason: str
    prefix: Tuple[str, ...] = ()
    #: What this host proved it can take away from a candidate (:data:`SEALED`).
    properties: frozenset = frozenset()

    @property
    def sealed(self) -> bool:
        return SEALED <= self.properties

    @property
    def missing(self) -> Tuple[str, ...]:
        return tuple(sorted(SEALED - self.properties))


_probe_lock = threading.Lock()
_probe: Optional[IsolationProbe] = None


def _wrapper_prefix() -> Optional[Tuple[str, ...]]:
    unshare, sh = shutil.which("unshare"), shutil.which("sh")
    if not unshare or not sh:
        return None
    return (
        unshare, "--user", "--map-current-user", "--pid", "--fork",
        "--mount-proc", "--kill-child", "--",
        sh, "-c", _INIT_SCRIPT, _ISOLATION_MARKER,
    )


def _sealed_head() -> Optional[Tuple[str, ...]]:
    """The sealed layout up to its mount plan (see :data:`_SEAL_SCRIPT`)."""
    unshare, sh = shutil.which("unshare"), shutil.which("sh")
    if not unshare or not sh or not sys.executable:
        return None
    return (
        unshare, "--user", "--map-root-user", "--net", "--pid", "--fork",
        "--mount-proc", "--kill-child", "--",
        "env", f"OV_LOOPBACK_UP={_LOOPBACK_UP}",
        sh, "-c", _SEAL_SCRIPT, "ov-candidate-seal",
        sys.executable, unshare, str(os.getuid()), str(os.getgid()),
    )


def _init_tail() -> Tuple[str, ...]:
    return (shutil.which("sh") or "sh", "-c", _INIT_SCRIPT, _ISOLATION_MARKER)


# Run inside the sealed layout by the probe: reports each property as the
# payload actually experiences it.
_PROBE_PAYLOAD = r'''
import json, os, socket, sys
sealed_dir, masked, uid = sys.argv[1], sys.argv[2], int(sys.argv[3])
out = {"uid": os.getuid() == uid,
       "pid": sum(p.isdigit() for p in os.listdir("/proc")) <= 4}
def routable(family, address):
    # A UDP connect sends nothing; it only asks the kernel for a route.
    try:
        socket.socket(family, socket.SOCK_DGRAM).connect((address, 9))
        return True
    except OSError:
        return False
try:
    a = socket.socket(); a.bind(("127.0.0.1", 0)); a.listen(1)
    socket.create_connection(a.getsockname(), timeout=2).close()
    # Documentation addresses (RFC 5737, RFC 3849): routable only through a
    # real interface. Some kernels add idle tunnel devices to every new
    # namespace, so the property is "no route out", not "only lo exists".
    out["network"] = not (routable(socket.AF_INET, "192.0.2.1")
                          or routable(socket.AF_INET6, "2001:db8::1"))
except OSError:
    out["network"] = False
try:
    open(os.path.join(sealed_dir, "forged"), "w").close()
    out["evidence"] = False
except OSError as exc:
    out["evidence"] = exc.errno == 30
try:
    out["credentials"] = open(masked).read() == ""
except OSError:
    out["credentials"] = True
print(json.dumps(out))
'''


def _resource_limits() -> Optional[Dict[str, str]]:
    """This spawn's cgroup limits, derived from the host as it is NOW:

    * memory: the execution lock's grant (``test_execution_lock.
      current_grant`` -- available memory less every soak's licence, every
      sibling run's unused grant and the kernel's margin), tightened to this
      session's share of the daemon's tree budget when one is armed. No swap:
      an overrun is killed inside the scope, not paged into the host.
    * tasks: ``JARVIS_CANDIDATE_TASKS_FRACTION`` of the kernel's thread
      ceiling, so a fork bomb hits its own wall long before the host's.
    * CPU: a weight below the default (``JARVIS_CANDIDATE_CPU_WEIGHT``) and a
      quota that leaves the daemon a core, so a spinning test cannot starve
      the loop that would kill it.

    ``None`` when the grant is refused (no headroom): the run must not start.
    """
    from backend.core.ouroboros.governance.test_execution_lock import (  # noqa: PLC0415
        current_grant,
    )
    grant, _total = current_grant()
    if not grant.admitted:
        return None
    memory = grant.granted_bytes
    with _budget_lock:
        armed = _tree_cap_mb > 0
    if armed:
        # The same arithmetic the budget poller enforces after the fact, as a
        # ceiling the kernel enforces from the first byte: the tree without
        # its sessions, shared among them and the one about to start.
        with _live_lock:
            leaders = list(_live)
        total_kb, per_session = _tree_and_sessions_rss_kb(leaders)
        base_mb = (total_kb - sum(per_session.values())) / 1024.0
        share_mb = session_budget_mb(base_mb, len(leaders) + 1)
        if share_mb != float("inf"):
            memory = min(memory, int(share_mb * 1024 * 1024))
    try:
        threads_max = int(Path("/proc/sys/kernel/threads-max").read_text().split()[0])
    except (OSError, ValueError, IndexError):
        threads_max = 0
    frac = _env_float("JARVIS_CANDIDATE_TASKS_FRACTION", 0.1, 0.0001)
    cpus = os.cpu_count() or 1
    limits = {
        "MemoryMax": str(int(memory)),
        "MemorySwapMax": "0",
        "CPUWeight": str(int(_env_float("JARVIS_CANDIDATE_CPU_WEIGHT", 50.0, 1.0))),
        "CPUQuota": f"{max(1, cpus - 1) * 100}%",
    }
    if threads_max:
        limits["TasksMax"] = str(max(1, int(threads_max * min(frac, 1.0))))
    return limits


_scope_serial = 0


def _resource_prefix(limits: Mapping[str, str]) -> Tuple[str, ...]:
    """``systemd-run --scope`` with *limits*: the command becomes the scope's
    first process, so everything it ever starts is inside the cgroup before
    it can allocate a byte. Named for the execution lock's sibling accounting
    (``ov-pytest-<daemon pid>-cand<n>``): another governed run reserves this
    one's unused grant while the daemon lives."""
    global _scope_serial
    from backend.core.ouroboros.governance.test_execution_lock import (  # noqa: PLC0415
        SCOPE_PREFIX,
    )
    run = shutil.which("systemd-run")
    if not run:
        return ()
    with _probe_lock:
        _scope_serial += 1
        serial = _scope_serial
    unit = f"{SCOPE_PREFIX}{os.getpid()}-cand{serial}"
    props = [arg for k, v in limits.items() for arg in ("-p", f"{k}={v}")]
    return (run, "--user", "--scope", "--quiet", "--collect", f"--unit={unit}", *props, "--")


def _probe_resources(probe_s: float) -> Tuple[bool, str]:
    """Whether a scope can actually be made here, proven by the kernel: the
    probe must find itself in the unit it asked for, under its MemoryMax."""
    try:
        limits = _resource_limits()
    except Exception as exc:  # noqa: BLE001
        return False, f"limits unprobeable: {exc!r}"
    if limits is None:
        return False, "no memory can be granted right now"
    prefix = _resource_prefix(limits)
    if not prefix:
        return False, "systemd-run not found"
    try:
        done = subprocess.run(
            [*prefix, "sh", "-c", 'c=$(cut -d: -f3 /proc/self/cgroup | tail -1); '
             'cat "/sys/fs/cgroup$c/memory.max"; echo "$c"'],
            capture_output=True, text=True, timeout=probe_s, stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"{type(exc).__name__}: {exc}"
    lines = (done.stdout or "").strip().splitlines()
    unit = next((a.split("=", 1)[1] for a in prefix if a.startswith("--unit=")), "")
    if done.returncode != 0 or len(lines) < 2 or unit not in lines[-1]:
        detail = (done.stderr or done.stdout or "").strip().splitlines()
        return False, ("no systemd user manager to make a scope: "
                       f"{detail[-1] if detail else 'no diagnostic'}")
    if lines[0].strip() != limits["MemoryMax"]:
        return False, f"scope made but memory.max is {lines[0].strip()!r}"
    return True, "systemd scope"


def _probe_sealed(probe_s: float) -> Tuple[frozenset, str]:
    head = _sealed_head()
    if head is None:
        return frozenset(), "unshare, sh or the interpreter not found"
    import tempfile  # noqa: PLC0415
    with tempfile.TemporaryDirectory(prefix="ov-seal-probe-") as tmp:
        sealed_dir = Path(tmp) / "sealed"
        sealed_dir.mkdir()
        masked = Path(tmp) / "masked"
        masked.write_text("credential")
        argv = [
            *head, f"ro:{sealed_dir}", f"mask:{masked}", "--", *_init_tail(),
            sys.executable, "-I", "-S", "-c", _PROBE_PAYLOAD,
            str(sealed_dir), str(masked), str(os.getuid()),
        ]
        try:
            done = subprocess.run(argv, capture_output=True, text=True,
                                  timeout=probe_s, stdin=subprocess.DEVNULL, cwd=tmp)
        except (OSError, subprocess.SubprocessError) as exc:
            return frozenset(), f"{type(exc).__name__}: {exc}"
    if done.returncode != 0:
        detail = (done.stderr or done.stdout or "").strip().splitlines()
        return frozenset(), (f"sealed layout exited {done.returncode}: "
                             f"{detail[-1] if detail else 'no diagnostic'}")
    try:
        import json  # noqa: PLC0415
        seen = json.loads((done.stdout or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        return frozenset(), f"sealed probe unreadable: {done.stdout[-200:]!r}"
    if not seen.get("uid"):
        return frozenset(), "sealed layout ran the payload as another user"
    got = frozenset(k for k in SEALED if seen.get(k) is True)
    return got, "the sealed layout ran, but this host left those open"


def _run_probe() -> IsolationProbe:
    probe_s = _env_float("JARVIS_CANDIDATE_ISOLATION_PROBE_TIMEOUT_S", 5.0, 0.1)
    scoped, scope_why = _probe_resources(probe_s)
    if not scoped:
        logger.warning("[ProcessSession] candidate runs get NO kernel resource "
                       "limits: %s (WSL: set [boot] systemd=true in /etc/wsl.conf)",
                       scope_why)
    sealed, why = _probe_sealed(probe_s)
    if scoped:
        sealed = sealed | {RESOURCES}
    if SEALED - {RESOURCES} <= sealed:
        return IsolationProbe(
            True, "pid+network+evidence+credentials namespace" + (
                " in a resource-limited scope" if scoped
                else f"; resources not contained ({scope_why})"),
            _sealed_head() or (), sealed)
    prefix = _wrapper_prefix()
    if prefix is None:
        return IsolationProbe(False, "unshare or sh not on PATH")
    try:
        # The probe proves the property, not just the syntax: inside, the
        # namespace must show exactly the init and the payload.
        done = subprocess.run(
            [*prefix, "sh", "-c", "ls -d /proc/[0-9]* | wc -l"],
            capture_output=True, text=True, timeout=probe_s,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return IsolationProbe(False, f"{type(exc).__name__}: {exc}")
    visible = (done.stdout or "").strip()
    if done.returncode != 0:
        detail = (done.stderr or done.stdout or "").strip().splitlines()
        return IsolationProbe(
            False, f"unshare exited {done.returncode}: "
            f"{detail[-1] if detail else 'no diagnostic'}",
        )
    if not visible.isdigit() or int(visible) > 4:
        return IsolationProbe(False, f"namespace not private ({visible!r} pids visible)")
    kept = frozenset({PID}) | (sealed & {RESOURCES})
    lost = ", ".join(sorted(SEALED - kept))
    return IsolationProbe(True, f"pid+user namespace only; {lost} not contained ({why})",
                          prefix, kept)


def isolation_status() -> IsolationProbe:
    """The host's answer, probed once per process. NEVER raises. Blocks for
    two short spawns the first time -- async callers use
    :func:`contain_argv_async`, which takes that first probe off the loop."""
    global _probe
    with _probe_lock:
        if _probe is None:
            try:
                _probe = _run_probe()
            except Exception as exc:  # noqa: BLE001
                _probe = IsolationProbe(False, f"probe faulted: {exc!r}")
            if _probe.sealed:
                logger.info(
                    "[ProcessSession] candidate code runs contained: %s",
                    _probe.reason,
                )
            elif _probe.available:
                logger.warning(
                    "[ProcessSession] CANDIDATE CODE RUNS PARTLY CONTAINED — "
                    "%s. A candidate here can %s. Set "
                    "JARVIS_CANDIDATE_ISOLATION_REQUIRED=true to refuse instead.",
                    _probe.reason, _what_is_open(_probe),
                )
            else:
                logger.warning(
                    "[ProcessSession] CANDIDATE CODE RUNS UNCONTAINED — this "
                    "host cannot create a private PID namespace (%s). A "
                    "candidate can signal the daemon (bt-2026-09-22-201845 "
                    "was killed by a candidate's `pkill -f jarvis`). Set "
                    "JARVIS_CANDIDATE_ISOLATION_REQUIRED=true to refuse "
                    "instead.", _probe.reason,
                )
        return _probe


def _what_is_open(status: IsolationProbe) -> str:
    said = {NETWORK: "reach the network", EVIDENCE: "write the organism's ledgers",
            CREDENTIALS: "read credential stores", PID: "signal the daemon",
            RESOURCES: "exhaust the host's memory, tasks or CPU"}
    return ", ".join(said[p] for p in status.missing) or "nothing"


def probed_isolation() -> Optional[IsolationProbe]:
    """The probe's answer if a candidate has been started, else ``None``.
    Never probes -- a reader must not spawn."""
    return _probe


def reset_isolation_for_tests() -> None:
    global _probe
    with _probe_lock:
        _probe = None


def _declared_paths(env_name: str) -> Tuple[Path, ...]:
    raw = os.environ.get(env_name, "")
    return tuple(Path(p).expanduser() for p in raw.split(os.pathsep) if p.strip())


def evidence_roots() -> Tuple[Path, ...]:
    """Where the organism keeps what it later reads as proof: the repository's
    ``.jarvis`` (every ledger with a relative default path lands there, the
    daemon running from the repo root), ``~/.jarvis`` (the Trinity events,
    provenance labels and handoff state), the harness's durable root when one
    is declared, and anything the operator adds in
    ``JARVIS_CANDIDATE_EVIDENCE_PATHS``.

    The two default roots are created when missing: a root that does not exist
    cannot be mounted read-only, and a candidate could create it first and seed
    it with records the organism would believe. NEVER raises."""
    found = []
    try:
        from backend.core.ouroboros.governance.workspace_resolver import (  # noqa: PLC0415
            resolve_repo_root,
        )
        defaults = [resolve_repo_root() / ".jarvis", _state_dirs().data_dir]
    except Exception:  # noqa: BLE001
        defaults = [_state_dirs().data_dir]
    for root in defaults:
        try:
            root.mkdir(parents=True, exist_ok=True)
        except OSError:
            logger.debug("[ProcessSession] cannot create evidence root %s", root)
    durable = os.environ.get("JARVIS_TRINITY_ROOT", "").strip()
    declared = [*defaults, *([Path(durable)] if durable else []),
                *_declared_paths("JARVIS_CANDIDATE_EVIDENCE_PATHS")]
    for p in declared:
        try:
            if p.exists():
                found.append(p.resolve())
        except OSError:
            continue
    # Nested roots are kept: a working directory reopened inside an outer
    # root must not reopen a root inside itself (see :data:`_SEAL_SCRIPT`).
    return tuple(dict.fromkeys(found))


def credential_paths(environ: Optional[Mapping[str, str]] = None) -> Tuple[Path, ...]:
    """What a candidate must not be able to open: the credential stores under
    the home directory, the user's runtime directory (agent and bus sockets),
    host-control sockets, every unix socket the environment points at
    (``SSH_AUTH_SOCK``, ``DOCKER_HOST=unix://...``, whatever its name), every
    file a credential-named variable points at (J-Prime's
    ``JPRIME_CONTROL_TOKEN_FILE``, ``GOOGLE_APPLICATION_CREDENTIALS``), and
    ``JARVIS_CANDIDATE_MASK_PATHS``. Only paths that exist. NEVER raises."""
    env = os.environ if environ is None else environ
    try:
        from backend.core.ouroboros.governance.egress_redactor import (  # noqa: PLC0415
            is_secret_variable,
        )
    except Exception:  # noqa: BLE001 -- fail closed: every named file counts
        def is_secret_variable(_name, _value=""):  # type: ignore[misc]
            return True
    found = []
    candidates = [Path.home() / rel for rel in _CREDENTIAL_STORES]
    candidates += [Path(p) for p in _HOST_SOCKETS]
    if env.get("XDG_RUNTIME_DIR", "").strip():
        candidates.append(Path(env["XDG_RUNTIME_DIR"]))
    for name, value in env.items():
        target = str(value).strip()
        if target.startswith("unix://"):
            target = target[len("unix://"):]
        if target.startswith("/") and len(target) < 4096:
            try:
                mode = os.stat(target).st_mode
            except (OSError, ValueError):
                continue
            # A socket grants whatever its server grants; a file a
            # credential-named variable points at (``*_TOKEN_FILE``,
            # ``GOOGLE_APPLICATION_CREDENTIALS``) IS the credential.
            if stat.S_ISSOCK(mode) or (stat.S_ISREG(mode) and is_secret_variable(name)):
                candidates.append(Path(target))
    candidates += _declared_paths("JARVIS_CANDIDATE_MASK_PATHS")
    for p in candidates:
        try:
            if p.exists() or p.is_symlink():
                found.append(p.resolve())
        except OSError:
            continue
    return _outermost(found)


def is_dotenv(path: Any) -> bool:
    """A dotenv file by name (``.env``, ``.env.local`` ...), wherever it is."""
    name = Path(str(path)).name
    return name in _DOTENV_NAMES or name.startswith(_DOTENV_PREFIXES)


def credential_reason(path: Any, *, cwd: Any = None, stores: Optional[Sequence[Path]] = None) -> str:
    """Why *path* is a credential -- inside a credential store
    (:func:`credential_paths`) or a dotenv file -- or "" when it is not.
    Relative to *cwd* (default: this process's); ``~`` is the home
    directory; symlinks are followed. A command JARVIS runs for the user is
    refused on it (``core.headless_command``): reading a key is never a
    lookup. *stores*: :func:`credential_paths` when the caller already has
    it (one command checks many words). NEVER raises."""
    try:
        raw = os.path.expanduser(str(path))
        base = Path(str(cwd)) if cwd else Path.cwd()
        target = (base / raw) if not os.path.isabs(raw) else Path(raw)
        resolved = target.resolve()
    except (OSError, ValueError, RuntimeError):
        return ""
    if is_dotenv(resolved):
        return f"{resolved} is a dotenv file (secrets)"
    for store in (credential_paths() if stores is None else stores):
        if resolved == store or store in resolved.parents:
            return f"{resolved} is in the credential store {store}"
    return ""


def _outermost(paths) -> Tuple[Path, ...]:
    """Each path once, and none that another already covers."""
    out = []
    for p in sorted(set(paths), key=lambda q: len(q.parts)):
        if not any(p == q or q in p.parents for q in out):
            out.append(p)
    return tuple(out)


def guarded_roots() -> Tuple[Path, ...]:
    """The host trees a candidate must not write: the home directory (shell
    start-up files, autostart entries, user site-packages, every other
    clone), the daemon's own repository (its live source), the interpreter's
    prefixes (the venv it imports from) and ``JARVIS_CANDIDATE_GUARD_PATHS``.
    Mounted read-only, so neither an absolute path nor a symlink planted in a
    writable place reaches them -- the kernel resolves both through the same
    mount table. The run's own working directory is reopened inside them.
    NEVER raises."""
    found = []
    candidates = [Path.home(), Path(sys.prefix), Path(sys.base_prefix),
                  *_declared_paths("JARVIS_CANDIDATE_GUARD_PATHS")]
    try:
        from backend.core.ouroboros.governance.workspace_resolver import (  # noqa: PLC0415
            resolve_repo_root,
        )
        candidates.append(resolve_repo_root())
    except Exception:  # noqa: BLE001
        pass
    for p in candidates:
        try:
            q = p.resolve()
            # The filesystem root is the system itself, not a tree to guard:
            # sealing it would seal the run's own temporary space too.
            if q.exists() and q.parent != q:
                found.append(q)
        except OSError:
            continue
    return tuple(dict.fromkeys(found))


def _mount_plan() -> list:
    """This spawn's plan for :data:`_SEAL_SCRIPT`, computed when it starts, so a
    root or store created since the last spawn is covered. A path the plan
    cannot carry (a newline in it) is reported and left out."""
    plan = []
    try:
        from backend.core.ouroboros.governance.workspace_resolver import (  # noqa: PLC0415
            resolve_repo_root,
        )
        plan.append(f"dotenv:{resolve_repo_root()}")
    except Exception:  # noqa: BLE001
        pass
    plan += [f"guard:{p}" for p in guarded_roots()]
    plan += [f"ro:{p}" for p in evidence_roots()]
    plan += [f"mask:{p}" for p in credential_paths()]
    carried = [e for e in plan if "\n" not in e]
    if len(carried) != len(plan):
        logger.warning("[ProcessSession] %d path(s) with a newline cannot be "
                       "sealed and were left out", len(plan) - len(carried))
    return carried


def candidate_env(env: Optional[Mapping[str, str]] = None) -> Dict[str, str]:
    """The environment candidate code runs with: *env* (or the daemon's own)
    without a single credential. A variable goes when its name or its value
    says it is one (``egress_redactor.is_secret_variable`` -- the classifier
    the egress scrubber uses, so the two can never disagree about what a
    secret is).

    Every spawn that executes candidate code passes its environment through
    here, contained or not: a host without namespaces still never hands a
    candidate a key. NEVER raises; on failure it returns only what a process
    needs to start, never the unfiltered input."""
    src = dict(os.environ if env is None else env)
    try:
        from backend.core.ouroboros.governance.egress_redactor import (  # noqa: PLC0415
            is_secret_variable,
        )
        kept = {k: v for k, v in src.items() if not is_secret_variable(k, v)}
    except Exception:  # noqa: BLE001 -- fail closed
        logger.warning("[ProcessSession] secret filter failed; candidate gets "
                       "a minimal environment", exc_info=True)
        kept = {k: src[k] for k in ("PATH", "HOME", "LANG", "TMPDIR") if k in src}
    dropped = len(src) - len(kept)
    if dropped:
        logger.debug("[ProcessSession] %d credential variable(s) withheld from "
                     "candidate code", dropped)
    return kept


def contain_argv(argv: Sequence[str], *, owner: str = "") -> list:
    """*argv*, wrapped so the process it starts -- and everything that
    process starts -- runs sealed: private PID and network namespaces,
    read-only evidence, masked credentials (see the comment above).

    The single entry point for every spawn that executes candidate code; its
    environment goes through :func:`candidate_env`. Returns *argv* unchanged
    when isolation is switched off or the host cannot provide it. When
    containment is required (:func:`isolation_required`), anything short of
    every :data:`SEALED` property raises :class:`IsolationUnavailable`.
    """
    argv = list(argv)
    if not argv or not isolation_enabled():
        return argv
    if shutil.which(str(argv[0])) is None:
        # Nothing to contain: the spawn fails as it always did, with the
        # caller's own FileNotFoundError -- not as exit 127 from inside a
        # namespace, which every seam would read as the CANDIDATE failing.
        return argv
    status = isolation_status()
    if not status.sealed and isolation_required():
        raise IsolationUnavailable(
            f"{owner or 'candidate run'} refused: containment is required and "
            f"this host cannot take away {', '.join(status.missing)} "
            f"({status.reason})"
        )
    scope: Tuple[str, ...] = ()
    if RESOURCES in status.properties:
        limits = _resource_limits()
        if limits is None:
            raise IsolationUnavailable(
                f"{owner or 'candidate run'} refused: no memory can be granted "
                "beside the runs already holding it"
            )
        scope = _resource_prefix(limits)
    if status.sealed or NETWORK in status.properties:
        return [*scope, *status.prefix, *_mount_plan(), "--", *_init_tail(), *argv]
    if status.available:
        return [*scope, *status.prefix, *argv]
    return [*scope, *argv]


async def contain_argv_async(argv: Sequence[str], *, owner: str = "") -> list:
    """:func:`contain_argv` for a coroutine: the one-time host probe (short
    spawns) and each spawn's mount plan (stat calls) run on a worker thread,
    never on the event loop."""
    if not isolation_enabled():
        return list(argv)
    return await asyncio.get_running_loop().run_in_executor(
        None, lambda: contain_argv(argv, owner=owner),
    )


def _children(pid: int) -> Tuple[int, ...]:
    try:
        raw = (_PROC / str(pid) / "task" / str(pid) / "children").read_text()
        return tuple(int(x) for x in raw.split())
    except (OSError, ValueError):
        return ()


def _payload_pid(leader_pid: int) -> int:
    """The process that actually runs the candidate. For a contained run the
    leader is the ``unshare`` wrapper and its child the namespace init; the
    payload is the init's child. Otherwise the leader itself."""
    try:
        cmdline = (_PROC / str(leader_pid) / "cmdline").read_bytes().split(b"\0")
    except OSError:
        return leader_pid
    if _ISOLATION_MARKER.encode() not in cmdline:
        return leader_pid
    for init in _children(leader_pid):
        for payload in _children(init):
            return payload
    return leader_pid


__all__ = [
    "leader_exited", "reap_session", "register_session", "session_survivors",
    "shed_live_sessions", "unregister_session", "was_shed",
    "configure_tree_budget", "over_budget", "session_budget_mb",
    "contain_argv", "contain_argv_async", "isolation_status",
    "IsolationUnavailable", "IsolationProbe", "candidate_env",
    "credential_paths", "evidence_roots", "isolation_required", "SEALED",
]

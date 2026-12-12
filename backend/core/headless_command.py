"""
headless_command - run a shell command on this Mac in the background and report its output: hardware, macOS, disks, processes, files -- anything a terminal command can look up.

WHY
---
2026-11-11, 13:43, "what kind of GPU do I have on my Mac": nothing could
run a command, so JARVIS drove the Terminal application by sight -- six
screen steps, 80 s to bring a window forward -- and ran out of time before
typing. A lookup a terminal answers in a second is answered here, in the
background, without touching the user's windows, while the user watches it
on the JARVIS page.

HOW A COMMAND RUNS
------------------
1. **Structure, not text** (``system_control.shell_structure``): the command
   is parsed into simple commands, operators and redirections; what the
   shell is given is rendered from that structure, every word quoted. A
   construct whose effect cannot be known before it runs (``$VAR``,
   ``$(...)``, a background ``&``) is refused with the reason.
2. **The safety gate** (``core.agentic_safety_gate``): the classifier's tier
   (which now judges each joined command and each file a redirection
   writes), the shared kill switch, and -- for a RED or destructive command
   only (the operator's policy, 2026-11-10) -- a confirmation: by voice
   where the user can be heard (``voice_approval``: a spoken code and the
   owner's voice), else by the process's live approval provider. It never
   auto-approves.
3. **A pseudo-terminal of its own**: stdout on a pty, so the program writes
   what a person would see, as it goes; stderr on its own pipe. A process
   group of its own, so the whole command -- pipeline, grandchildren -- is
   ended together. Spawned on a worker thread, never the event loop (forking
   this kernel blocks for 0.5-1 s: ``bounded_subprocess``). The environment
   carries no credential (``process_session.candidate_env``), and asks
   programs for plain output (no pager, no colour).
4. **Bounded**: a time to live (``JARVIS_COMMAND_TTL_S``); past it the group
   is ended -- TERM, then KILL (``bounded_subprocess.reap_process_group``).
   A command that stops at a prompt -- output idle, the last line unfinished,
   and the process blocked reading its terminal (the kernel's wait channel
   says so) -- is ended at once with the prompt quoted, never left to hang.
5. **Clean output**: escape sequences removed (``append_only.strip_ansi``),
   carriage-return overwrites and backspaces applied the way a terminal shows
   them, secrets redacted (``egress_redactor.redact_text``), and the length
   bounded (head and tail kept). The same text goes to the page and to the
   model.

Settings (read at call time):
  JARVIS_COMMAND_TTL_S             time to live of one command (30)
  JARVIS_COMMAND_INPUT_IDLE_S      idle time before a prompt is suspected (5)
  JARVIS_COMMAND_INPUT_WCHANS      wait channels that mean "reading its
                                   terminal" (ttyin,n_tty_read,wait_woken)
  JARVIS_COMMAND_OUTPUT_MAX_CHARS  output kept for the model (12000)
  JARVIS_COMMAND_STREAM_INTERVAL_S how often output is pushed to the page (0.2)
  JARVIS_COMMAND_CONFIRM_TIMEOUT_S how long an approval may take (45)
  JARVIS_COMMAND_SHELL             the POSIX shell that runs it (/bin/sh)
  JARVIS_COMMAND_CWD               where it runs (the home directory)
  JARVIS_COMMAND_COLUMNS / _ROWS   the pseudo-terminal's size (160 x 50)
  JARVIS_COMMAND_DRAIN_GRACE_S     output read after the command exits (0.5)

Python 3.9+. :func:`run_command` NEVER raises (cancellation excepted, after
the command has been ended).
"""
from __future__ import annotations

import asyncio
import logging
import os
import select
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

EventSink = Callable[[Dict[str, Any]], Awaitable[None]]

#: Terminal semantics a program is asked for: plain output, no pager waiting
#: for a key, no colour (``NO_COLOR``, ``CLICOLOR``), a terminal that cannot
#: move the cursor.
_PLAIN_TERMINAL = {"TERM": "dumb", "PAGER": "cat", "GIT_PAGER": "cat", "MANPAGER": "cat",
                   "NO_COLOR": "1", "CLICOLOR": "0"}

STDOUT = "stdout"
STDERR = "stderr"

#: How a run ended.
FINISHED = "finished"
REFUSED = "refused"          # not runnable structure, or blocked (kill switch)
DECLINED = "declined"        # needed approval, and did not get it
TIMEOUT = "timeout"
AWAITING_INPUT = "awaiting_input"
FAILED = "failed"            # could not be started


def _num(name: str, default: float, lo: float, hi: float) -> float:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        logger.warning("[HeadlessCommand] invalid %s=%r; using %s", name, raw, default)
        return default
    return min(max(value, lo), hi)


def ttl_s() -> float:
    return _num("JARVIS_COMMAND_TTL_S", 30.0, 1.0, 3600.0)


def input_idle_s() -> float:
    return _num("JARVIS_COMMAND_INPUT_IDLE_S", 5.0, 0.2, 600.0)


def output_max_chars() -> int:
    return int(_num("JARVIS_COMMAND_OUTPUT_MAX_CHARS", 12000, 200, 2_000_000))


def stream_interval_s() -> float:
    return _num("JARVIS_COMMAND_STREAM_INTERVAL_S", 0.2, 0.01, 10.0)


def confirm_timeout_s() -> float:
    # Inside the turn that asked for the command (the voice turn's budget
    # is 120 s): an approval left long enough to answer, with time left to run.
    return _num("JARVIS_COMMAND_CONFIRM_TIMEOUT_S", 45.0, 1.0, 3600.0)


def drain_grace_s() -> float:
    return _num("JARVIS_COMMAND_DRAIN_GRACE_S", 0.5, 0.0, 30.0)


def input_wait_channels() -> Tuple[str, ...]:
    raw = os.environ.get("JARVIS_COMMAND_INPUT_WCHANS") or "ttyin,n_tty_read,wait_woken"
    return tuple(w.strip() for w in raw.split(",") if w.strip())


def shell() -> str:
    return (os.environ.get("JARVIS_COMMAND_SHELL") or "").strip() or "/bin/sh"


def workdir() -> str:
    raw = os.path.expanduser((os.environ.get("JARVIS_COMMAND_CWD") or "").strip() or "~")
    return raw if os.path.isdir(raw) else os.path.expanduser("~")


# -- what comes back ---------------------------------------------------------------------------

@dataclass(frozen=True)
class CommandOutcome:
    """How one command ended, and what it printed (clean, redacted, bounded)."""

    ended: str
    command: str = ""
    exit_code: Optional[int] = None
    output: str = ""
    errors: str = ""
    tier: str = ""
    reason: str = ""
    elapsed_s: float = 0.0
    truncated: bool = False
    run_id: str = ""

    @property
    def ok(self) -> bool:
        return self.ended == FINISHED and self.exit_code == 0

    def _said(self) -> str:
        parts = [self.output.strip()]
        if self.errors.strip():
            parts.append(f"[stderr]\n{self.errors.strip()}")
        return "\n\n".join(p for p in parts if p) or "(no output)"

    def as_result(self) -> Dict[str, Any]:
        """The step result the task orchestrator and the planner read."""
        out: Dict[str, Any] = {"success": self.ok, "command": self.command, "exit_code": self.exit_code,
                               "ended": self.ended, "tier": self.tier, "truncated": self.truncated}
        if self.ended == FINISHED:
            out["result"] = self._said()
            if not self.ok:
                out["error"] = f"the command exited with status {self.exit_code}: {self._said()[:600]}"
        else:
            out["error"] = self.reason
            out["result"] = self.reason if not self.output.strip() else f"{self.reason}\n\n{self._said()}"
        return out


# -- terminal text, the way a person sees it ----------------------------------------------------

def clean(text: str) -> str:
    """*text* as a terminal shows it: escape sequences removed, CR-LF as LF,
    a carriage return overwriting its line, a backspace erasing a character."""
    from backend.core.ouroboros.battle_test.append_only import strip_ansi

    plain = strip_ansi(text).replace("\r\n", "\n")
    lines = []
    for line in plain.split("\n"):
        if "\r" in line:
            pieces = [p for p in line.split("\r")]
            line = next((p for p in reversed(pieces) if p), "")
        while "\b" in line:
            i = line.index("\b")
            line = line[:max(i - 1, 0)] + line[i + 1:]
        lines.append(line)
    return "\n".join(lines)


def bounded(text: str, limit: int) -> Tuple[str, bool]:
    """*text* within *limit* characters: its head and its tail (where a
    command's answer usually is), and what was left out between them."""
    if len(text) <= limit:
        return text, False
    head = limit * 2 // 5
    tail = limit - head
    return f"{text[:head]}\n... [{len(text) - limit} characters omitted] ...\n{text[-tail:]}", True


def _redacted(text: str) -> str:
    try:
        from backend.core.redaction.egress_redactor import redact_text
        return redact_text(text)[0]
    except Exception:  # noqa: BLE001 -- what cannot be checked for secrets is not shown
        logger.warning("[HeadlessCommand] output could not be checked for secrets; withheld", exc_info=True)
        return "(output withheld: it could not be checked for secrets)"


def _environment() -> Dict[str, str]:
    from backend.core.ouroboros.governance.process_session import candidate_env

    env = candidate_env()
    env.update(_PLAIN_TERMINAL)
    env["COLUMNS"] = str(int(_num("JARVIS_COMMAND_COLUMNS", 160, 20, 1000)))
    env["LINES"] = str(int(_num("JARVIS_COMMAND_ROWS", 50, 5, 1000)))
    return env


# -- the process ---------------------------------------------------------------------------------

def _spawn(argv: List[str], cwd: str, env: Dict[str, str]) -> Tuple["subprocess.Popen", int]:
    """Start *argv* on a pseudo-terminal of its own, in a process group of its
    own. Blocking (a fork): call it from a worker thread."""
    import fcntl
    import struct
    import termios

    master, slave = os.openpty()
    try:
        rows, cols = int(env.get("LINES", "50")), int(env.get("COLUMNS", "160"))
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        proc = subprocess.Popen(argv, stdin=slave, stdout=slave, stderr=subprocess.PIPE, cwd=cwd, env=env,
                                start_new_session=True, close_fds=True)
    except BaseException:
        os.close(master)
        raise
    finally:
        os.close(slave)
    return proc, master


class _Pipeline:
    """The stages of a direct pipeline as one process for the run's loop and
    its reaper (``bounded_subprocess``): one process group (the first stage's
    id), done when every stage is, its exit code the last stage's."""

    def __init__(self, procs: List["subprocess.Popen"], stderr: Any) -> None:
        self.procs, self.stderr = procs, stderr

    @property
    def pid(self) -> int:
        return self.procs[0].pid

    @property
    def returncode(self) -> Optional[int]:
        return self.procs[-1].returncode if all(p.returncode is not None for p in self.procs) else None

    def poll(self) -> Optional[int]:
        codes = [p.poll() for p in self.procs]
        return codes[-1] if all(c is not None for c in codes) else None

    def send_signal(self, sig: int) -> None:
        for p in self.procs:
            try:
                p.send_signal(sig)
            except (ProcessLookupError, OSError):
                pass


def _spawn_direct(stages: List[List[str]], cwd: str, env: Dict[str, str]) -> Tuple[_Pipeline, int]:
    """Start *stages* as a pipeline with no shell: each program started
    directly (``execve``), its output on an OS pipe to the next, the last on a
    pseudo-terminal of its own, every stage in the first one's process group,
    their errors on one pipe. Blocking (forks): call it from a worker thread."""
    import fcntl
    import struct
    import termios

    master, slave = os.openpty()
    err_read, err_write = os.pipe()
    procs: List["subprocess.Popen"] = []
    try:
        rows, cols = int(env.get("LINES", "50")), int(env.get("COLUMNS", "160"))
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        feed: Any = slave
        for index, argv in enumerate(stages):
            last = index == len(stages) - 1
            proc = subprocess.Popen(argv, stdin=feed, stdout=slave if last else subprocess.PIPE, stderr=err_write,
                                    cwd=cwd, env=env, close_fds=True,
                                    process_group=procs[0].pid if procs else 0)
            if feed is not slave and feed is not None:
                feed.close()                       # the next stage holds it now
            procs.append(proc)
            feed = proc.stdout
    except BaseException:
        for proc in procs:
            try:
                proc.kill()
            except OSError:
                pass
        os.close(master)
        raise
    finally:
        os.close(slave)
        os.close(err_write)
    return _Pipeline(procs, os.fdopen(err_read, "rb", buffering=0)), master


class _Reader(threading.Thread):
    """Reads the pty and the stderr pipe until both close or it is told to
    stop; hands each chunk to the loop. A thread of its own, never a pool
    worker: a blocked read must not capture a shared worker
    (``bounded_subprocess``), and ``select`` with a short timeout means it
    is never blocked past a stop."""

    POLL_S = 0.1

    def __init__(self, loop: asyncio.AbstractEventLoop, queue: "asyncio.Queue[Tuple[str, bytes]]",
                 master: int, stderr: Any) -> None:
        super().__init__(name="jarvis-command-reader", daemon=True)
        self._loop, self._queue = loop, queue
        self._fds = {master: STDOUT, stderr.fileno(): STDERR}
        self._master, self._stderr = master, stderr
        self.stop = threading.Event()

    def _post(self, stream: str, data: bytes) -> None:
        try:
            self._loop.call_soon_threadsafe(self._queue.put_nowait, (stream, data))
        except RuntimeError:          # the loop has closed
            self.stop.set()

    def run(self) -> None:
        open_fds = dict(self._fds)
        try:
            while open_fds and not self.stop.is_set():
                try:
                    ready, _, _ = select.select(list(open_fds), [], [], self.POLL_S)
                except (OSError, ValueError):
                    break
                for fd in ready:
                    try:
                        data = os.read(fd, 65536)
                    except OSError:           # EIO: the terminal's last writer has gone
                        data = b""
                    if data:
                        self._post(open_fds[fd], data)
                    else:
                        self._post(open_fds.pop(fd), b"")
        finally:
            for stream in list(open_fds.values()):
                self._post(stream, b"")
            try:
                os.close(self._master)
            except OSError:
                pass
            try:
                self._stderr.close()
            except Exception:  # noqa: BLE001
                pass


async def _reading_its_terminal(pgid: int) -> Optional[bool]:
    """Is a process of group *pgid* blocked reading its terminal? None when
    the system cannot say -- macOS reports no wait channel ("-"); Linux
    names it (``n_tty_read``)."""
    from backend.core.bounded_subprocess import run_bounded_async

    done = await run_bounded_async(["ps", "-A", "-o", "pgid=,wchan="], timeout=3.0, text=True)
    if done is None or done.returncode != 0:
        return None
    channels = input_wait_channels()
    seen = []
    for line in (done.stdout or "").splitlines():
        parts = line.split()
        if parts and parts[0] == str(pgid):
            seen.append(parts[1] if len(parts) > 1 else "")
    if any(any(w.startswith(c) for c in channels) for w in seen):
        return True
    if not seen or all(w in ("", "-") for w in seen):
        return None
    return False


def _end_group(pgid: int) -> None:
    """End what is left of group *pgid* after its command exited (a child it
    left behind, holding the terminal). NEVER raises."""
    import signal
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        pass


async def _reap(proc: "subprocess.Popen") -> None:
    from backend.core.bounded_subprocess import reap_process_group

    await asyncio.to_thread(reap_process_group, proc)


# -- the gate -----------------------------------------------------------------------------------

_GATE: Any = None


def action_gate() -> Any:
    """The gate a command -- or an app operation (``core.app_hands``) -- run
    for the user passes: the agent runner's own (``AgenticSafetyGate``), with
    this module's confirmation time, asking by voice where the user can be
    heard (``voice_approval``; elsewhere it asks the live provider). One per
    process -- its approval channel and counters are shared state."""
    global _GATE
    if _GATE is None:
        from backend.core.agentic_safety_gate import AgenticSafetyGate
        from backend.core.voice_approval import get_voice_approval
        _GATE = AgenticSafetyGate(confirmation_timeout_s=confirm_timeout_s(), provider=get_voice_approval())
    return _GATE


# -- running one ---------------------------------------------------------------------------------

class _Stream:
    """One stream's bytes, decoded once, cleaned when read."""

    def __init__(self) -> None:
        self.raw = bytearray()
        self.sent = 0                       # characters of the clean text already pushed

    def text(self) -> str:
        return clean(self.raw.decode("utf-8", "replace"))


async def _emit(sink: Optional[EventSink], event: Dict[str, Any]) -> None:
    if sink is None:
        return
    try:
        await sink(event)
    except Exception:  # noqa: BLE001 -- a display's fault never ends a command
        logger.debug("[HeadlessCommand] event sink failed", exc_info=True)


async def run_command(command: str, *, goal: str = "", on_event: Optional[EventSink] = None,
                      gate: Any = None) -> CommandOutcome:
    """Run *command* headless and return how it ended. *on_event* receives
    ``command_started`` / ``command_approval`` / ``command_output`` /
    ``command_finished`` as they happen (the page shows them)."""
    from system_control.shell_structure import ShellStructureError, parse

    run_id = f"cmd-{uuid.uuid4().hex[:10]}"
    started = time.monotonic()
    cwd = workdir()

    def ended(kind: str, **kw: Any) -> CommandOutcome:
        return CommandOutcome(ended=kind, run_id=run_id, elapsed_s=round(time.monotonic() - started, 3), **kw)

    try:
        plan = parse(command, cwd=cwd)
    except ShellStructureError as exc:
        outcome = ended(REFUSED, command=str(command or ""), reason=f"I didn't run that command: {exc.reason}.")
        await _emit(on_event, {"type": "command_finished", "run_id": run_id, "command": outcome.command,
                               "ended": REFUSED, "reason": outcome.reason})
        return outcome
    rendered = plan.render()

    from backend.core import input_takeover          # its direct environment and sandbox, below
    refused, direct = _refused_before_gate(plan, cwd)
    if refused:
        outcome = ended(REFUSED, command=rendered, reason=refused)
        await _emit(on_event, {"type": "command_finished", "run_id": run_id, "command": rendered,
                               "ended": REFUSED, "reason": outcome.reason})
        return outcome

    # -- the gate ----------------------------------------------------------------
    gate = gate or action_gate()
    try:
        audit = await gate.audit_plan([{"command": rendered, "description": goal or rendered}], goal)
    except Exception as exc:  # noqa: BLE001 -- unassessable is not runnable
        logger.warning("[HeadlessCommand] %s could not be assessed: %s", rendered, exc)
        return ended(REFUSED, command=rendered, reason="I didn't run that command: its safety could not be checked.")
    step = audit.steps[0] if audit.steps else None
    tier = getattr(step, "tier", "") or ""
    await _emit(on_event, {"type": "command_started", "run_id": run_id, "command": rendered, "tier": tier,
                           "cwd": cwd, "needs_approval": bool(audit.risky_steps)})
    if audit.is_blocked:
        reason = f"I didn't run that command: {'; '.join(audit.blocking_reasons)}."
        await _emit(on_event, {"type": "command_finished", "run_id": run_id, "ended": REFUSED, "reason": reason})
        return ended(REFUSED, command=rendered, tier=tier, reason=reason)
    if audit.risky_steps:
        await _emit(on_event, {"type": "command_approval", "run_id": run_id, "state": "waiting",
                               "reason": getattr(step, "reason", "")})
        approved = await gate.confirm(audit, goal or rendered)
        await _emit(on_event, {"type": "command_approval", "run_id": run_id,
                               "state": "approved" if approved else "declined"})
        if not approved:
            reason = (f"I didn't run that command: it needs your approval ({getattr(step, 'reason', tier)}), "
                      f"and it was not approved.")
            await _emit(on_event, {"type": "command_finished", "run_id": run_id, "ended": DECLINED, "reason": reason})
            return ended(DECLINED, command=rendered, tier=tier, reason=reason)

    # -- the process -------------------------------------------------------------
    try:
        if direct:
            # A plain pipeline of the readers macOS will not run sandboxed:
            # started directly, no shell, the system's own binaries.
            proc, master = await asyncio.to_thread(_spawn_direct, direct, cwd,
                                                   input_takeover.direct_environment(_environment()))
        else:
            # Everything else: in the shell, inside the sandbox, which denies
            # Apple Events, the window server, the clipboard and launching apps.
            argv = input_takeover.sandboxed([shell(), "-c", rendered])
            proc, master = await asyncio.to_thread(_spawn, argv, cwd, _environment())
    except Exception as exc:  # noqa: BLE001
        reason = f"I couldn't start that command ({type(exc).__name__}: {exc})."
        await _emit(on_event, {"type": "command_finished", "run_id": run_id, "ended": FAILED, "reason": reason})
        return ended(FAILED, command=rendered, tier=tier, reason=reason)
    logger.info("[HeadlessCommand] %s started pid=%s tier=%s %s: %s", run_id, proc.pid, tier,
                "direct (no shell, outside the sandbox)" if direct else "in the sandbox", rendered[:200])

    queue: "asyncio.Queue[Tuple[str, bytes]]" = asyncio.Queue()
    reader = _Reader(asyncio.get_running_loop(), queue, master, proc.stderr)
    reader.start()
    streams = {STDOUT: _Stream(), STDERR: _Stream()}
    closed = set()
    how, why = FINISHED, ""
    last_output = time.monotonic()
    next_push = last_output + stream_interval_s()
    exited_at: Optional[float] = None
    try:
        while True:
            now = time.monotonic()
            wait = max(0.01, min(next_push, started + ttl_s()) - now)
            try:
                stream, data = await asyncio.wait_for(queue.get(), timeout=wait)
                if data:
                    streams[stream].raw.extend(data)
                    last_output = time.monotonic()
                else:
                    closed.add(stream)
            except asyncio.TimeoutError:
                pass
            now = time.monotonic()
            if now >= next_push:
                await _push(on_event, run_id, streams)
                next_push = now + stream_interval_s()
            if proc.poll() is not None:
                exited_at = exited_at or now
                if len(closed) == len(streams) or now - exited_at >= drain_grace_s():
                    break
                continue
            if now - started >= ttl_s():
                how, why = TIMEOUT, f"I stopped that command: it was still running after {ttl_s():g} seconds."
                await _reap(proc)
                break
            if now - last_output >= input_idle_s() and _unfinished_line(streams):
                waiting = await _reading_its_terminal(proc.pid)
                if waiting is not False:
                    prompt = _unfinished_line(streams)
                    how, why = AWAITING_INPUT, (f"I stopped that command: it stopped to ask for input "
                                                f"(\"{prompt[-160:]}\"), which I can't give it here.")
                    await _reap(proc)
                    break
                last_output = now                     # not waiting on its terminal: look again later
    except asyncio.CancelledError:
        await asyncio.shield(_reap(proc))
        raise
    finally:
        reader.stop.set()
        if proc.poll() is None:
            await _reap(proc)
        await asyncio.to_thread(reader.join, _Reader.POLL_S * 20)
    while not queue.empty():
        stream, data = queue.get_nowait()
        if data:
            streams[stream].raw.extend(data)
    if how == FINISHED and len(closed) < len(streams):
        _end_group(proc.pid)                  # its terminal still held open by what it left behind
    await _push(on_event, run_id, streams, final=True)

    limit = output_max_chars()
    out_text, cut_out = bounded(_redacted(streams[STDOUT].text().rstrip("\n")), limit)
    err_text, cut_err = bounded(_redacted(streams[STDERR].text().rstrip("\n")), max(limit // 4, 200))
    outcome = ended(how, command=rendered, exit_code=proc.returncode, output=out_text, errors=err_text,
                    tier=tier, reason=why, truncated=cut_out or cut_err)
    logger.info("[HeadlessCommand] %s %s exit=%s in %.2fs (%d chars)", run_id, how, proc.returncode,
                outcome.elapsed_s, len(out_text))
    await _emit(on_event, {"type": "command_finished", "run_id": run_id, "ended": how,
                           "exit_code": proc.returncode, "reason": why, "elapsed_s": outcome.elapsed_s})
    return outcome


#: What a command may ask of yabai: a read (``-m query``) or what it is.
_YABAI_READS = (("-m", "query"), ("--version",), ("-v",), ("--help",), ("-h",))
#: Programs that run the program after them (with their own options, and
#: ``NAME=value`` settings for ``env``): what they run is what is judged.
def _program_at(argv: List[str]) -> Optional[int]:
    """Where the program *argv* really runs is (past ``sudo -u root``,
    ``env X=1``...): the one reading of a command's wrappers
    (``input_takeover.program_at``, its list in the policy file)."""
    from backend.core import input_takeover
    return input_takeover.program_at(argv)


def _refused_before_gate(plan: Any, cwd: str) -> Tuple[str, Optional[List[List[str]]]]:
    """Why *plan* is refused before the gate, in the words the user is told
    ("" when it reaches the gate), and the direct pipeline it runs as (None:
    through the sandboxed shell). The ONE rule :func:`run_command` refuses
    by and :func:`preflight` reads ahead of a plan. NEVER raises."""
    # -- the user's input is never taken over ------------------------------------
    # 2026-11-24 22:05: Hands could not press Return, so the planner ran
    # osascript + System Events keystrokes into TextEdit -- the front app and
    # the keyboard taken, around every guard Hands keeps. Refused before the
    # gate (never yellow, never approved): it is never the way (input_takeover).
    from backend.core import input_takeover
    try:
        takeover = input_takeover.refusal(plan)
        direct = input_takeover.direct_pipeline(plan) if not takeover else None
    except input_takeover.PolicyUnreadable as exc:
        logger.warning("[HeadlessCommand] the command policy could not be read (%s): nothing is run", exc)
        takeover, direct = "its safety could not be checked (the command policy could not be read)", None
    if takeover:
        return f"I didn't run that command: {takeover}", None

    # -- credentials are never read for the user --------------------------------
    # Whatever brain asked: the classifier calls `cat ~/.ssh/id_rsa` a safe
    # read, and it is -- of a private key. The stores are the ones code
    # under test is sealed from (process_session.credential_reason).
    touched = _credential_touch(plan, cwd)
    if touched:
        return f"I didn't run that command: {touched}, and I never read credentials.", None

    # -- the window manager is the Ghost Workspace's -----------------------------
    # 2026-11-17 08:22: the planner moved Notes to JARVIS's display with raw
    # `yabai -m window ... --display/--space`: no lease, so no way back, and
    # "show me" said JARVIS had no Notes. Windows move through the Ghost
    # Workspace, which records each one's way home; yabai is only read here.
    moves = _window_manager_change(plan)
    if moves:
        return (f"I didn't run that command: {moves}. Windows go to and from my display through my Ghost "
                "Workspace, which records how each one gets back: work in the app in the background "
                "(operate_app with background), or bring it back with show_me."), None
    return "", direct


def preflight(command: Any) -> str:
    """Why *command* would be refused before anything runs -- its structure,
    the user's input taken over, a credential read, the window manager --
    in the words :func:`run_command` would answer with; "" when it would
    reach the gate (where it may still be approved, declined or blocked).
    PURE and cheap, for a plan check: no wildcard is matched (nothing on
    disk is read), no process starts, nothing is shown. What it cannot tell
    without the files -- a credential behind a wildcard -- the run still
    refuses. NEVER raises."""
    from system_control.shell_structure import ShellStructureError, parse
    try:
        plan = parse(str(command or ""), cwd=os.path.expanduser("~"), expand=False)
    except ShellStructureError as exc:
        return f"I didn't run that command: {exc.reason}."
    except Exception as exc:  # noqa: BLE001 -- what cannot be read is not run
        return f"I didn't run that command: it could not be read ({type(exc).__name__})."
    try:
        return _refused_before_gate(plan, os.path.expanduser("~"))[0]
    except Exception as exc:  # noqa: BLE001
        return f"I didn't run that command: its safety could not be checked ({type(exc).__name__})."


def _window_manager_change(plan: Any) -> str:
    """Why a command of *plan* changes the desktop through yabai (anything
    but a read -- run directly or behind ``sudo`` / ``env``), or ""."""
    for command in plan.commands:
        argv = [str(w) for w in command.argv]
        at = _program_at(argv)
        if at is None or os.path.basename(argv[at]) != "yabai":
            continue
        rest = argv[at + 1:]
        if any(tuple(rest[:len(read)]) == read for read in _YABAI_READS):
            continue
        return f"it tells yabai to change the desktop ({' '.join(argv[at:at + 4])})"
    return ""


def _credential_touch(plan: Any, cwd: str) -> str:
    """Why a word or a redirection of *plan* names a credential, or ""."""
    from backend.core.ouroboros.governance.process_session import credential_paths, credential_reason

    stores = credential_paths()
    for command in plan.commands:
        words = list(command.argv[1:]) + [r.target for r in command.redirects if r.op not in (">&", "<&")]
        words += [value for _name, value in command.env]
        for word in words:
            for part in str(word).split("="):              # --key-file=~/.ssh/id_rsa
                reason = credential_reason(part, cwd=cwd, stores=stores) if part else ""
                if reason:
                    return reason
    return ""


def _unfinished_line(streams: Dict[str, _Stream]) -> str:
    """The last line printed, when it does not end in a newline (a prompt
    waits on the same line); "" otherwise."""
    for stream in (STDOUT, STDERR):
        text = streams[stream].text()
        if text and not text.endswith("\n"):
            tail = text.rsplit("\n", 1)[-1].strip()
            if tail:
                return tail
    return ""


async def _push(sink: Optional[EventSink], run_id: str, streams: Dict[str, _Stream], *,
                final: bool = False) -> None:
    """The lines each stream finished since the last push (clean, redacted);
    with *final*, what is left of the last line too. Whole lines only while
    it runs: a secret half-printed is not yet recognisable as one."""
    if sink is None:
        return
    for name, stream in streams.items():
        text = stream.text()
        upto = len(text) if final else text.rfind("\n") + 1
        if upto <= stream.sent:
            continue
        piece = _redacted(text[stream.sent:upto])
        stream.sent = upto
        if piece:
            await _emit(sink, {"type": "command_output", "run_id": run_id, "stream": name, "text": piece})


async def publish_to_page(event: Dict[str, Any]) -> None:
    """Show *event* on the JARVIS page (every connected client)."""
    from api.unified_websocket import get_ws_manager_if_initialized

    manager = get_ws_manager_if_initialized()
    if manager is not None:
        await manager.broadcast(event)


__all__ = ["AWAITING_INPUT", "CommandOutcome", "DECLINED", "FAILED", "FINISHED", "REFUSED", "TIMEOUT",
           "bounded", "clean", "preflight", "publish_to_page", "run_command"]

"""ov_cockpit - the window in which the operator watches the O+V that JARVIS started.

``ov_sibling`` starts O+V headless: nothing shows it working. The cockpit is
the ``ov`` command, which attaches to the running organism -- and until now
the operator had to open a terminal and type it after every boot.

This module opens that terminal. What it decides, and from what:

WHETHER (:func:`refusal`) -- a window is opened only for an organism THIS
kernel started and that is ready, for an operator who is at this Mac's own
desktop, and only when no cockpit is attached already. So not: when the
policy says no; for an adopted organism (the operator's own ``ov`` is its
cockpit); under a test run or CI; over SSH or a remote desktop; without a
desktop session on the console (and when that cannot be told, it is not
assumed); off macOS.

WHICH TERMINAL (:func:`chosen`) -- ``ov_cockpit.terminal``: a name from
``ov_cockpit.terminals``, or ``auto``: the terminal JARVIS itself was started
from (``TERM_PROGRAM`` matched against each entry's ``term_program``), else
``fallback``. Each terminal is DATA in the policy: the argv that opens a
script in it, with and without taking the keyboard focus. No terminal is
named in this code.

HOW (:func:`open_cockpit`) -- the command (this interpreter running the
``ov`` module, in the checkout) is written to a private script
(:func:`write_script`: every argument shell-quoted, 0700, replaced
atomically), and the terminal is asked to open THAT FILE. So no command text
is ever interpolated into a shell string or an AppleScript (the checkout's
path has a space in it), and no Automation permission is needed: opening a
document asks macOS for nothing. The opener runs through the spawn seam, off
the loop, and is waited for by its own exit, bounded by
``ov_cockpit.open_timeout_s``.

ONE WINDOW -- two things are asked before a window is opened, and neither is
a guess: the organism says how many cockpits are attached (:func:`attached`:
the ``cockpits`` field of its first frame), and the window this kernel -- or
the one before it -- opened says whether it is still running
(:func:`window_alive`: the ``ov`` in that window holds a lock on
:func:`lock_path` for its whole life, :func:`hold_window`, told where by
``LOCK_ENV`` in its script). Either one: no second window.

It NEVER raises and never fails a boot: what could not be done is returned
in words (:class:`Outcome`) and said once by the caller.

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
import shlex
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

# The one advisory-lock seam: real fcntl on POSIX, msvcrt-backed on Windows.
from backend.core import portable_fcntl as fcntl

logger = logging.getLogger(__name__)

AUTO = "auto"
#: The one placeholder of a terminal's argv: replaced, as a whole argument, by the script's path.
SCRIPT = "{script}"
SCRIPT_NAME = "ov_cockpit.command"          # ".command": what macOS terminals open as a program to run
LOCK_NAME = "ov_cockpit.window"
#: Where the ``ov`` in an opened window holds its lock (set by that window's script).
LOCK_ENV = "JARVIS_OV_COCKPIT_WINDOW"
#: The lock a window's ``ov`` holds: kept open for the life of the process.
_HELD: List[Any] = []
#: Environment that says nobody is at this Mac's own keyboard and screen for this process.
_TEST_ENV, _CI_ENV, _SSH_ENV = ("PYTEST_CURRENT_TEST",), ("CI",), ("SSH_CONNECTION", "SSH_TTY", "SSH_CLIENT")


@dataclass(frozen=True)
class Terminal:
    """One terminal program, as the policy describes it."""

    name: str
    term_program: str
    argv: Tuple[str, ...]
    argv_no_focus: Tuple[str, ...]


@dataclass(frozen=True)
class Outcome:
    opened: bool
    why: str
    terminal: str = ""


def _argv(found: Any, what: str) -> Tuple[str, ...]:
    if not isinstance(found, (list, tuple)) or not found:
        raise ValueError(f"{what} is a list of arguments")
    out = tuple(str(part) for part in found)
    if out.count(SCRIPT) != 1:
        raise ValueError(f"{what} names {SCRIPT} exactly once, as a whole argument")
    return out


def policy() -> Optional[Dict[str, Any]]:
    """``ov_cockpit`` from the policy file, checked whole; None when it is
    absent or does not hold (said why). NEVER raises."""
    try:
        from backend.core import policy_file
        found = policy_file.section("ov_cockpit")
        if not found:
            return None
        terminals: Dict[str, Terminal] = {}
        for name, entry in dict(found["terminals"]).items():
            terminals[str(name)] = Terminal(str(name), str(entry["term_program"]).strip(),
                                            _argv(entry["argv"], f"terminals.{name}.argv"),
                                            _argv(entry["argv_no_focus"], f"terminals.{name}.argv_no_focus"))
        wanted, fallback = str(found["terminal"]).strip(), str(found["fallback"]).strip()
        if wanted != AUTO and wanted not in terminals:
            raise ValueError(f"terminal {wanted!r} is not auto or one of terminals")
        if fallback not in terminals:
            raise ValueError(f"fallback {fallback!r} is not one of terminals")
        for flag in ("auto_open", "steal_focus"):
            if not isinstance(found[flag], bool):
                raise ValueError(f"{flag} is true or false")
        timings = {key: float(found[key]) for key in ("reconnect_grace_s", "open_timeout_s")}
        if min(timings.values()) <= 0:
            raise ValueError("reconnect_grace_s and open_timeout_s are above zero")
        return {"auto_open": found["auto_open"], "steal_focus": found["steal_focus"], "terminal": wanted,
                "fallback": fallback, "terminals": terminals, **timings}
    except Exception as exc:  # noqa: BLE001
        logger.warning("[OvCockpit] ov_cockpit in the policy does not hold (%s: %s): no window is opened",
                       type(exc).__name__, exc)
        return None


def chosen(found: Mapping[str, Any], env: Mapping[str, str]) -> Terminal:
    """The terminal to open: the one named, or (``auto``) the one JARVIS
    was started from, else the fallback."""
    terminals: Mapping[str, Terminal] = found["terminals"]
    if found["terminal"] != AUTO:
        return terminals[found["terminal"]]
    started_from = str(env.get("TERM_PROGRAM") or "").strip().lower()
    for terminal in terminals.values():
        if started_from and terminal.term_program.lower() == started_from:
            return terminal
    return terminals[found["fallback"]]


def argv_for(terminal: Terminal, script: Any, *, steal_focus: bool) -> List[str]:
    """The opener's argv, the script's path in place of the placeholder (a
    whole argument: never joined into another, never through a shell)."""
    template = terminal.argv if steal_focus else terminal.argv_no_focus
    return [str(script) if part == SCRIPT else part for part in template]


def command() -> List[str]:
    """What the window runs: this interpreter running ``ov attach
    --reconnect`` (not a name looked up on the window's PATH, which is not
    the kernel's). ``attach`` never starts an organism -- a bare ``ov``
    would cold-boot a second one, apart from the kernel's, if the kernel's
    went away while the window opened -- and ``--reconnect`` waits
    ``reconnect_grace_s`` for the organism to come back (a yield, a power
    tier, a restart) instead of leaving a dead window, and a second one."""
    return [sys.executable, "-m", "backend.core.ouroboros.cli.ov", "attach", "--reconnect"]


def script_path() -> Path:
    return _sd.get().runtime_dir / SCRIPT_NAME


def lock_path() -> Path:
    return _sd.get().runtime_dir / LOCK_NAME


def hold_window(env: Optional[Mapping[str, str]] = None) -> bool:
    """Called by ``ov`` as it starts: when it runs in a window JARVIS opened
    (``LOCK_ENV`` names the lock), hold that lock for the life of this
    process. True when held. NEVER raises: a cockpit runs without it."""
    try:
        named = str((os.environ if env is None else env).get(LOCK_ENV) or "").strip()
        if not named:
            return False
        path = Path(named)
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(path, "a")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        _HELD.append(handle)
        return True
    except Exception:  # noqa: BLE001
        return False


def window_alive(path: Optional[Any] = None) -> bool:
    """Is the ``ov`` of a window JARVIS opened still running (it holds the
    lock)? A lock that cannot be asked about is not "alive". NEVER raises."""
    try:
        target = Path(path) if path is not None else lock_path()
        if not target.exists():
            return False
        with open(target, "a") as handle:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        return False
    except Exception:  # noqa: BLE001
        return False


async def attached(socket: Any, *, timeout_s: float) -> Optional[int]:
    """How many cockpits the organism at *socket* says are attached (the
    ``cockpits`` field of its first frame), or None when it does not say --
    no answer in *timeout_s*, an older organism, not a count. NEVER raises
    but for a cancellation."""
    writer: Any = None
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(str(socket)), timeout=timeout_s)
        frame = json.loads(await asyncio.wait_for(reader.readline(), timeout=timeout_s))
        count = frame.get("cockpits") if isinstance(frame, dict) else None
        return count if isinstance(count, int) and not isinstance(count, bool) and count >= 0 else None
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001
        return None
    finally:
        if writer is not None:
            try:
                writer.close()
            except Exception:  # noqa: BLE001
                pass


def write_script(argv: Sequence[str], cwd: Any, path: Any, *, env: Optional[Mapping[str, str]] = None) -> Path:
    """Write the script the terminal opens: export *env*, ``cd`` to *cwd*,
    then ``exec`` *argv* -- every word shell-quoted, the file private (0700)
    and replaced atomically. Blocking. Raises ``OSError`` when it cannot be
    written, ``ValueError`` for a name that is not a shell variable's."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    exports = ""
    for name, value in (env or {}).items():
        if not str(name).isidentifier():
            raise ValueError(f"{name!r} is not a variable name")
        exports += f"export {name}={shlex.quote(str(value))}\n"
    body = ("#!/bin/sh\n" + exports +
            f"cd {shlex.quote(str(cwd))} || exit 1\n"
            f"exec {' '.join(shlex.quote(str(word)) for word in argv)}\n")
    handle, temporary = tempfile.mkstemp(dir=str(target.parent), prefix=target.name + ".")
    try:
        with os.fdopen(handle, "w") as out:
            out.write(body)
        os.chmod(temporary, 0o700)
        os.replace(temporary, target)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    return target


def _on_console() -> Optional[bool]:
    from backend.core import operator_presence
    return operator_presence._macos_session_on_console()


def _remote() -> bool:
    from backend.core import host_platform
    return host_platform.remote_session()


def refusal(found: Mapping[str, Any], env: Mapping[str, str], *, adopted: bool, attached: Optional[int],
            window: bool = False, platform: Optional[str] = None) -> str:
    """Why no window is opened ("" when one should be). Module docstring, WHETHER."""
    if not found["auto_open"]:
        return "switched off (ov_cockpit.auto_open)"
    if adopted:
        return "this O+V was not started by JARVIS: its own cockpit is the operator's"
    if attached is None:
        return "the O+V did not say whether a cockpit is attached"
    if attached > 0:
        return f"a cockpit is already attached ({attached})"
    if window:
        return "the cockpit window JARVIS opened is still running"
    for names, why in ((_TEST_ENV, "a test run"), (_CI_ENV, "CI"), (_SSH_ENV, "an SSH session")):
        if any(str(env.get(name) or "").strip() for name in names):
            return f"this is {why}: nobody is at this desktop for it"
    if (platform or sys.platform) != "darwin":
        return "windows are opened on macOS only"
    try:
        if _remote():
            return "the desktop is driven remotely"
        console = _on_console()
    except Exception as exc:  # noqa: BLE001
        return f"the desktop session could not be read ({type(exc).__name__})"
    if console is None:
        return "whether there is a desktop session could not be told"
    if not console:
        return "there is no desktop session on this Mac's console"
    return ""


def _run(argv: Sequence[str], timeout_s: float) -> Tuple[Optional[int], str]:
    """Run the opener through the spawn seam and wait for its exit. Blocking."""
    from backend.core import spawn_seam
    proc = spawn_seam.spawn(list(argv), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, start_new_session=True)
    try:
        _out, err = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        return None, f"did not finish in {timeout_s:g} s"
    return proc.returncode, (err or b"").decode("utf-8", "replace").strip()


async def open_cockpit(*, adopted: bool, attached: Optional[int], env: Optional[Mapping[str, str]] = None,
                       cwd: Optional[Any] = None, script: Optional[Any] = None, lock: Optional[Any] = None,
                       run: Optional[Callable[[Sequence[str], float], Tuple[Optional[int], str]]] = None) -> Outcome:
    """Open the cockpit's window if one should be (module docstring). NEVER
    raises but for a cancellation."""
    try:
        found = policy()
        if found is None:
            return Outcome(False, "ov_cockpit is not in the policy, or does not hold")
        environment = os.environ if env is None else env
        held_at = Path(lock) if lock is not None else lock_path()
        why_not = refusal(found, environment, adopted=adopted, attached=attached,
                          window=await asyncio.to_thread(window_alive, held_at))
        if why_not:
            return Outcome(False, why_not)
        terminal = chosen(found, environment)
        if cwd is None:
            from backend.core.ouroboros.cli import thin_client
            cwd = thin_client.repo_root()
        written = await asyncio.to_thread(lambda: write_script(
            command(), cwd, script if script is not None else script_path(), env={LOCK_ENV: str(held_at)}))
        argv = argv_for(terminal, written, steal_focus=found["steal_focus"])
        code, said = await asyncio.to_thread(run or _run, argv, found["open_timeout_s"])
        if code == 0:
            return Outcome(True, f"opened in {terminal.name}", terminal.name)
        detail = said or (f"exit {code}" if code is not None else "no exit code")
        return Outcome(False, f"{terminal.name} could not be asked to open it: {detail}", terminal.name)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 -- a window is a convenience: the boot goes on
        return Outcome(False, f"not opened: {type(exc).__name__}: {exc}")


__all__ = ["AUTO", "LOCK_ENV", "Outcome", "SCRIPT", "Terminal", "argv_for", "attached", "chosen", "command",
           "hold_window", "lock_path", "open_cockpit", "policy", "refusal", "script_path", "window_alive",
           "write_script"]

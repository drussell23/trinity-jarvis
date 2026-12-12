"""No test starts a process that acts on the operator's desktop.

2026-11-17: ``tests/core/test_runtime_task_orchestrator.py`` passed all 28 of
its tests while two of them did what their steps said. One opened the
operator's Google Chrome on a YouTube search (``open -a "Google Chrome"``).
The other started Playwright's browser driver, which launched the installed
Chrome; that Chrome died of a ``SIGTRAP`` 30 seconds later, and the crash
report named a ``node`` parent nobody could account for. The tests asserted
only how the request was split into steps, so nothing failed.

A guard per subsystem (BetterDisplay, yabai, Contacts, the desktop watcher)
closes one leak each, after it has hurt the operator. This one sits at the
process boundary instead. In a test session, starting any of these is
refused, and the test that tried fails, naming what it started:

- ``/usr/bin/open`` -- LaunchServices opens apps, URLs and files on the
  operator's screen;
- ``osascript`` -- it drives the operator's running apps;
- an app bundle's own executable (``*.app/Contents/MacOS/*``), such as Google
  Chrome or a Playwright Chromium started directly;
- Playwright's driver (``playwright/driver/``), whose only job is to start
  browsers;
- JARVIS asking one of the operator's running apps to quit
  (``core.desktop_close.QUIT_EVENT``, an audit event it raises before each
  quit, no process started), or pressing the close button of one of its
  windows (``WINDOW_CLOSE_EVENT``): refused for an app that was running
  before this session began; a test's own stand-in app (a pid no process
  holds) is not.

Nor does a test kill the operator's processes. 2026-11-19:
``tests/e2e/test_full_system.py`` ran ``killall -9 python3 python`` -- every
Python process the operator owned -- three times during a test run, and
ended the run each time. Refused:

- ``killall`` -- it signals every process of a name the operator owns;
- a shell command that kills by name (``sh -c "... killall ..."``,
  ``pkill`` inside a string): what it would reach cannot be told;
- ``pkill`` matching any process that was running before this test session
  began (``pgrep`` with the same pattern): the operator's editors, a running
  JARVIS or J-Prime. A ``pkill`` of the session's own processes -- even one
  a child has leaked and the system has adopted -- still runs; one whose
  reach cannot be measured is refused.

A test of a launcher fakes the process runner, so no real process starts
and nothing here is involved. A deliberate live run against the desktop sets
``JARVIS_TESTS_MAY_USE_DESKTOP=1`` (an outer setting; no test sets it).

And no test module starts a process when it is imported. 2026-11-27:
``tests/integration/test_jarvis.py`` started ``uvicorn backend.main:app
--port 8000`` at module scope and waited on it forever; every collection
(``--collect-only`` too) left one behind, and three, the oldest 31 hours old,
held J-Prime's port through a live boot. While pytest imports a test module
(:func:`importing`), every process start is refused, whatever it runs, and
the module's collection fails naming it -- even when the code swallowed the
refusal. ``JARVIS_TESTS_MAY_USE_DESKTOP`` does not lift this: a live run
starts its processes from a test or a fixture, which ends them.

Only this interpreter is guarded. An audit hook does not reach a child
process, and a child Python that starts one of these is not seen.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Dict, Iterator, List, Optional, Sequence

ALLOW_ENV = "JARVIS_TESTS_MAY_USE_DESKTOP"
EVENTS = ("subprocess.Popen", "os.posix_spawn", "os.spawn", "os.exec", "os.system")
#: core.desktop_close.QUIT_EVENT (a test pins the two equal).
QUIT_EVENT = "jarvis.desktop.quit"
#: core.desktop_close.WINDOW_CLOSE_EVENT: a window's close button about to be pressed (pid, window_id, title).
WINDOW_CLOSE_EVENT = "jarvis.desktop.window_close"


def quits_the_operators_app(args: tuple) -> Optional[str]:
    """Why asking app (pid, name) to quit would reach the operator's own, or None."""
    try:
        pid, name = int(args[0]), str(args[1])
    except Exception:  # noqa: BLE001 -- an event this cannot read is refused: it quits something
        return "it asks a running app to quit, and which cannot be read"
    older = _older_than_the_session([pid])
    return f"it asks the operator's running app {name} ({older[0]}) to quit" if older else None


def closes_the_operators_window(args: tuple) -> Optional[str]:
    """Why closing window (pid, window_id, title) would reach the operator's own, or None."""
    try:
        pid, title = int(args[0]), str(args[2])
    except Exception:  # noqa: BLE001 -- an event this cannot read is refused: it closes something
        return "it closes a window, and whose cannot be read"
    older = _older_than_the_session([pid])
    return f"it closes the operator's window {title!r} ({older[0]})" if older else None


@dataclass(frozen=True)
class Refusal:
    test: Optional[str]          # the node id, or None outside any test
    command: str
    why: str


_REFUSED: List[Refusal] = []    # not yet put on a test's report
_TAKEN: List[Refusal] = []      # put on the report of the test that made them
_installed = False
#: The test module being imported now (its node id), or None.
_IMPORTING: List[str] = []
#: The prefix a refusal made while a module was imported carries for "test".
IMPORT_PREFIX = "import of "


def allowed() -> bool:
    return os.environ.get(ALLOW_ENV, "").strip().lower() in ("1", "true", "yes")


def _resolved(program: str) -> str:
    if os.sep in program:
        return os.path.realpath(program)
    found = shutil.which(program)
    return os.path.realpath(found) if found else program


def acts_on_the_desktop(argv: Sequence[str]) -> Optional[str]:
    """Why starting ``argv`` would act on the operator's desktop, or None."""
    if not argv:
        return None
    path = _resolved(str(argv[0]))
    name = os.path.basename(path)
    if path == "/usr/bin/open":
        return "LaunchServices opens it on the operator's screen"
    if name == "osascript":
        return "AppleScript drives the operator's running apps"
    if ".app/Contents/MacOS/" in path:
        return f"it starts the app {path.split('.app/', 1)[0].rsplit('/', 1)[-1]}"
    if f"{os.sep}playwright{os.sep}driver{os.sep}" in path:
        return "Playwright's driver starts a browser"
    return None


_SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "fish"}
_KILL_BY_NAME = re.compile(r"(?<![\w.-])(killall|pkill)(?![\w.-])")
#: pkill's leading signal argument (``-9``, ``-KILL``), which pgrep does not take.
_SIGNAL_ARG = re.compile(r"^-(\d+|[A-Z][A-Z0-9]*)$")


def _session_started() -> float:
    """When this test session began: this interpreter's own start."""
    try:
        import psutil

        return psutil.Process(os.getpid()).create_time()
    except Exception:  # noqa: BLE001
        return 0.0


def _older_than_the_session(pids: Sequence[int]) -> List[str]:
    """The processes among *pids* that were running before this session
    began, as ``name(pid)``. One that cannot be inspected counts as older."""
    started = _session_started()
    older = []
    try:
        import psutil
    except Exception:  # noqa: BLE001
        return [f"pid {p}" for p in pids]
    for pid in pids:
        if pid == os.getpid():
            continue
        try:
            proc = psutil.Process(pid)
            if started == 0.0 or proc.create_time() < started:
                older.append(f"{proc.name()}({pid})")
        except psutil.NoSuchProcess:
            continue
        except Exception:  # noqa: BLE001
            older.append(f"pid {pid}")
    return older


def kills_beyond_this_session(argv: Sequence[str]) -> Optional[str]:
    """Why running ``argv`` would kill the operator's own processes, or None."""
    if not argv:
        return None
    name = os.path.basename(str(argv[0]))
    if name == "killall":
        return "killall signals every process of that name the operator owns"
    if name in _SHELLS and "-c" in argv:
        script = " ".join(str(a) for a in argv[list(argv).index("-c") + 1:])
        if _KILL_BY_NAME.search(script):
            return "a shell command that kills processes by name"
        return None
    if name != "pkill":
        return None
    query = [str(a) for a in argv[1:]]
    if query and _SIGNAL_ARG.match(query[0]):
        query = query[1:]
    pgrep = shutil.which("pgrep")
    if not pgrep:
        return "pkill's reach cannot be measured here (no pgrep)"
    try:
        found = subprocess.run([pgrep, *query], capture_output=True, text=True, timeout=10)
    except Exception as exc:  # noqa: BLE001
        return f"pkill's reach cannot be measured ({type(exc).__name__})"
    if found.returncode not in (0, 1):
        return f"pkill's reach cannot be measured (pgrep: {found.stderr.strip()[:80]})"
    pids = [int(p) for p in found.stdout.split() if p.isdigit()]
    older = _older_than_the_session(pids)
    if older:
        return f"pkill would reach processes running before this session: {', '.join(older[:6])}"
    return None


def _argv(event: str, args: tuple) -> Optional[List[str]]:
    """The command an audit event is about to run."""
    try:
        if event == "os.system":
            command = args[0]
            command = command.decode() if isinstance(command, bytes) else str(command)
            return command.split()
        if event == "subprocess.Popen":
            executable, argv = args[0], args[1]
        else:                                    # os.posix_spawn / os.spawn / os.exec
            executable, argv = args[0], args[1] if len(args) > 1 else None
        if isinstance(argv, (str, bytes)):
            argv = [argv]
        listed = [a.decode() if isinstance(a, bytes) else str(a) for a in (argv or [])]
        if executable is not None:
            exe = executable.decode() if isinstance(executable, bytes) else str(executable)
            listed = [exe] + listed[1:] if listed else [exe]
        return listed
    except Exception:  # noqa: BLE001 -- an event this cannot read is not refused
        return None


def _current_test() -> Optional[str]:
    if _IMPORTING:
        return IMPORT_PREFIX + _IMPORTING[-1]
    current = os.environ.get("PYTEST_CURRENT_TEST")
    return current.rsplit(" (", 1)[0] if current else None


@contextmanager
def importing(module: str) -> Iterator[None]:
    """While the body runs, *module* (a node id) is being imported: any process
    it starts is refused and recorded against ``IMPORT_PREFIX + module``."""
    _IMPORTING.append(module)
    try:
        yield
    finally:
        _IMPORTING.pop()


def _hook(event: str, args: tuple) -> None:
    if event in (QUIT_EVENT, WINDOW_CLOSE_EVENT) and not allowed():
        why = (quits_the_operators_app if event == QUIT_EVENT else closes_the_operators_window)(args)
        if why is not None:
            what = "quit" if event == QUIT_EVENT else "window close"
            _REFUSED.append(Refusal(_current_test(), f"{what} {args!r}"[:300], why))
            raise PermissionError(f"tests may not act on the operator's desktop ({why})")
        return
    if event not in EVENTS:
        return
    if _IMPORTING:
        argv = _argv(event, args) or [f"({event})"]
        why = "a test module starts no process when it is imported (start it in a test or a fixture)"
    else:
        if allowed():
            return
        argv = _argv(event, args)
        if not argv:
            return
        why = acts_on_the_desktop(argv) or kills_beyond_this_session(argv)
    if why is None:
        return
    command = " ".join(" ".join(argv).split())[:300]      # one line, however the script was written
    _REFUSED.append(Refusal(_current_test(), command, why))
    raise PermissionError(f"tests may not act on the operator's desktop ({why}): {command}")


try:
    import pytest as _pytest
except ImportError:  # pragma: no cover -- only a pytest session collects
    _pytest = None


def _collect_report(collector):  # type: ignore[no-untyped-def]
    """The collection hook (a hookwrapper; tests/conftest.py takes it by
    name): a test module whose import started a process fails its
    collection, naming what it started, even when it swallowed the refusal."""
    if _pytest is None or not isinstance(collector, _pytest.Module):
        yield
        return
    with importing(collector.nodeid):
        outcome = yield
    refusals = take(IMPORT_PREFIX + collector.nodeid)
    if refusals:
        report = outcome.get_result()
        report.outcome = "failed"
        report.longrepr = failure_text(refusals)
        report.result = []


pytest_make_collect_report = (_pytest.hookimpl(hookwrapper=True)(_collect_report)
                              if _pytest is not None else _collect_report)


def install() -> None:
    """Install the guard once per process (an audit hook cannot be removed)."""
    global _installed
    if not _installed:
        sys.addaudithook(_hook)
        _installed = True


def take(test: str) -> List[Refusal]:
    """The refusals made while ``test`` ran, not yet on its report."""
    mine = [r for r in _REFUSED if r.test == test]
    for refusal in mine:
        _REFUSED.remove(refusal)
    _TAKEN.extend(mine)
    return mine


def forget(test: str) -> List[Refusal]:
    """Drop ``test``'s refusals from the record without failing it: for a test
    of this guard, whose refusals are its subject."""
    mine = [r for r in _REFUSED + _TAKEN if r.test == test]
    _REFUSED[:] = [r for r in _REFUSED if r.test != test]
    _TAKEN[:] = [r for r in _TAKEN if r.test != test]
    return mine


def failure_text(refusals: Sequence[Refusal]) -> str:
    if refusals and all((r.test or "").startswith(IMPORT_PREFIX) for r in refusals):
        lines = ["Importing this test module started a process (tests/desktop_guard.py):"]
        tail = "Move it into a test or a fixture that ends it; importing must not run anything."
    else:
        lines = ["This test tried to act on the operator's desktop (tests/desktop_guard.py):"]
        tail = "Fake the launcher this path uses, or stand in for the step that reaches it."
    lines += [f"  refused: {r.command}\n    because {r.why}" for r in refusals]
    lines.append(tail)
    return "\n".join(lines)


def summary_lines() -> List[str]:
    by_test: Dict[str, List[Refusal]] = {}
    for refusal in _TAKEN + _REFUSED:
        by_test.setdefault(refusal.test or "(outside any test)", []).append(refusal)
    lines = []
    for test, refusals in sorted(by_test.items()):
        lines.append(f"{test}:")
        lines += [f"  {r.command}" for r in refusals]
    return lines


def reset() -> None:
    _REFUSED.clear()
    _TAKEN.clear()


__all__ = ["ALLOW_ENV", "IMPORT_PREFIX", "Refusal", "acts_on_the_desktop", "allowed", "failure_text", "forget",
           "importing", "install", "kills_beyond_this_session", "reset", "summary_lines", "take"]

"""
desktop_close - close an application, a window or an open file on the user's desktop.

The counterpart of desktop_open. A close is GRACEFUL: the program is asked
to close the way the user's own click on its X would ask (it can save, or
ask "save changes?"), never killed. What is closed is decided from what is
on the screen right now, never from a table of names in code:

* Windows -- the visible top-level windows (desktop_open's own enumeration),
  each known by its program's executable name, the product name the program
  declares about itself ("Microsoft Word" for WINWORD.EXE) and its title.
  A name that matches a PROGRAM closes all of that program's windows ("close
  firefox"); otherwise a name that matches a window's TITLE closes that
  window ("close notes.txt", "close my downloads folder"). Each gets
  WM_CLOSE, then the close is verified: a window still there after
  ``desktop.close.wait_max_s`` is reported, not forced.
* macOS -- a CLOSE closes WINDOWS, as the user's click on a window's red
  button does, and never quits the app: the windows on the screen now are
  listed by their app and title (the window server's own list), a name that
  matches an app closes every window of it, else a name that matches a
  window's title closes that window -- each by its own close button
  (``ax_windows.press_close``, through the CGEvent worker), then confirmed
  gone by asking the window server again. A window still there after
  ``desktop.close.wait_max_s`` is reported -- and when a "save changes?"
  sheet is on it, said so: the sheet is the user's to answer, never
  JARVIS's. 2026-11-25 22:28: "close Messages, do not quit it" quit
  Messages, and the reply said it had not.
  A QUIT (:func:`quit_target`, the ``quit_for_user`` capability -- only when
  the user asks to quit) asks the running application the name means
  (``ghost_hands.running_apps``) to quit as its own Quit menu would
  (``NSRunningApplication.terminate``: no keystroke, no focus taken, no
  script built from the name), then is verified by asking the system again;
  one still running is reported, not forced. A process that is part of
  macOS (``process_identity_verifier.is_system_process``) is never asked,
  nor one whose identity cannot be read.
* Linux -- the window manager's graceful close (``wmctrl -c``), else SIGTERM
  by process name.

What is SAID is the receipt (:meth:`CloseOutcome.describe`): which windows
went and that their app still runs, or that the app was quit -- never what
the request hoped for.

Names are matched with desktop_open.best_match, the same adaptive matching
opening uses. JARVIS never closes the windows it runs in: a window owned by
this process, one of its ancestors (the terminal it was started from) or a
Trinity-owned process is left alone and the reply says so. Every entry point
is async and never raises.
"""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import sys
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Set, Tuple

from backend.core.desktop_open import _norm, _run, best_match

logger = logging.getLogger(__name__)

_IS_WINDOWS = sys.platform == "win32"
_IS_MACOS = sys.platform == "darwin"


#: The audit event raised (``sys.audit``) just before JARVIS asks one of the
#: user's running applications to quit: (pid, name). Any audit hook sees the
#: act, and may refuse it by raising -- the test sessions' desktop guard does,
#: for an application that was running before the session began.
QUIT_EVENT = "jarvis.desktop.quit"
#: The same, just before one of the user's windows is asked to close by its
#: own close button: (pid, window_id, title).
WINDOW_CLOSE_EVENT = "jarvis.desktop.window_close"


def _timing() -> Dict[str, float]:
    """``desktop.close`` from the policy. Raises when it is missing: a close
    is then reported failed, never confirmed on a guessed wait."""
    from backend.core import policy_file

    found = dict(policy_file.section("desktop").get("close") or {})
    try:
        wait, first = float(found["wait_max_s"]), float(found["first_check_s"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("desktop.close.wait_max_s / first_check_s are not in the policy") from exc
    if wait <= 0 or first <= 0:
        raise ValueError("desktop.close is malformed")
    return {"wait_max_s": wait, "first_check_s": first}


def _close_wait_s() -> float:
    """How long closed windows may take to go (a save prompt keeps them)."""
    return _timing()["wait_max_s"]


def _close_poll_s() -> float:
    """The first look again after asking; each next one twice as late."""
    return _timing()["first_check_s"]


#: How each close was made (``CloseOutcome.method``).
QUIT = "terminate"                               # the app was asked to quit (macOS)
WINDOW = "ax_close"                              # windows closed by their own close button (macOS)


@dataclass(frozen=True)
class CloseOutcome:
    ok: bool
    target: str                                  # what was asked for
    closed: Tuple[str, ...] = ()                 # windows / programs that went
    still_open: Tuple[str, ...] = ()             # asked, but still there
    spared: Tuple[str, ...] = ()                 # JARVIS's own, left alone
    refused: Tuple[str, ...] = ()                # part of the operating system, left alone
    method: str = ""
    error: str = ""
    #: The windows still open BECAUSE they ask something -- a "save changes?"
    #: sheet on them -- left for the user to answer (a subset of still_open).
    asking: Tuple[str, ...] = ()
    #: The apps whose windows were closed, still running (a window close never quits).
    running: Tuple[str, ...] = ()

    @property
    def quit(self) -> bool:
        """Was an app QUIT (not only windows closed)?"""
        return self.method == QUIT and bool(self.closed)

    def describe(self) -> str:
        """The receipt, in words: what was done and verified -- never what the request hoped for."""
        parts: List[str] = []
        if self.method == QUIT:
            if self.closed:
                parts.append(f"Quit {_listing(self.closed)} -- it is no longer running")
            if self.still_open:
                parts.append(f"{_listing(self.still_open)} is still running -- it may be asking whether to save")
        elif self.method == WINDOW:
            if self.closed:
                parts.append(f"Closed the window{'s' if len(self.closed) > 1 else ''} {_quoted(self.closed)}"
                             + (f"; {_listing(self.running)} is still running" if self.running else ""))
            waiting = [t for t in self.still_open if t in self.asking]
            open_ = [t for t in self.still_open if t not in self.asking]
            if waiting:
                parts.append(f"{_quoted(waiting)} is asking whether to save -- I left that for you to answer")
            if open_:
                parts.append(f"{_quoted(open_)} is still open")
        else:
            if self.closed:
                parts.append(f"Closed {_listing(self.closed)}")
            if self.still_open:
                parts.append(f"{_listing(self.still_open)} is still open -- it may be "
                             "asking whether to save")
        if self.spared:
            parts.append(f"left {_listing(self.spared)} open: JARVIS is running in it")
        if self.refused:
            parts.append(f"left {_listing(self.refused)} running: it is part of the operating system")
        if not parts:
            parts.append(f"Could not close {self.target}: {self.error or 'nothing open matches'}")
        elif self.error:
            parts.append(self.error)
        return "; ".join(parts) + "."


def _quoted(titles: Sequence[str]) -> str:
    return _listing([f'"{t}"' for t in titles])


def _listing(items: Sequence[str]) -> str:
    items = list(dict.fromkeys(i for i in items if i))
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


# ---------------------------------------------------------------------------
# Windows
# ---------------------------------------------------------------------------

@dataclass
class _Window:
    hwnd: int
    title: str
    exe: str
    pid: int
    program: str = ""                            # the product name it declares
    names: Set[str] = field(default_factory=set)


def _win_window_pid(hwnd: int) -> int:
    import ctypes
    from ctypes import wintypes

    pid = wintypes.DWORD()
    ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def _win_exe_path(pid: int) -> str:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.windll.kernel32
    h = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(size.value)
        ok = kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size))
        return buf.value if ok else ""
    finally:
        kernel32.CloseHandle(h)


def _win_product_name(exe_path: str) -> str:
    """The FileDescription (else ProductName) an executable declares, "" if none."""
    import ctypes
    from ctypes import wintypes

    if not exe_path:
        return ""
    version = ctypes.windll.version
    size = version.GetFileVersionInfoSizeW(exe_path, None)
    if not size:
        return ""
    data = ctypes.create_string_buffer(size)
    if not version.GetFileVersionInfoW(exe_path, 0, size, data):
        return ""
    trans = ctypes.c_void_p()
    trans_len = wintypes.UINT()
    if not version.VerQueryValueW(data, "\\VarFileInfo\\Translation",
                                  ctypes.byref(trans), ctypes.byref(trans_len)) or not trans_len.value:
        return ""
    lang, codepage = ctypes.cast(trans, ctypes.POINTER(wintypes.WORD * 2)).contents
    for key in ("FileDescription", "ProductName"):
        value = ctypes.c_wchar_p()
        value_len = wintypes.UINT()
        sub = f"\\StringFileInfo\\{lang:04x}{codepage:04x}\\{key}"
        if version.VerQueryValueW(data, sub, ctypes.byref(value), ctypes.byref(value_len)) \
                and value_len.value and value.value and value.value.strip():
            return value.value.strip()
    return ""


def _win_windows() -> List[_Window]:
    from backend.core.desktop_open import _win_top_windows

    products: Dict[int, str] = {}
    windows: List[_Window] = []
    for hwnd, title, exe in _win_top_windows():
        pid = _win_window_pid(hwnd)
        if pid not in products:
            products[pid] = _win_product_name(_win_exe_path(pid))
        stem = os.path.splitext(exe)[0]
        windows.append(_Window(hwnd, title, exe, pid, products[pid] or stem,
                               {n for n in (stem, products[pid]) if n}))
    return windows


def _protected_pids() -> Set[int]:
    """This process and its ancestors: the windows JARVIS itself runs in."""
    pids = {os.getpid()}
    try:
        import psutil
        proc = psutil.Process()
        pids.update(p.pid for p in proc.parents())
    except Exception as exc:  # noqa: BLE001 -- without psutil only this process is known
        logger.debug("[DesktopClose] ancestry unavailable: %s", exc)
    return pids


def _is_jarvis(pid: int, protected: Set[int]) -> bool:
    """A process JARVIS runs in or depends on: this process, the terminal it
    was started from, or a process running Trinity's own code (J-Prime,
    Reactor). NOT "anything JARVIS started" -- an app JARVIS opened for the
    user is the user's to close."""
    if pid in protected:
        return True
    try:
        import psutil
        from backend.core.process_identity import is_trinity_process
        return is_trinity_process(psutil.Process(pid))
    except Exception:  # noqa: BLE001 -- unknown: not JARVIS's by evidence
        return False


def _choose_windows(target: str, windows: List[_Window]) -> Tuple[List[_Window], str]:
    """The windows *target* names: every window of the program it names, else
    the one window whose title it names. Returns (windows, "program"|"window")."""
    program_names = sorted({n for w in windows for n in w.names})
    program = best_match(target, program_names)
    if program is not None:
        wanted = _norm(program)
        return [w for w in windows if wanted in {_norm(n) for n in w.names}], "program"
    title = best_match(target, [w.title for w in windows])
    if title is not None:
        return [w for w in windows if w.title == title], "window"
    return [], ""


async def _close_windows(target: str) -> CloseOutcome:
    import ctypes

    user32 = ctypes.windll.user32
    windows = await asyncio.to_thread(_win_windows)
    chosen, how = _choose_windows(target, windows)
    if not chosen:
        return CloseOutcome(False, target, error="nothing open matches it")
    protected = await asyncio.to_thread(_protected_pids)
    spared = [w for w in chosen if _is_jarvis(w.pid, protected)]
    asked = [w for w in chosen if w not in spared]
    for w in asked:
        user32.PostMessageW(w.hwnd, 0x0010, 0, 0)  # WM_CLOSE: what the window's X sends
    from backend.core.adaptive_poll import until

    async def all_gone() -> Optional[bool]:
        return True if not any(user32.IsWindow(w.hwnd) for w in asked) else None
    await until(all_gone, budget_s=_close_wait_s(), first_pause_s=_close_poll_s())
    remaining = [w for w in asked if user32.IsWindow(w.hwnd)]

    def label(w: _Window) -> str:
        return w.program if how == "program" else w.title

    closed = tuple(dict.fromkeys(label(w) for w in asked if w not in remaining))
    return CloseOutcome(
        ok=bool(closed) and not remaining,
        target=target,
        closed=closed,
        still_open=tuple(dict.fromkeys(label(w) for w in remaining)),
        spared=tuple(dict.fromkeys(label(w) for w in spared)),
        method="wm_close",
    )


# ---------------------------------------------------------------------------
# macOS / Linux
# ---------------------------------------------------------------------------

def _mac_executable(app) -> str:
    """The path of *app*'s executable, "" when it cannot be read."""
    try:
        url = app.executableURL()
        return str(url.path() or "") if url is not None else ""
    except Exception:  # noqa: BLE001
        return ""


def _mac_gone(pid: int, bundle: str) -> bool:
    """Has the application *pid* (of *bundle*) ended? Asked of LaunchServices
    anew -- an ``NSRunningApplication`` held from before keeps the state it
    had unless the main run loop runs (``ghost_hands.running_apps``) -- and a
    pid now held by another program counts as ended."""
    from AppKit import NSRunningApplication

    now = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
    return now is None or bool(now.isTerminated()) or str(now.bundleIdentifier() or "") != bundle


def quit_mac_sync(target: str) -> CloseOutcome:
    """QUIT the application *target* names on macOS (blocking; :func:`quit_target`
    runs it off the event loop): every running instance of it, each asked to
    quit the way its own Quit menu would, then verified. Only for a request
    to quit: a close closes windows (:func:`close_target`).
    JARVIS's own processes are spared; a process of the operating system, or
    one whose identity cannot be read, is never asked. NEVER raises."""
    from backend.core.adaptive_poll import until_sync
    from backend.core.process_identity_verifier import is_system_process
    from backend.ghost_hands import running_apps

    try:
        from AppKit import NSRunningApplication

        pid = running_apps.pid_for(target)
        app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid) if pid is not None else None
        if app is None or app.isTerminated():
            return CloseOutcome(False, target, error="it is not running")
        bundle = str(app.bundleIdentifier() or "")
        instances = [a for a in running_apps.running() if bundle and str(a.bundleIdentifier() or "") == bundle] \
            or [app]
        protected = _protected_pids()
        asked, spared, refused, unread = [], [], [], []
        for each in instances:
            name = running_apps.display_name(each) or target
            pid_of, exe = int(each.processIdentifier()), _mac_executable(each)
            # The operating system first: launchd (pid 1) is also an ancestor of
            # JARVIS, and is refused as macOS's, not spared as JARVIS's.
            if is_system_process(exe.rsplit("/", 1)[-1], exe, pid_of) and (exe or pid_of <= 1):
                refused.append(name)
            elif _is_jarvis(pid_of, protected):
                spared.append(name)
            elif not exe:
                unread.append(name)          # not provably the user's program: never asked
            else:
                asked.append((each, name, pid_of))
        for each, name, pid_of in asked:
            sys.audit(QUIT_EVENT, pid_of, name)      # seen by every audit hook; one may refuse it
            each.terminate()
        until_sync(lambda: all(_mac_gone(p, bundle) for _a, _n, p in asked) or None,
                   budget_s=_close_wait_s(), first_pause_s=_close_poll_s())
        closed = tuple(dict.fromkeys(n for _a, n, p in asked if _mac_gone(p, bundle)))
        still = tuple(dict.fromkeys(n for _a, n, p in asked if not _mac_gone(p, bundle)))
        return CloseOutcome(ok=bool(closed) and not still, target=target, closed=closed, still_open=still,
                            spared=tuple(dict.fromkeys(spared)), refused=tuple(dict.fromkeys(refused)),
                            method=QUIT,
                            error=f"could not tell what {_listing(unread)} is, so it was left alone" if unread else "")
    except Exception as exc:  # noqa: BLE001
        return CloseOutcome(False, target, error=f"{type(exc).__name__}: {exc}")


def _mac_windows() -> List[_Window]:
    """The windows on the screen now of the apps a person works in, front to
    back: the window server's own list (``CGWindowListCopyWindowInfo``, on
    screen, the ordinary layer), each with its app's name, its title (""
    when it shows none) and its id. Blocking."""
    import Quartz
    from backend.ghost_hands.running_apps import display_name, regular

    names = {int(app.processIdentifier()): display_name(app) for app in regular()}
    out: List[_Window] = []
    for info in Quartz.CGWindowListCopyWindowInfo(
            Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
            Quartz.kCGNullWindowID) or []:
        pid = int(info.get("kCGWindowOwnerPID", -1))
        if int(info.get("kCGWindowLayer", 0)) != 0 or not names.get(pid):
            continue
        program = names[pid]
        out.append(_Window(hwnd=int(info.get("kCGWindowNumber", 0)), title=str(info.get("kCGWindowName") or ""),
                           exe="", pid=pid, program=program, names={program}))
    return out


def _actuator():
    from backend.ghost_hands.silent_actuator import SilentActuator
    return SilentActuator.get_instance()


async def _close_macos(target: str) -> CloseOutcome:
    """Close the WINDOWS *target* names (every window of the app it names,
    else the window it names by title), each by its own close button; the
    app keeps running. Confirmed by the window server; one still open is
    reported -- with the sheet on it when it asks whether to save."""
    from backend.core import window_presence
    from backend.core.adaptive_poll import until

    windows = await asyncio.to_thread(_mac_windows)
    chosen, how = _choose_windows(target, windows)
    if not chosen:
        return CloseOutcome(False, target, method=WINDOW, error="no window open on the screen matches it")
    protected = await asyncio.to_thread(_protected_pids)
    spared = [w for w in chosen if _is_jarvis(w.pid, protected)]
    asked: List[_Window] = []
    failed: List[str] = []
    actuator = _actuator()

    def label(w: _Window) -> str:
        return w.title or w.program

    for w in chosen:
        if w in spared:
            continue
        sys.audit(WINDOW_CLOSE_EVENT, w.pid, w.hwnd, w.title)   # seen by every audit hook; one may refuse it
        reply = await actuator.request({"cmd": "window_close", "pid": w.pid, "window_id": w.hwnd})
        if isinstance(reply, dict) and reply.get("ok"):
            asked.append(w)
        else:
            why = (reply or {}).get("reason") or (reply or {}).get("error") or "it could not be asked"
            failed.append(f"{label(w)}: {why}")

    def gone(w: _Window) -> bool:
        return window_presence.server_record(w.hwnd) is None

    async def all_gone() -> Optional[bool]:
        return True if all(await asyncio.to_thread(lambda: [gone(w) for w in asked])) else None
    await until(all_gone, budget_s=_close_wait_s(), first_pause_s=_close_poll_s())
    remaining = [w for w in asked if not await asyncio.to_thread(gone, w)]
    asking = []
    for w in remaining:
        said = await actuator.request({"cmd": "window_asks", "pid": w.pid, "window_id": w.hwnd})
        if isinstance(said, dict) and said.get("ok") and said.get("asks"):
            asking.append(label(w))
    closed = tuple(dict.fromkeys(label(w) for w in asked if w not in remaining))
    running = tuple(dict.fromkeys(w.program for w in asked if w not in remaining))
    return CloseOutcome(
        ok=bool(closed) and not remaining and not failed, target=target, closed=closed,
        still_open=tuple(dict.fromkeys(label(w) for w in remaining)), asking=tuple(dict.fromkeys(asking)),
        spared=tuple(dict.fromkeys(label(w) for w in spared)), running=running, method=WINDOW,
        error="; ".join(failed))


async def _close_linux(target: str) -> CloseOutcome:
    timeout = _close_wait_s()
    if shutil.which("wmctrl"):
        rc, out = await _run(["wmctrl", "-c", target], timeout)
        if rc == 0:
            return CloseOutcome(True, target, closed=(target,), method="wmctrl")
    rc, out = await _run(["pkill", "-TERM", "-i", "-x", target], timeout)
    if rc == 0:
        return CloseOutcome(True, target, closed=(target,), method="sigterm")
    return CloseOutcome(False, target, error=out.strip()[:120] or "nothing open matches it")


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

async def open_windows() -> List[Tuple[str, str]]:
    """(program, title) of what is open on the desktop now, top window first:
    the facts a request to close something is decided against. Empty where
    the platform's windows are not enumerated (the request's own words then
    name the target).

    On macOS: the apps a person works in, running now, the one in front
    first (``ghost_hands.running_apps``, asked of the system each time).
    2026-11-14 07:06, "close the application for messages": this listed
    nothing on a Mac, the close was left to a step argument the planner had
    not given, and it failed twice -- "nothing open matches" -- with Messages
    open."""
    try:
        if _IS_WINDOWS:
            return [(w.program, w.title) for w in await asyncio.to_thread(_win_windows)]
        if _IS_MACOS:
            return await asyncio.to_thread(_mac_programs)
    except Exception as exc:  # noqa: BLE001
        logger.debug("[DesktopClose] windows unreadable: %s", exc)
    return []


def _mac_programs() -> List[Tuple[str, str]]:
    """The apps a person works in (front first), then each titled window on
    the screen as (app, title): a close may name either."""
    from backend.ghost_hands.running_apps import display_name, regular

    programs = [(name, "") for name in (display_name(app) for app in regular()) if name]
    return programs + [(w.program, w.title) for w in _mac_windows() if w.title]


async def quit_target(target: str) -> CloseOutcome:
    """QUIT the application *target* names -- only for a request to quit it.
    On macOS it is asked to quit as its own Quit menu would; elsewhere a
    program's close is its quit (:func:`close_target`)."""
    target = (target or "").strip()
    if not target:
        return CloseOutcome(False, target, error="nothing was named to quit")
    try:
        if _IS_MACOS:
            return await asyncio.to_thread(quit_mac_sync, target)
        return await close_target(target)
    except Exception as exc:  # noqa: BLE001
        return CloseOutcome(False, target, error=f"{type(exc).__name__}: {exc}")


async def close_target(target: str) -> CloseOutcome:
    """Gracefully close what *target* names: a program's windows, a window
    or a file (on macOS: windows only -- the app is never quit by a close)."""
    target = (target or "").strip()
    if not target:
        return CloseOutcome(False, target, error="nothing was named to close")
    try:
        if _IS_WINDOWS:
            return await _close_windows(target)
        if _IS_MACOS:
            return await _close_macos(target)
        return await _close_linux(target)
    except Exception as exc:  # noqa: BLE001
        return CloseOutcome(False, target, error=f"{type(exc).__name__}: {exc}")


__all__ = ["QUIT", "QUIT_EVENT", "WINDOW", "WINDOW_CLOSE_EVENT", "CloseOutcome", "close_target", "open_windows",
           "quit_mac_sync", "quit_target"]

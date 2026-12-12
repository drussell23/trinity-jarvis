"""
desktop_open - put a web page, a search's results, a file or an app on the user's screen for them to see.

Five call sites used to shell out to macOS ``open`` / ``open -a`` / osascript
(runtime_task_orchestrator, ApplicationLauncherExecutor x2,
NavigationExecutor x2), so on any other OS nothing a command asked to open
ever opened. Each platform now answers with its OWN registry of what exists,
never a table of names in code:

* Windows
    - URL / file: handed to the shell (ShellExecute via a short-lived
      PowerShell) -> the user's default browser / the file's associated app,
      not a descendant of JARVIS.
    - URL in a named browser: the browsers Windows has registered under
      ``StartMenuInternet`` (each carries its own command line).
    - App: the Start-menu app index (``Get-StartApps``: classic and Store
      apps by display name, launched through ``shell:AppsFolder``), then
      PATH / ``App Paths`` via ShellExecute.
* macOS: ``open`` / ``open -a`` (activating an app already running), and
  the ``/Applications`` bundle as the last resort -- the behaviour the five
  call sites had.
* Linux: ``xdg-open`` for URLs and files; ``gtk-launch`` / PATH for apps.

Names are matched adaptively: exact, then the shortest whole-word
containment ("chrome" -> "Google Chrome", not "Chrome Remote Desktop"), then
a similarity cutoff (``JARVIS_APP_MATCH_CUTOFF``). The app index is cached
(``JARVIS_APP_INDEX_TTL_S``) and refreshed once on a miss, so an app
installed a minute ago is found. Every entry point is async and never raises:
the outcome says what happened and how.

What was opened is also brought IN FRONT, and the outcome names its window:
everything after an open (the vision loop's look, its clicks and typing)
acts on the foreground window, and on Windows a program started by a
background process does not get the foreground -- the vision loop once
typed a search into the terminal that was still in front.
"""
from __future__ import annotations

import asyncio
import difflib
import json
import logging
import os
import re
import shlex
import shutil
import sys
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

_IS_WINDOWS = sys.platform == "win32"
_IS_MACOS = sys.platform == "darwin"


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


@dataclass(frozen=True)
class OpenOutcome:
    ok: bool
    kind: str            # "url" | "path" | "app"
    target: str          # what was asked for
    resolved: str = ""   # what was actually opened (app display name, URL, path)
    method: str = ""     # how (shell_execute, apps_folder, browser_command, open, xdg-open, ...)
    error: str = ""
    # Title of the window the open produced, once it is in front.
    window: str = ""
    # True: that window holds the foreground. False: it could not be found or
    # brought forward -- callers must not act on the screen. None: this
    # platform's open activates the target itself and is not observed.
    in_front: Optional[bool] = None
    # The application now showing it, when known: the browser a URL opened
    # in (named and started), the application launched. "" when the OS chose
    # (a URL handed to the default handler) -- not a claim anyone can check.
    app: str = ""
    # The process the open produced or brought forward, when the system said.
    pid: Optional[int] = None
    # What the app was found to be showing once it was ready
    # (``app_readiness``: one of its four ready states), "" when not asked;
    # and that state in a sentence, for whoever works in the app next.
    readiness: str = ""
    ready_note: str = ""

    def handoff(self) -> Dict[str, Any]:
        """What the opened app is ready for, as typed fields for the step
        that comes next (``app_readiness.handoff``); {} when it was not asked."""
        if not self.readiness:
            return {}
        from backend.core.app_readiness import handoff
        return handoff(self.readiness)

    @property
    def evidenced(self) -> bool:
        """Whether the open is known to have produced what was asked for: a
        window was seen, or this platform does not observe windows. A launch
        command that returned 0 with no window to show for it is not."""
        return self.ok and (bool(self.readiness) or self.in_front is not False or bool(self.window))

    def describe(self) -> str:
        """What happened, as far as the evidence goes -- the words a reply is
        built from, so they never claim more than was observed."""
        shown = self.resolved or self.target
        if not self.ok:
            return f"Could not open {self.target}: {self.error or 'not found'}"
        # An app that is running and has said what it shows is OPEN, window
        # or none: the words say which, never "not confirmed".
        # Said as what it is ready FOR: a sentence that sounded like a
        # blocker ("no document window yet") was read as one (2026-11-23).
        if self.readiness == "ready_windowless":
            return f"Opened {shown}; it is ready, with no window open yet (a new document or window can be made)"
        if self.readiness == "ready_with_open_panel":
            return f"Opened {shown}; it is ready, at its Open dialog (New Document makes a document)"
        if self.readiness == "ready_minimized_or_other_space":
            return f"Opened {shown}; it is running, its windows minimised or on another Space"
        if self.in_front is None:
            return f"Opened {shown}"
        if self.in_front:
            return f'Opened {shown}; its window "{self.window}" is in front' if self.window \
                else f"Opened {shown}"
        if self.window:
            return f'Opened {shown}, but its window "{self.window}" could not be brought to the front'
        return (f"Started {shown}, but no window of it appeared within {_open_wait_s():.0f}s, "
                "so it is not confirmed open")


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------

_SCHEME_RE = re.compile(r"^[a-z][a-z0-9+.-]*:", re.IGNORECASE)


def looks_like_url(target: str) -> bool:
    """A URL with a scheme, or a bare host ("github.com/x"), never a path."""
    t = (target or "").strip()
    if not t or " " in t:
        return False
    if _SCHEME_RE.match(t) and not re.match(r"^[a-z]:[\\/]", t, re.IGNORECASE):
        return bool(urlparse(t).scheme)
    host = t.split("/", 1)[0]
    return "." in host and not Path(t).expanduser().exists()


def normalize_url(target: str) -> str:
    t = target.strip()
    return t if _SCHEME_RE.match(t) else f"https://{t}"


# ---------------------------------------------------------------------------
# Adaptive name matching (shared by apps and browsers)
# ---------------------------------------------------------------------------

def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (name or "").casefold()).strip()


def best_match(query: str, names: Sequence[str]) -> Optional[str]:
    """The entry in *names* the user most plausibly meant by *query*."""
    q = _norm(query)
    if not q or not names:
        return None
    from backend.core.action_contract import name_key

    normalized = {n: _norm(n) for n in names}
    # One name however it was split or heard ("text edit" / "TextEdit"):
    # ``action_contract.name_key``, the rule every other name match uses.
    exact = [n for n in names if name_key(n) == name_key(query)]
    if exact:
        return min(exact, key=len)
    q_words = set(q.split())
    contains = [n for n, v in normalized.items() if q_words <= set(v.split())]
    if contains:
        return min(contains, key=len)
    # The query names more than the entry does ("Mozilla Firefox" for the
    # Start-menu "Firefox"): the most specific entry wholly named by it.
    named = [n for n, v in normalized.items() if v and set(v.split()) <= q_words]
    if named:
        return max(named, key=lambda n: len(normalized[n].split()))
    cutoff = _env_float("JARVIS_APP_MATCH_CUTOFF", 0.75)
    by_norm: Dict[str, str] = {}
    for n, v in normalized.items():
        by_norm.setdefault(v, n)
    close = difflib.get_close_matches(q, list(by_norm), n=1, cutoff=cutoff)
    return by_norm[close[0]] if close else None


# ---------------------------------------------------------------------------
# Process helpers
# ---------------------------------------------------------------------------

async def _run(argv: List[str], timeout: float) -> Tuple[int, str]:
    """Run a short-lived opener and return (exit code, its output).

    Through ``core.bounded_subprocess``: spawned on a worker thread (a fork
    of this kernel on the loop thread stalls it), in its own process group,
    reaped whole on timeout -- and never raising. The asyncio version this
    replaces killed the child after a timeout with ``proc.kill()``, which
    raises ProcessLookupError when the child exited in that same instant:
    2026-11-13 10:27, WhatsApp opened while JARVIS reported "Could not open
    WhatsApp: ProcessLookupError". Outside the breaker: an open a person
    asked for gets a real attempt every time."""
    from backend.core.bounded_subprocess import run_bounded_async
    done = await run_bounded_async(argv, timeout=timeout, breaker=False)
    if done is None:
        return 124, f"{os.path.basename(argv[0])} did not finish within {timeout:.0f}s"
    out = (done.stdout or b"").decode(errors="replace")
    err = (done.stderr or b"").decode(errors="replace")
    return done.returncode, out or err


async def _spawn_detached(argv: List[str]) -> None:
    """Start a GUI program without waiting for it to exit."""
    await asyncio.create_subprocess_exec(
        *argv, stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
    )


async def _shell_open(target: str) -> Tuple[int, str]:
    """Windows: hand *target* (URL, file, folder, shell:AppsFolder\\ID) to the shell.

    ShellExecute through the short-lived PowerShell of ``_shell_start``, so
    what JARVIS opens FOR THE USER is not JARVIS's descendant (its cleanups
    stop descendants). ``explorer.exe <target>`` was used for that before; run
    from a non-shell process it ALSO opened a stray "Documents - File
    Explorer" window per call, and a URL did not reliably reach the browser.
    """
    return await _shell_start(target)


async def _shell_start(file_path: str, argument: Optional[str] = None) -> Tuple[int, str]:
    """Windows: Start-Process (ShellExecute) through a short-lived PowerShell:
    resolves PATH / App Paths names and passes an argument (a URL to a named
    browser), and the launched app outlives -- and does not descend from --
    JARVIS. Values travel as argv, never interpolated into the command text."""
    script = ("& { if ($args.Count -gt 1) { Start-Process -FilePath $args[0] -ArgumentList $args[1] } "
              "else { Start-Process -FilePath $args[0] } }")
    argv = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script, file_path]
    if argument:
        argv.append(argument)
    return await _run(argv, _launch_timeout())


def _launch_timeout() -> float:
    return _env_float("JARVIS_DESKTOP_OPEN_TIMEOUT_S", 15.0)


# ---------------------------------------------------------------------------
# Windows registries: Start-menu apps, registered browsers
# ---------------------------------------------------------------------------

class _TimedIndex:
    """A registry snapshot with a TTL and one refresh on a miss."""

    def __init__(self, ttl_env: str, ttl_default: float) -> None:
        self._ttl_env, self._ttl_default = ttl_env, ttl_default
        self._data: Dict[str, str] = {}
        self._loaded_at = 0.0
        self._lock = asyncio.Lock()

    async def get(self, loader, *, force: bool = False) -> Dict[str, str]:
        async with self._lock:
            ttl = _env_float(self._ttl_env, self._ttl_default)
            if force or not self._data or time.monotonic() - self._loaded_at > ttl:
                try:
                    self._data = await loader()
                    self._loaded_at = time.monotonic()
                except Exception as exc:  # noqa: BLE001 -- keep the last good snapshot
                    logger.warning("[DesktopOpen] index refresh failed: %s", exc)
            return dict(self._data)


_start_apps = _TimedIndex("JARVIS_APP_INDEX_TTL_S", 300.0)
_browsers = _TimedIndex("JARVIS_APP_INDEX_TTL_S", 300.0)


async def _load_start_apps() -> Dict[str, str]:
    """Display name -> AppUserModelID, from the Start menu (classic + Store)."""
    rc, out = await _run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
         "Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress"],
        timeout=_launch_timeout(),
    )
    if rc != 0 or not out.strip():
        raise RuntimeError(f"Get-StartApps rc={rc}: {out[:200]}")
    rows = json.loads(out)
    if isinstance(rows, dict):
        rows = [rows]
    return {r["Name"]: r["AppID"] for r in rows if r.get("Name") and r.get("AppID")}


async def _load_browsers() -> Dict[str, str]:
    """Display name -> open command, for every browser Windows has registered."""
    def _read() -> Dict[str, str]:
        import winreg

        found: Dict[str, str] = {}
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                root = winreg.OpenKey(hive, r"SOFTWARE\Clients\StartMenuInternet")
            except OSError:
                continue
            with root:
                for i in range(winreg.QueryInfoKey(root)[0]):
                    key = winreg.EnumKey(root, i)
                    try:
                        with winreg.OpenKey(root, key) as k:
                            try:
                                name = winreg.QueryValueEx(k, "")[0] or key
                            except OSError:
                                name = key
                        with winreg.OpenKey(root, key + r"\shell\open\command") as c:
                            command = winreg.QueryValueEx(c, "")[0]
                    except OSError:
                        continue
                    found.setdefault(name, command)
        return found

    return await asyncio.to_thread(_read)


async def _resolve_indexed(index: _TimedIndex, loader, name: str) -> Optional[Tuple[str, str]]:
    entries = await index.get(loader)
    match = best_match(name, list(entries))
    if match is None:
        entries = await index.get(loader, force=True)   # installed since the snapshot?
        match = best_match(name, list(entries))
    return (match, entries[match]) if match else None


def _command_argv(command: str) -> List[str]:
    """argv of a registered open command (quotes honoured, Windows rules)."""
    return [part.strip('"') for part in shlex.split(command, posix=False)]


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

async def installed_browsers() -> List[Tuple[str, bool]]:
    """(name, is_default) of the web browsers this machine has registered --
    facts for a decision that names one ("open a web browser"). The default
    is the one the OS opens links in. Empty where browsers are not
    enumerated."""
    if not _IS_WINDOWS:
        return []
    try:
        browsers = await _browsers.get(_load_browsers)
        handler = await asyncio.to_thread(_win_url_handler_exe)
    except Exception as exc:  # noqa: BLE001
        logger.debug("[DesktopOpen] browsers unreadable: %s", exc)
        return []
    out: List[Tuple[str, bool]] = []
    for name, command in browsers.items():
        argv = _command_argv(command)
        exe = os.path.basename(argv[0]).lower() if argv else ""
        out.append((name, bool(handler) and exe == handler))
    return out


def preferred_browser() -> Optional[str]:
    """The browser URLs open in: JARVIS_DEFAULT_BROWSER when set; otherwise
    Google Chrome on macOS (v283.3: JARVIS's own UI runs there) and the
    operating system's default browser everywhere else (None)."""
    explicit = os.environ.get("JARVIS_DEFAULT_BROWSER", "").strip()
    if explicit:
        return explicit
    return "Google Chrome" if _IS_MACOS else None


async def open_url(url: str, *, browser: Optional[str] = None) -> OpenOutcome:
    """Open *url* in *browser* if named and installed, else the default browser."""
    url = normalize_url(url)
    try:
        if _IS_WINDOWS:
            if browser:
                hit = await _resolve_indexed(_browsers, _load_browsers, browser)
                if hit:
                    name, command = hit
                    argv = _command_argv(command)
                    if argv:
                        async def _named() -> OpenOutcome:
                            rc, out = await _shell_start(argv[0], url)
                            if rc == 0:
                                return OpenOutcome(True, "url", url, f"{url} in {name}", "browser_command", app=name)
                            return OpenOutcome(False, "url", url, error=out.strip()[:120])
                        named = await _opened_in_front(_named(), os.path.basename(argv[0]))
                        if named.ok:
                            return named
                        logger.info("[DesktopOpen] %s did not start (%s); using the default",
                                    name, named.error)
                else:
                    logger.info("[DesktopOpen] browser %r not registered; using the default", browser)

            async def _default() -> OpenOutcome:
                rc, out = await _shell_open(url)
                return OpenOutcome(rc == 0, "url", url, url, "shell", "" if rc == 0 else out.strip()[:160])
            return await _opened_in_front(_default(), await asyncio.to_thread(_win_url_handler_exe))
        if _IS_MACOS:
            if browser:
                async def _in_browser() -> OpenOutcome:
                    rc, _ = await _run(["open", "-a", browser, url], _launch_timeout())
                    return OpenOutcome(rc == 0, "url", url, f"{url} in {browser}", "open -a", app=browser)
                named = await _opened_in_front(_in_browser(), app=browser)
                if named.ok:
                    return named

            async def _default_mac() -> OpenOutcome:
                rc, out = await _run(["open", url], _launch_timeout())
                return OpenOutcome(rc == 0, "url", url, url, "open", "" if rc == 0 else out.strip())
            return await _opened_in_front(_default_mac())
        rc, out = await _run(["xdg-open", url], _launch_timeout())
        return OpenOutcome(rc == 0, "url", url, url, "xdg-open", "" if rc == 0 else out.strip())
    except Exception as exc:  # noqa: BLE001
        return OpenOutcome(False, "url", url, error=f"{type(exc).__name__}: {exc}")


def resolve_path(candidate: str) -> Optional[Path]:
    """The existing file or folder *candidate* means, or None.

    As given when it exists; otherwise the entry of its parent folder that
    best_match says the user meant -- a model asked for "notes" on the
    desktop names ``Desktop\\notes`` while the file is ``notes.txt``. Only the
    last component is matched, against what that folder really holds.
    """
    if not (candidate or "").strip():
        return None
    path = Path(os.path.expandvars(candidate.strip())).expanduser()
    if path.exists():
        return path
    parent = path.parent
    if not parent.is_dir():
        return None
    try:
        entries = {child.name: child for child in parent.iterdir()}
    except OSError:
        return None
    name = best_match(path.name, list(entries)) or best_match(path.stem, list(entries))
    return entries[name] if name else None


async def open_path(path: str) -> OpenOutcome:
    """Open a file or folder with the platform's associated application."""
    p = str(Path(path).expanduser())
    try:
        if not Path(p).exists():
            return OpenOutcome(False, "path", p, error="no such file or folder")
        if _IS_WINDOWS:
            async def _shell() -> OpenOutcome:
                rc, out = await _shell_open(p)
                return OpenOutcome(rc == 0, "path", p, p, "shell", "" if rc == 0 else out.strip()[:160])
            return await _opened_in_front(_shell())
        argv = ["open", p] if _IS_MACOS else ["xdg-open", p]

        async def _associated() -> OpenOutcome:
            rc, out = await _run(argv, _launch_timeout())
            return OpenOutcome(rc == 0, "path", p, p, argv[0], "" if rc == 0 else out.strip())
        return await _opened_in_front(_associated())
    except Exception as exc:  # noqa: BLE001
        return OpenOutcome(False, "path", p, error=f"{type(exc).__name__}: {exc}")


async def open_app(name: str, *, background: bool = False) -> OpenOutcome:
    """Launch (or bring forward) the application the user called *name*.
    *background* (macOS): launch it without bringing it forward
    (``open -g``) and without placing its window -- JARVIS's own display
    takes it (backend.core.ghost_placement); an app that activates itself
    anyway is given back by the caller, on the watch's event."""
    name = (name or "").strip()
    if not name:
        return OpenOutcome(False, "app", name, error="no application named")
    try:
        if _IS_WINDOWS:
            return await _opened_in_front(_open_app_windows(name))
        if _IS_MACOS:
            if background:
                return await _open_app_macos(name, background=True)
            return await _opened_in_front(_open_app_macos(name), app=name)
        return await _open_app_linux(name)
    except Exception as exc:  # noqa: BLE001
        return OpenOutcome(False, "app", name, error=f"{type(exc).__name__}: {exc}")


# ---------------------------------------------------------------------------
# Bringing what was opened to the front
# ---------------------------------------------------------------------------

def _open_wait_s() -> float:
    """How long an opened program may take to show (or retitle) its window."""
    return _env_float("JARVIS_OPEN_WINDOW_WAIT_S", 10.0)


def _open_poll_s() -> float:
    return _env_float("JARVIS_OPEN_WINDOW_POLL_S", 0.1)


def _win_exe_of(pid: int) -> str:
    """Lower-case executable basename of *pid*, "" when it cannot be read."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.windll.kernel32
    h = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value).lower()
        return ""
    finally:
        kernel32.CloseHandle(h)


def _win_top_windows() -> List[Tuple[int, str, str]]:
    """(hwnd, title, owner exe) of visible, unowned, titled top-level windows,
    top of the z-order first."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    found: List[Tuple[int, str, str]] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _visit(hwnd, _):
        if user32.IsWindowVisible(hwnd) and not user32.GetWindow(hwnd, 4):  # GW_OWNER
            n = user32.GetWindowTextLengthW(hwnd)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                found.append((int(hwnd), buf.value, _win_exe_of(pid.value)))
        return True

    user32.EnumWindows(_visit, 0)
    return found


def _win_url_handler_exe() -> str:
    """Executable the user's default browser runs as (UserChoice for https)."""
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations"
                            r"\https\UserChoice") as k:
            prog_id = winreg.QueryValueEx(k, "ProgId")[0]
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, rf"{prog_id}\shell\open\command") as k:
            command = winreg.QueryValueEx(k, "")[0]
    except OSError:
        return ""
    argv = _command_argv(command)
    return os.path.basename(argv[0]).lower() if argv else ""


def _win_foreground() -> int:
    import ctypes
    return int(ctypes.windll.user32.GetForegroundWindow() or 0)


def _win_bring_forward(hwnd: int) -> bool:
    """Give *hwnd* the foreground and report whether it holds it.

    Windows grants the foreground only to the thread that owns the current
    input state; attaching to the foreground thread's input for the call is
    how a process that is about to drive the UI acquires that state.
    """
    import ctypes

    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    me = kernel32.GetCurrentThreadId()
    fg_thread = user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), None)
    attached = bool(fg_thread and fg_thread != me and user32.AttachThreadInput(me, fg_thread, True))
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(me, fg_thread, False)
    return _win_foreground() == hwnd


def _open_settle_s() -> float:
    """How long a window's title must hold still to count as loaded."""
    return _env_float("JARVIS_OPEN_TITLE_SETTLE_S", 0.6)


def _win_title(hwnd: int) -> str:
    return next((t for h, t, _ in _win_top_windows() if h == hwnd), "")


def _names_address(title: str, url: str) -> bool:
    """True while a browser's title is still the address it was given: a
    page that has loaded has a title of its own."""
    if not url:
        return False
    parsed = urlparse(url)
    address = (parsed.netloc + parsed.path).lower().removeprefix("www.").rstrip("/")
    return bool(address) and address in title.lower()


async def _settled_title(hwnd: int, title: str, deadline: float, url: str = "") -> str:
    """Wait until *hwnd* shows a loaded page: its title has its own name (not
    the address it was given) and holds still; return that title.

    The first changes a browser shows are "Untitled - Google Chrome", then the
    bare address: the page has not loaded. Handing that moment over put a
    half-drawn page in front of the eyes, which clicked what they imagined --
    a bookmark -- and went looking for a tab called "Untitled".
    """
    loop = asyncio.get_running_loop()
    stable_since = loop.time()
    while loop.time() < deadline:
        await asyncio.sleep(_open_poll_s())
        now = await asyncio.to_thread(_win_title, hwnd)
        if now != title:
            title, stable_since = now, loop.time()
        elif loop.time() - stable_since >= _open_settle_s() and not _names_address(title, url):
            return title
    return title


async def _opened_in_front(open_coro, handler_exe: str = "", app: str = "") -> OpenOutcome:
    """Run an open, then find the window it produced -- in front, where the
    user can see it. Windows and macOS each answer with their own evidence
    (*handler_exe* is Windows', *app* macOS'); elsewhere the open's own word."""
    if _IS_WINDOWS:
        return await _opened_in_front_windows(open_coro, handler_exe)
    if _IS_MACOS:
        return await _opened_where_seen_macos(open_coro, app)
    return await open_coro


async def _opened_where_seen_macos(open_coro, app: str = "") -> OpenOutcome:
    """macOS: run an open, then -- from the desktop watch (backend.core.
    desktop_watch: macOS's own notifications) -- the window it put in front,
    and put that window where the user can SEE it.

    *app* is the application expected in front (the app opened, the browser
    named); without one, the first change of front window after the open is
    what it produced. A window that is off every display, or on JARVIS's own
    virtual display (``own_hardware``), is moved onto the user's display --
    the one they were working on, else their main one -- sized to fit its
    visible area (2026-11-13: Notes opened on the ghost display; the hands,
    the eyes and the user all looked for it on the user's screen).

    Without the watch the open's word is all there is (``in_front`` None, as
    before). Waits on evidence, bounded by JARVIS_OPEN_WINDOW_WAIT_S.
    """
    from backend.core import app_readiness, desktop_watch as dw

    watch = dw.get_desktop_watch()
    watching = bool(watch.start() and watch.live)
    before = watch.state if watching else None
    outcome = await open_coro
    if not outcome.ok:
        return outcome
    state = None
    if app:
        # A named app is ASKED what it is showing (``app_readiness``): it has
        # launched and answers, and it has a window, the Open dialog, windows
        # that are elsewhere, or none at all. Every one of those is an answer
        # -- 2026-11-23, TextEdit came up with no window and the wait for "a
        # window with a frame" ran out its whole 10 s; 2026-11-13, Notes was
        # already in front on the ghost display and the wait for it to come
        # forward ran out the same way.
        ready = await app_readiness.settle(app, pid=outcome.pid)
        if ready.state == app_readiness.READY_MINIMIZED_OR_OTHER_SPACE:
            ready = await _brought_forward(app, ready)
        if ready.ready:
            outcome = replace(outcome, pid=ready.pid or outcome.pid, readiness=ready.state,
                              ready_note=ready.said(outcome.resolved or app))
            if ready.state not in app_readiness.SHOWING or ready.frame is None or not watching:
                return replace(outcome, window=ready.window, in_front=True if ready.front else None)
            state = _state_of(watch, app, ready)
        elif ready.state != app_readiness.UNKNOWN:
            logger.info("[DesktopOpen] %s is %s after %.0fs", outcome.resolved or app, ready.state,
                        ready.waited_ms / 1000.0)
            return replace(outcome, pid=ready.pid or outcome.pid, in_front=False)
    if not watching:
        return outcome
    if state is None and app:
        state = await _window_of_app(watch, app)          # what the app could not be asked: its window, directly
    if state is None:
        # An open whose app is not known (a URL in the default browser, a
        # file) waits for a change of front window.
        state = await _front_after(watch, before, app, asyncio.get_running_loop().time() + _open_wait_s())
    if state is None:
        logger.info("[DesktopOpen] nothing new came to the front for %s within %.0fs",
                    outcome.resolved or outcome.target, _open_wait_s())
        return outcome
    seen = state.on_user_display(state.frame)
    if seen is False:
        placed = await place_window(state, before)
        if placed is None:
            logger.info("[DesktopOpen] %s's window is out of the user's sight and could not be moved",
                        state.app)
            return replace(outcome, window=state.window, in_front=False)
        logger.info("[DesktopOpen] moved %s's window onto the user's display (%s -> %s)",
                    state.app, list(state.frame or ()), placed)
        return replace(outcome, window=state.window, in_front=True)
    return replace(outcome, window=state.window, in_front=True if seen else None)


def _state_of(watch: Any, app: str, ready: Any) -> Any:
    """The desktop as the watch knows it, with *app*'s window as it said it
    is (``app_readiness.Readiness``): its pid, title, frame, id."""
    from dataclasses import replace as _with

    from backend.core.desktop_watch import DesktopState

    base = watch.state or DesktopState()
    return _with(base, app=app, pid=ready.pid, window=ready.window, window_id=ready.window_id,
                 frame=tuple(int(v) for v in ready.frame), bundle=base.bundle if base.pid == ready.pid else "")


async def _brought_forward(app: str, ready: Any) -> Any:
    """*app* has windows and none of them here (minimised, hidden, another
    Space): brought forward by the system's own means (the worker's
    ``app_focus``: unhide, out of the Dock, raise, activate), then asked
    again until a window shows -- its learned settle, on evidence. What it
    is showing after that, whatever it is."""
    from backend.core import app_readiness, turn_trace
    from backend.core.adaptive_poll import until
    from backend.ghost_hands.silent_actuator import SilentActuator

    actuator = SilentActuator.get_instance()
    async with turn_trace.span("app.focus", app=app) as stage:
        reply = await actuator.request({"cmd": "app_focus", **({"pid": ready.pid} if ready.pid else {"app": app})})
        if not reply.get("ok"):
            turn_trace.annotate(stage, outcome="not_brought_forward", error=str(reply.get("error") or "")[:120])
            return ready

        async def showing() -> Any:
            seen = await app_readiness.observe(app, pid=ready.pid, actuator=actuator)
            return seen if seen.state in app_readiness.SHOWING else None

        shown = await until(showing, budget_s=app_readiness.settle_s(app), first_pause_s=app_readiness.first_ask_s())
        after = shown or await app_readiness.observe(app, pid=ready.pid, actuator=actuator)
        turn_trace.annotate(stage, outcome=after.state, unminimized=bool(reply.get("unminimized")),
                            front=bool(reply.get("front")))
        return after if after.ready else ready


async def _window_of_app(watch: Any, app: str) -> Any:
    """The desktop as the watch knows it, with *app*'s window -- its pid,
    title, frame and window-server id -- asked directly; None when it cannot
    be told (not running, no window, no Accessibility)."""
    from dataclasses import replace as _with

    from backend.core.desktop_watch import DesktopState
    from backend.ghost_hands.silent_actuator import SilentActuator

    reply = await SilentActuator.get_instance().request({"cmd": "ax_window", "app": app})
    frame = reply.get("frame") if reply.get("ok") else None
    if not frame:
        return None
    base = watch.state or DesktopState()
    return _with(base, app=app, pid=reply.get("pid"), window=str(reply.get("window") or ""),
                 window_id=reply.get("window_id"), frame=tuple(int(v) for v in frame),
                 bundle=base.bundle if base.pid == reply.get("pid") else "")


async def _front_after(watch: Any, before: Any, app: str, deadline: float) -> Any:
    """The desktop state once what the open produced is in front with its
    window, or the last state that shows it in front (its window not yet
    known) when *deadline* comes; None when nothing qualified."""
    from backend.core import desktop_watch as dw
    from backend.core.action_contract import names_match

    def produced(state: Any) -> bool:
        if state is None or not state.app:
            return False
        if app:
            return names_match(app, state.app) or names_match(app, state.bundle)
        return before is None or state.window_key() != before.window_key() or state.app != before.app

    loop = asyncio.get_running_loop()
    seen = None
    while True:
        state = watch.state
        if produced(state):
            seen = state
            if state.frame is not None:
                return state
        left = deadline - loop.time()
        if left <= 0:
            return seen
        await watch.next_event((dw.APP_ACTIVATED, dw.WINDOW_CHANGED), timeout=left)


def target_display(state: Any, before: Any) -> Optional[Dict[str, Any]]:
    """The user's display a window should be on: the one they were working on
    (the window in front before, *before*), else their main one; None when
    no display of theirs is known."""
    displays = state.user_displays()
    if not displays:
        return None
    was = state.display_of(before.frame) if before is not None and before.frame else None
    return was if was in displays else displays[0]


def visible_frame_for(state: Any, before: Any) -> Optional[List[int]]:
    """Where on :func:`target_display` to put *state*'s window (:func:`fit_into`)."""
    display = target_display(state, before)
    return fit_into(state.frame, display) if display is not None and state.frame else None


async def place_window(state: Any, before: Any) -> Optional[List[int]]:
    """Put *state*'s front window on the user's display (:func:`target_display`)
    -- moved by :func:`move_to_display` -- and bring it into their sight; its
    frame once it is there, or None when it did not end there. Shared with
    ``core.ghost_guard``. Success is the window SEEN on the user's display
    (the desktop watch reports the front window's moves); the window is then
    focused so macOS shows that display the Space holding it (a window behind
    a full-screen app is on the display, not in sight)."""
    display = target_display(state, before)
    if display is None or not state.frame:
        return None

    async def seen(st: Any) -> Optional[List[int]]:
        return await _seen_on(st, display)
    frame = await move_to_display(state, display, visible_frame_for(state, before), seen)
    if frame:
        await _show(state)
    return frame


def fit_into(frame: Any, display: Dict[str, Any]) -> Optional[List[int]]:
    """Where on *display* a window of *frame*'s size goes: its own size, no
    larger than the display's visible area, centred."""
    if not frame or display is None:
        return None
    vx, vy, vw, vh = display.get("visible") or display["frame"]
    w, h = min(frame[2], vw), min(frame[3], vh)
    return [int(vx + (vw - w) / 2), int(vy + (vh - h) / 2), int(w), int(h)]


async def move_to_display(state: Any, display: Dict[str, Any], target: Optional[List[int]],
                          seen: Callable[[Any], Awaitable[Optional[List[int]]]]) -> Optional[List[int]]:
    """Move *state*'s window onto *display* (to *target*, [x, y, w, h]) through
    the WINDOW MANAGER THAT OWNS IT -- never bringing it into sight; *seen*
    says where it is once it got there (the caller's evidence: the watch for
    the front window, the app asked directly for one that is not). Its frame
    there, or None.

    A window yabai tiles is moved by yabai (``window <id> --display <n>``):
    moved any other way, yabai puts it back in its tile -- measured
    2026-11-13, an Accessibility move of Notes held for under 250 ms. yabai
    refuses when the display shows a full-screen app (it moves a window to
    the display's VISIBLE Space; with SIP on it cannot reach another): then
    yabai stops tiling it, it is moved through Accessibility -- macOS puts it
    on that display's own desktop Space -- and yabai tiles it again there, so
    the layout is kept. Any other window is moved through Accessibility (the
    CGEvent worker's ``ax_place``, which reports the frame once it has
    settled)."""
    if display is None or not state.frame or target is None:
        return None
    if state.window_id is None and state.pid is not None:
        # No window-server id (the watch could not match one at activation):
        # asked directly, or yabai's ownership of the window cannot be told
        # -- and a window it tiles, moved any other way, goes back.
        from dataclasses import replace as _with
        from backend.ghost_hands.silent_actuator import SilentActuator
        reply = await SilentActuator.get_instance().request({"cmd": "ax_window", "pid": state.pid})
        if reply.get("ok") and reply.get("window_id") is not None:
            state = _with(state, window_id=reply["window_id"])
    wid = str(state.window_id)
    if await _yabai_tiles(state.window_id):
        index = await _yabai_display_index(display.get("id"))
        if index is not None and await _yabai(["-m", "window", wid, "--display", str(index)], act=True) is not None:
            frame = await seen(state)
            if frame:
                return frame
        # The display shows a full-screen app: stop tiling, move, tile again.
        if await _yabai(["-m", "window", wid, "--toggle", "float"], act=True) is None:
            return None
        frame = await _ax_place(state, display, target)
        if frame and await _yabai_display_of(state.window_id) == index:
            # yabai has it on the new display: tiled again THERE (re-tiled
            # while yabai still placed it on the old Space, it went back).
            await _yabai(["-m", "window", wid, "--toggle", "float"], act=True)
            if await _yabai_display_of(state.window_id) != index:
                await _yabai(["-m", "window", wid, "--toggle", "float"], act=True)
                frame = await _ax_place(state, display, target)       # kept floating where it is seen
        return frame
    return await _ax_place(state, display, target)


async def _ax_place(state: Any, display: Dict[str, Any], target: List[int]) -> Optional[List[int]]:
    """Move the window through Accessibility to *target* on *display*; its
    settled frame when it is there, else None."""
    from backend.ghost_hands.silent_actuator import SilentActuator
    cmd: Dict[str, Any] = {"cmd": "ax_place", "pid": state.pid, "frame": target}
    if getattr(state, "window_id", None) is not None:
        cmd["window_id"] = int(state.window_id)
    reply = await SilentActuator.get_instance().request(cmd)
    frame = reply.get("frame") if reply.get("ok") else None
    return frame if frame and state.display_of(tuple(frame)) == display else None


async def _show(state: Any) -> None:
    """Bring the placed window into the user's sight: focus THAT window
    (yabai: macOS then switches its display to the Space holding it) -- an
    app that is already active is not re-shown by activating it again
    (measured 2026-11-13: Notes, moved behind a full-screen app, stayed out
    of sight after `open -b`). Without yabai: activate the app through
    LaunchServices. Never raises."""
    try:
        if state.window_id is not None and await _yabai(["-m", "window", str(state.window_id), "--focus"],
                                                        act=True) is not None:
            if not await _yabai_visible(state.window_id):
                # Focused while yabai was still re-tiling it: focused again,
                # once it is in its place.
                await _yabai(["-m", "window", str(state.window_id), "--focus"], act=True)
            return
        if state.bundle:
            await _run(["open", "-b", state.bundle], _launch_timeout())
    except Exception:  # noqa: BLE001 -- the window is placed; only its Space is not shown
        logger.debug("[DesktopOpen] %s not brought into sight", state.app, exc_info=True)


async def _yabai(args: List[str], *, act: bool = False) -> Optional[str]:
    """yabai's answer (its JSON text) to *args*, or None (not running,
    refused, no active display) -- through the one client
    (backend.core.desktop_truth: yabai's own socket, bounded). *act* is kept
    for the callers' reading: a command answers ""."""
    from backend.core.desktop_truth import yabai_ask

    reply = await yabai_ask(*(args[1:] if args[:1] == ["-m"] else args), timeout=_launch_timeout())
    if not reply.ok:
        return None
    return json.dumps(reply.data) if reply.data is not None else ""


async def _yabai_tiles(window_id: Any) -> bool:
    """Does yabai manage (tile) this window? False when it does not, when
    yabai is not running, or the window is not its."""
    if window_id is None:
        return False
    raw = await _yabai(["-m", "query", "--windows", "--window", str(int(window_id))])
    try:
        info = json.loads(raw) if raw else None
    except ValueError:
        return False
    return isinstance(info, dict) and not info.get("is-floating", True) and not info.get("is-native-fullscreen")


async def _yabai_visible(window_id: Any) -> bool:
    """Is the window in sight -- asked until yabai says so (backoff), at most
    JARVIS_OPEN_WINDOW_WAIT_S."""
    from backend.core.adaptive_poll import until

    async def visible() -> bool:
        raw = await _yabai(["-m", "query", "--windows", "--window", str(int(window_id))])
        try:
            return bool(raw and json.loads(raw).get("is-visible"))
        except ValueError:
            return False
    return bool(await until(visible, budget_s=_open_wait_s(), first_pause_s=_open_poll_s()))


async def _yabai_display_of(window_id: Any) -> Optional[int]:
    """The yabai display index the window is on now, or None."""
    raw = await _yabai(["-m", "query", "--windows", "--window", str(int(window_id))]) if window_id is not None else None
    try:
        info = json.loads(raw) if raw else None
        return int(info["display"]) if isinstance(info, dict) else None
    except (ValueError, TypeError, KeyError):
        return None


async def _yabai_display_index(display_id: Any) -> Optional[int]:
    """yabai's index for the display with this id (the window server's)."""
    raw = await _yabai(["-m", "query", "--displays"])
    try:
        for d in json.loads(raw) if raw else ():
            if int(d.get("id", -1)) == int(display_id):
                return int(d["index"])
    except (ValueError, TypeError, KeyError):
        pass
    return None


async def _seen_on(state: Any, display: Dict[str, Any]) -> Optional[List[int]]:
    """The window's frame once the desktop watch SEES it on *display* (its
    moves are reported as they happen), or None within JARVIS_OPEN_WINDOW_WAIT_S."""
    from backend.core import desktop_watch as dw

    watch = dw.get_desktop_watch()
    deadline = asyncio.get_running_loop().time() + _open_wait_s()
    while True:
        now = watch.state
        if now is not None and now.window_id == state.window_id and now.frame \
                and now.display_of(now.frame) == display:
            return list(now.frame)
        left = deadline - asyncio.get_running_loop().time()
        if left <= 0:
            return None
        await watch.next_event((dw.WINDOW_CHANGED, dw.APP_ACTIVATED), timeout=left)


async def _opened_in_front_windows(open_coro, handler_exe: str = "") -> OpenOutcome:
    """Windows: run an open, then find the window it produced and bring it forward.

    The produced window is the topmost one that is new or retitled since the
    open began (a URL in a running browser retitles its window). When the
    handler is known (*handler_exe*: the browser a URL goes to) only its
    windows qualify -- the browser the user typed the command into may be
    the very window that changes. When it is not, the window in front before
    the open is excluded: a terminal's spinner retitles itself constantly
    and is never what was opened. Waits on evidence, bounded by
    JARVIS_OPEN_WINDOW_WAIT_S.
    """
    before = {h: t for h, t, _ in await asyncio.to_thread(_win_top_windows)}
    was_front = await asyncio.to_thread(_win_foreground)
    outcome = await open_coro
    if not outcome.ok:
        return outcome
    handler_exe = handler_exe.lower()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _open_wait_s()

    def _qualifies(h: int, exe: str) -> bool:
        return exe == handler_exe if handler_exe else h != was_front

    while loop.time() < deadline:
        now = await asyncio.to_thread(_win_top_windows)
        changed = [(h, t) for h, t, exe in now if before.get(h) != t and _qualifies(h, exe)]
        if not changed:
            # Opening something that is already open (a folder with its
            # window up) produces no new window: the shell brings the
            # existing one to the front, and that is the evidence.
            fg = await asyncio.to_thread(_win_foreground)
            changed = [(h, t) for h, t, exe in now if h == fg != was_front and _qualifies(h, exe)]
        if changed:
            hwnd, title = changed[0]
            if not await asyncio.to_thread(_win_bring_forward, hwnd):
                logger.info("[DesktopOpen] %r appeared but could not take the foreground", title)
                return replace(outcome, window=title, in_front=False)
            title = await _settled_title(
                hwnd, title, deadline, outcome.target if outcome.kind == "url" else "")
            return replace(outcome, window=title, in_front=True)
        await asyncio.sleep(_open_poll_s())
    logger.info("[DesktopOpen] no window appeared for %s within %.0fs",
                outcome.resolved or outcome.target, _open_wait_s())
    return replace(outcome, in_front=False)


async def open_target(target: str, *, browser: Optional[str] = None) -> OpenOutcome:
    """Open whatever *target* is: a URL, an existing path, or an application."""
    t = (target or "").strip()
    if looks_like_url(t):
        return await open_url(t, browser=browser)
    if t and Path(t).expanduser().exists():
        return await open_path(t)
    return await open_app(t)


# ---------------------------------------------------------------------------
# Per-platform app launch
# ---------------------------------------------------------------------------

async def _open_app_windows(name: str) -> OpenOutcome:
    hit = await _resolve_indexed(_start_apps, _load_start_apps, name)
    if hit:
        display, app_id = hit
        rc, out = await _shell_open(f"shell:AppsFolder\\{app_id}")
        if rc == 0:
            return OpenOutcome(True, "app", name, display, "apps_folder")
        logger.info("[DesktopOpen] %s did not start from the Start menu (%s)", display, out.strip()[:120])
    # Not in the Start menu: an executable on PATH or registered under App Paths.
    rc, out = await _shell_start(shutil.which(name) or name)
    if rc == 0:
        return OpenOutcome(True, "app", name, name, "shell_start")
    return OpenOutcome(False, "app", name, error=f"not installed or not found ({out.strip()[:160]})")


async def _open_app_macos(name: str, *, background: bool = False) -> OpenOutcome:
    """``open -a``: LaunchServices launches the app, or activates it when it
    is already running -- one call for both. The ``pgrep -f`` + AppleScript
    ``activate`` that went first is gone: ``pgrep -f`` matched any command
    line holding the name (a helper, an updater, JARVIS's own argv), and
    ``tell application ... to activate`` waits on an AppleEvent the app
    answers only once it has finished launching (and on an Automation
    consent prompt) -- 15 s of a launching WhatsApp, then a failure."""
    from backend.core import action_speech, turn_trace

    quiet = ["-g"] if background else []        # -g: not brought to the foreground
    # The app the user MEANT, by the one name rule: LaunchServices matches the
    # name an app is filed under and nothing else ("text edit" -- how speech
    # hears TextEdit -- is no app to it), and TextEdit is not in /Applications.
    from backend.ghost_hands.installed_apps import find

    async with turn_trace.span("app.resolve", app=name) as stage:
        bundle = await asyncio.to_thread(find, name)
        turn_trace.annotate(stage, found=bundle is not None)
    async with turn_trace.span("app.launch_or_activate", app=name) as stage:
        if bundle is not None:
            # The system's own launcher, called in the hands' worker: the
            # same thing `open -a` asks for (start it, or reopen and activate
            # it when it runs), with no process forked from this one.
            pid, why = await _launch_native(bundle, activate=not background)
            if pid is not None:
                turn_trace.annotate(stage, transport="native", pid=pid)
                return OpenOutcome(True, "app", name, bundle.stem, "launch_services", pid=pid)
            logger.info("[DesktopOpen] %s not started by the system's launcher (%s); asking `open`", bundle.stem, why)
            rc, out = await _run(["open", *quiet, "-a", str(bundle)], _launch_timeout())
            if rc == 0:
                turn_trace.annotate(stage, transport="open", native_error=why[:120])
                await action_speech.acting()
                return OpenOutcome(True, "app", name, bundle.stem, " ".join(["open", *quiet, "-a"]))
        # Not in an application folder (or it would not open from there): what
        # LaunchServices itself knows by that name.
        rc, out = await _run(["open", *quiet, "-a", name], _launch_timeout())
        if rc == 0:
            turn_trace.annotate(stage, transport="open")
            await action_speech.acting()
            return OpenOutcome(True, "app", name, name, " ".join(["open", *quiet, "-a"]))
        turn_trace.annotate(stage, transport="none", error=(out.strip() or "application not found")[:120])
        return OpenOutcome(False, "app", name, error=out.strip() or "application not found")


async def _launch_native(bundle: Path, *, activate: bool) -> Tuple[Optional[int], str]:
    """Start (or reopen) the application at *bundle* through the system's
    launcher, in the hands' worker (``app_launch``): ``(its pid, "")``, or
    ``(None, why not)`` -- no worker, a refusal, an app the system would not
    start. NEVER raises."""
    try:
        from backend.ghost_hands import silent_actuator

        # The worker waits for the system's word for the launch budget; the
        # answer to the command itself is given the time any command gets on
        # top of that, so a slow launch is reported by the worker -- not cut
        # off (and the worker ended) by its caller at the same instant.
        wait = _launch_timeout()
        reply = await silent_actuator.SilentActuator.get_instance().request(
            {"cmd": "app_launch", "path": str(bundle), "activate": bool(activate), "wait_s": wait},
            timeout=wait + silent_actuator.command_timeout_s())
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        return None, f"{type(exc).__name__}: {exc}"
    if reply.get("ok") and reply.get("pid") is not None:
        return int(reply["pid"]), ""
    return None, str(reply.get("error") or "no answer")


async def _open_app_linux(name: str) -> OpenOutcome:
    for candidate in dict.fromkeys([name, name.lower(), name.lower().replace(" ", "-")]):
        exe = shutil.which(candidate)
        if exe:
            await _spawn_detached([exe])
            return OpenOutcome(True, "app", name, exe, "exec")
    if shutil.which("gtk-launch"):
        rc, out = await _run(["gtk-launch", name.lower().replace(" ", "-")], _launch_timeout())
        if rc == 0:
            return OpenOutcome(True, "app", name, name, "gtk-launch")
    return OpenOutcome(False, "app", name, error="application not found")


__all__ = [
    "OpenOutcome", "best_match", "looks_like_url", "normalize_url",
    "fit_into", "move_to_display", "open_app", "open_path", "open_target", "open_url", "place_window",
    "preferred_browser",
]

"""
desktop_truth - the user's displays, Spaces and windows as they ARE, for every brain that speaks about them.

WHY
---
JARVIS described Spaces it could not see. Several fallbacks captured the
Space in view and labelled it as the one asked about, or placed windows on
Spaces by their x-position; the screen question's prompt never said which
Space a screenshot showed, nor that the others cannot be seen (macOS shows an
app only what is drawn on a Space in view: a window on a hidden Space can be
neither captured nor read through Accessibility -- measured on this Mac,
2026-11-15, macOS 26.6 with SIP on).

And "yabai is broken" was not: yabai lists displays, Spaces and windows by
opening a JSON list, iterating the ACTIVE displays (``CGGetActiveDisplayList``)
and closing the list inside that loop (src/display_manager.c,
src/space_manager.c, v7.1.16). With no active display -- the screens asleep
(this Mac: ``displaysleep 2``), or a display mid-registration -- the answer
is ``"[\\n"``: an unterminated empty list. Both "Yabai query error: Expecting
value: line 2 column 1" (08:48:57, screens off 08:48:07-08:50:46) and the
afternoon's (screens off 11:37:52-11:43:23) were exactly that.

WHAT
----
* :func:`yabai_ask` -- ONE client for yabai: its own socket protocol
  (src/yabai.c ``client_send_message``: a native int32 length, each argument
  NUL-terminated, a final NUL; the answer read to EOF, a leading ``\\x07``
  marking a failure), bounded by ``JARVIS_YABAI_TIMEOUT_S``. An answer is
  classified: ``ok`` | ``no_active_display`` (the unterminated empty list) |
  ``failed`` (yabai refused the command) | ``unreachable`` (no socket, or
  refused) | ``timeout`` | ``malformed``.
* :class:`DesktopTruth` -- the snapshot every consumer reads: each display
  (its CGDirectDisplayID, name, frame and visible frame from the desktop
  watcher; its Spaces and the one in view from yabai; whether it is JARVIS's
  own ghost display), each window (on a Space in view: REACHABLE -- it can be
  seen and acted on; on a Space not in view: KNOWN BY TITLE ONLY), whether the
  screens are asleep, and what could not be known and why. Never inferred:
  what yabai or macOS did not say is reported as unknown.
* :func:`get_desktop_truth` -- the process's one source. Read on demand (no
  polling loop); the cached snapshot is invalidated by the desktop watch's
  own events (Space or displays changed, screens slept or woke, apps and
  windows changed), so it follows sleep/wake and BetterDisplay's topology
  changes.
* Self-healing: when yabai's socket is unreachable or times out on
  ``JARVIS_YABAI_RECOVER_AFTER`` consecutive reads (never while the screens
  sleep: that answer is a fact, not a fault), the one revive is asked
  (``yabai_service.revive``): it acts only when the policy allows it
  (``desktop.yabai_auto_start``, default false), with the command that fits
  launchd's state, at most once per ``JARVIS_YABAI_RECOVER_BACKOFF_S``;
  recovery is then confirmed by answers, not by time.
* :meth:`DesktopTruth.notes` -- the truth in the brains' words, for the
  planner, the conversation brain and the vision prompt.

Configuration:
  JARVIS_YABAI_SOCKET              yabai's socket (default /tmp/yabai_<user>.socket, yabai's own path)
  JARVIS_YABAI_TIMEOUT_S           one query, at most (2.0)
  JARVIS_YABAI_RECOVER_AFTER       consecutive unreachable/timeout reads before a restart (3)
  JARVIS_YABAI_RECOVER_BACKOFF_S   least time between restarts (300)
  JARVIS_DESKTOP_TRUTH_MAX_WINDOWS windows named in the notes, per group (12)

Python 3.9+, ``from __future__ import annotations``. Every public function
NEVER raises.
"""
from __future__ import annotations

import asyncio
import getpass
import json
import logging
import os
import struct
import time
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Dict, FrozenSet, List, Mapping, Optional, Sequence, Tuple

from backend.core.egress_verdict import CLEAN, Verdict, unknown

logger = logging.getLogger(__name__)

#: yabai's own socket path format (src/message.h ``SOCKET_PATH_FMT``).
_SOCKET_FMT = "/tmp/yabai_{user}.socket"
#: yabai's failure marker (src/misc/macros.h ``FAILURE_MESSAGE``).
_FAILURE = b"\x07"

OK = "ok"
NO_ACTIVE_DISPLAY = "no_active_display"
FAILED = "failed"
UNREACHABLE = "unreachable"
TIMEOUT = "timeout"
MALFORMED = "malformed"
#: Answers that say yabai itself is not answering (what a restart is for).
_DOWN = (UNREACHABLE, TIMEOUT)


def _num(name: str, default: float, lo: float, hi: float) -> float:
    try:
        return min(hi, max(lo, float((os.environ.get(name) or "").strip() or default)))
    except ValueError:
        return default


def socket_path() -> str:
    raw = (os.environ.get("JARVIS_YABAI_SOCKET") or "").strip()
    if raw:
        return os.path.expanduser(raw)
    return _SOCKET_FMT.format(user=os.environ.get("USER") or getpass.getuser())


@dataclass(frozen=True)
class YabaiReply:
    status: str
    data: Any = None
    error: str = ""
    ms: float = 0.0
    #: The answer's bytes as yabai sent them (for a caller that parses them itself).
    raw: bytes = b""

    @property
    def ok(self) -> bool:
        return self.status == OK


def classify(raw: bytes) -> Tuple[str, Any, str]:
    """(status, data, error) of one raw yabai answer. Pure."""
    if raw[:1] == _FAILURE:
        return FAILED, None, raw[1:].decode(errors="replace").strip()
    text = raw.decode(errors="replace")
    try:
        return OK, json.loads(text) if text.strip() else None, ""
    except ValueError:
        pass
    if text.strip() == "[":
        # The list was opened and nothing was listed: no active display
        # (yabai closes the list only inside its loop over them).
        return NO_ACTIVE_DISPLAY, [], "no active display"
    return MALFORMED, None, text[:120]


async def yabai_ask(*args: str, timeout: Optional[float] = None) -> YabaiReply:
    """One message to yabai over its socket (see the module doc). NEVER raises."""
    budget = timeout if timeout is not None else query_budget_s()
    body = b"".join(a.encode() + b"\0" for a in args) + b"\0"
    t0 = time.monotonic()

    async def exchange() -> bytes:
        reader, writer = await asyncio.open_unix_connection(socket_path())
        try:
            writer.write(struct.pack("=i", len(body)) + body)
            await writer.drain()
            if writer.can_write_eof():
                writer.write_eof()
            return await reader.read()
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:  # noqa: BLE001
                pass

    try:
        raw = await asyncio.wait_for(exchange(), timeout=budget)
    except asyncio.TimeoutError:
        return YabaiReply(TIMEOUT, error=f"no answer within {budget:.1f}s", ms=(time.monotonic() - t0) * 1000)
    except (FileNotFoundError, ConnectionRefusedError, ConnectionResetError, OSError) as exc:
        return YabaiReply(UNREACHABLE, error=f"{type(exc).__name__}: {exc}", ms=(time.monotonic() - t0) * 1000)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        return YabaiReply(UNREACHABLE, error=f"{type(exc).__name__}: {exc}", ms=(time.monotonic() - t0) * 1000)
    status, data, error = classify(raw)
    return YabaiReply(status, data, error, (time.monotonic() - t0) * 1000, raw)


# -- is yabai there at all? --------------------------------------------------------------------

#: The three things "yabai is not answering" can mean. They were one thing:
#: 2026-11-23 the log said "yabai not installed" of a yabai installed at
#: /opt/homebrew/bin whose service was stopped, because the check kept the
#: binary's path only when a query succeeded.
NOT_INSTALLED = "not_installed"
INSTALLED_NOT_RUNNING = "installed_not_running"
RUNNING_HEALTHY = "running_healthy"


@dataclass(frozen=True)
class YabaiHealth:
    """Where yabai stands. ``executable`` is found on its own (PATH, or the
    variable naming it) and does not depend on the service; ``state`` on
    whether its socket takes a connection NOW."""

    state: str
    executable: Optional[str] = None
    detail: str = ""
    probe_ms: float = 0.0

    @property
    def available(self) -> bool:
        return self.state == RUNNING_HEALTHY

    @property
    def installed(self) -> bool:
        return self.state != NOT_INSTALLED

    # The state in words is backend.core.yabai_service.YabaiStatus.said(): it
    # also knows whether launchd has the service loaded, which is what decides
    # how a person starts it (a socket look alone cannot tell).


def health_probe_s() -> float:
    """The most a look at yabai's socket may take (``JARVIS_YABAI_PROBE_TIMEOUT_S``)."""
    return _num("JARVIS_YABAI_PROBE_TIMEOUT_S", 0.05, 0.005, 2.0)


def health_ttl_s() -> float:
    """How long one look answers for (``JARVIS_YABAI_HEALTH_TTL_S``): the
    look itself costs microseconds, so this only folds a burst of askers
    into one -- a service started a moment ago is seen a moment later."""
    return _num("JARVIS_YABAI_HEALTH_TTL_S", 1.0, 0.0, 300.0)


_HEALTH: Optional[Tuple[float, str, YabaiHealth]] = None       # (monotonic, socket path, health)


def _socket_takes_a_connection(path: str, budget_s: float) -> Tuple[bool, str]:
    """Does yabai's socket take a connection within *budget_s*? A missing
    socket file answers at once; nothing is sent, nothing is started."""
    import socket as _socket

    if not os.path.exists(path):
        return False, "no socket"
    probe = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    try:
        probe.settimeout(budget_s)
        probe.connect(path)
        return True, ""
    except OSError as exc:
        return False, f"socket there, no listener ({type(exc).__name__})"
    finally:
        try:
            probe.close()
        except OSError:
            pass


def yabai_health_sync(*, fresh: bool = False) -> YabaiHealth:
    """Where yabai stands NOW (:class:`YabaiHealth`): the binary is looked
    for on its own, the service by whether its socket takes a connection.
    A read: it starts nothing. Bounded by :func:`health_probe_s`, answered
    from the last look for :func:`health_ttl_s`. NEVER raises."""
    global _HEALTH
    path = socket_path()
    now = time.monotonic()
    if not fresh and _HEALTH is not None and _HEALTH[1] == path and now - _HEALTH[0] < health_ttl_s():
        return _HEALTH[2]
    try:
        executable = yabai_executable()
    except Exception:  # noqa: BLE001 -- not found is not installed, as far as can be told
        executable = None
    t0 = time.monotonic()
    try:
        answers, detail = _socket_takes_a_connection(path, health_probe_s())
    except Exception as exc:  # noqa: BLE001
        answers, detail = False, f"{type(exc).__name__}: {exc}"
    ms = (time.monotonic() - t0) * 1000.0
    if answers:
        # A yabai that answers is running wherever its binary lives: a
        # message needs only the socket.
        health = YabaiHealth(RUNNING_HEALTHY, executable, "", ms)
    elif executable:
        health = YabaiHealth(INSTALLED_NOT_RUNNING, executable, detail, ms)
    else:
        health = YabaiHealth(NOT_INSTALLED, None, detail, ms)
    _HEALTH = (now, path, health)
    return health


async def yabai_health(*, fresh: bool = False) -> YabaiHealth:
    """:func:`yabai_health_sync` for the event loop: the look at the socket
    and at PATH is made off the loop (PATH can be a slow disk)."""
    return await asyncio.to_thread(yabai_health_sync, fresh=fresh)


def yabai_ask_sync(*args: str, timeout: Optional[float] = None) -> YabaiReply:
    """:func:`yabai_ask` for a caller on a thread of its own (a synchronous
    capture path): the same protocol and the same classification, blocking
    for at most *timeout*. Never call it on the event loop. NEVER raises."""
    import socket as _socket

    budget = timeout if timeout is not None else query_budget_s()
    body = b"".join(a.encode() + b"\0" for a in args) + b"\0"
    t0 = time.monotonic()
    try:
        with _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM) as sock:
            sock.settimeout(budget)
            sock.connect(socket_path())
            sock.sendall(struct.pack("=i", len(body)) + body)
            sock.shutdown(_socket.SHUT_WR)
            chunks = []
            while True:
                if time.monotonic() - t0 > budget:
                    raise _socket.timeout()
                chunk = sock.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
    except _socket.timeout:
        return YabaiReply(TIMEOUT, error=f"no answer within {budget:.1f}s", ms=(time.monotonic() - t0) * 1000)
    except OSError as exc:
        return YabaiReply(UNREACHABLE, error=f"{type(exc).__name__}: {exc}", ms=(time.monotonic() - t0) * 1000)
    raw = b"".join(chunks)
    status, data, error = classify(raw)
    return YabaiReply(status, data, error, (time.monotonic() - t0) * 1000, raw)


def spaces_in_view_sync() -> Optional[List[int]]:
    """The Spaces in view right now (every display's), or None when that
    cannot be known -- for a synchronous caller (see :func:`yabai_ask_sync`)."""
    reply = yabai_ask_sync("query", "--spaces")
    if not reply.ok or not isinstance(reply.data, list):
        return [] if reply.status == NO_ACTIVE_DISPLAY else None
    return [int(sp["index"]) for sp in reply.data if isinstance(sp, dict) and sp.get("is-visible") and "index" in sp]


# ---------------------------------------------------------------------------
# The message transport, in the shape its callers consume
# ---------------------------------------------------------------------------
#
# yabai's messages (``yabai -m ...``) used to be a process each, every caller
# parsing the output itself -- 127 call sites, each able to read the screens'
# sleep ("[\n") as broken JSON. They now go over the one client: a caller keeps
# its own reading of an exit status and the bytes yabai sent, and "no active
# display" reaches it as a failure that says so, never as an answer to parse.

NOT_A_MESSAGE = "not a yabai message (no -m): run it as a process"


#: The variables that name yabai's executable, in order (both spellings are in use).
YABAI_EXECUTABLE_ENV = ("JARVIS_YABAI_PATH", "YABAI_PATH")


def yabai_executable() -> Optional[str]:
    """yabai's executable on this machine, for what runs the binary itself or
    shows you its path (starting its service, its Accessibility grant):
    :data:`YABAI_EXECUTABLE_ENV`, else the first on PATH
    (backend.core.host_tools), else None -- never a package manager's prefix
    guessed. A ``yabai -m`` message needs none of this: it goes over yabai's
    socket (:func:`yabai_ask`), and its command line may name ``yabai`` bare."""
    try:
        from backend.core.host_tools import find_tool
    except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
        from core.host_tools import find_tool  # type: ignore[no-redef]
    return find_tool("yabai", override=YABAI_EXECUTABLE_ENV)


def message_args(argv: Any) -> Tuple[str, ...]:
    """The message a ``yabai -m ...`` command line sends (the binary and
    ``-m`` dropped); ValueError for any other command line."""
    if not isinstance(argv, str) and len(argv) == 1 and isinstance(argv[0], str):
        argv = argv[0]                  # a shell command line, as create_subprocess_shell was given it
    if isinstance(argv, str):
        import shlex
        argv = shlex.split(argv)
    parts = [str(a) for a in argv]
    if parts and os.path.basename(parts[0]) == "yabai":
        parts = parts[1:]
    if parts[:1] != ["-m"] or len(parts) < 2:
        raise ValueError(NOT_A_MESSAGE)
    if any(p[:1] in "|&;<>" or ">" in p for p in parts if p):
        # A pipe or redirection is the shell's, not yabai's: never sent on as arguments.
        raise ValueError(f"{NOT_A_MESSAGE} (shell syntax in it)")
    return tuple(parts[1:])


def _as_process(reply: YabaiReply) -> Tuple[int, bytes, bytes]:
    """(exit status, stdout, stderr) a caller of ``yabai -m`` reads."""
    if reply.ok:
        return 0, reply.raw, b""
    if reply.status == NO_ACTIVE_DISPLAY:
        return 1, b"", b"no active display: the screens are asleep (nothing can be listed)\n"
    return 1, b"", f"{reply.status}: {reply.error}\n".encode()


class YabaiMessage:
    """A ``yabai -m`` message, answered over the client, as the process
    object its asyncio callers already use (``communicate``, ``wait``,
    ``returncode``). Nothing is spawned."""

    def __init__(self, argv: Any) -> None:
        self.args = message_args(argv)
        self.returncode: Optional[int] = None
        self.pid: Optional[int] = None
        self._out = (b"", b"")

    async def communicate(self, input: Optional[bytes] = None) -> Tuple[bytes, bytes]:  # noqa: A002 -- its callers' name
        if self.returncode is None:
            self.returncode, out, err = _as_process(await yabai_ask(*self.args))
            self._out = (out, err)
        return self._out

    async def wait(self) -> int:
        await self.communicate()
        return int(self.returncode or 0)

    def kill(self) -> None:          # nothing runs: nothing to end
        return None

    def terminate(self) -> None:
        return None


async def yabai_message_process(*argv: Any, **_pipes: Any) -> YabaiMessage:
    """Where a caller ran ``asyncio.create_subprocess_exec(yabai, "-m", ...)``."""
    return YabaiMessage(argv)


def yabai_message_run(argv: Any, *, capture_output: bool = True, text: bool = False,
                      timeout: Optional[float] = None, **_kw: Any) -> Any:
    """Where a caller ran ``subprocess.run([yabai, "-m", ...])``: a
    ``CompletedProcess`` from the client (blocking: off the loop only)."""
    import subprocess
    code, out, err = _as_process(yabai_ask_sync(*message_args(argv), timeout=timeout))
    args = argv if isinstance(argv, str) else list(argv)
    if text:
        return subprocess.CompletedProcess(args, code, out.decode(errors="replace"), err.decode(errors="replace"))
    return subprocess.CompletedProcess(args, code, out, err)


# ---------------------------------------------------------------------------
# The snapshot
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Display:
    id: Optional[int]                                   # CGDirectDisplayID (yabai and NSScreen agree)
    name: str
    is_ghost: bool                                      # JARVIS's own virtual display
    main: bool
    frame: Optional[Tuple[int, int, int, int]]          # global points, top-left origin
    visible: Optional[Tuple[int, int, int, int]]        # not under the menu bar or Dock
    index: Optional[int] = None                         # yabai's arrangement index
    spaces: Tuple[int, ...] = ()
    space_in_view: Optional[int] = None
    scale: Optional[float] = None                       # pixels per point, as rendered (None: not said)


#: The Accessibility subrole of an app's own document window -- every other
#: subrole (a dialog, a floating panel, a system dialog) is a window that
#: serves another (``Window.depends``).
STANDARD_SUBROLE = "AXStandardWindow"


@dataclass(frozen=True)
class Window:
    id: int
    app: str
    title: Optional[str]                                # None: withheld (a protected app)
    space: Optional[int]
    display_id: Optional[int]
    reachable: bool                                     # on a Space in view, shown: can be seen and acted on
    minimized: bool = False
    pid: Optional[int] = None
    frame: Optional[Tuple[int, int, int, int]] = None   # x, y, width, height (global points)
    subrole: str = ""                                   # Accessibility subrole ("" when not said)
    root: bool = True                                   # False: a child window attached to another
    #: Whether *title* may be told to a model (``sending_rule.words_verdict``); on this Mac it is always usable.
    title_egress: Verdict = unknown("title_unjudged")

    @property
    def depends(self) -> bool:
        """A window that serves another of its app -- a child window, a
        dialog, a panel -- rather than standing on its own."""
        return (not self.root) or bool(self.subrole and self.subrole != STANDARD_SUBROLE)


@dataclass(frozen=True)
class DesktopTruth:
    displays: Tuple[Display, ...] = ()
    windows: Tuple[Window, ...] = ()
    screens_asleep: bool = False
    #: What could not be known, and why (yabai's state, the watcher not live).
    unknown: Tuple[str, ...] = ()
    yabai: str = ""                                     # the status of yabai's answers
    at: float = field(default_factory=time.time)

    def ghost(self) -> Optional[Display]:
        return next((d for d in self.displays if d.is_ghost), None)

    def window(self, window_id: Any) -> Optional[Window]:
        try:
            wid = int(window_id)
        except (TypeError, ValueError):
            return None
        return next((w for w in self.windows if w.id == wid), None)

    def dependents_of(self, window_id: Any, *, exclude: Sequence[int] = ()) -> List[Window]:
        """The windows that serve *window_id* where it is: its app's (same
        process) child windows, dialogs and panels on the same display --
        an alert raised while JARVIS worked on its own display is there, not
        with the window it belongs to once that moves. *exclude*: windows that
        stand for themselves (leased in their own right). Children first,
        then the rest, so a modal is the last to arrive (and on top)."""
        parent = self.window(window_id)
        if parent is None or parent.pid is None or parent.display_id is None:
            return []
        skip = {int(w) for w in exclude} | {parent.id}
        found = [w for w in self.windows
                 if w.id not in skip and w.pid == parent.pid and w.display_id == parent.display_id and w.depends]
        return sorted(found, key=lambda w: (w.root, w.id))

    def user_displays(self) -> List[Display]:
        return sorted((d for d in self.displays if not d.is_ghost), key=lambda d: not d.main)

    def main_display(self) -> Optional[Display]:
        return next((d for d in self.displays if d.main), None)

    def spaces_in_view(self) -> List[int]:
        return [d.space_in_view for d in self.displays if d.space_in_view is not None]

    def notes(self) -> str:
        """The truth in a brain's words. "" when nothing at all is known."""
        cap = int(_num("JARVIS_DESKTOP_TRUTH_MAX_WINDOWS", 12, 1, 200))
        lines: List[str] = []
        if self.screens_asleep:
            lines.append("The user's screens are asleep: nothing on them can be seen right now.")
        for d in self.user_displays():
            spaces = (f"; its Spaces are {', '.join(str(s) for s in d.spaces)}" if d.spaces else "")
            view = (f"Space {d.space_in_view} is in view" if d.space_in_view is not None
                    else "which Space is in view is unknown")
            lines.append(f"The user's display \"{d.name}\"{' (main)' if d.main else ''}: {view}{spaces}.")
        ghost = self.ghost()
        if ghost is not None:
            lines.append(f"JARVIS's own virtual display \"{ghost.name}\" (not the user's: they cannot see it)"
                         + (f": Space {ghost.space_in_view}" if ghost.space_in_view is not None else "") + ".")

        def named(ws: List[Window]) -> str:
            shown = [f"{w.app}" + _told(w)
                     + (f" (Space {w.space})" if w.space is not None else "") for w in ws[:cap]]
            more = len(ws) - cap
            return "; ".join(shown) + (f"; and {more} more" if more > 0 else "")

        on_ghost = {ghost.id} if ghost is not None and ghost.id is not None else set()
        seen = [w for w in self.windows if w.reachable and w.display_id not in on_ghost]
        jarviss = [w for w in self.windows if w.reachable and w.display_id in on_ghost]
        hidden = [w for w in self.windows if not w.reachable]
        if seen:
            lines.append("Windows on a Space in view (these can be looked at): " + named(seen) + ".")
        if jarviss:
            lines.append("Windows on JARVIS's virtual display: " + named(jarviss) + ".")
        if hidden:
            lines.append("Windows on Spaces NOT in view -- known by title only; their contents cannot be seen "
                         "or read without switching to that Space: " + named(hidden) + ".")
        for why in self.unknown:
            lines.append(why)
        if not lines:
            return ""
        return ("The user's displays and Spaces right now (from macOS and the window manager, not guessed -- "
                "say only what this supports; never describe a Space that is not in view as if you saw it):\n"
                + "\n".join(f"- {line}" for line in lines))


def _told(window: Window) -> str:
    """The window's title as a model may be told it: only one confirmed clean leaves this Mac."""
    if not window.title:
        return ""
    return f' "{window.title}"' if window.title_egress == CLEAN else " (its title stays on this Mac)"


def display_containing(frame: Optional[Sequence[float]], displays: Sequence[Display]) -> Optional[Display]:
    """The display *frame* (global points: x, y, width, height) is on: the one
    holding its centre, else the one it overlaps most; None when it overlaps
    none (or a frame is not known)."""
    if not frame or len(frame) != 4:
        return None
    x, y, w, h = (float(v) for v in frame)
    cx, cy = x + w / 2.0, y + h / 2.0
    best, best_area = None, 0.0
    for display in displays:
        if not display.frame:
            continue
        dx, dy, dw, dh = (float(v) for v in display.frame)
        if dx <= cx < dx + dw and dy <= cy < dy + dh:
            return display
        area = max(0.0, min(x + w, dx + dw) - max(x, dx)) * max(0.0, min(y + h, dy + dh) - max(y, dy))
        if area > best_area:
            best, best_area = display, area
    return best


def server_frame(record: Optional[Dict[str, Any]]) -> Optional[Tuple[int, int, int, int]]:
    """A window server record's bounds (``kCGWindowBounds``, global points), or None."""
    bounds = (record or {}).get("kCGWindowBounds") or {}
    try:
        return tuple(int(round(float(bounds[k]))) for k in ("X", "Y", "Width", "Height"))   # type: ignore[return-value]
    except (KeyError, TypeError, ValueError):
        return None


def window_server_titles(listing: Optional[Callable[[], Sequence[Dict[str, Any]]]] = None) -> List[str]:
    """Every app window's title as the window server lists it (CGWindowList),
    on any display, with no window manager: what a display SHOWS by name.
    Blocking: run it off the loop. *listing*: a seam."""
    if listing is None:
        import Quartz

        def listing() -> Sequence[Dict[str, Any]]:
            options = Quartz.kCGWindowListOptionAll | Quartz.kCGWindowListExcludeDesktopElements
            return Quartz.CGWindowListCopyWindowInfo(options, Quartz.kCGNullWindowID) or []
    out: List[str] = []
    for info in listing():
        info = dict(info)
        if int(info.get("kCGWindowLayer", 0) or 0) != 0:
            continue                                   # menus, the Dock, overlays: not an app's window
        title = str(info.get("kCGWindowName") or "").strip()
        if title and title not in out:
            out.append(title)
    return out


def server_windows(displays: Sequence[Display], bundles: Dict[Any, Any],
                   listing: Optional[Callable[[], Sequence[Dict[str, Any]]]] = None) -> List[Window]:
    """The apps' windows as macOS's window server lists them (CGWindowList):
    no window manager needed. Each on the display its frame is on; reachable
    when the server says it is on screen; its Space is not known here (None),
    and is never guessed. A protected app's title is withheld. Blocking (a
    read of the window server): run it off the loop. *listing*: a seam."""
    if listing is None:
        import Quartz

        def listing() -> Sequence[Dict[str, Any]]:
            options = Quartz.kCGWindowListOptionAll | Quartz.kCGWindowListExcludeDesktopElements
            return Quartz.CGWindowListCopyWindowInfo(options, Quartz.kCGNullWindowID) or []
    windows: List[Window] = []
    for info in listing():
        info = dict(info)
        if int(info.get("kCGWindowLayer", 0) or 0) != 0 or "kCGWindowNumber" not in info:
            continue                                   # menus, the Dock, overlays: not an app's window
        frame = server_frame(info)
        if frame is None or frame[2] <= 0 or frame[3] <= 0:
            continue
        pid = info.get("kCGWindowOwnerPID")
        on = display_containing(frame, displays)
        title = info.get("kCGWindowName")
        windows.append(Window(
            id=int(info["kCGWindowNumber"]), app=str(info.get("kCGWindowOwnerName") or ""),
            title=None if _protected(bundles.get(pid)) else (str(title) if title else None),
            space=None, display_id=on.id if on is not None else None,
            reachable=bool(info.get("kCGWindowIsOnscreen")), minimized=False,
            pid=int(pid) if isinstance(pid, int) else None, frame=frame))
    return windows


# ---------------------------------------------------------------------------
# The source
# ---------------------------------------------------------------------------

class DesktopTruthSource:
    """Builds snapshots on demand; the desktop watch's events invalidate them."""

    def __init__(self, *, ask: Any = None, watch: Any = None, restart: Any = None,
                 judge: Optional[Callable[[FrozenSet[int]], Mapping[int, Verdict]]] = None) -> None:
        self._judge = judge or _judge_titles
        self._ask = ask or yabai_ask
        self._watch = watch
        self._restart = restart or _restart_yabai_service
        self._cached: Optional[DesktopTruth] = None
        self._generation = 0
        self._building: Optional["asyncio.Task"] = None
        self._down_streak = 0
        self._subscribed = False
        self.restarts = 0

    def _desktop_watch(self) -> Any:
        if self._watch is None:
            from backend.core.desktop_watch import get_desktop_watch
            self._watch = get_desktop_watch()
        return self._watch

    def _ensure_subscribed(self) -> None:
        if self._subscribed:
            return
        try:
            self._desktop_watch().subscribe(self._on_event)
            self._subscribed = True
        except Exception:  # noqa: BLE001
            logger.debug("[DesktopTruth] not subscribed to the desktop watch", exc_info=True)

    def _on_event(self, event: Any) -> None:
        """Any change the watch reports makes the snapshot stale."""
        self.invalidate()

    def invalidate(self) -> None:
        self._generation += 1
        self._cached = None

    async def truth(self) -> DesktopTruth:
        """The snapshot: cached until a desktop event invalidates it. NEVER raises."""
        self._ensure_subscribed()
        cached = self._cached
        if cached is not None:
            return cached
        if self._building is None or self._building.done():
            self._building = asyncio.ensure_future(self._snapshot(self._generation))
        try:
            return await asyncio.shield(self._building)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.debug("[DesktopTruth] snapshot failed: %r", exc)
            return DesktopTruth(unknown=(f"The displays and Spaces could not be read ({type(exc).__name__}).",))

    async def _snapshot(self, generation: int) -> DesktopTruth:
        built = await self._build()
        truth = replace(built, windows=await self._judged(built.windows))
        if generation == self._generation:
            self._cached = truth                       # nothing changed while it was built
        return truth

    async def _judged(self, windows: Tuple[Window, ...]) -> Tuple[Window, ...]:
        """*windows*, each with whether its title may be told to a model. Unjudged: it may not."""
        pids = frozenset(w.pid for w in windows if w.title and w.pid is not None)
        if not pids:
            return windows
        try:
            said = await asyncio.to_thread(self._judge, pids)
        except Exception as exc:  # noqa: BLE001 -- not known which titles may leave: none does
            logger.warning("[DesktopTruth] no window title is told to a model: %s", type(exc).__name__)
            return windows
        return tuple(replace(w, title_egress=said[w.pid]) if w.title and w.pid in said else w for w in windows)

    async def _build(self) -> DesktopTruth:
        state = getattr(self._desktop_watch(), "state", None)
        asleep = bool(getattr(state, "screens_asleep", False))
        displays_r, spaces_r, windows_r = await asyncio.gather(
            self._ask("query", "--displays"), self._ask("query", "--spaces"), self._ask("query", "--windows"))
        replies = (displays_r, spaces_r, windows_r)
        status = next((r.status for r in replies if not r.ok), OK)
        await self._heal(status)
        unknown: List[str] = []
        if any(r.status == NO_ACTIVE_DISPLAY for r in replies):
            asleep = True                              # yabai sees no active display: they sleep
        elif status != OK:
            why = next((r.error for r in replies if not r.ok and r.error), "")
            unknown.append(f"Which Space each window is on is unknown right now (the window manager: {status}"
                           f"{' -- ' + why if why else ''}); do not say which Space anything is on.")
        watched = list(getattr(state, "displays", ()) or ())
        if not watched:
            unknown.append("Which display is which is unknown right now (the desktop watcher is not reporting).")
        yd = {int(d["id"]): d for d in (displays_r.data or []) if isinstance(d, dict) and "id" in d}
        ys = [s for s in (spaces_r.data or []) if isinstance(s, dict)]
        in_view = {int(s.get("display") or 0): int(s["index"]) for s in ys if s.get("is-visible") and "index" in s}
        index_to_id = {int(d.get("index") or 0): did for did, d in yd.items()}
        is_jarviss = getattr(type(state), "is_jarviss", None) if state is not None else None
        displays: List[Display] = []
        for d in watched:
            did = d.get("id")
            y = yd.get(int(did)) if did is not None and int(did) in yd else None
            index = int(y["index"]) if y and "index" in y else None
            displays.append(Display(
                id=int(did) if did is not None else None, name=str(d.get("name") or ""),
                is_ghost=bool(is_jarviss(d)) if callable(is_jarviss) else False, main=bool(d.get("main")),
                frame=tuple(d["frame"]) if d.get("frame") else None,
                visible=tuple(d["visible"]) if d.get("visible") else None,
                index=index, spaces=tuple(int(s) for s in (y.get("spaces") or ())) if y else (),
                space_in_view=in_view.get(index) if index is not None else None,
                scale=d.get("scale")))
        bundles = {a.get("pid"): a.get("bundle") for a in (getattr(state, "running", ()) or ())}
        windows: List[Window] = []
        if not windows_r.ok or not isinstance(windows_r.data, list):
            # The window manager cannot list them: the window server can --
            # each window on its display, no Space (never guessed).
            try:
                windows = await asyncio.to_thread(server_windows, tuple(displays), bundles)
                unknown.append("Windows were read from macOS's window server: which display each is on is "
                               "known, which Space is not.")
            except Exception as exc:  # noqa: BLE001 -- no window can be listed: said
                logger.debug("[DesktopTruth] the window server could not list windows: %s", exc)
                unknown.append("Which windows are open is unknown right now (the window server could not be read).")
        visible_spaces = set(in_view.values())
        for w in windows_r.data or []:
            if not isinstance(w, dict) or "id" not in w:
                continue
            space = int(w["space"]) if isinstance(w.get("space"), int) else None
            reachable = (bool(w.get("is-visible")) and not w.get("is-minimized") and not w.get("is-hidden")
                         and (space in visible_spaces if space is not None else False))
            frame = w.get("frame") if isinstance(w.get("frame"), dict) else {}
            windows.append(Window(
                id=int(w["id"]), app=str(w.get("app") or ""),
                title=None if _protected(bundles.get(w.get("pid"))) else (str(w.get("title") or "") or None),
                space=space, display_id=index_to_id.get(int(w.get("display") or 0)),
                reachable=reachable, minimized=bool(w.get("is-minimized")),
                pid=int(w["pid"]) if isinstance(w.get("pid"), int) else None,
                frame=(tuple(int(round(float(frame[k]))) for k in ("x", "y", "w", "h"))   # type: ignore[arg-type]
                       if all(isinstance(frame.get(k), (int, float)) for k in ("x", "y", "w", "h")) else None),
                subrole=str(w.get("subrole") or ""),
                root=w.get("root-window") is not False))
        return DesktopTruth(displays=tuple(displays), windows=tuple(windows), screens_asleep=asleep,
                            unknown=tuple(unknown), yabai=status)

    async def _heal(self, status: str) -> None:
        """Ask the one revive only when yabai does not answer at all --
        several reads in a row; whether anything runs, and how often, is the
        revive's (policy and backoff)."""
        if status not in _DOWN:
            self._down_streak = 0
            return
        self._down_streak += 1
        if self._down_streak < int(_num("JARVIS_YABAI_RECOVER_AFTER", 3, 1, 100)):
            return
        self._down_streak = 0
        # The one revive (yabai_service.revive) decides whether JARVIS may
        # restart yabai at all (desktop.yabai_auto_start) and with which
        # command, at most once per JARVIS_YABAI_RECOVER_BACKOFF_S, and says so
        # when it does; the state itself is said once by yabai_service's watch.
        ok = await self._restart()
        if ok:
            self.restarts += 1
            from backend.core import adaptive_poll
            answered = await adaptive_poll.until(
                self._answers, budget_s=query_budget_s() * 10,
                first_pause_s=0.1, max_pause_s=1.0)
            logger.info("[DesktopTruth] yabai %s after its restart", "answers" if answered else "still not answering")
        self.invalidate()

    async def _answers(self) -> Optional[bool]:
        reply = await self._ask("query", "--displays")
        return True if reply.status not in _DOWN else None


def _protected(bundle: Optional[str]) -> bool:
    """A protected app's window titles are never told (``protected_apps``: the one answer)."""
    if not bundle:
        return False
    try:
        from backend.core.protected_apps import is_protected_app
        return bool(is_protected_app(bundle))
    except Exception:  # noqa: BLE001 -- unknown: told
        return False


def _judge_titles(pids: FrozenSet[int]) -> Mapping[int, Verdict]:
    from backend.vision import window_facts
    return window_facts.words_verdicts(pids)


async def _restart_yabai_service() -> bool:
    """yabai's service brought back, through the one revive
    (``yabai_service.revive``): only when the policy allows it, by the command
    that fits its state (``--start-service`` for a service launchd has not
    loaded -- ``--restart-service`` is a kickstart and cannot start one --
    ``--restart-service`` otherwise). NEVER raises."""
    try:
        from backend.core import yabai_service
        return await yabai_service.revive("not answering desktop truth's reads")
    except Exception as exc:  # noqa: BLE001
        logger.debug("[DesktopTruth] revive failed: %r", exc)
        return False


_SOURCE: Optional[DesktopTruthSource] = None


def get_desktop_truth() -> DesktopTruthSource:
    global _SOURCE
    if _SOURCE is None:
        _SOURCE = DesktopTruthSource()
    return _SOURCE


def query_budget_s() -> float:
    """One yabai query, at most (``JARVIS_YABAI_TIMEOUT_S``): the bound of a
    read of the desktop -- and of the notes a voice turn reads beside it."""
    return _num("JARVIS_YABAI_TIMEOUT_S", 2.0, 0.05, 60.0)


async def bounded_truth(timeout: Optional[float] = None) -> Optional[DesktopTruth]:
    """The snapshot within *timeout* (default: one yabai query's budget), or
    None -- for a turn, which never waits on it. NEVER raises."""
    try:
        budget = timeout if timeout is not None else query_budget_s()
        return await asyncio.wait_for(get_desktop_truth().truth(), timeout=budget)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.debug("[DesktopTruth] no snapshot: %r", exc)
        return None


async def desktop_notes(timeout: Optional[float] = None) -> str:
    """The truth's notes for a brain, bounded. NEVER raises."""
    truth = await bounded_truth(timeout)
    return truth.notes() if truth is not None else ""


def reset_for_tests() -> None:
    global _HEALTH, _SOURCE
    _HEALTH = None
    _SOURCE = None


__all__ = ["window_server_titles", "DesktopTruth", "DesktopTruthSource", "Display", "FAILED", "INSTALLED_NOT_RUNNING", "MALFORMED",
           "NOT_INSTALLED", "NO_ACTIVE_DISPLAY", "OK", "RUNNING_HEALTHY", "YabaiHealth", "yabai_health",
           "yabai_health_sync",
           "TIMEOUT", "UNREACHABLE", "Window", "YabaiReply", "bounded_truth", "classify", "desktop_notes",
           "get_desktop_truth", "message_args", "query_budget_s", "spaces_in_view_sync", "yabai_ask_sync",
           "YabaiMessage",
           "yabai_message_process", "yabai_message_run",
           "reset_for_tests", "socket_path", "yabai_ask"]

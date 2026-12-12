"""
v68.0 PHANTOM HARDWARE PROTOCOL - Software-Defined Ghost Display

This module provides JARVIS with kernel-level virtual display management using
BetterDisplay, eliminating the need for physical HDMI dummy plugs.

FEATURES:
- Multi-path BetterDisplay CLI discovery (no hardcoded paths)
- Automatic virtual display creation and management
- Kernel registration wait loop with exponential backoff
- Permission verification before operations
- Display persistence tracking
- BetterDisplay.app auto-launch support
- Graceful degradation when BetterDisplay unavailable

ROOT CAUSE FIX:
Instead of relying on physical hardware (HDMI dummy plugs), we create
software-defined virtual displays that:
- Cannot be "unplugged"
- Survive system restarts (with re-creation)
- Work on any Mac without additional hardware

USAGE:
    from backend.system.phantom_hardware_manager import get_phantom_manager

    manager = get_phantom_manager()

    # Ensure Ghost Display exists
    success, error = await manager.ensure_ghost_display_exists_async()

    # Check current status
    status = await manager.get_display_status_async()
"""

import asyncio
import functools
import logging
import os
import shutil
import signal
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)


def _bd_num(name: str, default: float, lo: float, hi: float) -> float:
    try:
        return min(hi, max(lo, float((os.environ.get(name) or "").strip() or default)))
    except ValueError:
        return default


def betterdisplay_bundle_id() -> str:
    """BetterDisplay.app's bundle id (``JARVIS_BETTERDISPLAY_BUNDLE_ID``):
    LaunchServices finds the app by it wherever it is installed."""
    return (os.environ.get("JARVIS_BETTERDISPLAY_BUNDLE_ID") or "").strip() or "pro.betterdisplay.BetterDisplay"


def betterdisplay_exposure_check() -> bool:
    """Is what BetterDisplay accepts from OUTSIDE its command line checked
    when it first answers (``JARVIS_BETTERDISPLAY_EXPOSURE_CHECK``)?"""
    return (os.environ.get("JARVIS_BETTERDISPLAY_EXPOSURE_CHECK", "") or "true").strip().lower() not in (
        "0", "false", "no", "off")


def _read_preference(key: str, bundle_id: str) -> Any:
    """BetterDisplay's own setting *key* -- read in this process from the
    preferences daemon (CFPreferences), never by running ``defaults``."""
    from Foundation import CFPreferencesCopyAppValue  # type: ignore[import-not-found]
    return CFPreferencesCopyAppValue(key, bundle_id)


def integration_exposure(read: Optional[Callable[[str, str], Any]] = None) -> Optional[Tuple[str, ...]]:
    """What BetterDisplay will take from outside JARVIS's command line with
    no token: each way in, said; () when there is none; None when its
    settings cannot be read. NEVER raises.

    JARVIS drives BetterDisplay through ``betterdisplaycli`` alone -- nothing
    in it (or J-Prime, or Reactor) uses BetterDisplay's HTTP server or its
    ``betterdisplay://`` links (2026-11-30). Both were found ON with no token
    on the operator's Mac, and BetterDisplay's guide says its HTTP server
    "listens on network interfaces": any machine that can reach the Mac
    could drive its displays, the ghost display among them. A token closes
    both ways in ("prevents external links to perform unwanted actions")."""
    read = read or _read_preference
    bundle = betterdisplay_bundle_id()
    try:
        if read("integrationToken", bundle):
            return ()
        found = []
        if read("integrationHTTP", bundle):
            port = read("integrationHTTPPort", bundle)
            found.append(f"its HTTP server is on with no token{f' (port {port})' if port else ''}: it listens "
                         f"on the network, so anything that can reach this Mac can drive its displays")
        if read("integrationURL", bundle):
            found.append("its betterdisplay:// links act with no token: any page or app that opens one "
                         "drives the displays")
        return tuple(found)
    except Exception:  # noqa: BLE001 -- unread is not "none": said as unknown
        logger.debug("[v68.0] BetterDisplay's integration settings could not be read", exc_info=True)
        return None


def betterdisplay_ready_timeout_s() -> float:
    """How long BetterDisplay may take, once running, to answer its CLI."""
    return _bd_num("JARVIS_BETTERDISPLAY_READY_TIMEOUT_S", 30.0, 1.0, 600.0)


def betterdisplay_probe_s() -> float:
    """One readiness probe (``betterdisplaycli help``), at most."""
    return _bd_num("JARVIS_BETTERDISPLAY_PROBE_S", 3.0, 0.2, 60.0)


def driverkit_recheck_s() -> float:
    """How long an answer short of "approved" for BetterDisplay's system
    extension stands before ``systemextensionsctl`` is asked again
    (``JARVIS_GHOST_DRIVERKIT_RECHECK_S``); an approval stands."""
    return _bd_num("JARVIS_GHOST_DRIVERKIT_RECHECK_S", 300.0, 0.0, 86_400.0)


def betterdisplay_poll_s() -> float:
    """The first pause between readiness probes (doubling up to one probe's
    bound)."""
    return _bd_num("JARVIS_BETTERDISPLAY_POLL_S", 0.25, 0.01, 60.0)


def betterdisplay_resend_floor_s() -> float:
    """The least time a BetterDisplay command's answer is given before it is
    sent again (``JARVIS_BETTERDISPLAY_RESEND_FLOOR_S``): the measured
    retransmission timeout is never shorter (RFC 6298's one-second minimum,
    for the same reason -- a channel answering fast now may be loaded next),
    and it is what an unmeasured command is given first."""
    return _bd_num("JARVIS_BETTERDISPLAY_RESEND_FLOOR_S", 1.0, 0.05, 600.0)


def holder_ready_s() -> float:
    """How long the process that detaches the ghost display may take to say
    it is armed (``JARVIS_GHOST_DISPLAY_HOLDER_READY_S``): an interpreter
    starting, on a Mac that may be paging."""
    return _bd_num("JARVIS_GHOST_DISPLAY_HOLDER_READY_S", 20.0, 0.1, 600.0)


def attach_ready_s() -> float:
    """How long the ghost display may take, once BetterDisplay attached it,
    to be listed by macOS and to stand clear of the user's screens
    (``JARVIS_GHOST_DISPLAY_READY_S``)."""
    return _bd_num("JARVIS_GHOST_DISPLAY_READY_S", 30.0, 0.1, 600.0)


_RESOLUTION = __import__("re").compile(r"^\d{2,5}x\d{2,5}$")


def parse_mode(raw: str) -> Dict[str, Any]:
    """``{"resolution", "connected"}`` from BetterDisplay's answer to
    ``get -connected -resolution``. It answers comma-separated values --
    ``JARVIS GHOST,on,2560x1440,1440x900`` -- in an order that varies (the
    display's name came first in one answer and second in another), so each
    value is read by its SHAPE: on/off is the connection, every WxH a
    resolution it reported (``resolutions``; it reports two, and in varying
    order, so a check of a resolution asks whether it is AMONG them;
    ``resolution`` is the first, for display). The ``connected: true`` /
    ``resolution: WxH`` lines of older versions are read too. A refusal
    ("Failed. ...") is unknown."""
    result: Dict[str, Any] = {"resolution": "unknown", "connected": False, "resolutions": []}
    text = (raw or "").strip()
    if not text or text.lower().startswith("failed"):
        return result
    for line in text.splitlines():
        lower = line.strip().lower()
        if lower.startswith("resolution:"):
            result["resolutions"].append(line.split(":", 1)[1].strip())
            continue
        if lower.startswith("connected:"):
            result["connected"] = "true" in lower or lower.endswith(" on")
            continue
        for value in (v.strip() for v in line.split(",")):
            low = value.lower()
            if low in ("on", "off"):
                result["connected"] = low == "on"
            elif _RESOLUTION.match(low) and value not in result["resolutions"]:
                result["resolutions"].append(value)
    if result["resolutions"]:
        result["resolution"] = result["resolutions"][0]
    return result


class BetterDisplayNotReady(asyncio.TimeoutError):
    """BetterDisplay cannot answer now -- not installed, not running and not
    launchable, or running without answering its CLI within the readiness
    budget. A TimeoutError, so every caller's "no answer" handling applies;
    its message says WHICH."""


class UntargetedDisplayCommand(ValueError):
    """A BetterDisplay command that does not say which display it is for --
    refused, never sent: BetterDisplay would choose for itself, and it chose
    the user's own screen (``ghost_display_reconciler.names_its_display``)."""

# Lazy imports for memory_types used by DisplayPressureController
# (deferred to avoid circular imports during early startup)
_memory_types_loaded = False
DisplayState = None
PressureTier = None
MemoryBudgetEventType = None


def _ensure_memory_types():
    """Load memory_types on first use to avoid circular import at module load."""
    global _memory_types_loaded, DisplayState, PressureTier, MemoryBudgetEventType
    if _memory_types_loaded:
        return
    from backend.core.memory_types import (
        DisplayState as _DS,
        PressureTier as _PT,
        MemoryBudgetEventType as _MBET,
    )
    DisplayState = _DS
    PressureTier = _PT
    MemoryBudgetEventType = _MBET
    _memory_types_loaded = True


# =============================================================================
# v68.0: DISPLAY STATUS DATACLASS
# =============================================================================

@dataclass
class VirtualDisplayInfo:
    """Information about a virtual display."""
    display_id: Optional[int] = None
    name: str = ""
    resolution: str = ""
    is_active: bool = False
    is_jarvis_ghost: bool = False
    space_id: Optional[int] = None
    created_at: Optional[datetime] = None
    #: The reconciler's entry for this screen (``GhostDisplay``): its tags are
    #: how every BetterDisplay command names it. None until measured.
    screen: Any = None


class Attached(NamedTuple):
    """What attaching the ghost display came to (``_attach_async``)."""
    ok: bool
    why: Optional[str] = None                 # when not ok: what stood in the way, and what was done about it
    mode_ok: bool = False                     # macOS reports it in the mode asked for


@dataclass
class PhantomHardwareStatus:
    """Overall status of the Phantom Hardware system."""
    cli_available: bool = False
    cli_path: Optional[str] = None
    cli_version: Optional[str] = None
    app_running: bool = False
    driverkit_approved: bool = False
    ghost_display_active: bool = False
    ghost_display_info: Optional[VirtualDisplayInfo] = None
    permissions_ok: bool = False
    last_check: Optional[datetime] = None
    error: Optional[str] = None


# =============================================================================
# v68.0: PHANTOM HARDWARE MANAGER SINGLETON
# =============================================================================

class PhantomHardwareManager:
    """
    v68.0 PHANTOM HARDWARE PROTOCOL: Software-Defined Ghost Display Manager.

    This singleton manages virtual displays created via BetterDisplay,
    eliminating the need for physical HDMI dummy plugs.

    Architecture:
    1. CLI Discovery - Find BetterDisplay CLI dynamically
    2. App Verification - Ensure BetterDisplay.app is running
    3. Display Creation - Create virtual display with correct settings
    4. Registration Wait - Wait for kernel to recognize display
    5. Yabai Integration - Verify yabai can see the display
    """

    _instance: Optional['PhantomHardwareManager'] = None

    def __new__(cls) -> 'PhantomHardwareManager':
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        if self._initialized:
            return

        self._initialized = True

        # Configuration from environment
        from backend.core.own_hardware import ghost_display_name
        self.ghost_display_name = ghost_display_name()
        self.preferred_resolution = os.getenv("JARVIS_GHOST_RESOLUTION", "1920x1080")
        self.preferred_aspect = os.getenv("JARVIS_GHOST_ASPECT", "16:9")
        #: HiDPI rendering on the ghost display (JARVIS_GHOST_HIDPI, default off:
        #: a 1x framebuffer is a quarter of a 2x one -- the operator's choice,
        #: 2026-11-15 -- and nobody looks at this display).
        self.preferred_hidpi = (os.getenv("JARVIS_GHOST_HIDPI") or "off").strip().lower() in ("1", "true", "yes", "on")

        # CLI discovery paths beyond PATH (in priority order). A package
        # manager's bin folder is not listed: it is on the user's PATH, which
        # Strategy 1 searches (backend.core.host_tools).
        self._cli_search_paths = [
            os.path.expanduser("~/.local/bin/betterdisplaycli"),
            os.path.expanduser("~/bin/betterdisplaycli"),
            "/Applications/BetterDisplay.app/Contents/MacOS/betterdisplaycli",
        ]

        # Cached CLI path
        self._cached_cli_path: Optional[str] = None
        self._cli_version: Optional[str] = None
        # DriverKit approval (``systemextensionsctl``): (answer, when asked).
        # An approval is kept; anything else is asked again after
        # JARVIS_GHOST_DRIVERKIT_RECHECK_S -- the user may approve meanwhile.
        self._driverkit: Optional[Tuple[Optional[bool], float]] = None

        # Display state tracking
        self._ghost_display_info: Optional[VirtualDisplayInfo] = None
        self._last_status_check: Optional[datetime] = None
        self._status_cache_ttl = timedelta(seconds=30)
        self._ensure_inflight: Optional[asyncio.Task] = None
        self._last_registration_state: Dict[str, Any] = {}
        self._registration_latency_ema: Optional[float] = None
        self._registration_latency_alpha = float(
            os.getenv("JARVIS_GHOST_REGISTRATION_EMA_ALPHA", "0.35")
        )
        self._registration_wait_cap_seconds = float(
            os.getenv("JARVIS_GHOST_REGISTRATION_WAIT_CAP_SECONDS", "45.0")
        )
        self._registration_stabilization_seconds = float(
            os.getenv("JARVIS_GHOST_REGISTRATION_STABILIZATION_SECONDS", "4.0")
        )

        # Stats
        self._stats = {
            "displays_created": 0,
            "cli_discoveries": 0,
            "registration_waits": 0,
            "total_queries": 0,
            "resolution_changes": 0,
            "disconnects": 0,
            "reconnects": 0,
        }

        # v284.0: The organ that can COUNT. Constructed here and handed this
        # manager's own CLI runner, so multi-path discovery, app auto-launch and
        # path caching are not reimplemented next door — the reconciler owns the
        # arithmetic, this class keeps owning the plumbing.
        self._reconciler = None  # lazily built; see _get_reconciler()
        self._last_inventory = None

        # The process that detaches the display when this one stops or dies
        # (``_hold_for_owner``), the command it holds, and how it is started
        # (a test's own).
        self._holder = None
        self._held = ()
        self._spawn_holder = None
        self._armed = None

        logger.info("[v68.0] 👻 PHANTOM HARDWARE: Manager initialized")

    # =========================================================================
    # THE DISPLAY LEAVES WITH JARVIS
    #
    # An attached ghost display is a part of the desktop the user cannot see.
    # Two facts make it safe, and neither is assumed:
    #
    #   HELD    a process bound to this one detaches it when JARVIS stops OR
    #           dies (``backend.core.last_act``) -- and has SAID it is armed.
    #   APART   macOS lists it as an active display, sharing no border with a
    #           screen of the user's (``system.user_screens``).
    #
    # The net goes up before the trapeze: the holder is armed BEFORE the
    # display is attached (``_attach_async``), so there is no moment at which
    # it is attached and nothing would detach it. A display that does not
    # reach both facts is detached again and the caller is told why.
    # =========================================================================

    #: Class-level defaults: a manager made without __init__ (a test's bare
    #: one) has them too.
    _holder: Any = None
    _held: Tuple[str, ...] = ()
    _spawn_holder: Any = None
    #: The holder's word that it is armed (``owned_process.announced``), asked
    #: once per holder and awaited by whoever needs it.
    _armed: Any = None
    _hold_lock: Optional[asyncio.Lock] = None
    #: Why the display is not held, for whoever is told it was not attached.
    _unheld: str = ""
    #: The CGDirectDisplayID macOS last listed the ghost display under.
    _attached_id: Optional[int] = None
    #: The user's screens (their frames) for which macOS kept the ghost
    #: display on a border wherever it was asked to stand: not attached again
    #: until they change.
    _refused_for: Optional[Tuple[Any, ...]] = None
    #: JARVIS is stopping (``release_async``): nothing attaches the display.
    _leaving: bool = False
    #: What BetterDisplay was last said to accept from outside with no token
    #: (``integration_exposure``): said when it changes, not on every start.
    _exposure_said: Optional[Tuple[str, ...]] = None
    #: How long BetterDisplay takes to answer, per kind of command
    #: (``ghost_display_reconciler.command_shape``): Jacobson/Karels smoothed
    #: round-trip times (``link_transport.RttEstimator``), from which an
    #: overdue answer is told from a slow one (``_resend_after``).
    _latency: Optional[Dict[Tuple[str, ...], Any]] = None

    @staticmethod
    def leaves_with_owner() -> bool:
        """Is the ghost display detached when JARVIS stops or dies
        (``JARVIS_GHOST_DISPLAY_LEAVES_WITH_JARVIS``)?"""
        return (os.environ.get("JARVIS_GHOST_DISPLAY_LEAVES_WITH_JARVIS", "") or "true").strip().lower() not in (
            "0", "false", "no", "off")

    @staticmethod
    def _start_holder(argv: List[str], resend_after_s: Optional[float] = None) -> Any:
        """Start the last act holding *argv* (blocking: off the loop), bound
        to this process, its output in JARVIS's log directory. It is handed
        one end of a pipe to say "armed" on; the other is the returned
        process's ``ready_fd``. *resend_after_s*: when its command's answer is
        overdue and it is sent again (``last_act.RESEND_ENV``) -- the command
        is BetterDisplay's, whose channel loses requests."""
        from backend.core.host_platform import log_dir
        from backend.core.last_act import RESEND_ENV, command
        from backend.core.ouroboros.cli.audio_daemon_reflex import spawn_detached
        from backend.core.owned_process import bound_to, readiness_pipe

        env = bound_to()
        if resend_after_s is not None:
            env[RESEND_ENV] = f"{float(resend_after_s):g}"
        read_fd, write_fd = readiness_pipe()
        try:
            proc = spawn_detached(command(argv, ready_fd=write_fd), env=env,
                                  log=log_dir() / "ghost-display-leave.log", pass_fds=(write_fd,))
        finally:
            os.close(write_fd)                        # the child's copy is the only one left
        if proc is None:
            os.close(read_fd)
            return None
        setattr(proc, "ready_fd", read_fd)             # the owner's end, read once (``_hear``)
        return proc

    @staticmethod
    def _hear(holder: Any) -> Any:
        """*holder*'s word that it is armed, asked for once: a future of
        True (it said so), or False (it ended, or the time for it passed, or
        it was given nothing to say it on)."""
        from backend.core.owned_process import announced

        fd = getattr(holder, "ready_fd", None)
        if fd is None:
            done: "asyncio.Future[bool]" = asyncio.get_running_loop().create_future()
            done.set_result(False)
            return done
        holder.ready_fd = None                        # asked once: the descriptor is the asker's now
        return asyncio.ensure_future(announced(int(fd), holder_ready_s()))

    async def _hold_for_owner(self) -> bool:
        """The ghost display is held by a last act (``backend.core.last_act``):
        a process bound to this one that detaches it -- ``set -tagID=<its
        virtual screen> -connected=off`` -- when this one stops OR dies. An
        attached ghost display with no JARVIS running is a part of the desktop
        nobody sees: 2026-11-18, the kernel ended without a teardown and the
        user's pointer slid onto it.

        True: the display may be attached -- its holder SAID it is armed
        (a holder still starting hears nothing: 2026-11-21, a release that
        came while one was starting ended it with SIGTERM's default action,
        and the display stayed), or the operator set it to stay. False:
        nothing would detach it (``_unheld`` says why), so nothing may attach
        it. One holder per command (a screen recreated under a new tag gets a
        new one). NEVER raises."""
        try:
            if not self.leaves_with_owner():
                return True
            cli = self._cached_cli_path
            selector = await self._ghost_selector() if cli else ""
            if not cli or not selector:
                self._unheld = "it cannot be named, so no process could be held to detach it"
                return False
            argv = (cli, "set", selector, "-connected=off")
            from backend.core.owned_process import exit_code

            if self._hold_lock is None:
                self._hold_lock = asyncio.Lock()
            async with self._hold_lock:
                if self._leaving:
                    self._unheld = "JARVIS is stopping"
                    return False
                if self._holder is None or exit_code(self._holder) is not None or self._held != argv:
                    if self._holder is not None and exit_code(self._holder) is None:
                        # It names a screen that is no longer the ghost: ended
                        # without its act (SIGKILL is the one signal it cannot answer).
                        self._holder.kill()
                    spawn = self._spawn_holder or functools.partial(
                        self._start_holder, resend_after_s=self._resend_after(argv[1:]))
                    self._holder = await asyncio.to_thread(spawn, list(argv))
                    self._held = argv if self._holder is not None else ()
                    self._armed = self._hear(self._holder) if self._holder is not None else None
                holder, armed = self._holder, self._armed
            if holder is None or armed is None:
                self._unheld = "the process that detaches it when JARVIS stops or dies could not be started"
                return False
            if await asyncio.shield(armed):
                logger.info("[phantom] the ghost display is held by pid %s: it is detached when JARVIS "
                            "stops or dies", getattr(holder, "pid", "?"))
                return True
            self._unheld = (f"the process that detaches it when JARVIS stops or dies (pid "
                            f"{getattr(holder, 'pid', '?')}) did not say it was armed within {holder_ready_s():g}s")
            if self._holder is holder:
                # It never armed, so it cannot be told anything: ended, and
                # the next attach starts one that can. (One a release took
                # over meanwhile is the release's to end.)
                self._holder, self._held, self._armed = None, (), None
                if exit_code(holder) is None:
                    holder.kill()
            return False
        except Exception as exc:  # noqa: BLE001
            self._unheld = f"the process that detaches it could not be set up ({type(exc).__name__}: {exc})"
            logger.debug("[phantom] the ghost display could not be held", exc_info=True)
            return False

    # -- what macOS says ---------------------------------------------------------------------

    @staticmethod
    def _active_frames() -> Optional[Dict[int, Tuple[int, int, int, int]]]:
        """Every display macOS lists as ACTIVE (``CGGetActiveDisplayList``)
        and where it stands: id -> (x, y, w, h), global points. None when the
        display server cannot be asked -- never an empty desktop."""
        from backend.core import native_display

        shown = {int(d["display_id"]): (int(d["position"][0]), int(d["position"][1]), int(d["width"]),
                                        int(d["height"]))
                 for d in native_display.displays()}
        return shown or None

    async def _attached_reading(self) -> Optional[Tuple[int, Tuple[int, int, int, int], Tuple[Any, ...]]]:
        """The ghost display as macOS has it NOW: (its CGDirectDisplayID, its
        frame, the frames of every other active display) -- or None while it
        is not an active display. Which display it is comes from the desktop
        truth, rebuilt for the reading (as ``_mode_is``); that it is live and
        where it stands come from CoreGraphics' own list. NEVER raises."""
        try:
            from backend.core import ghost_geometry
            from backend.core.desktop_truth import get_desktop_truth

            get_desktop_truth().invalidate()
            geo = await ghost_geometry.current()
            shown = self._active_frames()
            if geo is None or not shown or int(geo.display_id) not in shown:
                return None
            ghost = int(geo.display_id)
            return ghost, shown[ghost], tuple(sorted(f for i, f in shown.items() if i != ghost))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.debug("[phantom] the ghost display could not be read", exc_info=True)
            return None

    async def _ghost_live(self) -> Optional[bool]:
        """Does macOS list the ghost display as active? By the id it was last
        attached under; a display this manager never read is found by what
        the desktop truth says is JARVIS's. None: it cannot be told (never
        read as "gone"). NEVER raises."""
        try:
            shown = self._active_frames()
            if shown is None:
                return None
            if self._attached_id is not None:
                return self._attached_id in shown
            from backend.core import ghost_geometry
            from backend.core.desktop_truth import bounded_truth, get_desktop_truth

            get_desktop_truth().invalidate()
            truth = await bounded_truth()
            if truth is None:
                return None
            geo = ghost_geometry.from_truth(truth)
            return geo is not None and int(geo.display_id) in shown
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            return None

    async def _await_gone(self, budget_s: float) -> Optional[bool]:
        """Waited (at most *budget_s*) for macOS to stop listing the ghost
        display -- the evidence that it left, not the command having run.
        True: gone. False: still listed. None: it cannot be told (not waited
        on: no answer is coming)."""
        from backend.core import adaptive_poll

        async def settled() -> Optional[str]:
            live = await self._ghost_live()
            return "gone" if live is False else "untold" if live is None else None
        answer = await adaptive_poll.until(settled, budget_s=budget_s, first_pause_s=0.02, max_pause_s=0.5)
        if answer == "gone":
            self._attached_id = None
            if self._ghost_display_info is not None:
                self._ghost_display_info.is_active = False
            return True
        return None if answer == "untold" else False

    async def _detach_unready(self, cli: Optional[str], *, connected: bool = False) -> None:
        """A display that did not become HELD and APART is not left attached.
        *connected*: BetterDisplay was told to connect it -- so it is told to
        disconnect it even while macOS lists nothing (a display that shows
        up after it was given up on is one nobody confirmed). NEVER raises."""
        try:
            if not connected and await self._ghost_live() is False:
                return
            if await self._set_connected_async(cli, False):
                await self._await_gone(attach_ready_s())
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.debug("[phantom] an unready ghost display was not detached", exc_info=True)

    async def _attach_async(self, cli: Optional[str], *, resolution: str = "") -> Attached:
        """THE way the ghost display comes into use -- made, found, restored
        by BetterDisplay at login, or reconnected after memory pressure:

        1. HELD first: the process that detaches it is started and has said
           it is armed. Otherwise it is not attached (and one already
           attached is detached): nothing would take it away if JARVIS died.
        2. Attached (``set -connected=on``), unless macOS already lists it.
        3. LIVE: macOS lists it among its active displays.
        4. In its mode (*resolution*, or the one configured) -- a display
           re-attached comes back in whatever mode macOS stored.
        5. APART: it shares no border with a screen of the user's (the
           keeper moves it to a corner; what macOS then reports is the
           evidence).

        Each step waits on its evidence, inside ``JARVIS_GHOST_DISPLAY_READY_S``
        -- never a fixed sleep. A display that does not get there is detached
        again and ``why`` says which step. NEVER raises."""
        from backend.core import adaptive_poll
        from backend.system import user_screens

        try:
            if self._leaving:
                return Attached(False, "JARVIS is stopping: its display is not attached")
            if not cli:
                return Attached(False, "BetterDisplay's command-line tool is not available")
            # Before anything that can attach it: the user's screens are kept
            # as they were, and JARVIS's display off their borders.
            await user_screens.get_user_screen_keeper().arm()
            if not await self._hold_for_owner():
                await self._detach_unready(cli)
                return Attached(False, f"JARVIS's display was not attached: {self._unheld}")
            shown = self._active_frames()
            reading = await self._attached_reading()
            users = reading[2] if reading is not None else tuple(sorted(shown.values())) if shown else None
            if reading is None and users is not None and users == self._refused_for:
                return Attached(False, "JARVIS's display was not attached: with your screens arranged as they "
                                       "are, macOS kept it on a border of yours wherever it was asked to stand")
            loop = asyncio.get_running_loop()
            deadline = loop.time() + attach_ready_s()
            if reading is None:
                if self._leaving or not await self._set_connected_async(cli, True):
                    return Attached(False, "JARVIS's display was not attached: BetterDisplay did not connect it")
                reading = await adaptive_poll.until(self._attached_reading, budget_s=deadline - loop.time(),
                                                    first_pause_s=0.05, max_pause_s=1.0)
                if reading is None:
                    await self._detach_unready(cli, connected=True)
                    return Attached(False, f"JARVIS's display was connected and macOS did not list it as an "
                                           f"active display within {attach_ready_s():g}s; it was disconnected again")
            self._attached_id = reading[0]
            if self._ghost_display_info is not None:
                self._ghost_display_info.is_active = True
                self._ghost_display_info.display_id = reading[0]
            mode_ok = bool(await (self.set_resolution_async(resolution) if resolution
                                  else self.apply_display_mode_async(cli)))

            async def apart() -> bool:
                now = await self._attached_reading()
                return now is not None and (not user_screens.apart_enabled() or not any(
                    user_screens.shared_border(now[1], other) for other in now[2]))
            if not await adaptive_poll.until(apart, budget_s=max(0.0, deadline - loop.time()),
                                             first_pause_s=0.05, max_pause_s=1.0):
                still = await self._attached_reading()
                self._refused_for = still[2] if still is not None else users
                await self._detach_unready(cli)
                return Attached(False, f"JARVIS's display was attached and still shared a border with a screen "
                                       f"of yours after {attach_ready_s():g}s (the pointer could cross onto it); "
                                       f"it was detached again", mode_ok)
            self._refused_for = None
            if self._leaving:
                await self._detach_unready(cli)
                return Attached(False, "JARVIS is stopping: its display was detached again", mode_ok)
            return Attached(True, None, mode_ok)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.debug("[phantom] the ghost display was not attached", exc_info=True)
            return Attached(False, f"JARVIS's display was not attached: {type(exc).__name__}: {exc}")

    async def _attach_measured(self, display: Any) -> bool:
        """The reconciler found the ghost display defined and detached: it is
        attached the one way (``_attach_async``), never by a command of the
        reconciler's own -- which held nothing and confirmed nothing."""
        info = self._ghost_display_info
        if info is None:
            self._ghost_display_info = VirtualDisplayInfo(
                name=getattr(display, "name", "") or self.ghost_display_name,
                resolution=self.preferred_resolution, is_jarvis_ghost=True, screen=display)
        else:
            info.screen = display
        attached = await self._attach_async(self._cached_cli_path or await self._discover_cli_path_async())
        if not attached.ok:
            logger.warning("[phantom] %s", attached.why)
        return attached.ok

    async def release_async(self, *, grace_s: Optional[float] = None) -> Optional[bool]:
        """JARVIS is stopping: the ghost display is detached, and seen to be.

        The holder is told to stop and does it -- the same act, by the same
        process, as when JARVIS dies. It is told only once it has said it is
        armed (its word is waited for: a signal before that ends it unheard,
        and the display stays). A holder that cannot do it -- it never armed,
        it is already gone, its command failed -- is not counted on: the same
        command is sent from here. Either way what is waited for is macOS no
        longer listing the display, inside *grace_s*
        (``JARVIS_GHOST_DISPLAY_LEAVE_GRACE_S``; default the act's own time).
        An armed holder is never forced: past the grace it finishes on its
        own. True: detached. False: it could not be detached. None: nothing
        held the display, or it is still detaching. NEVER raises."""
        self._leaving = True
        try:
            from backend.core import last_act
            from backend.core.owned_process import exit_code, exited, float_env

            # Under the holder's lock: a holder being started this instant is
            # the one released -- not missed, to outlive the release.
            if self._hold_lock is None:
                self._hold_lock = asyncio.Lock()
            async with self._hold_lock:
                holder, armed = self._holder, self._armed
                self._holder, self._held, self._armed = None, (), None
            if holder is None:
                return None
            grace = grace_s if grace_s is not None else float_env(
                "JARVIS_GHOST_DISPLAY_LEAVE_GRACE_S", last_act.timeout_s(), 0.1, log=logger)
            loop = asyncio.get_running_loop()
            deadline = loop.time() + grace
            done = False                                  # the holder's own command ended with 0
            if exit_code(holder) is None:
                heard = False
                if armed is not None:
                    try:
                        heard = bool(await asyncio.wait_for(asyncio.shield(armed), timeout=grace))
                    except asyncio.TimeoutError:
                        heard = False
                if heard:
                    holder.send_signal(signal.SIGTERM)
                    if not await exited(holder, max(0.0, deadline - loop.time())):
                        logger.warning("[phantom] the ghost display is still being detached after %.1fs "
                                       "(pid %s finishes on its own)", grace, getattr(holder, "pid", "?"))
                        return None
                    done = exit_code(holder) == 0
                    if not done:
                        logger.warning("[phantom] the holder's command to detach the ghost display ended with "
                                       "%s: sending it from here", exit_code(holder))
                else:
                    logger.warning("[phantom] the ghost display's holder (pid %s) never said it was armed: "
                                   "it is ended and the display is detached from here",
                                   getattr(holder, "pid", "?"))
                    holder.kill()
            if not done:
                if await self._ghost_live() is False:
                    done = True                           # it had already left
                elif not await self._set_connected_async(self._cached_cli_path, False):
                    logger.warning("[phantom] the ghost display was not detached")
                    return False
            gone = await self._await_gone(max(0.0, deadline - loop.time()))
            if gone is False:
                logger.warning("[phantom] the ghost display was not detached: macOS still lists it %.1fs "
                               "after it was told to leave", grace)
                return False
            if self._ghost_display_info is not None:
                self._ghost_display_info.is_active = False
            self._attached_id = None
            self._forget_ghost_selector()
            self._stats["disconnects"] += 1
            logger.info("[phantom] Ghost display detached: JARVIS is stopping%s",
                        "" if gone else " (BetterDisplay said so; macOS could not be asked)")
            return True
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.debug("[phantom] the ghost display was not released", exc_info=True)
            return None

    # =========================================================================
    # v284.0: GHOST DISPLAY RECONCILIATION
    # =========================================================================

    def _get_reconciler(self):
        """The reconciler, wired to this manager's CLI. NEVER raises.

        Built lazily so importing this module never drags in the reconciler,
        and so the CLI runner it receives is bound to THIS manager instance
        rather than whichever singleton happened to exist first.
        """
        if self._reconciler is None:
            try:
                from backend.system.ghost_display_reconciler import (
                    GhostDisplayReconciler,
                )
                self._reconciler = GhostDisplayReconciler(
                    self.ghost_display_name, run_cli=self._run_cli_async, attach=self._attach_measured)
            except Exception:  # noqa: BLE001
                logger.debug("[v284.0] reconciler unavailable", exc_info=True)
                return None
        return self._reconciler

    #: Is BetterDisplay answering its CLI? Established by _ensure_cli_ready
    #: (launching the app when allowed) and lost when the app quits (the
    #: desktop watch says so, or an unanswered call finds it gone). Class-level
    #: defaults: an instance made without __init__ (the singleton's __new__,
    #: a test's bare manager) has them too, as _breaker_key's getattr assumes.
    _cli_ready: bool = False
    _ready_lock: Optional[asyncio.Lock] = None
    _ready_latency_s: Optional[float] = None
    _unwatch_app: Any = None

    #: BetterDisplay operations that only READ (its grammar puts the
    #: operation first). Everything else -- create, set, discard, toggle, and
    #: launching the app -- is an ACTION and runs under its own breaker, so a
    #: run of hung reads never refuses the call that would repair the display.
    _READ_OPERATIONS = frozenset({"get", "help"})

    def _is_cli(self, binary: str) -> bool:
        """Is *binary* (a basename) the BetterDisplay CLI?"""
        cli_names = {os.path.basename(p) for p in getattr(self, "_cli_search_paths", ()) or ()}
        cached = getattr(self, "_cached_cli_path", None)
        if cached:
            cli_names.add(os.path.basename(cached))
        return binary in cli_names

    def _breaker_key(self, argv: Tuple[str, ...]) -> str:
        """The breaker this call runs under. NEVER raises."""
        binary = os.path.basename(str(argv[0])) if argv else "?"
        try:
            operation = str(argv[1]).lower() if len(argv) > 1 else ""
            if self._is_cli(binary):
                role = "read" if operation in self._READ_OPERATIONS else "act"
            else:
                role = "act" if binary == "open" else "read"
        except Exception:  # noqa: BLE001
            role = "act"                                  # never refuse a repair by mistake
        return f"ghost-display:{binary}:{role}"

    async def _exec(self, *argv: str, timeout: float) -> Any:
        """Run one external command for the Ghost Display, bounded. Returns
        its ``CompletedProcess`` (``returncode``, ``stdout``, ``stderr`` as
        bytes); raises ``asyncio.TimeoutError`` when it gives no answer.

        Through the ONE bounded runner (``bounded_subprocess.run_bounded``):
        own process group, whole group killed on timeout, reap bounded, and a
        circuit breaker per binary. Every call here used
        ``wait_for(proc.communicate(), timeout)`` and walked away from a
        timed-out child WITHOUT killing it. With BetterDisplay 5 that child is
        an app instance: when its command-line integration does not answer,
        the binary "proceeds with app launch" and stays -- so each unanswered
        probe left another BetterDisplay running (2026-11-10). The breaker
        then stops asking a binary that keeps hanging, instead of starting
        another copy every few seconds.
        """
        from backend.core.bounded_subprocess import run_bounded, run_resending
        from backend.system.ghost_display_reconciler import resendable

        cli = bool(argv) and self._is_cli(os.path.basename(str(argv[0])))
        if cli:
            from backend.system.ghost_display_reconciler import names_its_display
            if not names_its_display(tuple(argv[1:])):
                raise UntargetedDisplayCommand(
                    f"refused: '{' '.join(map(str, argv[1:]))}' names no display")
            # A READ never launches BetterDisplay: launching it restores its
            # virtual screens, so a health check asking "is the ghost
            # connected?" would bring back a display the pressure controller
            # had shed. An ACTION (create / set / connect / discard) may.
            # No CLI call is made before BetterDisplay can answer it: made
            # earlier, it waits on an app that is not there, times out, and
            # trips the breaker that then refuses the calls made once the app
            # IS up -- 2026-11-13, the boot reported "BetterDisplay CLI not
            # found" with the CLI installed, and the ghost display it could
            # not see came back on its own when the app was launched.
            await self._ensure_cli_ready(launch=self._breaker_key(tuple(argv)).endswith(":act"))
        key = self._breaker_key(tuple(argv))
        if cli and resendable(tuple(argv[1:])):
            # BetterDisplay's command line asks the running app over
            # distributed notifications, which lose a request (or its answer)
            # now and then: waiting out the whole budget for an answer that
            # will never come is what left the ghost display attached
            # (2026-11-28..30). An answer overdue by what is measured is sent
            # again (bounded_subprocess.run_resending).
            done, took = await asyncio.to_thread(
                run_resending, list(argv), budget_s=timeout,
                first_attempt_s=self._resend_after(argv[1:]), key=key)
        else:
            began = time.monotonic()
            done = await asyncio.to_thread(run_bounded, list(argv), timeout=timeout, key=key)
            took = time.monotonic() - began
        if cli and done is not None and took is not None:
            self._observe(argv[1:], took)
        if done is None:
            if cli and not await self._check_app_running_async():
                # Unanswered because BetterDisplay went away: readiness is
                # re-established (and the app relaunched, when allowed) by the
                # next call. Still running, the CLI itself hangs -- the
                # breaker's case, and it is left to govern: re-probing
                # readiness on every call would defeat it.
                self._cli_ready = False
            raise asyncio.TimeoutError(
                f"{os.path.basename(str(argv[0]))} gave no answer within {timeout:.0f}s "
                f"(or is refused for now by its circuit breaker)")
        return done

    def _observe(self, args: Sequence[str], took_s: float) -> None:
        """Learn how long an answered BetterDisplay command took, for its
        kind (``command_shape``). NEVER raises."""
        try:
            from backend.core.ouroboros.governance.link_transport import RttEstimator
            from backend.system.ghost_display_reconciler import command_shape

            if self._latency is None:
                self._latency = {}
            self._latency.setdefault(command_shape(tuple(args)), RttEstimator()).observe(took_s)
        except Exception:  # noqa: BLE001 -- an unlearned time is the floor's
            logger.debug("[phantom] a BetterDisplay answer's time was not learned", exc_info=True)

    def _resend_after(self, args: Sequence[str]) -> float:
        """When an unanswered BetterDisplay command (*args*, operation first)
        is overdue: its kind's retransmission timeout once one of its answers
        has been measured; before that, the slowest any kind has measured
        (one channel: the same app, launched the same way); before anything,
        the floor (``betterdisplay_resend_floor_s``). NEVER raises."""
        floor = betterdisplay_resend_floor_s()
        try:
            from backend.system.ghost_display_reconciler import command_shape

            known = self._latency or {}
            own = known.get(command_shape(tuple(args)))
            rto = own.rto_s(floor) if own is not None else None
            if rto is None:
                rto = max((r for r in (e.rto_s(floor) for e in known.values()) if r is not None), default=None)
            return floor if rto is None else rto
        except Exception:  # noqa: BLE001
            return floor

    async def _ensure_cli_ready(self, *, launch: bool = True) -> None:
        """BetterDisplay is running and answers its CLI -- or
        :class:`BetterDisplayNotReady` saying why. Single-flight: concurrent
        callers wait on one launch and one readiness wait. *launch* False (a
        read): a BetterDisplay that is not running is reported, not started.

        Installed (the CLI file exists), running (the desktop watch's running
        apps, else ``pgrep``), launched by bundle id when it is not, then
        ASKED until it answers -- ``help``, probed with backoff for up to
        ``JARVIS_BETTERDISPLAY_READY_TIMEOUT_S`` (measured on this Mac: 4.2 s
        from launch; the fixed 3 s wait it replaces was shorter). The probes
        run outside the breaker: an app still starting is not a CLI that hangs.
        """
        if launch:
            # Before anything that can attach the ghost display (launching
            # BetterDisplay restores it; an action may connect it): macOS then
            # applies whatever modes it stored for that set of displays, and
            # the user's screens are kept as they were (system.user_screens).
            # Never for a read -- it starts the desktop watch.
            from backend.system.user_screens import get_user_screen_keeper
            await get_user_screen_keeper().arm()
        if self._cli_ready:
            return
        if self._ready_lock is None:
            self._ready_lock = asyncio.Lock()
        async with self._ready_lock:
            if self._cli_ready:
                return
            path = await self._discover_cli_path_async()
            if not path:
                raise BetterDisplayNotReady("BetterDisplay's command-line tool (betterdisplaycli) is not installed")
            started = time.monotonic()
            if not await self._check_app_running_async():
                if not launch:
                    raise BetterDisplayNotReady("BetterDisplay is not running")
                if not await self._launch_betterdisplay_app_async():
                    raise BetterDisplayNotReady(
                        f"BetterDisplay ({betterdisplay_bundle_id()}) is not running and could not be launched")
            version = await self._await_cli_answer(path, started + betterdisplay_ready_timeout_s())
            if version is None:
                raise BetterDisplayNotReady(
                    f"BetterDisplay is running but did not answer its command-line integration within "
                    f"{betterdisplay_ready_timeout_s():.0f}s")
            self._cli_version = version
            self._ready_latency_s = round(time.monotonic() - started, 2)
            self._cli_ready = True
            self._follow_app()
            await self._say_exposure()
            logger.info("[v68.0] BetterDisplay answering (%s) after %.1fs", version, self._ready_latency_s)

    async def _await_cli_answer(self, path: str, deadline: float) -> Optional[str]:
        """Ask ``help`` until BetterDisplay answers or *deadline*; its version
        line, or None. Outside the breaker (see _ensure_cli_ready)."""
        from backend.core.adaptive_poll import until
        from backend.core.bounded_subprocess import run_bounded

        async def answer() -> Optional[str]:
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            done = await asyncio.to_thread(run_bounded, [path, "help"], timeout=min(betterdisplay_probe_s(), left),
                                           breaker=False)
            if done is not None and done.returncode == 0:
                first = (done.stdout or b"").decode(errors="replace").strip().split("\n")[0]
                if first and "failed" not in first.lower():
                    return first.split(" - ")[0].strip() or None
            return None
        return await until(answer, budget_s=deadline - time.monotonic(), first_pause_s=betterdisplay_poll_s(),
                           max_pause_s=betterdisplay_probe_s())

    async def _say_exposure(self) -> None:
        """Say once -- and again only when it changes -- what BetterDisplay
        accepts from outside with no token (``integration_exposure``), read
        off the loop and bounded by one probe's time. NEVER raises."""
        if not betterdisplay_exposure_check():
            return
        try:
            found = await asyncio.wait_for(asyncio.to_thread(integration_exposure), betterdisplay_probe_s())
        except Exception:  # noqa: BLE001 -- a timeout included: nothing is claimed
            return
        if found is None or found == self._exposure_said:
            return
        previous, self._exposure_said = self._exposure_said, found
        for way_in in found:
            logger.warning("[v68.0] BetterDisplay %s. JARVIS uses only its command line: turn this off, or set "
                           "a token, in BetterDisplay > Settings > Application > Integration", way_in)
        if not found and previous:
            logger.info("[v68.0] BetterDisplay no longer accepts anything from outside without a token")

    def _follow_app(self) -> None:
        """Forget readiness when BetterDisplay quits (the desktop watch), so
        the next call launches and waits for it again rather than hanging."""
        if self._unwatch_app is not None:
            return
        try:
            from backend.core import desktop_watch as dw

            watch = dw.get_desktop_watch()
            if not watch.start():
                return

            def on_event(event: Any) -> None:
                if event.kind == dw.APP_TERMINATED and event.detail.get("bundle") == betterdisplay_bundle_id():
                    self._cli_ready = False
                    logger.info("[v68.0] BetterDisplay quit: it will be launched again when next needed")
            self._unwatch_app = watch.subscribe(on_event)
        except Exception:  # noqa: BLE001 -- a failed CLI call re-checks anyway
            logger.debug("[v68.0] BetterDisplay not followed", exc_info=True)

    async def _run_cli_async(self, *args: str) -> Tuple[int, str]:
        """Run one BetterDisplay CLI command. Returns (rc, output). NEVER raises.

        The ONE seam the reconciler reaches the CLI through. Combines stdout and
        stderr because BetterDisplay reports refusal as prose on stdout with a
        zero exit code — a caller reading only the return code would treat
        "Failed. Request timed out." as success.
        """
        try:
            cli_path = await self._discover_cli_path_async()
            if not cli_path:
                return (1, "BetterDisplay CLI not found")
            proc = await self._exec(
                cli_path, *args,
                timeout=15.0,
            )
            stdout, stderr = proc.stdout, proc.stderr
            return (proc.returncode or 0,
                    (stdout.decode(errors="replace")
                     + stderr.decode(errors="replace")))
        except asyncio.TimeoutError:
            return (1, "CLI call timed out")
        except Exception as exc:  # noqa: BLE001
            return (1, f"{type(exc).__name__}: {exc}")

    async def reconcile_ghost_displays_async(self) -> Dict[str, Any]:
        """Converge the machine to exactly one Ghost Display. NEVER raises.

        The sweep that undoes accumulation. Measured before this existed: NINE
        virtual screens all named "JARVIS GHOST" (tagIDs 153-201), because the
        existence check ran ``system_profiler``, which cannot see BetterDisplay
        virtual screens at all — so every call read "absent" and created one
        more. Historical high-water mark in the design doc: ~150.

        Intended to run at boot, next to `WorktreeManager.reap_orphans()`, for
        the same reason: the leftovers of a crashed or shed session are not
        going to remove themselves.
        """
        rec = self._get_reconciler()
        if rec is None:
            return {"acted": False, "refused": "reconciler unavailable"}
        try:
            # A repair: BetterDisplay is started for it (its reads alone would
            # not start it), so the count is MEASURED rather than UNKNOWN.
            await self._ensure_cli_ready(launch=True)
        except BetterDisplayNotReady as exc:
            return {"acted": False, "refused": str(exc)}
        report = await rec.reconcile()
        if report.get("create_needed"):
            # The reconciler measures and subtracts; it deliberately does not
            # create, because aspect ratio, resolution and the yabai
            # registration wait are this class's policy, not its arithmetic.
            logger.info("[v284.0] reconcile: %d ghost display(s) short — "
                        "creating", report.get("create_count", 1))
            ok, err = await self.ensure_ghost_display_exists_async(
                wait_for_registration=False)
            report["created"] = bool(ok)
            if not ok:
                report["create_error"] = err
        elif report.get("reconnected"):
            # A display re-attached comes back in whatever mode macOS stored
            # for the set it forms -- not necessarily the one configured. Every
            # path that brings the ghost display up puts it in its mode here,
            # not only the paths whose callers remember to.
            report["mode_applied"] = await self.apply_display_mode_async()
        return report

    def _effective_registration_wait_seconds(self, requested_wait_seconds: float) -> float:
        """Compute dynamic wait budget from current request + observed registration latency."""
        requested = max(2.0, float(requested_wait_seconds))
        if self._registration_latency_ema is None:
            return min(requested, self._registration_wait_cap_seconds)

        adaptive_target = self._registration_latency_ema * 2.0
        return min(
            max(requested, adaptive_target),
            self._registration_wait_cap_seconds,
        )

    def _update_registration_latency_ema(self, latency_seconds: float) -> None:
        """Update EWMA of registration latency for dynamic timeout adaptation."""
        latency = max(0.0, float(latency_seconds))
        if self._registration_latency_ema is None:
            self._registration_latency_ema = latency
            return

        alpha = min(max(self._registration_latency_alpha, 0.05), 0.95)
        self._registration_latency_ema = (
            alpha * latency + (1.0 - alpha) * self._registration_latency_ema
        )

    def _analyze_yabai_spaces_for_registration(
        self,
        spaces: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """Analyze yabai spaces for ghost-display registration progress."""
        display_ids: List[int] = []
        ghost_candidates: List[Dict[str, int]] = []

        for space in spaces:
            try:
                display_id = int(space.get("display", 1) or 1)
            except (TypeError, ValueError):
                display_id = 1
            display_ids.append(display_id)

            if (not space.get("is_current")) and bool(space.get("is_visible")):
                ghost_candidates.append(
                    {
                        "space_id": int(space.get("space_id", 0) or 0),
                        "display": display_id,
                        "window_count": int(space.get("window_count", 0) or 0),
                    }
                )

        ghost_space: Optional[int] = None
        if ghost_candidates:
            ghost_candidates.sort(key=lambda item: (-item["display"], item["window_count"]))
            candidate_space = ghost_candidates[0]["space_id"]
            ghost_space = candidate_space if candidate_space > 0 else None

        unique_displays = sorted(set(display_ids))
        display_count = len(unique_displays)
        recognized_without_space = ghost_space is None and display_count >= 2

        return {
            "ghost_space": ghost_space,
            "display_ids": unique_displays,
            "display_count": display_count,
            "recognized_without_space": recognized_without_space,
        }

    # =========================================================================
    # PRIMARY API: Ensure Ghost Display Exists
    # =========================================================================

    async def ensure_ghost_display_exists_async(
        self,
        wait_for_registration: bool = True,
        max_wait_seconds: float = 15.0
    ) -> Tuple[bool, Optional[str]]:
        """
        v68.0: Ensure a virtual Ghost Display exists for JARVIS operations.

        This is the primary entry point. It will:
        1. Verify BetterDisplay CLI is available
        2. Check if BetterDisplay.app is running
        3. Check if JARVIS_GHOST display already exists
        4. Create display if needed
        5. Attach it the one way (``_attach_async``): held by an armed
           process first, then listed by macOS as active, in its mode, and
           clear of the user's screens
        6. Wait for kernel registration

        Success means ALL of that is so. A display that is defined and not
        attached is attached here (2026-11-21: this answered True with the
        display detached, and the health monitor's recovery "succeeded" on
        nothing); one that cannot be made ready is detached again and the
        error says which step.

        Args:
            wait_for_registration: Wait for yabai to recognize the display
            max_wait_seconds: Maximum time to wait for registration

        Returns:
            Tuple of (success: bool, error_message: Optional[str])
        """
        # Single-flight guard: avoid concurrent create/probe races from
        # startup, health recovery, and command-triggered call sites.
        inflight = self._ensure_inflight
        if inflight and not inflight.done():
            return await asyncio.shield(inflight)

        loop = asyncio.get_running_loop()
        task = loop.create_task(
            self._ensure_ghost_display_exists_impl(
                wait_for_registration=wait_for_registration,
                max_wait_seconds=max_wait_seconds,
            ),
            name="phantom-ensure-ghost-display",
        )
        self._ensure_inflight = task
        try:
            ensured = await asyncio.shield(task)
        finally:
            if self._ensure_inflight is task and task.done():
                self._ensure_inflight = None
        return ensured

    async def _ensure_ghost_display_exists_impl(
        self,
        wait_for_registration: bool = True,
        max_wait_seconds: float = 15.0
    ) -> Tuple[bool, Optional[str]]:
        """Internal implementation for ensure_ghost_display_exists_async."""
        logger.info("[v68.0] 🔧 Ensuring Ghost Display exists...")

        # =================================================================
        # STEP 0: Does one already exist?
        #
        # v284.0: This step used to run ``system_profiler SPDisplaysDataType``
        # and search for the display name. Measured with NINE ghost displays
        # defined on the machine, that command reported exactly one display —
        # "Color LCD". system_profiler cannot see BetterDisplay virtual screens
        # while they are unattached, which is their normal resting state after
        # `DisplayPressureController` sheds them under memory pressure.
        #
        # So the check answered "absent" every time and STEP 4 created another
        # one. Every boot, every health recovery, every command. The reconciler
        # asks the only source that can actually enumerate definitions, and
        # answers PRESENT / ABSENT / UNKNOWN rather than a boolean that has
        # nowhere to put "I could not tell".
        # =================================================================
        existing_display = await self._probe_existing_ghost()
        if existing_display:
            logger.info(
                f"[v68.0] Ghost Display '{self.ghost_display_name}' already "
                f"exists — not creating another"
            )
            return await self._settle_existing(existing_display, wait_for_registration, max_wait_seconds)

        # =================================================================
        # STEP 1: BetterDisplay installed, running and ANSWERING its CLI
        # (_ensure_cli_ready: launched by bundle id when it is not, then
        # waited for on evidence -- not a fixed sleep).
        # =================================================================
        try:
            await self._ensure_cli_ready()
        except BetterDisplayNotReady as exc:
            logger.info("[v68.0] Ghost Display unavailable: %s", exc)
            return False, str(exc)
        cli_path = self._cached_cli_path

        # =================================================================
        # STEP 3: Re-check now that the app is up and the CLI answers.
        #
        # STEP 0 may have run while BetterDisplay was still launching, which
        # yields UNKNOWN rather than ABSENT. This is the re-ask, and it is the
        # one whose answer authorises creation.
        # =================================================================
        existing_display = await self._probe_existing_ghost()

        if existing_display:
            logger.info(
                f"[v68.0] Ghost Display '{self.ghost_display_name}' already "
                f"exists (ID: {existing_display.display_id})"
            )
            return await self._settle_existing(existing_display, wait_for_registration, max_wait_seconds)

        # =================================================================
        # STEP 3b: THE CREATE GUARD.
        #
        # An unmeasured count must never authorise a create. Every one of the
        # nine accumulated ghosts came from this exact branch answering "go
        # ahead" when the truth was "nobody could tell" — the CLI timed out, or
        # BetterDisplay's integration was off, or the app had not finished
        # launching. Failing here is a display that is missing for one cycle;
        # not failing here is a display that is duplicated forever.
        # =================================================================
        if not await self._creation_is_authorised():
            return False, (
                "Refusing to create a Ghost Display: the existing count could "
                "not be measured (BetterDisplay CLI unavailable, integration "
                "disabled, or the request timed out). Creating blind is what "
                "accumulated nine duplicates."
            )

        # =================================================================
        # STEP 4: Create New Virtual Display
        # =================================================================
        create_result = await self._create_virtual_display_async(cli_path)

        if not create_result[0]:
            return False, create_result[1]

        self._stats["displays_created"] += 1

        # BetterDisplay ``create`` only DEFINES the virtual screen: it is
        # attached, and made ready, the one way.
        attached = await self._attach_async(cli_path)
        if not attached.ok:
            return False, attached.why

        # =================================================================
        # STEP 5: Wait for Kernel Registration
        # =================================================================
        if wait_for_registration:
            self._stats["registration_waits"] += 1
            effective_wait_seconds = self._effective_registration_wait_seconds(
                max_wait_seconds
            )
            space_id = await self._wait_for_display_registration_async(
                effective_wait_seconds
            )

            if space_id is None:
                registration_state = self._last_registration_state or {}
                if registration_state.get("recognized_without_space"):
                    logger.info(
                        "[v68.0] Display recognized by yabai (display_count=%s), "
                        "ghost space still stabilizing; continuing.",
                        registration_state.get("display_count", "unknown"),
                    )
                else:
                    logger.warning(
                        "[v68.0] Display created but yabai hasn't recognized it "
                        "yet. It may appear shortly."
                    )

            if self._ghost_display_info:
                self._ghost_display_info.space_id = space_id

        logger.info(f"[v68.0] Ghost Display '{self.ghost_display_name}' is ready")
        return True, None

    # =========================================================================
    # CLI DISCOVERY
    # =========================================================================

    async def _discover_cli_path_async(self) -> Optional[str]:
        """
        v68.0: Discover BetterDisplay CLI using multiple strategies.

        Priority:
        1. Cached path (if still valid)
        2. 'which' command discovery
        3. Known path scanning
        4. Spotlight search (mdfind)
        """
        # Check cache first
        # Installed, not answering: whether the CLI ANSWERS is
        # _ensure_cli_ready's question (it needs the app). Asked here, a CLI
        # that was installed read as "not found" whenever the app was down.
        if self._cached_cli_path and os.access(self._cached_cli_path, os.X_OK):
            return self._cached_cli_path
        self._cached_cli_path = None
        self._stats["cli_discoveries"] += 1
        from backend.core.host_tools import find_tool
        found = find_tool("betterdisplaycli", override="JARVIS_BETTERDISPLAY_CLI")
        if found:
            self._cached_cli_path = found
            return found

        # =================================================================
        # Strategy 2: Scan known paths
        # =================================================================
        for path in self._cli_search_paths:
            if os.access(path, os.X_OK):
                self._cached_cli_path = path
                logger.info(f"[v68.0] Found CLI at known path: {path}")
                return path

        # =================================================================
        # Strategy 3: Spotlight search via mdfind
        # =================================================================
        try:
            proc = await self._exec(
                "mdfind", "kMDItemFSName == 'betterdisplaycli'",
                timeout=5.0,
            )
            stdout, _ = proc.stdout, proc.stderr

            if proc.returncode == 0:
                paths = stdout.decode().strip().split('\n')
                for path in paths:
                    if path and os.access(path, os.X_OK):
                        self._cached_cli_path = path
                        logger.info(f"[v68.0] Found CLI via Spotlight: {path}")
                        return path

        except Exception as e:
            logger.debug(f"[v68.0] Spotlight discovery failed: {e}")

        # v251.1: Downgraded from WARNING → INFO. BetterDisplay is optional.
        logger.info("[v68.0] BetterDisplay CLI not found (optional)")
        return None

    # =========================================================================
    # APP STATE MANAGEMENT
    # =========================================================================

    async def _check_app_running_async(self) -> bool:
        """Is BetterDisplay running? The desktop watch's running apps (macOS's
        notifications: no process started to ask) when it is live, else
        ``pgrep``."""
        try:
            from backend.core.desktop_watch import get_desktop_watch

            watch = get_desktop_watch()
            if watch.live and watch.state is not None:
                return any(a.get("bundle") == betterdisplay_bundle_id() for a in watch.state.running)
        except Exception:  # noqa: BLE001 -- asked the other way
            pass
        try:
            proc = await self._exec(
                "pgrep", "-x", "BetterDisplay",
                timeout=2.0,
            )
            stdout, _ = proc.stdout, proc.stderr

            return proc.returncode == 0 and bool(stdout.decode().strip())

        except Exception:
            return False

    async def _launch_betterdisplay_app_async(self) -> bool:
        """Launch BetterDisplay by its bundle id -- LaunchServices knows where
        it is installed. ``-g``: in the background, never taking the user's
        focus."""
        try:
            proc = await self._exec("open", "-g", "-b", betterdisplay_bundle_id(), timeout=10.0)
            if proc.returncode == 0:
                logger.info("[v68.0] Launched BetterDisplay (%s)", betterdisplay_bundle_id())
                return True
            logger.info("[v68.0] BetterDisplay could not be launched: %s",
                        (proc.stderr or b"").decode(errors="replace").strip()[:200])
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[v68.0] Failed to launch BetterDisplay: {e}")
        return False

    # =========================================================================
    # DISPLAY MANAGEMENT
    # =========================================================================

    async def _settle_existing(self, display: VirtualDisplayInfo, wait_for_registration: bool,
                               max_wait_seconds: float) -> Tuple[bool, Optional[str]]:
        """A ghost display that already exists, made ready: recorded, attached
        the one way (``_attach_async`` -- held, live, in the configured mode,
        clear of the user's screens), and seen by yabai (when asked to wait)
        -- every boot, not only the one that created it. A display that
        already existed kept BetterDisplay's own default (2560x1440 HiDPI,
        measured 2026-11-16) because only the create branches applied the
        mode; one that existed DETACHED was reported ready as it was."""
        self._ghost_display_info = display
        attached = await self._attach_async(await self._discover_cli_path_async())
        if not attached.ok:
            return False, attached.why
        if wait_for_registration:
            space_id = await self._verify_yabai_recognition_async(max_wait_seconds)
            if space_id and self._ghost_display_info:
                self._ghost_display_info.space_id = space_id
        return True, None

    async def _probe_existing_ghost(self) -> Optional[VirtualDisplayInfo]:
        """The authoritative "does one already exist" answer. NEVER raises.

        Returns the display when one is DEFINED — attached or not. That
        distinction is the whole fix: `DisplayPressureController` disconnects
        the ghost under memory pressure and shutdown is meant to as well, so a
        probe that only recognises ATTACHED displays reports "absent" for a
        display the system itself just detached, and the caller creates a
        replacement. Nine times, on this machine.

        Reconnection is left to `reconcile_ghost_displays_async`; this method
        only answers the question, so a probe can never have side effects.
        """
        try:
            rec = self._get_reconciler()
            if rec is None:
                return None
            inv = await rec.probe()
            self._last_inventory = inv
            if inv.presence != "present" or not inv.displays:
                return None
            survivor = inv.survivor()
            if survivor is None:
                return None
            if inv.surplus > 0:
                # Surfaced, not silently tolerated. Convergence is the sweep's
                # job; announcing it here is what makes the leak visible on the
                # very path that used to cause it.
                logger.warning(
                    "[v284.0] %d surplus Ghost Display(s) present (%d defined, "
                    "target %d). Run reconcile_ghost_displays_async() to "
                    "converge.", inv.surplus, inv.defined, inv.defined - inv.surplus)
            return VirtualDisplayInfo(
                display_id=int(survivor.display_id) if survivor.display_id.isdigit() else None,
                name=survivor.name or self.ghost_display_name,
                resolution=self.preferred_resolution,
                is_active=bool(survivor.connected),
                is_jarvis_ghost=True,
                created_at=datetime.now(),
                screen=survivor,
            )
        except Exception:  # noqa: BLE001
            logger.debug("[v284.0] ghost probe degraded", exc_info=True)
            return None

    async def _ghost_selector(self, *, display: bool = False) -> str:
        """The CLI parameter naming THE ghost display (``-tagID=N``), from the
        reconciler's measurement -- re-measured when the record has none (a
        display just created, or a tag that stopped answering). *display*:
        the display it is attached as (resolution, HiDPI), not the virtual
        screen (connecting). Empty when it cannot be measured: the caller then
        acts on nothing. NEVER raises."""
        info = self._ghost_display_info
        screen = getattr(info, "screen", None)
        if screen is None:
            found = await self._probe_existing_ghost()
            screen = getattr(found, "screen", None)
            if screen is None:
                return ""
            if info is None:
                self._ghost_display_info = found
            else:
                info.screen = screen
        try:
            return screen.selector(display=display)
        except Exception:  # noqa: BLE001
            return ""

    def _forget_ghost_selector(self) -> None:
        """The ghost's tags may have changed: a command naming it failed (the
        screen recreated, BetterDisplay's state reset), or it was just
        connected or disconnected (the display tag comes and goes with
        attachment). The next command re-measures."""
        if self._ghost_display_info is not None:
            self._ghost_display_info.screen = None

    async def _creation_is_authorised(self) -> bool:
        """Whether it is SAFE to create one. NEVER raises.

        True only on a measured, certain zero. UNKNOWN returns False — that is
        the inversion the accumulation class dies on. Mirrors the capability
        registry's rule that silence means gated rather than safe, applied
        where being wrong costs a virtual display per boot rather than a prompt.
        """
        try:
            rec = self._get_reconciler()
            if rec is None:
                # No reconciler at all is a different fact from an unmeasurable
                # one: the legacy path is all that is left, and refusing here
                # would make the ghost display unobtainable rather than merely
                # un-duplicated.
                return True
            inv = await rec.probe()
            self._last_inventory = inv
            if inv.presence == "absent":
                return True
            if inv.presence == "present":
                logger.info("[v284.0] not creating — %d Ghost Display(s) "
                            "already defined", inv.defined)
                return False
            logger.error(
                "[v284.0] REFUSING to create a Ghost Display: the count could "
                "not be measured (%s). Creating on an unmeasured count is what "
                "accumulated nine duplicates.", inv.detail or "no detail")
            return False
        except Exception:  # noqa: BLE001
            # Fail CLOSED. An exception here is exactly the "could not tell"
            # case, and the safe answer to that is not to create.
            logger.debug("[v284.0] creation authorisation degraded",
                         exc_info=True)
            return False

    async def _create_virtual_display_async(
        self,
        cli_path: str
    ) -> Tuple[bool, Optional[str]]:
        """
        v68.0/v251.2: Create a new virtual display using BetterDisplay CLI.

        Uses the correct BetterDisplay CLI syntax:
        ``create -type=VirtualScreen -virtualScreenName=NAME -aspectWidth=W -aspectHeight=H``

        Requires CLI integration to be enabled in BetterDisplay settings.
        """
        logger.info(
            f"[v68.0] Creating virtual display: {self.ghost_display_name} "
            f"({self.preferred_resolution})"
        )

        try:
            # Parse aspect ratio
            aspect_parts = self.preferred_aspect.split(':')
            aspect_w = aspect_parts[0] if len(aspect_parts) == 2 else "16"
            aspect_h = aspect_parts[1] if len(aspect_parts) == 2 else "9"

            display_name = self.ghost_display_name.replace("_", " ")

            # v251.2: Correct BetterDisplay CLI syntax (per help docs).
            # ``create`` requires ``-type=VirtualScreen``.
            cmd = [
                cli_path, "create",
                "-type=VirtualScreen",
                f"-virtualScreenName={display_name}",
                f"-aspectWidth={aspect_w}",
                f"-aspectHeight={aspect_h}",
            ]

            try:
                proc = await self._exec(
                    *cmd,
                    timeout=10.0,
                )
                stdout, stderr = proc.stdout, proc.stderr

                combined = (stdout.decode() + stderr.decode()).strip()

                if proc.returncode == 0 and "failed" not in combined.lower():
                    self._ghost_display_info = VirtualDisplayInfo(
                        name=self.ghost_display_name,
                        resolution=self.preferred_resolution,
                        is_active=False,
                        is_jarvis_ghost=True,
                        created_at=datetime.now()
                    )
                    logger.info("[v68.0] Virtual display created successfully")
                    # BetterDisplay `create` only defines the virtual screen in
                    # config -- it does NOT connect it to the GPU framebuffer.
                    # The caller attaches it (``_attach_async``).
                    return True, None

                # "already exists" is success
                if "already exists" in combined.lower():
                    self._ghost_display_info = VirtualDisplayInfo(
                        name=self.ghost_display_name,
                        resolution=self.preferred_resolution,
                        is_active=False,
                        is_jarvis_ghost=True,
                    )
                    return True, None

                # "Failed." typically means CLI integration is disabled
                if combined.lower().strip() == "failed.":
                    return False, (
                        "BetterDisplay CLI integration is disabled. "
                        "Enable it in BetterDisplay > Settings > Integration."
                    )

                return False, f"CLI create failed: {combined}"

            except asyncio.TimeoutError:
                return False, "Display creation timed out"

        except Exception as e:
            error_msg = f"Display creation error: {e}"
            logger.error(f"[v68.0] {error_msg}")
            return False, error_msg

    async def _set_connected_async(self, cli: Optional[str], on: bool) -> bool:
        """The one COMMAND that connects or disconnects the ghost display:
        ``set -tagID=<its virtual screen> -connected=on|off``. True when
        BetterDisplay said it did it -- which is not yet macOS listing the
        display, or dropping it: ``_attach_async`` (the only caller that
        connects) and ``_await_gone`` wait for that. A display that cannot be
        named is not acted on. NEVER raises."""
        state = "on" if on else "off"
        if not cli:
            logger.debug("[phantom] ghost display connected=%s: no CLI path available", state)
            return False
        selector = await self._ghost_selector()
        if not selector:
            logger.warning("[phantom] ghost display not %s: it could not be named "
                           "(BetterDisplay did not list it)", "connected" if on else "disconnected")
            return False
        try:
            proc = await self._exec(cli, "set", selector, f"-connected={state}", timeout=10.0)
            said = (proc.stdout.decode() + proc.stderr.decode()).strip()
        except Exception as exc:  # noqa: BLE001 -- a timeout included: said, never raised
            logger.warning("[phantom] ghost display connected=%s: %s", state, exc)
            self._forget_ghost_selector()
            return False
        # Its display tag comes and goes with attachment: re-measured next time.
        self._forget_ghost_selector()
        if proc.returncode != 0 or "failed" in said.lower():
            logger.warning("[phantom] ghost display connected=%s refused: %s", state,
                           said or f"rc={proc.returncode}")
            return False
        return True

    async def apply_display_mode_async(self, cli_path: Optional[str] = None) -> bool:
        """Put the ghost display in the mode configured -- JARVIS_GHOST_RESOLUTION
        (points), JARVIS_GHOST_HIDPI -- confirmed from what macOS reports.

        ``create`` was only ever given an aspect ratio: the resolution was
        recorded as if applied and BetterDisplay chose its own default
        (2560x1440 HiDPI -- a 5120x2880 framebuffer, 2026-11-15). NEVER raises."""
        return await self._set_mode_async(self.preferred_resolution, cli_path or self._cached_cli_path)

    async def _set_mode_async(self, want: str, cli: Optional[str]) -> bool:
        """The ONE way the ghost display's mode is changed: *want* (points) at
        the configured HiDPI, then CONFIRMED from macOS's reading
        (ghost_geometry: the watcher's NSScreen frame and backing scale) --
        never from the commands having run. The record and the stats change
        only on confirmation. True when macOS reports the mode. NEVER raises."""
        if not cli:
            logger.debug("[phantom] ghost display mode %s: no CLI path available", want)
            return False
        hidpi = "on" if self.preferred_hidpi else "off"
        if await self._mode_is(want):
            logger.debug("[phantom] ghost display already at %s (HiDPI %s)", want, hidpi)
            return True
        try:
            # Which modes the virtual screen offers (HiDPI ones or not) -- a
            # property of the VIRTUAL SCREEN -- then the mode, a property of
            # the DISPLAY it is attached as. Each names its own object.
            for display, args in ((False, (f"-virtualScreenHiDPI={hidpi}",)),
                                  (True, (f"-resolution={want}", f"-hiDPI={hidpi}"))):
                selector = await self._ghost_selector(display=display)
                if not selector:
                    logger.warning("[phantom] ghost display mode %s not set: the ghost display "
                                   "could not be named (BetterDisplay did not list it)", want)
                    return False
                proc = await self._exec(cli, "set", selector, *args, timeout=10.0)
                said = (proc.stdout.decode() + proc.stderr.decode()).strip()
                if proc.returncode != 0 or "failed" in said.lower():
                    logger.warning("[phantom] ghost display mode %s not set (%s %s): %s", want, selector,
                                   " ".join(args), said or f"rc={proc.returncode}")
                    self._forget_ghost_selector()
                    return False
        except Exception as exc:  # noqa: BLE001 -- a timeout included: said, never raised
            logger.warning("[phantom] ghost display mode %s not set: %s", want, exc)
            self._forget_ghost_selector()
            return False
        from backend.core import adaptive_poll
        confirmed = bool(await adaptive_poll.until(
            lambda: self._mode_is(want), budget_s=float(os.getenv("JARVIS_GHOST_MODE_CONFIRM_S", "15")),
            first_pause_s=0.1, max_pause_s=1.0))
        if confirmed:
            if self._ghost_display_info is not None:
                self._ghost_display_info.resolution = want
            self._stats["resolution_changes"] += 1
        logger.info("[phantom] ghost display %s %s (HiDPI %s)", "now" if confirmed else "NOT confirmed at", want, hidpi)
        return confirmed

    async def _mode_is(self, want: str) -> Optional[bool]:
        """Does macOS report the ghost display at *want* points, at the
        configured HiDPI (backing scale 1 when off, above 1 when on)? A fresh
        reading: the truth is rebuilt for it."""
        from backend.core import ghost_geometry
        from backend.core.desktop_truth import get_desktop_truth
        get_desktop_truth().invalidate()
        geo = await ghost_geometry.current()
        if geo is None or geo.scale is None:
            return None
        size_ok = f"{geo.size[0]}x{geo.size[1]}" == want
        scale_ok = geo.scale > 1.0 if self.preferred_hidpi else geo.scale == 1.0
        return True if size_ok and scale_ok else None

    # -----------------------------------------------------------------
    # Runtime display control methods (used by DisplayPressureController)
    # -----------------------------------------------------------------

    async def set_resolution_async(self, resolution: str) -> bool:
        """
        Change the ghost display resolution at runtime (the display pressure
        controller), at the configured HiDPI, through the one mode setter:
        True only when macOS reports *resolution*; already there by that
        reading -> True with nothing sent. False when no CLI path is
        available, a command fails, or the mode is never confirmed.
        """
        return await self._set_mode_async(resolution, self._cached_cli_path)

    async def disconnect_async(self) -> bool:
        """
        Disconnect (deactivate) the ghost display from the GPU framebuffer.

        Idempotent: returns True immediately when the display is already
        inactive. Returns False when no CLI path is available or the
        subprocess fails.
        """
        if not self._cached_cli_path:
            logger.debug("[phantom] disconnect_async: no CLI path available")
            return False

        if (
            self._ghost_display_info is not None
            and not self._ghost_display_info.is_active
        ):
            logger.debug("[phantom] disconnect_async: already disconnected, skipping")
            return True

        if not await self._set_connected_async(self._cached_cli_path, False):
            return False
        if await self._await_gone(attach_ready_s()) is False:
            logger.warning("[phantom] the ghost display was told to disconnect and macOS still lists it "
                           "after %gs", attach_ready_s())
            return False
        if self._ghost_display_info is not None:
            self._ghost_display_info.is_active = False
        self._stats["disconnects"] += 1
        logger.info("[phantom] Ghost display disconnected")
        return True

    async def reconnect_async(self, resolution: str = "") -> bool:
        """
        Reconnect (reactivate) the ghost display on the GPU framebuffer.

        Attached the one way (``_attach_async``: held, live, clear of the
        user's screens) -- in *resolution* when given, else the mode
        configured. Returns False when no CLI path is available, it could
        not be attached, or macOS never reported the *resolution* asked for.
        """
        if not self._cached_cli_path:
            logger.debug("[phantom] reconnect_async: no CLI path available")
            return False

        attached = await self._attach_async(self._cached_cli_path, resolution=resolution)
        if not attached.ok:
            logger.warning("[phantom] %s", attached.why)
            return False
        self._stats["reconnects"] += 1
        logger.info("[phantom] Ghost display reconnected")
        return attached.mode_ok if resolution else True

    async def get_current_mode_async(self) -> Dict[str, Any]:
        """
        Query the live resolution and connected state of the ghost display.

        Returns a dict with ``resolution`` (str), ``connected`` (bool),
        and ``raw_output`` (str). On any error the defaults are
        ``"unknown"`` / ``False``.
        """
        defaults: Dict[str, Any] = {
            "resolution": "unknown",
            "connected": False,
            "resolutions": [],
            "raw_output": "",
        }

        if not self._cached_cli_path:
            logger.debug("[phantom] get_current_mode_async: no CLI path available")
            return defaults

        try:
            selector = await self._ghost_selector(display=True)
            if not selector:
                logger.info("[phantom] ghost display mode unknown: it could not be named")
                return defaults
            proc = await self._exec(
                self._cached_cli_path, "get", selector,
                "-connected",
                "-resolution",
                timeout=10.0,
            )
            stdout, stderr = proc.stdout, proc.stderr
            raw = stdout.decode().strip()
            return {**parse_mode(raw), "raw_output": raw}

        except BetterDisplayNotReady as exc:
            logger.info("[phantom] ghost display mode unknown: %s", exc)
            return defaults
        except asyncio.TimeoutError:
            logger.error("[phantom] get_current_mode_async timed out (10s)")
            return defaults
        except Exception as e:
            logger.error("[phantom] get_current_mode_async error: %s", e)
            return defaults

    async def _wait_for_display_registration_async(
        self,
        max_wait_seconds: float = 15.0
    ) -> Optional[int]:
        """
        v68.0: Wait for newly-created display to be recognized by yabai.

        Uses polling loop with exponential backoff.
        """
        try:
            from backend.vision.yabai_space_detector import get_yabai_detector
        except ImportError:
            logger.debug("[v68.0] Yabai detector not available")
            return None

        yabai = get_yabai_detector()
        # Only a yabai that answers can see the display. One that is not
        # (not loaded, stopped) was polled for the whole wait -- 18 s, which
        # held the ghost display's start past its 30 s budget (2026-11-25
        # 13:17). Its state is said once, by yabai_service's watch.
        from backend.core import yabai_service

        if not (await yabai_service.status()).available:
            logger.info("[v68.0] yabai is not answering: the ghost display is not waited on for its Space")
            return None
        start_time = time.time()
        poll_interval = 0.5  # Start with 500ms
        self._last_registration_state = {
            "recognized_without_space": False,
            "display_count": 0,
            "ghost_space": None,
            "elapsed_seconds": 0.0,
        }
        recognized_without_space_at: Optional[float] = None
        last_analysis: Dict[str, Any] = {
            "recognized_without_space": False,
            "display_count": 0,
            "ghost_space": None,
        }

        while (time.time() - start_time) < max_wait_seconds:
            spaces = yabai.enumerate_all_spaces(include_display_info=True)
            analysis = self._analyze_yabai_spaces_for_registration(spaces)
            last_analysis = analysis
            ghost_space = analysis.get("ghost_space")

            if ghost_space is not None:
                elapsed = time.time() - start_time
                self._update_registration_latency_ema(elapsed)
                self._last_registration_state = {
                    **analysis,
                    "elapsed_seconds": elapsed,
                }
                logger.info(
                    f"[v68.0] ✅ Display registered with yabai (Space {ghost_space}) "
                    f"after {elapsed:.1f}s"
                )
                return ghost_space

            if analysis.get("recognized_without_space"):
                now = time.time()
                if recognized_without_space_at is None:
                    recognized_without_space_at = now
                    logger.info(
                        "[v68.0] Yabai now sees %s displays; waiting for ghost "
                        "space stabilization.",
                        analysis.get("display_count", "unknown"),
                    )
                elif (now - recognized_without_space_at) >= self._registration_stabilization_seconds:
                    elapsed = now - start_time
                    self._update_registration_latency_ema(elapsed)
                    self._last_registration_state = {
                        **analysis,
                        "elapsed_seconds": elapsed,
                    }
                    logger.info(
                        "[v68.0] Yabai display registration confirmed after %.1fs "
                        "(ghost space pending).",
                        elapsed,
                    )
                    return None

            if not (await yabai_service.status()).available:
                logger.info("[v68.0] yabai stopped answering: no longer waited on for the ghost display's Space")
                return None
            await asyncio.sleep(poll_interval)
            poll_interval = min(poll_interval * 1.5, 2.0)  # Exponential backoff

        self._last_registration_state = {
            **last_analysis,
            "elapsed_seconds": max_wait_seconds,
        }
        if last_analysis.get("recognized_without_space"):
            logger.info(
                "[v68.0] Yabai recognized display topology but ghost space "
                "was not stable within %.1fs.",
                max_wait_seconds,
            )
            return None

        logger.warning(
            f"[v68.0] ⚠️ Display not recognized by yabai after {max_wait_seconds}s"
        )
        return None

    async def _verify_yabai_recognition_async(
        self,
        max_wait_seconds: float = 5.0
    ) -> Optional[int]:
        """Verify yabai can see the Ghost Display."""
        return await self._wait_for_display_registration_async(max_wait_seconds)

    # =========================================================================
    # PERMISSION CHECKING
    # =========================================================================

    async def check_permissions_async(self, *, cli_path: Optional[str] = None,
                                      app_running: Optional[bool] = None) -> Dict[str, Any]:
        """
        v68.0: Check all required permissions for Phantom Hardware operations.

        Returns dict with permission status for:
        - betterdisplay_cli: CLI is available and working
        - betterdisplay_app: App is running
        - driverkit_approved: DriverKit extension approved by user
        - display_control: Can create/modify displays

        *cli_path* / *app_running*: already known (``get_status_async`` has
        just asked) -- not asked again.
        """
        permissions = {
            "betterdisplay_cli": False,
            "betterdisplay_app": False,
            "driverkit_approved": None,  # Unknown until checked
            "display_control": False,
            "all_ok": False
        }

        # Check CLI
        if cli_path is None:
            cli_path = await self._discover_cli_path_async()
        permissions["betterdisplay_cli"] = cli_path is not None

        # Check app
        if app_running is None:
            app_running = await self._check_app_running_async()
        permissions["betterdisplay_app"] = bool(app_running)

        permissions["driverkit_approved"] = await self._driverkit_approved_async()

        # Overall status
        permissions["display_control"] = (
            permissions["betterdisplay_cli"] and
            permissions["betterdisplay_app"]
        )
        permissions["all_ok"] = permissions["display_control"]

        return permissions

    async def _driverkit_approved_async(self) -> Optional[bool]:
        """Is BetterDisplay's system extension approved? True / False, None
        when it is not installed or cannot be read. ``systemextensionsctl``
        was spawned on every status read -- every health cycle -- for an
        answer that changes only when the user approves it: an approval is
        kept, anything else is asked again once
        ``JARVIS_GHOST_DRIVERKIT_RECHECK_S`` has passed. NEVER raises."""
        now = time.monotonic()
        if self._driverkit is not None:
            answer, asked = self._driverkit
            if answer is True or now - asked < driverkit_recheck_s():
                return answer
        answer: Optional[bool] = None
        try:
            proc = await self._exec("systemextensionsctl", "list", timeout=3.0)
            output = proc.stdout.decode().lower()
            if "betterdisplay" in output:
                answer = "activated" in output or "enabled" in output
        except Exception:  # noqa: BLE001 -- unread is unknown
            answer = None
        self._driverkit = (answer, now)
        return answer

    # =========================================================================
    # STATUS & UTILITIES
    # =========================================================================

    async def get_status_async(self) -> PhantomHardwareStatus:
        """Get comprehensive status of the Phantom Hardware system."""
        self._stats["total_queries"] += 1

        status = PhantomHardwareStatus(last_check=datetime.now())

        # CLI status
        cli_path = await self._discover_cli_path_async()
        status.cli_available = cli_path is not None
        status.cli_path = cli_path
        status.cli_version = self._cli_version

        # App status
        status.app_running = await self._check_app_running_async()

        # Display status: the reconciler's probe -- the one authority on what
        # is defined and attached (``_probe_existing_ghost``, what boot asks).
        # The health loop asks this every few seconds; it ran BetterDisplay's
        # name search (which does not match JARVIS_GHOST) and then
        # ``system_profiler`` -- a slow, CPU-heavy subprocess -- twice a cycle.
        existing = await self._probe_existing_ghost()
        if existing is not None:
            status.ghost_display_active = bool(existing.is_active)
            status.ghost_display_info = existing

        # Permissions, from what was just asked
        permissions = await self.check_permissions_async(cli_path=cli_path, app_running=status.app_running)
        status.permissions_ok = permissions["all_ok"]
        status.driverkit_approved = permissions.get("driverkit_approved", False)

        return status

    async def get_display_status_async(self) -> PhantomHardwareStatus:
        """Backward-compatible alias used by supervisor health/recovery paths."""
        return await self.get_status_async()

    async def destroy_ghost_display_async(self) -> Tuple[bool, Optional[str]]:
        """
        v68.0: Remove the JARVIS Ghost Display.

        Use this when cleaning up or when user wants to disable virtual display.
        """
        cli_path = await self._discover_cli_path_async()
        if not cli_path:
            return False, "BetterDisplay CLI not found"

        try:
            # v251.2: Correct syntax is ``discard -nameLike=...``
            search_name = self.ghost_display_name.replace("_", " ")
            proc = await self._exec(
                cli_path, "discard", f"-nameLike={search_name}",
                timeout=5.0,
            )
            stdout, _ = proc.stdout, proc.stderr

            if proc.returncode == 0:
                self._ghost_display_info = None
                logger.info(f"[v68.0] Destroyed Ghost Display '{self.ghost_display_name}'")
                return True, None

            return False, "Failed to discard display"

        except Exception as e:
            return False, str(e)

    def get_stats(self) -> Dict[str, Any]:
        """Get manager statistics."""
        return {
            **self._stats,
            "ghost_display_name": self.ghost_display_name,
            "preferred_resolution": self.preferred_resolution,
            "cli_path": self._cached_cli_path,
            "cli_version": self._cli_version
        }


# =============================================================================
# v68.1: DISPLAY PRESSURE CONTROLLER — State Machine for Shedding / Recovery
# =============================================================================

class DisplayPressureController:
    """State machine for pressure-driven ghost display resolution management.

    Implements the shedding ladder (ACTIVE -> DEGRADED_1 -> DEGRADED_2 ->
    MINIMUM -> DISCONNECTED) and recovery ladder (reverse, one step at a time).
    All transitions use a two-phase protocol (prepare -> apply -> verify ->
    commit/rollback).

    Flap guards:
        - Dwell timer: minimum seconds between transitions
        - Cooldown: extra delay after any transition
        - Rate limit: max transitions per hour
        - Failure budget with quarantine per transition path

    Calibration:
        - Before/after memory snapshot deltas
        - Per-resolution exponential moving average (EMA)

    Events emitted (via broker._emit_event):
        DISPLAY_DEGRADE_REQUESTED, DISPLAY_DEGRADED,
        DISPLAY_DISCONNECT_REQUESTED, DISPLAY_DISCONNECTED,
        DISPLAY_RECOVERY_REQUESTED, DISPLAY_RECOVERED,
        DISPLAY_ACTION_FAILED, DISPLAY_ACTION_PHASE
    """

    # -- class-level tables (populated on first access) --

    _RESOLUTION_MAP: Dict[str, str] = {}     # DisplayState -> resolution
    _ESTIMATE_MAP: Dict[str, int] = {
        "1920x1080": 32_000_000,
        "1600x900": 22_000_000,
        "1280x720": 14_000_000,
        "1024x576": 9_000_000,
    }

    _SHED_ORDER: Dict[str, str] = {}         # state -> next-shed state
    _RECOVER_ORDER: Dict[str, str] = {}      # state -> next-recover state
    _SHED_TRIGGER: Dict[str, int] = {}       # target -> PressureTier threshold
    _CLEAR_TRIGGER: Dict[str, int] = {}      # current -> PressureTier clear level

    _tables_initialized = False

    @classmethod
    def _init_tables(cls):
        """Populate lookup tables once memory_types are loaded."""
        if cls._tables_initialized:
            return
        _ensure_memory_types()
        cls._RESOLUTION_MAP = {
            DisplayState.ACTIVE: "1920x1080",
            DisplayState.DEGRADED_1: "1600x900",
            DisplayState.DEGRADED_2: "1280x720",
            DisplayState.MINIMUM: "1024x576",
        }
        cls._SHED_ORDER = {
            DisplayState.ACTIVE: DisplayState.DEGRADED_1,
            DisplayState.DEGRADED_1: DisplayState.DEGRADED_2,
            DisplayState.DEGRADED_2: DisplayState.MINIMUM,
            DisplayState.MINIMUM: DisplayState.DISCONNECTED,
        }
        cls._RECOVER_ORDER = {
            DisplayState.DISCONNECTED: DisplayState.MINIMUM,
            DisplayState.MINIMUM: DisplayState.DEGRADED_2,
            DisplayState.DEGRADED_2: DisplayState.DEGRADED_1,
            DisplayState.DEGRADED_1: DisplayState.ACTIVE,
        }
        cls._SHED_TRIGGER = {
            DisplayState.DEGRADED_1: PressureTier.CONSTRAINED,
            DisplayState.DEGRADED_2: PressureTier.CRITICAL,
            DisplayState.MINIMUM: PressureTier.CRITICAL,
            DisplayState.DISCONNECTED: PressureTier.EMERGENCY,
        }
        cls._CLEAR_TRIGGER = {
            DisplayState.DEGRADED_1: PressureTier.OPTIMAL,
            DisplayState.DEGRADED_2: PressureTier.ELEVATED,
            DisplayState.MINIMUM: PressureTier.CONSTRAINED,
            DisplayState.DISCONNECTED: PressureTier.ELEVATED,
        }
        cls._tables_initialized = True

    # -- instance lifecycle --

    def __init__(self, phantom_mgr, broker) -> None:
        _ensure_memory_types()
        self.__class__._init_tables()

        self._phantom_mgr = phantom_mgr
        self._broker = broker
        self._state = DisplayState.INACTIVE
        self._lease_id: Optional[str] = None
        self._current_resolution: str = phantom_mgr.preferred_resolution
        self._last_transition_time: float = 0.0
        self._transition_timestamps: list = []
        self._failure_counts: Dict[str, int] = {}
        self._quarantined_until: Dict[str, float] = {}
        self._calibration_ema: Dict[str, float] = {}
        self._sequence_no: int = 0

        # All tunables are env-driven; no hardcoded magic numbers.
        self._degrade_dwell_s = float(
            os.environ.get("JARVIS_DISPLAY_DEGRADE_DWELL_S", "30"))
        self._recovery_dwell_s = float(
            os.environ.get("JARVIS_DISPLAY_RECOVERY_DWELL_S", "60"))
        self._cooldown_s = float(
            os.environ.get("JARVIS_DISPLAY_COOLDOWN_S", "20"))
        self._max_transitions_1h = int(
            os.environ.get("JARVIS_DISPLAY_MAX_TRANSITIONS_1H", "6"))
        self._lockout_duration_s = float(
            os.environ.get("JARVIS_DISPLAY_LOCKOUT_DURATION_S", "600"))
        self._verify_window_s = float(
            os.environ.get("JARVIS_DISPLAY_VERIFY_WINDOW_S", "5"))
        self._failure_budget = int(
            os.environ.get("JARVIS_DISPLAY_FAILURE_BUDGET", "3"))
        self._quarantine_duration_s = float(
            os.environ.get("JARVIS_DISPLAY_QUARANTINE_DURATION_S", "300"))
        self._latched_dep_s = float(
            os.environ.get("JARVIS_DISPLAY_LATCHED_DEPENDENCY_S", "30"))
        self._scale_factor = float(
            os.environ.get("JARVIS_DISPLAY_SCALE_FACTOR", "1.0"))
        self._refresh_factor = float(
            os.environ.get("JARVIS_DISPLAY_REFRESH_FACTOR", "1.0"))
        self._compositor_overhead = float(
            os.environ.get("JARVIS_DISPLAY_COMPOSITOR_OVERHEAD", "0.3"))

        broker.register_pressure_observer(self._on_pressure_change)

    # -- public properties --

    @property
    def state(self):
        """Current display lifecycle state."""
        return self._state

    # -- byte estimation --

    def estimate_bytes(self, resolution: str) -> int:
        """Return estimated framebuffer bytes for *resolution*.

        Uses calibration EMA when available, otherwise falls back to the
        static estimate map adjusted by scale / refresh / compositor factors.
        """
        if resolution in self._calibration_ema:
            return int(self._calibration_ema[resolution])
        base = self._ESTIMATE_MAP.get(resolution, 32_000_000)
        return int(
            base * self._scale_factor
            * self._refresh_factor
            * (1 + self._compositor_overhead)
        )

    # -- shedding target computation --

    def _compute_target_state(self, snapshot):
        """Determine the next shedding target, or None if no action needed.

        Enforces one-step-at-a-time, dwell timer, cooldown, and rate limit.
        """
        now = time.monotonic()

        # Rate limit: prune old timestamps, reject if over max.
        recent = [t for t in self._transition_timestamps if now - t < 3600]
        self._transition_timestamps = recent
        if len(recent) >= self._max_transitions_1h:
            return None

        # Dwell & cooldown: skip if no prior transition (sentinel 0).
        if self._last_transition_time > 0:
            dwell = self._degrade_dwell_s
            if now - self._last_transition_time < dwell:
                return None
            if now - self._last_transition_time < self._cooldown_s:
                return None

        tier = snapshot.pressure_tier
        thrash = str(
            getattr(snapshot.thrash_state, "value", snapshot.thrash_state)
        ).lower()

        # One step only: look at the immediate next shed state.
        next_state = self._SHED_ORDER.get(self._state)
        if next_state is None:
            return None

        trigger = self._SHED_TRIGGER.get(next_state)
        if trigger is None:
            return None

        # MINIMUM has a tighter gate — requires thrashing signal too.
        if next_state == DisplayState.MINIMUM:
            if (tier >= PressureTier.CRITICAL
                    and thrash in ("thrashing", "emergency")):
                return next_state
            return None

        # General case: shed if tier >= trigger.
        if tier >= trigger:
            return next_state

        return None

    # -- recovery target computation --

    def _compute_recovery_target(self, snapshot):
        """Determine the next recovery target, or None.

        Recovery is more conservative than shedding: longer dwell, requires
        swap hysteresis to be clear and pressure trend to not be rising.
        """
        now = time.monotonic()

        if self._last_transition_time > 0:
            if now - self._last_transition_time < self._recovery_dwell_s:
                return None

        if snapshot.swap_hysteresis_active:
            return None
        trend = str(
            getattr(snapshot.pressure_trend, "value", snapshot.pressure_trend)
        ).lower()
        if trend == "rising":
            return None

        tier = snapshot.pressure_tier
        clear_tier = self._CLEAR_TRIGGER.get(self._state)
        if clear_tier is None:
            return None

        if tier <= clear_tier:
            return self._RECOVER_ORDER.get(self._state)

        return None

    # -- dependency-aware disconnect --

    def _check_disconnect_dependencies(self):
        """Return (blocked: bool, reason: str).

        Scans active leases for ``requires_display`` metadata.
        """
        try:
            active = self._broker.get_active_leases()
            blocking = []
            for lease in active:
                meta = getattr(lease, "metadata", None) or {}
                if meta.get("requires_display"):
                    if not getattr(lease.state, "is_terminal", False):
                        blocking.append(lease.component_id)
            if blocking:
                return True, f"Blocked by: {', '.join(blocking)}"
        except Exception as e:
            logger.warning("Dependency check failed: %s", e)
            return True, f"Dependency check error: {e}"
        return False, ""

    # -- pressure observer callback --

    async def _on_pressure_change(self, tier, snapshot) -> None:
        """Called by the broker when pressure tier changes."""
        if self._state == DisplayState.INACTIVE:
            return
        if self._state.is_transitional:
            return

        target = self._compute_target_state(snapshot)
        if target is not None:
            await self._execute_transition(
                target, snapshot, direction="degrade")
            return

        target = self._compute_recovery_target(snapshot)
        if target is not None:
            await self._execute_transition(
                target, snapshot, direction="recover")

    # -- two-phase transition execution --

    async def _execute_transition(
        self, target, snapshot, *, direction: str,
    ) -> bool:
        """Execute a two-phase transition (prepare -> apply -> verify ->
        commit/rollback).

        Returns True on success, False on failure (with rollback).
        """
        from_state = self._state
        action_id = f"act_{self._sequence_no:04d}"
        self._sequence_no += 1

        transition_key = f"{from_state.value}->{target.value}"

        # Quarantine check.
        if time.monotonic() < self._quarantined_until.get(transition_key, 0):
            return False

        # Dependency gate for disconnect.
        if target == DisplayState.DISCONNECTED:
            blocked, reason = self._check_disconnect_dependencies()
            if blocked:
                self._emit_display_event(
                    MemoryBudgetEventType.DISPLAY_ACTION_FAILED,
                    from_state, target, snapshot, action_id,
                    failure_code="DEPENDENCY_BLOCKED",
                    extra={"dependency_reason": reason},
                )
                return False

        # Phase 1: enter transitional state.
        transitional = {
            "degrade": DisplayState.DEGRADING,
            "recover": DisplayState.RECOVERING,
        }.get(direction, DisplayState.DEGRADING)
        if target == DisplayState.DISCONNECTED:
            transitional = DisplayState.DISCONNECTING

        self._state = transitional
        pre_free = getattr(snapshot, "physical_free", 0)

        # Emit *_REQUESTED event.
        req_event = {
            MemoryBudgetEventType.DISPLAY_DEGRADE_REQUESTED: (
                direction == "degrade"
                and target != DisplayState.DISCONNECTED
            ),
            MemoryBudgetEventType.DISPLAY_RECOVERY_REQUESTED: (
                direction == "recover"
            ),
            MemoryBudgetEventType.DISPLAY_DISCONNECT_REQUESTED: (
                target == DisplayState.DISCONNECTED
            ),
        }
        for evt, condition in req_event.items():
            if condition:
                self._emit_display_event(
                    evt, from_state, target, snapshot, action_id)
                break

        # Phase 2: apply the hardware action.
        success = False
        try:
            if target == DisplayState.DISCONNECTED:
                success = await self._phantom_mgr.disconnect_async()
            elif target in self._RESOLUTION_MAP:
                target_res = self._RESOLUTION_MAP[target]
                if from_state == DisplayState.DISCONNECTED:
                    success = await self._phantom_mgr.reconnect_async(
                        target_res)
                else:
                    success = await self._phantom_mgr.set_resolution_async(
                        target_res)
            else:
                success = False
        except Exception as e:
            logger.error("Display action failed: %s", e)
            success = False

        if not success:
            self._state = from_state
            self._failure_counts[transition_key] = (
                self._failure_counts.get(transition_key, 0) + 1
            )
            if self._failure_counts[transition_key] >= self._failure_budget:
                self._quarantined_until[transition_key] = (
                    time.monotonic() + self._quarantine_duration_s
                )
            self._emit_display_event(
                MemoryBudgetEventType.DISPLAY_ACTION_FAILED,
                from_state, target, snapshot, action_id,
                failure_code="CLI_ERROR",
            )
            return False

        # Phase 3: verify the action took effect.
        await asyncio.sleep(self._verify_window_s)
        mode = await self._phantom_mgr.get_current_mode_async()
        verify_ok = True
        if target == DisplayState.DISCONNECTED:
            verify_ok = not mode.get("connected", True)
        elif target in self._RESOLUTION_MAP:
            expected_res = self._RESOLUTION_MAP[target]
            # BetterDisplay reports more than one resolution, in varying
            # order (parse_mode): the change took effect if it is among them.
            reported = mode.get("resolutions") or [mode.get("resolution", "")]
            verify_ok = any(r and (expected_res in r or r in expected_res) for r in reported)

        if not verify_ok:
            # Rollback.
            self._state = from_state
            self._failure_counts[transition_key] = (
                self._failure_counts.get(transition_key, 0) + 1
            )
            if self._failure_counts[transition_key] >= self._failure_budget:
                self._quarantined_until[transition_key] = (
                    time.monotonic() + self._quarantine_duration_s
                )
            self._emit_display_event(
                MemoryBudgetEventType.DISPLAY_ACTION_FAILED,
                from_state, target, snapshot, action_id,
                failure_code="VERIFY_MISMATCH",
            )
            return False

        # Phase 4: commit.
        self._state = target
        self._current_resolution = self._RESOLUTION_MAP.get(target, "")
        self._last_transition_time = time.monotonic()
        self._transition_timestamps.append(time.monotonic())
        self._failure_counts.pop(transition_key, None)

        # Amend or release the lease.
        if self._lease_id and target in self._RESOLUTION_MAP:
            new_bytes = self.estimate_bytes(self._RESOLUTION_MAP[target])
            try:
                await self._broker.amend_lease_bytes(
                    self._lease_id, new_bytes)
            except Exception as e:
                logger.warning("Failed to amend lease bytes: %s", e)
        elif self._lease_id and target == DisplayState.DISCONNECTED:
            try:
                await self._broker.release(self._lease_id)
                self._lease_id = None
            except Exception as e:
                logger.warning("Failed to release display lease: %s", e)

        # Emit success event.
        success_events = {
            "degrade": MemoryBudgetEventType.DISPLAY_DEGRADED,
            "recover": MemoryBudgetEventType.DISPLAY_RECOVERED,
        }
        if target == DisplayState.DISCONNECTED:
            evt = MemoryBudgetEventType.DISPLAY_DISCONNECTED
        else:
            evt = success_events.get(
                direction, MemoryBudgetEventType.DISPLAY_DEGRADED)
        self._emit_display_event(
            evt, from_state, target, snapshot, action_id)

        # Calibration: capture post-transition memory delta.
        try:
            from backend.core.memory_quantizer import (
                get_memory_quantizer_instance,
            )
            _mq = get_memory_quantizer_instance()
            if _mq is not None:
                post_snap = await _mq.snapshot()
                post_free = getattr(post_snap, "physical_free", 0)
                delta = post_free - pre_free
                res = self._RESOLUTION_MAP.get(target, "unknown")
                if res in self._calibration_ema:
                    self._calibration_ema[res] = (
                        0.8 * self._calibration_ema[res] + 0.2 * abs(delta)
                    )
                else:
                    self._calibration_ema[res] = (
                        abs(delta) if delta != 0
                        else self._ESTIMATE_MAP.get(res, 0)
                    )
        except Exception:
            pass

        return True

    # -- event emission --

    def _emit_display_event(
        self, event_type, from_state, to_state, snapshot, action_id,
        *, failure_code=None, extra=None,
    ) -> None:
        """Emit a structured display lifecycle event via the broker."""
        data = {
            "from_state": (
                from_state.value
                if hasattr(from_state, "value") else str(from_state)
            ),
            "to_state": (
                to_state.value
                if hasattr(to_state, "value") else str(to_state)
            ),
            "trigger_tier": (
                snapshot.pressure_tier.name
                if hasattr(snapshot.pressure_tier, "name")
                else str(snapshot.pressure_tier)
            ),
            "snapshot_id": getattr(snapshot, "snapshot_id", "unknown"),
            "lease_id": self._lease_id,
            "action_id": action_id,
            "sequence_no": self._sequence_no,
            "from_resolution": self._current_resolution,
            "to_resolution": (
                self._RESOLUTION_MAP.get(to_state, "none")
                if hasattr(to_state, "value") else "none"
            ),
            "ts_monotonic": time.monotonic(),
            "event_schema_version": "1.0",
            "state_machine_version": "1.0",
        }
        if failure_code:
            data["failure_code"] = failure_code
        if extra:
            data.update(extra)
        self._broker._emit_event(event_type, data)

    # -- public lifecycle helpers --

    async def activate(self, lease_id: str, resolution: str) -> None:
        """Mark the controller as active with a granted lease."""
        _ensure_memory_types()
        self._lease_id = lease_id
        self._state = DisplayState.ACTIVE
        self._current_resolution = resolution
        self._last_transition_time = time.monotonic()

    async def shutdown(self) -> None:
        """Unregister from pressure observer and release any held lease."""
        _ensure_memory_types()
        self._broker.unregister_pressure_observer(self._on_pressure_change)
        if self._lease_id:
            try:
                await self._broker.release(self._lease_id)
            except Exception:
                pass
            self._lease_id = None
        self._state = DisplayState.INACTIVE


# =============================================================================
# SINGLETON ACCESSOR
# =============================================================================

_phantom_manager_instance: Optional[PhantomHardwareManager] = None


def get_phantom_manager() -> PhantomHardwareManager:
    """Get the singleton PhantomHardwareManager instance."""
    global _phantom_manager_instance
    if _phantom_manager_instance is None:
        _phantom_manager_instance = PhantomHardwareManager()
    return _phantom_manager_instance


# =============================================================================
# CONVENIENCE FUNCTIONS
# =============================================================================

async def release_ghost_display(*, grace_s: Optional[float] = None) -> Optional[bool]:
    """JARVIS is stopping: its display is detached
    (:meth:`PhantomHardwareManager.release_async`). None where no manager
    was ever made -- a shutdown never makes one. NEVER raises."""
    manager = _phantom_manager_instance
    return await manager.release_async(grace_s=grace_s) if manager is not None else None


async def ensure_ghost_display() -> Tuple[bool, Optional[str]]:
    """Convenience function to ensure Ghost Display exists."""
    manager = get_phantom_manager()
    return await manager.ensure_ghost_display_exists_async()


async def get_phantom_status() -> PhantomHardwareStatus:
    """Get current Phantom Hardware status."""
    manager = get_phantom_manager()
    return await manager.get_status_async()

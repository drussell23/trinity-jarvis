"""
hud_face - the supervisor's ownership of the HUD as JARVIS's face.

``python unified_supervisor.py`` is the whole of JARVIS on a Mac; the native
app (``JARVIS-Apple/JARVISHUD``) draws the two things that show it is there --
the halo around the screen and the menu-bar item. This is the module the
kernel calls for it (two short hooks: start beside the audio daemon, stop in
shutdown), on the same discipline as ``backend/audio/mac_audio_daemon``
(``backend/core/owned_process``):

* **what it is** -- the face and nothing else: the halo and the menu-bar item
  showing whether the supervisor is there and ready
  (``backend/api/readiness_face.py``), and Quick Command. No microphone, no
  speech, no screen capture, no Python backend of its own: those belong to
  the kernel that starts it (``jarvis-audiod``, the vision stack, the kernel
  itself). A build declares it in its Info.plist (``JARVISHUDRoles``: face).
* **whether** -- when the native HUD is a face of this boot
  (``backend.core.ui_face``, ``JARVIS_UI_FACE``; on a Mac, by default, for a
  boot that shows a UI) and the host can show it: a Mac
  (``backend.core.host_topology``) and a built app that declares the face
  (:func:`bundle_problem`). Anything missing is a reason, said once, and the
  web app stands in for it (``ui_face.web_face``).

  It is BUILT by the kernel when it is missing, an older build, or its
  sources changed (``backend.core.native_build``) -- in the background
  (``owned_process.BackgroundBuild``): a face build that is there runs while
  the new one is made, and the face moves onto the new build once it has
  landed; only with no face build at all does the face wait for the first
  one. A failed build leaves the previous face build running. An older
  build -- one that opened the microphone and started its own backend --
  declares no face and is never started.
* **how** -- the app's executable is spawned directly, as the kernel's child
  (through the one spawner, ``audio_daemon_reflex.spawn_detached``), because
  the app leaves when its parent does (``Services/ParentWatch.swift``): a
  kernel that is killed takes its face with it. Its environment is not the
  kernel's (which holds every key in ``.env``): only what any process may
  inherit, plus where the backend is -- the port the kernel
  bound, asked for when the app is started and watched afterwards (a backend
  that moves gets its face restarted against the new address).
* **single owner** -- a running FACE (asked of LaunchServices by the bundle
  identifier the built app declares, its own Info.plist read) is ADOPTED, not
  duplicated, and never signalled: it is not ours. A running copy of an older
  build is not a face -- it holds a microphone and a backend of its own -- so
  the face is started, and closes it as it starts (the app reaps older
  instances of itself).
* **health** -- the process itself. One that dies is restarted with jittered
  backoff and a crash-loop breaker; one that exits cleanly was closed from its
  own menu, and is left closed. Either is tried again when the app is rebuilt.
* **stop** -- SIGTERM, then SIGKILL after a grace period, to the process this
  supervisor spawned and no other.

Reads never start anything: :meth:`HUDFaceSupervisor.decide` and
:meth:`HUDFaceSupervisor.snapshot` only look.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import logging
import os
import plistlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from backend.core import adaptive_poll
from backend.core.owned_process import BackgroundBuild, Decision, RestartGovernor, exit_code, float_env, stop_process

logger = logging.getLogger("JARVIS.HUDFace")

#: What a build that can be JARVIS's face declares (JARVISHUD/Info.plist).
ROLE = "face"
ROLES_PLIST_KEY = "JARVISHUDRoles"
BACKEND_URL_ENV = "JARVIS_LOCAL_BACKEND_URL"
RECONNECT_CAP_ENV = "JARVIS_HUD_RECONNECT_CAP_S"

BUILD_COMMAND = "scripts/hud/build_hud.sh"

#: What the app inherits from the host besides the non-secret values every
#: sandboxed process gets (``mcp_sandbox.INHERITED_ENV``): who and where the
#: user is. Nothing here may hold a secret.
_INHERITED_IDENTITY = ("HOME", "USER", "LOGNAME", "TMPDIR", "__CF_USER_TEXT_ENCODING")

def _float(name: str, default: float, minimum: float = 0.0) -> float:
    return float_env(name, default, minimum, log=logger)


def health_interval_s() -> float:
    return _float("JARVIS_HUD_HEALTH_INTERVAL_S", 2.0, 0.05)


def restart_base_s() -> float:
    return _float("JARVIS_HUD_SUPERVISE_BACKOFF_BASE_S", 0.5, 0.01)


def restart_cap_s() -> float:
    return _float("JARVIS_HUD_SUPERVISE_BACKOFF_CAP_S", 30.0, 0.05)


def crash_loop_limit() -> int:
    return int(_float("JARVIS_HUD_CRASH_LOOP_LIMIT", 5, 1))


def crash_loop_window_s() -> float:
    return _float("JARVIS_HUD_CRASH_LOOP_WINDOW_S", 120.0, 1.0)


def stop_grace_s() -> float:
    return _float("JARVIS_HUD_STOP_GRACE_S", 3.0, 0.05)


def start_budget_s() -> float:
    """How long a started app is given to appear to the system."""
    return _float("JARVIS_HUD_START_BUDGET_S", 10.0, 0.1)


def start_first_pause_s() -> float:
    return _float("JARVIS_HUD_START_FIRST_PAUSE_S", 0.05, 0.001)


def reconnect_cap_s() -> float:
    """The longest the face waits between attempts to reach the backend. The
    backend is on this machine and, while it boots, refuses at once: asking
    again is free, and the halo should turn green when the backend is up, not
    a backoff later."""
    return _float(RECONNECT_CAP_ENV, 4.0, 0.1)


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def apple_root() -> Path:
    return repo_root() / "JARVIS-Apple"


def products_dir() -> Path:
    """Where ``scripts/hud/build_hud.sh`` leaves its products (the same
    ``JARVIS_HUD_DERIVED_DATA`` the script reads)."""
    raw = (os.environ.get("JARVIS_HUD_DERIVED_DATA") or "").strip()
    derived = Path(raw).expanduser() if raw else apple_root() / "DerivedData"
    return derived / "Build" / "Products"


def log_path() -> Path:
    from backend.core.host_platform import log_dir
    return log_dir() / "hud-face.log"


@dataclass(frozen=True)
class AppBundle:
    """A built app, as its own Info.plist describes it."""
    path: Path
    bundle_id: str
    executable: Path
    roles: Tuple[str, ...]

    @property
    def runnable(self) -> bool:
        return self.executable.is_file() and os.access(self.executable, os.X_OK)

    def built_at(self) -> Optional[float]:
        try:
            return self.executable.stat().st_mtime
        except OSError:
            return None


def read_bundle(path: Path) -> Optional[AppBundle]:
    """The app at *path*, or None when it is not one that can be read."""
    try:
        with open(path / "Contents" / "Info.plist", "rb") as fh:
            info = plistlib.load(fh)
        name = str(info.get("CFBundleExecutable") or "")
        bundle_id = str(info.get("CFBundleIdentifier") or "")
        if not name or not bundle_id:
            return None
        roles = info.get(ROLES_PLIST_KEY) or ()
        return AppBundle(path, bundle_id, path / "Contents" / "MacOS" / name,
                         tuple(str(r) for r in roles) if isinstance(roles, (list, tuple)) else ())
    except Exception:  # noqa: BLE001 -- no plist, not a plist: not an app we can start
        return None


def find_app() -> Optional[AppBundle]:
    """``JARVIS_HUD_APP`` (a ``.app``), else the newest HUD build among the
    build script's products: an app that declares HUD roles at all, whatever
    its configuration (Release, Debug) or name. None: not built."""
    raw = (os.environ.get("JARVIS_HUD_APP") or "").strip()
    if raw:
        return read_bundle(Path(raw).expanduser())
    try:
        apps = [b for b in (read_bundle(p) for p in products_dir().glob("*/*.app")) if b is not None and b.roles]
    except OSError:
        return None
    return max(apps, key=lambda b: b.built_at() or 0.0, default=None)


def bundle_problem(bundle: Optional[AppBundle]) -> str:
    """Why *bundle* cannot be started as JARVIS's face, or '' when it can."""
    if bundle is None or not bundle.runnable:
        return f"the HUD app is not built (run {BUILD_COMMAND})"
    if ROLE not in bundle.roles:
        return (f"{bundle.path} is an older build (its Info.plist declares {list(bundle.roles) or 'no face'}): it "
                f"would open the microphone and start a backend of its own -- rebuild it ({BUILD_COMMAND})")
    return ""


def backend_url(port: int) -> str:
    """Where the face finds the backend: the operator's ``JARVIS_LOCAL_BACKEND_URL``
    when set (the name the app itself reads), else this machine
    (``JARVIS_HUD_BACKEND_HOST``) at the port the kernel bound. '' when there
    is no port yet."""
    explicit = (os.environ.get(BACKEND_URL_ENV) or "").strip()
    if explicit:
        return explicit
    if port <= 0:
        return ""
    host = (os.environ.get("JARVIS_HUD_BACKEND_HOST") or "").strip() or "127.0.0.1"
    return f"http://{host}:{port}"


def face_env(url: str) -> Dict[str, str]:
    """The app's whole environment: what any process may inherit, who the
    user is, and where the backend is. Never the kernel's own environment --
    that holds every key in ``.env``."""
    from backend.core.ouroboros.governance.mcp_sandbox import INHERITED_ENV
    env = {name: os.environ[name] for name in INHERITED_ENV + _INHERITED_IDENTITY if name in os.environ}
    env[BACKEND_URL_ENV] = url
    env[RECONNECT_CAP_ENV] = repr(reconnect_cap_s())
    return env


RunningCopy = Tuple[int, Optional[Path]]


def running_copies(bundle_id: str) -> List[RunningCopy]:
    """Every running app with *bundle_id*, asked of the system now: its pid
    and where it was started from."""
    from backend.ghost_hands import running_apps
    out: List[RunningCopy] = []
    for app in running_apps.running():
        if str(app.bundleIdentifier() or "") != bundle_id:
            continue
        url = app.bundleURL()
        out.append((int(app.processIdentifier()), Path(str(url.path())) if url is not None else None))
    return out


def is_face(copy: RunningCopy) -> bool:
    """A running copy that is a face build (its own Info.plist says so)."""
    path = copy[1]
    bundle = read_bundle(path) if path is not None else None
    return bundle is not None and ROLE in bundle.roles


def _pid_alive(pid: int) -> bool:
    import psutil
    return psutil.pid_exists(pid)


class HUDFaceSupervisor:
    """Starts, watches, restarts and stops one HUD as JARVIS's face."""

    def __init__(self, *, port: Callable[[], int], topology: Any = None, spawn: Any = None,
                 running: Optional[Callable[[str], List[RunningCopy]]] = None,
                 find: Optional[Callable[[], Optional[AppBundle]]] = None,
                 native_face: Optional[Callable[[], bool]] = None,
                 face_check: Optional[Callable[[RunningCopy], bool]] = None,
                 build: Any = None,
                 alive: Optional[Callable[[int], bool]] = None) -> None:
        self._port = port
        self._topology = topology
        self._spawn = spawn
        self._running = running or running_copies
        self._find = find or find_app
        self._native_face = native_face
        self._is_face = face_check or is_face
        # The app's build (backend.core.native_build): awaited by the
        # supervise task before the app is started. A caller that supplies
        # its own app finder or spawner (a test) builds nothing unless it
        # passes one.
        self._build = build
        self._builds = build is not None or (find is None and spawn is None)
        self.build_result: Any = None
        # Made current in the background; the face started meanwhile runs the
        # build that is there (owned_process.BackgroundBuild).
        self._building = BackgroundBuild(self._ensure_built, self._bundle_built_at)
        #: When the build the running face was started from was built.
        self._running_built: Optional[float] = None
        self._pid_alive = alive or _pid_alive
        self.decision = Decision(False, "not evaluated")
        self.bundle: Optional[AppBundle] = None
        self.proc: Any = None
        self.adopted: Optional[int] = None
        self.url = ""
        self.last_exit: Optional[int] = None
        self.parked = ""
        self._parked_build: Optional[float] = None
        self._restarts = RestartGovernor(restart_base_s, restart_cap_s, crash_loop_limit, crash_loop_window_s)
        self._task: Optional[asyncio.Task] = None
        self._stopping = False

    # -- decision (a read: starts nothing) ---------------------------------

    def _chosen(self) -> bool:
        if self._native_face is not None:
            return bool(self._native_face())
        from backend.core.ui_face import native_face
        return native_face()

    async def decide(self) -> Decision:
        self.decision = await self._decide()
        logger.info("[HUDFace] %s", self.decision.reason)
        return self.decision

    async def _decide(self) -> Decision:
        if not self._chosen():
            from backend.core.ui_face import describe
            return Decision(False, f"the native HUD is not this boot's face: it shows {describe()}")
        try:
            if self._topology is None:
                from backend.core.host_topology import get_host_topology
                self._topology = get_host_topology()
            reading = await self._topology.resolve()
        except Exception as exc:  # noqa: BLE001
            return Decision(False, f"topology unresolved: {exc}")
        role = reading.role.value
        if not reading.is_mac:
            return Decision(False, f"{role}: the HUD runs only on the Mac", role)
        self.bundle = await asyncio.to_thread(self._find)
        why = bundle_problem(self.bundle)
        if why:
            blocked = self._cannot_build()
            if blocked:
                return Decision(False, f"{role}: {why}; not built here: {blocked}", role)
            return Decision(True, f"{role}: the HUD is JARVIS's face -- {why}: building it first", role)
        return Decision(True, f"{role}: the HUD is JARVIS's face (halo and menu-bar item) -- {self.bundle.path}", role)

    # -- lifecycle ----------------------------------------------------------

    async def start(self) -> Decision:
        """Decide, then (if running) bring the face up in the background and
        keep it up. Returns at once with the decision."""
        d = await self.decide()
        if d.run and (self._task is None or self._task.done()):
            self._stopping = False
            self._task = asyncio.ensure_future(self._supervise())
        return d

    def _cannot_build(self) -> str:
        """Why the app cannot be built here ('' when it can)."""
        if not self._builds:
            return "this supervisor was given its app"
        if self._build is not None:
            return ""
        from backend.core import native_build
        return native_build.can_build(native_build.hud())

    async def _ensure_built(self) -> None:
        """Make the app current -- missing, an older build, or its sources
        changed -- run by :class:`BackgroundBuild` off the supervisor's path.
        A failed build leaves a previous face build to run."""
        if not self._builds:
            return
        try:
            if self._build is not None:
                self.build_result = await self._build()
            else:
                from backend.core import native_build
                self.build_result = await native_build.ensure(native_build.hud())
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("[HUDFace] build check failed: %s", exc)
        result = self.build_result
        if result is not None and not getattr(result, "built", False) and getattr(result, "reason", "") != "current":
            logger.warning("[HUDFace] the HUD: %s", result.reason)
        self.bundle = await asyncio.to_thread(self._find)

    def _bundle_built_at(self) -> Optional[float]:
        return self.bundle.built_at() if self.bundle is not None else None

    def _current_url(self) -> str:
        try:
            return backend_url(int(self._port() or 0))
        except Exception as exc:  # noqa: BLE001
            logger.debug("[HUDFace] backend port unavailable: %s", exc)
            return ""

    def _do_spawn(self, bundle: AppBundle, env: Dict[str, str]) -> Any:
        if self._spawn is not None:
            return self._spawn([str(bundle.executable)], env)
        from backend.core.ouroboros.cli.audio_daemon_reflex import spawn_detached
        return spawn_detached([str(bundle.executable)], env=env, log=log_path())

    async def _bring_up(self, url: str) -> bool:
        bundle = self.bundle
        if bundle is None:
            return False
        copies = await asyncio.to_thread(self._running, bundle.bundle_id)
        faces = [c for c in copies if self._is_face(c)]
        if faces:
            self.adopted, self.proc = faces[0][0], None
            logger.info("[HUDFace] a face is already running (pid %s, %s): adopted, not duplicated -- this "
                        "supervisor will not signal it", faces[0][0], faces[0][1])
            return True
        for pid, path in copies:
            logger.warning("[HUDFace] an older HUD is running (pid %s, %s) with a microphone and a backend of its own; "
                           "starting the face, which closes it", pid, path)
        self.url = url
        self._running_built = bundle.built_at()
        self.proc = self._do_spawn(bundle, face_env(url))
        proc = self.proc
        if proc is None:
            logger.warning("[HUDFace] could not start %s", bundle.executable)
            return False

        async def settled() -> bool:
            if exit_code(proc) is not None:
                return True
            pids = {pid for pid, _ in await asyncio.to_thread(self._running, bundle.bundle_id)}
            return getattr(proc, "pid", None) in pids

        await adaptive_poll.until(settled, budget_s=start_budget_s(), first_pause_s=start_first_pause_s())
        code = exit_code(proc)
        if code is not None:
            logger.warning("[HUDFace] the HUD exited at once (%s); its output is in %s", code, log_path())
            return False
        logger.info("[HUDFace] face up: pid %s, backend %s", getattr(proc, "pid", None), url)
        return True

    def _alive(self) -> bool:
        if self.adopted is not None:
            return self._pid_alive(self.adopted)
        return self.proc is not None and exit_code(self.proc) is None

    def _park(self, why: str) -> None:
        self.parked = why
        self._parked_build = self.bundle.built_at() if self.bundle is not None else None

    async def _supervise(self) -> None:
        self._building.begin()
        self.bundle = await asyncio.to_thread(self._find)
        if bundle_problem(self.bundle):
            await self._building.wait()             # no face build to run meanwhile: the first build
        elif not self._building.finished:
            logger.info("[HUDFace] starting the face build that is there (%s) while it is made current",
                        self.bundle.path if self.bundle is not None else "?")
        why = bundle_problem(self.bundle)
        if why:
            self._park(why + (f" ({self.build_result.reason})" if self.build_result is not None else ""))
            logger.error("[HUDFace] %s; no face until the app is built (python -m backend.core.native_build jarvis-hud)",
                         self.parked)
        while not self._stopping:
            if self.parked:
                # Closed or crash-looping: a new build is the cause changing.
                built = self.bundle.built_at() if self.bundle is not None else None
                if built == self._parked_build:
                    await asyncio.sleep(health_interval_s())
                    continue
                logger.info("[HUDFace] the app was rebuilt; trying again")
                self.parked = ""
            url = self._current_url()
            if self._alive():
                if self.proc is not None and self._building.landed_since(self._running_built):
                    logger.info("[HUDFace] a newer build of the HUD has landed; moving the face onto it")
                    await stop_process(self.proc, grace_s=stop_grace_s())
                    self.proc = None
                    continue
                if self.proc is not None and url and url != self.url:
                    logger.info("[HUDFace] the backend moved (%s -> %s); restarting the face against it", self.url, url)
                    await stop_process(self.proc, grace_s=stop_grace_s())
                    self.proc = None
                    continue
                await asyncio.sleep(health_interval_s())
                continue
            if not url:
                await asyncio.sleep(health_interval_s())      # no backend port yet: nothing to point it at
                continue
            was_running = self.proc is not None or self.adopted is not None
            if self.adopted is not None:
                logger.info("[HUDFace] the adopted HUD (pid %s) left; starting the face", self.adopted)
                self.adopted = None
            elif self.proc is not None:
                self.last_exit = exit_code(self.proc)
                self.proc = None
                if self.last_exit == 0:
                    self._park("closed from its own menu")
                    logger.info("[HUDFace] the HUD was quit from its menu; left closed (a rebuild or the next boot "
                                "shows it again)")
                    continue
                logger.warning("[HUDFace] the HUD died (%s); its output is in %s", self.last_exit, log_path())
            why = self._restarts.crash_looping()
            if why:
                self._park(why)
                logger.error("[HUDFace] %s; parked until the app is rebuilt", why)
                continue
            await asyncio.sleep(self._restarts.delay_s(first=not was_running))
            self._restarts.started()
            if await self._bring_up(url):
                self._restarts.came_up()
            await asyncio.sleep(health_interval_s())

    async def stop(self) -> None:
        """Stop the face this supervisor started. NEVER raises."""
        self._stopping = True
        self._building.cancel()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        if self.adopted is not None:
            logger.info("[HUDFace] leaving the adopted HUD (pid %s) running: it is not this supervisor's", self.adopted)
        try:
            await stop_process(self.proc, grace_s=stop_grace_s())
        except Exception as exc:  # noqa: BLE001
            logger.debug("[HUDFace] stop: %s", exc)
        self.decision = Decision(False, "stopped", self.decision.role)

    def snapshot(self) -> dict:
        return {"decision": self.decision.__dict__, "pid": getattr(self.proc, "pid", None), "adopted": self.adopted,
                "app": str(self.bundle.path) if self.bundle is not None else None, "backend": self.url,
                "restarts_in_window": len(self._restarts.starts), "last_exit": self.last_exit, "parked": self.parked}


_SUPERVISOR: Optional[HUDFaceSupervisor] = None


def get_hud_face() -> Optional[HUDFaceSupervisor]:
    return _SUPERVISOR


def reset_hud_face() -> None:
    """Testing seam."""
    global _SUPERVISOR
    _SUPERVISOR = None


async def supervisor_boot(port: Callable[[], int]) -> HUDFaceSupervisor:
    """The supervisor's boot hook: *port* answers the backend port the kernel
    bound, whenever asked. Returns at once; never raises."""
    global _SUPERVISOR
    if _SUPERVISOR is None:
        _SUPERVISOR = HUDFaceSupervisor(port=port)
    try:
        await _SUPERVISOR.start()
    except Exception as exc:  # noqa: BLE001
        logger.warning("[HUDFace] boot hook failed: %s", exc)
    return _SUPERVISOR


async def supervisor_shutdown() -> None:
    """The supervisor's shutdown hook. NEVER raises."""
    if _SUPERVISOR is not None:
        try:
            await asyncio.wait_for(_SUPERVISOR.stop(), timeout=stop_grace_s() * 2 + 2)
        except Exception as exc:  # noqa: BLE001
            logger.debug("[HUDFace] shutdown hook: %s", exc)


__all__ = ["AppBundle", "HUDFaceSupervisor", "bundle_problem", "find_app", "get_hud_face", "is_face", "read_bundle",
           "reset_hud_face", "running_copies", "supervisor_boot", "supervisor_shutdown"]

"""
mac_audio_daemon - the supervisor's ownership of ``jarvis-audiod``.

The supervisor (``unified_supervisor.py``) boots everything; this is the module
it calls for the Mac audio daemon, so the kernel carries two short hooks (start
in the audio early-init zone, stop in the audio shutdown zone) and the logic
lives here:

* **whether** -- only when the host topology (``backend.core.host_topology``)
  says this is a Mac with a microphone and a speaker. In WSL2 / on the Engine
  the daemon is NEVER started: there is no audio device, and Daniel may only
  run on the Mac. ``JARVIS_AUDIOD_MODE``:

  - ``auto`` (the default: the voice loop is wired to the daemon, so a plain
    ``python unified_supervisor.py`` brings it up): start it where EVERYTHING
    it needs is in evidence -- a Mac, a microphone and a speaker, a binary
    (built by the kernel when it is missing or its Swift sources changed:
    ``backend.core.native_build``, in the background --
    ``owned_process.BackgroundBuild``: a binary that is there runs while the
    new one is made, and the daemon moves onto it once it has landed and
    nobody is in a voice session -- kept only once it passes its handshake,
    else the earlier build is restored from the build cache and started
    again; only with no binary at all does the voice wait for the first
    build), the installed model weights. Anything missing is a reason, said
    once, and the Python audio path keeps the microphone: ``auto`` never
    takes the microphone for a daemon that cannot serve it.
  - ``on``: the operator insists. Start it where the topology allows and the
    binary exists; missing weights park it (exit 78) with the setup command,
    and the microphone stays the daemon's.
  - ``off``: never. A value that is none of these is ``off``, logged: a typo
    must not open a microphone.
* **how** -- through the existing spawner, ``audio_daemon_reflex``: probe the
  socket (connection refused means nobody is serving), spawn DETACHED with
  ``spawn_detached`` (own process group, output to the audio-plane log), wait
  with the reflex's jittered backoff. ``JARVIS_PARENT_PID`` is declared so the
  daemon stops when the supervisor dies (no orphan holding the microphone).
* **single owner** -- a daemon already serving the socket is ADOPTED, not
  duplicated (the daemon itself exits 75 when it finds one). While the daemon
  owns the microphone, the Python AudioBus may not open it
  (``audio_pipeline_bootstrap.start_audio_bus`` asks :func:`owns_microphone`).
* **health** -- the channel itself: an authenticated link
  (``mac_audio_link.AudioDaemonLink``) with heartbeats. A daemon that stops
  answering is restarted with bounded exponential backoff and a crash-loop
  breaker; one that exits for a reason restarting cannot fix (78: model
  weights missing -- the daemon names the setup command; 69: no device or no
  permission) is not restarted until its cause changes (the model lock file
  appears, or the topology re-evaluates).
* **stop** -- ask over the channel (``shutdown``), then SIGTERM the process the
  supervisor spawned, then SIGKILL after a grace period.

The link is exposed (:attr:`AudioDaemonSupervisor.link`) so Phase B registers
the voice loop's handlers on the one connection instead of opening another.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

try:
    from backend.core.state_dirs import get as _state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core.state_dirs import get as _state_dirs  # type: ignore[no-redef]
import asyncio
import logging
import os
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from backend.core.owned_process import (MODE_AUTO, MODE_OFF, MODE_ON, BackgroundBuild, Decision,  # noqa: F401 -- part of this module's surface
                                        RestartGovernor, exit_code, float_env, mode_from_env, stop_process)

logger = logging.getLogger("JARVIS.MacAudioDaemon")

EXIT_ALREADY_SERVED = 75
EXIT_CONFIG = 78
EXIT_UNAVAILABLE = 69
_PERMANENT = (EXIT_CONFIG, EXIT_UNAVAILABLE)


def _float_env(name: str, default: float, minimum: float = 0.0) -> float:
    return float_env(name, default, minimum, log=logger)


def daemon_mode() -> str:
    """``JARVIS_AUDIOD_MODE``: off | on | auto. Unset: auto -- the daemon is
    the Mac's voice surface, started wherever what it needs is in evidence
    (:meth:`AudioDaemonSupervisor.decide`). A typo: off, logged (an unknown
    value must not open a microphone)."""
    return mode_from_env("JARVIS_AUDIOD_MODE", log=logger)


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def daemon_binary() -> Optional[Path]:
    """``JARVIS_AUDIOD_BINARY``, else the package build (release, then debug)."""
    raw = (os.environ.get("JARVIS_AUDIOD_BINARY") or "").strip()
    candidates = [Path(raw).expanduser()] if raw else [
        repo_root() / "JARVIS-Apple" / "JARVISKit" / ".build" / cfg / "jarvis-audiod"
        for cfg in ("release", "debug")]
    for c in candidates:
        if c.is_file() and os.access(c, os.X_OK):
            return c
    return None


def models_dir() -> Path:
    """Where the daemon's model weights live: ``JARVIS_AUDIOD_MODELS_DIR``, else
    ``<data_dir>/models/audiod`` (``StateDirs``)."""
    raw = (os.environ.get("JARVIS_AUDIOD_MODELS_DIR") or "").strip()
    return Path(raw).expanduser() if raw else _state_dirs().data_dir / "models" / "audiod"


def models_lock_path() -> Path:
    return models_dir() / "audiod_models.lock.json"


def daemon_env(env: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """The environment a ``jarvis-audiod`` that reads its folders is started
    with: bound to this process (``owned_process.bound_to``), and TOLD its
    runtime and model folders as this process resolves them. Left to its own
    default the daemon would look under the home folder whatever layout
    ``StateDirs`` chose, and the socket, the channel key and every
    calibration would be in two places."""
    from backend.audio.mac_audio_link import runtime_dir
    from backend.core.owned_process import bound_to
    out = bound_to(env)
    out["JARVIS_AUDIOD_RUNTIME_DIR"] = str(runtime_dir())
    out["JARVIS_AUDIOD_MODELS_DIR"] = str(models_dir())
    out.update(frontend_env())
    out.update(speech_env())
    # The turn's echo-cancelled audio, for the second hearing of an unsure
    # turn (second_hearing), whatever the barge-in shadow wants.
    try:
        from backend.voice.second_hearing import policy as _second_policy
        found = _second_policy()
        out["JARVIS_AUDIOD_PROCESSED_TURN_AUDIO"] = "1" if found is not None and found["enabled"] else "0"
    except Exception as exc:  # noqa: BLE001
        logger.debug("[AudioDaemon] second-hearing setting not passed: %s", exc)
    return out


#: The policy's ``audio_frontend`` keys, as the daemon names them
#: (JARVISAudio ``AudioDaemonConfig``).
FRONTEND_ENV = {
    "vad_min_start": "JARVIS_AUDIOD_VAD_MIN_START", "vad_max_start": "JARVIS_AUDIOD_VAD_MAX_START",
    "vad_margin": "JARVIS_AUDIOD_VAD_MARGIN", "vad_hysteresis_gap": "JARVIS_AUDIOD_VAD_HYSTERESIS_GAP",
    "vad_release_min": "JARVIS_AUDIOD_VAD_RELEASE_MIN", "floor_rise": "JARVIS_AUDIOD_FLOOR_RISE",
    "floor_fall": "JARVIS_AUDIOD_FLOOR_FALL", "floor_hangover_ms": "JARVIS_AUDIOD_FLOOR_HANGOVER_MS",
    "near_field_db": "JARVIS_AUDIOD_NEARFIELD_DB", "boundary_ms": "JARVIS_AUDIOD_BOUNDARY_MS",
    "clip_snr_db": "JARVIS_AUDIOD_CLIP_SNR_DB", "voice_sample_window_ms": "JARVIS_AUDIOD_VOICE_SAMPLE_WINDOW_MS",
    "tap_alignment_min_psr": "JARVIS_AUDIOD_TAP_ALIGNMENT_MIN_PSR",
    # The raw feed's health (audio_frontend.raw_feed).
    **{f"raw_feed.{key}": f"JARVIS_AUDIOD_RAW_FEED_{key.upper()}" for key in (
        "baseline_readings", "mad_factor", "steady_ms", "search_ms", "envelope_hop_ms", "min_corr_psr",
        "min_snr_db", "min_speech_fraction", "restart_max_per_window",
        "restart_window_s", "restart_backoff_base_s", "restart_backoff_cap_s")},
    **{f"raw_feed.transport_max_ms.{kind}": f"JARVIS_AUDIOD_RAW_FEED_MAX_{kind.upper()}_MS"
       for kind in ("built_in", "usb", "bluetooth", "other")},
    # Restarting both microphone clients, and the wait for raw audio (audio_frontend.audio_sync).
    **{f"audio_sync.{key}": f"JARVIS_AUDIOD_SYNC_{key.upper()}" for key in (
        "restart_both_threshold_ms", "confirm_turns", "min_quiet_before_restart_s", "teardown_settle_ms",
        "cleared_tol_ms", "search_margin_ms", "turn_wait_base_ms", "turn_wait_margin_ms", "turn_wait_hard_cap_ms",
        "step_ms", "evidence_events", "echo_probe_ms", "echo_search_ms")},
    # What the room's energy floor may be (a key with a dot is one level down: audio_frontend.noise_floor).
    "noise_floor.min_dbfs": "JARVIS_AUDIOD_NOISE_FLOOR_MIN_DBFS",
    "noise_floor.max_dbfs": "JARVIS_AUDIOD_NOISE_FLOOR_MAX_DBFS",
    "noise_floor.digital_silence_dbfs": "JARVIS_AUDIOD_NOISE_FLOOR_DIGITAL_SILENCE_DBFS",
    "noise_floor.max_step_db_per_turn": "JARVIS_AUDIOD_NOISE_FLOOR_MAX_STEP_DB",
}


#: The policy's ``audio_speech`` keys: when a rendered line is over, and how
#: long the daemon may outlive the JARVIS that started it.
SPEECH_ENV = {
    "tts_post_finish_quiesce_ms": "JARVIS_AUDIOD_TTS_POST_FINISH_QUIESCE_MS",
    "tts_watchdog_min_s": "JARVIS_AUDIOD_TTS_WATCHDOG_MIN_S",
    "tts_watchdog_min_chars_per_s": "JARVIS_AUDIOD_TTS_WATCHDOG_MIN_CHARS_PER_S",
    "tts_watchdog_startup_grace_s": "JARVIS_AUDIOD_TTS_WATCHDOG_STARTUP_GRACE_S",
    "parent_exit_deadline_ms": "JARVIS_AUDIOD_PARENT_EXIT_DEADLINE_MS",
}


def frontend_env() -> Dict[str, str]:
    """The daemon's front-end bounds (:data:`FRONTEND_ENV`). NEVER raises."""
    return _policy_env("audio_frontend", FRONTEND_ENV)


def speech_env() -> Dict[str, str]:
    """The daemon's speech bounds (:data:`SPEECH_ENV`). NEVER raises."""
    return _policy_env("audio_speech", SPEECH_ENV)


def policy_value(found: Any, key: str) -> Any:
    """*found*'s value at *key*, a dot going one mapping down
    ("noise_floor.min_dbfs"); None where there is none."""
    for part in key.split("."):
        found = found.get(part) if isinstance(found, dict) else None
    return found


def _policy_env(section: str, names: Dict[str, str]) -> Dict[str, str]:
    """The numbers of the policy file's *section*, under the names the daemon
    reads: the one place they are set. A key the policy does not hold (or
    holds as no number) is not passed -- the daemon names what it fell back
    on in its status (``rejected``) -- and a policy that cannot be read is
    said once. NEVER raises."""
    try:
        from backend.core import policy_file
        found = policy_file.section(section)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[AudioDaemon] %s not read from the policy (%s): the daemon's own bounds apply", section, exc)
        return {}
    out: Dict[str, str] = {}
    for key, name in names.items():
        value = policy_value(found, key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            # A whole number as one: the daemon reads a count as an integer, and
            # "3.0" is no integer (it fell back on its own default, saying so).
            out[name] = str(value) if isinstance(value, int) else repr(float(value))
    missing = sorted(key for key, name in names.items() if name not in out)
    if missing:
        logger.warning("[AudioDaemon] %s lacks %s: the daemon's own bounds apply for them", section, missing)
    return out


def health_interval_s() -> float:
    return _float_env("JARVIS_AUDIOD_HEALTH_INTERVAL_S", 2.0, 0.05)


def restart_base_s() -> float:
    return _float_env("JARVIS_AUDIOD_SUPERVISE_BACKOFF_BASE_S", 0.5, 0.01)


def restart_cap_s() -> float:
    return _float_env("JARVIS_AUDIOD_SUPERVISE_BACKOFF_CAP_S", 30.0, 0.05)


def crash_loop_limit() -> int:
    return int(_float_env("JARVIS_AUDIOD_CRASH_LOOP_LIMIT", 5, 1))


def crash_loop_window_s() -> float:
    return _float_env("JARVIS_AUDIOD_CRASH_LOOP_WINDOW_S", 120.0, 1.0)


def stop_grace_s() -> float:
    return _float_env("JARVIS_AUDIOD_STOP_GRACE_S", 3.0, 0.05)


class AudioDaemonSupervisor:
    """Starts, watches, restarts and stops one ``jarvis-audiod``."""

    def __init__(self, *, topology: Any = None, spawn: Any = None, probe: Any = None,
                 link: Any = None, binary: Optional[Path] = None, offline: bool = False,
                 build: Any = None, built_from: Any = None, restore: Any = None) -> None:
        from backend.audio import mac_audio_link as mal
        self._topology = topology
        self._spawn = spawn
        self._probe = probe
        self.link = link if link is not None else mal.AudioDaemonLink()
        self._binary = binary
        self._offline = offline
        # The daemon's build (backend.core.native_build): awaited by the
        # supervise task before the daemon is started. A caller that names
        # its own binary or spawner (a test, an operator's JARVIS_AUDIOD_BINARY
        # is read by daemon_binary) builds nothing unless it passes one.
        self._build = build
        self.build_result: Any = None
        # Made current in the background; the daemon started meanwhile runs
        # the binary that is there (owned_process.BackgroundBuild).
        self._building = BackgroundBuild(self._ensure_built, self._binary_built_at)
        #: When the binary the running daemon was started from was built.
        self._running_built: Optional[float] = None
        #: The sources it was built from (``native_build.stamped``): what a
        #: failed move rolls back to, from the build cache.
        self._running_sources = ""
        self._built_from = built_from          # seams: the sources' fingerprint, and the cache's restore
        self._restore = restore
        #: A probe missed while this supervisor's own daemon runs (said once per streak).
        self._missed_while_running = False
        #: A newer binary waits for the voice session to end (said once).
        self._move_waits = ""
        self.decision = Decision(False, "not evaluated")
        self.proc: Optional[subprocess.Popen] = None
        self.adopted = False
        self._restarts = RestartGovernor(restart_base_s, restart_cap_s, crash_loop_limit, crash_loop_window_s)
        self.last_exit: Optional[int] = None
        self.parked: str = ""
        self._parked_lock_mtime: Optional[float] = None
        self._task: Optional[asyncio.Task] = None
        self._stopping = False
        self._why_not = ""

    @property
    def restarts(self) -> List[float]:
        return self._restarts.starts

    # -- decision ---------------------------------------------------------

    @property
    def owns_microphone(self) -> bool:
        return self.decision.run

    async def decide(self) -> Decision:
        mode = daemon_mode()
        if mode == MODE_OFF:
            self.decision = Decision(False, "JARVIS_AUDIOD_MODE=off")
            return self.decision
        try:
            if self._topology is None:
                from backend.core.host_topology import get_host_topology
                self._topology = get_host_topology()
            reading = await self._topology.resolve()
        except Exception as exc:  # noqa: BLE001
            self.decision = Decision(False, f"topology unresolved: {exc}")
            return self.decision
        role = reading.role.value
        if not reading.is_mac:
            self.decision = Decision(False, f"{role}: the audio daemon runs only on the Mac", role)
        elif not reading.may_run_audio_daemon:
            a = reading.audio
            why = a.error or f"inputs={a.inputs} outputs={a.outputs}"
            self.decision = Decision(False, f"{role}: no usable audio devices ({why})", role)
        elif (self._binary or daemon_binary()) is None and self._cannot_build():
            self.decision = Decision(False, f"jarvis-audiod is not built, and is not built here: {self._cannot_build()} "
                                            "(python -m backend.core.native_build jarvis-audiod)", role)
        elif mode == MODE_AUTO and not self._offline and not models_lock_path().is_file():
            # Unasked, the daemon may not take the microphone and then sit
            # parked without its weights: the Python audio path keeps it.
            self.decision = Decision(
                False, f"{role}: the audio daemon's model weights are not installed ({models_lock_path()} missing; "
                       "run scripts/voice/setup_audio_models.py) -- the Python audio path keeps the microphone", role)
        else:
            self.decision = Decision(True, f"{role}: daemon owns the microphone", role)
        logger.info("[AudioDaemon] %s", self.decision.reason)
        return self.decision

    # -- lifecycle --------------------------------------------------------

    def _socket(self) -> Path:
        from backend.audio.mac_audio_link import socket_path
        return socket_path()

    async def _probe_socket(self) -> bool:
        if self._probe is not None:
            return bool(await self._probe())
        from backend.core.ouroboros.cli.audio_daemon_reflex import probe_socket
        return await probe_socket(self._socket())

    def _do_spawn(self) -> Optional[int]:
        self._running_built = self._binary_built_at()
        self._running_sources = self._sources_built_from()
        if self._spawn is not None:
            self.proc = self._spawn()
        else:
            from backend.core.ouroboros.cli.audio_daemon_reflex import spawn_detached
            binary = self._binary or daemon_binary()
            if binary is None:
                return None
            argv = [str(binary), "run"] + (["--offline"] if self._offline else [])
            self.proc = spawn_detached(argv, cwd=repo_root(), env=daemon_env())
        return getattr(self.proc, "pid", None)

    def _sources_built_from(self) -> str:
        """The fingerprint of the sources the binary on disk was built from
        ('' when unknown, or when this supervisor does not build it)."""
        try:
            if self._built_from is not None:
                return str(self._built_from() or "")
            if not self._builds() or self._build is not None:
                return ""
            from backend.core import native_build
            return native_build.stamped(native_build.audio_daemon())
        except Exception:  # noqa: BLE001 -- unknown: nothing to roll back to
            return ""

    def _restored(self, sources: str) -> str:
        """The product built from *sources* put back from the build cache
        (``native_build.restore_from_cache``: every file checked against its
        digest); what was restored, or ''. NEVER raises."""
        if not sources:
            return ""
        try:
            if self._restore is not None:
                return str(self._restore(sources) or "")
            from backend.core import native_build
            return native_build.restore_from_cache(native_build.audio_daemon(), sources)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[AudioDaemon] the earlier jarvis-audiod could not be restored: %s", exc)
            return ""

    def _own_child_runs(self) -> bool:
        """Is the daemon this supervisor spawned still running?"""
        return self.proc is not None and self._exit_code() is None

    def _binary_built_at(self) -> Optional[float]:
        binary = self._binary or daemon_binary()
        try:
            return binary.stat().st_mtime if binary is not None else None
        except OSError:
            return None

    def _runnable(self) -> bool:
        """Is there a daemon to start now? A named binary only once it is on
        disk (a fresh clone names one it has not built yet); a caller's own
        spawner that names none starts its own."""
        binary = self._binary or daemon_binary()
        if binary is not None:
            return binary.is_file()
        return self._spawn is not None

    async def start(self) -> Decision:
        """Decide, then (if running) bring the daemon up in the background and
        keep it up. Returns at once with the decision."""
        d = await self.decide()
        if d.run and (self._task is None or self._task.done()):
            self._stopping = False
            await self.link.start()
            self._task = asyncio.ensure_future(self._supervise())
        return d

    async def _bring_up(self) -> bool:
        from backend.core.ouroboros.cli.audio_daemon_reflex import ensure_audio_daemon
        own = self._own_child_runs()
        ok, why = await ensure_audio_daemon(probe=self._probe_socket, spawn=self._do_spawn)
        # Answering on the socket is not another's daemon when this
        # supervisor's own still runs: a probe that missed under load
        # (2026-11-30: 281 loop stalls beside a 618 s compile) made JARVIS
        # "adopt" its own daemon, and an adopted daemon is never moved onto a
        # new build -- the rebuilt one never ran.
        self.adopted = why == "already_live" and not own
        if not ok:
            logger.warning("[AudioDaemon] daemon not up: %s", why)
        return ok

    def _exit_code(self) -> Optional[int]:
        return exit_code(self.proc)

    def _lock_mtime(self) -> Optional[float]:
        try:
            return models_lock_path().stat().st_mtime
        except OSError:
            return None

    def _builds(self) -> bool:
        """Does this supervisor build the daemon it starts? Not when the
        caller supplied the binary, the spawner, or JARVIS_AUDIOD_BINARY."""
        if self._build is not None:
            return True
        return (self._binary is None and self._spawn is None
                and not (os.environ.get("JARVIS_AUDIOD_BINARY") or "").strip())

    def _cannot_build(self) -> str:
        """Why the daemon cannot be built here ('' when it can)."""
        if not self._builds():
            return "this supervisor was given its binary"
        if self._build is not None:
            return ""
        from backend.core import native_build
        return native_build.can_build(native_build.audio_daemon())

    async def _ensure_built(self) -> bool:
        """Make the daemon's binary current (missing, or its Swift sources
        changed), run by :class:`BackgroundBuild` off the supervisor's path. A
        failed build leaves a previous binary to run. True when there is a
        binary to start."""
        if self._builds():
            try:
                if self._build is not None:
                    self.build_result = await self._build()
                else:
                    from backend.core import native_build
                    self.build_result = await native_build.ensure(native_build.audio_daemon())
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("[AudioDaemon] build check failed: %s", exc)
            result = self.build_result
            if result is not None and not getattr(result, "built", False) and getattr(result, "reason", "") != "current":
                logger.warning("[AudioDaemon] jarvis-audiod: %s", result.reason)
        return self._runnable()

    async def _supervise(self) -> None:
        self._building.begin()
        if not self._runnable():
            await self._building.wait()             # no binary to run meanwhile: the first build
        elif not self._building.finished:
            logger.info("[AudioDaemon] starting the jarvis-audiod that is there while it is made current")
        if not self._runnable():
            self.parked = "jarvis-audiod could not be built" + (
                f" ({self.build_result.reason})" if self.build_result is not None else "")
            self._parked_lock_mtime = self._lock_mtime()
            logger.error("[AudioDaemon] %s; the microphone has no daemon until that changes "
                         "(python -m backend.core.native_build jarvis-audiod)", self.parked)
        while not self._stopping:
            if self.parked:
                # A cause restarting cannot fix: wait for it to change.
                if self._lock_mtime() != self._parked_lock_mtime:
                    logger.info("[AudioDaemon] model store changed; trying again")
                    self.parked = ""
                else:
                    await asyncio.sleep(health_interval_s())
                    continue
            if not await self._probe_socket():
                if self._own_child_runs() and self.link.connected:
                    # Its own daemon runs, and the authenticated link to it is
                    # up: a probe that missed is load (a 0.5 s connect beside
                    # multi-second loop stalls), not a dead daemon -- nothing
                    # is restarted, nothing spawned beside it.
                    if not self._missed_while_running:
                        self._missed_while_running = True
                        logger.info("[AudioDaemon] its socket did not answer the probe while it runs (pid %s) and "
                                    "the link to it is up: asked again later", getattr(self.proc, "pid", None))
                    await asyncio.sleep(health_interval_s())
                    continue
                code = self._exit_code()
                if code is not None:
                    self.last_exit = code
                    if code in _PERMANENT:
                        self.parked = ("model weights missing (run scripts/voice/setup_audio_models.py)"
                                       if code == EXIT_CONFIG else "no audio device or microphone permission")
                        self._parked_lock_mtime = self._lock_mtime()
                        logger.warning("[AudioDaemon] exited %s: %s; not restarting until that changes",
                                       code, self.parked)
                        self.proc = None
                        continue
                self.parked = self._restarts.crash_looping()
                if self.parked:
                    self._parked_lock_mtime = self._lock_mtime()
                    logger.error("[AudioDaemon] %s; parked", self.parked)
                    continue
                await asyncio.sleep(self._restarts.delay_s(first=self.proc is None))
                self._restarts.started()
                if await self._bring_up():
                    self._restarts.came_up()
            else:
                self._missed_while_running = False             # it answers: a streak of misses ended
                if await self._move_to_new_build():
                    continue
            await asyncio.sleep(health_interval_s())

    async def _move_to_new_build(self) -> bool:
        """A newer jarvis-audiod has landed while this one runs: move onto it
        -- but only between conversations (``voice_session_active``: nobody is
        being heard, no command is running or speaking, no reply may follow),
        so a rebuild never cuts the user off. Only a daemon this supervisor
        started moves; an adopted one is not its to stop (and its own daemon
        is never "adopted": :meth:`_bring_up`).

        The new one is started here and KEPT only once it passes its
        handshake within ``audio_daemon_swap.handshake_s``: the link
        authenticated to it while it runs. Else it is stopped, the build the
        old one ran is restored from the build cache (by the sources it was
        built from, every file checked against its digest) and started
        again -- each step said. True when the old one was stopped."""
        if self.proc is None or self.adopted or not self._building.landed_since(self._running_built):
            return False
        busy = voice_session_active()
        if busy:
            if self._move_waits != busy:
                self._move_waits = busy
                logger.info("[AudioDaemon] a newer jarvis-audiod has landed; it starts when the voice session ends "
                            "(%s)", busy)
            return False
        try:
            handshake_s = swap_handshake_s()
        except Exception as exc:  # noqa: BLE001 -- not knowing how long to wait: no move
            if self._move_waits != "policy":
                logger.warning("[AudioDaemon] a newer jarvis-audiod has landed, and stays unused: %s", exc)
            self._move_waits = "policy"
            return False
        self._move_waits = ""
        previous = self._running_sources
        logger.info("[AudioDaemon] a newer jarvis-audiod has landed; moving onto it between conversations")
        await self._stop_own("a newer build")
        passed = await self._start_and_handshake(handshake_s)
        if passed:
            logger.info("[AudioDaemon] moved onto the newer jarvis-audiod (pid %s): it passed its handshake",
                        getattr(self.proc, "pid", None))
            return True
        logger.warning("[AudioDaemon] the newer jarvis-audiod did not pass its handshake within %.0f s (%s); "
                       "rolling back", handshake_s, self._why_not)
        await self._stop_own("it did not pass its handshake")
        restored = self._restored(previous)
        if not restored:
            logger.error("[AudioDaemon] no earlier jarvis-audiod to roll back to (nothing kept in the build cache "
                         "for the sources it was built from); the daemon is restarted on the new one")
            return True
        logger.warning("[AudioDaemon] rolled back to the earlier jarvis-audiod (%s)", restored)
        if await self._start_and_handshake(handshake_s):
            logger.info("[AudioDaemon] the earlier jarvis-audiod is back (pid %s)", getattr(self.proc, "pid", None))
        else:
            logger.error("[AudioDaemon] the earlier jarvis-audiod did not pass its handshake either (%s)",
                         self._why_not)
        return True

    async def _stop_own(self, why: str) -> None:
        """Stop the daemon this supervisor runs: asked over the link, then
        ended (``stop_process``)."""
        try:
            if self.link.connected:
                await self.link.shutdown_daemon(why)
        except Exception:  # noqa: BLE001 -- stopped below either way
            pass
        await stop_process(self.proc, grace_s=stop_grace_s(), asked=True)
        self.proc = None

    async def _start_and_handshake(self, budget_s: float) -> bool:
        """Start the binary on disk, and wait for its handshake: the link
        authenticated to it (a new connect, ``AudioDaemonLink`` -- hello,
        challenge, proof, configure) while the process still runs. Adaptive,
        never a fixed wait; the reason it failed is kept (``_why_not``)."""
        from backend.core.adaptive_poll import until

        stats = getattr(self.link, "stats", None)
        before = int(getattr(stats, "connects", 0) or 0)
        self._why_not = ""
        if not await self._bring_up():
            self._why_not = "it did not come up on its socket"
            return False

        async def attached() -> bool:
            if self._exit_code() is not None:
                return True                       # ended: no point waiting (judged below)
            return int(getattr(stats, "connects", 0) or 0) > before

        await until(attached, budget_s=budget_s, first_pause_s=0.05)
        code = self._exit_code()
        if code is not None:
            self._why_not = f"it exited {code}"
            return False
        if int(getattr(stats, "connects", 0) or 0) <= before:
            self._why_not = "the link never authenticated to it"
            return False
        return True

    async def stop(self) -> None:
        """Stop the daemon this supervisor runs (or adopted). NEVER raises."""
        self._stopping = True
        self._building.cancel()
        try:
            if self.link.connected:
                await self.link.shutdown_daemon("supervisor stopping")
        except Exception:  # noqa: BLE001
            pass
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        await stop_process(self.proc, grace_s=stop_grace_s(), asked=True)
        try:
            await self.link.close()
        except Exception:  # noqa: BLE001
            pass
        self.decision = Decision(False, "stopped", self.decision.role)

    def snapshot(self) -> dict:
        return {"decision": self.decision.__dict__, "pid": getattr(self.proc, "pid", None), "adopted": self.adopted,
                "restarts_in_window": len(self.restarts), "last_exit": self.last_exit, "parked": self.parked,
                "link": {"connected": self.link.connected, **self.link.stats.__dict__},
                # Includes the echo cut-off and whether it is calibrated or the
                # configured default (until `jarvis-audiod probe-echo` has run).
                "voice": _VOICE_LOOP.status() if _VOICE_LOOP is not None else None}


_SUPERVISOR: Optional[AudioDaemonSupervisor] = None


def get_audio_daemon() -> AudioDaemonSupervisor:
    global _SUPERVISOR
    if _SUPERVISOR is None:
        _SUPERVISOR = AudioDaemonSupervisor()
    return _SUPERVISOR


def reset_audio_daemon() -> None:
    """Testing seam."""
    global _SUPERVISOR, _VOICE_LOOP
    _SUPERVISOR = None
    _VOICE_LOOP = None
    _withdraw_host_surface()


def swap_handshake_s() -> float:
    """How long a newly started jarvis-audiod may take to pass its handshake
    when the supervisor moves onto a new build (``audio_daemon_swap.
    handshake_s`` in the policy). Raises when it is missing or not above 0:
    then no build is moved onto."""
    from backend.core import policy_file

    value = float((policy_file.section("audio_daemon_swap") or {})["handshake_s"])
    if not value > 0:
        raise ValueError("audio_daemon_swap.handshake_s must be above 0")
    return value


def voice_session_active() -> str:
    """Why a real-time voice session is under way on this host, or "": the
    Mac voice loop's own account (``VoiceLoop.session_active``). No voice
    loop -- the daemon is off, or this is not the Mac -- is no session.
    NEVER raises."""
    loop = _VOICE_LOOP
    if loop is None:
        return ""
    try:
        return str(loop.session_active() or "")
    except Exception as exc:  # noqa: BLE001 -- unknown is reported as a session: callers wait
        return f"unknown: {type(exc).__name__}"


def owns_microphone() -> bool:
    """Does the Mac audio daemon own this host's microphone? (The Python
    AudioBus must not open it then.) NEVER raises."""
    try:
        return _SUPERVISOR is not None and _SUPERVISOR.owns_microphone
    except Exception:  # noqa: BLE001
        return False


_VOICE_LOOP: Any = None
_TOPOLOGY_STOP: Optional[asyncio.Event] = None
_TOPOLOGY_TASK: Optional[asyncio.Task] = None


def voice_loop() -> Any:
    """The voice loop wired to the daemon this supervisor runs, or None."""
    return _VOICE_LOOP


def _register_host_surface(sup: "AudioDaemonSupervisor", loop: Any) -> None:
    """This daemon's voice loop is the host's ear and mouth
    (``backend.core.voice_surface``) for as long as the daemon owns the
    microphone and its link is up: a client on this machine is then its
    display, not a second ear. Asked each time, so a daemon that died owns
    nothing until it is back."""
    from backend.audio.mac_voice_loop import CLIENT
    from backend.core import voice_surface

    def live() -> bool:
        link = getattr(sup, "link", None)
        return bool(sup.owns_microphone and link is not None and getattr(link, "connected", False))

    voice_surface.register_host_surface(voice_surface.HostSurface(name=CLIENT, live=live, sink_for=loop.sink_for,
                                                                    said=loop.said))


def _withdraw_host_surface() -> None:
    try:
        from backend.core import voice_surface
        voice_surface.register_host_surface(None)
    except Exception:  # noqa: BLE001
        logger.debug("[AudioDaemon] host surface not withdrawn", exc_info=True)


async def supervisor_boot() -> AudioDaemonSupervisor:
    """The supervisor's boot hook. Returns at once; never raises.

    Also starts the host-topology watch (lanes and speech destination follow
    the Body/Engine link as it comes and goes) whatever the daemon's mode, and
    wires the daemon's events into the voice loop when the daemon runs."""
    global _VOICE_LOOP, _TOPOLOGY_STOP, _TOPOLOGY_TASK
    sup = get_audio_daemon()
    try:
        from backend.core.host_topology import get_host_topology
        if _TOPOLOGY_TASK is None or _TOPOLOGY_TASK.done():
            _TOPOLOGY_STOP = asyncio.Event()
            _TOPOLOGY_TASK = asyncio.ensure_future(get_host_topology().watch(_TOPOLOGY_STOP))
    except Exception as exc:  # noqa: BLE001
        logger.debug("[AudioDaemon] topology watch not started: %s", exc)
    try:
        d = await sup.start()
        if d.run and _VOICE_LOOP is None:
            from backend.audio.mac_voice_loop import install
            _VOICE_LOOP = install(sup.link)
            _register_host_surface(sup, _VOICE_LOOP)
            # Its turns are what a voice calibration session records: the
            # calibration key answers in this process's terminal from now on.
            from backend.voice_unlock.console_capture import install as install_capture_key
            install_capture_key()
            echo = _VOICE_LOOP.status()["echo"]
            logger.info("[AudioDaemon] voice loop attached; echo cut-off %.3f (%s: %s)",
                        echo["contamination_cutoff"], echo["basis"], echo["reason"])
    except Exception as exc:  # noqa: BLE001
        logger.warning("[AudioDaemon] boot hook failed: %s", exc)
    return sup


async def speak(text: str, *, request_id: str = "", timeout_s: Optional[float] = None) -> bool:
    """Say *text* with Daniel through the daemon, and wait until it has been
    heard (finished, stopped or dropped) -- for callers that hold a "mouth"
    lock across one utterance (``main.py``'s HUD voice). False when the daemon
    is not attached: the caller uses its own fallback. NEVER raises."""
    sup = _SUPERVISOR
    link = getattr(sup, "link", None)
    if link is None or not getattr(link, "connected", False):
        return False
    key = request_id or f"hud-{os.getpid()}-{time.monotonic_ns()}"
    done = asyncio.get_running_loop().create_future()

    def _ended(f: Any) -> None:
        if str(f.payload.get("request_id") or "") == key and not done.done():
            done.set_result(f.type)

    # Bounded by the line itself, as every line of speech is
    # (``speech_bound_s``): its render and its playback, each one step, so a
    # lost event cannot hold the caller's lock forever. Known BEFORE the line
    # is sent: a bound that cannot be read must not leave it said twice (the
    # caller's fallback after a False).
    try:
        if timeout_s is not None:
            bound = timeout_s
        else:
            from backend.core.supervisor.unified_voice_orchestrator import speech_bound_s
            bound = 2 * speech_bound_s(text=text)
    except Exception as exc:  # noqa: BLE001
        logger.debug("[AudioDaemon] the line's bound is unknown: %s", exc)
        return False
    for kind in ("speech_finished", "speech_stopped", "speech_dropped", "barge_in", "link_down"):
        link.on(kind, _ended)
    sent = False
    try:
        sent = bool(await link.speak(key, text))
        if not sent:
            return False
        try:
            await asyncio.wait_for(done, timeout=bound)
        except asyncio.TimeoutError:
            logger.info("[AudioDaemon] no end event for %s within %.1fs", key, bound)
        return True
    except Exception as exc:  # noqa: BLE001
        # Once sent, the daemon says it: True, or the caller would say it again.
        logger.debug("[AudioDaemon] speak failed%s: %s", " after it was sent" if sent else "", exc)
        return sent
    finally:
        for kind in ("speech_finished", "speech_stopped", "speech_dropped", "barge_in", "link_down"):
            link.off(kind, _ended)


async def supervisor_shutdown() -> None:
    """The supervisor's shutdown hook. NEVER raises."""
    if _TOPOLOGY_STOP is not None:
        _TOPOLOGY_STOP.set()
    try:
        # A calibration session ends with the voice loop it records: nothing kept.
        from backend.voice_unlock.console_capture import get_console_capture
        await asyncio.to_thread(get_console_capture().abort)
    except Exception as exc:  # noqa: BLE001
        logger.debug("[AudioDaemon] calibration not ended: %s", exc)
    if _SUPERVISOR is not None:
        try:
            await asyncio.wait_for(_SUPERVISOR.stop(), timeout=stop_grace_s() * 3 + 2)
        except Exception as exc:  # noqa: BLE001
            logger.debug("[AudioDaemon] shutdown hook: %s", exc)
    _withdraw_host_surface()


__all__ = ["AudioDaemonSupervisor", "Decision", "daemon_binary", "daemon_mode", "get_audio_daemon",
           "owns_microphone", "reset_audio_daemon", "speak", "supervisor_boot", "supervisor_shutdown",
           "voice_session_active",
           "voice_loop"]

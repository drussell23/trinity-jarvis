"""
sight_daemon - JARVIS's side of ``jarvis-sightd``, the process that owns the screen stream.

The Mac's screen used to be captured inside this process, beside the event
loop and everything that can stall or crash it. ``jarvis-sightd`` captures it
now; pictures come through the same shared-memory ring, and this module is how
JARVIS starts the daemon, asks it for streams and hears what became of them.

* :class:`SightDaemon` owns the process and the link to it. It is started when
  a stream is first asked for, is bound to this process (it ends when this
  process does, however that ends), and is started again only when the next
  stream is asked for, at the policy's pace.
* :class:`RemoteStream` is one stream, with the methods the native
  ``CaptureStream`` has: ``capture_scope`` decides and keeps its scope exactly
  as it does for a stream in this process. Its calls wait; make them off the
  event loop, as those of the native one.

There is one way to see the screen here. A stream that cannot be had says why
(:data:`REASONS`), and nothing else captures instead. When the user pressed
macOS's own stop control the stream ends as ``user_stopped``, which its
supervisor never answers by starting it again.

The link has its own thread. This process's main loop has been held for
seconds at a time, and the daemon presumes a silent JARVIS gone.

Every number is the policy's (``vision_loop.capture``); none is filled in here.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import itertools
import logging
import os
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Coroutine, Dict, List, Mapping, Optional, Tuple

from backend.core import capture_gate, owned_process
from backend.core.daemon_link import DaemonLink, Frame

if TYPE_CHECKING:
    from backend.vision.sight_events import SightEvents

logger = logging.getLogger("JARVIS.SightDaemon")

NAME = "jarvis-sightd"
SITE = "sight_daemon.stream"

#: The daemon's reasons (``SightReason``, Lifecycle.swift): the ring's own name
#: for how such a stream ended, and the reason in words.
REASONS: Dict[str, Tuple[str, str]] = {
    "TCC_PERMISSION_MISSING": ("permission_denied", "macOS has not given JARVIS permission to record the screen"),
    "USER_STOPPED": ("user_stopped", "the capture was stopped by the user"),
    "FILTER_EXCLUDED_ALL_WINDOWS": ("stopped_error", "no app that is running may be seen"),
    "STILL_SCREEN_NO_SEED": ("stopped_error", "macOS gave no picture of the screen in time"),
    "SCK_STREAM_ERROR": ("stopped_error", "macOS ended the capture with an error"),
    "RING_EPOCH_MISMATCH": ("stopped_error", "a picture came under a filter that was not confirmed"),
}
#: The states a stream is in once its newest filter is confirmed.
_CONFIRMED = frozenset({"STREAMING_SEEKING_SEED", "STREAMING_LIVE"})
_RUNNING = _CONFIRMED | {"STREAM_APPLYING"}
#: What the daemon's exit codes mean (main.swift).
_EXITS = {64: "it was started wrongly", 69: "it cannot serve its socket",
          75: "another JARVIS's sight daemon already serves", 78: "its channel key cannot be used"}


class Unavailable(RuntimeError):
    """The daemon cannot be had now (said why)."""


def setting(name: str) -> int:
    """The policy's ``vision_loop.capture.daemon.<name>``, a whole number.
    Raises RuntimeError when it is not declared: no stream starts."""
    from backend.vision.realtime.frame_pipeline import capture_setting

    return max(1, round(capture_setting("daemon", name)))


def _limits() -> Dict[str, int]:
    """How long a stream may stay without a picture (``SeedSettings``)."""
    from backend.vision.realtime.frame_pipeline import capture_setting

    return {name: round(capture_setting(name)) for name in ("seed_frame_timeout_ms", "post_filter_seed_delay_ms")}


class _LinkLimits:
    def reconnect_base_s(self) -> float: return setting("reconnect_base_ms") / 1000
    def reconnect_cap_s(self) -> float: return setting("reconnect_cap_ms") / 1000
    def handshake_timeout_s(self) -> float: return setting("handshake_timeout_ms") / 1000
    def heartbeat_s(self) -> float: return setting("heartbeat_ms") / 1000
    def max_frame_bytes(self) -> int: return setting("max_frame_bytes")


class SightLink(DaemonLink):
    protocol = "jarvis-sightd/1"
    title = "SightLink"


# ---------------------------------------------------------------------------
# The process
# ---------------------------------------------------------------------------


class SightDaemon:
    """Starts ``jarvis-sightd`` when a stream is asked for, and carries what
    each stream says and is told. Its methods may be called from any thread
    but its own."""

    def __init__(self, *, folder: Optional[Path] = None, binary: Optional[Path] = None, offline: bool = False) -> None:
        self._folder = folder
        self._binary = binary
        self._offline = offline
        self._guard = threading.Lock()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._launching: Optional[asyncio.Lock] = None
        self._link: Optional[SightLink] = None
        self._proc: Any = None
        self._streams: Dict[str, "RemoteStream"] = {}
        self._numbers = itertools.count(1)
        self._restarts = owned_process.RestartGovernor(
            lambda: setting("restart_base_ms") / 1000, lambda: setting("restart_cap_ms") / 1000,
            lambda: setting("crash_loop_limit"), lambda: setting("crash_loop_window_ms") / 1000)
        self.building = False

    @property
    def folder(self) -> Path:
        """The socket, the channel key and the rings' wake channels: a folder only this user can open."""
        if self._folder is None:
            from backend.core import state_dirs
            self._folder = Path(state_dirs.get().data_dir) / "sightd"
        return self._folder

    def status(self) -> Dict[str, Any]:
        state = "BUILD_IN_PROGRESS" if self.building else ("RUNNING" if self._alive() else "NOT_RUNNING")
        return {"state": state, "pid": getattr(self._proc, "pid", None), "streams": len(self._streams)}

    def _alive(self) -> bool:
        return self._proc is not None and owned_process.exit_code(self._proc) is None

    # -- its thread -------------------------------------------------------

    def _own_loop(self) -> asyncio.AbstractEventLoop:
        with self._guard:
            if self._loop is None:
                self._loop = asyncio.new_event_loop()
                threading.Thread(target=self._loop.run_forever, name="sight-link", daemon=True).start()
            return self._loop

    def _run(self, work: Coroutine[Any, Any, Any], limit_ms: Optional[int] = None) -> Any:
        """*work* on this daemon's thread, waited for."""
        done = asyncio.run_coroutine_threadsafe(work, self._own_loop())
        try:
            return done.result(None if limit_ms is None else limit_ms / 1000)
        except concurrent.futures.TimeoutError:
            done.cancel()
            raise Unavailable(f"{NAME} did not take a request within {limit_ms} ms") from None

    # -- up ---------------------------------------------------------------

    async def prepare(self) -> None:
        """The daemon built from this tree's sources and serving. Called on
        the caller's loop: a build is awaited there, everything else on this
        daemon's thread. Raises :class:`Unavailable`."""
        if self._binary is None:
            from backend.core import native_build
            self.building = True
            try:
                built = await native_build.ensure(native_build.sight_daemon())
            finally:
                self.building = False
            if not built.ok:
                raise Unavailable(f"{NAME} is not available: {built.reason}")
        await asyncio.to_thread(self.ensure)

    def ensure(self) -> None:
        """Serving, started when it is not. Raises :class:`Unavailable`."""
        self._run(self._up())

    async def _up(self) -> None:
        if self._launching is None:
            self._launching = asyncio.Lock()
        async with self._launching:
            if self._alive() and self._link is not None:
                if await self._link.wait_connected(setting("ready_timeout_ms") / 1000):
                    return
                logger.warning("[SightDaemon] it runs (pid %s) and does not answer: started again", self._proc.pid)
            await self._down()
            await self._launch()

    async def _launch(self) -> None:
        looping = self._restarts.crash_looping()
        if looping:
            raise Unavailable(f"{NAME} is not started again yet ({looping})")
        await asyncio.sleep(self._restarts.delay_s(first=not self._restarts.starts))
        self._restarts.started()
        self._proc = self._spawn()
        link = SightLink(_LinkLimits(), path=self.folder / "sightd.sock")
        link.on("*", self._heard)
        self._link = link
        await link.start()
        await self._served(link)
        self._restarts.came_up()
        logger.info("[SightDaemon] serving (pid %s)", self._proc.pid)

    def _spawn(self) -> Any:
        import subprocess

        from backend.core.process_identity import spawn_detached

        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            with open(self.folder / "sightd.log", "ab") as log:         # appended: a crash's last words are kept
                return spawn_detached(self._command(), env=owned_process.bound_to(), stdin=subprocess.DEVNULL,
                                      stdout=log, stderr=subprocess.STDOUT)
        except OSError as exc:
            raise Unavailable(f"{NAME} could not be started: {exc}") from None

    def _command(self) -> List[str]:
        binary = self._binary
        if binary is None:
            from backend.core import native_build
            binary = native_build.sight_daemon().product()
        if binary is None:
            raise Unavailable(f"{NAME} is not built")
        words = [str(binary), "run", "--dir", str(self.folder), "--parent", str(os.getpid())]
        for name in ("stale_after_ms", "exit_deadline_ms", "max_frame_bytes", "max_streams"):
            words += ["--" + name.replace("_", "-"), str(setting(name))]
        return words + (["--offline"] if self._offline else [])

    async def _served(self, link: SightLink) -> None:
        """Until the link has proved who it talks to, or the process ended, or the time is up."""
        from backend.core.adaptive_poll import until

        async def settled() -> bool:
            return link.connected or not self._alive()

        limit = setting("ready_timeout_ms")
        await until(settled, budget_s=limit / 1000, first_pause_s=0.01)
        if link.connected and self._alive():
            return
        code = owned_process.exit_code(self._proc)
        why = f"did not answer within {limit} ms ({link.stats.last_error or 'no socket'})" if code is None \
            else f"ended with {code}: {_EXITS.get(code, 'see ' + str(self.folder / 'sightd.log'))}"
        await self._down()
        raise Unavailable(f"{NAME} {why}")

    async def _down(self) -> None:
        link, self._link = self._link, None
        proc, self._proc = self._proc, None
        if link is not None:
            await link.close()
        self._lost()
        await owned_process.stop_process(proc, grace_s=setting("exit_deadline_ms") / 1000)

    def stop(self) -> None:
        """End the daemon, and with it every stream."""
        if self._loop is not None:
            self._run(self._down())

    # -- the streams' words -----------------------------------------------

    def adopt(self, stream: "RemoteStream", ring: str) -> str:
        """*stream* hears what is said under the id this returns (never given twice)."""
        name = f"{ring}#{next(self._numbers)}"
        self._streams[name] = stream
        return name

    def forget(self, name: str) -> None:
        self._streams.pop(name, None)

    def tell(self, name: str, request: str, body: Mapping[str, Any]) -> bool:
        """Send one request; False when nobody is there to take it."""
        async def send() -> bool:
            link = self._link
            return link is not None and await link.send({**body, "type": request, "id": name})
        try:
            return bool(self._run(send(), setting("reply_timeout_ms")))
        except (Unavailable, OSError) as exc:
            logger.warning("[SightDaemon] %s was not sent: %s", request, exc)
            return False

    def _heard(self, frame: Frame) -> None:
        if frame.type == "link_down":
            return self._lost()
        stream = self._streams.get(str(frame.payload.get("id")))
        if stream is not None:
            stream.heard(frame.payload)

    def _lost(self) -> None:
        """The daemon is gone, or took this JARVIS for gone: every stream it had is over."""
        for stream in list(self._streams.values()):
            stream.lost(f"{NAME} is gone")


# ---------------------------------------------------------------------------
# One stream
# ---------------------------------------------------------------------------


class RemoteStream:
    """One stream in the daemon, with the native ``CaptureStream``'s methods."""

    def __init__(self, daemon: SightDaemon, states: Mapping[str, int], window_id: int, config: Any,
                 events: Optional["SightEvents"] = None) -> None:
        capture_gate.may_capture(SITE)
        self._daemon = daemon
        self._states = states
        self._config = config
        self._events = events                          # who hears what changes on the screen; None: it is not told
        self._changed = threading.Condition()
        self._state = ""                               # the daemon's word for it ("" before the first)
        self._reason = ""                              # why it FAILED
        self._epoch = 0
        self._confirmed = 0                            # the change the daemon confirmed last
        self._asked = 0                                # the change asked for last
        self._answers: Dict[str, Mapping[str, Any]] = {}
        self._ended = ""                               # why nothing more will come ("" while it may)
        self._error = ""
        daemon.ensure()
        self._name = daemon.adopt(self, config.shm_name)
        self._open(int(window_id))

    def _open(self, window_id: int) -> None:
        from backend.vision import capture_scope

        plan = {"ring": self._config.shm_name, "window": window_id, "display": int(self._config.display_id),
                "fps": int(self._config.target_fps), "skip_idle_frames": bool(self._config.skip_idle_frames),
                "list_timeout_ms": int(self._config.content_timeout_ms),
                "change_timeout_ms": capture_scope.setting("update_timeout_ms"),
                "events": self._events.settings if self._events is not None else None}
        if not self._ask("open", plan, lambda: bool(self._state)):
            self._daemon.forget(self._name)
            raise Unavailable(f"the screen stream could not be opened: {self._error}")

    # -- hearing (the daemon's thread) ------------------------------------

    def heard(self, said: Mapping[str, Any]) -> None:
        kind = str(said.get("type"))
        if kind == "changes":
            if self._events is not None:
                self._events.heard(said)
            return
        if kind == "hidden_due":
            if self._events is not None:
                self._events.hidden_due()
            return
        with self._changed:
            if kind == "state":
                self._state, self._reason = str(said["state"]), str(said.get("reason") or "")
                self._epoch = int(said.get("epoch") or 0)
                self._confirmed = int(said.get("change") or 0)
            elif kind == "refused":
                self._answers[str(said.get("request"))] = said
            else:
                self._answers[kind] = said
            self._changed.notify_all()

    def lost(self, why: str) -> None:
        with self._changed:
            first, self._ended = not self._ended, self._ended or why
            self._changed.notify_all()
        if first and self._events is not None:
            self._events.ended(why)

    # -- asking -----------------------------------------------------------

    def _ask(self, request: str, body: Mapping[str, Any], done: Callable[[], bool], extra_ms: int = 0) -> bool:
        """Send *request* and wait until *done* (looked at whenever the daemon
        says something); False, with the reason kept, when it was refused, the
        stream ended, or *extra_ms* and the policy's reply time went by."""
        with self._changed:
            self._answers.pop(request, None)
        if not self._ended and not self._daemon.tell(self._name, request, body):
            self.lost(f"{NAME} does not take requests")
        limit = setting("reply_timeout_ms") + extra_ms
        with self._changed:
            self._changed.wait_for(lambda: bool(self._ended) or self._refusal(request) or done(), limit / 1000)
            if self._ended or self._refusal(request) or not done():
                self._error = self._ended or self._refusal(request) or f"no answer to {request} within {limit} ms"
                return False
            return True

    def _refusal(self, request: str) -> str:
        answer = self._answers.get(request)
        return str(answer.get("why")) if answer is not None and answer.get("type") == "refused" else ""

    def _change(self, request: str, body: Mapping[str, Any], extra_ms: int) -> bool:
        """A start or a change of the filter, until it is confirmed or the
        stream failed. Numbered: the word that an earlier one was confirmed may
        be on its way, and must not be taken for this one's."""
        self._asked += 1
        change = self._asked

        def settled() -> bool:
            return self._state == "FAILED" or (self._confirmed == change and self._state in _CONFIRMED)

        if not self._ask(request, {**body, "change": change}, settled, extra_ms):
            return False
        if self._state == "FAILED":
            self._error = REASONS.get(self._reason, ("", self._reason))[1]
            return False
        return True

    # -- the native stream's methods --------------------------------------

    def get_config(self) -> Any:
        return self._config

    def update_config(self, config: Any) -> None:
        """What :meth:`start` will start it under."""
        self._config = config

    def capturable_applications(self) -> List[Tuple[str, int]]:
        """``(bundle id, pid)`` of what runs and could be captured. Raises RuntimeError when macOS does not say."""
        answered = self._ask("applications", {}, lambda: "applications" in self._answers,
                             int(self._config.content_timeout_ms))
        found = self._answers["applications"].get("applications") if answered else None
        if found is None:
            raise RuntimeError(self._error if not answered else "macOS did not say which apps are running")
        return [(str(bundle), int(pid)) for bundle, pid in found]

    def start(self) -> bool:
        capture_gate.may_capture(SITE)
        body = {"scope": _scope(self._config.capture_scope, self._config.scope_except_windows), "limits": _limits()}
        return self._change("start", body, int(self._config.content_timeout_ms))

    def set_scope(self, applications: List[str], except_windows: List[int], timeout_ms: int) -> int:
        """The epoch of the new filter once it is confirmed; 0 when it is not (no picture is kept then)."""
        done = self._change("scope", {"scope": _scope(applications, except_windows)}, int(timeout_ms))
        return self._epoch if done else 0

    def quarantine(self) -> None:
        """Keep no picture until a later scope is confirmed. Does not wait for the daemon."""
        self._daemon.tell(self._name, "quarantine", {})

    def take_now(self) -> None:
        """Ask for a picture taken now, put in the ring with when it was asked for and when it came
        (``shm_frame_reader``). Does not wait for it, and wakes no reader."""
        capture_gate.may_capture(SITE)
        self._daemon.tell(self._name, "take_now", {})

    def hide(self, request: Mapping[str, Any]) -> bool:
        """The places whose content is held back from now on (``sight_events.hidden``). Does not wait for the
        daemon. False: it did not take the request, and goes on holding back what it does not know of."""
        return bool(self._daemon.tell(self._name, "hidden", request))

    def set_frame_rate(self, fps: int, timeout_ms: int) -> bool:
        answered = self._ask("rate", {"fps": int(fps)}, lambda: "rate" in self._answers, int(timeout_ms))
        return answered and bool(self._answers["rate"].get("taken"))

    def stop(self) -> None:
        """The end of it. Nothing is heard after."""
        if not self._ended:
            self._ask("stop", {}, lambda: "stopped" in self._answers)
        self._daemon.forget(self._name)
        self.lost("it was stopped")

    def is_active(self) -> bool:
        return not self._ended and self._state in _RUNNING

    def last_error(self) -> str:
        return self._error

    def stream_state(self) -> int:
        """How it stands, as the ring's own state (``ring_layout()["states"]``)."""
        if self._state == "FAILED":
            return self._states[REASONS.get(self._reason, ("stopped_error", ""))[0]]
        return self._states["active" if self.is_active() else "stopped" if not self._error else "stopped_error"]


def _scope(applications: List[str], except_windows: List[int]) -> Dict[str, Any]:
    return {"applications": list(applications), "except_windows": [int(w) for w in except_windows]}


class Capture:
    """What ``capture_scope.scoped_stream`` makes its streams of: the daemon,
    in the native extension's place."""

    def __init__(self, daemon: SightDaemon, extension: Any, events: Optional["SightEvents"] = None) -> None:
        self._daemon = daemon
        self._events = events
        self._states: Dict[str, int] = {str(k): int(v) for k, v in extension.ring_layout()["states"].items()}

    def CaptureStream(self, window_id: int, config: Any) -> RemoteStream:  # noqa: N802 -- the extension's own name
        return RemoteStream(self._daemon, self._states, window_id, config, self._events)


_DAEMON: Optional[SightDaemon] = None
_DAEMON_GUARD = threading.Lock()


def get_sight_daemon() -> SightDaemon:
    """This process's one."""
    global _DAEMON
    with _DAEMON_GUARD:
        if _DAEMON is None:
            _DAEMON = SightDaemon()
        return _DAEMON


__all__ = ["Capture", "REASONS", "RemoteStream", "SightDaemon", "SightLink", "Unavailable", "get_sight_daemon",
           "setting"]

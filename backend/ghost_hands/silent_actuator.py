"""
Silent Actuator -- async client for the CGEvent worker subprocess.

The one process that touches the desktop, asked by command (``request``):
Accessibility reads and presses, keystrokes, and pointer actions posted to
an app's own window -- never the user's cursor. A click, scroll or drag at
a screen position goes through ``backend.core.cursor_free`` (any screen) or
``ghost_mode.gated_click`` (JARVIS's display), not through a method here.

Usage::

    actuator = SilentActuator.get_instance()
    await actuator.start()
    await actuator.request({"cmd": "ax_view", "app": "Notes"})
    await actuator.key("return")
    await actuator.type_text("hello world")
    await actuator.stop()

All tunables are environment-variable driven.
"""
from __future__ import annotations

from backend.core.module_identity import unify as _unify_module_identity

# One module under both of its names (``backend.ghost_hands.x`` and, with
# backend/ on sys.path, ``ghost_hands.x``): loaded twice, the narration engine
# started twice, each with a voice of its own (2026-11-17 08:14).
_unify_module_identity(__name__)

import asyncio
import json
import logging
import os
import sys
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

_COMMAND_TIMEOUT_S = float(os.environ.get("ACTUATOR_COMMAND_TIMEOUT_S", "5.0"))
#: The key the request id travels under -- the worker's REQUEST_ID (never
#: "id": that is an element's id in ax_act, and was overwritten by it).
_REQUEST_ID = "_rid"
_WORKER_START_TIMEOUT_S = float(os.environ.get("ACTUATOR_START_TIMEOUT_S", "10.0"))



#: Worker commands that DO something to an app or the desktop (the rest only
#: read): keys and text, presses and menu items, clicks, scrolls and drags
#: addressed to a window, placing a window, starting or bringing an app
#: forward.
_ACTING = frozenset({"key", "type_unicode", "enter_text", "type", "ax_act", "pid_click", "point_click",
                     "point_scroll", "point_drag", "ax_place", "app_launch", "app_focus"})


def command_timeout_s() -> float:
    """How long one worker command is given to answer (``ACTUATOR_COMMAND_TIMEOUT_S``)."""
    return _COMMAND_TIMEOUT_S


def acts(cmd: Dict[str, Any]) -> bool:
    """Does *cmd* act (see :data:`_ACTING`)? ``ax_menu`` acts unless it only
    lists; ``ax_front`` acts when it brings the app forward."""
    name = str((cmd or {}).get("cmd") or "")
    if name == "ax_menu":
        return not cmd.get("list")
    if name == "ax_front":
        return bool(cmd.get("bring"))
    return name in _ACTING


class SilentActuator:
    """Async interface to the CGEvent worker subprocess.

    Capability-Namespace: touch
    Capability-Factory: get_instance

    Tags below are read by `capability_federation` via a static AST scan and by
    `capability_registry` at hydrate time. They are DOCSTRING tags rather than
    decorators on purpose: this module gains no import, and `ghost_hands` stays
    free of any dependency on `system_control`.
    """

    _instance: Optional["SilentActuator"] = None

    def __init__(self) -> None:
        #: The worker (a ``subprocess.Popen``) and its pipes as asyncio streams.
        self._proc: Any = None
        self._reader: Optional[asyncio.StreamReader] = None
        self._writer: Optional[asyncio.StreamWriter] = None
        self._lock = asyncio.Lock()
        self._started = False
        self._next_id = 0

    @classmethod
    def get_instance(cls) -> "SilentActuator":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> bool:
        """Start the CGEvent worker subprocess.

        Capability: session-start, release=stop_actuator, as=start_actuator

        A session in the most literal sense — this spawns a PROCESS. Leak the
        lease and you leak a pid, so the reaper is not a nicety here.

        `as=` because `GhostHandsOrchestrator.start` shares this name, and in a
        flat vocabulary one would silently shadow the other. Renamed at the
        declaration rather than in a table elsewhere, and the method keeps the
        name its twelve existing callers use.

        Started through ``worker_process`` (off the loop thread, its own
        process group, stderr to a log file, pipes attached to the loop).
        """
        if self._started and self._alive():
            return True

        worker_path = os.path.join(
            os.path.dirname(__file__), "cgevent_worker.py",
        )

        try:
            from backend.ghost_hands.worker_process import start_worker
            worker = await start_worker(worker_path, "cgevent-worker.log", spawn=self._spawn)
            self._proc, self._reader, self._writer = worker.proc, worker.reader, worker.writer

            # Wait for "ready" message
            ready_line = await asyncio.wait_for(
                self._reader.readline(),
                timeout=_WORKER_START_TIMEOUT_S,
            )
            ready = json.loads(ready_line.decode().strip())

            if ready.get("ok") and ready.get("status") == "ready":
                self._started = True
                logger.info(
                    "[SilentActuator] CGEvent worker started (pid=%s)",
                    ready.get("pid"),
                )
                return True
            else:
                logger.error("[SilentActuator] Worker failed to start: %s", ready)
                await self._kill_proc()
                return False

        except asyncio.TimeoutError:
            logger.error("[SilentActuator] Worker start timed out")
            await self._kill_proc()
            return False
        except Exception as exc:
            logger.error("[SilentActuator] Worker start error: %s", exc)
            await self._kill_proc()
            return False

    @staticmethod
    def _spawn(worker_path: str) -> Any:
        """Create the worker process (``worker_process.spawn_process``)."""
        from backend.ghost_hands.worker_process import spawn_process
        return spawn_process(worker_path, "cgevent-worker.log")

    async def stop(self) -> None:
        """Stop the worker subprocess.

        Capability: session-end, as=stop_actuator
        """
        await self._kill_proc()
        self._started = False

    def _alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    async def _kill_proc(self) -> None:
        proc, writer = self._proc, self._writer
        self._proc = self._reader = self._writer = None
        self._started = False
        from backend.ghost_hands.worker_process import end_worker
        await end_worker(proc, writer)

    async def _ensure_running(self) -> bool:
        """Ensure worker is alive, restart if needed."""
        if self._alive() and self._writer is not None:
            return True
        # A worker that was never started (the first command starts it
        # lazily) did not die: only one that ran and stopped is said so --
        # every boot's first command reported a death (2026-11-14 23:31).
        if self._proc is not None or self._started:
            logger.warning("[SilentActuator] Worker died, restarting...")
        self._started = False
        return await self.start()

    # ------------------------------------------------------------------
    # Command interface
    # ------------------------------------------------------------------

    async def request(self, cmd: Dict[str, Any], *, timeout: Optional[float] = None) -> Dict[str, Any]:
        """Send *cmd* to the worker and return ITS response (``{"ok": ...}``).
        Never raises (a stop of the caller does). *timeout* defaults to
        ``ACTUATOR_COMMAND_TIMEOUT_S``.

        A command that ACTS and was accepted is the running step's first
        act: every check before it has passed, so what the turn held back
        about the step is said now (``action_speech.acting``). A refused one
        releases nothing."""
        reply = await self._send_command(cmd, timeout=timeout)
        if acts(cmd) and reply.get("ok"):
            from backend.core import action_speech
            await action_speech.acting()
        return reply

    async def _send_command(self, cmd: Dict[str, Any], *, timeout: Optional[float] = None) -> Dict[str, Any]:
        """Send a command to the worker and return the response to IT.

        Each command carries an id the worker echoes: a line answering an
        earlier command (one that timed out) is never read as this one's
        answer. A command that times out leaves a worker that is still busy
        with it -- wedged in an app that stopped answering, or about to answer
        late -- so the worker is ended, and the next command starts a fresh one.
        """
        async with self._lock:
            if not await self._ensure_running():
                return {"ok": False, "error": "Worker not running"}

            self._next_id += 1
            request_id = self._next_id
            limit = _COMMAND_TIMEOUT_S if timeout is None else float(timeout)
            try:
                line = json.dumps({**cmd, _REQUEST_ID: request_id}) + "\n"
                self._writer.write(line.encode())
                await self._writer.drain()

                async def answer() -> Dict[str, Any]:
                    while True:
                        raw = await self._reader.readline()
                        if not raw:
                            raise ConnectionError("the worker closed its output")
                        reply = json.loads(raw.decode().strip())
                        if reply.get(_REQUEST_ID) == request_id:
                            reply.pop(_REQUEST_ID, None)
                            return reply
                        logger.debug("[SilentActuator] discarded a reply to an earlier command: %s",
                                     reply.get("id"))

                return await asyncio.wait_for(answer(), timeout=limit)

            except asyncio.TimeoutError:
                logger.error("[SilentActuator] Command timed out: %s -- ending the worker", cmd.get("cmd"))
                await self._kill_proc()
                return {"ok": False, "error": "timeout"}
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error("[SilentActuator] Command error: %s", exc)
                await self._kill_proc()
                return {"ok": False, "error": str(exc)}

    # ------------------------------------------------------------------
    # Public actions
    # ------------------------------------------------------------------

    async def key(self, name: str, modifiers: Optional[list] = None) -> bool:
        """Press a key by name (return, tab, escape, etc.), with *modifiers*
        held ("cmd", "shift", "option", "control")."""
        cmd: Dict[str, Any] = {"cmd": "key", "name": name}
        if modifiers:
            cmd["modifiers"] = list(modifiers)
        result = await self._send_command(cmd)
        if result.get("ok"):
            logger.info("[SilentActuator] KEY '%s'", name)
        else:
            logger.error("[SilentActuator] KEY failed: %s", result.get("error"))
        return result.get("ok", False)

    async def type_text(self, text: str) -> bool:
        """Type text via clipboard paste."""
        result = await self._send_command({"cmd": "type", "text": text})
        if result.get("ok"):
            logger.info("[SilentActuator] TYPE '%s'", text[:50])
        else:
            logger.error("[SilentActuator] TYPE failed: %s", result.get("error"))
        return result.get("ok", False)

    async def ping(self) -> bool:
        """Health check."""
        result = await self._send_command({"cmd": "ping"})
        return result.get("ok", False)

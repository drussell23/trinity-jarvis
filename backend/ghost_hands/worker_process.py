"""worker_process - a helper process of the kernel's, its pipes on the event loop.

The native-UI processes (``cgevent_worker``: acting on apps; ``desktop_watcher``:
watching them) keep the Objective-C bridge out of the kernel -- importing
AppKit/Quartz here risks a crash beside CoreAudio (``macos_helper.
lock_state_listener``) -- and they are started the same way:

* spawned on a worker thread, never the loop thread (forking a >1 GB kernel
  stalls it: ``core.bounded_subprocess``), in its own process group;
* stdout attached to the loop as a :class:`asyncio.StreamReader` (lines up
  to ``JARVIS_ACTUATOR_LINE_LIMIT``), stdin as a :class:`asyncio.StreamWriter`;
* stderr to a log file under ``JARVIS_WORKER_LOG_DIR`` -- a pipe nobody read
  filled and froze a worker mid-write;
* ended as a group (TERM, then KILL), bounded (``bounded_subprocess.
  reap_process_group``).
"""
from __future__ import annotations

from backend.core.module_identity import unify as _unify_module_identity

# One module under both of its names (``backend.ghost_hands.x`` and, with
# backend/ on sys.path, ``ghost_hands.x``): loaded twice, the narration engine
# started twice, each with a voice of its own (2026-11-17 08:14).
_unify_module_identity(__name__)

import asyncio
import os
import subprocess
import sys
from dataclasses import dataclass
from typing import Any, Optional

LOG_DIR_ENV = "JARVIS_WORKER_LOG_DIR"


def line_limit() -> int:
    """The longest line read from a worker (a view of an app is one line of JSON)."""
    try:
        return max(int(os.environ.get("JARVIS_ACTUATOR_LINE_LIMIT", "") or 8 * 1024 * 1024), 64 * 1024)
    except ValueError:
        return 8 * 1024 * 1024


@dataclass
class Worker:
    proc: Any                                   # subprocess.Popen
    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None


def spawn_process(script: str, log_name: str) -> Any:
    """Create the process (blocking: call it from a worker thread)."""
    # ``JARVIS_WORKER_LOG_DIR``, else this machine's log folder (the one place
    # it is named: ``host_platform.log_dir``).
    from backend.core.host_platform import log_dir as machine_log_dir

    log_dir = os.path.expanduser(os.environ.get(LOG_DIR_ENV) or str(machine_log_dir()))
    os.makedirs(log_dir, exist_ok=True)
    with open(os.path.join(log_dir, log_name), "ab") as errors:   # the child keeps its own descriptor
        return subprocess.Popen(
            [sys.executable, script],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors,
            start_new_session=True, bufsize=0,
        )


async def start_worker(script: str, log_name: str, *, spawn: Any = None) -> Worker:
    """Start *script* (a path) under this interpreter; its pipes on the loop.
    *spawn* replaces the process creation (``script -> Popen``) for a test."""
    proc = await asyncio.to_thread(spawn or (lambda s: spawn_process(s, log_name)), script)
    try:
        loop = asyncio.get_running_loop()
        reader = asyncio.StreamReader(limit=line_limit(), loop=loop)
        await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader, loop=loop), proc.stdout)
        transport, protocol = await loop.connect_write_pipe(
            lambda: asyncio.streams.FlowControlMixin(loop=loop), proc.stdin)
        return Worker(proc, reader, asyncio.StreamWriter(transport, protocol, reader, loop))
    except BaseException:
        await end_worker(proc, None)
        raise


async def end_worker(proc: Any, writer: Optional[asyncio.StreamWriter]) -> None:
    """End a worker's process group and close its pipe. Never raises."""
    if writer is not None:
        try:
            writer.close()
        except Exception:  # noqa: BLE001
            pass
    if proc is not None and proc.poll() is None:
        from backend.core.bounded_subprocess import reap_process_group
        await asyncio.to_thread(reap_process_group, proc)


__all__ = ["LOG_DIR_ENV", "Worker", "end_worker", "line_limit", "spawn_process", "start_worker"]

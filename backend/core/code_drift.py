"""code_drift - the kernel says when the code under it is no longer the code it runs.

The git hook (``live_checkout_guard``) refuses to move a live kernel's
checkout. It cannot see what moves no ref: ``git restore``, ``git stash``,
an editor saving a file, the hook switched off or overridden. So the kernel
watches for itself, and SAYS so -- it never restarts itself under a
conversation (a restart is the operator's, or a quiet moment's, call):

* the checkout's commit or branch differs from the one it started on
  (``kernel_runtime_identity.Identity.boot_sha`` / ``boot_branch_ref``),
  read from git's files (``git_head``: no process is spawned);
* a module it has LOADED changed on disk since it was loaded: its file's
  ``(st_mtime_ns, st_ino)`` differs (a write in place changes the first, a
  save by rename the second), or the file is gone.

When to look: when git's files change (``file_watch``: kqueue on HEAD, the
branch and packed-refs), and on a backstop interval (policy
``live_checkout.drift_backstop_s``) that also covers modules. Every look runs
off the event loop. Each DISTINCT state is said once -- a WARNING, and a
private record (:func:`path`) a status surface can show -- and a return to
the kernel's own code is said once too.

A module first seen at a later look is taken as loaded at that look: a file
edited before the kernel lazily imported it is new code the kernel really
runs, and nothing is claimed about it.

Python 3.9+, ``from __future__ import annotations``. NEVER raises from the
running monitor but for a cancellation.
"""
from __future__ import annotations

try:
    from backend.core import state_dirs as _sd
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs as _sd  # type: ignore[no-redef]

import asyncio
import logging
import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

NAME = "kernel_code_drift.json"
VERSION = 1
#: How many changed modules a record and a log line name.
_NAMED = 12

_DEFAULT_BACKSTOP_S = 30.0
_BACKSTOP_BOUNDS = (5.0, 3600.0)


def path() -> Path:
    return _sd.get().runtime_dir / NAME


def backstop_s() -> float:
    """Seconds between looks when no git file changed: env
    ``JARVIS_LIVE_CHECKOUT_DRIFT_BACKSTOP_S``, else policy
    ``live_checkout.drift_backstop_s``, else 30; clamped to [5, 3600]."""
    lo, hi = _BACKSTOP_BOUNDS
    declared = _DEFAULT_BACKSTOP_S
    try:
        from backend.core import policy_file
        raw = (policy_file.section("live_checkout") or {}).get("drift_backstop_s")
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            declared = float(raw)
    except Exception:  # noqa: BLE001 -- an unreadable policy leaves the default
        logger.debug("[CodeDrift] policy not read", exc_info=True)
    raw_env = (os.environ.get("JARVIS_LIVE_CHECKOUT_DRIFT_BACKSTOP_S") or "").strip()
    if raw_env:
        try:
            declared = float(raw_env)
        except ValueError:
            logger.warning("[CodeDrift] JARVIS_LIVE_CHECKOUT_DRIFT_BACKSTOP_S=%r is not a number", raw_env)
    return max(lo, min(hi, declared))


def watches_modules() -> bool:
    """Policy ``live_checkout.watch_loaded_modules`` (default true)."""
    try:
        from backend.core import policy_file
        return bool((policy_file.section("live_checkout") or {}).get("watch_loaded_modules", True))
    except Exception:  # noqa: BLE001
        return True


Stamp = Tuple[int, int]


def _stamp(file: str) -> Optional[Stamp]:
    try:
        info = os.stat(file)
    except OSError:
        return None
    return info.st_mtime_ns, info.st_ino


def module_files(modules: Optional[Iterable[Any]] = None) -> List[str]:
    """The ``__file__`` of every loaded module, as named. A COPY of
    ``sys.modules`` taken on the calling thread -- call it on the loop: it is
    quick (no system call), and the dict is never walked while another
    thread imports."""
    found: List[str] = []
    for module in (list(sys.modules.values()) if modules is None else modules):
        file = getattr(module, "__file__", None)
        if isinstance(file, str) and file:
            found.append(file)
    return found


def under(root: str, files: Iterable[str]) -> List[str]:
    """Those of *files* that live under the checkout *root*, resolved.
    Blocking (resolves links): off the loop."""
    prefix = os.path.join(os.path.realpath(root), "")
    return sorted({real for real in map(os.path.realpath, files) if real.startswith(prefix)})


@dataclass(frozen=True)
class Drift:
    """One look's finding."""
    head_sha: Optional[str]
    head_ref: Optional[str]
    head_error: str                      # why the head could not be read ("" when it was)
    changed: Tuple[str, ...]             # loaded modules changed or gone, relative to the checkout

    def key(self) -> Tuple[Any, ...]:
        return self.head_sha, self.head_ref, self.head_error, self.changed


@dataclass
class Monitor:
    """Watches one kernel's checkout (module docstring)."""
    identity: Any                                       # kernel_runtime_identity.Identity
    record: Optional[Path] = None                       # default: path()
    stamps: Dict[str, Stamp] = field(default_factory=dict)
    said_key: Optional[Tuple[Any, ...]] = None
    since: float = 0.0

    # -- one look (blocking: off the loop) ------------------------------------------------------------

    def look(self, files: Iterable[str]) -> Drift:
        """*files*: loaded modules' files as named (:func:`module_files`)."""
        from backend.core import git_head
        try:
            now = git_head.head(self.identity.git_dir)
            sha, ref, error = now.sha, now.ref, ""
        except git_head.GitHeadError as exc:
            sha, ref, error = None, None, str(exc)
        changed: List[str] = []
        for file in under(self.identity.checkout_root, files):
            stamp = _stamp(file)
            known = self.stamps.get(file)
            if known is None:
                if stamp is not None:
                    self.stamps[file] = stamp           # first seen: as loaded now
                continue
            if stamp != known:
                changed.append(os.path.relpath(file, self.identity.checkout_root))
        return Drift(sha, ref, error, tuple(sorted(changed)))

    def drifted(self, drift: Drift) -> bool:
        return bool(drift.head_error or drift.changed or drift.head_sha != self.identity.boot_sha
                    or drift.head_ref != self.identity.boot_branch_ref)

    def said(self, drift: Drift) -> str:
        from backend.core.git_head import Head
        runs = Head(self.identity.boot_sha, self.identity.boot_branch_ref).said()
        parts: List[str] = []
        if drift.head_error:
            parts.append(f"the checkout's commit cannot be read ({drift.head_error})")
        elif drift.head_sha != self.identity.boot_sha or drift.head_ref != self.identity.boot_branch_ref:
            parts.append(f"the checkout is now {Head(drift.head_sha, drift.head_ref).said()}")
        if drift.changed:
            named = ", ".join(drift.changed[:_NAMED]) + (" ..." if len(drift.changed) > _NAMED else "")
            parts.append(f"{len(drift.changed)} loaded module(s) changed on disk since loaded: {named}")
        return (f"this kernel runs {runs}, but " + "; ".join(parts) + ". Modules imported from now on "
                "may come from different code. Restart JARVIS when convenient; nothing is restarted.")

    def settle(self, drift: Drift, *, now: Optional[float] = None) -> Optional[str]:
        """Say *drift* if it is a state not yet said: returns what was said
        (logged and recorded), or None. Blocking (writes the record)."""
        from backend.core.kernel_runtime_identity import write_private_json
        key = drift.key() if self.drifted(drift) else None
        if key == self.said_key:
            return None
        where = self.record or path()
        now = time.time() if now is None else now
        if key is None:
            self.said_key = None
            try:
                where.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                logger.debug("[CodeDrift] record not removed", exc_info=True)
            said = "the checkout is back at the code this kernel runs"
            logger.info("[CodeDrift] %s", said)
            return said
        if self.said_key is None:
            self.since = now
        self.said_key = key
        said = self.said(drift)
        logger.warning("[CodeDrift] %s", said)
        try:
            write_private_json(where, {
                "v": VERSION, "pid": self.identity.pid, "run": self.identity.run,
                "boot_sha": self.identity.boot_sha, "boot_branch_ref": self.identity.boot_branch_ref,
                "head_sha": drift.head_sha, "head_ref": drift.head_ref, "head_error": drift.head_error,
                "changed": list(drift.changed[:_NAMED]), "changed_count": len(drift.changed),
                "said": said, "since": self.since, "at": now})
        except OSError:
            logger.debug("[CodeDrift] record not written", exc_info=True)
        return said

    # -- the running monitor --------------------------------------------------------------------------

    async def run(self, *, modules: Optional[Callable[[], List[str]]] = None) -> None:
        """Look now, then whenever git's files change or the backstop passes.
        Ends when cancelled.

        Each wait is one plain future, woken by whichever comes first: the
        watch's descriptor turning readable (the reader is then removed, so
        a readable kqueue does not call back on every loop pass until its
        events are taken) or the backstop timer. Cancelling it is immediate."""
        from backend.core import file_watch, git_head
        from backend.core.async_offload import call_off_loop
        loop = asyncio.get_running_loop()
        listed = modules or (lambda: module_files() if watches_modules() else [])
        watch: Any = None
        try:
            if file_watch.available():
                files = await call_off_loop(git_head.ref_files, self.identity.git_dir)
                watch = await call_off_loop(file_watch.FileWatch, files)
            else:
                logger.info("[CodeDrift] files cannot be watched here: the checkout is looked at every %.0f s",
                            backstop_s())
            while True:
                drift = await call_off_loop(self.look, listed())
                await call_off_loop(self.settle, drift)
                if await self._wait(loop, watch):
                    await call_off_loop(watch.drain)
                    files = await call_off_loop(git_head.ref_files, self.identity.git_dir)
                    await call_off_loop(watch.set_paths, files)   # HEAD may name another branch now
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.warning("[CodeDrift] no longer watched: a checkout moved under this kernel will not be said",
                           exc_info=True)
        finally:
            if watch is not None:
                watch.close()

    @staticmethod
    async def _wait(loop: asyncio.AbstractEventLoop, watch: Any) -> bool:
        """Until a git file may have changed (True) or the backstop passes
        (False)."""
        woken: "asyncio.Future[bool]" = loop.create_future()

        def wake(changed: bool) -> None:
            if not woken.done():
                woken.set_result(changed)
        timer = loop.call_later(backstop_s(), wake, False)
        if watch is not None:
            loop.add_reader(watch.fileno(), wake, True)
        try:
            return await woken
        finally:
            timer.cancel()
            if watch is not None:
                loop.remove_reader(watch.fileno())


_task: Optional["asyncio.Task[None]"] = None


def start(identity: Any) -> "asyncio.Task[None]":
    """Watch *identity*'s checkout for as long as this process runs (one
    monitor per process: a second call replaces the first). Call it on the
    running loop."""
    global _task
    if _task is not None and not _task.done():
        _task.cancel()
    _task = asyncio.get_running_loop().create_task(Monitor(identity).run(), name="code_drift")
    return _task


__all__ = ["Drift", "Monitor", "NAME", "VERSION", "backstop_s", "module_files", "path", "start", "under",
           "watches_modules"]

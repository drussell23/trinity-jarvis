"""frontend_rebuild -- rebuild the web frontend when its source changes; only when asked (kernel audit K3).

The kernel's hot-reload watcher ran in every session: every 10 s it hashed
about 10,600 files, and when a backend file changed its callback logged the
name and did nothing else. Its one effect was a frontend rebuild. This
module is that effect, alone:

* it runs only when a developer asks for it (``JARVIS_HOT_RELOAD=true``, with
  the kernel in dev mode);
* the system says when a source file changes (``file_watch``: kqueue); there
  is no timer and no walk of the repository. Each source file is watched
  (its directory too, so a new file is seen), and the count is bounded by
  policy;
* where kqueue is unavailable, or the sources exceed the bound, it says it
  is unavailable and stops; it never falls back to polling;
* a change waits ``settle_s`` (an editor saving several files), then the
  frontend is built with ``npm run build`` -- unless the React dev server is
  up, whose own hot module replacement already has the change;
* one watch lasts the task's life, re-pointed when a file is added or
  removed, so a change made during a build wakes the next one.

Bounds live in ``brain_selection_policy.yaml`` (``hot_reload``).
"""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("jarvis.frontend_rebuild")

SECTION = "hot_reload"
_SKIP_DIRS = {"node_modules", "build", "dist", ".git", "coverage"}
_ERROR_CHARS = 300


@dataclass(frozen=True)
class Settings:
    """The policy's bounds (``hot_reload``), validated."""
    sources: Tuple[str, ...]
    max_watched_files: int
    settle_s: float
    build_timeout_s: float
    dev_server_port: int


def parse(section: Dict[str, Any]) -> Optional[Settings]:
    """*section* as bounds; None when one is missing or out of range."""
    try:
        sources = section["sources"]
        numbers = [section[k] for k in ("max_watched_files", "settle_s", "build_timeout_s", "dev_server_port")]
    except (KeyError, TypeError):
        return None
    if not isinstance(sources, list) or not sources or not all(isinstance(s, str) and s for s in sources):
        return None
    if any(isinstance(n, bool) or not isinstance(n, (int, float)) or n <= 0 for n in numbers):
        return None
    if not all(isinstance(numbers[i], int) for i in (0, 3)) or numbers[3] > 65535:
        return None
    return Settings(tuple(sources), numbers[0], float(numbers[1]), float(numbers[2]), numbers[3])


def settings() -> Optional[Settings]:
    try:
        from backend.core import policy_file
        return parse(policy_file.section(SECTION))
    except Exception:  # noqa: BLE001 -- unreadable: hot reload is unavailable
        return None


def sources(frontend: Path, s: Settings) -> List[Path]:
    """Every file under the policy's source paths (a path may name a file),
    sorted. Filesystem work: call it off the event loop."""
    found: List[Path] = []
    for name in s.sources:
        root = frontend / name
        if root.is_file():
            found.append(root)
            continue
        for directory, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
            found.extend(Path(directory) / f for f in files)
    return sorted(found)


async def dev_server_running(port: int) -> bool:
    """Whether something accepts connections on localhost:*port* (1 s)."""
    try:
        _reader, writer = await asyncio.wait_for(asyncio.open_connection("localhost", port), timeout=1.0)
    except (OSError, asyncio.TimeoutError):
        return False
    writer.close()
    return True


async def build(frontend: Path, timeout_s: float) -> Tuple[bool, str]:
    """``npm run build`` in *frontend*: (succeeded, what to say)."""
    npm = shutil.which("npm")
    if npm is None:
        return False, "npm is not on PATH"
    process = await asyncio.create_subprocess_exec(
        npm, "run", "build", cwd=str(frontend), stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE, env={**os.environ, "CI": "true"})
    try:
        _out, err = await asyncio.wait_for(process.communicate(), timeout=timeout_s)
    except asyncio.TimeoutError:
        process.kill()
        await process.wait()
        return False, f"timed out after {timeout_s:.0f}s"
    if process.returncode == 0:
        return True, "built"
    return False, f"exit {process.returncode}: {(err or b'').decode(errors='replace').strip()[-_ERROR_CHARS:]}"


async def rebuild(frontend: Path, s: Settings) -> str:
    """One rebuild after a change; what happened."""
    if await dev_server_running(s.dev_server_port):
        outcome = f"the dev server on port {s.dev_server_port} has it (hot module replacement)"
    else:
        ok, said = await build(frontend, s.build_timeout_s)
        outcome = f"rebuilt: {said}" if ok else f"rebuild failed: {said}"
    (logger.info if "failed" not in outcome else logger.warning)("[FrontendRebuild] %s", outcome)
    return outcome


async def _after_change(frontend: Path, s: Settings, watch: Any, files: List[Path]) -> Optional[List[Path]]:
    """Settle, build, then point *watch* at the sources as they are now; the
    sources, or None when they now exceed the bound. What changes during the
    build stays queued on the watch and wakes the next one."""
    from backend.core.async_offload import call_off_loop
    await asyncio.sleep(s.settle_s)
    await call_off_loop(watch.drain)                    # what the settle saw, this build covers
    await rebuild(frontend, s)
    now = await call_off_loop(sources, frontend, s)
    if len(now) > s.max_watched_files:
        return None
    if now != files:
        await call_off_loop(watch.set_paths, now)
        logger.info("[FrontendRebuild] now watching %d source file(s)", len(now))
    return now


async def _serve(frontend: Path, s: Settings, files: List[Path]) -> str:
    """Rebuild after each change, over ONE watch for the task's life: a new or
    removed file re-points it (``set_paths``), so nothing between two builds
    is missed. Returns (having said why) when the sources exceed the bound."""
    from backend.core import file_watch
    from backend.core.async_offload import call_off_loop
    watch = await call_off_loop(file_watch.FileWatch, files)
    logger.info("[FrontendRebuild] armed: %d source file(s) watched", len(files))
    try:
        while True:
            await file_watch.wait_readable(watch)
            if not await call_off_loop(watch.drain):
                continue
            files = await _after_change(frontend, s, watch, files)
            if files is None:
                return _unavailable(f"the sources grew over max_watched_files ({s.max_watched_files})")
    finally:
        await file_watch.close_off_loop(watch)


def _unavailable(why: str) -> str:
    logger.warning("[FrontendRebuild] hot reload unavailable: %s", why)
    return f"unavailable: {why}"


async def watch(frontend: Path) -> str:
    """The hot-reload task: rebuild on each change, until cancelled. Returns
    (having said why) when hot reload cannot run here."""
    from backend.core import file_watch
    from backend.core.async_offload import call_off_loop
    s = settings()
    if s is None:
        return _unavailable(f"the policy's {SECTION} section does not hold")
    if not file_watch.available():
        return _unavailable("this system cannot be told of file changes (no kqueue); it is never polled")
    if not frontend.is_dir():
        return _unavailable(f"there is no frontend at {frontend}")
    files = await call_off_loop(sources, frontend, s)
    if len(files) > s.max_watched_files:
        return _unavailable(f"{len(files)} source files, over max_watched_files ({s.max_watched_files})")
    return await _serve(frontend, s, files)

"""Centralized .env bootstrap — the ONE config entry point.

Phase 0 (operator authorization 2026-07-19). Every process boundary
(unified_supervisor, backend.main, the ov thin-client daemon, the O+V
battle-test engine) calls :func:`load_env_once` at its highest bootstrap
point, BEFORE any heavy ML/vision module is instantiated (mandate 3 —
exactly once).

Strict precedence (mandate 2): a variable already in the real environment
(macOS shell, ``launchd`` plist, ``ov daemon --install``
EnvironmentVariables) ALWAYS wins over every file. The files provide
DEFAULTS, never override an explicit operator/launchd decision.

ONE LAYERING, NOT FOUR (2026-12-02). The repo-root ``.env`` is the
operator's file and is authoritative among files; the component overlays
(:data:`OVERLAYS`, ``backend/.env`` and ``.env.gcp``) only FILL names it
does not set. Four loaders used to disagree: the kernel let ``backend/.env``
override the root, ``backend.main`` let the root override everything
including the shell, and the O+V engine forced ``backend/.env``'s API keys
over the root's. A key retired from the root but left in ``backend/.env``
(Nov 15) therefore won in O+V and every Claude call answered 401, while the
kernel, by luck of import order, used the funded key. Now every process
sees the same value for every name, records where it came from
(:func:`source_of`), and names every file value that lost
(:func:`shadowed`) -- by name and file only, never by value.

Idempotent (a process-wide flag) so a second call from a re-entrant
boot path is a no-op; :func:`refresh` is the one deliberate re-read.
NEVER raises — a missing python-dotenv or a malformed file degrades to
"use the real environment as-is", it never blocks boot.
"""
from __future__ import annotations

import logging
import os
import threading
from pathlib import Path
from typing import Dict, Optional, Tuple

logger = logging.getLogger("Jarvis.EnvBootstrap")

_LOADED = False
_LOCK = threading.Lock()
#: The configuration file this process applied (None: none) -- part of what
#: it RUNS: a launch judges a running kernel or sibling stale when this file
#: changed after it started (backend.core.daemon_handover.code_identity).
_APPLIED: Tuple[Path, ...] = ()
# The variables the real environment set before any .env was applied: what
# no .env file may override, in this loader or any later one.
_EXPLICIT: Optional[frozenset] = None
#: Name -> the file that supplied its value (absolute path).
_SOURCES: Dict[str, str] = {}
#: Name -> the files whose differing value for it was NOT applied (absolute
#: paths), because the environment or an earlier layer already set it.
_SHADOWED: Dict[str, Tuple[str, ...]] = {}
#: The source label of a value the real environment set.
ENVIRONMENT = "environment"
#: The component overlays, relative to the repo root, in the order they
#: fill: each supplies only names the root ``.env`` and earlier overlays
#: leave unset. A process told to use one named file (``JARVIS_ENV_FILE``)
#: uses that file alone.
OVERLAYS: Tuple[str, ...] = ("backend/.env", ".env.gcp")


def explicit_environment() -> frozenset:
    """Names set by the real environment (shell, launcher, service manager)
    before this process applied any ``.env`` -- they always win."""
    return _EXPLICIT if _EXPLICIT is not None else frozenset(os.environ)


def _repo_root() -> Path:
    # backend/core/env_bootstrap.py → repo root is parents[2].
    return Path(__file__).resolve().parents[2]


def env_file_path() -> Path:
    """``JARVIS_ENV_FILE`` override, else the repo-root ``.env``."""
    override = os.environ.get("JARVIS_ENV_FILE", "").strip()
    if override:
        return Path(os.path.expanduser(override))
    return _repo_root() / ".env"


def layers(path: Optional[Path] = None) -> Tuple[Path, ...]:
    """The files this process configures from, most authoritative first:
    *path* alone, or ``JARVIS_ENV_FILE`` alone, else the repo-root ``.env``
    followed by :data:`OVERLAYS`. Missing files are included; they apply
    nothing."""
    if path is not None:
        return (Path(path),)
    if os.environ.get("JARVIS_ENV_FILE", "").strip():
        return (env_file_path(),)
    root = _repo_root()
    return (env_file_path(), *(root / overlay for overlay in OVERLAYS))


def loaded_config_files() -> list:
    """The configuration files this process applied (absolute paths): what a
    change to which means it no longer runs as configured."""
    return [str(p) for p in _APPLIED]


def source_of(name: str) -> str:
    """Where *name*'s value came from: :data:`ENVIRONMENT`, the absolute path
    of the file that supplied it, or ``""`` when it is unset or was set by
    the process itself after loading."""
    if name in explicit_environment() and name in os.environ:
        return ENVIRONMENT
    return _SOURCES.get(name, "")


def shadowed() -> Dict[str, Tuple[str, ...]]:
    """Name -> the files whose different value for it was not applied."""
    return dict(_SHADOWED)


def _resolve(files: Tuple[Path, ...], explicit: frozenset) -> Tuple[
        Dict[str, Tuple[str, str]], Dict[str, Tuple[str, ...]], Tuple[Path, ...]]:
    """(name -> (value, source file), name -> losing files, files read).
    The first layer to set a name wins; the real environment beats them all."""
    from dotenv import dotenv_values  # noqa: PLC0415

    chosen: Dict[str, Tuple[str, str]] = {}
    lost: Dict[str, Tuple[str, ...]] = {}
    read = []
    for file in files:
        if not file.is_file():
            continue
        where = str(file.resolve())
        read.append(file.resolve())
        for name, value in (dotenv_values(file) or {}).items():
            if not name or value is None:
                continue
            if name in explicit and name in os.environ:
                winner = os.environ[name]
            elif name in chosen:
                winner = chosen[name][0]
            else:
                chosen[name] = (value, where)
                continue
            if winner != value:
                lost[name] = lost.get(name, ()) + (where,)
    return chosen, lost, tuple(read)


def _say_shadowed(lost: Dict[str, Tuple[str, ...]]) -> None:
    if not lost:
        return
    by_file: Dict[str, list] = {}
    for name, files in sorted(lost.items()):
        for file in files:
            by_file.setdefault(file, []).append(name)
    for file, names in by_file.items():
        logger.warning("[env] %s sets %d name(s) to a value that is NOT used, because the "
                       "environment or a more authoritative file sets them: %s",
                       file, len(names), ", ".join(names))


def load_env_once(path: Optional[Path] = None) -> bool:
    """Apply the configuration :func:`layers` with real-environment
    precedence, EXACTLY once per process. Returns True when a file was
    applied (or already was). NEVER raises."""
    global _LOADED, _EXPLICIT
    with _LOCK:
        if _LOADED:
            return True
        _LOADED = True
        _EXPLICIT = frozenset(os.environ)
        try:
            return _apply_layers(path)
        finally:
            _apply_switches()


def _apply_switches() -> None:
    """What the policy switches off stays off whatever a file or the shell
    said (``cloud_switch``: the one switch for GCP). After every load."""
    _decided_by_switches({})


def _decided_by_switches(chosen: Dict[str, Tuple[str, str]]) -> Dict[str, Tuple[str, str]]:
    """*chosen* (what the files would set) without the names a policy switch
    decides: the switch applies its own value for those -- and names, once,
    who asked otherwise -- so no file sets them and no re-read flips them."""
    try:
        from . import cloud_switch
        cloud_switch.apply(offered=chosen)
        decided = cloud_switch.forced()
        return {name: found for name, found in chosen.items() if name not in decided}
    except Exception:  # noqa: BLE001
        logger.debug("[env] switches not applied", exc_info=True)
        return chosen


def _apply_layers(path: Optional[Path]) -> bool:
    """The body of :func:`load_env_once`, under its lock."""
    global _APPLIED
    try:
        files = layers(path)
        if not any(f.is_file() for f in files):
            logger.debug("[env] no .env at %s — using environment as-is", files[0])
            return False
        try:
            chosen, lost, read = _resolve(files, _EXPLICIT)
        except ImportError:
            logger.warning("[env] python-dotenv unavailable — %s NOT loaded; "
                           "using environment as-is", files[0])
            return False
        for name, (value, where) in _decided_by_switches(chosen).items():
            os.environ[name] = value
            _SOURCES[name] = where
        _SHADOWED.clear()
        _SHADOWED.update(lost)
        _APPLIED = read
        logger.info("[env] loaded %s (the environment wins; overlays fill only)",
                    ", ".join(str(f) for f in read))
        _say_shadowed(lost)
        return True
    except Exception:  # noqa: BLE001
        logger.debug("[env] load degraded", exc_info=True)
        return False


def refresh(path: Optional[Path] = None) -> Tuple[str, ...]:
    """Re-read the layers now and apply what changed, under the same
    precedence: a name the real environment set is never touched. The names
    whose value changed. For an operator who edits a file under a running
    process (a rotated key). NEVER raises."""
    global _APPLIED
    with _LOCK:
        try:
            chosen, lost, read = _resolve(layers(path), explicit_environment())
            changed = []
            for name, (value, where) in _decided_by_switches(chosen).items():
                if os.environ.get(name) != value:
                    os.environ[name] = value
                    changed.append(name)
                _SOURCES[name] = where
            _SHADOWED.clear()
            _SHADOWED.update(lost)
            _APPLIED = read
            if changed:
                logger.info("[env] re-read: %s changed", ", ".join(sorted(changed)))
            return tuple(sorted(changed))
        except Exception:  # noqa: BLE001
            logger.debug("[env] re-read degraded", exc_info=True)
            return ()


async def terminate_frontend_subprocess(
    process: object,
    *,
    graceful_timeout_s: float = 10.0,
    kill_timeout_s: float = 5.0,
) -> str:
    """Zombie-Process Prevention (mandate 2): gracefully terminate a
    frontend subprocess and AWAIT its closure before returning —
    guaranteeing port release. SIGTERM (process-group when possible) →
    bounded wait → SIGKILL escalation → bounded wait. Extracted here
    so the teardown contract is unit-provable without booting the
    supervisor. Returns the outcome (``terminated`` / ``killed`` /
    ``already_exited`` / ``none``). NEVER raises."""
    import asyncio  # noqa: PLC0415
    import signal  # noqa: PLC0415
    try:
        if process is None:
            return "none"
        if getattr(process, "returncode", None) is not None:
            return "already_exited"
        pid = getattr(process, "pid", None)
        # SIGTERM the whole group (npm + children) when we can.
        try:
            if pid is not None:
                os.killpg(os.getpgid(pid), signal.SIGTERM)
            else:
                process.terminate()
        except (ProcessLookupError, PermissionError, OSError):
            try:
                process.terminate()
            except Exception:  # noqa: BLE001
                pass
        try:
            await asyncio.wait_for(process.wait(), timeout=graceful_timeout_s)
            return "terminated"
        except asyncio.TimeoutError:
            pass
        # Escalate to SIGKILL.
        try:
            if pid is not None:
                os.killpg(os.getpgid(pid), signal.SIGKILL)
            else:
                process.kill()
        except (ProcessLookupError, PermissionError, OSError):
            try:
                process.kill()
            except Exception:  # noqa: BLE001
                pass
        try:
            await asyncio.wait_for(process.wait(), timeout=kill_timeout_s)
        except asyncio.TimeoutError:
            pass
        return "killed"
    except Exception:  # noqa: BLE001
        return "none"


_TRUTHY = ("1", "true", "yes", "on")
_FALSY = ("0", "false", "no", "off")


def presents_ui(argv: Optional[list] = None) -> bool:
    """Whether this boot shows the operator a UI.

    A kernel is either a SERVICE -- ``JARVIS_SERVICE_MODE`` (what ``trinity
    up`` and the converged headless app declare) or ``--headless`` -- or it
    is an interactive boot at a desk. One answer, because what follows from
    it must not disagree: which face the boot shows (``backend.core.ui_face``:
    the native HUD, the loading page and the web app it loads toward).

    They did disagree (2026-11-11): the loading page followed
    ``JARVIS_SERVICE_MODE`` and the frontend followed
    ``JARVIS_FRONTEND_AUTOLAUNCH``, default off. So an interactive boot
    opened a loading page, ran it to 100 %, and had no app to hand over to.
    NEVER raises."""
    try:
        if (os.environ.get("JARVIS_SERVICE_MODE") or "").strip().lower() in _TRUTHY:
            return False
        import sys
        return "--headless" not in ((sys.argv if argv is None else argv) or ())
    except Exception:  # noqa: BLE001
        return True


def frontend_autolaunch_enabled() -> bool:
    """Whether this kernel starts the React frontend.

    ``JARVIS_FRONTEND_AUTOLAUNCH`` is the operator's word when it is set,
    either way (a service that wants the app; a desk that does not -- the dev
    server costs memory a small machine may not have). Unset, it follows the
    face this boot shows (``backend.core.ui_face``): the web app is started
    when it is a face -- chosen, or standing in for a native HUD that cannot
    be shown -- and not when the native HUD is the face, or for a service,
    which shows none. NEVER raises."""
    raw = (os.environ.get("JARVIS_FRONTEND_AUTOLAUNCH") or "").strip().lower()
    if raw in _TRUTHY:
        return True
    if raw in _FALSY:
        return False
    try:
        from backend.core.ui_face import web_face
        return web_face()
    except Exception:  # noqa: BLE001
        return presents_ui()


def frontend_optional() -> bool:
    """Whether the loading page may complete without the React frontend.

    One answer from the same authority that decides whether the frontend is
    launched at all: when :func:`frontend_autolaunch_enabled` is off, the
    kernel never starts it, so a page told the frontend is REQUIRED waits for
    something that cannot arrive (2026-11-08: "Still waiting for frontend…"
    at 95 % while the kernel ran API-only). ``FRONTEND_OPTIONAL=true`` still
    makes it optional when the frontend is launched. NEVER raises."""
    explicit = os.environ.get("FRONTEND_OPTIONAL", "").strip().lower() in ("1", "true", "yes", "on")
    return explicit or not frontend_autolaunch_enabled()


__all__ = [
    "env_file_path",
    "frontend_autolaunch_enabled",
    "frontend_optional",
    "load_env_once",
    "presents_ui",
]

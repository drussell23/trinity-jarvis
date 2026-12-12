"""Kernel-confined execution for the two RCE vectors (``bash``, ``run_tests``).

Dual first-class kernel backends (policy-driven, fail-closed):
  * **macOS Seatbelt (``seatbelt``)** — XNU Mandatory Access Control via
    ``/usr/bin/sandbox-exec`` (:mod:`seatbelt_sandbox`). Zero 2-4 GB resident
    Docker VM footprint on 16 GB Apple Silicon hosts, native support for Darwin
    frameworks (``pyobjc``, ``Quartz``, ``ScreenCaptureKit``, ``CoreAudio``),
    ``(deny default)``, read-only rootfs, ``(deny network*)``,
    ``(deny appleevent-send)``, masked credentials/``.env``, scrubbed env.
  * **Hardened Container (``container``)** — Linux namespace/seccomp/cap-drop
    via :mod:`container_sandbox` (``--network none --cap-drop ALL --read-only
    --rm``). Default on Linux and selectable on macOS for Linux-only targets or
    explicit ``docker_run`` callers.

Fail-closed invariant:
  If ``JARVIS_RUNTIME_SANDBOX_ENABLED`` is false, OR the resolved kernel backend
  reports ``DISABLED``, ``SPAWN_FAILED``, or ``POLICY_VIOLATION``, execution is
  **DENIED** — it NEVER falls through to unsandboxed host execution, and an
  explicitly requested backend NEVER silently downgrades to another backend.
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any, Iterable, List, Optional, Sequence

from backend.core.ouroboros.governance.runtime_sandbox import (
    ContainmentBreach,
    detect_platform,
    runtime_sandbox_enabled,
)
from backend.core.ouroboros.governance.seatbelt_sandbox import (
    build_scrubbed_env,
    build_seatbelt_profile,
    run_bash_in_seatbelt,
    run_pytest_in_seatbelt,
    sandbox_policy,
    seatbelt_available,
    seatbelt_guarantees,
)

logger = logging.getLogger(__name__)

_ENV_BACKEND = "JARVIS_RUNTIME_SANDBOX_BACKEND"
_DENY_BREACHES = (
    ContainmentBreach.DISABLED,
    ContainmentBreach.SPAWN_FAILED,
    ContainmentBreach.POLICY_VIOLATION,
)


@dataclass(frozen=True)
class SandboxResult:
    """Outcome of a sandboxed execution attempt.

    ``denied=True`` signals that the sandbox was unavailable/disabled and the
    command was NOT executed (fail-closed). ``ok=True`` only when the command
    ran inside a kernel-enforced sandbox and exited 0.
    """

    ok: bool
    stdout: str
    stderr: str
    returncode: Optional[int]
    denied: bool
    reason: str


def _targets_require_linux(targets: Sequence[str], markers: Sequence[str]) -> bool:
    if not targets or not markers:
        return False
    norm_markers = tuple(m.lower() for m in markers if m)
    for target in targets:
        low = str(target).replace("\\", "/").lower()
        if any(marker in low for marker in norm_markers):
            return True
    return False


def resolve_sandbox_backend(
    *,
    targets: Sequence[str] = (),
    docker_run: Any = None,
    seatbelt_run: Any = None,
    backend: Optional[str] = None,
) -> str:
    """Resolve the active kernel sandbox backend (``seatbelt`` | ``container`` | ``none``).

    Precedence:
      1. Explicit caller injection (``docker_run`` → ``container``,
         ``seatbelt_run`` → ``seatbelt``).
      2. Explicit ``backend`` arg or ``JARVIS_RUNTIME_SANDBOX_BACKEND`` env
         (``seatbelt`` | ``container`` | ``auto``; legacy ``local`` aliases ``seatbelt``
         on Darwin and ``none`` elsewhere, never unsandboxed).
      3. Policy ``runtime_sandbox.backend`` (default ``auto``):
         - Darwin → ``container`` for Linux-marked targets, else ``seatbelt`` if
           available, else ``container``;
         - Linux → ``container``;
         - Other → ``none`` (fail-closed).
    """
    if docker_run is not None:
        return "container"
    if seatbelt_run is not None:
        return "seatbelt"

    pol = sandbox_policy()
    raw = (
        backend
        if backend is not None
        else (os.environ.get(_ENV_BACKEND, "") or str(pol.get("backend") or "auto"))
    ).strip().lower()

    plat = detect_platform()
    if raw == "container":
        return "container"
    if raw in ("seatbelt", "local"):
        return "seatbelt" if plat == "darwin" else "none"
    if raw not in ("", "auto"):
        return "none"

    if plat == "darwin":
        if _targets_require_linux(targets, pol.get("linux_only_markers") or ()):
            return "container"
        if seatbelt_available():
            return "seatbelt"
        return "container"
    if plat == "linux":
        return "container"
    return "none"


def _to_sandbox_result(res: Any, *, vector: str, backend_name: str) -> SandboxResult:
    breach = getattr(res, "breach", ContainmentBreach.SPAWN_FAILED)
    stdout = getattr(res, "stdout", "") or ""
    stderr = getattr(res, "stderr", "") or ""
    diagnostic = getattr(res, "diagnostic", "") or ""
    if breach in _DENY_BREACHES:
        logger.warning(
            "[SandboxExec] %s DENIED via %s — sandbox unavailable (%s); fail-closed",
            vector,
            backend_name,
            breach,
        )
        return SandboxResult(
            ok=False,
            stdout=stdout,
            stderr=stderr or diagnostic,
            returncode=None,
            denied=True,
            reason=f"sandbox_unavailable:{breach}",
        )

    ok = bool(getattr(res, "ok", False))
    effective_stderr = stderr if stderr else ("" if ok and stdout else diagnostic)
    return SandboxResult(
        ok=ok,
        stdout=stdout,
        stderr=effective_stderr,
        returncode=getattr(res, "returncode", None),
        denied=False,
        reason="",
    )


async def sandbox_run_bash(
    command: str,
    *,
    worktree: str,
    docker_run: Any = None,
    seatbelt_run: Any = None,
    backend: Optional[str] = None,
    on_output: Any = None,
) -> SandboxResult:
    """Run ``command`` read-only inside Seatbelt (Darwin) or Docker (Linux/injected)."""
    if not runtime_sandbox_enabled():
        return SandboxResult(
            ok=False,
            stdout="",
            stderr="disabled via JARVIS_RUNTIME_SANDBOX_ENABLED=false",
            returncode=None,
            denied=True,
            reason=f"sandbox_unavailable:{ContainmentBreach.DISABLED}",
        )

    chosen = resolve_sandbox_backend(
        targets=(),
        docker_run=docker_run,
        seatbelt_run=seatbelt_run,
        backend=backend,
    )
    if chosen == "seatbelt":
        res = await run_bash_in_seatbelt(
            command,
            worktree=worktree,
            read_only=True,
            on_output=on_output,
            seatbelt_run=seatbelt_run,
        )
        return _to_sandbox_result(res, vector="bash", backend_name="seatbelt")

    if chosen == "container":
        from backend.core.ouroboros.governance.container_sandbox import run_in_container

        res = await run_in_container(
            command,
            worktree=worktree,
            docker_run=docker_run,
            read_only=True,
            on_output=on_output,
        )
        return _to_sandbox_result(res, vector="bash", backend_name="container")

    logger.warning("[SandboxExec] bash DENIED — no supported kernel sandbox backend (%r)", chosen)
    return SandboxResult(
        ok=False,
        stdout="",
        stderr=f"no kernel sandbox backend available for platform={detect_platform()}",
        returncode=None,
        denied=True,
        reason=f"sandbox_unavailable:{ContainmentBreach.SPAWN_FAILED}",
    )


async def sandbox_run_tests(
    test_targets: List[str],
    *,
    worktree: str,
    docker_run: Any = None,
    seatbelt_run: Any = None,
    backend: Optional[str] = None,
    read_only: bool = False,
    on_output: Any = None,
) -> SandboxResult:
    """Run ``pytest`` against ``test_targets`` with full stdout/stderr capture."""
    if not runtime_sandbox_enabled():
        return SandboxResult(
            ok=False,
            stdout="",
            stderr="disabled via JARVIS_RUNTIME_SANDBOX_ENABLED=false",
            returncode=None,
            denied=True,
            reason=f"sandbox_unavailable:{ContainmentBreach.DISABLED}",
        )

    targets: List[str] = [str(t) for t in (test_targets or ())]
    chosen = resolve_sandbox_backend(
        targets=targets,
        docker_run=docker_run,
        seatbelt_run=seatbelt_run,
        backend=backend,
    )
    if chosen == "seatbelt":
        res = await run_pytest_in_seatbelt(
            targets,
            worktree=worktree,
            read_only=read_only,
            on_output=on_output,
            seatbelt_run=seatbelt_run,
        )
        return _to_sandbox_result(res, vector="run_tests", backend_name="seatbelt")

    if chosen == "container":
        from backend.core.ouroboros.governance.container_sandbox import run_pytest_in_container

        res = await run_pytest_in_container(
            targets,
            worktree=worktree,
            docker_run=docker_run,
            on_output=on_output,
        )
        return _to_sandbox_result(res, vector="run_tests", backend_name="container")

    logger.warning("[SandboxExec] run_tests DENIED — no supported kernel sandbox backend (%r)", chosen)
    return SandboxResult(
        ok=False,
        stdout="",
        stderr=f"no kernel sandbox backend available for platform={detect_platform()}",
        returncode=None,
        denied=True,
        reason=f"sandbox_unavailable:{ContainmentBreach.SPAWN_FAILED}",
    )


__all__ = [
    "SandboxResult",
    "build_scrubbed_env",
    "build_seatbelt_profile",
    "resolve_sandbox_backend",
    "run_bash_in_seatbelt",
    "run_pytest_in_seatbelt",
    "sandbox_policy",
    "sandbox_run_bash",
    "sandbox_run_tests",
    "seatbelt_available",
    "seatbelt_guarantees",
]

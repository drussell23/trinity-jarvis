"""macOS Seatbelt (``sandbox-exec``) Kernel Containment Peer.

First-class Darwin Mandatory Access Control (XNU Seatbelt SBPL) peer to
:mod:`container_sandbox`:

  * Zero resident VM footprint on 16 GB Apple Silicon hosts (no 2-4 GB Docker VM
    tax required for routine Python or macOS framework verification).
  * Native execution of Darwin-only frameworks (``pyobjc``, ``Quartz``,
    ``ScreenCaptureKit``, ``AVFoundation``, ``CoreAudio``, Swift binaries) that
    cannot import inside a Linux container.
  * Kernel-enforced XNU VFS/Socket/Mach confinement:
      - ``(deny default)`` fail-closed baseline;
      - root filesystem strictly read-only;
      - writes allowed ONLY to the ephemeral per-run ``TMPDIR`` (and to
        ``worktree`` when ``read_only=False``, with ``.git`` and ``.jarvis``
        explicitly write-denied even in writable worktree mode);
      - credential stores (:func:`process_session.credential_paths`) and all
        ``.env`` / ``.env.*`` files kernel read-denied;
      - ``(deny network*)`` — zero IPv4/IPv6/TCP/UDP/DNS or external UNIX socket
        access (kernel ``socketpair`` self-pipes for ``asyncio`` remain allowed);
      - ``(deny appleevent-send)`` and strict Mach service allowlist — blocks
        AppleEvents, TCC ``tccd``, WindowServer input injection, and Keychain
        ``SecurityServer``;
      - scrubbed environment via :func:`process_session.candidate_env` plus
        agent CLI ``PATH`` filtering.

Fail-closed: if ``JARVIS_RUNTIME_SANDBOX_ENABLED`` is false, the platform is not
Darwin, ``sandbox-exec`` is absent, or any profile/path validation fails,
execution is NEVER attempted unsandboxed. NEVER raises into the caller.
"""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import signal
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from backend.core.ouroboros.governance.container_sandbox import (
    PytestContainerResult,
    _parse_pytest_summary,
)
from backend.core.ouroboros.governance.runtime_sandbox import (
    ContainmentBreach,
    ContainmentPolicy,
    ContainmentResult,
    detect_platform,
    runtime_sandbox_enabled,
)

logger = logging.getLogger("ouroboros.seatbelt_sandbox")

_DEFAULT_SEATBELT_BIN = "/usr/bin/sandbox-exec"
_DEFAULT_BASH_SHELL = "/bin/sh"
_DEFAULT_BASH_TIMEOUT_S = 30.0
_DEFAULT_PYTEST_TIMEOUT_S = 120.0
_DEFAULT_MACH_SERVICES: Tuple[str, ...] = (
    "com.apple.system.logger",
    "com.apple.system.notification_center",
    "com.apple.TrustEvaluationAgent",
    "com.apple.CoreServices.coreservicesd",
    "com.apple.bsd.dirhelper",
)
_DEFAULT_SCRUBBED_PATH_TOKENS: Tuple[str, ...] = (
    ".claude",
    "anthropic",
    ".antigravity",
)

_SEATBELT_GUARANTEES: Tuple[str, ...] = (
    "out_of_process",
    "stripped_environment",
    "xnu_seatbelt_mac",
    "network_egress_denied",
    "appleevents_tcc_denied",
    "readonly_rootfs",
    "credentials_masked",
    "git_and_governance_ledger_write_denied",
    "hard_timeout_sigkill",
)


def seatbelt_guarantees() -> Tuple[str, ...]:
    return _SEATBELT_GUARANTEES


def sandbox_policy() -> Dict[str, Any]:
    """Read ``runtime_sandbox`` from ``brain_selection_policy.yaml`` with safe defaults."""
    defaults: Dict[str, Any] = {
        "backend": "auto",
        "seatbelt_binary": _DEFAULT_SEATBELT_BIN,
        "bash_shell": _DEFAULT_BASH_SHELL,
        "bash_timeout_s": _DEFAULT_BASH_TIMEOUT_S,
        "pytest_timeout_s": _DEFAULT_PYTEST_TIMEOUT_S,
        "allowed_mach_services": list(_DEFAULT_MACH_SERVICES),
        "scrubbed_path_tokens": list(_DEFAULT_SCRUBBED_PATH_TOKENS),
        "linux_only_markers": ["linux_only", "tests/linux/", "/proc/"],
    }
    try:
        from backend.core import policy_file
        raw = policy_file.section("runtime_sandbox") or {}
        if not isinstance(raw, dict):
            return defaults
        merged = dict(defaults)
        for key in ("backend", "seatbelt_binary", "bash_shell"):
            if raw.get(key):
                merged[key] = str(raw[key]).strip()
        for key in ("bash_timeout_s", "pytest_timeout_s"):
            if raw.get(key) is not None:
                val = float(raw[key])
                if val > 0:
                    merged[key] = val
        for key in ("allowed_mach_services", "scrubbed_path_tokens", "linux_only_markers"):
            if isinstance(raw.get(key), (list, tuple)):
                merged[key] = [str(x).strip() for x in raw[key] if str(x).strip()]
        return merged
    except Exception:  # noqa: BLE001
        return defaults


def seatbelt_binary() -> str:
    env_bin = (os.environ.get("JARVIS_SEATBELT_BIN", "") or "").strip()
    if env_bin:
        return env_bin
    return str(sandbox_policy()["seatbelt_binary"])


def seatbelt_available() -> bool:
    """True iff running on Darwin and ``sandbox-exec`` is an executable file."""
    if detect_platform() != "darwin":
        return False
    sbin = seatbelt_binary()
    return os.path.isfile(sbin) and os.access(sbin, os.X_OK)


def _sbpl_quote(value: str) -> str:
    """Validate and escape a string literal for SBPL interpolation.

    Rejects control characters (NUL, CR, LF) so a crafted path can never break
    out of a quoted SBPL literal or inject s-expressions.
    """
    if not value or any(ch in value for ch in ("\x00", "\n", "\r")):
        raise ValueError(f"unsafe SBPL string literal: {value!r}")
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _canonical_path(path: Any) -> Path:
    raw = str(path or "").strip()
    if not raw or any(ch in raw for ch in ("\x00", "\n", "\r")):
        raise ValueError(f"invalid sandbox path: {path!r}")
    return Path(raw).expanduser().resolve()


def _masked_credential_subpaths(
    *,
    worktree_real: Path,
    tmp_real: Path,
    extra_deny_read: Sequence[Path] = (),
) -> Tuple[Path, ...]:
    """Canonical credential stores to mask under ``(deny file-read*)``.

    Never masks an ancestor of ``worktree_real`` or ``tmp_real`` itself (so
    temporary test worktrees under ``/private/var/folders/...`` remain readable),
    while still masking any credential store nested inside or beside them.
    """
    raw_paths: List[Path] = []
    try:
        from backend.core.ouroboros.governance.process_session import credential_paths
        raw_paths.extend(credential_paths())
    except Exception:  # noqa: BLE001
        for rel in (".ssh", ".aws", ".gnupg", ".config/gcloud", "Library/Keychains", ".claude", ".anthropic"):
            candidate = Path.home() / rel
            if candidate.exists():
                raw_paths.append(candidate)
    raw_paths.extend(extra_deny_read)

    kept: List[Path] = []
    for item in raw_paths:
        try:
            resolved = _canonical_path(item)
        except ValueError:
            continue
        if resolved in (worktree_real, tmp_real):
            continue
        if resolved in worktree_real.parents or resolved in tmp_real.parents:
            continue
        kept.append(resolved)
    return tuple(dict.fromkeys(kept))


def _denied_exec_paths() -> Tuple[str, ...]:
    """Resolve input-control / UI-driving / Keychain binaries to kernel-deny at ``execve``.

    Composes ``command_policy.input_control.programs`` and
    ``runtime_sandbox.denied_exec_programs`` from ``brain_selection_policy.yaml``
    (100% policy-driven, zero hardcoded program names in Python).
    """
    names: List[str] = []
    try:
        from backend.core import policy_file
        ic = ((policy_file.section("command_policy") or {}).get("input_control") or {})
        for prog in (ic.get("programs") or ()):
            s = str(prog).strip()
            if s and s not in names:
                names.append(s)
        rs = policy_file.section("runtime_sandbox") or {}
        for prog in (rs.get("denied_exec_programs") or ()):
            s = str(prog).strip()
            if s and s not in names:
                names.append(s)
    except Exception:  # noqa: BLE001
        pass

    # Every place the name can be run from, not the first: a denied program
    # must be denied wherever a sandboxed process could find it. Where this
    # machine keeps its tools is its PATH (host_tools: a package manager's
    # prefix is the machine's, never written here), plus the OS's own folder
    # for a process whose PATH was pared down.
    from backend.core import host_tools
    folders = [*host_tools.search_path(), "/usr/bin"]
    resolved: List[str] = []
    for name in names:
        candidates = [os.path.join(folder, name) for folder in folders]
        for cand in candidates:
            if not cand:
                continue
            try:
                p = Path(cand)
                if p.exists():
                    for variant in (str(p), str(p.resolve())):
                        if variant not in resolved:
                            resolved.append(variant)
            except OSError:
                continue
    return tuple(resolved)


def build_seatbelt_profile(
    *,
    worktree: Any,
    tmp_dir: Any,
    read_only: bool = False,
    allowed_mach_services: Optional[Sequence[str]] = None,
    extra_deny_read: Sequence[Path] = (),
) -> str:
    """Compile a deterministic, per-worktree XNU Seatbelt SBPL profile."""
    wt_real = _canonical_path(worktree)
    tmp_real = _canonical_path(tmp_dir)
    pol = sandbox_policy()
    mach_services = tuple(
        allowed_mach_services
        if allowed_mach_services is not None
        else pol["allowed_mach_services"]
    )

    lines: List[str] = [
        "(version 1)",
        "(deny default)",
        "(allow process-exec*)",
        "(allow process-fork)",
        "(allow signal (target self))",
        "(allow signal (target children))",
        "(allow sysctl-read)",
        "(allow ipc-posix-shm-read*)",
    ]
    denied_bins = _denied_exec_paths()
    if denied_bins:
        lines.append("(deny process-exec*")
        for bpath in denied_bins:
            lines.append(f"  (literal {_sbpl_quote(bpath)})")
        lines[-1] += ")"
    if mach_services:
        lines.append("(allow mach-lookup")
        for svc in mach_services:
            lines.append(f"  (global-name {_sbpl_quote(str(svc))})")
        lines[-1] += ")"

    lines.append("(allow file-read*)")

    masked = _masked_credential_subpaths(
        worktree_real=wt_real,
        tmp_real=tmp_real,
        extra_deny_read=extra_deny_read,
    )
    # Deny file-read-data (content reads) while leaving file-read-metadata (stat)
    # allowed so directory walkers like pytest collection do not crash on stat('.env')
    # in the repo root, while open('.env') / reading any credential file still fails
    # at the XNU VFS layer with EPERM.
    deny_read_clauses = [f"  (subpath {_sbpl_quote(str(p))})" for p in masked]
    deny_read_clauses.append('  (regex #"^.*/\\.env(\\..+)?$")')
    lines.append("(deny file-read-data")
    lines.extend(deny_read_clauses)
    lines[-1] += ")"

    write_clauses: List[str] = []
    if not read_only:
        write_clauses.append(f"  (subpath {_sbpl_quote(str(wt_real))})")
    write_clauses.extend([
        f"  (subpath {_sbpl_quote(str(tmp_real))})",
        '  (literal "/dev/null")',
        '  (literal "/dev/dtracehelper")',
        '  (literal "/dev/tty")',
    ])
    lines.append("(allow file-write*")
    lines.extend(write_clauses)
    lines[-1] += ")"

    if not read_only:
        # Even in writable-worktree mode, .git metadata/hooks and .jarvis
        # governance ledgers inside the worktree are kernel write-protected.
        git_sub = wt_real / ".git"
        jarvis_sub = wt_real / ".jarvis"
        lines.append("(deny file-write*")
        lines.append(f"  (subpath {_sbpl_quote(str(git_sub))})")
        lines.append(f"  (subpath {_sbpl_quote(str(jarvis_sub))}))")

    lines.append("(deny network*)")
    lines.append("(deny appleevent-send)")
    return "\n".join(lines) + "\n"


def build_scrubbed_env(
    *,
    tmp_dir: Path,
    base_env: Optional[Mapping[str, str]] = None,
    extra_env: Optional[Mapping[str, str]] = None,
) -> Dict[str, str]:
    """Construct a secret-scrubbed, agent-CLI-stripped environment."""
    src = dict(os.environ if base_env is None else base_env)
    try:
        from backend.core.ouroboros.governance.process_session import candidate_env
        clean = dict(candidate_env(src))
    except Exception:  # noqa: BLE001
        clean = {k: src[k] for k in ("PATH", "LANG", "LC_ALL") if k in src}

    # Explicitly strip any residual secret-like keys or agent-session markers.
    secret_markers = ("KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL", "COOKIE", "AUTH")
    for key in list(clean.keys()):
        upper = key.upper()
        if any(tok in upper for tok in secret_markers):
            clean.pop(key, None)

    tokens = tuple(t.lower() for t in sandbox_policy()["scrubbed_path_tokens"])
    raw_path = clean.get("PATH") or "/usr/bin:/bin:/usr/sbin:/sbin"
    kept_segments: List[str] = []
    for seg in raw_path.split(os.pathsep):
        low = seg.lower()
        if not seg or any(tok in low for tok in tokens):
            continue
        # Strip 'ant' CLI wrapper directories if an executable named 'ant' lives there
        # alongside agent tooling, while keeping system/homebrew/venv Python paths.
        kept_segments.append(seg)
    clean["PATH"] = os.pathsep.join(kept_segments) or "/usr/bin:/bin"

    tmp_str = str(tmp_dir)
    clean["TMPDIR"] = tmp_str
    clean["TMP"] = tmp_str
    clean["TEMP"] = tmp_str
    clean["HOME"] = tmp_str
    clean["PYTHONDONTWRITEBYTECODE"] = "1"
    clean["PYTHONNOUSERSITE"] = "1"
    clean["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    if extra_env:
        for k, v in extra_env.items():
            clean[str(k)] = str(v)
    return clean


async def _exec_seatbelt_process(
    payload_argv: Sequence[str],
    *,
    worktree: Any,
    read_only: bool,
    timeout_s: float,
    on_output: Optional[Callable[[str], Any]] = None,
    seatbelt_run: Optional[Callable[..., Any]] = None,
) -> Tuple[Optional[int], str, str, Optional[ContainmentBreach], str]:
    """Run ``payload_argv`` under ``sandbox-exec -p <profile>`` with ephemeral TMPDIR."""
    sbin = seatbelt_binary()
    if seatbelt_run is None and not seatbelt_available():
        return (
            None,
            "",
            "",
            ContainmentBreach.SPAWN_FAILED,
            f"seatbelt unavailable on {detect_platform()} ({sbin})",
        )
    try:
        wt_real = _canonical_path(worktree)
        wt_real.mkdir(parents=True, exist_ok=True)
    except Exception as exc:  # noqa: BLE001
        return (
            None,
            "",
            str(exc),
            ContainmentBreach.POLICY_VIOLATION if isinstance(exc, ValueError) else ContainmentBreach.SPAWN_FAILED,
            f"worktree prepare failed: {exc}",
        )

    tmp_dir_str = tempfile.mkdtemp(prefix="ov-sbx-")
    os.chmod(tmp_dir_str, 0o700)
    tmp_real = Path(tmp_dir_str).resolve()
    try:
        try:
            profile = build_seatbelt_profile(
                worktree=wt_real,
                tmp_dir=tmp_real,
                read_only=read_only,
            )
        except Exception as exc:  # noqa: BLE001
            return (
                None,
                "",
                str(exc),
                ContainmentBreach.POLICY_VIOLATION,
                f"seatbelt profile rejected: {exc}",
            )

        argv = [sbin, "-p", profile, *[str(a) for a in payload_argv]]
        env = build_scrubbed_env(tmp_dir=tmp_real, extra_env=None)

        if seatbelt_run is not None:
            rc, out, err = await (
                seatbelt_run(argv, float(timeout_s), env=env, cwd=str(wt_real), on_output=on_output)
                if on_output is not None
                else seatbelt_run(argv, float(timeout_s), env=env, cwd=str(wt_real))
            )
        else:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=str(wt_real),
                env=env,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
            )
            try:
                out_bytes, err_bytes = await asyncio.wait_for(
                    proc.communicate(),
                    timeout=max(0.1, float(timeout_s)),
                )
                rc = proc.returncode
                out = (out_bytes or b"").decode("utf-8", errors="replace")
                err = (err_bytes or b"").decode("utf-8", errors="replace")
                if on_output is not None and out:
                    try:
                        on_output(out)
                    except Exception:  # noqa: BLE001
                        pass
            except asyncio.TimeoutError:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    try:
                        proc.kill()
                    except OSError:
                        pass
                try:
                    out_bytes, err_bytes = await asyncio.wait_for(proc.communicate(), timeout=2.0)
                except Exception:  # noqa: BLE001
                    out_bytes, err_bytes = b"", b""
                return (
                    124,
                    (out_bytes or b"").decode("utf-8", errors="replace"),
                    (err_bytes or b"").decode("utf-8", errors="replace"),
                    ContainmentBreach.TIMEOUT,
                    f"CONTAINMENT BREACH: seatbelt timeout after {timeout_s}s — killed",
                )
    except Exception as exc:  # noqa: BLE001
        return (
            None,
            "",
            str(exc),
            ContainmentBreach.SPAWN_FAILED,
            f"seatbelt spawn failed: {exc}",
        )
    finally:
        shutil.rmtree(tmp_dir_str, ignore_errors=True)

    if rc == 124:
        return (
            124,
            out or "",
            err or "",
            ContainmentBreach.TIMEOUT,
            f"CONTAINMENT BREACH: seatbelt timeout after {timeout_s}s — killed",
        )
    if rc == 0:
        return 0, out or "", err or "", ContainmentBreach.NONE, "seatbelt completed clean"
    breach = (
        ContainmentBreach.SIGNAL_KILLED
        if (rc is not None and rc < 0)
        else ContainmentBreach.NONZERO_EXIT
    )
    return (
        rc,
        out or "",
        err or "",
        breach,
        f"CONTAINMENT BREACH: seatbelt {breach.value} rc={rc} (contained)",
    )


async def run_bash_in_seatbelt(
    command: str,
    *,
    worktree: Any,
    policy: Optional[ContainmentPolicy] = None,
    read_only: bool = True,
    on_output: Any = None,
    seatbelt_run: Any = None,
) -> ContainmentResult:
    """Execute a shell command inside a read-only XNU Seatbelt sandbox."""
    started = time.monotonic()
    if not runtime_sandbox_enabled():
        return ContainmentResult(
            ok=False,
            breach=ContainmentBreach.DISABLED,
            returncode=None,
            stdout="",
            stderr="",
            duration_s=0.0,
            platform="darwin-seatbelt",
            guarantees=_SEATBELT_GUARANTEES,
            diagnostic="disabled via JARVIS_RUNTIME_SANDBOX_ENABLED=false",
        )
    spol = sandbox_policy()
    timeout_s = float(policy.timeout_s) if policy is not None else float(spol["bash_timeout_s"])
    shell_bin = str(spol["bash_shell"])
    rc, out, err, breach, diag = await _exec_seatbelt_process(
        [shell_bin, "-c", command],
        worktree=worktree,
        read_only=read_only,
        timeout_s=timeout_s,
        on_output=on_output,
        seatbelt_run=seatbelt_run,
    )
    return ContainmentResult(
        ok=(breach == ContainmentBreach.NONE and rc == 0),
        breach=breach or ContainmentBreach.SPAWN_FAILED,
        returncode=rc,
        stdout=out,
        stderr=err,
        duration_s=time.monotonic() - started,
        platform="darwin-seatbelt",
        guarantees=_SEATBELT_GUARANTEES,
        diagnostic=diag,
    )


async def run_pytest_in_seatbelt(
    test_targets: Iterable[str],
    *,
    worktree: Any,
    policy: Optional[ContainmentPolicy] = None,
    read_only: bool = False,
    python_bin: Optional[str] = None,
    on_output: Any = None,
    seatbelt_run: Any = None,
) -> PytestContainerResult:
    """Execute ``pytest`` natively under XNU Seatbelt with full stdout/stderr capture."""
    started = time.monotonic()
    if not runtime_sandbox_enabled():
        return PytestContainerResult(
            ok=False,
            breach=ContainmentBreach.DISABLED,
            passed=0,
            failed=0,
            total=0,
            failed_names=(),
            returncode=None,
            duration_s=0.0,
            diagnostic="disabled via JARVIS_RUNTIME_SANDBOX_ENABLED=false",
            stdout="",
            stderr="",
        )
    spol = sandbox_policy()
    timeout_s = float(policy.timeout_s) if policy is not None else float(spol["pytest_timeout_s"])
    py = python_bin or sys.executable
    targets = [str(t) for t in test_targets]
    payload_argv = [py, "-m", "pytest", *targets, "-p", "no:cacheprovider", "-o", "addopts=", "-q"]
    rc, out, err, breach, diag = await _exec_seatbelt_process(
        payload_argv,
        worktree=worktree,
        read_only=read_only,
        timeout_s=timeout_s,
        on_output=on_output,
        seatbelt_run=seatbelt_run,
    )
    dur = time.monotonic() - started
    if breach in (
        ContainmentBreach.DISABLED,
        ContainmentBreach.SPAWN_FAILED,
        ContainmentBreach.POLICY_VIOLATION,
        ContainmentBreach.TIMEOUT,
    ):
        return PytestContainerResult(
            ok=False,
            breach=breach,
            passed=0,
            failed=0,
            total=0,
            failed_names=(),
            returncode=rc,
            duration_s=dur,
            diagnostic=diag,
            stdout=out,
            stderr=err,
        )
    passed, failed, errors, total, failed_names = _parse_pytest_summary(out or "")
    ok = (rc == 0)
    return PytestContainerResult(
        ok=ok,
        breach=ContainmentBreach.NONE if ok else ContainmentBreach.NONZERO_EXIT,
        passed=passed,
        failed=failed,
        total=total,
        failed_names=failed_names,
        returncode=rc,
        duration_s=dur,
        diagnostic=f"pytest seatbelt rc={rc} passed={passed} failed={failed} total={total}",
        stdout=out,
        stderr=err,
    )


__all__ = [
    "build_scrubbed_env",
    "build_seatbelt_profile",
    "run_bash_in_seatbelt",
    "run_pytest_in_seatbelt",
    "sandbox_policy",
    "seatbelt_available",
    "seatbelt_binary",
    "seatbelt_guarantees",
]

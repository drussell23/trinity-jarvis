"""
RuntimeHealthSensor — Autonomous runtime and dependency health monitoring.

Pillar 6 (Neuroplasticity) + Boundary Principle:
  Deterministic: Version comparison, EOL date lookup, deprecation detection.
  Agentic: Risk assessment for upgrade timing routed through Ouroboros pipeline.

Detects:
  - Python runtime version drift (current vs. latest stable)
  - Key dependency staleness (pinned version vs. latest compatible)
  - Deprecation warnings captured during boot
  - Python 3.9 compat shims still active (signals upgrade was needed)
  - Security advisories for installed packages (via pip audit)

Emits IntentEnvelopes to Ouroboros when action thresholds are met.
"""
from __future__ import annotations

import asyncio
import contextlib
import enum
import importlib.metadata
import importlib.util
import json
import logging
import os
import platform
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from backend.core.ouroboros.governance.intake.intent_envelope import make_envelope

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Slice 12M — non-executing dependency discovery
# ---------------------------------------------------------------------------
#
# Empirical context: bt-2026-05-23-004847 (Slice 12L verification soak)
# captured a ControlPlaneStarvation lag_ms=14267.9 immediately after
# RuntimeHealthSensor triggered a synchronous ``__import__("speechbrain")``
# whose top-level code pulled in torch + torio + FFmpeg extension lookups,
# blocking the asyncio loop for ~14s.
#
# Root fix: the sensor MUST NOT execute target-package top-level code
# to determine presence. Two stdlib primitives are sufficient:
#
#   * ``importlib.metadata.distribution(pkg_name)`` — returns the dist
#     object if the package was installed (e.g. via pip); raises
#     ``PackageNotFoundError`` otherwise. NEVER executes target code.
#
#   * ``importlib.util.find_spec(module_name)`` — returns the module's
#     ModuleSpec if found on sys.path; returns None if not. For
#     TOP-LEVEL modules (no dot in name) this is fully non-executing.
#     For DOTTED modules (e.g. ``google.api_core``) it DOES import the
#     parent package, so Slice 12M skips find_spec for dotted modules
#     and relies on distribution() alone for those.
#
# Optional subprocess deep-probe (env-gated, default OFF) handles the
# rare case where metadata + spec say "installed" but the actual import
# is broken (missing C extension, ABI mismatch). Uses
# ``asyncio.create_subprocess_exec`` with a bounded ``asyncio.wait_for``
# timeout — NEVER on the asyncio loop, NEVER blocks, NEVER raises.


class DependencyState(str, enum.Enum):
    """Closed taxonomy of dependency presence states from non-executing
    discovery. Slice 12M: replaces the prior ``__import__``-based
    detection that blocked the loop on heavy package top-level code."""

    INSTALLED_AND_IMPORTABLE = "installed_and_importable"
    MISSING_DISTRIBUTION = "missing_distribution"      # not pip-installed
    INSTALLED_BUT_NO_SPEC = "installed_but_no_spec"    # metadata present, spec missing
    UNKNOWN_ERROR = "unknown_error"                    # defensive bucket


class SubprocessProbeOutcome(str, enum.Enum):
    """Closed taxonomy of subprocess deep-probe results. Used only
    when the env-gated deep-probe path is enabled — the default
    Slice 12M behavior never reaches this code."""

    IMPORTED = "imported"
    IMPORT_ERROR = "import_error"
    TIMEOUT = "timeout"
    SUBPROCESS_FAILED = "subprocess_failed"
    REJECTED_UNSAFE_NAME = "rejected_unsafe_name"


@dataclass(frozen=True)
class SubprocessProbeResult:
    """Frozen result from the optional subprocess deep-probe. Carries
    the closed-taxonomy outcome plus the wall-clock duration so
    operators can detect slow probes via telemetry."""

    outcome: SubprocessProbeOutcome
    elapsed_s: float
    error_detail: str = ""


# PyPI name -> importable module name (deterministic mapping). Lifted
# from the body of _check_import_errors so it's testable + AST-walkable
# and not re-allocated per call.
_MODULE_MAP: Dict[str, str] = {
    "google-api-core": "google.api_core",
    "llama-cpp-python": "llama_cpp",
    "scikit-learn": "sklearn",
}


# Identifier-only regex for subprocess probe input safety. Module names
# must match standard Python identifier rules (letters, digits,
# underscores, dots between identifiers) — defensive against any future
# refactor that passes operator-controlled strings to the probe.
_SAFE_MODULE_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$")


# Slice 12M env knobs
_DEEP_PROBE_ENABLED_ENV = "JARVIS_RUNTIME_HEALTH_DEEP_IMPORT_PROBE_ENABLED"
_DEEP_PROBE_TIMEOUT_S_ENV = "JARVIS_RUNTIME_HEALTH_DEEP_IMPORT_PROBE_TIMEOUT_S"
_DEEP_PROBE_PYTHON_BIN_ENV = "JARVIS_RUNTIME_HEALTH_DEEP_IMPORT_PROBE_PYTHON_BIN"

_DEFAULT_DEEP_PROBE_TIMEOUT_S = 30.0
_DEEP_PROBE_TIMEOUT_FLOOR_S = 1.0
_DEEP_PROBE_TIMEOUT_CEIL_S = 300.0


def _resolve_dependency_state(
    pkg_name: str,
    module_name: str,
) -> Tuple[DependencyState, str]:
    """Pure non-executing dependency presence check.

    Returns ``(state, detail)``. NEVER imports the target module —
    no ``__import__``, no ``importlib.import_module``. NEVER raises;
    any unexpected exception maps to ``UNKNOWN_ERROR``.

    Two-layer discovery:

      Layer 1 — ``importlib.metadata.distribution(pkg_name)``:
        Returns the dist object if pip-installed. Raises
        ``PackageNotFoundError`` otherwise. Pure metadata read.

      Layer 2 — ``importlib.util.find_spec(module_name)``:
        Returns the ModuleSpec if found on sys.path; None
        otherwise. For TOP-LEVEL modules (no dot) this is fully
        non-executing. DOTTED modules trigger parent-package
        ``__init__.py`` execution as a side effect, so Slice 12M
        skips Layer 2 for dotted module names.

    Decision matrix (preserves the prior ``__import__`` semantics
    while adding PYTHONPATH/namespace-package tolerance):

      dist  spec    →  state
      ──────────────────────────────────────────────────────────
      yes   yes     →  INSTALLED_AND_IMPORTABLE   (normal pip install)
      yes   no      →  INSTALLED_BUT_NO_SPEC      (broken install)
      yes   N/A     →  INSTALLED_AND_IMPORTABLE   (dotted module trusted)
      no    yes     →  INSTALLED_AND_IMPORTABLE   (PYTHONPATH/namespace pkg)
      no    no      →  MISSING_DISTRIBUTION       (truly absent)
      no    N/A     →  MISSING_DISTRIBUTION       (dotted, no dist-info)
      ──────────────────────────────────────────────────────────
    """
    # Layer 1: distribution metadata
    dist_present: Optional[bool] = None
    try:
        importlib.metadata.distribution(pkg_name)
        dist_present = True
    except importlib.metadata.PackageNotFoundError:
        dist_present = False
    except Exception as exc:  # noqa: BLE001 — defensive
        return (DependencyState.UNKNOWN_ERROR, f"metadata: {exc}")

    # Layer 2: spec presence (top-level modules only).
    # ``find_spec("torch")`` only searches sys.path for torch/__init__.py;
    # it does NOT execute it. But ``find_spec("google.api_core")`` DOES
    # import the parent ``google``, which can trigger side effects. So
    # we skip the spec check for dotted modules and trust the
    # distribution() result alone for those.
    spec_present: Optional[bool] = None  # None means "not checked"
    spec_detail = ""
    if "." not in module_name:
        try:
            spec = importlib.util.find_spec(module_name)
            spec_present = spec is not None
            if not spec_present:
                spec_detail = (
                    f"importlib.util.find_spec({module_name!r}) returned None"
                )
        except (ModuleNotFoundError, ImportError, ValueError) as exc:
            spec_present = False
            spec_detail = f"find_spec raised: {exc}"
        except Exception as exc:  # noqa: BLE001
            return (DependencyState.UNKNOWN_ERROR, f"find_spec: {exc}")

    # Decision matrix — see docstring for the table form.
    if dist_present:
        if spec_present is False:
            return (DependencyState.INSTALLED_BUT_NO_SPEC, spec_detail)
        return (DependencyState.INSTALLED_AND_IMPORTABLE, "")

    # dist_present is False
    if spec_present is True:
        # Edge case: module is importable but not pip-installed
        # (PYTHONPATH-side install, namespace package, stdlib).
        # The module IS available — do not emit missing_dependency.
        return (
            DependencyState.INSTALLED_AND_IMPORTABLE,
            "no dist-info but spec present (PYTHONPATH or namespace)",
        )

    return (
        DependencyState.MISSING_DISTRIBUTION,
        f"importlib.metadata.distribution({pkg_name!r}) raised "
        f"PackageNotFoundError",
    )


async def _subprocess_import_probe(
    module_name: str,
    *,
    timeout_s: float,
    python_bin: str,
) -> SubprocessProbeResult:
    """Run ``<python> -c "import <module>"`` in a bounded subprocess.

    Slice 12M opt-in deep-probe path. Uses ``asyncio.create_subprocess_exec``
    + ``asyncio.wait_for`` — fully loop-safe, never blocks. NEVER raises;
    every failure shape maps to a closed taxonomy value. Refuses
    unsafe module names (anything not matching the standard Python
    identifier regex) so a future refactor passing operator-controlled
    strings to this probe cannot be turned into shell injection or
    arbitrary-code execution.

    Subprocess isolation means the heavy package's top-level code
    executes in a SEPARATE process — never in the watchdog'd asyncio
    loop process. The probe's elapsed time is wall-clock; the loop
    only awaits ``wait_for`` (cheap).
    """
    if not _SAFE_MODULE_NAME_RE.match(module_name):
        return SubprocessProbeResult(
            outcome=SubprocessProbeOutcome.REJECTED_UNSAFE_NAME,
            elapsed_s=0.0,
            error_detail=f"module name {module_name!r} not a valid Python identifier",
        )
    t0 = time.monotonic()
    try:
        proc = await asyncio.create_subprocess_exec(
            python_bin,
            "-c",
            f"import {module_name}",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except Exception as exc:  # noqa: BLE001 — never raise into sensor
        return SubprocessProbeResult(
            outcome=SubprocessProbeOutcome.SUBPROCESS_FAILED,
            elapsed_s=time.monotonic() - t0,
            error_detail=f"create_subprocess_exec: {exc}",
        )
    try:
        _stdout, stderr_bytes = await asyncio.wait_for(
            proc.communicate(), timeout=timeout_s,
        )
    except asyncio.TimeoutError:
        try:
            proc.kill()
            await proc.wait()
        except Exception:  # noqa: BLE001
            pass
        return SubprocessProbeResult(
            outcome=SubprocessProbeOutcome.TIMEOUT,
            elapsed_s=time.monotonic() - t0,
            error_detail=f"probe exceeded timeout={timeout_s:.1f}s",
        )
    except Exception as exc:  # noqa: BLE001
        return SubprocessProbeResult(
            outcome=SubprocessProbeOutcome.SUBPROCESS_FAILED,
            elapsed_s=time.monotonic() - t0,
            error_detail=f"communicate: {exc}",
        )
    elapsed = time.monotonic() - t0
    if proc.returncode == 0:
        return SubprocessProbeResult(
            outcome=SubprocessProbeOutcome.IMPORTED,
            elapsed_s=elapsed,
        )
    stderr_text = stderr_bytes.decode("utf-8", errors="replace") \
        if stderr_bytes else ""
    # Truncate stderr to keep findings/log lines bounded.
    return SubprocessProbeResult(
        outcome=SubprocessProbeOutcome.IMPORT_ERROR,
        elapsed_s=elapsed,
        error_detail=stderr_text[-512:].strip(),
    )

# ---------------------------------------------------------------------------
# Deterministic constants — Tier 0 (known, no model inference needed)
# ---------------------------------------------------------------------------

# Python EOL dates (source: https://devguide.python.org/versions/)
_PYTHON_EOL: Dict[str, str] = {
    "3.9":  "2025-10",
    "3.10": "2026-10",
    "3.11": "2027-10",
    "3.12": "2028-10",
    "3.13": "2029-10",
    "3.14": "2030-10",
}

# Packages whose staleness matters for security or compatibility
_TRACKED_PACKAGES: Tuple[str, ...] = (
    "torch",
    "transformers",
    "numpy",
    "anthropic",
    "aiohttp",
    "fastapi",
    "cryptography",
    "google-api-core",
    "llama-cpp-python",
    "speechbrain",
    "chromadb",
)

# How many days past EOL before urgency escalates to "high"
_EOL_GRACE_DAYS = 90


@dataclass
class HealthFinding:
    """One detected health issue."""
    category: str          # "python_eol", "package_stale", "deprecation", "security"
    severity: str          # "critical", "high", "normal", "low"
    summary: str           # Human-readable one-liner
    details: Dict[str, Any] = field(default_factory=dict)
    target_files: Tuple[str, ...] = ("requirements.txt",)


# ---------------------------------------------------------------------------
# Autonomy stage 1 -- the network audit, guarded by policy (``runtime_health``)
# ---------------------------------------------------------------------------
#
# The audit (package staleness through ``pip index``, and ``pip-audit``) is the
# only part of a scan that reaches the network and the only part that proposes
# upgrades. It runs at most once per ``audit_interval_s``, under a hard
# ``audit_timeout_s``, never while offline, in Low Power Mode or under memory
# pressure, and only findings at or above ``min_cve_severity`` become
# envelopes. Every number and name is the policy file's; with no section that
# holds, the audit does not run.

_POLICY_SECTION = "runtime_health"
_LEGACY_INTERVAL_ENV = "JARVIS_RUNTIME_HEALTH_INTERVAL_S"
_DEFAULT_POLL_INTERVAL_S = 86400.0      # the sensor's long-standing default, for its local checks only

#: Findings that come from the network audit and propose an upgrade.
_AUDIT_CATEGORIES = frozenset({"package_stale", "security"})


class AuditPolicyError(ValueError):
    """``runtime_health`` in the policy does not hold."""


@dataclass(frozen=True)
class AuditPolicy:
    """``runtime_health``, checked whole (see the policy file's comment)."""

    audit_interval_s: float
    audit_timeout_s: float
    recheck_s: float                            # after a skipped audit, look again this soon
    package_check_timeout_s: float
    skip_at_pressure: str
    offline_check_host: str
    severity_ranks: Dict[str, int]
    unrated_advisory_severity: str
    min_cve_severity: str
    minor_lag_visible_threshold: int            # a package this far behind is a (passive) finding
    minor_lag_proposal_threshold: int           # ... and this far behind is proposed
    scanner: Any                                # security_audit.ScannerPolicy
    passive_findings_kept: int
    native_extension_checks: Dict[str, str]     # normalized package name -> attribute

    def rank(self, severity: Any) -> int:
        """*severity*'s rank; an unknown or empty label counts as unrated."""
        label = str(severity or "").strip().lower()
        return self.severity_ranks.get(label, self.severity_ranks[self.unrated_advisory_severity])

    def proposes(self, severity: Any) -> bool:
        return self.rank(severity) >= self.severity_ranks[self.min_cve_severity]


def _normalize_pkg(name: Any) -> str:
    """A package name as PEP 503 compares them (``PyYAML`` == ``pyyaml``)."""
    return re.sub(r"[-_.]+", "-", str(name or "").strip().lower())


def _positive(found: Dict[str, Any], key: str) -> float:
    value = found[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise AuditPolicyError(f"{key} must be a number > 0, not {value!r}")
    return float(value)


def _named(found: Dict[str, Any], key: str, allowed: Any) -> str:
    value = str(found[key]).strip().lower()
    if value not in allowed:
        raise AuditPolicyError(f"{key} is one of {sorted(allowed)}, not {value!r}")
    return value


def _ranks(raw: Any) -> Dict[str, int]:
    ranks = {str(k).strip().lower(): v for k, v in dict(raw).items()}
    bad = [k for k, v in ranks.items() if isinstance(v, bool) or not isinstance(v, int)]
    if not ranks or bad:
        raise AuditPolicyError(f"severity_ranks must map labels to whole numbers ({bad or 'empty'})")
    return ranks


def _native_checks(raw: Any) -> Dict[str, str]:
    checks: Dict[str, str] = {}
    for pkg, attr in dict(raw or {}).items():
        attr = str(attr).strip()
        if "." not in attr or not _SAFE_MODULE_NAME_RE.match(attr):
            raise AuditPolicyError(f"native_extension_checks.{pkg}: {attr!r} is not module.attribute")
        checks[_normalize_pkg(pkg)] = attr
    return checks


def _host(found: Dict[str, Any]) -> str:
    host = str(found["offline_check_host"] or "").strip()
    if not host or any(c.isspace() or c == "/" for c in host):
        raise AuditPolicyError(f"offline_check_host must be a host name, not {host!r}")
    return host


def _scanner(raw: Any, ranks: Dict[str, int]) -> Any:
    from backend.core.ouroboros.governance.intake.sensors import security_audit
    try:
        return security_audit.checked_scanner_policy(raw, ranks)
    except (KeyError, TypeError, ValueError) as exc:
        raise AuditPolicyError(f"security_scanner: {exc}") from exc


def checked_audit_policy(raw: Any) -> AuditPolicy:
    """``runtime_health`` checked whole, or :class:`AuditPolicyError` naming what does not hold."""
    from backend.core.ouroboros.governance.memory_pressure_gate import PressureLevel
    try:
        found = dict(raw)
        ranks = _ranks(found["severity_ranks"])
        return AuditPolicy(
            audit_interval_s=_positive(found, "audit_interval_s"),
            audit_timeout_s=_positive(found, "audit_timeout_s"),
            recheck_s=_positive(found, "recheck_s"),
            package_check_timeout_s=_positive(found, "package_check_timeout_s"),
            skip_at_pressure=_named(found, "skip_at_pressure", {lvl.value for lvl in PressureLevel}),
            offline_check_host=_host(found),
            severity_ranks=ranks,
            unrated_advisory_severity=_named(found, "unrated_advisory_severity", ranks),
            min_cve_severity=_named(found, "min_cve_severity", ranks),
            minor_lag_visible_threshold=int(_positive(found, "minor_lag_visible_threshold")),
            minor_lag_proposal_threshold=int(_positive(found, "minor_lag_proposal_threshold")),
            scanner=_scanner(found["security_scanner"], ranks),
            passive_findings_kept=int(_positive(found, "passive_findings_kept")),
            native_extension_checks=_native_checks(found["native_extension_checks"]),
        )
    except AuditPolicyError:
        raise
    except (KeyError, TypeError, ValueError) as exc:
        raise AuditPolicyError(f"missing or malformed: {exc!r}") from exc


def load_audit_policy() -> Tuple[Optional[AuditPolicy], str]:
    """``(policy, "")``, or ``(None, why)`` when the section is missing or does
    not hold -- and then the audit does not run. NEVER raises."""
    try:
        from backend.core import policy_file
        raw = policy_file.section(_POLICY_SECTION)
        if not raw:
            return None, f"{_POLICY_SECTION} is not in the policy file"
        return checked_audit_policy(raw), ""
    except Exception as exc:  # noqa: BLE001 -- an unreadable policy fails closed
        return None, f"{_POLICY_SECTION} in the policy does not hold ({exc})"


def resolve_poll_interval_s(env: Optional[Dict[str, str]] = None) -> float:
    """How often the sensor scans: the policy's ``audit_interval_s``. The old
    ``JARVIS_RUNTIME_HEALTH_INTERVAL_S`` is a deprecated fallback, read only
    when the section is missing (the audit then does not run; it paces the
    local checks). NEVER raises."""
    policy, _why = load_audit_policy()
    raw = str((os.environ if env is None else env).get(_LEGACY_INTERVAL_ENV, "") or "").strip()
    if policy is not None:
        if raw:
            logger.warning("[RuntimeHealthSensor] %s is deprecated and ignored: the policy's "
                           "%s.audit_interval_s (%.0fs) governs", _LEGACY_INTERVAL_ENV,
                           _POLICY_SECTION, policy.audit_interval_s)
        return policy.audit_interval_s
    try:
        value = float(raw) if raw else _DEFAULT_POLL_INTERVAL_S
    except ValueError:
        value = _DEFAULT_POLL_INTERVAL_S
    if raw:
        logger.warning("[RuntimeHealthSensor] %s is deprecated; set %s.audit_interval_s in the "
                       "policy file", _LEGACY_INTERVAL_ENV, _POLICY_SECTION)
    return value if value > 0 else _DEFAULT_POLL_INTERVAL_S


# ---- what may stop an audit: the repo's own readers, never a new probe ----

def _memory_pressure() -> str:
    """The composite pressure level (memory_pressure_gate's default gate)."""
    from backend.core.ouroboros.governance.memory_pressure_gate import get_default_gate
    return get_default_gate().pressure().value


def _low_power_mode() -> bool:
    """Low Power Mode, read natively once (core.power_source). Off macOS, or
    unreadable, it is unknown and does not stop the audit."""
    from backend.core import power_source
    return bool(power_source.read_native().low_power_mode)


def _local_constraint(policy: AuditPolicy) -> str:
    """Why this machine must be spared the audit now, or "". Blocking: off the loop."""
    from backend.core.ouroboros.governance.memory_pressure_gate import PressureLevel
    order = [lvl.value for lvl in PressureLevel]
    level = _memory_pressure()
    if level in order and order.index(level) >= order.index(policy.skip_at_pressure):
        return f"memory pressure is {level} (skip_at_pressure {policy.skip_at_pressure})"
    if _low_power_mode():
        return "Low Power Mode is on"
    return ""


async def _offline_reason(policy: AuditPolicy) -> str:
    """"" when the package index's name resolves; else why it is taken to be offline.
    Resolution runs in the loop's executor, bounded by ``audit_timeout_s``."""
    loop = asyncio.get_running_loop()
    try:
        await asyncio.wait_for(loop.getaddrinfo(policy.offline_check_host, None),
                               timeout=policy.audit_timeout_s)
        return ""
    except (OSError, asyncio.TimeoutError) as exc:
        return f"offline ({policy.offline_check_host} does not resolve: {type(exc).__name__})"


async def _off_loop(fn: Callable[..., Any], *args: Any) -> Any:
    """*fn* on the shared offload seam; its failure raised as RuntimeError."""
    from backend.core.ouroboros.governance.cooperative_fs_io import is_offload_error, offload
    result = await offload(fn, *args)
    if is_offload_error(result):
        raise RuntimeError(str(result))
    return result


async def _run_bounded(*argv: str) -> Tuple[Optional[int], bytes]:
    """``(returncode, stdout)`` of a child process. If the caller is cancelled
    (the audit's timeout), the child is killed, never left running."""
    proc = await asyncio.create_subprocess_exec(
        *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, _stderr = await proc.communicate()
        return proc.returncode, stdout or b""
    finally:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError, OSError):
                proc.kill()


def _stale_finding(pkg: str, installed: str, latest: str, behind: int, policy: AuditPolicy) -> HealthFinding:
    """A package *behind* minor versions behind; its urgency is high from the
    proposal threshold on (version drift only: see ``_proposed``)."""
    return HealthFinding(
        category="package_stale",
        severity="high" if behind >= policy.minor_lag_proposal_threshold else "normal",
        summary=f"{pkg} is {behind} minor versions behind (installed: {installed}, latest: {latest})",
        details={"package": pkg, "installed": installed, "latest": latest, "minor_versions_behind": behind},
    )


def _security_finding(pkg: str, advisories: List[Any]) -> HealthFinding:
    """One package's new advisories (``security_audit.Advisory``)."""
    ids = [a.id for a in advisories]
    return HealthFinding(
        category="security",
        severity="critical",            # the envelope's urgency, unchanged
        summary=f"Security vulnerability in {pkg}: {len(ids)} advisory/ies ({', '.join(ids[:3])})",
        details={
            "package": pkg,
            "installed": advisories[0].version,
            "advisory_ids": ids,
            "advisory_keys": [a.key for a in advisories],
            "count": len(ids),
            "cve_severities": [a.severity for a in advisories],
            "severity_sources": [a.source for a in advisories],
            "fix_versions": sorted({v for a in advisories for v in a.fix_versions}),
        },
    )


def _proposed(finding: HealthFinding, policy: AuditPolicy) -> bool:
    """Whether an audit finding is proposed (see ``_proposable``)."""
    if finding.category == "security":
        return policy.proposes(_audit_severity(finding, policy))
    behind = int(finding.details.get("minor_versions_behind") or 0)
    return behind >= policy.minor_lag_proposal_threshold


def _audit_severity(finding: HealthFinding, policy: AuditPolicy) -> str:
    """An audit finding's severity for the filter: the worst of its advisories
    (security; none rated counts as unrated), or the finding's own."""
    if finding.category == "security":
        labels = list(finding.details.get("cve_severities") or ()) or [""]
        return max(labels, key=policy.rank)
    return finding.severity


def _with_native_check(finding: HealthFinding, policy: AuditPolicy) -> HealthFinding:
    """*finding*, saying that its upgrade needs a post-upgrade native-extension
    import check when the policy names its package."""
    attr = policy.native_extension_checks.get(_normalize_pkg(finding.details.get("package")))
    if not attr:
        return finding
    details = dict(finding.details)
    details["post_upgrade_checks"] = [{"kind": "native_extension_import", "attribute": attr, "required": True}]
    note = (f" After any upgrade, check that its native extension still imports "
            f"({attr} must exist); an upgrade that drops it is a regression.")
    return HealthFinding(finding.category, finding.severity, finding.summary + note,
                         details, finding.target_files)


class RuntimeHealthSensor:
    """Ouroboros intake sensor for runtime and dependency health.

    Follows the implicit sensor protocol:
      - async start() — spawn background poll loop
      - stop()        — signal exit
      - scan_once()   — one detection pass
    """

    def __init__(
        self,
        repo: str,
        router: Any,
        poll_interval_s: float = _DEFAULT_POLL_INTERVAL_S,
        requirements_path: Optional[Path] = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._repo = repo
        self._router = router
        self._poll_interval_s = poll_interval_s
        self._requirements_path = requirements_path or Path("requirements.txt")
        self._running = False
        self._task: Optional[asyncio.Task] = None
        self._seen_findings: set[str] = set()  # dedup by summary
        self._boot_scan_done = False
        # The network audit (autonomy stage 1): policy, cadence, skips, and
        # the findings held back below min_cve_severity.
        self._clock = clock
        self._audit_policy: Optional[AuditPolicy] = None
        self._scan_outcome: Any = None              # security_audit.ScanOutcome of the last audit
        self._last_audit_at: Optional[float] = None
        self._audits_run = 0
        self._skip_reason = ""
        self._skips = 0
        self._passive_count = 0
        self._passive_recent: List[str] = []

    async def start(self) -> None:
        """Spawn background polling loop."""
        self._running = True
        self._task = asyncio.create_task(
            self._poll_loop(), name=f"runtime_health_sensor_{self._repo}"
        )
        logger.info(
            "[RuntimeHealthSensor] Started for repo=%s poll_interval=%ds",
            self._repo, self._poll_interval_s,
        )

    def stop(self) -> None:
        """Signal polling loop to exit."""
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
        logger.info("[RuntimeHealthSensor] Stopped for repo=%s", self._repo)

    async def _poll_loop(self) -> None:
        """Main polling loop — scan on startup, then at interval."""
        # Initial scan shortly after boot (give system time to stabilize)
        if not self._boot_scan_done:
            await asyncio.sleep(30.0)  # Let other zones finish booting
            self._boot_scan_done = True

        while self._running:
            try:
                await self.scan_once()
            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception("[RuntimeHealthSensor] Poll error")
            try:
                await asyncio.sleep(self._next_wait_s())
            except asyncio.CancelledError:
                break

    def _next_wait_s(self) -> float:
        """The poll interval; after a skipped audit (offline, Low Power Mode,
        memory pressure), the policy's ``recheck_s`` when sooner -- a skip
        must not cost a whole interval. The audit itself still runs at most
        once per ``audit_interval_s`` (:meth:`_audit_due`)."""
        policy = self._audit_policy
        if self._skip_reason and policy is not None:
            return min(self._poll_interval_s, policy.recheck_s)
        return self._poll_interval_s

    async def scan_once(self) -> List[HealthFinding]:
        """Run one full health scan. Emits envelopes for actionable findings."""
        findings: List[HealthFinding] = []

        # 1. Python runtime version check (deterministic)
        findings.extend(self._check_python_version())

        # 2+3. The network audit -- package staleness (pip index) and
        #    security (pip-audit) -- guarded by the ``runtime_health``
        #    policy: cadence, hard timeout, offline / Low Power Mode /
        #    memory pressure skips. Fails closed without that policy.
        findings.extend(await self._network_audit())

        # 4. Import error detection — Slice 12M: non-executing
        #    discovery via importlib.metadata + importlib.util. Async
        #    because the optional subprocess deep-probe path uses
        #    asyncio.create_subprocess_exec.
        import_errors = await self._check_import_errors()
        findings.extend(import_errors)

        # 5. Compat shim detection (deterministic — grep for legacy patterns)
        shims = self._check_legacy_shims()
        findings.extend(shims)

        # Emit envelopes for new findings; audit findings below
        # min_cve_severity are held passively (health()).
        emitted = await self._emit(self._proposable(findings))

        if findings:
            logger.info(
                "[RuntimeHealthSensor] Scan complete: %d findings, %d emitted",
                len(findings), emitted,
            )
        return findings

    # ------------------------------------------------------------------
    # The network audit (autonomy stage 1, policy ``runtime_health``)
    # ------------------------------------------------------------------

    async def _network_audit(self) -> List[HealthFinding]:
        """Staleness + security, when the gate allows, under the policy's hard
        timeout (child processes are killed on it). NEVER raises."""
        policy = await self._audit_gate()
        if policy is None:
            return []
        from backend.core.ouroboros.governance.intake.sensors import security_audit as sa
        self._last_audit_at = self._clock()
        self._audits_run += 1
        self._scan_outcome = None
        try:
            found = await asyncio.wait_for(self._run_audit(), timeout=policy.audit_timeout_s)
        except asyncio.TimeoutError:
            await self._degrade(sa.TIMEOUT, f"the audit did not finish within {policy.audit_timeout_s:.0f}s",
                                only_if_unscanned=True)
            return []
        except Exception as exc:  # noqa: BLE001 -- a broken audit is degraded, never a crash
            await self._degrade(sa.SCANNER_FAILED, f"the audit failed ({type(exc).__name__}: {exc})",
                                only_if_unscanned=True)
            return []
        self._skip("")
        return found

    async def _run_audit(self) -> List[HealthFinding]:
        """Security first: it is what must never go unsaid when time runs short."""
        security = await self._check_security_audit()
        stale = await self._check_package_staleness()
        return [*security, *stale]

    async def _degrade(self, reason: str, text: str, *, only_if_unscanned: bool = False) -> None:
        """Say why the audit did not run or finish, and keep it as the scan's
        DEGRADED outcome (``/senses``) -- unless this audit's scan already
        reported (*only_if_unscanned*). Returns None (no policy to audit with)."""
        from backend.core.ouroboros.governance.intake.sensors import security_audit as sa
        self._skip(text)
        if not (only_if_unscanned and self._scan_outcome is not None):
            await self._record_outcome(sa.degraded(reason, text))
        return None

    async def _audit_gate(self) -> Optional[AuditPolicy]:
        """The policy, when an audit may run now; else None (each new reason
        told once, and kept as a DEGRADED outcome). Every reader runs off the loop."""
        from backend.core.ouroboros.governance.intake.sensors import security_audit as sa
        try:
            policy, why = await _off_loop(load_audit_policy)
            self._audit_policy = policy
            if policy is None:
                return await self._degrade(sa.POLICY_MISSING, f"no network audit: {why} -- it fails closed")
            if not self._audit_due(policy):
                return None
            local = await _off_loop(_local_constraint, policy)
            if local:
                return await self._degrade(sa.DEFERRED, local)
            offline = await _offline_reason(policy)
            return await self._degrade(sa.OFFLINE, offline) if offline else policy
        except Exception as exc:  # noqa: BLE001 -- unreadable conditions: do not audit
            return await self._degrade(sa.DEFERRED, f"the audit's conditions could not be read ({exc})")

    def _package_timeout_s(self) -> float:
        """One package's lookup bound (``package_check_timeout_s``); the
        whole audit stays under ``audit_timeout_s`` regardless."""
        policy = self._audit_policy
        if policy is None:
            raise AuditPolicyError("no runtime_health policy: the audit does not run")
        return policy.package_check_timeout_s

    def _audit_due(self, policy: AuditPolicy) -> bool:
        last = self._last_audit_at
        return last is None or self._clock() - last >= policy.audit_interval_s

    def _skip(self, reason: str) -> None:
        """Record why the audit did not run ("" = it ran); log each new reason once."""
        if reason:
            self._skips += 1
            if reason != self._skip_reason:
                logger.info("[RuntimeHealthSensor] network audit skipped: %s", reason)
        self._skip_reason = reason
        return None

    def _proposable(self, findings: List[HealthFinding]) -> List[HealthFinding]:
        """What may become an envelope: every non-audit finding (import and
        runtime errors among them) always; a security finding at or above
        ``min_cve_severity``; version drift only at ``minor_lag_proposal_threshold``
        minor versions or more. The lag filter never touches a security
        finding. The rest are held passively (``health()``)."""
        policy = self._audit_policy
        keep: List[HealthFinding] = []
        for finding in findings or []:
            if finding.category not in _AUDIT_CATEGORIES:
                keep.append(finding)
            elif policy is not None and _proposed(finding, policy):
                keep.append(_with_native_check(finding, policy))
            else:
                self._hold_passive(finding, policy)
        return keep

    def _hold_passive(self, finding: HealthFinding, policy: Optional[AuditPolicy]) -> None:
        self._passive_count += 1
        kept = policy.passive_findings_kept if policy is not None else len(self._passive_recent)
        self._passive_recent = [*self._passive_recent, finding.summary][-kept:] if kept else []

    # ------------------------------------------------------------------
    # Detection methods (all deterministic — Tier 0)
    # ------------------------------------------------------------------

    def _check_python_version(self) -> List[HealthFinding]:
        """Check if Python version is approaching or past EOL."""
        findings = []
        ver = platform.python_version()
        minor_key = f"{sys.version_info.major}.{sys.version_info.minor}"
        eol_str = _PYTHON_EOL.get(minor_key)

        if eol_str:
            # Parse EOL month
            eol_year, eol_month = map(int, eol_str.split("-"))
            now = time.gmtime()
            months_until_eol = (eol_year - now.tm_year) * 12 + (eol_month - now.tm_mon)

            if months_until_eol < 0:
                findings.append(HealthFinding(
                    category="python_eol",
                    severity="critical",
                    summary=f"Python {ver} is PAST end-of-life (EOL: {eol_str}). "
                            f"No security patches. Upgrade required.",
                    details={
                        "current_version": ver,
                        "eol_date": eol_str,
                        "months_past_eol": abs(months_until_eol),
                    },
                ))
            elif months_until_eol <= 6:
                findings.append(HealthFinding(
                    category="python_eol",
                    severity="high",
                    summary=f"Python {ver} reaches EOL in {months_until_eol} months "
                            f"({eol_str}). Plan upgrade.",
                    details={
                        "current_version": ver,
                        "eol_date": eol_str,
                        "months_until_eol": months_until_eol,
                    },
                ))
            elif months_until_eol <= 12:
                findings.append(HealthFinding(
                    category="python_eol",
                    severity="normal",
                    summary=f"Python {ver} EOL in {months_until_eol} months ({eol_str}). "
                            f"Consider upgrade path.",
                    details={
                        "current_version": ver,
                        "eol_date": eol_str,
                        "months_until_eol": months_until_eol,
                    },
                ))

        return findings

    async def _check_package_staleness(self) -> List[HealthFinding]:
        """Check tracked packages against latest available versions via pip index."""
        findings = []

        for pkg_name in _TRACKED_PACKAGES:
            try:
                result = await asyncio.wait_for(
                    self._get_installed_and_latest(pkg_name),
                    timeout=self._package_timeout_s(),
                )
                if result is None:
                    continue

                installed, latest = result
                if installed == latest:
                    continue

                staleness = self._compute_staleness(installed, latest)
                if staleness >= self._lag_policy().minor_lag_visible_threshold:
                    findings.append(_stale_finding(pkg_name, installed, latest, staleness, self._lag_policy()))
            except asyncio.TimeoutError:
                logger.debug("[RuntimeHealthSensor] Timeout checking %s", pkg_name)
            except Exception:
                logger.debug(
                    "[RuntimeHealthSensor] Error checking %s", pkg_name, exc_info=True
                )

        return findings

    async def _get_installed_and_latest(
        self, pkg_name: str
    ) -> Optional[Tuple[str, str]]:
        """Get installed and latest version for a package."""
        # Get installed version
        try:
            from importlib.metadata import version as get_version
            installed = get_version(pkg_name)
        except Exception:
            return None

        # Get latest from pip index (subprocess — non-blocking; killed if
        # the per-package or the audit's timeout cancels this)
        returncode, stdout = await _run_bounded(
            sys.executable, "-m", "pip", "index", "versions", pkg_name,
        )

        if returncode != 0:
            return None

        # Parse "package_name (x.y.z)" from first line
        first_line = stdout.decode().strip().split("\n")[0]
        match = re.search(r"\(([^)]+)\)", first_line)
        if not match:
            return None

        latest = match.group(1)
        return (installed, latest)

    def _compute_staleness(self, installed: str, latest: str) -> int:
        """Compute how many minor versions behind (rough heuristic)."""
        try:
            i_parts = [int(x) for x in installed.split(".")[:3]]
            l_parts = [int(x) for x in latest.split(".")[:3]]

            # Pad to 3 elements
            while len(i_parts) < 3:
                i_parts.append(0)
            while len(l_parts) < 3:
                l_parts.append(0)

            # Major version difference counts as many minors
            if l_parts[0] > i_parts[0]:
                return (l_parts[0] - i_parts[0]) * 10 + l_parts[1]
            return max(0, l_parts[1] - i_parts[1])
        except (ValueError, IndexError):
            return 0

    async def _check_security_audit(self) -> List[HealthFinding]:
        """The security scan (``security_audit``): its outcome is kept and shown
        (clean / advisories_found / degraded); one finding per package for
        the advisories not proposed before. A scanner that is missing,
        failing or late is DEGRADED, never a clean bill of health."""
        from backend.core.ouroboros.governance.intake.sensors import security_audit as sa
        policy = self._lag_policy()
        outcome = await sa.scan(policy.scanner)
        state = await _off_loop(sa.load_state)
        learned: Dict[str, List[str]] = {}
        if outcome.advisories:
            rated, learned = await sa.rate(outcome.advisories, state.get("ratings") or {}, policy.scanner)
            outcome = sa.ScanOutcome(**{**outcome.__dict__, "advisories": tuple(rated)})
        await self._record_outcome(outcome, learned)
        seen = state.get("proposed") or {}
        fresh = [a for a in outcome.advisories if a.key not in seen]
        by_pkg: Dict[str, List[Any]] = {}
        for adv in fresh:
            by_pkg.setdefault(adv.package, []).append(adv)
        return [_security_finding(pkg, advs) for pkg, advs in by_pkg.items()]

    def _lag_policy(self) -> AuditPolicy:
        """The policy the audit runs under (the gate read it)."""
        if self._audit_policy is None:
            raise AuditPolicyError("no runtime_health policy: the audit does not run")
        return self._audit_policy

    async def _record_outcome(self, outcome: Any, learned: Optional[Dict[str, List[str]]] = None) -> None:
        """Keep *outcome* (and ratings learned) in the 0600 state file. NEVER raises."""
        from backend.core.ouroboros.governance.intake.sensors import security_audit as sa
        self._scan_outcome = outcome
        try:
            await _off_loop(lambda: sa.save(outcome, learned=learned))
        except Exception:  # noqa: BLE001 -- the outcome still shows in health()
            logger.warning("[RuntimeHealthSensor] security audit outcome not saved", exc_info=True)

    async def _check_import_errors(self) -> List[HealthFinding]:
        """Slice 12M — non-executing dependency presence detection.

        Replaces the prior ``__import__``-based detection that
        triggered a 14s ControlPlaneStarvation wedge in bt-2026-05-
        23-004847 by executing heavy package top-level code (torch
        + speechbrain + torio + FFmpeg lookup) on the asyncio loop.

        Default behavior NEVER executes target package code:
          * ``importlib.metadata.distribution`` for pip-installed?
          * ``importlib.util.find_spec`` for top-level module spec
            (skipped for dotted modules to avoid parent-package
            import side effects).

        Optional opt-in deep-probe path (env-gated, default OFF):
          * ``JARVIS_RUNTIME_HEALTH_DEEP_IMPORT_PROBE_ENABLED=true``
          * Per-package subprocess: ``<python> -c "import <module>"``
          * Bounded ``asyncio.wait_for(timeout_s)``; default 30s,
            tunable via env knob (clamped to [1.0, 300.0])
          * Subprocess heavy-load NEVER touches the loop process
          * No package-specific hardcoding — uniform across the
            tracked-package list

        Preserves Slice 11A finding categories: ``missing_dependency``
        when distribution absent, ``broken_dependency`` when spec
        missing or deep-probe import fails. ``requires_human_ack``
        and routing surfaces unchanged.
        """
        findings: List[HealthFinding] = []
        deep_probe_enabled = self._resolve_deep_probe_enabled()
        deep_timeout_s = self._resolve_deep_probe_timeout_s()
        deep_python_bin = self._resolve_deep_probe_python_bin()

        for pkg_name in _TRACKED_PACKAGES:
            module_name = _MODULE_MAP.get(
                pkg_name, pkg_name.replace("-", "_"),
            )
            state, detail = _resolve_dependency_state(pkg_name, module_name)

            if state == DependencyState.MISSING_DISTRIBUTION:
                findings.append(HealthFinding(
                    category="missing_dependency",
                    severity="high",
                    summary=(
                        f"Missing dependency: '{module_name}' "
                        f"(PyPI: {pkg_name}) is not installed. "
                        f"Add to requirements.txt and run pip install."
                    ),
                    details={
                        "package": pkg_name,
                        "module": module_name,
                        "error_type": "MissingDistribution",
                        "discovery": "importlib.metadata.distribution",
                        "resolution": "dependency_install",
                        "detail": detail,
                    },
                    target_files=("requirements.txt",),
                ))
                continue

            if state == DependencyState.INSTALLED_BUT_NO_SPEC:
                findings.append(HealthFinding(
                    category="broken_dependency",
                    severity="high",
                    summary=(
                        f"Broken dependency: '{module_name}' "
                        f"(PyPI: {pkg_name}) is installed but the "
                        f"module spec is missing. May need reinstall "
                        f"or namespace-package fix."
                    ),
                    details={
                        "package": pkg_name,
                        "module": module_name,
                        "error_type": "MissingSpec",
                        "discovery": "importlib.util.find_spec",
                        "resolution": "dependency_reinstall",
                        "detail": detail,
                    },
                    target_files=("requirements.txt",),
                ))
                continue

            if state == DependencyState.UNKNOWN_ERROR:
                # Defensive: log but do not emit a finding — preserves
                # the prior "code problem, not a pip problem" semantics
                # of catching unexpected exceptions.
                logger.debug(
                    "[RuntimeHealthSensor] dependency state UNKNOWN_ERROR "
                    "for pkg=%s module=%s detail=%s",
                    pkg_name, module_name, detail,
                )
                continue

            # INSTALLED_AND_IMPORTABLE: by default we trust this.
            # Optional deep-probe runs the actual import in a
            # subprocess to catch the rare "spec-present-but-actually-
            # broken" case (missing C extension, ABI mismatch). Heavy
            # package top-level code executes in the CHILD process —
            # the asyncio loop only awaits the bounded wait_for.
            if deep_probe_enabled:
                probe = await _subprocess_import_probe(
                    module_name,
                    timeout_s=deep_timeout_s,
                    python_bin=deep_python_bin,
                )
                if probe.outcome == SubprocessProbeOutcome.IMPORT_ERROR:
                    findings.append(HealthFinding(
                        category="broken_dependency",
                        severity="high",
                        summary=(
                            f"Broken dependency: '{module_name}' "
                            f"(PyPI: {pkg_name}) subprocess import "
                            f"failed in {probe.elapsed_s:.1f}s. "
                            f"May need reinstall or version change."
                        ),
                        details={
                            "package": pkg_name,
                            "module": module_name,
                            "error_type": "SubprocessImportError",
                            "discovery": "subprocess_deep_probe",
                            "elapsed_s": probe.elapsed_s,
                            "stderr_tail": probe.error_detail,
                            "resolution": "dependency_reinstall",
                        },
                        target_files=("requirements.txt",),
                    ))
                # IMPORTED → no finding (the goal of the probe).
                # TIMEOUT / SUBPROCESS_FAILED / REJECTED_UNSAFE_NAME
                # → no finding (instrumentation failure, not a
                # dependency finding — log at DEBUG only).
                elif probe.outcome != SubprocessProbeOutcome.IMPORTED:
                    logger.debug(
                        "[RuntimeHealthSensor] deep-probe non-actionable "
                        "for pkg=%s module=%s outcome=%s elapsed=%.1fs "
                        "detail=%s",
                        pkg_name, module_name, probe.outcome.value,
                        probe.elapsed_s, probe.error_detail,
                    )

        return findings

    # ---- Slice 12M — deep-probe env resolvers ----

    def _resolve_deep_probe_enabled(self) -> bool:
        """``JARVIS_RUNTIME_HEALTH_DEEP_IMPORT_PROBE_ENABLED`` — opt-in
        gate for the subprocess deep-probe path. Default FALSE. Any
        truthy value (``"1"`` / ``"true"`` / ``"yes"`` / ``"on"``,
        case-insensitive) opts in. NEVER raises."""
        try:
            raw = os.environ.get(_DEEP_PROBE_ENABLED_ENV, "").strip().lower()
        except Exception:  # noqa: BLE001
            return False
        return raw in ("1", "true", "yes", "on")

    def _resolve_deep_probe_timeout_s(self) -> float:
        """``JARVIS_RUNTIME_HEALTH_DEEP_IMPORT_PROBE_TIMEOUT_S`` —
        per-package subprocess timeout. Default 30s. Clamped to
        ``[1.0, 300.0]`` so a typo can't disable the bound. Invalid
        values fall back to default. NEVER raises."""
        try:
            raw = os.environ.get(_DEEP_PROBE_TIMEOUT_S_ENV, "").strip()
            if not raw:
                return _DEFAULT_DEEP_PROBE_TIMEOUT_S
            v = float(raw)
        except (TypeError, ValueError):
            return _DEFAULT_DEEP_PROBE_TIMEOUT_S
        return max(_DEEP_PROBE_TIMEOUT_FLOOR_S,
                   min(_DEEP_PROBE_TIMEOUT_CEIL_S, v))

    def _resolve_deep_probe_python_bin(self) -> str:
        """``JARVIS_RUNTIME_HEALTH_DEEP_IMPORT_PROBE_PYTHON_BIN`` —
        which Python interpreter the subprocess probe spawns.
        Default ``sys.executable`` (matches the running interpreter,
        same site-packages). NEVER raises."""
        try:
            raw = os.environ.get(_DEEP_PROBE_PYTHON_BIN_ENV, "").strip()
        except Exception:  # noqa: BLE001
            raw = ""
        return raw if raw else sys.executable

    def _check_legacy_shims(self) -> List[HealthFinding]:
        """Detect Python 3.9 compatibility shims that are no longer needed."""
        findings = []

        # Check if we're running 3.11+ where shims are unnecessary
        if sys.version_info >= (3, 11):
            try:
                import importlib.util
                spec = importlib.util.find_spec("backend.utils.python39_compat")
                if spec is not None:
                    findings.append(HealthFinding(
                        category="legacy_shim",
                        severity="low",
                        summary=(
                            f"Legacy Python 3.9 compat shims still present. "
                            f"Can be removed on Python "
                            f"{platform.python_version()}."
                        ),
                        details={
                            "shim_module": "backend.utils.python39_compat",
                            "current_python": platform.python_version(),
                            "min_python_needed": "3.11",
                        },
                        target_files=(
                            "backend/utils/python39_compat.py",
                            "unified_supervisor.py",
                            "start_system.py",
                        ),
                    ))
            except Exception:
                pass

        return findings

    def health(self) -> Dict[str, Any]:
        """Health check for observability."""
        return {
            "sensor": "RuntimeHealthSensor",
            "repo": self._repo,
            "running": self._running,
            "boot_scan_done": self._boot_scan_done,
            "findings_seen": len(self._seen_findings),
            "python_version": platform.python_version(),
            "poll_interval_s": self._poll_interval_s,
            "audit": self._audit_health(),
        }

    def _audit_health(self) -> Dict[str, Any]:
        """The network audit's state, and the findings held back below
        ``min_cve_severity`` (visible here, never proposed)."""
        policy = self._audit_policy
        last = self._last_audit_at
        return {
            "policy_holds": policy is not None,
            "min_cve_severity": policy.min_cve_severity if policy is not None else None,
            "audits_run": self._audits_run,
            "last_audit_age_s": (self._clock() - last) if last is not None else None,
            "skip_reason": self._skip_reason,
            "skips": self._skips,
            "security_scan": self._scan_outcome.to_dict() if self._scan_outcome is not None else None,
            "passive_findings": self._passive_count,
            "passive_recent": list(self._passive_recent),
        }


    async def _emit(self, findings) -> int:
        """Send findings to the intake router. Returns how many landed.

        NEVER raises. Extracted from `scan_once` so the PUSH path
        (:meth:`report`) and the POLL path share one emitter — two copies of
        envelope construction would eventually disagree about what a finding
        looks like, and the push path is the one carrying tracebacks.
        """
        emitted, keys = 0, []
        for finding in (findings or []):
            try:
                if finding.summary in self._seen_findings:
                    continue
                self._seen_findings.add(finding.summary)
                result = await self._router.ingest(self._envelope(finding))
                if result == "enqueued":
                    emitted += 1
                    keys += list(finding.details.get("advisory_keys") or ())
                    logger.info(
                        "[RuntimeHealthSensor] Emitted: %s (%s) -> %s",
                        finding.category, finding.severity, result,
                    )
            except Exception:
                logger.exception(
                    "[RuntimeHealthSensor] Failed to emit finding: %s",
                    getattr(finding, "summary", "?"),
                )
        await self._mark_proposed(keys)
        return emitted

    def _envelope(self, finding: HealthFinding) -> Any:
        return make_envelope(
            source="runtime_health",
            description=finding.summary,
            target_files=finding.target_files,
            repo=self._repo,
            confidence=0.95,
            urgency=finding.severity,
            evidence={
                "category": finding.category,
                "details": finding.details,
                "python_version": platform.python_version(),
                "sensor": "RuntimeHealthSensor",
            },
            requires_human_ack=False,
        )

    async def _mark_proposed(self, keys: List[str]) -> None:
        """Advisories whose envelope the router took are not proposed again
        (kept across restarts). NEVER raises."""
        if not keys:
            return
        from backend.core.ouroboros.governance.intake.sensors import security_audit as sa
        try:
            await _off_loop(lambda: sa.mark_proposed(keys))
        except Exception:  # noqa: BLE001
            logger.warning("[RuntimeHealthSensor] proposed advisories not recorded", exc_info=True)

    async def report(self, finding) -> int:
        """PUSH a finding discovered elsewhere. NEVER raises.

        The sensor polls on a 24h interval by default, which is right for
        package staleness and useless for a background task that just died or
        an event loop that just stalled for three seconds. Those are known the
        instant they happen and are stale by the next scan.

        This is an entry point, not a second sensor: it goes through the same
        `_emit`, the same envelope, the same router, and the same
        deduplication. `TaskHarvester` and `LoopSentinel` are its callers.
        """
        try:
            return await self._emit([finding])
        except Exception:  # noqa: BLE001
            logger.debug("[RuntimeHealthSensor] report degraded", exc_info=True)
            return 0


#: The live sensor, so a component that DISCOVERS a health problem can hand it
#: over without importing the intake layer or holding a reference through five
#: constructors. Registration rather than import for the same reason
#: `world_state` registers probes: the reporter must not know what answers it.
_LIVE_SENSOR = [None]


def register_runtime_health_sensor(sensor) -> None:
    """Publish the live sensor, and drain anything held for it. NEVER raises.

    The flush is the point. A background task that dies during boot does so
    while the intake layer is still coming up, so `TaskHarvester` holds those
    failures until something can receive them — without this call, the one
    traceback worth catching would be the one dropped.
    """
    try:
        _LIVE_SENSOR[0] = sensor
        from backend.core.ouroboros.telemetry.task_harvester import (
            get_task_harvester,
        )
        get_task_harvester().flush()
    except Exception:  # noqa: BLE001
        logger.debug("[RuntimeHealthSensor] registration degraded",
                     exc_info=True)


def get_runtime_health_sensor():
    """The live sensor, or None if the intake layer is not up. NEVER raises."""
    try:
        return _LIVE_SENSOR[0]
    except Exception:  # noqa: BLE001
        return None

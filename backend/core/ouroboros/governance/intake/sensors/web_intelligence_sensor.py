"""
WebIntelligenceSensor — Proactive security advisory monitoring.

If a CVE drops for aiohttp and nobody files an issue, Ouroboros never knows.
This sensor asks PyPI about every package in the running environment, at the
version actually installed, and raises one operation per vulnerable package.

WHY THE VERSION IS IN THE URL
-----------------------------
``/pypi/{name}/json`` lists the advisories of the LATEST release, which is
almost always clean. ``/pypi/{name}/{version}/json`` lists those of THAT
version. The sensor asked the first question for seven months and found nothing
while 99 advisories stood against the installed tree. PyPI has already matched
the version, so nothing here second-guesses it with a range comparison.

WHY ONE OPERATION PER PACKAGE
-----------------------------
An advisory is not a unit of work: 72 advisories against aiohttp are all fixed
by one version bump. The target version is PROVEN, not computed. Fix versions
from different advisories can sit on different release branches, so the highest
"lowest fix" may itself be affected; each candidate is asked the same question
PyPI answered about the installed version.

WHY THE OPERATOR DECIDES
------------------------
A dependency upgrade can break an environment in ways a passing test run does
not show. ``requires_human_ack`` is NOT the mechanism: it parks the envelope in
an in-memory store nothing drains. The op runs, so the operator reviews a real
diff, and ``external_telemetry_guard.op_taint_sources`` holds it for a human at
both GATE paths and in the Sentinel because of the source it was born from.

Boundary Principle:
  Deterministic: HTTP fetch, JSON parse, grouping, candidate verification.
  Agentic: editing the manifests, through the Ouroboros pipeline.

Follows the implicit sensor protocol: start(), stop(), scan_once().
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from importlib import metadata
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple
from urllib.parse import quote

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from backend.core.ouroboros.governance.cooperative_fs_io import is_offload_error, offload
from backend.core.ouroboros.governance.durable_io import atomic_write_text
from backend.core.ouroboros.governance.external_telemetry_guard import sanitize_text
from backend.core.ouroboros.governance.intake.intent_envelope import make_envelope
from backend.core.ouroboros.governance.intake.sensors.emission_control import (
    TokenBucket,
    env_flag,
    env_num,
)

logger = logging.getLogger(__name__)

LEDGER_SCHEMA_VERSION = "web_intel_ledger.1"

#: Router answers meaning the op is in the organism's hands. Anything else
#: (backpressure, a shed) is left unrecorded and offered again on the next scan.
_DELIVERED = frozenset({"enqueued", "queued_behind"})
_SEVERITY_ORDER = ("low", "normal", "high", "critical")
_ADVISORY_SUMMARY_CHARS = 200
_ADVISORY_IDS_IN_DESCRIPTION = 5
_DAY_S = 86400.0


# ---------------------------------------------------------------------------
# Configuration: read live, so a changed knob is believed without a restart
# ---------------------------------------------------------------------------

def sensor_enabled() -> bool:
    return env_flag("JARVIS_WEB_INTEL_ENABLED", "1")


def poll_interval_s() -> float:
    return env_num("JARVIS_WEB_INTEL_INTERVAL_S", _DAY_S, 60.0, 30 * _DAY_S)


def _boot_delay_s() -> float:
    return env_num("JARVIS_WEB_INTEL_BOOT_DELAY_S", 60.0, 0.0, 3600.0)


def _retry_base_s() -> float:
    return env_num("JARVIS_WEB_INTEL_RETRY_S", 900.0, 30.0, _DAY_S)


def _renotify_s() -> float:
    """A raised package still vulnerable after this is raised again, because an
    op can die in generation as easily as be refused. 0 disables."""
    return env_num("JARVIS_WEB_INTEL_RENOTIFY_S", 7 * _DAY_S, 0.0, 365 * _DAY_S)


def _concurrency() -> int:
    return int(env_num("JARVIS_WEB_INTEL_CONCURRENCY", 8, 1, 64))


def _timeout_s() -> float:
    return env_num("JARVIS_WEB_INTEL_TIMEOUT_S", 15.0, 1.0, 120.0)


def _max_candidates() -> int:
    return int(env_num("JARVIS_WEB_INTEL_MAX_CANDIDATES", 12, 1, 100))


def _max_target_files() -> int:
    return int(env_num("JARVIS_WEB_INTEL_MAX_TARGET_FILES", 8, 1, 64))


def _max_emit_per_scan() -> int:
    return int(env_num("JARVIS_WEB_INTEL_MAX_EMIT_PER_SCAN", 5, 0, 500))


def _bucket_capacity() -> float:
    return env_num("JARVIS_WEB_INTEL_BUCKET_CAPACITY", 10.0, 0.0, 1000.0)


def _bucket_refill_per_s() -> float:
    return env_num("JARVIS_WEB_INTEL_BUCKET_PER_DAY", 10.0, 0.0, 10000.0) / _DAY_S


def _confidence() -> float:
    return env_num("JARVIS_WEB_INTEL_CONFIDENCE", 0.95, 0.0, 1.0)


def _pypi_base() -> str:
    return (os.environ.get("JARVIS_WEB_INTEL_PYPI_BASE", "") or "https://pypi.org/pypi").rstrip("/")


def _manifest_glob() -> str:
    return (os.environ.get("JARVIS_WEB_INTEL_MANIFEST_GLOB", "") or "*requirements*.txt").strip()


# ---------------------------------------------------------------------------
# Advisories (pure)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Advisory:
    """One flaw. PyPI lists a flaw once per database (PYSEC, GHSA), linked by
    aliases, so counting rows counts the same flaw several times."""
    ids: Tuple[str, ...]
    fixed_in: Tuple[Version, ...]
    severity: str
    summary: str


@dataclass(frozen=True)
class PackageFinding:
    """One vulnerable package and the version that clears it."""
    package: str
    installed_version: str
    advisories: Tuple[Advisory, ...]
    target_version: str          # "" when no release clears the advisories
    target_is_clean: bool        # False: clears these, but has advisories of its own
    target_files: Tuple[str, ...]
    declared: bool               # False: transitive, no manifest names it

    @property
    def advisory_ids(self) -> Tuple[str, ...]:
        return tuple(sorted({i for a in self.advisories for i in a.ids}))

    @property
    def severity(self) -> str:
        return max((a.severity for a in self.advisories), key=_SEVERITY_ORDER.index,
                   default="normal")

    @property
    def major_change(self) -> bool:
        return bool(self.target_version) and (
            Version(self.target_version).major != Version(self.installed_version).major)


def _installed_packages(
    project_root: str, requirements_path: str, always_check: Tuple[str, ...],
) -> List[Tuple[str, str]]:
    """(package, installed version) for the always-check list plus every
    package ``requirements_path`` names. ``importlib.metadata`` scans every
    distribution on ``sys.path`` per lookup -- 720 ms on the event loop
    (py-spy 2026-10-20) -- so this runs on the process pool; module-level so
    it pickles. Deterministic, no inference."""
    from importlib.metadata import version as get_version
    packages: Dict[str, str] = {}
    for pkg in always_check:
        try:
            packages[pkg] = get_version(pkg)
        except Exception:  # noqa: BLE001 — not installed
            pass
    req_path = Path(project_root) / requirements_path
    try:
        lines = req_path.read_text().splitlines() if req_path.exists() else []
    except Exception:  # noqa: BLE001
        lines = []
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or line.startswith("-"):
            continue
        # Parse "package==version" or "package>=version"
        match = re.match(r"^([a-zA-Z0-9_.-]+)", line)
        if match:
            pkg = match.group(1).lower()
            if pkg not in packages:
                try:
                    packages[pkg] = get_version(pkg)
                except Exception:  # noqa: BLE001
                    pass
    return list(packages.items())


#: The only ``info`` fields the sensor reads. The document's ``info`` carries
#: the project's whole README, so nothing else crosses back from the pool.
_RELEASE_INFO_KEYS = ("version", "yanked", "requires_python")


def _release_document(raw: bytes) -> Dict[str, Any]:
    """The parts of a PyPI release document the sensor reads: ``info`` (only
    :data:`_RELEASE_INFO_KEYS`) and ``vulnerabilities``. The document carries
    the project's README and file list (hundreds of KB for a large package),
    so it is parsed on the process pool and only this comes back. A document
    that is not a JSON object comes back as ``{}`` (read as a failed read)."""
    data = json.loads(raw)
    if not isinstance(data, dict):
        return {}
    info = data.get("info") if isinstance(data.get("info"), dict) else {}
    vulns = data.get("vulnerabilities")
    return {
        "info": {k: info[k] for k in _RELEASE_INFO_KEYS if k in info},
        "vulnerabilities": list(vulns) if isinstance(vulns, list) else [],
    }


@dataclass
class ScanReport:
    """What one scan actually established. A failed read is never a clean one."""
    checked: int = 0
    not_indexed: int = 0
    failed: int = 0
    vulnerable: int = 0
    advisories: int = 0
    no_fix: int = 0
    no_manifest: int = 0
    raised: int = 0
    suppressed: int = 0
    throttled: int = 0
    undelivered: int = 0
    failed_packages: List[str] = field(default_factory=list)

    @property
    def degraded(self) -> bool:
        return self.failed > 0


def _classify_severity(row: Dict[str, Any]) -> str:
    severity = row.get("severity", "")
    if isinstance(severity, str):
        lowered = severity.lower()
        for level in ("critical", "high", "low"):
            if level in lowered:
                return level
    # PyPI usually omits severity. Anything with a CVE or GHSA id is assumed
    # serious until a human has read it.
    names = [str(row.get("id", ""))] + [str(a) for a in row.get("aliases") or ()]
    if any(n.startswith(("CVE-", "GHSA-")) for n in names):
        return "high"
    return "normal"


def _parse_versions(raw: Iterable[Any]) -> Tuple[Version, ...]:
    out = []
    for value in raw or ():
        try:
            out.append(Version(str(value)))
        except InvalidVersion:
            continue
    return tuple(sorted(set(out)))


def group_advisories(rows: Sequence[Any]) -> Tuple[Advisory, ...]:
    """Withdrawn rows dropped; rows sharing any id or alias merged into one
    flaw. Transitive: A~B and B~C are one flaw whatever order they arrive in."""
    groups: List[Tuple[Set[str], List[Dict[str, Any]]]] = []
    for row in rows or ():
        if not isinstance(row, dict) or row.get("withdrawn"):
            continue
        names = {str(n) for n in [row.get("id"), *(row.get("aliases") or ())] if n}
        if not names:
            continue
        merged_names, merged_rows = set(names), [row]
        rest = []
        for group_names, group_rows in groups:
            if group_names & merged_names:
                merged_names |= group_names
                merged_rows += group_rows
            else:
                rest.append((group_names, group_rows))
        groups = rest + [(merged_names, merged_rows)]
    out = []
    for names, group_rows in groups:
        summary = next((str(r.get("summary") or r.get("details") or "") for r in group_rows
                        if r.get("summary") or r.get("details")), "")
        out.append(Advisory(
            ids=tuple(sorted(names)),
            fixed_in=tuple(sorted({v for r in group_rows for v in _parse_versions(r.get("fixed_in"))})),
            severity=max((_classify_severity(r) for r in group_rows), key=_SEVERITY_ORDER.index),
            summary=sanitize_text(summary, _ADVISORY_SUMMARY_CHARS),
        ))
    return tuple(sorted(out, key=lambda a: a.ids))


async def _grouped(rows: Sequence[Any]) -> Tuple[Advisory, ...]:
    """:func:`group_advisories`, off the event loop. Each advisory's text is
    scrubbed whole before it is cut (``sanitize_text``: up to 262 144
    characters through the redactor, in pure Python), for every advisory of
    every installed package: on the loop that was 16 stalls in a row and
    71.8 s of them, the longest 13.4 s (bt-2026-12-03-185656, 11:05:56 to
    11:06:43). What it raises, it raises here, as it did inline -- an
    advisory that cannot be scrubbed is never read as "no advisory"."""
    from backend.core.async_offload import call_off_loop  # noqa: PLC0415

    return await call_off_loop(group_advisories, rows)


def fix_candidates(installed: Version, advisories: Sequence[Advisory],
                   latest: Optional[Version]) -> Tuple[Version, ...]:
    """Fix versions that could clear everything, lowest first, ending with the
    latest release. No version below an advisory's lowest fix past ``installed``
    can clear that advisory. A flaw with no fix does not constrain the search."""
    lowest = [min(later) for later in
              ([v for v in a.fixed_in if v > installed] for a in advisories) if later]
    floor = max(lowest, default=None)
    pool = {v for a in advisories for v in a.fixed_in if v > installed}
    if latest is not None and latest > installed:
        pool.add(latest)
    final = {v for v in pool if (floor is None or v >= floor) and not v.is_prerelease}
    return tuple(sorted(final))


def _runs_here(info: Dict[str, Any]) -> bool:
    """Does this release install on this interpreter? An unreadable marker is
    not a reason to refuse a security fix."""
    raw = info.get("requires_python") or ""
    if not raw:
        return True
    try:
        return "%d.%d.%d" % sys.version_info[:3] in SpecifierSet(str(raw))
    except InvalidSpecifier:
        return True


# ---------------------------------------------------------------------------
# Manifests and the environment (blocking: always behind offload)
# ---------------------------------------------------------------------------

def _tracked_manifests(root: Path, pattern: str, timeout_s: float) -> List[str]:
    """Repo-relative manifest paths, most general first: shallowest, then the
    shortest name, since a qualified sibling (``requirements-mavsim.txt``) serves
    one purpose. Git answers without walking a tree this size; outside a
    repository, only the root is searched."""
    try:
        done = subprocess.run(
            ["git", "-C", str(root), "ls-files", "--", pattern, f"**/{pattern}"],
            capture_output=True, text=True, timeout=timeout_s, check=True,
        )
        paths = {line.strip() for line in done.stdout.splitlines() if line.strip()}
    except (OSError, subprocess.SubprocessError):
        paths = {p.name for p in root.glob(pattern) if p.is_file()}
    return sorted(paths, key=lambda p: (p.count("/"), len(p), p))


def read_manifests(root: Path, pattern: str, timeout_s: float
                   ) -> Tuple[List[str], Dict[str, List[Tuple[str, SpecifierSet]]]]:
    """``(manifest paths, canonical name -> [(path, specifier)])``. A line that
    is not a requirement (an option, an include, a URL) declares nothing here."""
    paths = _tracked_manifests(root, pattern, timeout_s)
    declared: Dict[str, List[Tuple[str, SpecifierSet]]] = {}
    for rel in paths:
        try:
            lines = (root / rel).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            text = line.split(" #", 1)[0].strip()
            if not text or text.startswith(("#", "-")):
                continue
            try:
                req = Requirement(text)
            except InvalidRequirement:
                continue
            declared.setdefault(canonicalize_name(req.name), []).append((rel, req.specifier))
    return paths, declared


def installed_distributions() -> List[Tuple[str, str]]:
    """Every distribution in the running environment, as PyPI would name it.
    A local version segment (``2.5.1+cu124``) is not a release PyPI knows."""
    found: Dict[str, str] = {}
    for dist in metadata.distributions():
        try:
            name, raw = dist.metadata["Name"], dist.version
            if name and raw:
                found[canonicalize_name(name)] = Version(raw).public
        except (InvalidVersion, KeyError, TypeError, ValueError, OSError):
            continue
    return sorted(found.items())


def select_target_files(package_specs: Sequence[Tuple[str, SpecifierSet]], manifests: Sequence[str],
                        target: str, limit: int) -> Tuple[Tuple[str, ...], bool]:
    """``(files to edit, declared)``. Only a manifest that would refuse the fix
    needs editing: ``aiohttp>=3.9`` already admits it, ``aiohttp==3.9.1`` does
    not. When every declaration admits it, the installed version is merely
    stale, so the declarations are what gets raised. A transitive package is
    constrained from the shallowest manifest."""
    if not package_specs:
        return tuple(manifests[:1]), False
    files = list(dict.fromkeys(p for p, _ in package_specs))
    if target:
        refusing = list(dict.fromkeys(
            p for p, spec in package_specs
            if not spec.contains(target, prereleases=True)))
        files = refusing or files
    return tuple(files[:limit]), True


# ---------------------------------------------------------------------------
# The ledger: what the operator has already been asked, across restarts
# ---------------------------------------------------------------------------

class AdvisoryLedger:
    """``{package: {"ids": [...], "raised_unix": t}}``. Wall clock, because a
    monotonic stamp is garbage after a reboot. Unreadable means empty and a
    warning: the bucket bounds what re-raising costs, and silence here would
    hide a vulnerability."""

    def __init__(self, project_root: Path) -> None:
        raw = (os.environ.get("JARVIS_WEB_INTEL_LEDGER_PATH", "") or "").strip()
        path = Path(raw) if raw else project_root / ".jarvis" / "web_intel_advisories.json"
        try:
            from backend.core.ouroboros.governance.workspace_resolver import resolve_durable_path
            path = Path(resolve_durable_path(path))
        except Exception:  # noqa: BLE001 -- the unresolved path still works
            pass
        self.path = path
        self.entries: Dict[str, Dict[str, Any]] = {}

    def load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            packages = raw["packages"]
            self.entries = {
                str(name): {"ids": sorted(str(i) for i in entry["ids"]),
                            "raised_unix": float(entry["raised_unix"])}
                for name, entry in packages.items()
            }
        except FileNotFoundError:
            self.entries = {}
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            logger.warning("[WebIntelSensor] Ledger %s unreadable (%s): starting empty",
                           self.path, exc)
            self.entries = {}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(self.path, json.dumps(
            {"schema_version": LEDGER_SCHEMA_VERSION, "packages": self.entries},
            indent=2, sort_keys=True,
        ))

    def should_raise(self, finding: PackageFinding, now: float) -> bool:
        entry = self.entries.get(finding.package)
        if entry is None or set(finding.advisory_ids) - set(entry["ids"]):
            return True
        renotify = _renotify_s()
        return renotify > 0 and now - entry["raised_unix"] >= renotify

    def record(self, finding: PackageFinding, now: float) -> None:
        self.entries[finding.package] = {
            "ids": list(finding.advisory_ids), "raised_unix": now,
        }

    def forget_cleared(self, still_open: Set[str], unread: Set[str]) -> None:
        """A package that read clean is forgotten, so a later advisory is news.
        A package whose read FAILED says nothing either way and stays."""
        self.entries = {name: entry for name, entry in self.entries.items()
                        if name in still_open or name in unread}


# ---------------------------------------------------------------------------
# The sensor
# ---------------------------------------------------------------------------

class WebIntelligenceSensor:
    """Proactive security advisory sensor for the Ouroboros intake layer."""

    def __init__(
        self,
        repo: str,
        router: Any,
        project_root: Optional[Path] = None,
    ) -> None:
        self._repo = repo
        self._router = router
        self._project_root = Path(project_root) if project_root is not None else Path(".")
        self._running = False
        self._task: Optional[asyncio.Task] = None
        self._session: Optional[Any] = None
        self._ledger = AdvisoryLedger(self._project_root)
        self._ledger_loaded = False
        self._bucket = TokenBucket(_bucket_capacity, _bucket_refill_per_s)
        self._scans = 0
        self._consecutive_degraded = 0
        self._last_report: Optional[ScanReport] = None
        self._last_scan_unix = 0.0

    async def start(self) -> None:
        """Spawn background polling loop."""
        if not sensor_enabled():
            logger.info("[WebIntelSensor] Disabled by JARVIS_WEB_INTEL_ENABLED")
            return
        self._running = True
        self._task = asyncio.create_task(
            self._poll_loop(), name=f"web_intel_sensor_{self._repo}"
        )
        logger.info(
            "[WebIntelSensor] Started for repo=%s poll_interval=%ds",
            self._repo, poll_interval_s(),
        )

    def stop(self) -> None:
        """Signal polling loop to exit."""
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
        logger.info("[WebIntelSensor] Stopped for repo=%s", self._repo)

    def _next_delay_s(self) -> float:
        """A degraded scan is retried sooner, backing off to the normal poll: a
        vulnerability should not wait a day because of one network blip, and an
        outage should not be hammered."""
        interval = poll_interval_s()
        if not self._consecutive_degraded:
            return interval
        return min(interval, _retry_base_s() * (2 ** (self._consecutive_degraded - 1)))

    async def _poll_loop(self) -> None:
        """Main polling loop: initial delay, then adaptive."""
        try:
            await asyncio.sleep(_boot_delay_s())
            while self._running:
                try:
                    await self.scan_once()
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001
                    self._consecutive_degraded += 1
                    logger.exception("[WebIntelSensor] Poll error")
                await asyncio.sleep(self._next_delay_s())
        except asyncio.CancelledError:
            pass
        finally:
            if self._session is not None and not self._session.closed:
                await asyncio.shield(self._session.close())

    async def _get_session(self) -> Any:
        """Lazy-init persistent aiohttp session."""
        if self._session is None or self._session.closed:
            import aiohttp
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=_timeout_s()),
            )
        return self._session

    async def _get_json(self, url: str) -> Tuple[int, Any]:
        """``(status, body)``. Raises on transport failure. The body is parsed
        off the loop (:func:`_release_document`); a parse that fails there
        comes back as ``None``, which :meth:`_release` reads as failed."""
        session = await self._get_session()
        async with session.get(url) as resp:
            if resp.status != 200:
                return resp.status, None
            raw = await resp.read()
        doc = await offload(_release_document, raw, cpu_bound=True)
        return 200, (None if is_offload_error(doc) or not doc else doc)

    async def _release(self, name: str, version: str, gate: asyncio.Semaphore
                       ) -> Tuple[str, Optional[Dict[str, Any]]]:
        """``("ok", body)``, ``("missing", None)`` or ``("failed", None)``. Only
        a 404 means PyPI does not have it; a 429 or a 503 means we do not know."""
        url = f"{_pypi_base()}/{quote(name, safe='')}/{quote(version, safe='')}/json"
        try:
            async with gate:
                status, body = await self._get_json(url)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 -- transport, timeout or bad JSON
            logger.debug("[WebIntelSensor] %s==%s: %s", name, version, type(exc).__name__)
            return "failed", None
        if status == 404:
            return "missing", None
        if status != 200 or not isinstance(body, dict):
            logger.debug("[WebIntelSensor] %s==%s: HTTP %s", name, version, status)
            return "failed", None
        return "ok", body

    async def _resolve_target(self, name: str, installed: str, advisories: Sequence[Advisory],
                              latest_raw: Any, gate: asyncio.Semaphore) -> Tuple[str, bool]:
        """The lowest release that PyPI says is clean, else the lowest that at
        least clears these advisories. ``("", False)`` when none does. Lowest,
        because the operator is approving a security fix, not a modernisation."""
        latest: Optional[Version] = None
        try:
            latest = Version(str(latest_raw)) if latest_raw else None
        except InvalidVersion:
            pass
        known = {i for a in advisories for i in a.ids}
        partial = ""
        for candidate in fix_candidates(Version(installed), advisories, latest)[:_max_candidates()]:
            state, body = await self._release(name, str(candidate), gate)
            if state != "ok" or body is None:
                continue
            info = body.get("info") or {}
            if info.get("yanked") or not _runs_here(info):
                continue
            remaining = await _grouped(body.get("vulnerabilities") or ())
            if not remaining:
                return str(candidate), True
            if not partial and not any(known & set(a.ids) for a in remaining):
                partial = str(candidate)
        return partial, False

    async def _check_package(
        self, name: str, installed: str, gate: asyncio.Semaphore, report: ScanReport,
        manifests: Sequence[str], declared: Dict[str, List[Tuple[str, SpecifierSet]]],
    ) -> Optional[PackageFinding]:
        state, body = await self._release(name, installed, gate)
        if state == "missing":
            report.not_indexed += 1  # a local or private package
            return None
        if state != "ok" or body is None:
            report.failed += 1
            report.failed_packages.append(name)
            return None
        report.checked += 1
        advisories = await _grouped(body.get("vulnerabilities") or ())
        if not advisories:
            return None
        target, clean = await self._resolve_target(
            name, installed, advisories, (body.get("info") or {}).get("version"), gate)
        files, is_declared = select_target_files(
            declared.get(name, ()), manifests, target, _max_target_files())
        return PackageFinding(
            package=name, installed_version=installed, advisories=advisories,
            target_version=target, target_is_clean=clean,
            target_files=files, declared=is_declared,
        )

    async def scan_once(self) -> List[PackageFinding]:
        """One full scan. Emits envelopes for news; always reports what it saw."""
        if not self._ledger_loaded:
            await offload(self._ledger.load)
            self._ledger_loaded = True
        report = ScanReport()
        packages = await offload(installed_distributions)
        manifests, declared = await offload(
            read_manifests, self._project_root, _manifest_glob(), _timeout_s())
        gate = asyncio.Semaphore(_concurrency())
        results = await asyncio.gather(*(
            self._check_package(name, version, gate, report, manifests, declared)
            for name, version in packages
        ))
        findings = [f for f in results if f is not None]
        report.vulnerable = len(findings)
        report.advisories = sum(len(f.advisories) for f in findings)

        await self._emit(findings, report)

        self._ledger.forget_cleared({f.package for f in findings}, set(report.failed_packages))
        try:
            await offload(self._ledger.save)
        except Exception as exc:  # noqa: BLE001 -- memory still dedups this process
            logger.warning("[WebIntelSensor] Ledger not saved to %s: %s", self._ledger.path, exc)

        self._scans += 1
        self._last_report = report
        self._last_scan_unix = time.time()
        self._consecutive_degraded = self._consecutive_degraded + 1 if report.degraded else 0
        line = ("[WebIntelSensor] Scan %s: packages=%d checked=%d not_indexed=%d failed=%d "
                "vulnerable=%d advisories=%d raised=%d suppressed=%d throttled=%d "
                "undelivered=%d no_fix=%d no_manifest=%d")
        args = ("DEGRADED" if report.degraded else "complete", len(packages), report.checked,
                report.not_indexed, report.failed, report.vulnerable, report.advisories,
                report.raised, report.suppressed, report.throttled, report.undelivered,
                report.no_fix, report.no_manifest)
        (logger.warning if report.degraded else logger.info)(line, *args)
        return findings

    async def _emit(self, findings: Sequence[PackageFinding], report: ScanReport) -> None:
        """Worst first, so a throttle costs the least important. A finding not
        delivered stays out of the ledger and is offered again next scan."""
        now = time.time()
        cap = _max_emit_per_scan()
        ordered = sorted(findings, key=lambda f: (
            -_SEVERITY_ORDER.index(f.severity), -len(f.advisories), f.package))
        for finding in ordered:
            if not finding.target_version:
                report.no_fix += 1
                logger.warning(
                    "[WebIntelSensor] %s==%s has %d advisories and no release clears them: %s",
                    finding.package, finding.installed_version, len(finding.advisories),
                    ", ".join(finding.advisory_ids[:_ADVISORY_IDS_IN_DESCRIPTION]),
                )
                continue
            if not finding.target_files:
                report.no_manifest += 1
                logger.warning("[WebIntelSensor] %s: no manifest to edit", finding.package)
                continue
            if not self._ledger.should_raise(finding, now):
                report.suppressed += 1
                continue
            if report.raised >= cap or not self._bucket.take():
                report.throttled += 1
                continue
            try:
                result = await self._router.ingest(self._envelope(finding))
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.exception("[WebIntelSensor] Failed to emit: %s", finding.package)
                result = "error"
            if result in _DELIVERED:
                report.raised += 1
                self._ledger.record(finding, now)
                logger.info(
                    "[WebIntelSensor] Advisory op: %s %s -> %s (%d advisories, %s) %s",
                    finding.package, finding.installed_version, finding.target_version,
                    len(finding.advisories), finding.severity, result,
                )
            else:
                report.undelivered += 1

    def _envelope(self, finding: PackageFinding) -> Any:
        """No advisory prose in the description: it becomes the op's prompt, and
        a version bump needs names and numbers, not a stranger's paragraph."""
        count = len(finding.advisories)
        ids = ", ".join(finding.advisory_ids[:_ADVISORY_IDS_IN_DESCRIPTION])
        parts = [
            f"Security upgrade: raise {finding.package} from "
            f"{finding.installed_version} to {finding.target_version}, which clears "
            f"{count} advisor{'y' if count == 1 else 'ies'} ({ids}).",
            f"Change only this package's requirement in: {', '.join(finding.target_files)}.",
        ]
        if not finding.declared:
            parts.append("It is a transitive dependency: add it as a constraint.")
        if finding.major_change:
            parts.append("This crosses a major version: check callers for breaking changes.")
        if not finding.target_is_clean:
            parts.append("The target clears these advisories but has others of its own.")
        return make_envelope(
            source="security_advisory",
            description=" ".join(parts),
            target_files=finding.target_files,
            repo=self._repo,
            confidence=_confidence(),
            urgency=finding.severity,
            evidence={
                "category": "security_advisory",
                "package": finding.package,
                "installed_version": finding.installed_version,
                "target_version": finding.target_version,
                "target_is_clean": finding.target_is_clean,
                "major_change": finding.major_change,
                "declared": finding.declared,
                "advisory_ids": list(finding.advisory_ids),
                "advisory_count": count,
                "summaries": [a.summary for a in finding.advisories[:_ADVISORY_IDS_IN_DESCRIPTION]],
                "source": "pypi",
                "sensor": "WebIntelligenceSensor",
            },
            # Not the approval mechanism: see the module docstring.
            requires_human_ack=False,
        )

    def health(self) -> Dict[str, Any]:
        """Health check for observability."""
        report = self._last_report
        return {
            "sensor": "WebIntelligenceSensor",
            "repo": self._repo,
            "enabled": sensor_enabled(),
            "running": self._running,
            "scans": self._scans,
            "last_scan_unix": self._last_scan_unix,
            "consecutive_degraded": self._consecutive_degraded,
            "packages_raised": len(self._ledger.entries),
            "poll_interval_s": poll_interval_s(),
            "bucket_tokens": round(self._bucket.tokens, 3),
            "last_checked": report.checked if report else 0,
            "last_failed": report.failed if report else 0,
            "last_vulnerable": report.vulnerable if report else 0,
            "last_advisories": report.advisories if report else 0,
        }

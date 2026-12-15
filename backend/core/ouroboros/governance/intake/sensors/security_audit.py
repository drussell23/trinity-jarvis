"""security_audit -- the dependency security scan, said in one of three states.

``pip-audit`` runs from its OWN virtual environment (policy
``runtime_health.security_scanner.command``), never from JARVIS's: its
dependencies (packaging, pip-api, rich ...) cannot then clash with or
downgrade the runtime's pinned packages. It reads this interpreter's
site-packages (``--path``), read-only.

Every scan ends in exactly one state (operator lock, 2026-12-07):

* ``clean`` -- N packages audited, none with a known advisory;
* ``advisories_found`` -- each advisory rated from OSV: a CVSS v3 vector
  scored by the specification's formula, else the database's own label,
  else ``unrated_advisory_severity``;
* ``degraded`` -- the scan did not run or did not finish (``scanner_missing``,
  ``offline``, ``timeout``, ``scanner_failed``, ``deferred`` -- Low Power Mode
  or memory pressure -- or ``policy_missing``). A scanner that
  is missing or broken is never reported as a clean bill of health.

The outcome, the advisories already proposed (keyed by package, advisory id
and installed version) and the OSV ratings already learned are kept in one
0600 state file (``state_dirs.atomic_update_json``), so a restart neither
forgets the last outcome nor proposes the same advisory again every day.

Blocking helpers are marked BLOCKS and are called off the loop.
"""

from __future__ import annotations

try:
    from backend.core import state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs  # type: ignore[no-redef]

import asyncio
import contextlib
import json
import logging
import math
import os
import sysconfig
import time
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

logger = logging.getLogger("Ouroboros.SecurityAudit")

CLEAN, FOUND, DEGRADED = "clean", "advisories_found", "degraded"
SCANNER_MISSING, OFFLINE, TIMEOUT, SCANNER_FAILED, DEFERRED, POLICY_MISSING = (
    "scanner_missing", "offline", "timeout", "scanner_failed", "deferred", "policy_missing")
#: pip-audit's own exit codes: 0 none found, 1 some found. Anything else failed.
_AUDIT_RC_OK = (0, 1)
STATE_SCHEMA = 1


@dataclass(frozen=True)
class ScannerPolicy:
    """``runtime_health.security_scanner``, checked whole."""

    command: str
    scan_timeout_s: float
    osv_vuln_url: str
    osv_timeout_s: float
    osv_concurrency: int
    osv_budget_s: float
    cvss_bands: Tuple[Tuple[float, str], ...]     # (minimum score, label), highest first


def checked_scanner_policy(raw: Any, ranks: Mapping[str, int]) -> ScannerPolicy:
    """The scanner section, or ValueError naming what does not hold."""
    found = dict(raw)
    numbers = {k: found[k] for k in ("scan_timeout_s", "osv_timeout_s", "osv_concurrency", "osv_budget_s")}
    bad = [k for k, v in numbers.items() if isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0]
    bands = tuple(sorted(((float(v), str(k).lower()) for k, v in dict(found["cvss_bands"]).items()),
                         reverse=True))
    if bad or not bands or any(label not in ranks for _, label in bands):
        raise ValueError(f"security_scanner does not hold (numbers {bad}, bands {bands})")
    if not str(found["command"]).strip() or not str(found["osv_vuln_url"]).startswith("https://"):
        raise ValueError("security_scanner.command and an https osv_vuln_url are required")
    return ScannerPolicy(command=str(found["command"]).strip(), scan_timeout_s=float(numbers["scan_timeout_s"]),
                         osv_vuln_url=str(found["osv_vuln_url"]), osv_timeout_s=float(numbers["osv_timeout_s"]),
                         osv_concurrency=int(numbers["osv_concurrency"]),
                         osv_budget_s=float(numbers["osv_budget_s"]), cvss_bands=bands)


@dataclass(frozen=True)
class Advisory:
    package: str
    version: str
    id: str
    aliases: Tuple[str, ...] = ()
    fix_versions: Tuple[str, ...] = ()
    severity: str = ""          # "" = unrated
    source: str = ""            # cvss_v3 | label | none | unrated

    @property
    def key(self) -> str:
        """What makes it the same advisory again: package, id, installed version."""
        return f"{self.package.lower()}|{self.id}|{self.version}"


@dataclass(frozen=True)
class ScanOutcome:
    state: str
    reason: str = ""
    packages: int = 0
    at: float = 0.0
    advisories: Tuple[Advisory, ...] = field(default_factory=tuple)
    detail: str = ""

    def to_dict(self) -> Dict[str, Any]:
        out = asdict(self)
        out["advisories"] = len(self.advisories)
        out["vulnerable_packages"] = len({a.package for a in self.advisories})
        return out


def degraded(reason: str, detail: str = "") -> ScanOutcome:
    return ScanOutcome(state=DEGRADED, reason=reason, at=time.time(), detail=detail)


# -- running the scanner ------------------------------------------------------------------------------------


def target_paths() -> Tuple[str, ...]:
    """This interpreter's site-packages: what the scanner reads."""
    paths = sysconfig.get_paths()
    return tuple(dict.fromkeys(p for p in (paths.get("purelib"), paths.get("platlib")) if p))


def scanner_command(policy: ScannerPolicy) -> str:
    """Where the scanner is: the policy's ``command`` with ``~`` expanded; a
    relative one is under JARVIS's data folder (``state_dirs``), so the
    policy names no host's home."""
    return str(state_dirs.get().data_dir / os.path.expanduser(policy.command))      # an absolute one stands


def scanner_argv(policy: ScannerPolicy) -> Optional[List[str]]:
    """The scanner's command line, or None when it is not installed. BLOCKS (a stat)."""
    command = scanner_command(policy)
    if not (os.path.isfile(command) and os.access(command, os.X_OK)):
        return None
    argv = [command, "--format", "json", "--progress-spinner", "off"]
    for path in target_paths():
        argv += ["--path", path]
    return argv


async def _run(argv: List[str]) -> Tuple[Optional[int], bytes, bytes]:
    """``(returncode, stdout, stderr)``; a cancelled caller kills the child."""
    proc = await asyncio.create_subprocess_exec(*argv, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await proc.communicate()
        return proc.returncode, out or b"", err or b""
    finally:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError, OSError):
                proc.kill()


def parse_report(text: str) -> Tuple[int, List[Advisory]]:
    """``(packages audited, advisories)`` from pip-audit's JSON. Raises on another shape."""
    data = json.loads(text)
    deps = data["dependencies"] if isinstance(data, dict) else data
    if not isinstance(deps, list):
        raise ValueError("pip-audit report has no dependency list")
    found: List[Advisory] = []
    for dep in deps:
        for vuln in dep.get("vulns") or ():
            found.append(Advisory(package=str(dep.get("name") or "unknown"), version=str(dep.get("version") or ""),
                                  id=str(vuln.get("id") or "unknown"),
                                  aliases=tuple(str(a) for a in vuln.get("aliases") or ()),
                                  fix_versions=tuple(str(v) for v in vuln.get("fix_versions") or ())))
    return len(deps), found


async def scan(policy: ScannerPolicy) -> ScanOutcome:
    """Run the scanner once. Always an outcome, never an exception."""
    try:
        argv = await asyncio.to_thread(scanner_argv, policy)
        if argv is None:
            return degraded(SCANNER_MISSING, f"{policy.command} is not installed")
        rc, out, err = await asyncio.wait_for(_run(argv), timeout=policy.scan_timeout_s)
        if rc not in _AUDIT_RC_OK:
            return degraded(SCANNER_FAILED, f"exit {rc}: {err.decode(errors='replace')[-300:].strip()}")
        packages, advisories = await asyncio.to_thread(parse_report, out.decode("utf-8", errors="replace"))
    except asyncio.TimeoutError:
        return degraded(TIMEOUT, f"no report within {policy.scan_timeout_s:.0f}s")
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 -- a broken scanner is degraded, never clean
        return degraded(SCANNER_FAILED, f"{type(exc).__name__}: {exc}")
    state = FOUND if advisories else CLEAN
    return ScanOutcome(state=state, packages=packages, at=time.time(), advisories=tuple(advisories))


# -- rating: CVSS v3 first, then the database's label --------------------------------------------------------
#
# The weights below are the CVSS v3.1 specification's own (first.org, section
# 7.4), not tunables: a different number would not be CVSS.

_V3 = {
    "AV": {"N": 0.85, "A": 0.62, "L": 0.55, "P": 0.2}, "AC": {"L": 0.77, "H": 0.44},
    "UI": {"N": 0.85, "R": 0.62}, "C": {"H": 0.56, "L": 0.22, "N": 0.0},
}
_PR = {"U": {"N": 0.85, "L": 0.62, "H": 0.27}, "C": {"N": 0.85, "L": 0.68, "H": 0.5}}


def _roundup(value: float) -> float:
    """CVSS v3.1 Roundup: the smallest one-decimal number >= value."""
    whole = int(round(value * 100000))
    return whole / 100000.0 if whole % 10000 == 0 else (math.floor(whole / 10000) + 1) / 10.0


def cvss3_base_score(vector: str) -> Optional[float]:
    """The base score of a ``CVSS:3.x/...`` vector, or None if it is not one."""
    try:
        parts = dict(p.split(":", 1) for p in str(vector).split("/")[1:])
        if not str(vector).startswith("CVSS:3"):
            return None
        scope = parts["S"]
        cia = [_V3["C"][parts[k]] for k in ("C", "I", "A")]
        iss = 1 - (1 - cia[0]) * (1 - cia[1]) * (1 - cia[2])
        impact = 6.42 * iss if scope == "U" else 7.52 * (iss - 0.029) - 3.25 * (iss - 0.02) ** 15
        exploit = 8.22 * _V3["AV"][parts["AV"]] * _V3["AC"][parts["AC"]] * _PR[scope][parts["PR"]] \
            * _V3["UI"][parts["UI"]]
    except (KeyError, ValueError):
        return None
    if impact <= 0:
        return 0.0
    total = impact + exploit if scope == "U" else 1.08 * (impact + exploit)
    return _roundup(min(total, 10.0))


def band(score: float, policy: ScannerPolicy) -> str:
    """The label a score falls in (``cvss_bands``); "" below every band."""
    return next((label for floor, label in policy.cvss_bands if score >= floor), "")


def rating_from_osv(record: Mapping[str, Any], policy: ScannerPolicy) -> Tuple[str, str]:
    """``(label, source)`` from one OSV record: a CVSS v3 vector, else the
    database's label, else ``("", "none")``."""
    for entry in record.get("severity") or ():
        score = cvss3_base_score(entry.get("score", "")) if str(entry.get("type", "")).startswith("CVSS_V3") else None
        if score is not None and band(score, policy):
            return band(score, policy), "cvss_v3"
    label = str((record.get("database_specific") or {}).get("severity") or "").strip().lower()
    return (label, "label") if label else ("", "none")


def _fetch_osv(url: str, timeout_s: float) -> Mapping[str, Any]:
    """One OSV record. BLOCKS."""
    with urllib.request.urlopen(url, timeout=timeout_s) as resp:  # noqa: S310 -- https only (policy)
        return json.loads(resp.read().decode("utf-8"))


async def _rate_one(adv: Advisory, policy: ScannerPolicy,
                   gate: asyncio.Semaphore) -> Optional[Tuple[str, str]]:
    """The advisory's rating: its own id, then each alias, until one is
    rated; ``("", "none")`` when OSV answered and rated none of them; None
    when no lookup was answered (not remembered, so it is tried again)."""
    answered = False
    for ident in (adv.id, *adv.aliases):
        async with gate:
            try:
                record = await asyncio.to_thread(_fetch_osv, policy.osv_vuln_url + ident, policy.osv_timeout_s)
            except Exception:  # noqa: BLE001 -- that id is unknown to OSV or the lookup failed
                continue
        answered = True
        label, source = rating_from_osv(record, policy)
        if label:
            return label, source
    return ("", "none") if answered else None


async def rate(advisories: Iterable[Advisory], known: Mapping[str, List[str]],
               policy: ScannerPolicy) -> Tuple[List[Advisory], Dict[str, List[str]]]:
    """Each advisory with its rating, and the ratings learned. Ids already
    rated are not looked up again; lookups not done within ``osv_budget_s``
    stay unrated (and are tried again next scan). No lookup outlives this
    call: past the budget, or when the scan itself is cancelled (the sensor
    stopping), each is cancelled and has ended before this returns or raises.
    (They were tasks nothing held: a scan cancelled mid-way left them running.)"""
    todo = {a.id: a for a in advisories if a.id not in known}
    gate, learned = asyncio.Semaphore(policy.osv_concurrency), {}

    async def _learn(ident: str, adv: Advisory) -> None:
        rating = await _rate_one(adv, policy, gate)
        if rating is not None:
            learned[ident] = list(rating)

    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(policy.osv_budget_s):
            await asyncio.gather(*(_learn(ident, adv) for ident, adv in todo.items()), return_exceptions=True)
    every = {**known, **learned}
    rated = [_with_rating(a, every.get(a.id)) for a in advisories]
    return rated, learned


def _with_rating(adv: Advisory, rating: Optional[List[str]]) -> Advisory:
    """*adv* rated; with no rating known it is ``unrated`` (the policy's
    ``unrated_advisory_severity`` then answers for it)."""
    if not rating:
        return Advisory(**{**asdict(adv), "source": "unrated"})
    return Advisory(**{**asdict(adv), "severity": rating[0], "source": rating[1]})


# -- the state file -------------------------------------------------------------------------------------------


def state_path() -> Path:
    return Path(state_dirs.get().data_dir) / "runtime_health" / "security_audit.json"


def load_state(path: Optional[Path] = None) -> Dict[str, Any]:
    """The kept state, or an empty one. BLOCKS."""
    try:
        data = json.loads(Path(path or state_path()).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save(outcome: ScanOutcome, *, learned: Optional[Dict[str, List[str]]] = None,
         proposed: Iterable[str] = (), path: Optional[Path] = None, timeout_s: Optional[float] = None) -> None:
    """Record the outcome, ratings learned and advisories proposed, as one
    step (0600, locked, whole). BLOCKS."""
    marks = {key: time.time() for key in proposed}

    def _mutate(old: Any) -> Dict[str, Any]:
        cur = old if isinstance(old, dict) else {}
        return {"schema": STATE_SCHEMA, "last_outcome": outcome.to_dict(),
                "ratings": {**(cur.get("ratings") or {}), **(learned or {})},
                "proposed": {**(cur.get("proposed") or {}), **marks}}
    state_dirs.atomic_update_json(Path(path or state_path()), _mutate, timeout_s=timeout_s)


def mark_proposed(keys: Iterable[str], *, path: Optional[Path] = None, timeout_s: Optional[float] = None) -> None:
    """Add *keys* to the advisories already proposed. BLOCKS."""
    marks = {key: time.time() for key in keys}

    def _mutate(old: Any) -> Dict[str, Any]:
        cur: Dict[str, Any] = dict(old) if isinstance(old, dict) else {"schema": STATE_SCHEMA}
        cur["proposed"] = {**(cur.get("proposed") or {}), **marks}
        return cur
    if marks:
        state_dirs.atomic_update_json(Path(path or state_path()), _mutate, timeout_s=timeout_s)


def describe(state: Mapping[str, Any], now: Optional[float] = None) -> str:
    """One line for ``/senses``: the last outcome, said as it was."""
    last = state.get("last_outcome") if isinstance(state, Mapping) else None
    if not isinstance(last, Mapping) or last.get("state") not in (CLEAN, FOUND, DEGRADED):
        return "dependency security audit: not run yet"
    age = "" if not last.get("at") else f", {_ago(float(last['at']), now or time.time())}"
    if last["state"] == CLEAN:
        return f"dependency security audit: clean ({last.get('packages', 0)} packages audited{age})"
    if last["state"] == FOUND:
        return (f"dependency security audit: {last.get('advisories', 0)} advisories in "
                f"{last.get('vulnerable_packages', 0)} of {last.get('packages', 0)} packages{age}")
    detail = f" -- {last['detail']}" if last.get("detail") else ""
    return f"dependency security audit: DEGRADED ({last.get('reason')}){detail}{age}"


def _ago(at: float, now: float) -> str:
    secs = max(0, int(now - at))
    return f"{secs // 3600}h ago" if secs >= 3600 else f"{secs // 60}m ago"


__all__ = ["Advisory", "CLEAN", "DEFERRED", "DEGRADED", "FOUND", "OFFLINE", "POLICY_MISSING", "SCANNER_FAILED", "SCANNER_MISSING",
           "ScanOutcome", "ScannerPolicy", "TIMEOUT", "band", "checked_scanner_policy", "cvss3_base_score",
           "degraded", "describe", "load_state", "mark_proposed", "parse_report", "rate", "rating_from_osv",
           "save", "scan", "scanner_argv", "state_path"]

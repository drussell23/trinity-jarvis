"""RuntimeHealthSensor's network audit, guarded by policy (autonomy stage 1).

The audit (package staleness through ``pip index`` and ``pip-audit``) runs at
most once per ``runtime_health.audit_interval_s``, under a hard
``audit_timeout_s``, never offline / in Low Power Mode / under memory
pressure, and only findings at or above ``min_cve_severity`` become
envelopes. Upgrades of a package named in ``native_extension_checks`` say a
post-upgrade import check is required.

Hermetic: no network, no real pip or pip-audit, every probe faked.
"""
from __future__ import annotations

import asyncio
import logging
import sys
from typing import Any, Dict, List

import pytest

from backend.core.ouroboros.governance.intake.sensors import runtime_health_sensor as R
from backend.core.ouroboros.governance.intake.sensors import security_audit as SA
from backend.core.ouroboros.governance.intake.sensors.runtime_health_sensor import (
    AuditPolicyError,
    HealthFinding,
    RuntimeHealthSensor,
    checked_audit_policy,
)


def _raw(**over: Any) -> Dict[str, Any]:
    raw: Dict[str, Any] = {
        "audit_interval_s": 100,
        "audit_timeout_s": 5,
        "recheck_s": 10,
        "package_check_timeout_s": 1,
        "skip_at_pressure": "warn",
        "offline_check_host": "index.invalid",
        "severity_ranks": {"low": 1, "normal": 2, "medium": 2, "moderate": 2, "high": 3, "critical": 4},
        "unrated_advisory_severity": "high",
        "min_cve_severity": "high",
        "minor_lag_visible_threshold": 3,
        "minor_lag_proposal_threshold": 6,
        "security_scanner": {"command": "/nonexistent/pip-audit", "scan_timeout_s": 5,
                             "osv_vuln_url": "https://osv.invalid/v1/vulns/", "osv_timeout_s": 1,
                             "osv_concurrency": 2, "osv_budget_s": 2,
                             "cvss_bands": {"critical": 9.0, "high": 7.0, "medium": 4.0, "low": 0.1}},
        "passive_findings_kept": 3,
        "native_extension_checks": {"PyYAML": "yaml.CSafeLoader"},
    }
    raw.update(over)
    return raw


class _Router:
    def __init__(self) -> None:
        self.envelopes: List[Any] = []

    async def ingest(self, envelope: Any) -> str:
        self.envelopes.append(envelope)
        return "enqueued"


@pytest.fixture(autouse=True)
def _private_state(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> Any:
    """The scan's state file in this test's own folder, never the user's."""
    path = tmp_path / "security_audit.json"
    monkeypatch.setattr(SA, "state_path", lambda: path)
    return path


def _outcome(path: Any) -> Dict[str, Any]:
    return SA.load_state(path).get("last_outcome") or {}


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture()
def calm(monkeypatch: pytest.MonkeyPatch) -> Dict[str, Any]:
    """A policy that holds, no pressure, no Low Power Mode, online -- each knob
    overridable through the returned dict."""
    state: Dict[str, Any] = {"policy": checked_audit_policy(_raw()), "why": "",
                             "pressure": "ok", "low_power": False, "offline": ""}
    monkeypatch.setattr(R, "load_audit_policy", lambda: (state["policy"], state["why"]))
    monkeypatch.setattr(R, "_memory_pressure", lambda: state["pressure"])
    monkeypatch.setattr(R, "_low_power_mode", lambda: state["low_power"])

    async def _offline(_policy: Any) -> str:
        return state["offline"]

    monkeypatch.setattr(R, "_offline_reason", _offline)
    return state


def _sensor(clock: Any = None) -> RuntimeHealthSensor:
    sensor = RuntimeHealthSensor(repo="jarvis", router=_Router(), clock=clock or _Clock())
    sensor.audit_calls = 0  # type: ignore[attr-defined]

    async def _stale() -> List[HealthFinding]:
        sensor.audit_calls += 1  # type: ignore[attr-defined]
        return []

    async def _security() -> List[HealthFinding]:
        return []

    sensor._check_package_staleness = _stale  # type: ignore[method-assign]
    sensor._check_security_audit = _security  # type: ignore[method-assign]
    return sensor


def _security(pkg: str, severities: List[str]) -> HealthFinding:
    return R._security_finding(pkg, [
        SA.Advisory(package=pkg, version="1.0", id=f"GHSA-{i}", fix_versions=("9.9",), severity=s)
        for i, s in enumerate(severities or [""])
    ])


# -- the policy -------------------------------------------------------------------------------------------------------

def test_real_policy_file_section_holds() -> None:
    policy, why = R.load_audit_policy()
    assert policy is not None, why
    assert policy.min_cve_severity in policy.severity_ranks
    assert policy.native_extension_checks.get("pyyaml") == "yaml.CSafeLoader"


@pytest.mark.parametrize("over", [
    {"audit_interval_s": True},
    {"audit_timeout_s": 0},
    {"recheck_s": 0},
    {"package_check_timeout_s": -1},
    {"skip_at_pressure": "sometimes"},
    {"min_cve_severity": "dire"},
    {"unrated_advisory_severity": "dire"},
    {"minor_lag_proposal_threshold": 0},
    {"security_scanner": {"command": "x"}},
    {"severity_ranks": {}},
    {"severity_ranks": {"low": True, "high": 3}},
    {"offline_check_host": "https://pypi.org/simple"},
    {"native_extension_checks": {"pyyaml": "os.system; rm"}},
    {"native_extension_checks": {"pyyaml": "yaml"}},
])
def test_malformed_policy_is_refused(over: Dict[str, Any]) -> None:
    with pytest.raises(AuditPolicyError):
        checked_audit_policy(_raw(**over))


def test_missing_key_is_refused() -> None:
    raw = _raw()
    del raw["min_cve_severity"]
    with pytest.raises(AuditPolicyError):
        checked_audit_policy(raw)


def test_poll_interval_policy_wins_over_deprecated_env(calm: Dict[str, Any], caplog: Any) -> None:
    with caplog.at_level(logging.WARNING):
        assert R.resolve_poll_interval_s({"JARVIS_RUNTIME_HEALTH_INTERVAL_S": "5"}) == 100.0
    assert "deprecated" in caplog.text


def test_poll_interval_env_is_fallback_without_policy(calm: Dict[str, Any]) -> None:
    calm["policy"], calm["why"] = None, "missing"
    assert R.resolve_poll_interval_s({"JARVIS_RUNTIME_HEALTH_INTERVAL_S": "60"}) == 60.0
    assert R.resolve_poll_interval_s({"JARVIS_RUNTIME_HEALTH_INTERVAL_S": "junk"}) == 86400.0
    assert R.resolve_poll_interval_s({}) == 86400.0


def test_intake_layer_reads_interval_through_the_sensor() -> None:
    from pathlib import Path
    src = Path(R.__file__).parents[1].joinpath("intake_layer_service.py").read_text()
    assert "resolve_poll_interval_s()" in src
    assert 'os.environ.get("JARVIS_RUNTIME_HEALTH_INTERVAL_S"' not in src


# -- the gate ---------------------------------------------------------------------------------------------------------

async def test_missing_policy_fails_closed_and_is_said_once(calm: Dict[str, Any], caplog: Any) -> None:
    calm["policy"], calm["why"] = None, "runtime_health is not in the policy file"
    sensor = _sensor()
    with caplog.at_level(logging.INFO):
        assert await sensor._network_audit() == []
        assert await sensor._network_audit() == []
    assert sensor.audit_calls == 0  # type: ignore[attr-defined]
    assert caplog.text.count("network audit skipped") == 1
    assert sensor.health()["audit"]["policy_holds"] is False


async def test_audit_runs_at_most_once_per_interval(calm: Dict[str, Any]) -> None:
    clock = _Clock()
    sensor = _sensor(clock)
    await sensor._network_audit()
    clock.now += 99
    await sensor._network_audit()
    assert sensor.audit_calls == 1  # type: ignore[attr-defined]
    clock.now += 1
    await sensor._network_audit()
    assert sensor.audit_calls == 2  # type: ignore[attr-defined]


@pytest.mark.parametrize("knob,value,said,reason", [
    ("low_power", True, "Low Power Mode", "deferred"),
    ("pressure", "warn", "memory pressure is warn", "deferred"),
    ("pressure", "critical", "memory pressure is critical", "deferred"),
    ("offline", "offline (index.invalid does not resolve: OSError)", "offline", "offline"),
])
async def test_constrained_machine_skips(calm: Dict[str, Any], _private_state: Any, knob: str, value: Any,
                                        said: str, reason: str) -> None:
    calm[knob] = value
    sensor = _sensor()
    assert await sensor._network_audit() == []
    assert sensor.audit_calls == 0  # type: ignore[attr-defined]
    assert said in sensor.health()["audit"]["skip_reason"]
    assert (_outcome(_private_state)["state"], _outcome(_private_state)["reason"]) == ("degraded", reason)
    calm[knob] = {"low_power": False, "pressure": "ok", "offline": ""}[knob]
    await sensor._network_audit()
    assert sensor.audit_calls == 1  # type: ignore[attr-defined]
    assert sensor.health()["audit"]["skip_reason"] == ""


async def test_unreadable_conditions_skip_without_raising(calm: Dict[str, Any],
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom() -> str:
        raise RuntimeError("probe broke")

    monkeypatch.setattr(R, "_memory_pressure", _boom)
    sensor = _sensor()
    assert await sensor._network_audit() == []
    assert "could not be read" in sensor.health()["audit"]["skip_reason"]


async def test_offline_reason_from_failed_name_resolution() -> None:
    policy = checked_audit_policy(_raw())
    loop = asyncio.get_running_loop()

    async def _fails(*_a: Any, **_k: Any) -> Any:
        raise OSError("nodename nor servname provided")

    async def _resolves(*_a: Any, **_k: Any) -> Any:
        return [("inet", None, None, "", ("192.0.2.1", 0))]

    original = loop.getaddrinfo
    try:
        loop.getaddrinfo = _fails  # type: ignore[method-assign]
        assert "offline" in await R._offline_reason(policy)
        loop.getaddrinfo = _resolves  # type: ignore[method-assign]
        assert await R._offline_reason(policy) == ""
    finally:
        loop.getaddrinfo = original  # type: ignore[method-assign]


async def test_hard_timeout_cuts_the_audit(calm: Dict[str, Any]) -> None:
    calm["policy"] = checked_audit_policy(_raw(audit_timeout_s=0.05))
    sensor = _sensor()

    async def _hangs() -> List[HealthFinding]:
        await asyncio.sleep(30)
        return []

    sensor._check_package_staleness = _hangs  # type: ignore[method-assign]
    assert await asyncio.wait_for(sensor._network_audit(), timeout=5) == []
    assert "did not finish" in sensor.health()["audit"]["skip_reason"]
    assert sensor.health()["audit"]["security_scan"]["reason"] == "timeout"


async def test_cancelled_child_process_is_killed(monkeypatch: pytest.MonkeyPatch) -> None:
    made: List[Any] = []
    real = asyncio.create_subprocess_exec

    async def _spy(*argv: Any, **kw: Any) -> Any:
        proc = await real(*argv, **kw)
        made.append(proc)
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _spy)
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(R._run_bounded(sys.executable, "-c", "import time; time.sleep(30)"),
                               timeout=0.5)
    assert made
    assert await asyncio.wait_for(made[0].wait(), timeout=5) is not None


# -- severity filter and native extensions ----------------------------------------------------------------------------

async def test_only_findings_at_or_above_min_severity_become_envelopes(calm: Dict[str, Any]) -> None:
    sensor = _sensor()
    await sensor._network_audit()                     # loads the policy
    findings = [
        _security("requests", ["moderate"]),          # below: passive
        _security("aiohttp", ["low", "high"]),        # worst is high: proposed
        _security("urllib3", []),                     # unrated counts as high: proposed
        HealthFinding("package_stale", "normal", "numpy is 3 minor versions behind",
                      {"package": "numpy", "minor_versions_behind": 3}),   # below the lag: passive
        HealthFinding("legacy_shim", "low", "shims present", {}),   # not an audit finding: as before
    ]
    emitted = await sensor._emit(sensor._proposable(findings))
    said = [e.description for e in sensor._router.envelopes]
    assert emitted == 3
    assert any("aiohttp" in d for d in said) and any("urllib3" in d for d in said)
    assert "shims present" in said
    assert not any("requests" in d or "numpy" in d for d in said)
    audit = sensor.health()["audit"]
    assert audit["passive_findings"] == 2 and len(audit["passive_recent"]) == 2


async def test_envelopes_keep_todays_urgency_and_ack(calm: Dict[str, Any]) -> None:
    sensor = _sensor()
    await sensor._network_audit()
    await sensor._emit(sensor._proposable([_security("aiohttp", ["critical"])]))
    (envelope,) = sensor._router.envelopes
    assert envelope.urgency == "critical"
    assert envelope.requires_human_ack is False


async def test_passive_list_is_bounded_by_policy(calm: Dict[str, Any]) -> None:
    sensor = _sensor()
    await sensor._network_audit()
    sensor._proposable([_security(f"pkg{i}", ["low"]) for i in range(10)])
    audit = sensor.health()["audit"]
    assert audit["passive_findings"] == 10
    assert len(audit["passive_recent"]) == 3


async def test_audit_findings_never_proposed_without_policy(calm: Dict[str, Any]) -> None:
    calm["policy"], calm["why"] = None, "missing"
    sensor = _sensor()
    await sensor._network_audit()
    assert sensor._proposable([_security("aiohttp", ["critical"])]) == []


async def test_native_extension_upgrade_requires_import_check(calm: Dict[str, Any]) -> None:
    sensor = _sensor()
    await sensor._network_audit()
    await sensor._emit(sensor._proposable([_security("PyYAML", ["high"])]))
    (envelope,) = sensor._router.envelopes
    assert "yaml.CSafeLoader" in envelope.description
    checks = envelope.evidence["details"]["post_upgrade_checks"]
    assert checks == [{"kind": "native_extension_import", "attribute": "yaml.CSafeLoader", "required": True}]


async def test_other_packages_carry_no_native_check(calm: Dict[str, Any]) -> None:
    sensor = _sensor()
    await sensor._network_audit()
    (finding,) = sensor._proposable([_security("aiohttp", ["high"])])
    assert "post_upgrade_checks" not in finding.details


# -- the security scan inside the sensor ---------------------------------------------------------------------------------

async def test_a_missing_scanner_is_degraded_never_clean(calm: Dict[str, Any], _private_state: Any) -> None:
    sensor = RuntimeHealthSensor(repo="jarvis", router=_Router())
    sensor._audit_policy = calm["policy"]
    assert await sensor._check_security_audit() == []
    said = _outcome(_private_state)
    assert (said["state"], said["reason"]) == ("degraded", "scanner_missing")
    assert sensor.health()["audit"]["security_scan"]["state"] == "degraded"


async def test_version_drift_proposes_only_from_the_lag_threshold(calm: Dict[str, Any]) -> None:
    sensor = _sensor()
    await sensor._network_audit()
    drift = [HealthFinding("package_stale", "normal", f"pkg{n} is {n} behind", {"package": f"pkg{n}",
                                                                                 "minor_versions_behind": n})
             for n in (3, 5, 6, 9)]
    assert [f.details["minor_versions_behind"] for f in sensor._proposable(drift)] == [6, 9]


async def test_a_security_advisory_is_never_held_back_by_lag(calm: Dict[str, Any]) -> None:
    sensor = _sensor()
    await sensor._network_audit()
    finding = _security("aiohttp", ["high"])
    finding.details["minor_versions_behind"] = 0
    assert sensor._proposable([finding]) == [finding]


async def test_an_advisory_is_proposed_once_across_restarts(calm: Dict[str, Any], _private_state: Any,
                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    adv = SA.Advisory(package="aiohttp", version="3.13.2", id="PYSEC-1", severity="high", source="label")

    async def _scan(_p: Any) -> Any:
        return SA.ScanOutcome(state=SA.FOUND, packages=3, at=1.0, advisories=(adv,))
    monkeypatch.setattr(SA, "scan", _scan)
    SA.save(SA.ScanOutcome(state=SA.CLEAN), learned={"PYSEC-1": ["high", "label"]})
    first = RuntimeHealthSensor(repo="jarvis", router=_Router())
    first._audit_policy = calm["policy"]
    assert await first._emit(first._proposable(await first._check_security_audit())) == 1
    again = RuntimeHealthSensor(repo="jarvis", router=_Router())     # a restart: memory is gone
    again._audit_policy = calm["policy"]
    assert await again._check_security_audit() == []
    assert adv.key in SA.load_state(_private_state)["proposed"]


async def test_an_advisory_the_router_refused_is_proposed_again(calm: Dict[str, Any], _private_state: Any) -> None:
    class _Full(_Router):
        async def ingest(self, envelope: Any) -> str:
            return "queue_full"
    sensor = RuntimeHealthSensor(repo="jarvis", router=_Full())
    sensor._audit_policy = calm["policy"]
    await sensor._emit([_security("aiohttp", ["high"])])
    assert not SA.load_state(_private_state).get("proposed")


async def test_scan_once_end_to_end_is_hermetic(calm: Dict[str, Any], monkeypatch: pytest.MonkeyPatch,
                                               _private_state: Any) -> None:
    sensor = _sensor()
    report = (b'{"dependencies": [{"name": "PyYAML", "version": "5.3", "vulns": [{"id": "G-1", "aliases": []}]},'
              b'{"name": "idna", "version": "2.0", "vulns": [{"id": "G-2"}]}, {"name": "six", "vulns": []}]}')

    async def _child(_argv: Any) -> Any:
        return 1, report, b""

    def _osv(url: str, _t: float) -> Dict[str, Any]:
        return {"database_specific": {"severity": "HIGH" if url.endswith("G-1") else "LOW"}}

    async def _no_imports() -> List[HealthFinding]:
        return []

    monkeypatch.setattr(SA, "scanner_argv", lambda _p: ["pip-audit"])
    monkeypatch.setattr(SA, "_run", _child)
    monkeypatch.setattr(SA, "_fetch_osv", _osv)
    del sensor._check_security_audit                  # the real one, over the faked child
    sensor._check_import_errors = _no_imports  # type: ignore[method-assign]
    found = await sensor.scan_once()
    assert {f.details.get("package") for f in found if f.category == "security"} == {"PyYAML", "idna"}
    said = [e.description for e in sensor._router.envelopes]
    assert any("PyYAML" in d and "yaml.CSafeLoader" in d for d in said)
    assert not any("idna" in d for d in said)
    kept = SA.load_state(_private_state)
    assert (kept["last_outcome"]["state"], kept["last_outcome"]["packages"]) == ("advisories_found", 3)
    assert kept["ratings"] == {"G-1": ["high", "label"], "G-2": ["low", "label"]}


# -- a skip does not cost a whole interval -----------------------------------------------------------------------------

def test_after_a_skip_the_sensor_looks_again_at_recheck_s() -> None:
    sensor = RuntimeHealthSensor(repo="jarvis", router=_Router(), poll_interval_s=100.0)
    sensor._audit_policy = checked_audit_policy(_raw())
    assert sensor._next_wait_s() == 100.0
    sensor._skip("offline")
    assert sensor._next_wait_s() == 10.0
    sensor._skip("")
    assert sensor._next_wait_s() == 100.0


def test_one_package_lookup_is_bounded_by_policy_not_a_constant() -> None:
    from tests.source_probe import code_of
    sensor = RuntimeHealthSensor(repo="jarvis", router=_Router())
    sensor._audit_policy = checked_audit_policy(_raw(package_check_timeout_s=7))
    assert sensor._package_timeout_s() == 7
    assert "timeout=15" not in code_of(RuntimeHealthSensor._check_package_staleness)


async def test_a_late_audit_keeps_the_scan_it_already_finished(calm: Dict[str, Any]) -> None:
    calm["policy"] = checked_audit_policy(_raw(audit_timeout_s=0.2))
    sensor = _sensor()

    async def _scanned() -> List[HealthFinding]:
        await sensor._record_outcome(SA.ScanOutcome(state=SA.FOUND, packages=3, at=1.0))
        return []

    async def _hangs() -> List[HealthFinding]:
        await asyncio.sleep(30)
        return []

    sensor._check_security_audit = _scanned  # type: ignore[method-assign]
    sensor._check_package_staleness = _hangs  # type: ignore[method-assign]
    await asyncio.wait_for(sensor._network_audit(), timeout=5)
    assert "did not finish" in sensor.health()["audit"]["skip_reason"]
    assert sensor.health()["audit"]["security_scan"]["state"] == "advisories_found"


@pytest.mark.parametrize("latest,shown", [("1.2.0", False), ("1.3.0", True)])
async def test_drift_below_the_visible_threshold_is_not_a_finding(calm: Dict[str, Any], latest: str,
                                                                   shown: bool) -> None:
    sensor = RuntimeHealthSensor(repo="jarvis", router=_Router())
    sensor._audit_policy = calm["policy"]

    async def _versions(_pkg: str) -> Any:
        return "1.0.0", latest

    sensor._get_installed_and_latest = _versions  # type: ignore[method-assign]
    found = await sensor._check_package_staleness()
    assert bool(found) is shown
    assert all(f.details["minor_versions_behind"] == 3 for f in found)


# -- mutation pass (2026-12-07) ---------------------------------------------------------------------------------------

def test_a_severity_label_is_ranked_whatever_its_case() -> None:
    policy = checked_audit_policy(_raw())
    assert policy.rank(" High ") == policy.rank("high") == 3
    assert policy.proposes("CRITICAL") and not policy.proposes("Low")


@pytest.mark.parametrize("section", [{"audit_interval_s": "soon"}, RuntimeError("policy unreadable")])
def test_a_policy_that_does_not_hold_or_cannot_be_read_fails_closed(monkeypatch: pytest.MonkeyPatch,
                                                                      section: Any) -> None:
    from backend.core import policy_file

    def _section(_name: str) -> Any:
        if isinstance(section, Exception):
            raise section
        return section

    monkeypatch.setattr(policy_file, "section", _section)
    policy, why = R.load_audit_policy()
    assert policy is None and "does not hold" in why


def test_a_non_positive_legacy_interval_is_the_default(calm: Dict[str, Any]) -> None:
    calm["policy"], calm["why"] = None, "missing"
    assert R.resolve_poll_interval_s({"JARVIS_RUNTIME_HEALTH_INTERVAL_S": "-5"}) == 86400.0


async def test_an_unknown_pressure_level_does_not_stop_the_audit(calm: Dict[str, Any]) -> None:
    calm["pressure"] = "unheard-of"
    sensor = _sensor()
    await sensor._network_audit()
    assert sensor.audit_calls == 1  # type: ignore[attr-defined]
    assert sensor.health()["audit"]["skip_reason"] == ""


async def test_the_poll_loop_waits_what_a_skip_asks(monkeypatch: pytest.MonkeyPatch) -> None:
    sensor = RuntimeHealthSensor(repo="jarvis", router=_Router(), poll_interval_s=100.0)
    sensor._audit_policy = checked_audit_policy(_raw())
    sensor._boot_scan_done, sensor._running = True, True
    waits: List[float] = []

    async def _scan() -> List[HealthFinding]:
        sensor._skip("offline")
        return []

    async def _sleep(s: float) -> None:
        waits.append(s)
        sensor._running = False

    sensor.scan_once = _scan  # type: ignore[method-assign]
    monkeypatch.setattr(R.asyncio, "sleep", _sleep)
    await sensor._poll_loop()
    assert waits == [10.0]


async def test_health_counts_audits_run_and_skipped(calm: Dict[str, Any]) -> None:
    calm["low_power"] = True
    sensor = _sensor()
    await sensor._network_audit()
    calm["low_power"] = False
    await sensor._network_audit()
    audit = sensor.health()["audit"]
    assert (audit["audits_run"], audit["skips"]) == (1, 1)


async def test_a_broken_audit_is_a_skip_never_a_crash(calm: Dict[str, Any]) -> None:
    sensor = _sensor()

    async def _breaks() -> List[HealthFinding]:
        raise RuntimeError("index answered nonsense")

    sensor._check_package_staleness = _breaks  # type: ignore[method-assign]
    assert await sensor._network_audit() == []
    assert "the audit failed (RuntimeError: index answered nonsense)" in sensor.health()["audit"]["skip_reason"]


def test_without_a_policy_no_package_is_looked_up() -> None:
    sensor = RuntimeHealthSensor(repo="jarvis", router=_Router())
    with pytest.raises(AuditPolicyError):
        sensor._package_timeout_s()


async def test_the_passive_list_keeps_the_newest(calm: Dict[str, Any]) -> None:
    sensor = _sensor()
    await sensor._network_audit()
    held = [_security(f"pkg{i}", ["low"]) for i in range(10)]
    sensor._proposable(held)
    assert sensor.health()["audit"]["passive_recent"] == [f.summary for f in held[-3:]]

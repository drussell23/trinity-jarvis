"""The dependency security scan (security_audit, operator lock 2026-12-07).

Every scan ends clean / advisories_found / degraded; a missing or broken
scanner is never a clean bill of health. Advisories are rated from OSV (a
CVSS v3 vector first, then the database's label), and the outcome, ratings
and advisories proposed are kept in one 0600 state file. Every child process
here is a harmless stand-in script in tmp_path.
"""
from __future__ import annotations

import asyncio
import json
import os
import stat
from pathlib import Path

import pytest

from backend.core.ouroboros.governance.intake.sensors import security_audit as sa

RANKS = {"low": 1, "medium": 2, "moderate": 2, "high": 3, "critical": 4}


def _policy(command: str = "/nonexistent/pip-audit", **over):
    raw = {"command": command, "scan_timeout_s": 5, "osv_vuln_url": "https://osv.invalid/v1/vulns/",
           "osv_timeout_s": 1, "osv_concurrency": 2, "osv_budget_s": 2,
           "cvss_bands": {"critical": 9.0, "high": 7.0, "medium": 4.0, "low": 0.1}}
    raw.update(over)
    return sa.checked_scanner_policy(raw, RANKS)


def _script(tmp_path: Path, body: str) -> str:
    """A stand-in scanner: a shell script that only prints and exits."""
    path = tmp_path / "fake-pip-audit"
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(0o700)
    return str(path)


REPORT = json.dumps({"dependencies": [
    {"name": "aiohttp", "version": "3.13.2", "vulns": [
        {"id": "PYSEC-1", "fix_versions": ["3.13.4"], "aliases": ["GHSA-a", "CVE-1"]}]},
    {"name": "six", "version": "1.0", "vulns": []}], "fixes": []})


# -- the policy -------------------------------------------------------------------------------------------------


def test_a_relative_scanner_command_is_under_the_data_folder(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from backend.core import state_dirs
    monkeypatch.setattr(state_dirs, "get", lambda: SimpleNamespace(data_dir=tmp_path))
    assert sa.scanner_command(_policy("tools/audit-venv/bin/pip-audit")) == str(tmp_path / "tools/audit-venv/bin/pip-audit")
    assert sa.scanner_command(_policy("/opt/pip-audit")) == "/opt/pip-audit"
    assert sa.scanner_command(_policy("~/pip-audit")) == os.path.expanduser("~/pip-audit")


def test_the_scanner_is_found_where_the_command_resolves(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from backend.core import state_dirs
    monkeypatch.setattr(state_dirs, "get", lambda: SimpleNamespace(data_dir=tmp_path))
    tool = tmp_path / "tools" / "pip-audit"
    tool.parent.mkdir()
    tool.write_text("#!/bin/sh\n")
    tool.chmod(0o700)
    argv = sa.scanner_argv(_policy("tools/pip-audit"))
    assert argv is not None and argv[0] == str(tool)
    assert sa.scanner_argv(_policy("tools/absent")) is None


def test_the_policy_names_no_home(monkeypatch):
    from backend.core.ouroboros.governance.intake.sensors import runtime_health_sensor as R
    policy, _ = R.load_audit_policy()
    assert not os.path.isabs(os.path.expanduser(policy.scanner.command))     # resolved by state_dirs


def test_the_real_policy_holds():
    from backend.core.ouroboros.governance.intake.sensors import runtime_health_sensor as R
    policy, why = R.load_audit_policy()
    assert policy is not None, why
    assert policy.scanner.command.endswith("audit-venv/bin/pip-audit")
    assert policy.unrated_advisory_severity == "high" and policy.minor_lag_proposal_threshold == 6


@pytest.mark.parametrize("over", [{"osv_concurrency": 0}, {"scan_timeout_s": True}, {"osv_vuln_url": "http://x/"},
                                  {"cvss_bands": {"dire": 9.0}}, {"cvss_bands": {}}, {"command": " "}])
def test_a_scanner_policy_that_does_not_hold_is_refused(over):
    with pytest.raises(ValueError):
        _policy(**over)


# -- the three states -------------------------------------------------------------------------------------------


async def test_a_missing_scanner_is_degraded():
    out = await sa.scan(_policy())
    assert (out.state, out.reason) == (sa.DEGRADED, sa.SCANNER_MISSING)


async def test_a_failing_scanner_is_degraded(tmp_path):
    out = await sa.scan(_policy(_script(tmp_path, "echo broken >&2; exit 3")))
    assert (out.state, out.reason) == (sa.DEGRADED, sa.SCANNER_FAILED) and "broken" in out.detail


async def test_a_scanner_that_prints_nonsense_is_degraded(tmp_path):
    out = await sa.scan(_policy(_script(tmp_path, "echo not-json; exit 1")))
    assert (out.state, out.reason) == (sa.DEGRADED, sa.SCANNER_FAILED)


async def test_a_late_scanner_is_degraded_and_killed(tmp_path):
    out = await asyncio.wait_for(sa.scan(_policy(_script(tmp_path, "exec sleep 30"), scan_timeout_s=0.3)), 10)
    assert (out.state, out.reason) == (sa.DEGRADED, sa.TIMEOUT)


async def test_clean_and_found(tmp_path):
    clean = json.dumps({"dependencies": [{"name": "six", "version": "1", "vulns": []}]})
    out = await sa.scan(_policy(_script(tmp_path, f"cat <<'J'\n{clean}\nJ\nexit 0")))
    assert (out.state, out.packages, out.advisories) == (sa.CLEAN, 1, ())
    out = await sa.scan(_policy(_script(tmp_path, f"cat <<'J'\n{REPORT}\nJ\nexit 1")))
    assert (out.state, out.packages) == (sa.FOUND, 2)
    (adv,) = out.advisories
    assert (adv.package, adv.version, adv.id, adv.aliases, adv.fix_versions) == \
        ("aiohttp", "3.13.2", "PYSEC-1", ("GHSA-a", "CVE-1"), ("3.13.4",))
    assert adv.key == "aiohttp|PYSEC-1|3.13.2"


def test_the_scanner_reads_this_interpreters_packages_from_its_own_venv(tmp_path):
    argv = sa.scanner_argv(_policy(_script(tmp_path, "exit 0")))
    assert argv[0].endswith("fake-pip-audit")
    assert argv[argv.index("--path") + 1] in sa.target_paths()
    assert "-m" not in argv                    # never `python -m pip_audit` in the runtime's venv


# -- rating ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("vector,score", [
    ("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H", 9.8),
    ("CVSS:3.1/AV:N/AC:L/PR:N/UI:R/S:C/C:L/I:L/A:N", 6.1),
    ("CVSS:3.1/AV:L/AC:L/PR:L/UI:N/S:U/C:H/I:N/A:N", 5.5),
    ("CVSS:3.0/AV:N/AC:H/PR:H/UI:R/S:U/C:N/I:N/A:N", 0.0),
    ("CVSS:3.1/AV:N/AC:L/PR:L/UI:N/S:C/C:H/I:H/A:H", 9.9),
    ("CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:N/VC:H/VI:H/VA:H/SC:N/SI:N/SA:N", None),
    ("garbage", None),
])
def test_cvss3_base_scores_match_the_specification(vector, score):
    assert sa.cvss3_base_score(vector) == score


def test_cvss_comes_before_the_label_and_the_label_before_nothing():
    policy = _policy()
    both = {"severity": [{"type": "CVSS_V3", "score": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H"}],
            "database_specific": {"severity": "LOW"}}
    assert sa.rating_from_osv(both, policy) == ("critical", "cvss_v3")
    assert sa.rating_from_osv({"database_specific": {"severity": "MODERATE"}}, policy) == ("moderate", "label")
    assert sa.rating_from_osv({}, policy) == ("", "none")


async def test_rating_tries_aliases_and_remembers(monkeypatch):
    asked = []

    def _osv(url, _t):
        asked.append(url.rsplit("/", 1)[-1])
        if url.endswith("PYSEC-1"):
            return {}
        return {"database_specific": {"severity": "HIGH"}}
    monkeypatch.setattr(sa, "_fetch_osv", _osv)
    adv = sa.Advisory("aiohttp", "1", "PYSEC-1", aliases=("GHSA-a",))
    rated, learned = await sa.rate([adv], {}, _policy())
    assert asked == ["PYSEC-1", "GHSA-a"] and learned == {"PYSEC-1": ["high", "label"]}
    assert (rated[0].severity, rated[0].source) == ("high", "label")
    asked.clear()
    rated, learned = await sa.rate([adv], {"PYSEC-1": ["high", "label"]}, _policy())
    assert asked == [] and learned == {} and rated[0].severity == "high"


async def test_lookups_past_the_budget_stay_unrated_and_are_not_remembered(monkeypatch):
    import time as _time

    def _slow(_url, _t):
        _time.sleep(1.0)
        return {"database_specific": {"severity": "LOW"}}
    monkeypatch.setattr(sa, "_fetch_osv", _slow)
    rated, learned = await sa.rate([sa.Advisory("x", "1", "A")], {}, _policy(osv_budget_s=0.1))
    assert learned == {} and (rated[0].severity, rated[0].source) == ("", "unrated")


def _others_running():
    """Every task still running beside the test's own."""
    return [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]


async def test_lookups_past_the_budget_have_ended_when_the_rating_returns(monkeypatch):
    import threading
    let_go = threading.Event()
    monkeypatch.setattr(sa, "_fetch_osv", lambda _u, _t: let_go.wait(30) and {})
    try:
        _, learned = await sa.rate([sa.Advisory("x", "1", "A"), sa.Advisory("y", "1", "B")], {},
                                   _policy(osv_budget_s=0.1))
        assert learned == {} and _others_running() == [], "no lookup is left behind for a stop to miss"
    finally:
        let_go.set()


async def test_a_cancelled_rating_leaves_no_lookup_running(monkeypatch):
    """The sensor stopping cancels the scan: its lookups go with it."""
    import threading
    asked, let_go = threading.Event(), threading.Event()

    def _held(_url, _t):
        asked.set()
        let_go.wait(30)
        return {}
    monkeypatch.setattr(sa, "_fetch_osv", _held)
    scan = asyncio.ensure_future(sa.rate([sa.Advisory("x", "1", "A"), sa.Advisory("y", "1", "B")], {}, _policy()))
    try:
        await asyncio.to_thread(asked.wait, 30)
        scan.cancel()
        with pytest.raises(asyncio.CancelledError):
            await scan
        assert asked.is_set() and _others_running() == []
    finally:
        let_go.set()


async def test_a_lookup_done_inside_the_budget_is_kept_when_another_is_late(monkeypatch):
    import threading
    let_go = threading.Event()

    def _osv(url, _t):
        if url.endswith("/LATE"):
            let_go.wait(30)
        return {"database_specific": {"severity": "HIGH"}}
    monkeypatch.setattr(sa, "_fetch_osv", _osv)
    try:
        rated, learned = await sa.rate([sa.Advisory("x", "1", "LATE"), sa.Advisory("y", "1", "QUICK")], {},
                                       _policy(osv_budget_s=0.5))
        assert learned == {"QUICK": ["high", "label"]}
        assert [(a.id, a.source) for a in rated] == [("LATE", "unrated"), ("QUICK", "label")]
    finally:
        let_go.set()


async def test_a_lookup_that_breaks_does_not_take_the_others_with_it(monkeypatch):
    def _osv(url, _t):
        return ["not a record"] if url.endswith("/BROKEN") else {"database_specific": {"severity": "LOW"}}
    monkeypatch.setattr(sa, "_fetch_osv", _osv)
    rated, learned = await sa.rate([sa.Advisory("x", "1", "BROKEN"), sa.Advisory("y", "1", "FINE")], {}, _policy())
    assert learned == {"FINE": ["low", "label"]} and rated[0].source == "unrated"


async def test_lookups_run_side_by_side(monkeypatch):
    """Each lookup waits until BOTH are in flight: one after the other, neither is ever answered."""
    import threading
    both = threading.Barrier(2, timeout=5)

    def _osv(_url, _t):
        both.wait()
        return {"database_specific": {"severity": "LOW"}}
    monkeypatch.setattr(sa, "_fetch_osv", _osv)
    _, learned = await sa.rate([sa.Advisory("x", "1", "A"), sa.Advisory("y", "1", "B")], {}, _policy(osv_concurrency=2))
    assert learned == {"A": ["low", "label"], "B": ["low", "label"]}


async def test_an_unreachable_osv_leaves_the_advisory_unrated(monkeypatch):
    def _down(_url, _t):
        raise OSError("no route")
    monkeypatch.setattr(sa, "_fetch_osv", _down)
    rated, learned = await sa.rate([sa.Advisory("x", "1", "A", aliases=("B",))], {}, _policy())
    assert learned == {} and rated[0].source == "unrated"      # not remembered: tried again next scan


async def test_osv_answering_with_no_rating_is_remembered(monkeypatch):
    monkeypatch.setattr(sa, "_fetch_osv", lambda _u, _t: {"id": "A"})
    rated, learned = await sa.rate([sa.Advisory("x", "1", "A")], {}, _policy())
    assert learned == {"A": ["", "none"]} and (rated[0].severity, rated[0].source) == ("", "none")


# -- the state file ------------------------------------------------------------------------------------------


def test_state_is_private_whole_and_merged(tmp_path):
    path = tmp_path / "rh" / "security_audit.json"
    adv = sa.Advisory("aiohttp", "1", "A")
    sa.save(sa.ScanOutcome(sa.FOUND, packages=5, at=1.0, advisories=(adv,)), learned={"A": ["high", "label"]},
            path=path)
    sa.mark_proposed([adv.key], path=path)
    sa.save(sa.degraded(sa.OFFLINE, "pypi.org does not resolve"), learned={"B": ["low", "label"]}, path=path)
    kept = sa.load_state(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert kept["last_outcome"]["state"] == sa.DEGRADED and kept["last_outcome"]["reason"] == sa.OFFLINE
    assert set(kept["ratings"]) == {"A", "B"} and adv.key in kept["proposed"]


def test_state_lives_under_the_state_dirs_data_folder():
    from backend.core import state_dirs
    assert sa.state_path().is_relative_to(Path(state_dirs.get().data_dir))


@pytest.mark.parametrize("outcome,said", [
    ({}, "not run yet"),
    ({"state": "clean", "packages": 542, "at": 0}, "clean (542 packages audited"),
    ({"state": "advisories_found", "advisories": 374, "vulnerable_packages": 30, "packages": 542, "at": 0},
     "374 advisories in 30 of 542 packages"),
    ({"state": "degraded", "reason": "scanner_missing", "detail": "x is not installed", "at": 0},
     "DEGRADED (scanner_missing) -- x is not installed"),
])
def test_senses_says_the_last_outcome_as_it_was(outcome, said):
    assert said in sa.describe({"last_outcome": outcome} if outcome else {}, now=3600)


def test_senses_shows_the_dependency_audit(monkeypatch):
    from backend.core.ouroboros.governance import senses_repl
    monkeypatch.setattr(sa, "load_state", lambda path=None: {"last_outcome": {"state": "degraded",
                                                                             "reason": "offline", "at": 0}})
    out = senses_repl.dispatch_senses_command("/senses")
    assert out.ok and "dependency security audit: DEGRADED (offline)" in out.text

"""The pre-flight checklist checks the Claude models the policy names.

2026-11-23: claude-sonnet-4-20250514, retired 2026-06-15, was still sent --
seven failed requests, found by an email from Anthropic, not by JARVIS. The
key check (core.byok_preflight) finds that and a deprecation before it, but
only when someone runs it; the checklist runs its free Stage A at every boot,
optional (it never holds readiness), and says what it found the way every
other item does.
"""
from __future__ import annotations

import asyncio

import pytest

from backend.core import byok_preflight as bp
from backend.core import flight_check as fc
from backend.core.ouroboros.governance import paid_lanes
from tests.support import fake_credentials as fake


def report(*checks, account=None, catalog=15):
    return bp.Report(account or bp.Account(bp.OK), list(checks), catalog)


def check(model, *, fail=None, warn=None, replacement=""):
    c = bp.ModelCheck(model=model, uses=["assistant_models.jobs.x.model"], replacement=replacement)
    if warn:
        c.warn(*warn)
    if fail:
        c.fail(*fail)
    return c


@pytest.fixture
def lane(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", fake.ANTHROPIC_KEY)
    monkeypatch.setattr(paid_lanes, "switch_verdict",
                        lambda provider: paid_lanes.LaneVerdict(True, "on") if provider == "claude" else None)

    def found(r):
        async def verify(**kw):
            assert kw == {}                       # Stage A only: nothing is sent to a model
            return r
        monkeypatch.setattr(bp, "verify", verify)

    return found


def probe():
    return asyncio.run(fc._probe_claude_models(5.0))


def test_every_model_active_and_priced_is_go(lane):
    lane(report(check("claude-a"), check("claude-b")))
    outcome = probe()
    assert outcome.status is fc.Status.GO and outcome.detail == "2 models active and priced (15 in this key's catalog)"


def test_a_deprecated_model_is_limited_with_its_retirement_and_successor(lane):
    lane(report(check("claude-a"), check("claude-old", warn=("deprecated", "deprecated: retires 2027-01-22"),
                                         replacement="claude-new")))
    outcome = probe()
    assert outcome.status is fc.Status.LIMITED
    assert outcome.detail == "claude-old: deprecated: retires 2027-01-22 (newest of its line: claude-new)"
    assert "before its retirement date" in outcome.remedy


def test_a_retired_or_unpriced_model_is_no_go_before_any_request_fails(lane):
    lane(report(check("claude-gone", fail=("retired", "retired: requests naming it fail"), replacement="claude-new"),
                check("claude-old", warn=("deprecated", "deprecated: retires 2027-01-22"))))
    outcome = probe()
    assert outcome.status is fc.Status.NO_GO
    assert outcome.detail.startswith("claude-gone: retired: requests naming it fail (newest of its line: claude-new)")
    assert "claude-old: deprecated" in outcome.detail          # the warning is not lost behind the failure


@pytest.mark.parametrize("state", ["invalid_key", "billing_exhausted", "network", "no_key"])
def test_an_account_that_cannot_be_used_is_limited_with_the_way_to_check_it(lane, state):
    lane(report(account=bp.Account(state, "detail")))
    outcome = probe()
    assert (outcome.status, outcome.detail) == (fc.Status.LIMITED, bp.ACCOUNT_STATES[state])
    assert outcome.remedy == "run: python -m backend.core.byok_preflight"


def test_an_organization_on_hold_names_its_appeal(lane):
    lane(report(account=bp.Account("organization_on_hold", "held", 400, "https://example.invalid/appeal")))
    outcome = probe()
    assert outcome.status is fc.Status.LIMITED and outcome.remedy == "appeal: https://example.invalid/appeal"


def test_with_the_claude_lane_switched_off_nothing_is_asked(monkeypatch):
    monkeypatch.setattr(paid_lanes, "switch_verdict", lambda provider: paid_lanes.LaneVerdict(False, "switched off"))

    async def never(**kw):
        raise AssertionError("asked Anthropic with the lane off")

    monkeypatch.setattr(bp, "verify", never)
    outcome = probe()
    assert outcome.status is fc.Status.SKIPPED and "switched off" in outcome.detail


def test_the_key_never_reaches_the_checklist(lane):
    lane(report(account=bp.Account("invalid_key", f"bad key {fake.ANTHROPIC_KEY}")))
    outcome = probe()
    assert fake.ANTHROPIC_KEY not in outcome.detail + outcome.remedy


def test_a_report_withheld_for_holding_the_key_is_no_go(lane, monkeypatch):
    lane(report())
    monkeypatch.setattr(bp, "shown", lambda r: {"verdict": bp.FAIL, "withheld": bp.WITHHELD})
    outcome = probe()
    assert (outcome.status, outcome.detail) == (fc.Status.NO_GO, bp.WITHHELD)


def test_it_is_a_registered_optional_item_of_every_boot(monkeypatch):
    monkeypatch.setattr(fc, "_REGISTRY", {})
    monkeypatch.setattr(fc, "_builtin_registered", False)
    fc._ensure_builtin()
    item = fc._REGISTRY["claude_models"]
    assert (item.title, item.required, item.plural, item.probe) == ("Claude models", False, True,
                                                                    fc._probe_claude_models)


def test_a_failed_check_never_holds_readiness(lane, monkeypatch):
    lane(report(check("claude-gone", fail=("retired", "retired"))))
    monkeypatch.setattr(fc, "_REGISTRY", {})
    monkeypatch.setattr(fc, "_builtin_registered", True)
    fc.register(fc.Item("claude_models", "Claude models", "my cloud models", fc._probe_claude_models, plural=True))
    result = asyncio.run(fc.run())
    assert result.verdict != "not_ready" and result.results[0].outcome.status is fc.Status.NO_GO

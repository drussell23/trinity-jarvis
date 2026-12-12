"""The BYOK preflight: the key's catalog against every model the policy names.

Offline: the real SDK client over an httpx MockTransport stands in for
Anthropic, the price table is the policy file's own, and the spend ledger is
a temporary one.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3

import httpx
import pytest

import anthropic

from backend.core import byok_preflight as bp
from backend.core import paid_prices
from backend.core import spend_ledger as sl
from backend.core import voice_brain_lane
from backend.core.ouroboros.governance import paid_lanes
from tests.support import fake_credentials as fake

PRICED = paid_prices.priced_models("claude")
ACTIVE = PRICED[0]
UNPRICED_ACTIVE = "claude-test-active-unpriced"
DEPRECATED = "claude-test-deprecated"
ALIAS, DATED = "claude-test-alias", "claude-test-alias-20990101"


def info(model, lifecycle="active", line="sonnet", created="2026-01-01T00:00:00Z", retires=None):
    return {"type": "model", "id": model, "display_name": model, "created_at": created, "lifecycle": lifecycle,
            "line": line, "deprecated_at": None if lifecycle == "active" else "2026-09-30T00:00:00Z",
            "retires_at": retires, "max_input_tokens": 1000, "max_tokens": 100, "capabilities": None}


CATALOG = [info(ACTIVE, created="2026-10-01T00:00:00Z"), info(UNPRICED_ACTIVE, created="2026-01-01T00:00:00Z"),
           info(DEPRECATED, "deprecated", retires="2026-12-31T00:00:00Z"), info(DATED, line="haiku")]


def answered(model):
    return {"id": "msg_1", "type": "message", "role": "assistant", "model": model,
            "content": [{"type": "text", "text": "ready"}], "stop_reason": "end_turn", "stop_sequence": None,
            "usage": {"input_tokens": 12, "output_tokens": 2, "cache_read_input_tokens": 0,
                      "cache_creation_input_tokens": 0}}


class Anthropic:
    """What the transport answers, and what reached it."""

    def __init__(self, error=None, catalog=CATALOG, page=1000, message_error=None):
        self.error, self.catalog, self.seen, self.page = error, catalog, [], page
        self.message_error, self.bodies = message_error, []

    def __call__(self, request):
        self.seen.append((request.method, request.url.path, dict(request.url.params.multi_items())))
        if self.error is not None:
            status, body = self.error
            return httpx.Response(status, json=body)
        path = request.url.path
        if path == "/v1/models":
            stage = request.url.params.get("lifecycle[]")
            # the API's default list: everything not retired (a stage it adds later is listed too)
            data = [m for m in self.catalog if (m["lifecycle"] != "retired" if stage is None else m["lifecycle"] == stage)]
            after = request.url.params.get("after_id")
            if after:
                data = data[[m["id"] for m in data].index(after) + 1:]
            page = data[:self.page]
            return httpx.Response(200, json={"data": page, "has_more": len(data) > len(page),
                                             "first_id": page[0]["id"] if page else None,
                                             "last_id": page[-1]["id"] if page else None})
        if path.startswith("/v1/models/"):
            wanted = path.rsplit("/", 1)[1]
            if wanted == ALIAS:
                return httpx.Response(200, json=info(DATED, line="haiku"))
            return httpx.Response(404, json={"type": "error", "error": {"type": "not_found_error",
                                                                        "message": f"model: {wanted}"}})
        if path == "/v1/messages":
            self.bodies.append(json.loads(request.content))
            if self.message_error is not None:
                status, body = self.message_error
                return httpx.Response(status, json=body, headers={"request-id": "req_probe_fault"})
            return httpx.Response(200, json=answered(self.bodies[-1]["model"]), headers={"request-id": "req_probe_ok"})
        return httpx.Response(500, json={})


@pytest.fixture
def lane(tmp_path, monkeypatch):
    path = tmp_path / "spend" / "ledger.db"
    monkeypatch.setattr(sl, "ledger_path", lambda: path)
    monkeypatch.setenv("ANTHROPIC_API_KEY", fake.ANTHROPIC_KEY)
    monkeypatch.setenv(paid_lanes.MASTER_ENV, "true")
    for env in ("JARVIS_CLAUDE_ENABLED", "JARVIS_PROVIDER_CLAUDE_DISABLED", "JARVIS_CLAUDE_DAILY_CAP_USD",
                "JARVIS_AEGIS_URL", "JARVIS_AEGIS_ENABLED", sl.BUDGET_TZ_ENV, "JARVIS_SPEND_HOLD_TTL_S"):
        monkeypatch.delenv(env, raising=False)
    paid_lanes.reset_for_tests()

    def serve(wire):
        client = anthropic.AsyncAnthropic(api_key=fake.ANTHROPIC_KEY, max_retries=0,
                                          http_client=httpx.AsyncClient(transport=httpx.MockTransport(wire)))
        monkeypatch.setattr(voice_brain_lane, "claude_client", lambda: client)
        return wire

    yield serve, path
    asyncio.run(sl.close_ledger())
    paid_lanes.reset_for_tests()


def policy(*models):
    return {"assistant_models": {"jobs": {f"job_{i}": {"provider": "claude", "model": m} for i, m in enumerate(models)}},
            bp._PRICES_SECTION: {"providers": {"claude": {"models": {"claude-only-priced-here": {}}}}}}


def run(**kw):
    return asyncio.run(bp.verify(**kw))


def by_model(report):
    return {c.model: c for c in report.models}


# ------------------------------------------------------------------ what is named

def test_every_claude_model_the_policy_names_is_found_with_where_outside_the_price_table():
    found = bp.named_models({"a": {"b": [{"model": "claude-x"}], "c": "claude-x"}, "d": {"e": "not-a-model"},
                             "paid_model_prices": {"m": {"claude-priced-only": 1}, "alias": "claude-priced-only"}},
                            environ={})
    assert found == {"claude-x": ["a.b[0].model", "a.c"]}


def test_a_model_override_in_the_environment_is_checked_and_other_variables_are_not():
    found = bp.named_models({}, environ={"JARVIS_INTERACTIVE_CLAUDE_MODEL": "claude-y", "VISION_MODEL": "claude-y",
                                         "AI_AGENT": "claude-code_2-1-331_agent", "PATH": "/usr/bin",
                                         "DOUBLEWORD_MODEL": "deepseek-ai/DeepSeek-V4.1-Flash",
                                         "WHISPER_MODEL": "large-v3", "JARVIS_EMBEDDING_MODEL": "bge-small-en-v1.5",
                                         "OLLAMA_MODEL": "codellama"})
    assert found == {"claude-y": ["env:JARVIS_INTERACTIVE_CLAUDE_MODEL", "env:VISION_MODEL"]}


@pytest.mark.parametrize("name, value", [("ANTHROPIC_MODEL", "sonnet-5.5"), ("JARVIS_CLAUDE_MODEL", "gpt-4o"),
                                         ("CLAUDE_DEFAULT_MODEL", "claude sonnet")])
def test_a_typo_in_an_override_named_for_claude_is_checked_and_fails(lane, name, value):
    serve, _ = lane
    serve(Anthropic())
    found = bp.named_models({}, environ={name: value})
    assert found == {value: [f"env:{name}"]}
    report = asyncio.run(bp.check_models(voice_brain_lane.claude_client(), found))[0][0]
    assert report.verdict == bp.FAIL and report.codes == ["not_served", "unpriced"]


def test_a_claude_knob_that_is_not_a_model_is_not_checked():
    assert bp.named_models({}, environ={"JARVIS_CLAUDE_MODEL_TIMEOUT_S": "30", "ANTHROPIC_MODEL": "",
                                        "JARVIS_CLAUDE_ENABLED": "true"}) == {}


def test_the_real_policy_is_read_whole_and_a_price_row_is_not_a_use():
    found = bp.named_models(environ={})
    assert found, "the policy names Claude models"
    assert not any(where.startswith("paid_model_prices") for uses in found.values() for where in uses)


# ------------------------------------------------------------------ Stage A

def test_each_model_is_judged_by_its_lifecycle_and_the_price_table(lane):
    serve, _ = lane
    wire = serve(Anthropic())
    report = run(policy=policy(ACTIVE, UNPRICED_ACTIVE, DEPRECATED, "claude-test-gone"))
    checks = by_model(report)
    assert report.account.ok and report.catalog == len(CATALOG)
    assert checks[ACTIVE].verdict == bp.OK
    assert checks[UNPRICED_ACTIVE].verdict == bp.FAIL and checks[UNPRICED_ACTIVE].codes == ["unpriced"]
    assert checks[DEPRECATED].verdict == bp.FAIL  # deprecated (warn) AND unpriced (fail)
    assert checks[DEPRECATED].codes[-1] == "unpriced"
    assert checks["claude-test-gone"].verdict == bp.FAIL and checks["claude-test-gone"].codes == ["not_served", "unpriced"]
    assert report.verdict == bp.FAIL
    # two streams: the default list (active + deprecated) and retired by name
    stages = sorted(str(p.get("lifecycle[]")) for m, path, p in wire.seen if path == "/v1/models")
    assert stages == ["None", "retired"]
    # Stage A sends nothing billable
    assert not any(path == "/v1/messages" for _, path, _ in wire.seen)


@pytest.mark.parametrize("retires, code", [("2999-12-31T00:00:00Z", "deprecated"),
                                            ("2000-01-01T00:00:00Z", "retirement_overdue"),
                                            (None, "deprecated")])
def test_a_deprecated_but_priced_model_warns_with_its_replacement(lane, retires, code):
    serve, _ = lane
    priced_old = PRICED[-1] if len(PRICED) > 1 else ACTIVE
    if priced_old == ACTIVE:
        pytest.skip("the price table has one Claude model")
    catalog = [info(ACTIVE, created="2026-10-01T00:00:00Z"),
               info(priced_old, "deprecated", created="2025-01-01T00:00:00Z", retires=retires)]
    serve(Anthropic(catalog=catalog))
    report = run(policy=policy(ACTIVE, priced_old))
    check = by_model(report)[priced_old]
    # an overdue date is urgent, but only the catalog's lifecycle says retired
    assert check.verdict == bp.WARN and check.codes == [code] and check.replacement == ACTIVE
    assert set(check.codes) <= set(bp.MODEL_CODES)
    assert report.verdict == bp.WARN


def test_a_retired_model_fails_by_its_lifecycle_whatever_its_dates(lane):
    serve, _ = lane
    serve(Anthropic(catalog=[info(ACTIVE), info("claude-test-retired", "retired", retires="2999-01-01T00:00:00Z")]))
    check = by_model(run(policy=policy("claude-test-retired")))["claude-test-retired"]
    assert check.codes[0] == "retired" and check.verdict == bp.FAIL and set(check.codes) <= set(bp.MODEL_CODES)
    assert check.reasons[0] == "retired: requests naming it fail"


def test_every_page_of_the_catalog_is_read(lane):
    serve, _ = lane
    many = [info(ACTIVE, created="2026-10-01T00:00:00Z")] + [info(f"claude-test-{i:03d}") for i in range(25)]
    wire = serve(Anthropic(catalog=many, page=4))
    report = run(policy=policy(ACTIVE, "claude-test-024"))
    assert report.catalog == len(many)
    assert by_model(report)["claude-test-024"].lifecycle == "active"     # on the last page, not resolved one by one
    assert not any(path.startswith("/v1/models/") for _, path, _ in wire.seen)


def test_a_catalog_past_its_ceiling_is_refused_not_read_in_part(lane, monkeypatch):
    serve, _ = lane
    monkeypatch.setenv("JARVIS_BYOK_CATALOG_CEILING", "3")
    serve(Anthropic(catalog=[info(f"claude-test-{i}") for i in range(10)], page=2))
    report = run(policy=policy(ACTIVE))
    assert report.account.state == "unknown" and "CatalogTooLarge" in report.account.detail
    assert report.verdict == bp.FAIL


def test_an_alias_the_catalog_lists_under_a_dated_id_is_resolved(lane):
    serve, _ = lane
    serve(Anthropic())
    check = by_model(run(policy=policy(ALIAS)))[ALIAS]
    assert check.lifecycle == "active" and check.served_as == DATED
    assert check.verdict == bp.FAIL and check.codes == ["unpriced"]


def test_the_replacement_is_the_newest_active_priced_model_of_the_line():
    listed = {m["id"]: bp._info(type("M", (), {"model_dump": lambda self, m=m: m})()) for m in [
        info("claude-a", created="2026-01-01T00:00:00Z"), info("claude-b", created="2026-06-01T00:00:00Z"),
        info("claude-c", created="2026-09-01T00:00:00Z"), info("claude-h", line="haiku")]}
    assert bp._replacement("sonnet", listed, lambda m: m != "claude-c") == "claude-b"
    assert bp._replacement("sonnet", listed, lambda m: False) == "claude-c"
    assert bp._replacement("", listed, lambda m: True) == ""


# ------------------------------------------------------------------ the account

ON_HOLD = {"type": "error", "error": {"type": "invalid_request_error", "message": "Organization is on hold.",
                                      "details": {"error_code": "organization_on_hold",
                                                  "appeal_url": "https://example.invalid/appeal"}}}


@pytest.mark.parametrize("status, body, state", [
    (401, {"type": "error", "error": {"type": "authentication_error", "message": "invalid x-api-key"}}, "invalid_key"),
    (403, {"type": "error", "error": {"type": "permission_error", "message": "not allowed"}}, "permission_denied"),
    (402, {"type": "error", "error": {"type": "billing_error", "message": "payment failed"}}, "billing_exhausted"),
    (400, {"type": "error", "error": {"type": "invalid_request_error",
                                      "message": "Your credit balance is too low to access the Anthropic API."}},
     "billing_exhausted"),
    (400, ON_HOLD, "organization_on_hold"),
    (429, {"type": "error", "error": {"type": "rate_limit_error", "message": "slow down"}}, "rate_limited"),
    (529, {"type": "error", "error": {"type": "overloaded_error", "message": "overloaded"}}, "server_error"),
])
def test_the_account_is_told_apart_by_how_the_catalog_answers(lane, status, body, state):
    serve, _ = lane
    serve(Anthropic(error=(status, body)))
    report = run(policy=policy(ACTIVE))
    assert report.account.state == state and report.account.status == status
    assert state in bp.ACCOUNT_STATES and report.verdict == bp.FAIL
    if state == "organization_on_hold":
        assert report.account.appeal_url == "https://example.invalid/appeal"


def test_no_network_is_not_mistaken_for_the_account(lane):
    serve, _ = lane

    def unreachable(request):
        raise httpx.ConnectError("no route", request=request)

    serve(unreachable)
    assert run(policy=policy(ACTIVE)).account.state == "network"


def test_no_key_is_said_without_asking_anthropic(lane, monkeypatch):
    serve, _ = lane
    wire = serve(Anthropic())
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    report = run(policy=policy(ACTIVE))
    assert report.account.state == "no_key" and not wire.seen
    assert [c.model for c in report.models] == [ACTIVE]


# ------------------------------------------------------------------ the key never leaves

def test_the_key_is_never_shown_even_when_an_answer_repeats_it(lane):
    serve, _ = lane
    serve(Anthropic(error=(401, {"type": "error", "error": {"type": "authentication_error",
                                                            "message": f"bad key {fake.ANTHROPIC_KEY}"}})))
    view = bp.shown(run(policy=policy(ACTIVE)))
    text = json.dumps(view) + bp.render(view)
    assert fake.ANTHROPIC_KEY not in text
    assert view["verdict"] == bp.FAIL


def test_a_report_that_still_holds_the_key_is_withheld(lane, monkeypatch):
    report = bp.Report(bp.Account("unknown", detail=fake.ANTHROPIC_KEY))
    monkeypatch.setattr("backend.core.voice_memory.scrub_struct", lambda node, known=frozenset(): (node, 0))
    view = bp.shown(report)
    assert view == {"verdict": bp.FAIL, "withheld": bp.WITHHELD}


# ------------------------------------------------------------------ Stage B

def test_the_probe_goes_through_paid_call_on_the_cheapest_passing_model_and_is_settled(lane):
    serve, ledger = lane
    wire = serve(Anthropic())
    report = run(policy=policy(*PRICED, UNPRICED_ACTIVE), live_probe=True)
    probe = report.probe
    passing = [c.model for c in report.models if c.verdict == bp.OK]
    assert probe.sent and not probe.fault and probe.model in passing
    assert probe.model == bp._cheapest(report.models, len(bp._PROBE_PROMPT), 32)
    assert probe.ledger_spent_usd > 0 and probe.ledger_held_usd == 0
    sent = [p for m, path, p in wire.seen if path == "/v1/messages"]
    assert len(sent) == 1
    db = sqlite3.connect(str(ledger))
    try:
        rows = db.execute("SELECT model, job, state, detail FROM holds").fetchall()
    finally:
        db.close()
    assert [r[:3] for r in rows] == [(probe.model, bp.PROBE_JOB, "settled")]
    # settled on the usage Anthropic reported, not on an estimate
    assert json.loads(rows[0][3])["usage"]["input"] == 12 and "settled_at" not in json.loads(rows[0][3])


def test_the_probe_is_refused_not_sent_when_the_lane_is_off(lane, monkeypatch):
    serve, _ = lane
    wire = serve(Anthropic())
    monkeypatch.setenv(paid_lanes.MASTER_ENV, "false")
    paid_lanes.reset_for_tests()
    report = run(policy=policy(ACTIVE), live_probe=True)
    assert report.probe.fault.startswith("lane_off") and not report.probe.sent
    assert not any(path == "/v1/messages" for _, path, _ in wire.seen)
    assert report.verdict == bp.FAIL


def test_no_probe_when_nothing_passed(lane):
    serve, _ = lane
    wire = serve(Anthropic())
    report = run(policy=policy(UNPRICED_ACTIVE), live_probe=True)
    assert report.probe.fault == "no model passed Stage A"
    assert not any(path == "/v1/messages" for _, path, _ in wire.seen)


# ------------------------------------------------------------------ the CLI

def test_the_cli_exit_code_follows_the_verdict(lane, monkeypatch, capsys):
    serve, _ = lane
    serve(Anthropic())
    monkeypatch.setattr(bp, "named_models", lambda policy=None, environ=None: {ACTIVE: ["test"]})
    monkeypatch.setattr("backend.core.env_bootstrap.load_env_once", lambda path=None: True)
    assert bp.main(["--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["verdict"] == bp.OK and fake.ANTHROPIC_KEY not in json.dumps(out)


def test_an_account_failure_exits_apart_from_a_model_failure(lane, monkeypatch, capsys):
    serve, _ = lane
    monkeypatch.setattr("backend.core.env_bootstrap.load_env_once", lambda path=None: True)
    monkeypatch.setattr(bp, "named_models", lambda policy=None, environ=None: {UNPRICED_ACTIVE: ["test"]})
    serve(Anthropic())
    assert bp.main([]) == bp.EXIT_MODEL
    serve(Anthropic(error=(400, ON_HOLD)))
    assert bp.main(["--json"]) == bp.EXIT_ACCOUNT
    out = json.loads(capsys.readouterr().out.split("VERDICT  fail", 1)[-1].strip())
    assert out["account"]["state"] == "organization_on_hold"
    assert out["account"]["appeal_url"] == "https://example.invalid/appeal"


def test_a_crash_is_one_scrubbed_line_on_stderr_without_a_traceback(lane, monkeypatch, capsys):
    serve, _ = lane
    serve(Anthropic())
    monkeypatch.setattr("backend.core.env_bootstrap.load_env_once", lambda path=None: True)

    async def broken(live_probe):
        raise RuntimeError(f"boom with {fake.ANTHROPIC_KEY} inside")

    monkeypatch.setattr(bp, "_run", broken)
    assert bp.main([]) == bp.EXIT_INTERNAL
    captured = capsys.readouterr()
    assert fake.ANTHROPIC_KEY not in captured.out + captured.err
    assert "Traceback" not in captured.err and "could not run" in captured.err


# ------------------------------------------------------------------ the probe is not the user

def test_the_probe_spends_from_its_own_pool_not_the_users():
    from backend.core import spend_pools

    pool = spend_pools.pool_of(bp.PROBE_JOB)
    assert pool is not None and not pool.default and pool.yields_to_live_s == 0


def test_a_probe_does_not_tell_the_engine_the_user_was_just_served(lane):
    from backend.core import spend_pools

    serve, _ = lane
    serve(Anthropic())
    assert run(policy=policy(ACTIVE), live_probe=True).probe.sent
    claimed = sorted({j for p in spend_pools.pools().values() if not p.default for j in p.jobs})
    assert asyncio.run(sl.last_served(claimed)) is None



# ------------------------------------------------------------------ the account, branch by branch

def status_error(status, body, request_id="req_x"):
    request = httpx.Request("GET", "https://api.anthropic.com/v1/models")
    response = httpx.Response(status, json=body, request=request, headers={"request-id": request_id} if request_id else {})
    return anthropic.APIStatusError("refused", response=response, body=body)


@pytest.mark.parametrize("status, kind, state", [
    (401, "", "invalid_key"), (418, "authentication_error", "invalid_key"),
    (403, "", "permission_denied"), (418, "permission_error", "permission_denied"),
    (402, "", "billing_exhausted"), (418, "billing_error", "billing_exhausted"),
    (429, "", "rate_limited"), (418, "rate_limit_error", "rate_limited"),
    (500, "", "server_error"), (409, "", "unknown"),
])
def test_either_the_status_or_the_error_type_alone_names_the_state(status, kind, state):
    body = {"type": "error", "error": {"type": kind, "message": "m"}} if kind else {"error": {"message": "m"}}
    account = bp.account_of(status_error(status, body))
    assert (account.state, account.status, account.request_id, account.detail) == (state, status, "req_x", "m")
    assert account.state in bp.ACCOUNT_STATES


def test_on_hold_is_read_wherever_the_code_and_appeal_are_written():
    for error in ({"type": "invalid_request_error", "message": "held", "error_code": "organization_on_hold",
                   "appeal_url": "https://example.invalid/a"},
                  {"type": "invalid_request_error", "message": "held",
                   "details": {"error_code": "organization_on_hold", "appeal_url": "https://example.invalid/a"}}):
        account = bp.account_of(status_error(400, {"type": "error", "error": error}))
        assert (account.state, account.appeal_url) == ("organization_on_hold", "https://example.invalid/a")


def test_long_answers_are_cut_and_a_missing_request_id_is_empty():
    long = "x" * 1000
    account = bp.account_of(status_error(500, {"error": {"message": long}}, request_id=""))
    assert len(account.detail) == 300 and account.request_id == ""
    assert len(bp.account_of(RuntimeError(long)).detail) == 300


def test_what_is_not_an_http_answer():
    no_key = bp.account_of(TypeError("Could not resolve authentication method"))
    assert (no_key.state, no_key.detail) == ("no_key", "no Claude key is set where the lane reads it")
    assert bp.account_of(TypeError("something else")).state == "unknown"
    assert bp.account_of(RuntimeError("boom")).detail == "RuntimeError: boom"
    assert "network" in bp.ACCOUNT_STATES and "no_key" in bp.ACCOUNT_STATES and "unknown" in bp.ACCOUNT_STATES


# ------------------------------------------------------------------ judging, case by case

def test_every_code_is_a_declared_one_and_has_its_reason(lane):
    serve, _ = lane
    serve(Anthropic(catalog=CATALOG + [info("claude-test-beta", "beta")]))
    report = run(policy=policy(ACTIVE, UNPRICED_ACTIVE, DEPRECATED, "claude-test-gone", "claude-test-beta"))
    for check in report.models:
        assert set(check.codes) <= set(bp.MODEL_CODES) and len(check.codes) == len(check.reasons)
    checks = by_model(report)
    assert checks["claude-test-beta"].codes[0] == "lifecycle_unknown" and "beta" in checks["claude-test-beta"].reasons[0]
    assert "price table" in checks[UNPRICED_ACTIVE].reasons[0]
    assert "does not serve it" in checks["claude-test-gone"].reasons[0]
    assert checks[DEPRECATED].reasons[0] == "deprecated: retires 2026-12-31"
    assert (checks[DEPRECATED].line, checks[DEPRECATED].retires_at) == ("sonnet", "2026-12-31T00:00:00Z")


def test_a_deprecated_model_without_a_date_says_so(lane):
    serve, _ = lane
    serve(Anthropic(catalog=[info(DEPRECATED, "deprecated")]))
    assert by_model(run(policy=policy(DEPRECATED)))[DEPRECATED].reasons[0] == "deprecated: retirement not yet scheduled"


def test_the_replacement_is_never_a_deprecated_or_another_lines_model():
    rows = [info("claude-a", created="2026-01-01T00:00:00Z"), info("claude-newer-old", "deprecated", created="2026-12-01T00:00:00Z"),
            info("claude-other-line", line="opus", created="2026-12-02T00:00:00Z")]
    listed = {m["id"]: m for m in rows}
    assert bp._replacement("sonnet", listed, lambda m: True) == "claude-a"


def test_times_that_cannot_be_read_are_none():
    assert bp._moment("") is None and bp._moment("not a time") is None
    assert bp._moment("2026-01-01T00:00:00Z") == bp._moment("2026-01-01T00:00:00+00:00")


def test_the_catalog_is_asked_for_whole_pages():
    class Models:
        def __init__(self):
            self.asked = []

        def list(self, **kw):
            self.asked.append(kw)

            async def none():
                return
                yield

            return none()

    client = type("C", (), {})()
    client.models = Models()
    assert asyncio.run(bp.catalog(client)) == {}
    assert sorted(str(kw.get("extra_query")) for kw in client.models.asked) == ["None", "{'lifecycle[]': 'retired'}"]
    assert all(kw["limit"] == 1000 for kw in client.models.asked)


# ------------------------------------------------------------------ the report's verdict

def test_the_report_verdict_weighs_the_probe():
    good = bp.ModelCheck(model=ACTIVE, uses=["x"])
    warn = bp.ModelCheck(model=DEPRECATED, uses=["x"])
    warn.warn("deprecated", "deprecated")
    assert bp.Report(bp.Account(bp.OK), [good, warn]).verdict == bp.WARN
    assert bp.Report(bp.Account(bp.OK), [good], probe=bp.Probe(model=ACTIVE, sent=True)).verdict == bp.OK
    assert bp.Report(bp.Account(bp.OK), [good], probe=bp.Probe(model=ACTIVE, sent=False)).verdict == bp.FAIL
    assert bp.Report(bp.Account(bp.OK), [good], probe=bp.Probe(model=ACTIVE, sent=True, fault="x")).verdict == bp.FAIL
    assert (bp.OK, bp.WARN, bp.FAIL) == ("ok", "warn", "fail")          # what --json says


def test_without_a_key_nothing_is_claimed_about_the_models(lane, monkeypatch):
    serve, _ = lane
    serve(Anthropic())
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    report = run(policy=policy(ACTIVE))
    assert report.catalog == 0 and report.account.status == 0
    assert report.account.detail == "no Claude key is set where the lane reads it"
    assert [(c.verdict, c.priced, c.codes) for c in report.models] == [(bp.OK, False, [])]


# ------------------------------------------------------------------ the probe, field by field

def test_the_probe_reports_what_came_back(lane):
    serve, _ = lane
    wire = serve(Anthropic())
    probe = run(policy=policy(ACTIVE), live_probe=True).probe
    assert (probe.stop_reason, probe.request_id, probe.usage) == ("end_turn", "req_probe_ok", {"input": 12, "output": 2})
    assert probe.seconds > 0
    assert wire.bodies[0]["messages"] == [{"role": "user", "content": bp._PROBE_PROMPT}]


def test_a_probe_the_api_refuses_reports_the_account_and_releases_its_hold(lane):
    serve, ledger = lane
    serve(Anthropic(message_error=(500, {"type": "error", "error": {"type": "api_error", "message": "x" * 900}})))
    probe = run(policy=policy(ACTIVE), live_probe=True).probe
    assert probe.fault.startswith("server_error: ") and len(probe.fault) == 300
    assert probe.request_id == "req_probe_fault" and not probe.sent
    assert probe.ledger_held_usd == 0


def test_the_probe_reports_the_ledgers_own_before_and_after(lane, monkeypatch):
    serve, _ = lane
    serve(Anthropic())
    readings = iter([sl.Standing("claude", "d", 1.0, 0.5, 5.0), sl.Standing("claude", "d", 1.25, 0.75, 5.0)])

    async def standing(provider):
        return next(readings)

    monkeypatch.setattr(sl, "standing", standing)
    probe = run(policy=policy(ACTIVE), live_probe=True).probe
    assert (probe.ledger_spent_usd, probe.ledger_held_usd) == (0.25, 0.25)


def test_a_probe_with_nothing_to_send_records_nothing(lane):
    serve, _ = lane
    serve(Anthropic())
    probe = run(policy=policy(UNPRICED_ACTIVE), live_probe=True).probe
    assert (probe.seconds, probe.ledger_spent_usd, probe.ledger_held_usd, probe.sent) == (0.0, 0.0, 0.0, False)


# ------------------------------------------------------------------ what is shown

def test_with_no_key_configured_the_report_is_shown_as_it_is(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    paid_lanes.reset_for_tests()
    view = bp.shown(bp.Report(bp.Account("no_key", "none")))
    assert view["account"]["state"] == "no_key" and "withheld" not in view


def test_withheld_is_rendered_and_exits_as_the_check_failing():
    view = {"verdict": bp.FAIL, "withheld": bp.WITHHELD}
    assert bp.render(view) == bp.WITHHELD and bp.exit_code(view) == bp.EXIT_INTERNAL


def test_the_exit_codes_are_the_documented_numbers():
    assert (bp.EXIT_OK, bp.EXIT_WARN, bp.EXIT_MODEL, bp.EXIT_ACCOUNT, bp.EXIT_INTERNAL) == (0, 1, 2, 3, 4)
    assert bp.exit_code({"account": {"state": "ok"}, "verdict": "warn"}) == 1
    assert bp.exit_code({"account": {"state": "ok"}, "verdict": "fail"}) == 2


def _view(account, models=(), probe=None, catalog=15):
    return bp.Report(account, list(models), catalog, probe).to_dict()


def test_render_says_every_part_of_the_report():
    ok = bp.ModelCheck(model="claude-a", uses=["p.one", "env:X_MODEL"])
    bad = bp.ModelCheck(model="claude-b", uses=["p.two"], served_as="claude-b-2099", replacement="claude-a")
    bad.fail("unpriced", "not priced")
    bad.warn("deprecated", "old")
    text = bp.render(_view(bp.Account(bp.OK), [ok, bad], bp.Probe(model="claude-a", sent=True, stop_reason="end_turn",
                                                                ledger_spent_usd=0.000004, seconds=0.5)))
    assert text.splitlines() == [
        "ACCOUNT  ok (15 models in the catalog)",
        "ok       claude-a",
        "         named at: p.one, env:X_MODEL",
        "FAIL     claude-b (served as claude-b-2099)",
        "         - not priced",
        "         - old",
        "         - newest active in its line: claude-a",
        "         named at: p.two",
        "PROBE    ok claude-a in 0.5 s, stop end_turn; ledger +$0.000004 spent, +0.000000 still held",
        "VERDICT  fail",
    ]
    warned = bp.ModelCheck(model="claude-c", uses=["p"])
    warned.warn("deprecated", "old")
    assert bp.render(_view(bp.Account(bp.OK), [warned])).splitlines()[1] == "WARN     claude-c"


def test_render_says_why_the_account_failed_and_a_failed_probe():
    text = bp.render(_view(bp.Account("organization_on_hold", "held", 400, "https://example.invalid/a", "req_1"),
                           probe=bp.Probe(model="", fault="lane_off: off")))
    assert text.splitlines() == [
        "ACCOUNT  " + bp.ACCOUNT_STATES["organization_on_hold"],
        "         detail: held",
        "         appeal_url: https://example.invalid/a",
        "         request_id: req_1",
        "PROBE    FAIL -: lane_off: off",
        "VERDICT  fail",
    ]
    assert bp.render(_view(bp.Account("no_key"))).splitlines() == ["ACCOUNT  " + bp.ACCOUNT_STATES["no_key"],
                                                                   "VERDICT  fail"]


# ------------------------------------------------------------------ the CLI around it

def test_the_cli_reads_the_named_env_quiets_the_sdk_and_closes_the_ledger(lane, monkeypatch, tmp_path, capsys):
    import logging

    serve, _ = lane
    serve(Anthropic())
    read, closed = [], []
    monkeypatch.setattr("backend.core.env_bootstrap.load_env_once", lambda path=None: read.append(path) or True)
    monkeypatch.setattr(bp, "named_models", lambda policy=None, environ=None: {ACTIVE: ["test"]})
    real_close = sl.close_ledger

    async def close():
        closed.append(True)
        await real_close()

    monkeypatch.setattr(sl, "close_ledger", close)
    logging.getLogger("anthropic").setLevel(logging.DEBUG)
    env = tmp_path / "x.env"
    assert bp.main(["--env", str(env), "--live-probe"]) == bp.EXIT_OK
    assert read == [env] and closed == [True]
    assert all(logging.getLogger(n).level == logging.WARNING for n in ("anthropic", "httpx", "httpcore"))
    assert bp.main(["--env", str(env)]) == bp.EXIT_OK and closed == [True]   # only a probe opens the ledger
    capsys.readouterr()


def test_a_crash_line_is_bounded(lane, monkeypatch, capsys):
    serve, _ = lane
    serve(Anthropic())
    monkeypatch.setattr("backend.core.env_bootstrap.load_env_once", lambda path=None: True)

    async def broken(live_probe):
        raise RuntimeError("y" * 5000)

    monkeypatch.setattr(bp, "_run", broken)
    bp.main([])
    assert len(capsys.readouterr().err.strip()) <= 500


def test_it_runs_as_a_module():
    import subprocess
    import sys

    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    done = subprocess.run([sys.executable, "-m", "backend.core.byok_preflight", "--help"], cwd=root,
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0 and "--live-probe" in done.stdout



def test_a_long_seam_refusal_is_cut(lane, monkeypatch):
    serve, _ = lane
    serve(Anthropic())
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def refusing(*a, **kw):
        raise voice_brain_lane.BrainFault("spend_cap", "z" * 900)
        yield

    monkeypatch.setattr(voice_brain_lane, "paid_call", refusing)
    probe = run(policy=policy(ACTIVE), live_probe=True).probe
    assert probe.fault.startswith("spend_cap: ") and len(probe.fault) == 300


#: A key with no shape a redactor knows: only naming it as the secret takes it out.
PLAIN_KEY = "plainvaluewithnoknownshape0123456789"


def test_the_key_is_taken_out_because_it_is_named_not_only_by_its_shape(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", PLAIN_KEY)
    paid_lanes.reset_for_tests()
    view = bp.shown(bp.Report(bp.Account("invalid_key", detail=f"bad key {PLAIN_KEY}")))
    assert "withheld" not in view and PLAIN_KEY not in json.dumps(view)
    assert bp._scrubbed_line(f"crash {PLAIN_KEY}") != bp.WITHHELD
    assert PLAIN_KEY not in bp._scrubbed_line(f"crash {PLAIN_KEY}")


def test_the_probes_output_cap_is_the_setting(lane, monkeypatch):
    serve, _ = lane
    wire = serve(Anthropic())
    run(policy=policy(ACTIVE), live_probe=True)
    monkeypatch.setenv("JARVIS_BYOK_PROBE_MAX_TOKENS", "7")
    run(policy=policy(ACTIVE), live_probe=True)
    assert [b["max_tokens"] for b in wire.bodies] == [32, 7]


def test_the_catalog_is_asked_within_the_timeout_setting_and_one_retry(lane, monkeypatch):
    serve, _ = lane
    serve(Anthropic())
    real = voice_brain_lane.claude_client()
    asked = []

    class Recording:
        def with_options(self, **kw):
            asked.append(kw)
            return real.with_options(**kw)

    monkeypatch.setattr(voice_brain_lane, "claude_client", lambda: Recording())
    run(policy=policy(ACTIVE))
    monkeypatch.setenv("JARVIS_BYOK_PREFLIGHT_TIMEOUT_S", "0.2")      # below the floor: the default
    run(policy=policy(ACTIVE))
    monkeypatch.setenv("JARVIS_BYOK_PREFLIGHT_TIMEOUT_S", "2")       # above the 1 s floor
    run(policy=policy(ACTIVE))
    assert asked == [{"timeout": 20.0, "max_retries": 1}, {"timeout": 20.0, "max_retries": 1},
                     {"timeout": 2.0, "max_retries": 1}]

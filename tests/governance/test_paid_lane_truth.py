"""A paid lane says truthfully why it cannot work (live session 2026-12-02).

A stale key's 401 rendered as "anthropic is out of credit", because (1) a
refused key had no state of its own and (2) a refusal recorded in August was
never cleared by anything that happened since. The operator had credit and
was sent to the billing page. These pin the contract: the vendor's own class
decides, a refused key is a key problem naming where the key came from, the
newest evidence wins, and a rotated key is not judged by the old one.
"""
from __future__ import annotations

import json
import time

import pytest

from backend.core.ouroboros.governance import capability_state as cs
from backend.core.ouroboros.governance import economic_state as es
from backend.core.ouroboros.governance import provider_liquidity_ledger as pl

ANTHROPIC_401 = {"type": "error", "error": {"type": "authentication_error",
                                            "message": "invalid x-api-key"}}
CREDIT_400 = {"type": "error", "error": {"type": "invalid_request_error",
              "message": "Your credit balance is too low to access the Anthropic API."}}


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    path = tmp_path / "provider_liquidity.json"
    monkeypatch.setenv("JARVIS_PROVIDER_LIQUIDITY_PATH", str(path))
    monkeypatch.setenv("JARVIS_PROVIDER_LIQUIDITY_ENABLED", "true")
    monkeypatch.setenv("JARVIS_QUOTA_EXHAUSTION_TTL_S", "1800")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-key-one")
    pl._reset_for_tests()
    yield path
    pl._reset_for_tests()


def _row(path, provider="anthropic"):
    pl._reset_for_tests()
    return json.loads(path.read_text())["providers"][provider]


def _write(path, providers):
    path.write_text(json.dumps({"schema_version": pl.PROVIDER_LIQUIDITY_SCHEMA_VERSION,
                                "providers": providers}))
    pl._reset_for_tests()


# ------------------------------------------------------------- classification
@pytest.mark.parametrize("status,body,verdict", [
    (401, ANTHROPIC_401, es.AUTH),                                   # the live refusal
    (401, None, es.AUTH),                                            # Aegis sees no body
    (403, {"error": {"type": "permission_error"}}, es.AUTH),
    (401, {"error": {"code": "invalid_api_key", "message": "x"}}, es.AUTH),  # OpenAI dialect (DoubleWord)
    (None, {"error": {"code": "invalid_api_key"}}, es.AUTH),        # named, no status at all
    (400, {"type": "error", "error": {"type": "billing_error"}}, es.ECONOMIC),
    (400, CREDIT_400, es.ECONOMIC),                                  # Anthropic's credit refusal is unchanged
    (402, {"error": {"type": "billing_error"}}, es.ECONOMIC),
    (429, {"error": {"code": "insufficient_quota"}}, es.ECONOMIC),
    (429, {"error": {"type": "rate_limit_error"}}, es.RATE_LIMITED),
    (401, "credit balance too low", es.ECONOMIC),                    # words beat a bare status
    (403, "Error code: 403 - {'type': 'error', 'error': {'type': 'permission_error', 'message': 'no'}}", es.AUTH),
    (401, "Error code: 401 - {'type': 'error', 'error': {'type': 'authentication_error'}}", es.AUTH),
    (403, "forbidden", es.UNKNOWN),                                  # an unnamed 403 is not guessed
    (500, "{not json", es.UNKNOWN),
])
def test_the_vendor_class_decides(status, body, verdict):
    assert es.classify_refusal(status, body)[0] == verdict


def test_a_named_class_beats_contrary_prose():
    body = {"error": {"type": "authentication_error", "message": "please add credits"}}
    assert es.classify_refusal(401, body)[0] == es.AUTH


def test_a_python_literal_is_read_never_run():
    sneaky = "Error code: 401 - {'type': __import__('os').system('false')}"
    assert es.classify_refusal(403, sneaky)[0] == es.UNKNOWN


# ------------------------------------------------------------ the live session
def test_a_refused_key_is_never_shown_as_out_of_credit(ledger, monkeypatch):
    """August's credit refusal, lapsed and unverified; today a 401 on a stale
    key. The badge must send the operator to the key, naming its file."""
    long_ago = time.time() - 100 * 86400
    _write(ledger, {"anthropic": {
        "quota_exhausted_until": long_ago + 1800, "quota_reason": "Your credit balance is too low"}})
    monkeypatch.setattr("backend.core.env_bootstrap.source_of",
                        lambda name: "/repo/backend/.env" if name == "ANTHROPIC_API_KEY" else "")
    assert es.fold_economic_state("anthropic", status=401, body=ANTHROPIC_401) == es.AUTH
    view = es.economic_view("anthropic")
    assert view["state"] == es.AUTH and view["credential_origin"] == "/repo/backend/.env"
    shown = es.display_liquidity()
    assert shown["lanes"]["anthropic"]["kind"] == "auth"
    assert shown["lanes"]["anthropic"]["verified"] is True            # measured, not assumed
    assert "anthropic" in shown["dry"] and "anthropic" in shown["auth_refused"]
    assert "anthropic" not in shown["economic_dry"]

    ev = cs.CapabilityEvaluator()
    monkeypatch.setattr(cs.CapabilityEvaluator, "_read_ops", staticmethod(lambda: (0, 0, 0, True)))
    monkeypatch.setattr(cs.CapabilityEvaluator, "_read_remote", staticmethod(lambda: ("absent", "", True)))
    reading = ev.evaluate(heartbeat_ok=True, fresh=True)
    assert reading.state is cs.Capability.BLOCKED
    assert "refused its key" in reading.reason and "/repo/backend/.env" in reading.reason
    assert "credit" not in reading.reason


def test_the_refusal_records_which_key_and_never_the_key(ledger):
    es.fold_economic_state("anthropic", status=401, body=ANTHROPIC_401)
    row = _row(ledger)
    assert row["refusal_class"] == es.AUTH and row["refusal_credential"].startswith("sha256:")
    assert "sk-ant-key-one" not in ledger.read_text()


def test_a_rotated_key_is_not_judged_by_the_old_refusal(ledger, monkeypatch):
    es.fold_economic_state("anthropic", status=401, body=ANTHROPIC_401)
    assert es.economic_view("anthropic")["state"] == es.AUTH
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-key-two")
    assert es.economic_view("anthropic")["state"] != es.AUTH
    assert "anthropic" not in es.display_liquidity()["dry"]


# ------------------------------------------------------ the newest evidence wins
def test_service_after_a_credit_refusal_is_healthy_even_inside_its_window(ledger):
    es.fold_economic_state("anthropic", status=400, body=CREDIT_400)
    assert pl.quota_exhausted("anthropic") is True
    assert pl.record_served("anthropic", now=time.time() + 1) is True
    assert es.economic_view("anthropic")["state"] == es.HEALTHY
    assert pl.quota_exhausted("anthropic") is False
    assert "anthropic" not in es.display_liquidity()["dry"]


def test_service_after_a_refused_key_is_healthy(ledger):
    es.fold_economic_state("anthropic", status=401, body=ANTHROPIC_401)
    pl.record_served("anthropic", now=time.time() + 1)
    assert es.economic_view("anthropic")["state"] == es.HEALTHY


def test_a_refused_key_after_service_is_the_state(ledger):
    pl.record_served("anthropic", now=time.time() - 60)
    es.fold_economic_state("anthropic", status=401, body=ANTHROPIC_401)
    assert es.economic_view("anthropic")["state"] == es.AUTH


def test_a_credit_refusal_newer_than_a_refused_key_is_economic(ledger):
    t = time.time()
    pl.record_refusal("anthropic", es.AUTH, "old", credential=es.credential_fingerprint("anthropic"), now=t - 60)
    pl.record_quota_exhaustion("anthropic", reason="class=economic body :: credit balance too low", now=t)
    view = es.economic_view("anthropic", now=t + 1)
    assert view["state"] == es.ECONOMIC and view["hard_open"] is True


def test_a_legacy_outage_row_without_a_stamp_is_cleared_by_later_service(ledger):
    t = time.time()
    _write(ledger, {"anthropic": {"quota_exhausted_until": t - 600,
                                  "quota_reason": "Your credit balance is too low"}})
    assert es.economic_view("anthropic")["unverified_since"] is not None     # still "last known dry"
    pl.record_served("anthropic", now=t)
    assert es.economic_view("anthropic")["state"] == es.HEALTHY


def test_a_legacy_outage_row_is_not_cleared_by_service_before_it(ledger):
    t = time.time()
    _write(ledger, {"anthropic": {"quota_exhausted_until": t + 1200,       # recorded 600 s ago
                                  "quota_reason": "Your credit balance is too low",
                                  "verified_ok_unix": t - 3000}})
    assert es.economic_view("anthropic", now=t)["state"] == es.ECONOMIC


def test_served_before_the_outage_does_not_clear_it(ledger):
    t = time.time()
    pl.record_served("anthropic", now=t - 60)
    pl.record_quota_exhaustion("anthropic", reason="class=economic status 402 :: x", now=t)
    assert pl.quota_exhausted("anthropic", now=t + 1) is True
    assert es.economic_view("anthropic", now=t + 1)["state"] == es.ECONOMIC


def test_header_telemetry_never_clears_a_recorded_event(ledger):
    es.fold_economic_state("anthropic", status=401, body=ANTHROPIC_401)
    pl.record_served("anthropic", now=time.time() - 10)
    pl.record_headers("anthropic", {"anthropic-ratelimit-tokens-remaining": "900"}, status=200)
    row = _row(ledger)
    assert row["refusal_class"] == es.AUTH and "verified_ok_unix" in row
    assert row["tokens_remaining"] == 900


def test_an_empty_wallet_still_says_add_credits(ledger, monkeypatch):
    es.fold_economic_state("doubleword", status=402, body="Account balance too low")
    ev = cs.CapabilityEvaluator()
    monkeypatch.setattr(cs.CapabilityEvaluator, "_read_ops", staticmethod(lambda: (0, 0, 0, True)))
    monkeypatch.setattr(cs.CapabilityEvaluator, "_read_remote", staticmethod(lambda: ("absent", "", True)))
    reading = ev.evaluate(heartbeat_ok=True, fresh=True)
    assert reading.state is cs.Capability.UNFUNDED and "out of credit" in reading.reason


def test_a_refused_key_with_a_local_lane_serving_degrades_and_says_why(ledger, monkeypatch):
    es.fold_economic_state("anthropic", status=401, body=ANTHROPIC_401)
    ev = cs.CapabilityEvaluator()
    monkeypatch.setattr(cs.CapabilityEvaluator, "_read_ops", staticmethod(lambda: (0, 0, 0, True)))
    monkeypatch.setattr(cs.CapabilityEvaluator, "_read_remote", staticmethod(lambda: ("serving", "http://host:8000", True)))
    reading = ev.evaluate(heartbeat_ok=True, fresh=True)
    assert reading.state is cs.Capability.DEGRADED and "refused its key" in reading.reason


def test_a_refused_key_with_the_local_host_unreachable_is_blocked_and_says_why(ledger, monkeypatch):
    es.fold_economic_state("anthropic", status=401, body=ANTHROPIC_401)
    ev = cs.CapabilityEvaluator()
    monkeypatch.setattr(cs.CapabilityEvaluator, "_read_ops", staticmethod(lambda: (0, 0, 0, True)))
    monkeypatch.setattr(cs.CapabilityEvaluator, "_read_remote", staticmethod(lambda: ("unreachable", "http://host:8000", True)))
    reading = ev.evaluate(heartbeat_ok=True, fresh=True)
    assert reading.state is cs.Capability.BLOCKED
    assert "refused its key" in reading.reason and "replace the key" in reading.reason


def test_ledger_off_records_nothing(ledger, monkeypatch):
    monkeypatch.setenv("JARVIS_PROVIDER_LIQUIDITY_ENABLED", "false")
    assert pl.record_served("anthropic") is False
    assert pl.record_refusal("anthropic", es.AUTH, "x") is False
    assert not ledger.exists()


def test_every_doubleword_model_the_operator_routes_to_is_priced():
    """DOUBLEWORD_MODEL and the voice brains are priced, so O+V's calls are
    not refused as unpriced (the live refusals named them)."""
    from backend.core import paid_prices
    paid_prices.reload()
    for model in ("nvidia/NVIDIA-Nemotron-3-Ultra-550B-A55B-NVFP4", "google/gemma-4-31B-it",
                  "deepseek-ai/DeepSeek-V4.1-Flash", "zai-org/GLM-5.3"):
        assert paid_prices.price_of("doubleword", model) is not None, model
    ocr = paid_prices.price_of("doubleword", "lightonai/LightOnOCR-2-1B-bbox-soup")
    assert ocr is not None and ocr.upper_bound(1000, 100, "realtime", None) is None   # not offered: not guessed

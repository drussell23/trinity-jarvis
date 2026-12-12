"""A refusal nobody has verified since is a memory, and is worded as one.

Live session 2026-12-03: ``.jarvis/provider_liquidity.json`` held an August
"credit balance too low" row for anthropic. Until the first paid call answered
the badge read ``unfunded — anthropic is out of credit``: a present-tense
claim resting on a three-month-old observation. The lane must STAY visible
(silence was the August defect) but say what is known: "last known refused
(<age> ago), unverified". A refusal inside its live window still reads in the
present tense, and routing is not touched.
"""
from __future__ import annotations

import json
import time

import pytest

from backend.core.ouroboros.battle_test import status_line as sl
from backend.core.ouroboros.governance import capability_state as cs
from backend.core.ouroboros.governance import economic_state as es
from backend.core.ouroboros.governance import provider_liquidity_ledger as pl

DAY = 86400.0


@pytest.fixture(autouse=True)
def _policy(monkeypatch):
    monkeypatch.setattr(es, "refusal_stale_after_s", lambda: 1800.0)
    monkeypatch.setattr(es, "credential_fingerprint", lambda provider: "fp-now")
    monkeypatch.setattr(es, "credential_origin", lambda provider: ".env")


def _seed(tmp_path, monkeypatch, rows):
    path = tmp_path / "provider_liquidity.json"
    path.write_text(json.dumps({"providers": rows}))
    monkeypatch.setenv("JARVIS_PROVIDER_LIQUIDITY_PATH", str(path))
    pl._read_cache.clear()
    return path


def _economic(*, recorded_ago, window_s=1800.0):
    recorded = time.time() - recorded_ago
    return {"quota_reason": "class=economic::Error code: 400 - credit balance too low",
            "quota_recorded_unix": recorded, "quota_exhausted_until": recorded + window_s}


def _auth(*, ago, credential="fp-now"):
    return {"refusal_class": es.AUTH, "refusal_unix": time.time() - ago,
            "refusal_reason": "class=auth::401 invalid x-api-key", "refusal_credential": credential}


def _badge(monkeypatch, *, remote="absent"):
    monkeypatch.setattr(pl, "liquidity_ledger_enabled", lambda: True)
    ev = cs.CapabilityEvaluator
    lanes = ev._read_lanes()
    dry, who, readable, kind, origin, stale = lanes
    state, reason, _held = ev._decide(ev.__new__(ev), dry=dry, dry_provider=who, lanes_readable=readable,
                                      dry_kind=kind, dry_origin=origin, dry_stale=stale,
                                      heartbeat_ok=True, attempted=0, completed=0, failed=0,
                                      ops_readable=True, remote_state=remote, remote_endpoint="")
    return state, reason


# ====================================================================== the wording
def test_the_label_is_the_locked_sentence():
    assert es.stale_refusal_label(112 * DAY) == "last known refused (112d ago), unverified"


@pytest.mark.parametrize("seconds,text", [
    (0, "0s"), (45, "45s"), (89, "89s"), (90, "1m"), (59 * 60, "59m"), (89 * 60 + 59, "89m"),
    (90 * 60, "1.5h"), (47 * 3600, "47.0h"), (48 * 3600, "2d"), (400 * DAY, "400d"), (-5, "0s"),
])
def test_an_age_reads_in_the_unit_a_person_would_use(seconds, text):
    assert es.stale_refusal_label(seconds) == f"last known refused ({text} ago), unverified"


def test_an_unknown_age_says_so_and_invents_no_number():
    said = es.stale_refusal_label(None)
    assert said == "last known refused (age unknown), unverified"


# ====================================================================== the policy bound
def test_the_bound_is_read_from_the_policy_file(monkeypatch):
    monkeypatch.undo()
    from backend.core import policy_file
    declared = policy_file.section("paid_lane_display").get("refusal_stale_after_s")
    assert declared is not None and es.refusal_stale_after_s() == float(declared)


@pytest.mark.parametrize("section,expected", [
    ({"refusal_stale_after_s": 60}, 60.0), ({"refusal_stale_after_s": 0}, 0.0),
    ({"refusal_stale_after_s": -5}, es._REFUSAL_STALE_FALLBACK_S),
    ({"refusal_stale_after_s": "soon"}, es._REFUSAL_STALE_FALLBACK_S), ({}, es._REFUSAL_STALE_FALLBACK_S),
])
def test_a_bound_the_policy_gets_wrong_falls_back(monkeypatch, section, expected):
    monkeypatch.undo()
    from backend.core import policy_file
    monkeypatch.setattr(policy_file, "section", lambda name: section if name == "paid_lane_display" else {})
    assert es.refusal_stale_after_s() == expected


def test_an_unreadable_policy_falls_back(monkeypatch):
    monkeypatch.undo()
    from backend.core import policy_file

    def boom(name):
        raise OSError("policy unreadable")
    monkeypatch.setattr(policy_file, "section", boom)
    assert es.refusal_stale_after_s() == es._REFUSAL_STALE_FALLBACK_S


# ====================================================================== the view
def test_a_months_old_economic_refusal_is_dry_stale_and_labelled(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch, {"anthropic": _economic(recorded_ago=112 * DAY)})
    lane = es.display_liquidity()["lanes"]["anthropic"]
    assert lane["dry"] is True, "a lapsed refusal is still shown"
    assert lane["stale"] is True and lane["verified"] is False
    assert lane["label"].startswith("last known refused (11") and lane["label"].endswith("d ago), unverified")


def test_a_refusal_inside_its_live_window_is_present_tense(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch, {"anthropic": _economic(recorded_ago=60)})
    lane = es.display_liquidity()["lanes"]["anthropic"]
    assert lane["dry"] and lane["verified"] and lane["stale"] is False and lane["label"] == ""


def test_a_live_window_outranks_the_bound(tmp_path, monkeypatch):
    # Recorded long ago, but its window is still open: measured, present tense.
    _seed(tmp_path, monkeypatch, {"anthropic": _economic(recorded_ago=5 * 3600, window_s=6 * 3600)})
    lane = es.display_liquidity()["lanes"]["anthropic"]
    assert lane["stale"] is False and lane["label"] == ""


def test_a_lapsed_refusal_younger_than_the_bound_is_not_yet_stale(tmp_path, monkeypatch):
    monkeypatch.setattr(es, "refusal_stale_after_s", lambda: 7200.0)
    _seed(tmp_path, monkeypatch, {"anthropic": _economic(recorded_ago=3600, window_s=1800)})
    lane = es.display_liquidity()["lanes"]["anthropic"]
    assert lane["dry"] and lane["stale"] is False
    monkeypatch.setattr(es, "refusal_stale_after_s", lambda: 3599.0)
    assert es.display_liquidity()["lanes"]["anthropic"]["stale"] is True


def test_the_bound_is_exclusive_at_its_edge(tmp_path, monkeypatch):
    now = time.time()
    _seed(tmp_path, monkeypatch, {"anthropic": {
        "quota_reason": "class=economic::402", "quota_recorded_unix": now - 4000.0,
        "quota_exhausted_until": now - 2200.0}})
    monkeypatch.setattr(es, "refusal_stale_after_s", lambda: 4000.0)
    assert es.display_liquidity(now=now)["lanes"]["anthropic"]["stale"] is False
    monkeypatch.setattr(es, "refusal_stale_after_s", lambda: 3999.0)
    assert es.display_liquidity(now=now)["lanes"]["anthropic"]["stale"] is True


def test_an_old_refused_key_is_stale_and_a_recent_one_is_not(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch, {"anthropic": _auth(ago=30 * DAY), "doubleword": _auth(ago=120)})
    lanes = es.display_liquidity()["lanes"]
    assert lanes["anthropic"]["kind"] == "auth" and lanes["anthropic"]["stale"] is True
    assert lanes["anthropic"]["label"] == "last known refused (30d ago), unverified"
    assert lanes["doubleword"]["stale"] is False and lanes["doubleword"]["verified"] is True


def test_a_lane_that_served_since_is_neither_dry_nor_stale(tmp_path, monkeypatch):
    row = _economic(recorded_ago=112 * DAY)
    row["verified_ok_unix"] = time.time() - 30
    _seed(tmp_path, monkeypatch, {"anthropic": row})
    lane = es.display_liquidity()["lanes"]["anthropic"]
    assert lane["dry"] is False and lane["stale"] is False and lane["label"] == ""


def test_a_rate_limit_is_never_called_a_refusal(tmp_path, monkeypatch):
    recorded = time.time() - 30 * DAY
    _seed(tmp_path, monkeypatch, {"anthropic": {
        "quota_reason": "class=rate_limited::429 slow down", "quota_recorded_unix": recorded,
        "quota_exhausted_until": recorded + 60}})
    lane = es.display_liquidity()["lanes"]["anthropic"]
    assert lane["stale"] is False and lane["label"] == ""
    assert es.economic_view("anthropic")["refused_at"] is None, "a rate limit is not a refusal"


def test_a_lane_also_out_of_declared_tokens_is_dry_on_live_evidence(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch, {"anthropic": _economic(recorded_ago=112 * DAY)})
    assert es.display_liquidity()["lanes"]["anthropic"]["stale"] is True
    monkeypatch.setattr(pl, "runway_exhausted", lambda name: True)
    lane = es.display_liquidity()["lanes"]["anthropic"]
    assert lane["dry"] and lane["verified"] and lane["stale"] is False and lane["label"] == ""


def test_a_refusal_with_no_readable_time_is_stale_with_an_unknown_age(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch, {"anthropic": {
        "quota_reason": "class=economic::402", "quota_exhausted_until": 5.0}})   # 1970: not a real stamp
    lane = es.display_liquidity()["lanes"]["anthropic"]
    assert lane["dry"] and lane["stale"] is True
    assert lane["label"] == "last known refused (age unknown), unverified"


def test_the_view_reports_when_the_refusal_was_recorded(tmp_path, monkeypatch):
    row = _economic(recorded_ago=5000)
    _seed(tmp_path, monkeypatch, {"anthropic": row, "doubleword": _auth(ago=77)})
    assert es.economic_view("anthropic")["refused_at"] == pytest.approx(row["quota_recorded_unix"])
    assert es.economic_view("doubleword")["refused_at"] == pytest.approx(time.time() - 77, abs=5)
    assert es.economic_view("nobody")["refused_at"] is None


# ====================================================================== routing is not touched
def test_routing_still_fails_open_on_the_stale_lane(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch, {"anthropic": _economic(recorded_ago=112 * DAY)})
    assert pl.runway_exhausted("anthropic") is False
    assert es.economic_view("anthropic")["state"] == es.UNKNOWN


# ====================================================================== the badge
def test_the_badge_never_says_out_of_credit_about_a_stale_refusal(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch, {"anthropic": _economic(recorded_ago=112 * DAY)})
    state, reason = _badge(monkeypatch)
    assert "last known refused (11" in reason and "unverified" in reason and "anthropic" in reason
    assert "out of credit" not in reason and "add credits" not in reason
    assert state is cs.Capability.DEGRADED and not state.is_blocking


def test_the_badge_says_out_of_credit_about_a_live_refusal(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch, {"anthropic": _economic(recorded_ago=60)})
    state, reason = _badge(monkeypatch)
    assert "anthropic is out of credit" in reason and "last known" not in reason
    assert state is cs.Capability.UNFUNDED


def test_the_badge_words_a_stale_refused_key_the_same_way(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch, {"anthropic": _auth(ago=30 * DAY)})
    state, reason = _badge(monkeypatch)
    assert "last known refused (30d ago), unverified" in reason and "refused its key" not in reason
    assert state is cs.Capability.DEGRADED


def test_a_recently_refused_key_still_blocks(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch, {"anthropic": _auth(ago=120)})
    state, reason = _badge(monkeypatch)
    assert "refused its key" in reason and state is cs.Capability.BLOCKED


def test_the_badge_names_the_live_problem_before_the_memory(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch, {"anthropic": _economic(recorded_ago=112 * DAY),
                                  "doubleword": _economic(recorded_ago=60)})
    state, reason = _badge(monkeypatch)
    assert "doubleword is out of credit" in reason and "last known" not in reason
    assert state is cs.Capability.UNFUNDED


def test_a_stale_refusal_is_not_hidden_by_a_serving_local_host(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch, {"anthropic": _economic(recorded_ago=112 * DAY)})
    state, reason = _badge(monkeypatch, remote="serving")
    assert "last known refused" in reason and "no runway" not in reason


def test_decide_without_a_stale_label_is_unchanged():
    ev = cs.CapabilityEvaluator()
    state, reason, _ = ev._decide(dry=True, dry_provider="anthropic", lanes_readable=True,
                                  heartbeat_ok=True, attempted=0, completed=0, failed=0, ops_readable=True)
    assert state is cs.Capability.UNFUNDED and "anthropic is out of credit" in reason
    state, reason, _ = ev._decide(dry=False, dry_provider="", lanes_readable=True,
                                  dry_stale="last known refused (1d ago), unverified",
                                  heartbeat_ok=True, attempted=0, completed=0, failed=0, ops_readable=True)
    assert "last known" not in reason, "a label without a dry lane says nothing"


def test_a_three_field_lane_reader_still_works(monkeypatch):
    monkeypatch.setattr(cs.CapabilityEvaluator, "_read_lanes", staticmethod(lambda: (True, "anthropic", True)))
    monkeypatch.setattr(cs.CapabilityEvaluator, "_read_ops", lambda self: (0, 0, 0, True))
    monkeypatch.setattr(cs.CapabilityEvaluator, "_read_remote", staticmethod(lambda: ("absent", "", True)))
    reading = cs.CapabilityEvaluator().evaluate(heartbeat_ok=True, fresh=True)
    assert "anthropic is out of credit" in reading.reason


def test_the_evaluator_carries_the_label_from_the_ledger_to_the_reading(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch, {"anthropic": _economic(recorded_ago=112 * DAY)})
    monkeypatch.setattr(pl, "liquidity_ledger_enabled", lambda: True)
    monkeypatch.setattr(cs.CapabilityEvaluator, "_read_ops", lambda self: (0, 0, 0, True))
    monkeypatch.setattr(cs.CapabilityEvaluator, "_read_remote", staticmethod(lambda: ("absent", "", True)))
    reading = cs.CapabilityEvaluator().evaluate(heartbeat_ok=True, fresh=True)
    assert "last known refused" in reading.reason and "out of credit" not in reading.render()
    assert "unfunded" not in reading.render().lower()


# ====================================================================== the status line
def _token(tmp_path, monkeypatch, rows):
    _seed(tmp_path, monkeypatch, rows)
    monkeypatch.delenv("JARVIS_STATUS_LIQUIDITY_SEGMENT_ENABLED", raising=False)
    builder = sl.StatusLineBuilder.__new__(sl.StatusLineBuilder)
    exhausted, label, secs = builder._sample_liquidity()
    return exhausted, label, secs, sl.liquidity_token(label)


def test_the_status_line_words_a_stale_lane_as_a_memory(tmp_path, monkeypatch):
    exhausted, label, secs, token = _token(tmp_path, monkeypatch, {"anthropic": _economic(recorded_ago=112 * DAY)})
    assert exhausted is True and secs is None
    assert token.startswith("⚠ anthropic: last known refused (11") and token.endswith("unverified")
    assert not token.endswith("dry")


def test_the_status_line_still_says_dry_about_a_live_refusal(tmp_path, monkeypatch):
    _e, label, _s, token = _token(tmp_path, monkeypatch, {"anthropic": _economic(recorded_ago=60)})
    assert label == "anthropic" and token == "⚠ anthropic dry"


def test_the_status_line_names_only_the_live_lane_when_one_is_a_memory(tmp_path, monkeypatch):
    _e, label, _s, token = _token(tmp_path, monkeypatch, {
        "anthropic": _economic(recorded_ago=112 * DAY), "doubleword": _economic(recorded_ago=60)})
    assert label == "doubleword" and token == "⚠ doubleword dry", "not 'all lanes': one of them is only a memory"


def test_two_stale_lanes_are_both_named_as_memories(tmp_path, monkeypatch):
    _e, label, _s, token = _token(tmp_path, monkeypatch, {
        "anthropic": _economic(recorded_ago=112 * DAY), "doubleword": _economic(recorded_ago=90 * DAY)})
    assert "anthropic, doubleword: last known refused" in token and "dry" not in token


def test_two_live_dry_lanes_still_collapse_to_all_lanes(tmp_path, monkeypatch):
    _e, label, _s, token = _token(tmp_path, monkeypatch, {
        "anthropic": _economic(recorded_ago=60), "doubleword": _economic(recorded_ago=60)})
    assert label == "all lanes" and token == "⚠ all lanes dry"


def test_the_token_for_no_label_is_the_generic_one():
    assert sl.liquidity_token("") == "⚠ provider dry" and sl.liquidity_token(None) == "⚠ provider dry"


def test_both_renderers_use_the_one_token():
    import inspect
    source = inspect.getsource(sl)
    assert source.count("liquidity_token(snap.liquidity_provider)") == 2
    assert "liquidity_provider or 'provider'} dry" not in source


# ====================================================================== /liquidity
def test_the_liquidity_command_uses_the_one_label():
    import ast
    import inspect

    from backend.core.ouroboros.battle_test import harness
    fn = next(n for n in ast.walk(ast.parse(inspect.getsource(harness)))
              if isinstance(n, ast.FunctionDef) and n.name == "_repl_cmd_liquidity")
    names = {n.id for n in ast.walk(fn) if isinstance(n, ast.Name)}
    assert "stale_refusal_label" in names
    text = ast.unparse(fn)
    assert "UNVERIFIED since" not in text

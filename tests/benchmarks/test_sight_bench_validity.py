"""A run says it measured only what it measured (``scripts.benchmarks.sight.validity``).

2026-12-14: run 20261214T054015Z drew 14 changes, the window server delivered none of them
(the test window was on a Space not showing), and it ended ``ok``; level 3 runs ended ``ok``
with a brain ``unreachable``. No test here reaches a provider or the screen.
"""
from __future__ import annotations

import asyncio
import types

import pytest

from scripts.benchmarks.sight import __main__ as cli
from scripts.benchmarks.sight import ask, budget, guards, level0, rows, settings, validity
from scripts.benchmarks.sight.settings import Refused

S = 1_000_000_000


def header(*scenes):
    return {"kind": "run", "cases": [{"scene": name} for name in scenes]}


def noticed(scene, drawn_s, delivered_s, written_s=40.0, label="change 1"):
    return {"kind": "sample", "what": "noticed", "scenario": scene, "label": label, "t_ns": int(written_s * S),
            "stages": {"drawn_ns": int(drawn_s * S), "capture_ns": 0, "handed_ns": 0,
                       "delivered_ns": int(delivered_s * S) if delivered_s is not None else 0}}


def sample(scene, outcome="ok", **more):
    return {"kind": "sample", "what": "understand", "scenario": scene, "outcome": outcome, "stages": {}, **more}


@pytest.fixture(autouse=True)
def limit(monkeypatch):
    real = settings.section()
    monkeypatch.setattr(settings, "section", lambda: {**real, "max_unexplained_gap_s": 5.0})


# -- after the run ---------------------------------------------------------------------------

def test_a_run_whose_every_change_was_delivered_is_valid():
    found = [header("dialog"), noticed("dialog", 1.0, 1.02), noticed("dialog", 10.0, 10.05)]
    assert validity.evaluate_run_validity(found) is None


def test_the_blind_run_is_a_blackout_not_ok():
    """The 2026-12-14 shape: drawn, never delivered, written ~30 s later."""
    found = [header("dialog"), *[noticed("dialog", 10.0 * i, None, written_s=31.0) for i in range(3)]]
    verdict = validity.evaluate_run_validity(found)
    assert verdict.name == "invalid_blackout" and "3 change(s)" in verdict.why and "31.0 s" in verdict.why


def test_a_change_the_gate_dropped_but_the_screen_delivered_is_not_a_blackout():
    """Level 1, 2026-12-14: scroll's 240 lines were delivered and the motion gate kept 2 -- the gate's
    finding (bug 1), not a blind capture."""
    found = [header("scroll"), *[noticed("scroll", 0.1 * i, 0.1 * i + 0.03) for i in range(240)]]
    assert validity.evaluate_run_validity(found) is None


def test_a_late_delivery_past_the_policys_limit_is_a_blackout_and_one_inside_it_is_not():
    assert validity.evaluate_run_validity([header("burst"), noticed("burst", 1.0, 5.9)]) is None
    assert validity.evaluate_run_validity([header("burst"), noticed("burst", 1.0, 6.1)]).name == "invalid_blackout"


def test_a_change_drawn_just_before_the_scene_ended_is_not_judged_on_time_it_did_not_have():
    assert validity.evaluate_run_validity([header("burst"), noticed("burst", 38.0, None, written_s=40.0)]) is None


def test_a_row_from_before_delivery_was_recorded_is_not_judged():
    row = noticed("dialog", 1.0, None)
    del row["stages"]["delivered_ns"]
    assert validity.undelivered_s(row) is None
    assert validity.evaluate_run_validity([header("dialog"), row]) is None


@pytest.mark.parametrize("outcome", sorted(validity.UNASKABLE))
def test_a_path_that_could_not_be_asked_makes_the_run_invalid_env(outcome):
    found = [header("dialog"), sample("dialog"), sample("dialog", outcome, provider_path="mind")]
    verdict = validity.evaluate_run_validity(found)
    assert verdict.name == "invalid_env" and f"mind: {outcome}" in verdict.why


def test_a_planned_scene_with_no_row_is_incomplete():
    verdict = validity.evaluate_run_validity([header("dialog", "burst"), sample("dialog")])
    assert verdict.name == "invalid_incomplete" and "burst" in verdict.why


def test_env_is_said_before_blackout_before_incomplete():
    found = [header("dialog", "burst"), noticed("dialog", 1.0, None, written_s=31.0), sample("dialog", "lane_off")]
    assert validity.evaluate_run_validity(found).name == "invalid_env"


# -- before the run --------------------------------------------------------------------------

def test_the_planned_paths_are_every_cases_in_first_asked_order():
    cases = [types.SimpleNamespace(paths=("mind", "dw_look")), types.SimpleNamespace(cascade=("dw_look", "claude_observe")),
             types.SimpleNamespace()]
    assert validity.planned_paths(cases) == ["mind", "dw_look", "claude_observe"]


def test_a_path_that_cannot_be_asked_refuses_the_run_naming_it(monkeypatch):
    async def blocked(name):
        return {"mind": "the Mind did not answer", "dw_look": ""}[name]
    monkeypatch.setattr(validity, "path_blocked", blocked)
    with pytest.raises(Refused) as refused:
        asyncio.run(validity.preflight([types.SimpleNamespace(paths=("dw_look", "mind"))]))
    assert "mind (the Mind did not answer)" in str(refused.value) and "dw_look" not in str(refused.value).split(":", 1)[1]
    asyncio.run(validity.preflight([types.SimpleNamespace(paths=("dw_look",))]))       # askable: no refusal


def test_a_paid_path_is_judged_by_the_paid_seams_own_checks(monkeypatch):
    from backend.core import paid_prices
    from backend.core.ouroboros.governance import paid_lanes

    verdict = paid_lanes.LaneVerdict
    monkeypatch.setattr(paid_lanes, "allowed_verdict", lambda provider: verdict(True, "on"))
    monkeypatch.setattr(paid_lanes, "configured_verdict", lambda provider: verdict(False, "no SOME_KEY"))
    assert validity._paid_path_blocked({"via": "doubleword", "model": "m"}).endswith("no SOME_KEY")
    monkeypatch.setattr(paid_lanes, "configured_verdict", lambda provider: verdict(True, "configured"))
    monkeypatch.setattr(paid_prices, "price_of", lambda provider, model: None)
    assert "no price" in validity._paid_path_blocked({"via": "doubleword", "model": "m"})
    monkeypatch.setattr(paid_prices, "price_of", lambda provider, model: object())
    assert validity._paid_path_blocked({"via": "doubleword", "model": "m"}) == ""


# -- the command line ------------------------------------------------------------------------

def test_an_invalid_run_ends_so_in_its_file_and_exits_non_zero(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(guards, "check_ready", lambda reader: None)
    monkeypatch.setattr(guards, "check_target", lambda level, full: "window")
    monkeypatch.setattr(rows, "folder", lambda: tmp_path)

    async def current():
        return None

    async def blind(run, cases, **kw):
        run.row("sample", **{k: v for k, v in noticed("static", 1.0, None, written_s=0.0).items() if k != "kind"})
    monkeypatch.setattr(level0, "extension", current)
    monkeypatch.setattr(level0, "run_cases", blind)
    monkeypatch.setattr(cli, "_header", lambda *a: {"cases": [{"scene": "static"}]})
    monkeypatch.setattr(cli.observe, "start", lambda: "off")
    monkeypatch.setattr(cli.observe, "stop", lambda: None)
    monkeypatch.setattr(validity, "undelivered_s", lambda row: 31.0)
    assert cli.main(["level0", "--condition", "quiet", "--scene", "static"]) == cli.EXIT_INVALID
    (path,) = tmp_path.glob("*.jsonl")
    assert rows.load(path)[-1]["outcome"] == "invalid_blackout"
    assert "invalid_blackout" in capsys.readouterr().err


def test_ask_unusable_outcomes_are_all_unaskable():
    assert set(ask.UNUSABLE) <= validity.UNASKABLE and "unreachable" in validity.UNASKABLE
    assert set(validity.INVALID) <= set(rows.OUTCOMES)
    assert budget is not None
